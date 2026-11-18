"""Guarded 0.1575.0 command surface; no install or implicit user context."""

import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit
from uuid import UUID

import yaml

from src.lightdash_content import require_chart_references


ROOT = Path(__file__).resolve().parent.parent
VERSION = "0.1575.0"
NODE_VERSION = "22.23.5"
LESSON_MODELS = ("mtt_arena_bottlenecks", "mtt_dynamic_pricing",
                 "mtt_merchant_sentiment", "mtt_ai_slas")


def stage_project(root, project):
    """Copy source only; lower column config.meta for dbt 1.9, not saved artifacts."""
    project.mkdir()
    for name in ("dbt_project.yml", "profiles.yml"):
        shutil.copyfile(root / "dbt_project" / name, project / name)
    for name in ("models", "macros", "tests"):
        shutil.copytree(root / "dbt_project" / name, project / name)
    for path in (project / "models").rglob("*.yml"):
        source = yaml.safe_load(path.read_text())
        changed = False
        for model in (source or {}).get("models", []):
            for column in model.get("columns", []):
                config = column.get("config", {})
                if "meta" in config:
                    if "meta" in column:
                        raise ValueError("Ambiguous column metadata; compatibility staging refused.")
                    column["meta"] = config.pop("meta")
                    if not config:
                        column.pop("config")
                    changed = True
        if changed:
            path.write_text(yaml.safe_dump(source, sort_keys=False))


def local_node(root):
    binary = root / f"lightdash/.tools/node-v{NODE_VERSION}-linux-x64/bin/node"
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise ValueError(f"Provision the isolated Node {NODE_VERSION} runtime; no PATH fallback.")
    with binary.open("rb") as source:
        checksum = hashlib.file_digest(source, "sha256").hexdigest()
    if checksum != "2f822d544601dfff107f57d945b649d15c5bf6302595735a6bd9cdc7ee9669bd":
        raise ValueError("Isolated Linux x64 Node runtime checksum mismatch.")
    return binary


def compatible_dbt(expected=None):
    """Metadata/launcher gate only, not compiler certification or dbt execution."""
    message = ("Deploy blocked: use the isolated locked dbt-core 1.9.11/Trino "
               "1.9.3 environment; supported stable Core range is 1.4–1.9. "
               "Cloud CLI substitution and unsupported-version fallback are forbidden.")
    try:
        core = metadata.distribution("dbt-core")
        if (not re.fullmatch(r"1\.[4-9]\.\d+", core.version)
                or (expected is not None and core.version != expected)):
            raise ValueError(message)
        if expected is not None and metadata.version("dbt-trino") != "1.9.3":
            raise ValueError(message)
        entries = [entry for entry in core.entry_points
                   if entry.group == "console_scripts" and entry.name == "dbt"]
        if len(entries) != 1 or entries[0].value != "dbt.cli.main:cli":
            raise ValueError(message)
        # uv prepends this environment's bin directory. Refuse a replaced Cloud
        # launcher even if dbt-core metadata is still installed alongside it.
        binary = Path(sys.executable).parent / "dbt"
        launcher = binary.read_text()
        if (not os.access(binary, os.X_OK)
                or "from dbt.cli.main import cli" not in launcher
                or "sys.exit(cli())" not in launcher):
            raise ValueError(message)
    except (metadata.PackageNotFoundError, OSError, UnicodeError):
        raise ValueError(message) from None
    return binary.parent


