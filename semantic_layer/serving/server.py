"""
metricflow-server: a small, self-hosted serving layer for the dbt Semantic Layer.

It wraps the public MetricFlow CLI (`mf query`, `mf list ...`) via subprocess,
caches results in Redis, and exposes:

  REST (port SERVING_PORT, default 8080)
    GET  /health                       - liveness / readiness (no auth)
    GET  /metrics                      - metrics defined in the semantic manifest
    GET  /dimensions[?metrics=a,b]     - all dimensions, or those valid for given metrics
    GET  /saved-queries                - saved queries from the manifest
    POST /saved-queries/{name}/run     - execute a saved query
    POST /query                        - run a metric query (JSON columns + rows)
    POST /admin/refresh                - hot-reload the semantic manifest

  MCP (same app, also served on MCP_PORT, default 8081)
    GET  /mcp                          - server info / tool catalog
    POST /mcp                          - JSON-RPC 2.0 MCP handler (initialize,
                                         tools/list, tools/call, ping)

All endpoints except /health require `Authorization: Bearer <API_KEY>`.
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import hmac
import json
import logging
import os
import re
import shutil
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional, Union

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, field_validator

try:  # Redis is optional - the server runs fine without it.
    import redis.asyncio as aioredis
except ImportError:  # pragma: no cover
    aioredis = None

# -----------------------------------------------------------------------------
# Configuration
# -----------------------------------------------------------------------------


def _env_bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


API_KEY = os.getenv("API_KEY", "").strip()
DBT_PROJECT_SRC = Path(os.getenv("DBT_PROJECT_SRC", "/dbt/project"))
MF_WORKDIR = Path(os.getenv("MF_WORKDIR", "/app/mf_project"))
MANIFEST_DIR = Path(os.getenv("MANIFEST_DIR", "/manifest"))
DBT_PROFILES_DIR = os.getenv("DBT_PROFILES_DIR", "/dbt/profiles")
DBT_WAREHOUSE = os.getenv("DBT_WAREHOUSE", "duckdb").strip().lower()
REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0").strip()
CACHE_ENABLED = _env_bool("CACHE_ENABLED", True) and bool(REDIS_URL)
CACHE_TTL_SECONDS = int(os.getenv("CACHE_TTL_SECONDS", "3600"))
MF_QUERY_TIMEOUT = int(os.getenv("MF_QUERY_TIMEOUT_SECONDS", "300"))
MANIFEST_POLL_INTERVAL = int(os.getenv("MANIFEST_POLL_INTERVAL", "30"))
MAX_ROWS = int(os.getenv("MAX_RESULT_ROWS", "50000"))
SERVING_PORT = int(os.getenv("SERVING_PORT", "8080"))
MCP_PORT = int(os.getenv("MCP_PORT", "8081"))
# DuckDB allows a single writer process per file, so serialize queries there.
_default_concurrency = "1" if DBT_WAREHOUSE == "duckdb" else "4"
MAX_CONCURRENT_QUERIES = int(os.getenv("MAX_CONCURRENT_QUERIES", _default_concurrency))

MANIFEST_NAME = "semantic_manifest.json"
CACHE_PREFIX = "mf:"
SERVER_NAME = "dbt-semantic-layer-selfhosted"
SERVER_VERSION = "1.0.0"
MCP_PROTOCOL_VERSIONS = ["2025-06-18", "2025-03-26", "2024-11-05"]

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s [metricflow-server] %(message)s",
)
log = logging.getLogger("metricflow-server")

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
# Metric / dimension / order-by identifiers: revenue, metric_time__month, -revenue
IDENT_RE = re.compile(r"^-?[A-Za-z_][A-Za-z0-9_]*$")
SAVED_QUERY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


# -----------------------------------------------------------------------------
# State
# -----------------------------------------------------------------------------


class State:
    manifest: Optional[dict] = None
    manifest_hash: Optional[str] = None
    manifest_loaded_at: Optional[float] = None
    manifest_source_mtime: Optional[float] = None
    reload_lock: asyncio.Lock
    query_sem: asyncio.Semaphore
    redis: Any = None
    dims_cache: dict[str, list[str]] = {}
    poll_task: Optional[asyncio.Task] = None


state = State()


# -----------------------------------------------------------------------------
# Helpers: subprocess / MetricFlow CLI
# -----------------------------------------------------------------------------


class MFError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _clean(text: str) -> str:
    """Strip ANSI codes, spinner carriage-return noise and MetricFlow footers."""
    text = ANSI_RE.sub("", text)
    lines = []
    for raw in text.splitlines():
        line = raw.split("\r")[-1].rstrip()
        if line.startswith(("If you think you found a bug", "    https://github.com/dbt-labs")):
            continue
        lines.append(line)
    return "\n".join(lines).strip()


def _subprocess_env() -> dict[str, str]:
    env = dict(os.environ)
    env["DBT_PROFILES_DIR"] = DBT_PROFILES_DIR
    # Always operate on the writable working copy, never the read-only source.
    env["DBT_PROJECT_DIR"] = str(MF_WORKDIR)
    for var in ("DBT_TARGET_PATH", "DBT_LOG_PATH"):
        env.pop(var, None)
    env["DO_NOT_TRACK"] = "1"
    env["DBT_SEND_ANONYMOUS_USAGE_STATS"] = "false"
    env["NO_COLOR"] = "1"
    env["TERM"] = "dumb"
    return env


async def run_cli(args: list[str], timeout: int = MF_QUERY_TIMEOUT, cwd: Path = MF_WORKDIR) -> tuple[int, str]:
    """Run a CLI command (no shell) and return (returncode, combined output)."""
    log.debug("exec: %s", " ".join(args))
    proc = await asyncio.create_subprocess_exec(
        *args,
        cwd=str(cwd),
        env=_subprocess_env(),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise MFError(f"Command timed out after {timeout}s: {args[0]} {args[1] if len(args) > 1 else ''}", 504)
    return proc.returncode, out.decode("utf-8", errors="replace")


def _coerce(value: str) -> Any:
    if value == "":
        return None
    try:
        if re.fullmatch(r"-?\d+", value):
            return int(value)
        if re.fullmatch(r"-?\d*\.\d+(e-?\d+)?|-?\d+e-?\d+", value, re.IGNORECASE):
            return float(value)
    except ValueError:
        pass
    if value in ("True", "False"):
        return value == "True"
    return value


def _require_manifest() -> dict:
    if state.manifest is None:
        raise MFError(
            "Semantic manifest not loaded yet. Wait for dbt-runner to finish `dbt parse` "
            "or call POST /admin/refresh with {\"reparse\": true}.",
            503,
        )
    return state.manifest


# -----------------------------------------------------------------------------
# Manifest management (hot reload)
# -----------------------------------------------------------------------------


def _sync_project_files() -> None:
    """Copy the dbt project (read-only mount) into a writable working dir for `mf`."""
    if not DBT_PROJECT_SRC.exists():
        raise RuntimeError(f"dbt project not found at {DBT_PROJECT_SRC}")
    MF_WORKDIR.mkdir(parents=True, exist_ok=True)
    shutil.copytree(
        DBT_PROJECT_SRC,
        MF_WORKDIR,
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns("target", "logs", ".git", "*.duckdb", "*.duckdb.wal", "profiles.yml"),
    )
    (MF_WORKDIR / "target").mkdir(exist_ok=True)


def _install_manifest(src: Path) -> None:
    """Atomically place a manifest into the mf working dir's target/ folder."""
    dest = MF_WORKDIR / "target" / MANIFEST_NAME
    with tempfile.NamedTemporaryFile("wb", dir=dest.parent, delete=False) as tmp:
        tmp.write(src.read_bytes())
        tmp_path = Path(tmp.name)
    os.replace(tmp_path, dest)


