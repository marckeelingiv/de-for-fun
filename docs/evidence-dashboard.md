# Local evidence API — frontend contract v1

This companion serves **saved snapshot evidence**, not a live pipeline or a
rebuilt dataset. It does not modify the selected database, generate dbt artifacts,
start infrastructure, activate schedules, upload Lightdash content, or accept SQL.
The optional Lesson Studio frontend is a separate project.

## Run

From this worktree with installed dependencies:

```sh
make evidence-server
make test-evidence
```

Defaults: API `http://127.0.0.1:4174`, snapshot
`<this-worktree>/dbt_project/target/dev.duckdb`, manifest
`<this-worktree>/dbt_project/target/manifest.json`. A valid manifest is required at
startup; missing snapshot queries return `503 missing_snapshot`. Missing worktree
artifacts are **not** copied or generated automatically.

Explicit read-only rehearsal using the existing saved artifacts and existing
subject environment (does not write to that checkout):

```sh
uv run --project /home/marc/dev/de-for-fun python src/evidence_server.py \
  --snapshot /home/marc/dev/de-for-fun/dbt_project/target/dev.duckdb \
  --manifest /home/marc/dev/de-for-fun/dbt_project/target/manifest.json \
  --label 'Existing saved demo snapshot — not rebuilt'
```

Other options: `--port`, `--label`, `--dagster-runtime-db`. Make forwards
`EVIDENCE_ARGS`. Paths are operator configuration, never HTTP input.

## Browser security and requests

Only `http://127.0.0.1:4173` is an allowed browser Origin. `localhost:4173`,
other ports, `null`, and suffix lookalikes are not interchangeable.
Host must be exactly `127.0.0.1:<api-port>` or `localhost:<api-port>`;
the server binds only `127.0.0.1`. Non-loopback/DNS-rebinding hosts are rejected.

Read-only GETs allow **absent Origin** for local CLI clients, except the session
endpoint. Browser GETs with any other Origin are rejected. This is a local
presenter boundary, not authentication against other local processes.

```js
const base = "http://127.0.0.1:4174";
const session = await fetch(`${base}/api/session`).then(r => r.json());
// Only inside an explicit user button handler, never on page load:
const response = await fetch(`${base}/api/services/docs/start`, {
  method: "POST",
  headers: {
    "Content-Type": "application/json",
    "X-Evidence-Token": session.token,
  },
  body: "{}",
});
```

Session GET requires the exact allowed Origin. POST requires that Origin,
the server-session random token, exact `Content-Type: application/json`, and
exact body `{}` (two bytes). OPTIONS supports `GET, POST, OPTIONS` and
`Content-Type, X-Evidence-Token`. No cookies or credentials mode are needed.
Keep tokens in presenter memory only, never URLs, logs, lesson records, or
persisted storage. Restarting the server invalidates tokens.

All responses are JSON, `Cache-Control: no-store`, with top-level:

```json
{"api_version": 1, "observed_at": "2026-11-17T12:00:00+00:00"}
```

The route-specific fields below accompany these two fields. `observed_at`
is the time this response was assembled, **not** data generation/build time.
Use `encodeURIComponent(id)` for model path segments. Query strings are not
supported. Always handle non-2xx responses before reading route payloads.

## Fixed routes

| Method | Path | Additional response fields |
| --- | --- | --- |
| GET | `/api/health` | `status: "ok"`, `snapshot_exists: boolean` (server readiness, not pipeline health) |
| GET | `/api/session` | `token: string` (allowed Origin required) |
| GET | `/api/provenance` | `provenance: object` |
| GET | `/api/services` | `services: {dagster, docs, lightdash}` |
| GET | `/api/lineage` | `nodes: array`, `edges: array`, `provenance: "manifest"`, `manifest_sha256` |
| GET | `/api/models/{manifest-model-id}` | `model: object` |
| GET | `/api/models/{manifest-model-id}/observation` | `observation: object` |
| POST | `/api/services/dagster/start` | `service: object` |
| POST | `/api/services/docs/start` | `service: object` |

There are no file, raw query, source-table query, stop, rebuild, materialization,
schedule, deployment, or Lightdash-start routes.

### Provenance

`provenance` contains `label`, `mode: "saved_snapshot_read_only"`,
`snapshot_path`, `snapshot_exists`, `snapshot_modified_at` (nullable),
`snapshot_build_provenance: "unknown"`, `snapshot_built_from_manifest: "unknown"`,
`manifest_path`, `manifest_sha256`, `manifest_generated_at` (nullable),
`manifest_loaded_at`, and `warning`.

The manifest is loaded once per API session. Current SQL is read from this
worktree on each model request. The database is opened read-only per observation.
File modification time does not prove a build timestamp, and neither a manifest
timestamp nor SQL text proves which code built the selected snapshot.
Absolute `snapshot_path` and `manifest_path` are private operator configuration:
frontends must exclude them from clean audience messages. Project provenance
onto rendered evidence fields, rather than forwarding this whole object.

### Lineage

Example (IDs are the actual manifest IDs; do not reconstruct from names):

