# Lightdash local compiler compatibility — serving runtime unverified

For the separately authorized 2026-11-18 isolated Trino build, see
[SERVING_RELEASE.md](SERVING_RELEASE.md). It verifies historical demo relations,
not an authenticated Lightdash project, schema sync or published dashboard.
The compiler-only findings and remaining guards below retain their original scope.

The declared server image is **Lightdash 0.1575.0** (`k3s/lightdash.yaml`).
This is a source pin, not an observation of a running server. The compatibility
direction is that exact server/CLI pair and the existing **Trino** serving path.
No server, project, credentials, serving relations, deployment, or successful
warehouse query has been verified here.

**Local compatibility is now proven:** exact CLI/compiler 0.1575.0, isolated
dbt-core 1.9.11 / Trino adapter 1.9.3 / Python 3.13.13 / Node 22.23.5.
Four synthetic explores produce all eight expected metric SQL expressions;
the main project's dbt 1.11.11 pin is unchanged. See [TOOLING.md](TOOLING.md)
for locks, explicit provisioning, offline proof and its limitations.

## Native metadata contract

The existing dbt model patches in `models/marts/{seg,podium}/schema.yml` under
`dbt_project/` contain native Lightdash metrics alongside the unchanged modern
MetricFlow definitions. At 0.1575.0 the CLI does not translate modern MetricFlow
metrics from manifest v10–v12. Native metadata therefore supplies these eight:

| Explore (dbt model) | Semantic metric | Native Lightdash key | Aggregation / expression |
| --- | --- | --- | --- |
| `mtt_dynamic_pricing` | `total_revenue` | `total_revenue_sum` | sum of `total_revenue` |
| `mtt_dynamic_pricing` | `transaction_count` | `transaction_count_sum` | sum of `transaction_count`, not mart-row count |
| `mtt_dynamic_pricing` | `sales_velocity` | `sales_velocity` | `${total_revenue_sum} / NULLIF(${transaction_count_sum}, 0)` |
| `mtt_arena_bottlenecks` | `average_dwell_time` | `average_dwell_time` | unweighted average of `avg_dwell_time` |
| `mtt_arena_bottlenecks` | `arena_bottleneck_ratio` | `arena_bottleneck_ratio` | unweighted average of `bottleneck_ratio` |
| `mtt_merchant_sentiment` | `merchant_sentiment_score` | `merchant_sentiment_score` | unweighted average of rounded/coalesced `sentiment_score`, **not** raw `avg_sentiment` |
| `mtt_ai_slas` | `ai_sla_compliance` | `ai_sla_compliance` | unweighted average of `sla_compliance_rate` |
| `mtt_ai_slas` | `ai_token_consumption` | `ai_token_consumption` | sum of `total_tokens_consumed` |