async def reload_manifest(reparse: bool = False, flush_cache: bool = False) -> dict:
    """(Re)load the semantic manifest.

    - default: pick up MANIFEST_DIR/semantic_manifest.json written by dbt-runner
    - reparse=True: run `dbt parse` inside this container instead
    """
    async with state.reload_lock:
        started = time.time()
        await asyncio.to_thread(_sync_project_files)
        shared = MANIFEST_DIR / MANIFEST_NAME
        source = "shared-volume"

        if reparse or not shared.exists():
            if not reparse:
                log.warning("No manifest at %s yet; falling back to local `dbt parse`", shared)
            source = "local-dbt-parse"
            if (MF_WORKDIR / "packages.yml").exists():
                await run_cli(["dbt", "deps", "--quiet"], timeout=300)
            rc, out = await run_cli(["dbt", "parse", "--quiet"], timeout=600)
            if rc != 0:
                raise MFError(f"`dbt parse` failed:\n{_clean(out)[-4000:]}", 500)
            manifest_path = MF_WORKDIR / "target" / MANIFEST_NAME
            state.manifest_source_mtime = None
        else:
            await asyncio.to_thread(_install_manifest, shared)
            manifest_path = MF_WORKDIR / "target" / MANIFEST_NAME
            state.manifest_source_mtime = shared.stat().st_mtime

        raw = manifest_path.read_bytes()
        new_hash = hashlib.sha256(raw).hexdigest()
        changed = new_hash != state.manifest_hash
        state.manifest = json.loads(raw)
        state.manifest_hash = new_hash
        state.manifest_loaded_at = time.time()
        if changed:
            state.dims_cache.clear()

        flushed = 0
        if flush_cache or changed:
            # Cache keys include the manifest hash, so stale entries are never
            # served; flushing just frees memory.
            flushed = await cache_flush()

        result = {
            "status": "reloaded",
            "source": source,
            "manifest_hash": new_hash,
            "changed": changed,
            "metrics": len(state.manifest.get("metrics", [])),
            "semantic_models": len(state.manifest.get("semantic_models", [])),
            "saved_queries": len(state.manifest.get("saved_queries", [])),
            "cache_entries_flushed": flushed,
            "duration_ms": int((time.time() - started) * 1000),
        }
        log.info("manifest reload: %s", result)
        return result