```json
{
  "nodes": [
    {"id":"source.project_sandbox.raw.fan_pings","name":"fan_pings","kind":"source",
     "schema":"raw","identifier":"fan_pings","queryable":false},
    {"id":"model.project_sandbox.base_fan_pings","name":"base_fan_pings","kind":"model",
     "schema":"main","identifier":"base_fan_pings","queryable":true}
  ],
  "edges": [
    {"source":"source.project_sandbox.raw.fan_pings",
     "target":"model.project_sandbox.base_fan_pings"}
  ],
  "provenance":"manifest",
  "manifest_sha256":"..."
}
```

This is a payload-shape example; use returned source IDs rather than the example.
Edges point upstream → downstream and include only resolved manifest nodes.
Models except ephemeral models and source nodes are returned; sources are
lineage-only, never queried. Model `queryable: true` means allowlisted, not that
the snapshot relation is guaranteed available.

### Model detail

`model` contains:

* `id`, `name`, `description`, `owner`, `classification`. Absent owner/classification
  is exactly `"not documented"`; no inferred governance claims.
* `relation: {schema, identifier}` taken from manifest schema/alias.
* `source_sql: {text, path, status, sha256, observed_at}`. Status is
  `"current_worktree_source"`; when unavailable, `text: null` and
  `status: "unavailable"` with no hash/time. Only existing `.sql` files under
  this worktree's `dbt_project/models` are readable; symlink escapes are refused.
* `manifest_sql: {raw, compiled, provenance: "loaded_manifest", manifest_sha256}`.
  Raw/compiled text may be null. It is displayed, **never executed**.
* `columns`: array of dbt's manifest column metadata objects (`name`,
  `description`, `data_type`, `meta`, etc., where actually documented), with
  explicit `owner`/`classification` fields defaulting to `"not documented"`.
* `tests`: array of `{id, name, column_name, test_metadata, path}` from manifest
  test nodes depending on this model.
* `metadata_provenance: {kind: "manifest_parsed_yaml", patch_path,
  manifest_sha256, note}`. `patch_path` may be null. These are YAML declarations
  recorded by dbt, not fresh YAML parsing or successful test results.
* `parents`: upstream resolved manifest IDs as recorded by dbt.

SQL source and compiled manifest text can differ; display both with their
provenance rather than labeling either as SQL that built the snapshot.

### Observation

```json
{
  "observation": {
    "id":"model.project_sandbox.base_fan_pings",
    "status":"ok",
    "row_count":10000,
    "columns":[{"name":"tenant_id","type":"VARCHAR"}],
    "rows":[["example"]],
    "row_limit":50,
    "order":"unspecified",
    "snapshot_label":"Existing saved demo snapshot — not rebuilt",
    "snapshot_build_provenance":"unknown",
    "schema_comparison":{
      "documented_columns_missing":[],
      "undocumented_snapshot_columns":["tenant_id"],
      "freshness_sql_references_missing":["generated_at"],
      "scope":"documented columns and generated_at/latest_timestamp references; not full SQL validation"
    }
  }
}
```

The example is abbreviated, not the complete real table. Rows are arrays in
`columns` order. Dates/decimals/other non-native JSON values are strings.
At most 50 rows, no pagination, sorting, user filters, or row-limit parameter.
Counts are exact for the relation observed. One request uses one connection,
but an observation is not a guarantee of consistency with other requests.

Schema comparison reports actual missing documented columns and separately
checks the literal `generated_at`/`latest_timestamp` references in source/compiled
SQL against the actual selected relation schema. It is intentionally **not**
full SQL parsing, freshness measurement, an upstream schema diff, or type
validation. Undocumented columns are not necessarily errors.

Read-only rehearsal on the existing saved snapshot found:

| Models | Actual row counts | SQL freshness references absent in snapshot |
| --- | --- | --- |
| base fan pings / POS / interactions / AI | 10000 / 10000 / 10000 / 7000 | `generated_at` |
| corresponding staging models | 10000 / 10000 / 10000 / 7000 | none detected |
| time spine | 365 | none detected |
| arena bottlenecks / dynamic pricing / merchant sentiment / AI SLAs | 227 / 360 / 596 / 3 | `latest_timestamp` |

These are saved evidence, not a current row-count promise. Preserve the snapshot
label, observation time, mismatch lists, and unknown build provenance in the UI.

### Services and explicit starts

`services.dagster` / `.docs` contain `name`, `url`, `reachable`, `owned`,
`state` (`not_started`, `running`, `exited`), `missing_prerequisites`,
`runtime_database` (nullable), `runtime_differs_from_snapshot`, and `note`.
Reachability is a short TCP probe, **not** application identity/readiness.
An occupied unowned port is reported and is never adopted or terminated.
Successful start means process creation; poll `/api/services` for subsequent
state/reachability. Start is idempotent while the owned process is running.
Errors intentionally do not return subprocess output or environment/profile data.

**Dagster** needs this worktree's `dbt_project/target/manifest.json` and an explicit
`--dagster-runtime-db <this-worktree>/dbt_project/target/evidence-runtime.duckdb`.
The runtime path must resolve inside this worktree's target and differ from the
selected snapshot. Nothing copies/materializes the snapshot into that runtime.
The fixed command, from this worktree, is:

```sh
uv run dagster dev -h 127.0.0.1 -p 3000 -f src/orchestration/definitions.py
```

Its environment overrides `DUCKDB_PATH` to the separate runtime path and
`DAGSTER_HOME` to a fresh session-specific worktree target directory. Existing
definitions' schedule defaults to stopped; no schedule activation or asset
execution is requested. A human can still initiate work inside Dagster: this is
a real control UI, not a read-only mock. The UI must explicitly say its runtime
database differs from the evidence snapshot and that real builds require the
normal MinIO/data prerequisites. Shutdown terminates only owned process groups.
Group ownership is retained even when a launcher exits. Before replacing an
exited launcher, its old group is terminated and the leader reaped; shutdown does
the same for every retained group. Starts and shutdown share a lock, and starts
after shutdown begins fail with `503 server_closing`. No port occupant is killed.

**Docs** requires existing `manifest.json`, `catalog.json`, and `index.html` in
this worktree's `dbt_project/target`, independently of the selected evidence
manifest path. Missing artifacts yield `409 missing_artifacts`; no generation
is run. The dbt docs UI uses a guarded stdlib artifact server, **not**
`dbt docs serve` (which would expose the entire target). The exact fixed argv,
from this worktree, is:

```sh
uv run python src/evidence_server.py --serve-docs --port 8085
```

This subprocess binds only `127.0.0.1`. Only `/` (index), `/index.html`,
`/manifest.json`, and `/catalog.json` are served. Query strings (including dbt's
`?cb=1794963141967` cache buster) are inert; only the exact URL path selects an
artifact. The bundled dbt index is self-contained; no extra static assets are
allowlisted. No files are overwritten,
no browser is opened, and directories are never listed. The server opens regular
files with no-follow checks on each path component: file/directory symlinks,
traversal, database files (including snapshot/runtime DuckDB), Dagster storage,
and every other target file are refused. Host must be exactly
`127.0.0.1:8085` or `localhost:8085` (one header); foreign Origin is refused
(absent Origin, this docs origin, or the studio Origin are allowed). It adds no
CORS permission. These read-only docs requests need no API session token.

Docs may therefore describe a different artifact set from an explicitly selected
external evidence manifest. Never imply they are automatically synchronized.

**Lightdash** is external, never started/configured by the API. Optional
operator-only environment:

```sh
EVIDENCE_LIGHTDASH_URL=http://127.0.0.1:8080
EVIDENCE_LIGHTDASH_PROJECT=<existing-project-id>
EVIDENCE_LIGHTDASH_DASHBOARD=<existing-dashboard-id>
```

Only HTTP(S) base URLs with literal `127.0.0.1`, `::1`, or `localhost`, no
credentials/query/fragment/path, are accepted. IDs permit letters, digits,
hyphens, underscores only. No tokens are read or sent to the browser.
Response fields: `name: "lightdash"`, `url` (nullable), `project`, `dashboard`,
`dashboard_url` (only when complete), `missing_prerequisites`, `owned: false`,
`state: "external"`, `reachable`, `reachability_scope`.
Reachability tests loopback TCP without HTTP/redirects; login, project existence,
dashboard content, and warehouse connectivity remain unverified. Missing
configuration is an honest unavailable state, not a simulated success.

## Limits and errors

One DuckDB observation at a time (`429 query_busy` otherwise), 3-second query
interrupt deadline, one DuckDB thread, 128 MiB DuckDB memory limit, 50 preview
rows, 2 MiB maximum serialized response, eight concurrent HTTP handlers, five
second socket timeout. Excess simultaneous connections are closed. External
access and extension auto-install/autoload are disabled; raw external source
views cannot be queried. Even model views referencing external IO fail closed.
Only quoted manifest schema/alias identifiers select relations in the chosen
database; `relation_name`, SQL expressions and caller-supplied identifiers are
not executed. No infrastructure or credential discovery occurs.

Errors have the normal version/time envelope plus:

```json
{"error":{"code":"unknown_model"}}
```

* `400 empty_json_object_required`
* `403 host_denied`, `origin_denied`, `origin_required`, `token_denied`
* `404 unknown_route`, `unknown_model`, `unknown_service`
* `409 port_in_use_unowned`, `missing_artifacts`, `missing_prerequisites`
* `413 response_too_large`
* `415 json_required`
* `422 invalid_relation`, `snapshot_query_unavailable` (includes blocked external
  IO, missing/incompatible relations, memory limits and query timeout)
* `429 query_busy`
* `503 missing_snapshot`, `service_start_failed`, `server_closing`
* `500 internal_error` (sanitized, no SQL/profile/error-text leakage)

No frontend is included in this wave. Tests use temporary DuckDB databases,
temporary manifests and owned temporary HTTP servers (including docs artifact
boundary checks); subprocess starts and lifecycle/group cleanup are mocked.
Do not run `src/test_mcp_server.py` as part of this verification: its teardown
deletes charts.
