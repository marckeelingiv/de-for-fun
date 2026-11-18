# One-command local lesson

Run **`just` in this DE for Fun checkout**, not in an arbitrary directory.
Default `just` only lists recipes. `just` itself must already be installed; no
recipe installs global tools or changes your CLI contexts.

```sh
just lesson          # reuse verified release, start missing services, wait, open tabs
just lesson-stop     # graceful owned-process stop; confirmed lesson sandbox only
just lesson-rebuild  # explicit fresh isolated historical-demo build, never overwrite
```

Lesson Studio owns presentation; this repository owns the subject stack, data,
release identity and Lightdash setup. No worktree location is baked into code.
From elsewhere use `just --justfile /path/to/de-for-fun/justfile lesson`.
Studio's optional forwarding recipes use an explicit `DE_FOR_FUN_DIR`.

## First setup (human choices, not invented credentials)

Requires Docker already running on the default local socket, k3d, kubectl, uv,
Node, xdg-open and the project's installed locked environments. Follow
[serving-stack.md](serving-stack.md) and [the isolated tooling guide](../lightdash/TOOLING.md)
if prerequisites are missing. Main dbt stays 1.11; only Lightdash uses isolated
Core 1.9.11/Trino 1.9.3, CLI 0.1575.0 and checksum-pinned Node 22.23.5.
There is no automatic dependency download, server upgrade or context mutation.

Choose **existing historical generated demo** DuckDB/manifest artifacts explicitly:

```sh
just lesson-setup /path/to/lesson-studio /path/to/target/dev.duckdb /path/to/target/manifest.json
```

The initial release identity is the already verified
`hive.lesson_20261118_01_analytics`, bucket `lesson-de-for-fun-20261118-01`,
prefix `historical-demo-v1`. Start checks actual raw/base tenant counts, typed
NULL `generated_at`, all 14 models and mart S3 destinations. It does **not** rerun
dbt against an existing release or depend on its old `/tmp` workspace.
See [the original release evidence](../lightdash/SERVING_RELEASE.md).

If the release is wholly absent, start may initialize a **new isolated release**
from these explicitly configured historical inputs. A partial/mismatched release
fails instead of being repaired destructively. Source hash changes fail closed.
Never use legacy `make trino-init` for this workflow.

Complete first Lightdash account/org login yourself at
`http://127.0.0.1:8080`, then create a personal API key in the account UI.
No account/password creation, cookie extraction or browser auth automation exists.
If Lightdash is not yet reachable, provision/start serving explicitly using the
serving guide and an owned loopback forward first. A missing key deliberately
fails early; it is not treated as successful full automation.

```sh
just lesson-key
```

The prompt does not echo. Alternatively the authorized coordinator may transfer
an existing raw-key file with `install -m 600 SOURCE_KEY_FILE
"$HOME/.local/state/de-for-fun-lesson/lightdash-api-key"`; only filenames belong
in argv, never the value. Do not paste keys into chat, commands or Git.

Persistent owner-only state is **`~/.local/state/de-for-fun-lesson/`** (0700):

- `config.json` (0600): explicit checkout/snapshot paths and source hashes, release
  bucket/prefix/schema identity, confirmed project UUID and successful sync hash.
- `kubeconfig` (0600): isolated admin config for the exact owned loopback sandbox.
- `lightdash-api-key` (0600): raw key, read only into backend memory/child env.
- `processes.json`: PID, start tick, argv and cwd of newly launched processes.
- `cluster.json`: exact lesson sandbox server container ID before any later stop.
- `releases/<unique-id>/`: future source-only stages, Parquet inputs, actual build
  artifacts/logs and provenance. No original snapshot writes.

`LESSON_STATE_DIR` can select another persistent private directory outside Git and
`/tmp`; use the same value for every command. Setup refuses to overwrite existing
config. Review/edit non-secret paths explicitly if a checkout moves; do not
discard release/UUID state. To rotate a key, deliberately move the old private
file aside before `lesson-key`; it never silently overwrites it.

## What start does and does not do