def owned_command(argv, *, timeout, **kwargs):
    """Linux/POSIX: retain the unreaped leader as the owned group ID anchor."""
    process = subprocess.Popen(argv, start_new_session=True, **kwargs)
    try:
        deadline = time.monotonic() + timeout
        while os.waitid(os.P_PID, process.pid,
                        os.WEXITED | os.WNOHANG | os.WNOWAIT) is None:
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(argv, timeout)
            time.sleep(0.05)
    finally:
        # Also clean descendants when the leader exits first, or on interruption.
        # Do not reap the leader before killpg: its PID must not be reused.
        original_error = sys.exception()
        interrupted = None
        # Defer OS cancellation through escalation, quiescence and leader reaping.
        previous_mask = signal.pthread_sigmask(
            signal.SIG_BLOCK, {signal.SIGINT, signal.SIGTERM})
        try:
            try:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    time.sleep(0.25)
                except KeyboardInterrupt as error:
                    # Also tolerate an already-dispatched interrupt at the
                    # grace boundary; escalation must still precede reaping.
                    interrupted = error
                os.killpg(process.pid, signal.SIGKILL)
                # SIGKILL delivery is asynchronous. Wait for owned members to stop
                # before callers remove their staged project (zombies cannot write).
                deadline = time.monotonic() + 2
                while True:
                    running = False
                    for stat in Path("/proc").glob("[0-9]*/stat"):
                        try:
                            fields = stat.read_text().rsplit(")", 1)[1].split()
                        except (FileNotFoundError, ProcessLookupError):
                            continue
                        if int(fields[2]) == process.pid and fields[0] not in ("Z", "X"):
                            running = True
                            break
                    if not running:
                        break
                    if time.monotonic() >= deadline:
                        raise OSError("Owned process group did not stop within cleanup bound.")
                    time.sleep(0.01)
            except ProcessLookupError:
                pass
            finally:
                process.wait(timeout=2)
        finally:
            # Pending signals are delivered on unmask. Do not let a second
            # cancellation replace the original error or an actual cleanup failure.
            active_error = sys.exception()
            try:
                signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)
            except KeyboardInterrupt as error:
                if active_error is None:
                    interrupted = error
        if interrupted is not None and original_error is None:
            raise interrupted
    return subprocess.CompletedProcess(argv, process.returncode)


def local_cli(root):
    package = root / "lightdash/node_modules/@lightdash/cli"
    binary = root / "lightdash/node_modules/.bin/lightdash"
    try:
        metadata = json.loads((package / "package.json").read_text())
        if not isinstance(metadata, dict):
            raise ValueError("Local CLI package metadata must be an object.")
        if metadata.get("name") != "@lightdash/cli" or metadata.get("version") != VERSION:
            raise ValueError(f"Provision project-local @lightdash/cli exactly {VERSION}.")
        entry = metadata["bin"]
        if isinstance(entry, dict):
            entry = entry["lightdash"]
        if not isinstance(entry, str):
            raise ValueError("Local CLI package entry point must be a string.")
        expected = (package / entry).resolve()
        if not expected.is_relative_to(package.resolve()):
            raise ValueError("Local CLI entry point escapes its package.")
        if binary.resolve(strict=True) != expected or not os.access(binary, os.X_OK):
            raise ValueError("Local CLI binary does not match its package metadata.")
    except (OSError, KeyError, TypeError, json.JSONDecodeError):
        raise ValueError(f"Provision project-local @lightdash/cli exactly {VERSION}; no global fallback.") from None
    return binary


def deploy_config(env):
    required = ("LIGHTDASH_URL", "LIGHTDASH_PROJECT", "LIGHTDASH_API_KEY")
    if any(not env.get(key, "").strip() for key in required):
        raise ValueError("Deploy requires explicit LIGHTDASH_URL, LIGHTDASH_PROJECT and LIGHTDASH_API_KEY.")
    try:
        url = urlsplit(env["LIGHTDASH_URL"])
        if (url.scheme not in ("http", "https") or not url.hostname
                or url.username or url.password or url.query or url.fragment):
            raise ValueError
        UUID(env["LIGHTDASH_PROJECT"])
    except ValueError:
        raise ValueError("Deploy requires an HTTP(S) URL without credentials/query/fragment and a project UUID.") from None
    return {key: env[key] for key in required}