Only the two pricing sum keys differ from their semantic names. The pinned
[0.1575.0 translator](https://github.com/lightdash/lightdash/blob/0.1575.0/packages/common/src/compiler/translator.ts#L531-L539)
rejects metric/dimension key intersections within each model. Dimensions use
physical column names; hiding them or changing display metadata is not a fix.
The explicit mapping above preserves labels, physical inputs and aggregations;
semantic YAML and mart SQL are unchanged. Derived native references use native
keys. Actual exact-version synthetic compiler verification is documented in
[TOOLING.md](TOOLING.md); it does not establish live Trino query correctness.

Labels match `metrics.yml`. Simple metric inputs/aggregations/explores resolve
through `semantic_models.yml`. Model and column metadata use `config.meta`;
isolated dbt 1.11.11 parse (Trino adapter 1.10.2, manifest v12) confirmed native
metrics in node `meta` and dimension types in column `meta`, where the old
compiler consumes them. The separate dbt 1.9 environment additionally needs
staging-only lowering of column `config.meta` to column `meta`; original YAML
is unchanged. Its real parsed manifest feeds the synthetic compiler fixture.

### Grain and incremental limitations

These definitions preserve stored-row semantics, not a revised business model:

- Arena rows group tenant/zone/beacon/hour; pricing groups
  tenant/vendor/item/hour. Neither groups by calendar date. `date_day` labels
  the minimum input timestamp's date, not a guaranteed daily grain.
- Merchant rows group tenant/merchant; SLA rows group tenant. Their minimum-date
  labels likewise do not establish daily history.
- Averages/rates are unweighted across stored rows, not weighted over original
  pings, interactions, or telemetry. Sales velocity alone is a ratio of aggregate
  sums, returning NULL for a zero aggregate denominator.
- Existing global watermarks, batch-only aggregate replacement, late arrivals
  and date/key limitations remain. Metadata does not repair historical data,
  incremental accuracy, daily trends, or fleet percentiles. The interaction
  intermediate does not fix these issues; see
  [interaction-enrichment.md](../docs/interaction-enrichment.md).

## Offline checks

Use the already provisioned repository environment; no install is required:

```sh
uv run --offline --no-sync python -m unittest src.test_lightdash_compatibility -v
uv run --offline --no-sync python -m unittest src.test_lightdash_commands -v
uv run --offline --no-sync python -m src.lightdash_content
```

The tests check explicit semantic-to-native parity, metric/dimension namespace
disjointness across all four current models, collision mutation rejection, derived dependencies,
and synthetic in-memory DuckDB aggregation semantics (including zero denominators).
The SQL evaluator covers only this bounded metric subset; it is not the Lightdash
compiler or a Trino execution test. No saved warehouse is opened.

The reference preflight intentionally exits nonzero for today's **two declared
layouts / sixteen unresolved saved-chart references**, listing every slug and
expected `lightdash/charts/<slug>.yml` path. Its expected failure is covered by
passing unit tests. It only checks flat `*.yml` saved-chart slug references;
success is **not** full content/schema/field validation or publication approval.

The layouts/exposures remain declared/unverified, not sixteen deployed dashboards.
No charts have been fabricated. Existing semantic-alias filter names are
unchanged; actual compiled `mtt_*` field IDs and per-tile targets need validation,
not blind replacement. The bundled modern dashboard schema does not prove
0.1575.0 compatibility (including date zoom, filters, and tile properties).

## Different operations, different evidence

- **Schema sync:** replaces Lightdash explores/metric definitions for a known
  serving release. Does not build marts, publish charts, execute warehouse
  queries, clear caches, or refresh an open browser.
- **Content publication:** creates/updates saved charts and layouts. Requires
  complete, reviewed, version-valid content and field references. Does not prove
  warehouse queries succeed.
- **Warehouse query:** executes on the project's actual configured warehouse.
  Requires separate runtime/query evidence; a DuckDB build does not prove Trino
  freshness. The ordinary scheduled rebuild has no explicit Trino target.

No executable sync/publisher is added to orchestration or the rebuild schedule.

## Guarded manual command surface

`scripts/lightdash.py` is the single wrapper used by the Make targets. It pins
the accepted local package to **`@lightdash/cli` 0.1575.0**, reads
`lightdash/node_modules/@lightdash/cli/package.json`, and checks that the executable
`lightdash/node_modules/.bin/lightdash` resolves to its declared package entry.
It never runs a CLI for version preflight, consults a global CLI, uses `npx`, or
installs anything. The exact local CLI and separate dbt environment now have
transitive lockfiles; the local Linux x64 Node 22.23.5 binary is checksum-pinned.
Provisioning is explicit and separate from commands; see [TOOLING.md](TOOLING.md).

Deploy reads installed `dbt-core` metadata in the wrapper's uv environment,
requires exactly **1.9.11 in `lightdash/dbt/.venv`**, and retains the supported
stable Core range/console-entry-point/launcher checks. Make selects that isolated
environment explicitly; the child uv command selects it again, so root-project
uv cannot override the checked dbt with 1.11.11. Node is invoked by its absolute
checksum-verified path, not the CLI shebang's global PATH. Missing, unknown,
prerelease, wrong-environment or unsupported versions and Cloud substitution fail
closed. The main project's **1.11.11 remains unsupported** for this old CLI;
running the wrapper from that environment still fails, rather than downgrading
the whole project or allowing unsupported-version fallback.

At exact tag [getDbtVersion.ts](https://github.com/lightdash/lightdash/blob/0.1575.0/packages/cli/src/handlers/dbt/getDbtVersion.ts),
only Core 1.4–1.9 map directly to supported options. Core 1.3 falls back to 1.4;
other unsupported versions fall back to the latest supported option. Normally
this prompts; `CI === 'true'` only warns and continues (a hidden warning with
suppressed output). Cloud CLI maps to latest with a separate experimental prompt
also skipped in CI. This wrapper permits neither fallback nor Cloud substitution,
regardless of inherited CI. Local selection is now backed by the real isolated
old-parser/compiler fixture, not merely by removing CI or accepting its warning.
Core 1.9 is deprecated; the local proof is not production security certification.

- `make lightdash-lint`: local metadata/source tests, then saved-chart reference
  check. Currently fails with all sixteen missing references; not CLI `lint`,
  schema validation, or a remote request.
- `make lightdash-upload`: always blocked. Runs reference preflight first, then
  refuses even slug-complete content until exact-version shape and compiled field
  validation exist. No override/force path. The future old-version upload contract
  is `upload --path lightdash --project <uuid>`, not directory/nested flags.
- Download, config, preview and stop-preview targets fail explicitly without
  invoking the CLI. Export needs a separately approved scoped staging directory;
  project creation/deletion and saved-context mutation are not supported.
- Manual schema deploy accepts only `deploy --target trino`. Via Make, explicitly
  export `LIGHTDASH_TARGET=trino` and `LIGHTDASH_URL`, `LIGHTDASH_PROJECT` (UUID),
  `LIGHTDASH_API_KEY` through an approved environment mechanism; do not place
  secrets in chat or command arguments. There is no default target, project or
  authentication context. Do not execute it until the runtime gates below have
  separate approval.

After local config/tool checks, deploy stages only dbt project/profile YAML,
models, macros and tests beneath a private temporary `/tmp/opencode/lightdash-*`
directory. This is necessary because the old CLI reads its target path directly
from `dbt_project.yml`, ignoring `DBT_TARGET_PATH` for manifest discovery.
Both CLI and dbt use the staged project; target/log paths and HOME/config are
isolated and removed afterward, never the saved `dbt_project/target`.
The fixed argv runs the absolute local Node and CLI under
`uv run --offline --no-sync --project lightdash/dbt`,
with explicit project/profiles directories, `--target trino`, and
`--use-dbt-list false` (actual compilation, not an assumed compiled parse manifest).
No `--project`, `--create`, skip-compilation or ignore-errors flags are supplied.
Inherited Lightdash/dbt/Node/uv overrides are stripped before explicit values are set;
the child pins its uv environment path, disables user uv config and Python downloads.
No port-forward or serving build is performed.

Deploy **is a remote schema write**, may query the warehouse catalog, and old
CLI analytics can contact remote endpoints; uv's offline flag only prevents
dependency resolution traffic. stdin is closed, execution is limited to five
minutes plus bounded cleanup, and raw CLI stdout/stderr are suppressed rather than risk leaking
credentials. Temporary dbt logs are not retained. Failure/timeout warns that
remote state may be partially changed; even success is not query/content proof.
There is no automatic retry or rollback.
The CLI starts in an owned session/process group. On timeout, Ctrl-C, SIGTERM,
or leader exit, the wrapper sends group SIGTERM, waits 250 ms, then sends group
SIGKILL, waits up to two seconds for group members to stop executing, and reaps
the leader (another two-second bound) before temporary-directory cleanup.
Non-child zombies are left for the host's reaper; they cannot execute or write.
The unreaped leader anchors the group ID against PID reuse; unrelated
groups are never signalled. This Linux/POSIX lifecycle is not an adversarial
sandbox against programs deliberately escaping their process group.

The Trino profile keeps default `dev` and existing `method: none`. The port's
fallback is now a string accepted by the old templater; explicit `http_scheme`
defaults to `http` and `password` is the empty string required by the old schema.
Source tests render default/overridden transport values with installed dbt's
profile renderer and use its Trino credential validator, including unchanged
no-auth behavior. The isolated compiler fixture additionally executes the real
old Nunjucks/AJV profile conversion for both settings. Neither is a connection
test or permission to weaken/change authentication.

## Still blocked / future separately approved setup

1. Confirm actual server version, intended project, reachable Trino endpoint and
   serving release provenance through an approved configuration workflow. The
   old adapter supports Trino, not this project's local DuckDB file. A pod
   cannot use the host's `localhost` endpoint. Do not start/reinitialize services
   as a compatibility shortcut.
2. Local provisioning/profile/compiler gates are covered by [TOOLING.md](TOOLING.md).
   Keep the default dbt target `dev`. Never use `scripts/dbt_trino.sh` for offline
   checks: it operates services. Offline fixture skip flags must not be added to
   the deploy wrapper. Its real dbt compile/catalog path remains unverified.
3. Separately authorize/test real Trino builds and queries before any opt-in
   schema sync. Require explicit URL/project/target/auth, never saved implicit
   context. Supply credentials outside chat through an approved mechanism.
4. Recover real charts via an authorized staged export from a confirmed owning
   project, or approve a small authored subset. Validate against the exact old
   content schema and compiled fields before remote writes. Publish charts
   before layouts and inspect per-item outcomes: the old uploader can catch
   errors while still returning zero. Never overwrite tracked content silently.

Source evidence: release-tag [native metadata/adapter types](https://github.com/lightdash/lightdash/blob/0.1575.0/packages/common/src/types/dbt.ts),
[compile handler](https://github.com/lightdash/lightdash/blob/0.1575.0/packages/cli/src/handlers/compile.ts),
[Trino profile](https://github.com/lightdash/lightdash/blob/0.1575.0/packages/cli/src/dbt/targets/trino.ts),
and [command definitions](https://github.com/lightdash/lightdash/blob/0.1575.0/packages/cli/src/index.ts).
The real old-CLI compile command and exported compiler have run only against
synthetic fixtures in a denied-network sandbox. No live Trino query, full
warehouse compilation, schema sync or publication has been performed.