async def _manifest_poller() -> None:
    """Fallback hot-reload: watch the shared manifest file for changes."""
    shared = MANIFEST_DIR / MANIFEST_NAME
    while True:
        await asyncio.sleep(MANIFEST_POLL_INTERVAL)
        try:
            if shared.exists():
                mtime = shared.stat().st_mtime
                if mtime != state.manifest_source_mtime:
                    log.info("shared manifest changed on disk - reloading")
                    await reload_manifest()
        except Exception as exc:  # keep polling no matter what
            log.warning("manifest poll failed: %s", exc)


# -----------------------------------------------------------------------------
# Redis cache
# -----------------------------------------------------------------------------


async def cache_connect() -> None:
    if not CACHE_ENABLED or aioredis is None:
        log.info("Redis cache disabled")
        return
    try:
        client = aioredis.from_url(REDIS_URL, socket_connect_timeout=2, socket_timeout=2)
        await client.ping()
        state.redis = client
        log.info("Redis cache enabled (%s, ttl=%ss)", REDIS_URL, CACHE_TTL_SECONDS)
    except Exception as exc:
        state.redis = None
        log.warning("Redis unavailable (%s) - continuing without cache", exc)


def cache_key(kind: str, params: dict) -> str:
    payload = json.dumps({"kind": kind, "params": params}, sort_keys=True, default=str)
    digest = hashlib.sha256(payload.encode()).hexdigest()
    return f"{CACHE_PREFIX}{(state.manifest_hash or 'none')[:12]}:{digest}"


async def cache_get(key: str) -> Optional[dict]:
    if state.redis is None:
        return None
    try:
        raw = await state.redis.get(key)
        return json.loads(raw) if raw else None
    except Exception as exc:
        log.warning("cache get failed: %s", exc)
        return None


async def cache_set(key: str, value: dict) -> None:
    if state.redis is None or CACHE_TTL_SECONDS <= 0:
        return
    try:
        await state.redis.set(key, json.dumps(value, default=str), ex=CACHE_TTL_SECONDS)
    except Exception as exc:
        log.warning("cache set failed: %s", exc)


async def cache_flush() -> int:
    if state.redis is None:
        return 0
    deleted = 0
    try:
        async for key in state.redis.scan_iter(match=f"{CACHE_PREFIX}*", count=500):
            deleted += await state.redis.delete(key)
    except Exception as exc:
        log.warning("cache flush failed: %s", exc)
    return deleted


# -----------------------------------------------------------------------------
# Query models
# -----------------------------------------------------------------------------


