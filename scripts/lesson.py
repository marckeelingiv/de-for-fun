"""Convenience entry point, not a second service framework. See docs/lesson.md."""

import argparse
import base64
import ctypes
import fcntl
import getpass
import json
import os
from pathlib import Path
import signal
import socket
import stat
import subprocess
import sys
import time
from urllib.request import Request, build_opener, HTTPRedirectHandler
from uuid import UUID

from scripts import serving_stack

ROOT = Path(__file__).resolve().parents[1]
STATE = Path(os.environ.get("LESSON_STATE_DIR",
                            str(Path.home() / ".local/state/de-for-fun-lesson"))).absolute()
ORIGIN = "http://127.0.0.1:4173"
UV = ["uv", "run", "--offline", "--no-sync", "python"]


def pidfd_call(name, *args):
    # uv's manylinux Python may omit os.pidfd_open/signal.pidfd_send_signal even
    # on a modern Linux host. Use the host libc exports, never a racy kill fallback.
    try:
        function = getattr(ctypes.CDLL(None, use_errno=True), name)
    except AttributeError:
        raise ValueError("Safe stop requires Linux libc pidfd support; no PID-only fallback") from None
    result = function(*args)
    if result < 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))
    return result


def private_file(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Private owner-only regular file required; see docs/lesson.md")
        return stream.read()


def save(path, value):
    temporary = path.with_suffix(".new")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        json.dump(value, stream, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def command(*argv, **kwargs):
    return subprocess.run(argv, check=True, text=True, capture_output=True,
                          timeout=kwargs.pop("timeout", 180), **kwargs)


def process_identity(pid):
    try:
        proc = Path(f"/proc/{pid}")
        fields = (proc / "stat").read_text().rsplit(")", 1)[1].split()
        if proc.stat().st_uid != os.getuid() or fields[0] in ("Z", "X"):
            return None
        return {"pid": pid, "start": fields[19],
                "argv": (proc / "cmdline").read_bytes().split(b"\0")[:-1],
                "cwd": str((proc / "cwd").resolve())}
    except (OSError, ValueError):
        return None


def record(pid):
    value = process_identity(pid)
    if value is None:
        raise ValueError("Launched service exited before ownership could be recorded")
    value["argv"] = [arg.decode() for arg in value["argv"]]
    return value


def matches(value):
    current = process_identity(value["pid"])
    if current:
        current["argv"] = [arg.decode() for arg in current["argv"]]
    return current == value


def free_port(port):
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            raise ValueError(f"Port {port} occupied. Reuse only via verified HTTP checks; never kill its owner.") from None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def http(url, body=None, token=None, timeout=2):
    headers = {"Origin": ORIGIN}
    if body is not None:
        headers.update({"Content-Type": "application/json", "X-Evidence-Token": token})
    request = Request(url, data=json.dumps(body).encode() if body is not None else None, headers=headers)
    with build_opener(NoRedirect).open(request, timeout=timeout) as response:
        data = response.read(32 * 1024 * 1024)
        return json.loads(data) if "json" in response.headers.get("Content-Type", "") else data


def wait(url, predicate=lambda value: True, seconds=90):
    deadline = time.monotonic() + seconds
    while True:
        try:
            result = http(url)
            if predicate(result):
                return result
        except (OSError, ValueError):
            pass
        if time.monotonic() >= deadline:
            raise ValueError(f"Readiness timeout: {url}")
        time.sleep(.25)


def launch(name, port, argv, cwd, processes, env=None):
    if name in processes and matches(processes[name]):
        return
    free_port(port)  # Never adopt a listener as an owned process.
    # No third-party logs: errors can contain credential-bearing connection strings.
    child_env = dict(os.environ, UV_OFFLINE="1", UV_NO_SYNC="1",
                     PYTHONDONTWRITEBYTECODE="1")
    if env:
        child_env.update(env)
    process = subprocess.Popen(argv, cwd=cwd, env=child_env, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               start_new_session=True)
    if name == "companion":
        # Signal the real Python server, not uv's supervisor, so it can close its
        # separately-sessioned docs/Dagster children. No port/PID-file adoption.
        deadline = time.monotonic() + 10
        while True:
            candidates = []
            for proc in Path("/proc").glob("[0-9]*/stat"):
                try:
                    fields = proc.read_text().rsplit(")", 1)[1].split()
                    if int(fields[1]) == process.pid:
                        candidate = record(int(proc.parent.name))
                        if "src/evidence_server.py" in candidate["argv"]:
                            candidates.append(candidate)
                except (OSError, ValueError):
                    continue
            if len(candidates) == 1:
                processes[name] = candidates[0]
                break
            if process.poll() is not None or time.monotonic() >= deadline:
                process.terminate()
                raise ValueError("Companion Python ownership could not be established")
            time.sleep(.05)
    else:
        processes[name] = record(process.pid)
    save(STATE / "processes.json", processes)


def cluster():
    """Start only verified retained sandbox, or create a genuinely absent sandbox."""
    serving_stack.local_docker()
    clusters = json.loads(serving_stack.output("k3d", "cluster", "list", "-o", "json"))
    kube = STATE / "kubeconfig"
    if not any(item["name"] == "sandbox" for item in clusters):
        if kube.exists():
            raise ValueError("Sandbox missing but retained kubeconfig exists; explicit recovery required")
        serving_stack.create(kube)
        serving_stack.deploy(kube)
        save(STATE / "cluster.json", {"id": serving_stack.output(
            "docker", "inspect", "k3d-sandbox-server-0", "--format", "{{.Id}}").strip()})
        return
    owner = serving_stack.output("docker", "inspect", "k3d-sandbox-server-0", "--format",
                                '{{index .Config.Labels "de-for-fun.owner"}}').strip()
    if owner != serving_stack.OWNER:
        raise ValueError("Refusing unowned sandbox")
    command("k3d", "cluster", "start", "sandbox", "--wait", "--timeout", "180s")
    if not kube.exists():
        # The generated admin credential goes directly to a private file, never stdout.
        raw = serving_stack.output("k3d", "kubeconfig", "get", "sandbox")
        descriptor = os.open(kube, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w") as stream:
            stream.write(raw)
    # Docker may assign a new loopback API port when the retained cluster restarts.
    private_file(kube)
    serving_stack.kubectl(kube, "config", "set-cluster", serving_stack.CONTEXT,
                          "--server", serving_stack.loopback_endpoint(), capture_output=True)
    serving_stack.verify_target(kube)
    deployments = json.loads(serving_stack.kubectl(kube, "get", "deployments", "-o", "json",
                                                  capture_output=True).stdout)["items"]
    if not deployments:
        serving_stack.deploy(kube)
    else:
        names = {item["metadata"]["name"] for item in deployments}
        if not {"rustfs", "postgres", "trino", "lightdash"} <= names:
            raise ValueError("Partial retained serving setup; see docs/serving-stack.md, no broad apply")
        serving_stack.kubectl(kube, "wait", "--for=condition=available",
                              "deployment/rustfs", "deployment/postgres", "deployment/trino",
                              "deployment/lightdash", "--timeout=180s", capture_output=True)
    save(STATE / "cluster.json", {"id": serving_stack.output(
        "docker", "inspect", "k3d-sandbox-server-0", "--format", "{{.Id}}").strip()})


def build_release(config):
    from scripts import lesson_release
    # Also excludes standalone guarded schema-sync diagnostics during promotion.
    with (STATE / "lightdash.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        config.update(json.loads(private_file(STATE / "config.json")))
        config["release"] = lesson_release.rebuild(config, STATE)
        config.pop("lightdash_sync", None)
        save(STATE / "config.json", config)


def publish_lesson_dashboards(config, analytics):
    from runpy import run_path
    from scripts import lightdash_small_demo, serving_stack
    from scripts.lesson_lightdash import api_key

    with (STATE / "lightdash.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Validate against the pinned schema shipped by the local deployment.
        schema = serving_stack.kubectl(
            STATE / "kubeconfig", "exec", "deploy/lightdash",
            "--", "cat", "/usr/app/packages/backend/src/generated/swagger.json",
            capture_output=True, timeout=30,
        ).stdout.encode()
        visual = run_path(str(ROOT / "lightdash/visual-demo/publish.py"))
        small_content = lightdash_small_demo.validate_documents(schema, *lightdash_small_demo.documents())
        visual_content = lightdash_small_demo.validate_documents(schema, *visual["documents"]())
        key = api_key(STATE)
        project = str(UUID(config["project_uuid"]))
        if not key:
            raise ValueError("No usable Lightdash API key for lesson dashboard publication")
        lightdash_small_demo.publish_content(
            *small_content, key, project, analytics, publish=True, resume_verified=True)
        visual["publish_content"](*visual_content, key, project, analytics, publish=True, resume=True)


def dashboard_urls(project):
    """Discover existing dashboards in this project; never publish content."""
    from scripts.lesson_lightdash import api_key

    project = str(UUID(project))
    request = Request(f"http://127.0.0.1:8080/api/v1/projects/{project}/dashboards",
                      headers={"Authorization": "ApiKey " + api_key(STATE)})
    try:
        with build_opener(NoRedirect).open(request, timeout=20) as response:
            payload = json.load(response)
        if payload.get("status") != "ok":
            raise ValueError()
        return [f"http://127.0.0.1:8080/projects/{project}/dashboards/{UUID(item['uuid'])}"
                for item in sorted(payload["results"], key=lambda item: item["name"])]
    except Exception:
        raise ValueError("Cannot list Lightdash dashboards; check project access/API key. "
                         "Response suppressed.") from None


def dagster_environment(config, processes):
    """Connect local DuckDB jobs to the demo's retained historical S3 inputs."""
    from scripts import lesson_release
    lesson_release.identity(config["release"])
    launch("minio", 9000, ["kubectl", "--kubeconfig", str(STATE / "kubeconfig"),
           "--context", "k3d-sandbox", "-n", "default", "port-forward",
           "--address", "127.0.0.1", "svc/minio", "9000:9000"], ROOT, processes)
    wait("http://127.0.0.1:9000/minio/health/live")
    secret = json.loads(serving_stack.kubectl(
        STATE / "kubeconfig", "get", "secret", "serving-credentials", "-o", "json",
        capture_output=True).stdout)["data"]
    release = config["release"]
    env = {"MINIO_ENDPOINT": "127.0.0.1:9000", "MINIO_S3_ENDPOINT": "127.0.0.1:9000",
           "MINIO_ACCESS_KEY": base64.b64decode(secret["MINIO_ROOT_USER"]).decode(),
           "MINIO_SECRET_KEY": base64.b64decode(secret["MINIO_ROOT_PASSWORD"]).decode(),
           "MINIO_BUCKET": release["bucket"],
           "MINIO_ARENA_PREFIX": release["prefix"] + "/raw_arena",
           "MINIO_PODIUM_PREFIX": release["prefix"] + "/raw_podium",
           "VERIFY_UNPARTITIONED": "1"}
    # Check the same inputs before claiming the executable Dagster job is ready.
    command(*UV, "src/verify_data.py", "--in-memory", env=dict(os.environ, **env))
    return env


def start(config, processes, open_tabs=True):
    from scripts import lesson_release
    from scripts.lesson_lightdash import open_project
    for name in ("studio", "snapshot", "manifest"):
        if not Path(config[name]).exists():
            raise ValueError(f"Configured {name} missing; rerun lesson-setup explicitly")
    if config["source_hashes"] != {config[name]: lesson_release.digest(config[name])
                                   for name in ("snapshot", "manifest")}:
        raise ValueError("Configured saved artifacts changed; review historical input explicitly")
    cluster()
    for name, port, path in (("lightdash", 8080, "/api/v1/health"), ("trino", 8081, "/v1/info")):
        try:
            free_port(port)
        except ValueError:
            # Existing services are usable but NOT adopted/stopped. Verify identity.
            data = wait(f"http://127.0.0.1:{port}{path}", seconds=3)
            if name == "trino" and data.get("nodeVersion", {}).get("version") != "477":
                raise ValueError("Unexpected Trino listener")
            if name == "lightdash" and data.get("results", {}).get("version") != "0.1575.0":
                raise ValueError("Unexpected Lightdash listener")
        else:
            launch(name, port, ["kubectl", "--kubeconfig", str(STATE / "kubeconfig"),
                               "--context", "k3d-sandbox", "-n", "default",
                               "--request-timeout=15s", "port-forward", "--address",
                               "127.0.0.1", f"svc/{name}", f"{port}:{port}"], ROOT, processes)
    wait("http://127.0.0.1:8081/v1/info",
         lambda data: data.get("starting") is False and data.get("nodeVersion", {}).get("version") == "477")
    wait("http://127.0.0.1:8080/api/v1/health",
         lambda data: data.get("results", {}).get("healthy") is True)
    schemas = lesson_release.query("SHOW SCHEMAS FROM hive")
    target = lesson_release.identity(config["release"])["analytics"]
    if not any(row[0] == target for row in schemas):
        # Only a wholly absent release permits initialization, never partial repair.
        if any(row[0] in lesson_release.identity(config["release"]).values() for row in schemas):
            raise ValueError("Partial release found; explicit lesson-rebuild required")
        build_release(config)
    lesson_release.verify(config["release"])
    from scripts.lightdash import owned_command
    result = owned_command(
        ["uv", "run", "--offline", "--no-sync", "--project", "lightdash/dbt",
         "python", "-m", "scripts.lightdash", "lesson-sync", str(STATE / "config.json")],
        timeout=360, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=None)
    if result.returncode:
        raise ValueError("Lightdash guarded bootstrap/sync failed. Run the lesson-sync diagnostic "
                         "command in docs/lesson.md; no successful automation claimed.")
    config = json.loads(private_file(STATE / "config.json"))
    publish_lesson_dashboards(config, lesson_release.identity(config["release"])["analytics"])
    dagster_env = dagster_environment(config, processes)
    # Static Studio remains presentation-only. Its path is explicit local config.
    try:
        free_port(4173)
    except ValueError:
        if b"Evidence" not in wait(ORIGIN + "/dashboard.html", seconds=3):
            raise ValueError("Port 4173 is not the configured evidence desk")
    else:
        launch("studio", 4173, ["node", "lesson_studio/serve.mjs"], Path(config["studio"]), processes)
    try:
        free_port(4174)
    except ValueError:
        provenance = wait("http://127.0.0.1:4174/api/provenance", seconds=3).get("provenance", {})
        if (provenance.get("snapshot_path") != config["snapshot"]
                or provenance.get("manifest_path") != config["manifest"]
                or provenance.get("mode") != "saved_snapshot_read_only"):
            raise ValueError("Port 4174 has a different snapshot companion; not adopted")
    else:
        launch("companion", 4174, UV + ["src/evidence_server.py", "--snapshot", config["snapshot"],
               "--manifest", config["manifest"], "--graceful-shutdown",
               "--label", "Existing saved generated demo snapshot — not live",
               "--dagster-runtime-db", str(ROOT / "dbt_project/target/evidence-runtime.duckdb")],
               ROOT, processes, {**dagster_env, "EVIDENCE_LIGHTDASH_URL": "http://127.0.0.1:8080",
                                 "EVIDENCE_LIGHTDASH_PROJECT": config["project_uuid"]})
    wait(ORIGIN + "/dashboard.html")
    wait("http://127.0.0.1:4174/api/health")
    session = http("http://127.0.0.1:4174/api/session")
    services = http("http://127.0.0.1:4174/api/services")["services"]
    for name, suffix in (("docs", "/"), ("dagster", "/asset-groups")):
        service = services[name]
        if not service["reachable"]:
            if service["missing_prerequisites"]:
                raise ValueError(f"{name}: missing {', '.join(service['missing_prerequisites'])}; "
                                 "see docs/lesson.md; no implicit compile/docs generation")
            http(f"http://127.0.0.1:4174/api/services/{name}/start", {}, session["token"],
                 timeout=150)
        wait(service["url"] + suffix)
    urls = [ORIGIN + "/dashboard.html", "http://127.0.0.1:3000/asset-groups",
            "http://127.0.0.1:8085/", f"http://127.0.0.1:8080/projects/{config['project_uuid']}/home"]
    urls.extend(dashboard_urls(config["project_uuid"]))
    if open_tabs:
        for url in urls:
            if url == urls[3]:
                open_project(url, STATE, lambda target: command("xdg-open", target, timeout=15))
            else:
                command("xdg-open", url)
    print("Lesson ready (historical generated demo, not live). Both Lightdash lesson dashboards verified.")
    print("\n".join(urls))


def stop(processes):
    companion = processes.get("companion")
    if companion and matches(companion):
        # Retain exact identities of its existing descendants before asking the
        # server to close them. A slow child cannot become an unrecorded orphan.
        pending = {companion["pid"]}
        while pending:
            children = set()
            for path in Path("/proc").glob("[0-9]*/stat"):
                try:
                    parent = int(path.read_text().rsplit(")", 1)[1].split()[1])
                    pid = int(path.parent.name)
                    if parent in pending:
                        processes[f"companion-child-{pid}"] = record(pid)
                        children.add(pid)
                except (OSError, ValueError):
                    continue
            pending = children
        if not matches(companion):
            raise ValueError("Companion identity changed during child capture; no signal sent")
        save(STATE / "processes.json", processes)
    # pidfd anchors each individual process against PID reuse. Only SIGTERM.
    names = ["companion"] + [name for name in processes if name.startswith("companion-child-")]
    for name in names + ["studio", "lightdash", "trino", "minio"]:
        value = processes.get(name)
        if not value or not matches(value):
            continue
        try:
            descriptor = pidfd_call("pidfd_open", value["pid"], 0)
        except ProcessLookupError:
            continue
        try:
            if matches(value):
                pidfd_call("pidfd_send_signal", descriptor, signal.SIGTERM, None, 0)
        finally:
            os.close(descriptor)
        deadline = time.monotonic() + 15
        while matches(value) and time.monotonic() < deadline:
            time.sleep(.1)
        if matches(value):
            raise ValueError(f"{name} did not stop gracefully; not escalating")
        processes.pop(name)
        save(STATE / "processes.json", processes)
    cluster_path = STATE / "cluster.json"
    if cluster_path.exists():
        serving_stack.local_docker()
        expected = json.loads(private_file(cluster_path))["id"]
        actual = serving_stack.output("docker", "inspect", "k3d-sandbox-server-0",
                                      "--format", "{{.Id}}").strip()
        owner = serving_stack.output("docker", "inspect", "k3d-sandbox-server-0", "--format",
                                     '{{index .Config.Labels "de-for-fun.owner"}}').strip()
        if actual != expected or owner != serving_stack.OWNER:
            raise ValueError("Sandbox identity changed; no cluster stop performed")
        serving_stack.loopback_endpoint()
        command("k3d", "cluster", "stop", "sandbox")
        cluster_path.unlink()
    print("Stopped only recorded lesson processes/confirmed lesson sandbox. Supabase and data retained.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("start", "stop", "rebuild", "setup", "key", "check"))
    parser.add_argument("--studio", type=Path)
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--no-open", action="store_true")
    args = parser.parse_args()
    try:
        if STATE.is_relative_to(ROOT) or STATE.is_relative_to("/tmp") or STATE.is_symlink():
            raise ValueError("LESSON_STATE_DIR must be persistent, private and outside the repository")
        STATE.mkdir(parents=True, mode=0o700, exist_ok=True)
        info = STATE.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Lesson state directory must be owned by you, mode 0700")
        with (STATE / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            config_path = STATE / "config.json"
            processes = json.loads(private_file(STATE / "processes.json")) if (STATE / "processes.json").exists() else {}
            if args.action == "stop":
                stop(processes)
            elif args.action == "setup":
                from scripts import lesson_release
                if config_path.exists():
                    raise ValueError("Setup already exists; edit private config explicitly, never overwrite release identity")
                if not all((args.studio, args.snapshot, args.manifest)):
                    raise ValueError("Setup requires --studio, --snapshot and --manifest absolute paths")
                paths = {name: str(getattr(args, name).resolve(strict=True))
                         for name in ("studio", "snapshot", "manifest")}
                if not (Path(paths["studio"]) / "lesson_studio/serve.mjs").is_file():
                    raise ValueError("Studio checkout must contain lesson_studio/serve.mjs")
                save(config_path, {**paths, "release": lesson_release.EXISTING,
                                  "source_hashes": {paths[name]: lesson_release.digest(paths[name])
                                                    for name in ("snapshot", "manifest")}})
                print(f"Saved explicit historical demo configuration: {config_path}")
            elif args.action == "key":
                key = getpass.getpass("Lightdash personal API key (never echoed): ").strip()
                if not key or any(char.isspace() for char in key):
                    raise ValueError("Expected raw key only")
                path = STATE / "lightdash-api-key"
                descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(descriptor, "w") as stream:
                    stream.write(key)
                print("Saved private API key. No account/password created.")
            else:
                if not config_path.exists():
                    raise ValueError("Run just lesson-setup STUDIO SNAPSHOT MANIFEST first; see docs/lesson.md")
                config = json.loads(private_file(config_path))
                if args.action == "check":
                    from scripts import lesson_release
                    lesson_release.verify(config["release"])
                    print("Read-only release checks passed; no service, auth or browser changes")
                elif args.action == "rebuild":
                    build_release(config)
                    print("Fresh isolated release built. Previous release retained. "
                          "Run lesson; existing Lightdash warehouse may need explicit schema selection.")
                else:
                    start(config, processes, not args.no_open)
    except Exception:
        # Third-party failures may contain secrets. Never dump their exceptions/output.
        error = sys.exception()
        message = str(error) if type(error) is ValueError else (
            "Prerequisite/action failed safely; see docs/lesson.md. Third-party output suppressed.")
        print(message, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