1. Validates configured paths/hashes/key prerequisites. Restarts only the
   `de-for-fun.owner=de-for-fun-serving` sandbox, or creates a genuinely absent
   sandbox through the existing serving helper. Empty setup uses that helper's
   secure Secret/manifests. A partial setup fails instead of broadly reapplying.
2. Reuses valid existing loopback listeners **without taking stop ownership**;
   otherwise launches owned Lightdash/Trino forwards. Checks exact server versions
   and Trino `starting=false`; readiness has deadlines. It never kills collisions.
3. Verifies/reuses the persisted release. Lists exact-name **DE for Fun** projects
   with the private key; duplicate names or a changed known UUID fail. Creates
   only a missing exact-name project, with server warehouse `trino:8081`, catalog
   `hive`, release analytics schema, and persists its UUID before schema sync.
4. Uses the existing guarded isolated CLI for source-only real warehouse
   compilation/schema sync, only when release/source signature changes. Local
   compile uses `127.0.0.1:8081`; backend warehouse stays `trino:8081`. Existing
   warehouse mismatches fail rather than overwrite arbitrary project settings.
   Timeout/process-group/temp-HOME/version/target/publication guards remain.
5. Starts the static Studio and snapshot companion if missing, then uses the
   companion's existing authenticated start API for docs/Dagster. Docs require
   existing regular `dbt_project/target/{index.html,catalog.json,manifest.json}`.
   Dagster requires that manifest and a separate worktree runtime DB. Missing
   artifacts fail with their names; no implicit source snapshot rebuild or
   docs/catalog generation. Follow [evidence-dashboard.md](evidence-dashboard.md).
6. Waits for all local UIs, then opens desk, Dagster, docs and the real project
   home. No charts/dashboard publication, schedules or fake business answers.
   Snapshot evidence and rebuilt Trino serving remain explicitly distinct.

For headless use: `uv run --offline --no-sync python -m scripts.lesson start --no-open`.
Read-only release check: `just lesson-check`. A successful check proves relation
readability/counts/isolation, not fresh 38-test execution, browser quality or
authenticated warehouse-query acceptance.

For a guarded auth/sync diagnostic (output is secret-safe, CLI output suppressed):

```sh
uv run --offline --no-sync --project lightdash/dbt python -m scripts.lightdash \
  lesson-sync "$HOME/.local/state/de-for-fun-lesson/config.json"
```

## Stop and rebuild boundaries

Stop checks owner, exact argv/cwd and Linux process start identity, opens a pidfd,
rechecks, then sends **SIGTERM only**. No stale PID killing, port-based killing,
SIGKILL fallback or broad Docker stop. Lifecycle-launched companions get
`--graceful-shutdown`, so their existing child cleanup also avoids escalation.
Already-running/reused coordinator listeners are not adopted and remain outside
stop ownership. Only the exact persisted server container ID and ownership label
permit `k3d cluster stop sandbox`; it retains volumes and all release objects.
Docker daemon and **all Supabase containers remain untouched**. An unresponsive
process or ownership mismatch fails safely for manual inspection.

Rebuild requires running owned serving infrastructure and working Trino forward
(normally after a previous lesson). It exports the saved source **read_only**,
adds typed NULL `generated_at`, and allocates a random fresh bucket and three
schemas. It stages current source with raw/profile/S3 destinations all scoped,
runs first-build `dbt build` with a 600-second process bound, requires 14 models,
38 passing tests/one expected 4,670-orphan warning, and verifies the release before
changing config. Failed/previous releases are retained; no DROP, full-refresh,
old-mart copy, source edits, arbitrary S3 overwrite or cleanup occurs.

After rebuild, an existing Lightdash project's warehouse may still point to the
previous release. Select the **new exact analytics schema** in its project
settings explicitly, then `just lesson` validates it and schema-syncs. This is a
deliberate human gate, not an untested automatic warehouse migration.

## Verification

```sh
just lesson-test
uv run --offline --no-sync python -m unittest discover -s src -p test_evidence_server.py -v
```

Lifecycle regressions mock process/cluster/S3/build/browser surfaces. They never
stop/rebuild a running stack. No browser/visual acceptance or production readiness
is implied. Data are historical generated demo rows, not live/customer input.