def _validate_idents(values: list[str], field: str) -> list[str]:
    for v in values:
        if not IDENT_RE.match(v):
            raise ValueError(f"invalid {field} entry {v!r}: use names like 'revenue' or 'metric_time__month'")
    return values


class QueryRequest(BaseModel):
    metrics: list[str] = Field(..., min_length=1, examples=[["revenue", "order_count"]])
    group_by: list[str] = Field(default_factory=list, examples=[["metric_time__month", "order__region"]])
    where: Optional[Union[str, list[str]]] = Field(
        default=None, examples=["{{ Dimension('customer__tier') }} = 'enterprise'"]
    )
    order_by: list[str] = Field(default_factory=list, examples=[["-revenue"]])
    limit: Optional[int] = Field(default=None, ge=1, le=MAX_ROWS)
    start_time: Optional[str] = Field(default=None, examples=["2024-01-01"])
    end_time: Optional[str] = Field(default=None, examples=["2024-12-31"])
    explain: bool = Field(default=False, description="Return the compiled SQL without executing it")
    use_cache: bool = True

    @field_validator("metrics")
    @classmethod
    def _v_metrics(cls, v):
        return _validate_idents(v, "metrics")

    @field_validator("group_by")
    @classmethod
    def _v_group_by(cls, v):
        return _validate_idents(v, "group_by")

    @field_validator("order_by")
    @classmethod
    def _v_order_by(cls, v):
        return _validate_idents(v, "order_by")

    @field_validator("where")
    @classmethod
    def _v_where(cls, v):
        if v is None:
            return v
        items = [v] if isinstance(v, str) else v
        return [w for w in items if w and w.strip()] or None

    @field_validator("start_time", "end_time")
    @classmethod
    def _v_time(cls, v):
        if v is not None and not re.fullmatch(r"[0-9T:\-+. Z]{4,40}", v):
            raise ValueError("timestamps must be ISO-8601, e.g. 2024-01-01 or 2024-01-01T00:00:00")
        return v


class SavedQueryRunRequest(BaseModel):
    limit: Optional[int] = Field(default=None, ge=1, le=MAX_ROWS)
    start_time: Optional[str] = None
    end_time: Optional[str] = None
    use_cache: bool = True


class RefreshRequest(BaseModel):
    reparse: bool = Field(default=False, description="Run `dbt parse` inside the server instead of reading the shared volume")
    flush_cache: bool = Field(default=False, description="Delete all cached query results")


# -----------------------------------------------------------------------------
# Core operations (shared by REST and MCP)
# -----------------------------------------------------------------------------


def _query_args(req: QueryRequest) -> list[str]:
    # `--opt=value` form so values starting with '-' are never parsed as options.
    args = ["mf", "query", f"--metrics={','.join(req.metrics)}", "--quiet"]
    if req.group_by:
        args.append(f"--group-by={','.join(req.group_by)}")
    for w in req.where or []:
        args.append(f"--where={w}")
    if req.order_by:
        args.append(f"--order={','.join(req.order_by)}")
    if req.limit:
        args.append(f"--limit={req.limit}")
    if req.start_time:
        args.append(f"--start-time={req.start_time}")
    if req.end_time:
        args.append(f"--end-time={req.end_time}")
    return args


async def _execute_mf_query(args: list[str], explain: bool) -> dict:
    if explain:
        async with state.query_sem:
            rc, out = await run_cli(args + ["--explain"])
        if rc != 0:
            raise MFError(_clean(out) or "MetricFlow query failed")
        return {"sql": _clean(out)}

    with tempfile.TemporaryDirectory() as tmpdir:
        csv_path = Path(tmpdir) / "result.csv"
        async with state.query_sem:
            rc, out = await run_cli(args + [f"--csv={csv_path}"])
        if rc != 0 or not csv_path.exists():
            raise MFError(_clean(out) or "MetricFlow query failed")
        with csv_path.open(newline="") as fh:
            reader = csv.reader(fh)
            columns = next(reader, [])
            rows = []
            for i, row in enumerate(reader):
                if i >= MAX_ROWS:
                    break
                rows.append([_coerce(v) for v in row])
    return {"columns": columns, "rows": rows, "row_count": len(rows)}