def run(args, root=ROOT, env=None, *, release=None):
    env = dict(os.environ if env is None else env)
    if args == ["lint"]:
        result = subprocess.run(
            ["uv", "run", "--offline", "--no-sync", "python", "-m", "unittest",
             "src.test_lightdash_compatibility", "-v"],
            cwd=root, env=env, check=False,
        )
        if result.returncode:
            return 1
        require_chart_references(root / "lightdash")
        print("References resolved; exact-version schema/field validation still required.")
        return 0
    if args == ["upload"]:
        require_chart_references(root / "lightdash")
        raise ValueError("Publication blocked: 0.1575.0 content shape and compiled field readiness are not validated.")
    if args != ["deploy", "--target", "trino"]:
        raise ValueError("Unsupported command/arguments. Use lint, upload (blocked), or deploy --target trino. Download, preview, stop-preview and config are unsupported.")

    config = deploy_config(env)
    binary = local_cli(root)  # Metadata only: even `--version` can touch user config.
    dbt_bin = compatible_dbt(expected="1.9.11")
    if dbt_bin != root / "lightdash/dbt/.venv/bin":
        raise ValueError("Deploy requires the isolated locked lightdash/dbt environment; no environment fallback.")
    node = local_node(root)
    with tempfile.TemporaryDirectory(prefix="lightdash-", dir="/tmp/opencode") as directory:
        work = Path(directory)
        project = work / "dbt_project"
        # Old getDbtContext ignores DBT_TARGET_PATH; stage source, never saved outputs.
        if release is None:
            stage_project(root, project)
        else:
            # Same source-only isolation for lesson releases; never inherit /tmp artifacts.
            from scripts.lesson_release import stage
            stage(root, project, release)
        home = work / "home"
        home.mkdir()
        child_env = {
            key: value for key, value in env.items()
            if not key.startswith(("LIGHTDASH_", "DBT_", "NODE_", "UV_"))
        }
        child_env.update(config)
        child_env.update({
            "PATH": str(node.parent) + os.pathsep + str(dbt_bin) + os.pathsep + env.get("PATH", ""),
            "HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config"),
            "DBT_TARGET_PATH": str(project / "target"),
            "DBT_LOG_PATH": str(work / "logs"),
            "DBT_SEND_ANONYMOUS_USAGE_STATS": "false",
            "UV_PROJECT_ENVIRONMENT": str(root / "lightdash/dbt/.venv"),
            "UV_NO_CONFIG": "true", "UV_PYTHON_DOWNLOADS": "never",
        })
        try:
            result = owned_command(
                ["uv", "run", "--offline", "--no-sync", "--project",
                 str(root / "lightdash/dbt"), str(node), str(binary), "deploy",
                  "--project-dir", str(project), "--profiles-dir", str(project),
                  "--target", "trino", "--use-dbt-list", "false"]
                 # Base models have no declared dimensions. Lesson explores are
                 # the four metric-bearing marts, not ingestion/internal tables.
                 + (["--select", *LESSON_MODELS] if release is not None else []),
                cwd=root, env=child_env, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=300,
            )
        except (OSError, subprocess.TimeoutExpired, KeyboardInterrupt):
            raise ValueError("Deploy failed or timed out; remote schema may be partially changed. Raw CLI output suppressed to protect secrets.") from None
        if result.returncode:
            raise ValueError("Deploy failed; remote schema may be partially changed. Raw CLI output suppressed to protect secrets.")
    print("Schema deploy command completed; this is not content publication or warehouse query verification.")
    return 0


