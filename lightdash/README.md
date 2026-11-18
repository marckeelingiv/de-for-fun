# Lightdash source compatibility — runtime unverified

The declared server image is **Lightdash 0.1575.0** (`k3s/lightdash.yaml`).
This is a source pin, not an observation of a running server. The compatibility
direction is that exact server/CLI pair and the existing **Trino** serving path.
No server, project, credentials, serving relations, deployment, or successful
warehouse query has been verified here.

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
keys. This source-contract correction is **not** actual translator/compiler
verification; exact-version compilation remains blocked below.

Labels match `metrics.yml`. Simple metric inputs/aggregations/explores resolve
through `semantic_models.yml`. Model and column metadata use `config.meta`;
isolated dbt 1.11.11 parse (Trino adapter 1.10.2, manifest v12) confirmed native
metrics in node `meta` and dimension types in column `meta`, where the old
compiler consumes them. This proves parsing, **not** old-CLI compilation.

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

## Still blocked / future separately approved setup

1. Confirm actual server version, intended project, reachable Trino endpoint and
   serving release provenance through an approved configuration workflow. The
   old adapter supports Trino, not this project's local DuckDB file. A pod
   cannot use the host's `localhost` endpoint. Do not start/reinitialize services
   as a compatibility shortcut.
2. Provision an exact project-local `@lightdash/cli` **0.1575.0**, reviewed
   lockfile and compatible runtime only with install approval. No global CLI
   fallback or shim repair. Existing Makefile commands are **not** certified:
   this version has no `lint` or `config get-project`, and uses upload/download
   `--path`, not the newer directory flags.
3. Review the shared Trino profile in a later change: the old CLI requires
   explicit `password` and `http_scheme`, and its environment fallback renderer
   requires a string default for the port. The default dbt target remains `dev`.
   Do not run `scripts/dbt_trino.sh` for offline checks: it operates services.
4. Sandbox exact-version compilation with an isolated HOME/config, stripped
   Lightdash environment, outbound network denial and synthetic compiled-model
   fixtures. Old CLI configuration/analytics can write user config or contact
   remote endpoints even with skip flags; a parse manifest is not necessarily
   sufficient for its skipped compilation path.
5. Separately authorize/test real Trino builds and queries before any opt-in
   schema sync. Require explicit URL/project/target/auth, never saved implicit
   context. Supply credentials outside chat through an approved mechanism.
6. Recover real charts via an authorized staged export from a confirmed owning
   project, or approve a small authored subset. Validate against the exact old
   content schema and compiled fields before remote writes. Publish charts
   before layouts and inspect per-item outcomes: the old uploader can catch
   errors while still returning zero. Never overwrite tracked content silently.

Source evidence: release-tag [native metadata/adapter types](https://github.com/lightdash/lightdash/blob/0.1575.0/packages/common/src/types/dbt.ts),
[compile handler](https://github.com/lightdash/lightdash/blob/0.1575.0/packages/cli/src/handlers/compile.ts),
[Trino profile](https://github.com/lightdash/lightdash/blob/0.1575.0/packages/cli/src/dbt/targets/trino.ts),
and [command definitions](https://github.com/lightdash/lightdash/blob/0.1575.0/packages/cli/src/index.ts).
These are compatibility evidence, not runtime receipts. No old-CLI compile,
live Trino query, schema sync or publication has been performed for this change.