async def run_query(req: QueryRequest) -> dict:
    _require_manifest()
    params = req.model_dump(exclude={"use_cache"})
    key = cache_key("query", params)
    started = time.time()
    if req.use_cache:
        hit = await cache_get(key)
        if hit is not None:
            hit.update(cached=True, duration_ms=int((time.time() - started) * 1000))
            return hit
    result = await _execute_mf_query(_query_args(req), req.explain)
    result.update(
        metrics=req.metrics,
        group_by=req.group_by,
        manifest_hash=state.manifest_hash,
    )
    await cache_set(key, result)
    result.update(cached=False, duration_ms=int((time.time() - started) * 1000))
    return result


async def run_saved_query(name: str, req: SavedQueryRunRequest) -> dict:
    manifest = _require_manifest()
    if not SAVED_QUERY_RE.match(name):
        raise MFError("invalid saved query name")
    if name not in {sq["name"] for sq in manifest.get("saved_queries", [])}:
        raise MFError(f"saved query '{name}' not found", 404)
    params = {"saved_query": name, **req.model_dump(exclude={"use_cache"})}
    key = cache_key("saved_query", params)
    started = time.time()
    if req.use_cache:
        hit = await cache_get(key)
        if hit is not None:
            hit.update(cached=True, duration_ms=int((time.time() - started) * 1000))
            return hit
    args = ["mf", "query", f"--saved-query={name}", "--quiet"]
    if req.limit:
        args.append(f"--limit={req.limit}")
    for flag, val in (("--start-time", req.start_time), ("--end-time", req.end_time)):
        if val:
            if not re.fullmatch(r"[0-9T:\-+. Z]{4,40}", val):
                raise MFError(f"invalid {flag} value")
            args.append(f"{flag}={val}")
    result = await _execute_mf_query(args, explain=False)
    result.update(saved_query=name, manifest_hash=state.manifest_hash)
    await cache_set(key, result)
    result.update(cached=False, duration_ms=int((time.time() - started) * 1000))
    return result


def list_metrics() -> list[dict]:
    manifest = _require_manifest()
    out = []
    for m in manifest.get("metrics", []):
        tp = m.get("type_params") or {}
        flt = m.get("filter") or {}
        out.append(
            {
                "name": m["name"],
                "type": m.get("type"),
                "label": m.get("label"),
                "description": m.get("description"),
                "filter": [w.get("where_sql_template", "").strip() for w in flt.get("where_filters", [])] or None,
                "expr": tp.get("expr"),
                "measure": (tp.get("measure") or {}).get("name"),
                "input_metrics": [im["name"] for im in tp.get("metrics") or []] or None,
                "numerator": (tp.get("numerator") or {}).get("name"),
                "denominator": (tp.get("denominator") or {}).get("name"),
            }
        )
    return [{k: v for k, v in item.items() if v is not None} for item in out]


def list_all_dimensions() -> list[dict]:
    """Every dimension in the manifest, qualified as <primary_entity>__<name>."""
    manifest = _require_manifest()
    dims: list[dict] = [
        {
            "name": "metric_time",
            "qualified_name": "metric_time",
            "type": "time",
            "semantic_model": None,
            "description": "Each metric's aggregation time dimension. Add a grain suffix, e.g. metric_time__month.",
            "granularities": ["day", "week", "month", "quarter", "year"],
        }
    ]
    for sm in manifest.get("semantic_models", []):
        primary = next((e["name"] for e in sm.get("entities", []) if e.get("type") == "primary"), None)
        for d in sm.get("dimensions", []):
            qn = f"{primary}__{d['name']}" if primary else d["name"]
            item = {
                "name": d["name"],
                "qualified_name": qn,
                "type": d.get("type"),
                "semantic_model": sm["name"],
                "description": d.get("description"),
            }
            if d.get("type") == "time":
                item["granularities"] = ["day", "week", "month", "quarter", "year"]
            dims.append(item)
    return dims


async def list_dimensions_for(metrics: list[str]) -> list[str]:
    """Dimensions valid for ALL given metrics (resolved by MetricFlow, incl. joins)."""
    _require_manifest()
    _validate_idents(metrics, "metrics")
    ck = ",".join(sorted(metrics))
    if ck in state.dims_cache:
        return state.dims_cache[ck]
    rc, out = await run_cli(["mf", "list", "dimensions", f"--metrics={','.join(metrics)}"], timeout=120)
    text = _clean(out)
    if rc != 0:
        raise MFError(text or "failed to list dimensions")
    dims = [ln.strip()[1:].strip() for ln in text.splitlines() if ln.strip().startswith(("•", "-", "*"))]
    state.dims_cache[ck] = dims
    return dims


