"""Loopback-only, read-only snapshot evidence API. See docs/evidence-dashboard.md."""

import argparse
from datetime import datetime, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import threading
from urllib.parse import unquote, urlsplit

import duckdb


ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "http://127.0.0.1:4173"
MAX_RESPONSE = 2 * 1024 * 1024
QUERY_SECONDS = 3
DOCS_FILES = {"index.html": "text/html; charset=utf-8",
              "manifest.json": "application/json", "catalog.json": "application/json"}


def docs_artifact(root, filename):
    """Open only regular allowlisted artifacts, without following any symlinks."""
    if filename not in DOCS_FILES:
        raise FileNotFoundError()
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in ("dbt_project", "target"):
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError("Not a regular docs artifact")
            return os.fdopen(fd, "rb")
        except Exception:
            os.close(fd)
            raise
    finally:
        os.close(directory)


def missing_docs(root):
    missing = []
    for filename in DOCS_FILES:
        try:
            with docs_artifact(root, filename):
                pass
        except OSError:
            missing.append(f"dbt_project/target/{filename}")
    return missing


def now():
    return datetime.now(timezone.utc).isoformat()


class APIError(Exception):
    def __init__(self, status, code):
        self.status, self.code = status, code


def quoted(value):
    # Manifest identifiers are data, never SQL expressions (including relation_name).
    if not isinstance(value, str) or not value or len(value) > 256:
        raise APIError(422, "invalid_relation")
    return '"' + value.replace('"', '""') + '"'


def reachable(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.2):
            return True
    except OSError:
        return False


def lightdash_config(url, project, dashboard):
    if not url:
        return {"url": None, "project": None, "dashboard": None,
                "missing_prerequisites": ["configured_loopback_url", "project", "dashboard"]}
    try:
        parsed = urlsplit(url)
        if (any(ord(char) < 33 or char == "\\" for char in url)
                or parsed.scheme not in ("http", "https")
                or parsed.hostname not in ("127.0.0.1", "localhost", "::1")
                or parsed.username is not None or parsed.password is not None
                or parsed.query or parsed.fragment or parsed.path not in ("", "/")):
            raise ValueError()
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        if not 1 <= port <= 65535:
            raise ValueError()
    except ValueError:
        raise ValueError("Lightdash requires an HTTP(S) loopback base URL without credentials/query") from None
    for value in (project, dashboard):
        if value and not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
            raise ValueError("Invalid Lightdash project/dashboard identifier")
    return {"url": url.rstrip("/"), "project": project or None,
            "dashboard": dashboard or None,
            "missing_prerequisites": [name for name, value in
                                      (("project", project), ("dashboard", dashboard)) if not value]}