def sync_lesson(config_path):
    """Explicit lesson-only bootstrap/sync, retaining the existing CLI guards."""
    import fcntl
    with (config_path.parent / "lightdash.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _sync_lesson(config_path)


def _sync_lesson(config_path):
    from scripts.lesson import private_file, save
    from scripts.lesson_release import identity, verify
    from urllib.request import Request, build_opener, HTTPRedirectHandler

    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    config = json.loads(private_file(config_path).decode())
    release = config["release"]
    schema = identity(release)["analytics"]
    key = private_file(config_path.parent / "lightdash-api-key").decode().strip()
    if not key or any(char.isspace() for char in key):
        raise ValueError("Supply a raw API key with just lesson-key; no login/password automation")
    # Tool gates precede any remote mutation, including first-run project creation.
    local_cli(ROOT)
    local_node(ROOT)
    if compatible_dbt(expected="1.9.11") != ROOT / "lightdash/dbt/.venv/bin":
        raise ValueError("Use the isolated locked lightdash/dbt environment")
    from scripts import serving_stack
    serving_stack.verify_target(config_path.parent / "kubeconfig")
    verify(release)
    opener = build_opener(NoRedirect)

    def api(path, body=None):
        request = Request("http://127.0.0.1:8080/api/v1/" + path,
                          data=json.dumps(body).encode() if body is not None else None,
                          headers={"Authorization": "ApiKey " + key, "Content-Type": "application/json"})
        try:
            with opener.open(request, timeout=20) as response:
                return json.load(response)["results"]
        except Exception:
            raise ValueError("Lightdash API failed; check first login/API key. Response suppressed.") from None

    health = api("health")
    if health.get("version") != VERSION or health.get("healthy") is not True:
        raise ValueError("Unexpected/unhealthy Lightdash server; no project mutation")
    projects = api("org/projects")
    matches = [project for project in projects if project["name"] == "DE for Fun"]
    if len(matches) > 1:
        raise ValueError("Duplicate DE for Fun projects; resolve explicitly before syncing")
    known = config.get("project_uuid")
    if known and (len(matches) != 1 or matches[0]["projectUuid"] != known):
        raise ValueError("Persisted DE for Fun UUID does not match the server; refusing replacement")
    if not matches:
        # A failed response may still have created the project. The next invocation
        # always lists exact-name matches again; it never retries POST blindly.
        api("org/projects", {
            "name": "DE for Fun", "type": "DEFAULT", "dbtVersion": "v1.9",
            "dbtConnection": {"type": "none", "target": "trino"},
            "warehouseConnection": {"type": "trino", "host": "trino", "port": 8081,
                                    "dbname": "hive", "schema": schema, "http_scheme": "http",
                                    "user": "lesson_release", "password": ""},
        })
        matches = [project for project in api("org/projects") if project["name"] == "DE for Fun"]
        if len(matches) != 1:
            raise ValueError("Project creation identity uncertain; inspect Lightdash, do not retry blindly")
    uuid = str(UUID(matches[0]["projectUuid"]))
    config["project_uuid"] = uuid
    save(config_path, config)  # Persist before compile/sync, including partial failure.
    project = api(f"projects/{uuid}")
    warehouse = project["warehouseConnection"]
    if any(warehouse.get(k) != v for k, v in {
        "type": "trino", "host": "trino", "port": 8081, "dbname": "hive", "schema": schema
    }.items()):
        raise ValueError("Existing project warehouse differs. In Lightdash settings select "
                         f"trino:8081 / hive / {schema}; no unrelated warehouse overwritten.")
    signature = hashlib.sha256(json.dumps({
        "release": release,
        "source": [(str(path.relative_to(ROOT)), hashlib.sha256(path.read_bytes()).hexdigest())
                   for path in sorted(
                       [ROOT / "dbt_project" / name for name in ("dbt_project.yml", "profiles.yml")]
                       + [path for folder in ("models", "macros", "tests")
                          for path in (ROOT / "dbt_project" / folder).rglob("*") if path.is_file()])],
    }, sort_keys=True).encode()).hexdigest()
    if config.get("lightdash_sync") != signature:
        env = dict(os.environ, LIGHTDASH_URL="http://127.0.0.1:8080",
                   LIGHTDASH_PROJECT=uuid, LIGHTDASH_API_KEY=key)
        run(["deploy", "--target", "trino"], env=env, release=release)
        config["lightdash_sync"] = signature
        save(config_path, config)
    print("DE for Fun identity/warehouse checked; schema sync current. No content published.")


def main():
    # Route external termination through the same owned-process cleanup as Ctrl-C.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        if len(sys.argv) == 3 and sys.argv[1] == "lesson-sync":
            sync_lesson(Path(sys.argv[2]).resolve())
            return 0
        return run(sys.argv[1:])
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    except OSError:
        print("Local source/tooling unavailable; no successful deploy established.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