def list_saved_queries() -> list[dict]:
    manifest = _require_manifest()
    return [
        {
            "name": sq["name"],
            "label": sq.get("label"),
            "description": sq.get("description"),
            "metrics": (sq.get("query_params") or {}).get("metrics"),
            "group_by": (sq.get("query_params") or {}).get("group_by"),
            "where": [
                w.get("where_sql_template") for w in ((sq.get("query_params") or {}).get("where") or {}).get("where_filters", [])
            ]
            or None,
            "exports": [
                {"name": e["name"], "export_as": (e.get("config") or {}).get("export_as")} for e in sq.get("exports") or []
            ],
        }
        for sq in manifest.get("saved_queries", [])
    ]


# -----------------------------------------------------------------------------
# App + auth
# -----------------------------------------------------------------------------


@asynccontextmanager
async def lifespan(_app: FastAPI):
    state.reload_lock = asyncio.Lock()
    state.query_sem = asyncio.Semaphore(MAX_CONCURRENT_QUERIES)
    if not API_KEY:
        log.error("API_KEY is not set - all authenticated endpoints will return 500 until it is configured")
    await cache_connect()

    async def _initial_load() -> None:
        try:
            await reload_manifest()
        except Exception as exc:
            log.warning("initial manifest load failed (will retry via poller/refresh): %s", exc)
        await _manifest_poller()

    # Load in the background so /health answers immediately while a fallback
    # `dbt parse` may still be running.
    state.poll_task = asyncio.create_task(_initial_load())
    yield
    state.poll_task.cancel()
    if state.redis is not None:
        await state.redis.aclose()


app = FastAPI(
    title="dbt Semantic Layer (self-hosted)",
    version=SERVER_VERSION,
    description="REST + MCP serving layer over the MetricFlow CLI.",
    lifespan=lifespan,
)
bearer = HTTPBearer(auto_error=False)


def require_auth(creds: Optional[HTTPAuthorizationCredentials] = Depends(bearer)) -> None:
    if not API_KEY:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Server misconfigured: API_KEY is not set")
    if creds is None or creds.scheme.lower() != "bearer" or not hmac.compare_digest(creds.credentials, API_KEY):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Missing or invalid bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )


@app.exception_handler(MFError)
async def _mf_error_handler(_request: Request, exc: MFError):
    return JSONResponse(status_code=exc.status_code, content={"error": exc.message})


# ----------------------------- REST endpoints --------------------------------


@app.get("/health")
async def health():
    redis_ok = None
    if state.redis is not None:
        try:
            redis_ok = bool(await state.redis.ping())
        except Exception:
            redis_ok = False
    ready = state.manifest is not None
    body = {
        "status": "ok" if ready else "waiting_for_manifest",
        "manifest_loaded": ready,
        "manifest_hash": state.manifest_hash,
        "manifest_loaded_at": state.manifest_loaded_at,
        "metrics": len(state.manifest.get("metrics", [])) if ready else 0,
        "warehouse": DBT_WAREHOUSE,
        "cache": {"enabled": state.redis is not None, "healthy": redis_ok, "ttl_seconds": CACHE_TTL_SECONDS},
        "version": SERVER_VERSION,
    }
    # Process liveness = 200 even while waiting, so containers are not killed
    # during the first `dbt parse`. Use `manifest_loaded` for readiness.
    return body


@app.get("/", dependencies=[Depends(require_auth)])
async def root():
    return {
        "service": SERVER_NAME,
        "version": SERVER_VERSION,
        "endpoints": [
            "GET /health", "GET /metrics", "GET /dimensions", "GET /saved-queries",
            "POST /saved-queries/{name}/run", "POST /query", "POST /admin/refresh", "GET /mcp", "POST /mcp",
        ],
    }


@app.get("/metrics", dependencies=[Depends(require_auth)])
async def get_metrics():
    metrics = list_metrics()
    return {"metrics": metrics, "count": len(metrics), "manifest_hash": state.manifest_hash}