class Evidence:
    def __init__(self, root=ROOT, snapshot=None, manifest=None, label="saved local snapshot",
                 runtime_db=None, lightdash_url="", lightdash_project="", lightdash_dashboard="",
                 graceful_shutdown=False):
        self.root = Path(root).resolve()
        self.snapshot = Path(snapshot or self.root / "dbt_project/target/dev.duckdb").resolve()
        self.manifest_path = Path(manifest or self.root / "dbt_project/target/manifest.json").resolve()
        self.label = label[:160]
        self.loaded_at = now()
        self.token = secrets.token_urlsafe(32)
        self.dagster_home = self.root / "dbt_project/target" / ("evidence-dagster-" + secrets.token_hex(8))
        self.query_lock = threading.Lock()
        self.service_lock = threading.Lock()
        self.processes = {}
        self.process_groups = {}
        self.closing = False
        self.graceful_shutdown = graceful_shutdown
        self.runtime_db = Path(runtime_db).resolve() if runtime_db else None
        if self.runtime_db and (not self.runtime_db.is_relative_to(self.root / "dbt_project/target")
                                or self.runtime_db == self.snapshot):
            raise ValueError("Dagster runtime DB must be separate and inside this worktree's dbt_project/target")
        self.lightdash = lightdash_config(lightdash_url, lightdash_project, lightdash_dashboard)
        try:
            raw = self.manifest_path.read_bytes()
            if len(raw) > 32 * 1024 * 1024:
                raise ValueError()
            self.manifest = json.loads(raw)
            self.manifest_hash = hashlib.sha256(raw).hexdigest()
        except (OSError, ValueError):
            raise ValueError("Readable valid manifest required (maximum 32 MiB)") from None
        self.nodes = self.manifest.get("nodes", {})
        self.models = {key: value for key, value in self.nodes.items()
                       if value.get("resource_type") == "model"
                       and value.get("config", {}).get("materialized") != "ephemeral"}
        self.sources = self.manifest.get("sources", {})

    def provenance(self):
        return {
            "label": self.label, "mode": "saved_snapshot_read_only", "snapshot_path": str(self.snapshot),
            "snapshot_exists": self.snapshot.is_file(),
            "snapshot_modified_at": (datetime.fromtimestamp(self.snapshot.stat().st_mtime, timezone.utc).isoformat()
                                     if self.snapshot.is_file() else None),
            "snapshot_build_provenance": "unknown", "snapshot_built_from_manifest": "unknown",
            "manifest_path": str(self.manifest_path), "manifest_sha256": self.manifest_hash,
            "manifest_generated_at": self.manifest.get("metadata", {}).get("generated_at"),
            "manifest_loaded_at": self.loaded_at,
            "warning": "Saved snapshot; current source and manifest may differ. File mtime is not a build time.",
        }

    def source_sql(self, node):
        relative = node.get("original_file_path", "")
        path = (self.root / "dbt_project" / relative).resolve()
        base = self.root / "dbt_project/models"
        if not path.is_relative_to(base) or path.suffix != ".sql":
            return {"text": None, "path": relative, "status": "unavailable"}
        try:
            if path.stat().st_size > 256 * 1024:
                raise OSError()
            text = path.read_text()
            return {"text": text, "path": relative, "status": "current_worktree_source",
                    "sha256": hashlib.sha256(text.encode()).hexdigest(), "observed_at": now()}
        except (OSError, UnicodeError):
            return {"text": None, "path": relative, "status": "unavailable"}

    def model(self, model_id):
        if model_id not in self.models:
            raise APIError(404, "unknown_model")
        return self.models[model_id]

    def graph(self):
        all_nodes = {**self.sources, **self.models}
        return {
            "nodes": [{"id": key, "name": node.get("name"), "kind": node["resource_type"],
                       "schema": node.get("schema"), "identifier": node.get("alias", node.get("identifier")),
                       "queryable": key in self.models} for key, node in all_nodes.items()],
            "edges": [{"source": parent, "target": key}
                      for key, node in all_nodes.items()
                      for parent in node.get("depends_on", {}).get("nodes", []) if parent in all_nodes],
            "provenance": "manifest", "manifest_sha256": self.manifest_hash,
        }

    def detail(self, model_id):
        node = self.model(model_id)
        meta = {**node.get("config", {}).get("meta", {}), **node.get("meta", {})}
        tests = [{"id": key, "name": test.get("name"), "column_name": test.get("column_name"),
                  "test_metadata": test.get("test_metadata"), "path": test.get("original_file_path")}
                 for key, test in self.nodes.items()
                 if test.get("resource_type") == "test"
                 and model_id in test.get("depends_on", {}).get("nodes", [])]
        return {
            "id": model_id, "name": node.get("name"), "description": node.get("description", ""),
            "owner": meta.get("owner") or "not documented",
            "classification": meta.get("classification") or "not documented",
            "relation": {"schema": node.get("schema"), "identifier": node.get("alias", node.get("name"))},
            "source_sql": self.source_sql(node),
            "manifest_sql": {"raw": node.get("raw_code"), "compiled": node.get("compiled_code"),
                             "provenance": "loaded_manifest", "manifest_sha256": self.manifest_hash},
            "columns": [{**column,
                         "owner": column.get("meta", {}).get("owner") or "not documented",
                         "classification": column.get("meta", {}).get("classification") or "not documented"}
                        for column in node.get("columns", {}).values()], "tests": tests,
            "metadata_provenance": {"kind": "manifest_parsed_yaml", "patch_path": node.get("patch_path"),
                                    "manifest_sha256": self.manifest_hash,
                                    "note": "Metadata/tests are declarations, not test execution results."},
            "parents": node.get("depends_on", {}).get("nodes", []),
        }

    def observation(self, model_id):
        node = self.model(model_id)
        if not self.query_lock.acquire(blocking=False):
            raise APIError(429, "query_busy")
        connection = None
        timer = None
        try:
            if not self.snapshot.is_file():
                raise APIError(503, "missing_snapshot")
            connection = duckdb.connect(str(self.snapshot), read_only=True, config={
                "enable_external_access": "false", "autoload_known_extensions": "false",
                "autoinstall_known_extensions": "false", "threads": "1", "memory_limit": "128MB",
            })
            timer = threading.Timer(QUERY_SECONDS, connection.interrupt)
            timer.start()
            schema, identifier = node.get("schema"), node.get("alias", node.get("name"))
            relation = f"{quoted(schema)}.{quoted(identifier)}"
            # No source IDs, relation_name strings, raw SQL, or caller-selected identifiers.
            columns = connection.execute(f"DESCRIBE SELECT * FROM {relation}").fetchall()
            actual = [{"name": row[0], "type": row[1]} for row in columns]
            count = connection.execute(f"SELECT count(*) FROM {relation}").fetchone()[0]
            rows = connection.execute(f"SELECT * FROM {relation} LIMIT 50").fetchall()
            actual_names = {column["name"] for column in actual}
            sql = (self.source_sql(node).get("text") or "") + "\n" + (node.get("compiled_code") or "")
            freshness_refs = sorted(set(re.findall(r"\b(?:generated_at|latest_timestamp)\b", sql)))
            return {
                "id": model_id, "status": "ok", "row_count": count, "columns": actual,
                "rows": rows, "row_limit": 50, "order": "unspecified", "snapshot_label": self.label,
                "snapshot_build_provenance": "unknown",
                "schema_comparison": {
                    "documented_columns_missing": sorted(set(node.get("columns", {})) - actual_names),
                    "undocumented_snapshot_columns": sorted(actual_names - set(node.get("columns", {}))),
                    "freshness_sql_references_missing": sorted(set(freshness_refs) - actual_names),
                    "scope": "documented columns and generated_at/latest_timestamp references; not full SQL validation",
                },
            }
        except APIError:
            raise
        except duckdb.Error:
            # DuckDB errors can contain SQL, external URLs, credentials, and local paths.
            raise APIError(422, "snapshot_query_unavailable") from None
        finally:
            if timer:
                timer.cancel()
                timer.join()
            if connection:
                connection.close()
            self.query_lock.release()

    def service(self, name):
        port = {"dagster": 3000, "docs": 8085}[name]
        process = self.processes.get(name)
        owned = process is not None and process.poll() is None
        missing = []
        if name == "docs":
            missing = missing_docs(self.root)
        else:
            if not self.runtime_db:
                missing.append("explicit_separate_dagster_runtime_db")
            if not (self.root / "dbt_project/target/manifest.json").is_file():
                missing.append("dbt_project/target/manifest.json")
        return {"name": name, "url": f"http://127.0.0.1:{port}", "reachable": reachable(port),
                "owned": owned, "state": "running" if owned else ("exited" if process else "not_started"),
                "missing_prerequisites": missing,
                "runtime_database": str(self.runtime_db) if name == "dagster" and self.runtime_db else None,
                "runtime_differs_from_snapshot": name == "dagster",
                "note": ("Separate runtime DB; existing schedules default stopped. No rebuild requested."
                         if name == "dagster" else "dbt docs UI via guarded artifacts only; no generation.")}

    def services(self):
        lightdash = dict(self.lightdash)
        lightdash.update(name="lightdash", owned=False, state="external",
                         reachable=False, reachability_scope="TCP only, not authentication/project verification")
        if lightdash["url"]:
            parsed = urlsplit(lightdash["url"])
            try:
                # Config only permits literal loopback or localhost; never follow redirects.
                host = "::1" if parsed.hostname == "::1" else "127.0.0.1"
                with socket.create_connection((host, parsed.port or
                                                (443 if parsed.scheme == "https" else 80)), timeout=0.2):
                    lightdash["reachable"] = True
            except OSError:
                pass
            if lightdash["project"] and lightdash["dashboard"]:
                lightdash["dashboard_url"] = (f'{lightdash["url"]}/projects/{lightdash["project"]}'
                                             f'/dashboards/{lightdash["dashboard"]}')
        return {"dagster": self.service("dagster"), "docs": self.service("docs"), "lightdash": lightdash}

    def start(self, name):
        if name not in ("dagster", "docs"):
            raise APIError(404, "unknown_service")
        with self.service_lock:
            if self.closing:
                raise APIError(503, "server_closing")
            process = self.processes.get(name)
            if process is not None and process.poll() is not None:
                self.stop_owned(name)
            state = self.service(name)
            if state["owned"]:
                return state
            if state["reachable"]:
                raise APIError(409, "port_in_use_unowned")
            if state["missing_prerequisites"]:
                raise APIError(409, "missing_artifacts" if name == "docs" else "missing_prerequisites")
            env = os.environ.copy()
            if name == "dagster":
                # Fresh instance storage cannot inherit a previously enabled schedule.
                home = self.dagster_home
                home.mkdir(parents=True, exist_ok=True)
                env.update(DUCKDB_PATH=str(self.runtime_db), DAGSTER_HOME=str(home))
                # The saved lesson manifest can predate current models/tests. Parse
                # separately so Dagster's asset graph matches dbt execution events.
                target = home / "dbt-target"
                try:
                    subprocess.run(
                        ["uv", "run", "--offline", "--no-sync", "dbt", "parse",
                         "--project-dir", "dbt_project", "--profiles-dir", "dbt_project",
                         "--target-path", str(target)],
                        cwd=self.root, env=env, check=True, timeout=120,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    )
                except (OSError, subprocess.SubprocessError):
                    raise APIError(503, "dagster_manifest_parse_failed") from None
                env["DAGSTER_DBT_MANIFEST_PATH"] = str(target / "manifest.json")
                argv = ["uv", "run", "dagster", "dev", "-h", "127.0.0.1", "-p", "3000",
                        "-f", "src/orchestration/definitions.py"]
            else:
                argv = ["uv", "run", "python", "src/evidence_server.py", "--serve-docs",
                        "--port", "8085"]
            try:
                self.processes[name] = subprocess.Popen(
                    argv, cwd=self.root, env=env, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                self.process_groups[name] = self.processes[name].pid
            except OSError:
                raise APIError(503, "service_start_failed") from None
            return self.service(name)

    def stop_owned(self, name):
        # Called under service_lock. Group ownership survives an exited/reaped leader.
        group = self.process_groups.get(name)
        process = self.processes.get(name)
        if group is not None:
            try:
                os.killpg(group, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
            finally:
                # wait() only waits for the leader, not its surviving descendants.
                if not self.graceful_shutdown:
                    try:
                        os.killpg(group, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
            process.wait(timeout=3)
            del self.process_groups[name]
            del self.processes[name]

    def close(self):
        # Never adopt/kill a port's occupant. A concurrent start cannot escape cleanup.
        with self.service_lock:
            self.closing = True
            for name in list(self.process_groups):
                self.stop_owned(name)


class DocsHandler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def log_message(self, *_):
        pass

    def do_GET(self):
        hosts = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
        if self.headers.get_all("Host", []) not in ([host] for host in hosts):
            return self.send_error(403)
        origins = self.headers.get_all("Origin", [])
        allowed_origins = {ORIGIN, *(f"http://{host}" for host in hosts)}
        if origins and (len(origins) != 1 or origins[0] not in allowed_origins):
            return self.send_error(403)
        try:
            parsed = urlsplit(self.path)
        except ValueError:
            return self.send_error(404)
        if (parsed.scheme or parsed.netloc or parsed.fragment
                or any(ord(char) < 33 for char in self.path)):
            return self.send_error(404)
        filename = "index.html" if parsed.path == "/" else parsed.path.removeprefix("/")
        try:
            artifact = docs_artifact(self.server.root, filename)
        except OSError:
            return self.send_error(404)
        with artifact:
            try:
                self.send_response(200)
                self.send_header("Content-Type", DOCS_FILES[filename])
                self.send_header("Content-Length", str(os.fstat(artifact.fileno()).st_size))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                shutil.copyfileobj(artifact, self.wfile)
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                pass


class DocsServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, root=ROOT):
        if address[0] != "127.0.0.1":
            raise ValueError("Only 127.0.0.1 binding is supported")
        self.root = Path(root).resolve()
        super().__init__(address, DocsHandler)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 8

    def __init__(self, address, evidence):
        if address[0] != "127.0.0.1":
            raise ValueError("Only 127.0.0.1 binding is supported")
        self.evidence = evidence
        # ponytail: eight concurrent HTTP handlers; a queue/pool only if real presenter load needs it.
        self.slots = threading.BoundedSemaphore(8)
        super().__init__(address, Handler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            request.close()
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class Handler(BaseHTTPRequestHandler):
    server_version = "Evidence/1"

    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def log_message(self, *_):
        pass  # No URLs, request tokens, subprocess logs, or profiles in access logs.

    def check(self, mutation=False):
        allowed_hosts = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
        if self.headers.get_all("Host", []) not in ([host] for host in allowed_hosts):
            raise APIError(403, "host_denied")
        origins = self.headers.get_all("Origin", [])
        if origins and origins != [ORIGIN]:
            raise APIError(403, "origin_denied")
        if mutation or self.path == "/api/session":
            if origins != [ORIGIN]:
                raise APIError(403, "origin_required")
        if mutation:
            tokens = self.headers.get_all("X-Evidence-Token", [])
            if len(tokens) != 1 or not secrets.compare_digest(tokens[0], self.server.evidence.token):
                raise APIError(403, "token_denied")

    def send_json(self, status, payload):
        body = json.dumps({"api_version": 1, "observed_at": now(), **payload},
                          default=str, allow_nan=False).encode()
        if len(body) > MAX_RESPONSE:
            status = 413
            body = json.dumps({"api_version": 1, "observed_at": now(),
                               "error": {"code": "response_too_large"}}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
        if self.headers.get("Origin") == ORIGIN:
            self.send_header("Access-Control-Allow-Origin", ORIGIN)
            self.send_header("Vary", "Origin")
        if self.command == "OPTIONS":
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Evidence-Token")
        self.end_headers()
        self.wfile.write(body)

    def run_request(self):
        try:
            self.check(self.command == "POST")
            evidence = self.server.evidence
            if self.command == "OPTIONS":
                return self.send_json(200, {"status": "ok"})
            if self.command == "POST":
                if self.headers.get("Content-Type") != "application/json":
                    raise APIError(415, "json_required")
                if self.headers.get("Transfer-Encoding") or self.headers.get_all("Content-Length", []) != ["2"]:
                    raise APIError(400, "empty_json_object_required")
                if self.rfile.read(2) != b"{}":
                    raise APIError(400, "empty_json_object_required")
                match = re.fullmatch(r"/api/services/(dagster|docs)/start", self.path)
                if not match:
                    raise APIError(404, "unknown_route")
                return self.send_json(200, {"service": evidence.start(match[1])})
            if self.path == "/api/health":
                payload = {"status": "ok", "snapshot_exists": evidence.snapshot.is_file()}
            elif self.path == "/api/session":
                payload = {"token": evidence.token}
            elif self.path == "/api/provenance":
                payload = {"provenance": evidence.provenance()}
            elif self.path == "/api/services":
                payload = {"services": evidence.services()}
            elif self.path == "/api/lineage":
                payload = evidence.graph()
            else:
                match = re.fullmatch(r"/api/models/([^/?]+)(/observation)?", self.path)
                if not match:
                    raise APIError(404, "unknown_route")
                model_id = unquote(match[1])
                payload = ({"observation": evidence.observation(model_id)} if match[2]
                           else {"model": evidence.detail(model_id)})
            self.send_json(200, payload)
        except APIError as error:
            self.send_json(error.status, {"error": {"code": error.code}})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        except Exception:
            self.send_json(500, {"error": {"code": "internal_error"}})

    do_GET = run_request
    do_POST = run_request
    do_OPTIONS = run_request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=4174)
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--label", default="saved local snapshot")
    parser.add_argument("--dagster-runtime-db", type=Path)
    parser.add_argument("--graceful-shutdown", action="store_true",
                        help="Never escalate owned service shutdown beyond SIGTERM")
    parser.add_argument("--serve-docs", action="store_true",
                        help="Serve only existing dbt docs UI artifacts on loopback (no API)")
    args = parser.parse_args()
    if args.serve_docs:
        if missing_docs(ROOT):
            parser.error("Existing regular index.html, manifest.json and catalog.json required")
        with DocsServer(("127.0.0.1", args.port)) as server:
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
        return
    evidence = Evidence(snapshot=args.snapshot, manifest=args.manifest, label=args.label,
                         runtime_db=args.dagster_runtime_db, graceful_shutdown=args.graceful_shutdown,
                        lightdash_url=os.getenv("EVIDENCE_LIGHTDASH_URL", ""),
                        lightdash_project=os.getenv("EVIDENCE_LIGHTDASH_PROJECT", ""),
                        lightdash_dashboard=os.getenv("EVIDENCE_LIGHTDASH_DASHBOARD", ""))
    server = Server(("127.0.0.1", args.port), evidence)
    print(f"Evidence API: http://127.0.0.1:{server.server_port} (saved snapshot, read-only)", flush=True)
    def terminate(_signum, _frame):
        raise KeyboardInterrupt()

    signal.signal(signal.SIGTERM, terminate)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        evidence.close()


if __name__ == "__main__":
    main()