@app.get("/dimensions", dependencies=[Depends(require_auth)])
async def get_dimensions(metrics: Optional[str] = None):
    if metrics:
        names = [m.strip() for m in metrics.split(",") if m.strip()]
        dims = await list_dimensions_for(names)
        return {"metrics": names, "dimensions": dims, "count": len(dims)}
    dims = list_all_dimensions()
    return {"dimensions": dims, "count": len(dims)}


@app.get("/saved-queries", dependencies=[Depends(require_auth)])
async def get_saved_queries():
    sqs = list_saved_queries()
    return {"saved_queries": sqs, "count": len(sqs)}


@app.post("/saved-queries/{name}/run", dependencies=[Depends(require_auth)])
async def post_saved_query(name: str, req: Optional[SavedQueryRunRequest] = None):
    return await run_saved_query(name, req or SavedQueryRunRequest())


@app.post("/query", dependencies=[Depends(require_auth)])
async def post_query(req: QueryRequest):
    return await run_query(req)


@app.post("/admin/refresh", dependencies=[Depends(require_auth)])
async def admin_refresh(req: Optional[RefreshRequest] = None):
    req = req or RefreshRequest()
    return await reload_manifest(reparse=req.reparse, flush_cache=req.flush_cache)


# ------------------------------- MCP -----------------------------------------

MCP_TOOLS: list[dict] = [
    {
        "name": "list_metrics",
        "description": "List all metrics in the dbt Semantic Layer with their type, label and description.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_dimensions",
        "description": (
            "List dimensions that can be used in group_by/where. If metrics are given, returns only "
            "dimensions valid for ALL of them (e.g. 'order__region', 'customer__tier', 'metric_time')."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"metrics": {"type": "array", "items": {"type": "string"}}},
        },
    },
    {
        "name": "query_metrics",
        "description": (
            "Query metrics from the semantic layer. group_by takes dimension names; add a time grain to "
            "metric_time like 'metric_time__month'. where uses MetricFlow syntax, e.g. "
            "\"{{ Dimension('customer__tier') }} = 'enterprise'\". order_by: prefix '-' for descending."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "metrics": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "group_by": {"type": "array", "items": {"type": "string"}},
                "where": {"type": "array", "items": {"type": "string"}},
                "order_by": {"type": "array", "items": {"type": "string"}},
                "limit": {"type": "integer", "minimum": 1},
                "start_time": {"type": "string", "description": "ISO-8601 date/timestamp (inclusive)"},
                "end_time": {"type": "string", "description": "ISO-8601 date/timestamp (inclusive)"},
            },
            "required": ["metrics"],
        },
    },
    {
        "name": "get_metric_sql",
        "description": "Compile a metric query to warehouse SQL without executing it (same args as query_metrics).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "metrics": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "group_by": {"type": "array", "items": {"type": "string"}},
                "where": {"type": "array", "items": {"type": "string"}},
                "order_by": {"type": "array", "items": {"type": "string"}},
                "limit": {"type": "integer", "minimum": 1},
            },
            "required": ["metrics"],
        },
    },
    {
        "name": "list_saved_queries",
        "description": "List predefined saved queries (curated metric + dimension combinations).",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "run_saved_query",
        "description": "Execute a saved query by name.",
        "inputSchema": {
            "type": "object",
            "properties": {"name": {"type": "string"}, "limit": {"type": "integer", "minimum": 1}},
            "required": ["name"],
        },
    },
]


async def _call_tool(name: str, args: dict) -> Any:
    if name == "list_metrics":
        return list_metrics()
    if name == "get_dimensions":
        metrics = args.get("metrics") or []
        return await list_dimensions_for(metrics) if metrics else list_all_dimensions()
    if name in ("query_metrics", "get_metric_sql"):
        req = QueryRequest(**{**args, "explain": name == "get_metric_sql"})
        return await run_query(req)
    if name == "list_saved_queries":
        return list_saved_queries()
    if name == "run_saved_query":
        return await run_saved_query(args.get("name", ""), SavedQueryRunRequest(limit=args.get("limit")))
    raise KeyError(name)


def _rpc_result(req_id: Any, result: Any) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _rpc_error(req_id: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


async def _handle_rpc(msg: Any) -> Optional[dict]:
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or "method" not in msg:
        return _rpc_error(msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid Request")
    method, req_id, params = msg["method"], msg.get("id"), msg.get("params") or {}
    is_notification = "id" not in msg

    if method.startswith("notifications/"):
        return None
    if method == "initialize":
        requested = params.get("protocolVersion")
        version = requested if requested in MCP_PROTOCOL_VERSIONS else MCP_PROTOCOL_VERSIONS[0]
        return _rpc_result(
            req_id,
            {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                "instructions": (
                    "Governed business metrics from the dbt Semantic Layer. Call list_metrics, then "
                    "get_dimensions for the metrics you need, then query_metrics."
                ),
            },
        )
    if method == "ping":
        return _rpc_result(req_id, {})
    if method in ("tools/list", "list_tools"):
        return _rpc_result(req_id, {"tools": MCP_TOOLS})
    if method in ("tools/call", "call_tool"):
        tool = params.get("name")
        args = params.get("arguments") or {}
        if tool not in {t["name"] for t in MCP_TOOLS}:
            return _rpc_error(req_id, -32602, f"Unknown tool: {tool}")
        try:
            data = await _call_tool(tool, args)
            return _rpc_result(
                req_id,
                {"content": [{"type": "text", "text": json.dumps(data, default=str, indent=2)}], "isError": False},
            )
        except (MFError, ValueError, TypeError) as exc:
            message = exc.message if isinstance(exc, MFError) else str(exc)
            return _rpc_result(req_id, {"content": [{"type": "text", "text": f"Error: {message}"}], "isError": True})
    if is_notification:
        return None
    return _rpc_error(req_id, -32601, f"Method not found: {method}")


@app.get("/mcp", dependencies=[Depends(require_auth)])
async def mcp_info(request: Request):
    # Streamable-HTTP clients may open a GET SSE stream; we don't push
    # server-initiated messages, so tell them it's not supported (per spec).
    accept = request.headers.get("accept", "")
    if "text/event-stream" in accept and "application/json" not in accept:
        return Response(status_code=405, headers={"Allow": "POST"})
    return {
        "name": SERVER_NAME,
        "version": SERVER_VERSION,
        "protocol": "MCP over HTTP (JSON-RPC 2.0, POST /mcp)",
        "protocolVersions": MCP_PROTOCOL_VERSIONS,
        "tools": [{"name": t["name"], "description": t["description"]} for t in MCP_TOOLS],
    }


@app.post("/mcp", dependencies=[Depends(require_auth)])
async def mcp_rpc(request: Request):
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse(_rpc_error(None, -32700, "Parse error"), status_code=400)
    if isinstance(payload, list):
        responses = [r for r in [await _handle_rpc(m) for m in payload] if r is not None]
        return JSONResponse(responses) if responses else Response(status_code=202)
    response = await _handle_rpc(payload)
    if response is None:
        return Response(status_code=202)
    return JSONResponse(response)


# -----------------------------------------------------------------------------
# Entrypoint: serve the same app on the REST and MCP ports
# -----------------------------------------------------------------------------


async def _serve() -> None:
    import uvicorn

    ports = [SERVING_PORT] if MCP_PORT == SERVING_PORT else [SERVING_PORT, MCP_PORT]
    servers = []
    for i, port in enumerate(ports):
        config = uvicorn.Config(
            app,
            host="0.0.0.0",
            port=port,
            log_level=os.getenv("LOG_LEVEL", "info").lower(),
            # Run the lifespan (manifest load, Redis, poller) only once.
            lifespan="on" if i == 0 else "off",
            proxy_headers=True,
            forwarded_allow_ips="*",
        )
        servers.append(uvicorn.Server(config))
    log.info("listening on ports %s (REST=%s, MCP=%s)", ports, SERVING_PORT, MCP_PORT)
    # Start the primary server first so its lifespan initializes shared state
    # before the secondary (MCP) port accepts traffic.
    primary = asyncio.create_task(servers[0].serve())
    while not servers[0].started:
        if primary.done():
            await primary  # surface startup errors
            return
        await asyncio.sleep(0.05)
    await asyncio.gather(primary, *(s.serve() for s in servers[1:]))


if __name__ == "__main__":
    asyncio.run(_serve())
