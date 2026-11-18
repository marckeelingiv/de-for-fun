# Interaction sentiment enrichment (declaration, not an activated rebuild)

`stg_interaction_events` + `stg_ai_telemetry` → `int_interaction_enriched`
→ `mtt_merchant_sentiment`. `mtt_ai_slas` intentionally still reads telemetry
directly: fleet latency does not require merchant attribution.

## Grain and invalid inputs

The intermediate is a view at **one tenant + interaction** on valid inputs.
It preserves every interaction and left joins on both key columns. Unmatched
interactions retain null sentiment; sentiment values and channel flags are not
transformed. The mart's counts, averages, ratios and grouping are unchanged.
In particular, `ai_interaction_count` counts non-null scores, not all AI rows.

The generator (`src/generator_podium.py`) samples interaction IDs without
replacement at 70% coverage, then emits one telemetry row per sampled ID.
There is no execution/version ID or business rule for picking among repeated
telemetry. Both generation paths pass **IDs only** and
`generate_ai_telemetry` independently chooses tenants. Consequently an ID may
exist in both streams but not belong to the same tenant. Never repair that
in analytics by joining across tenants. Such AI is an orphan for merchant
attribution: excluded here, visible through the warning test, retained in SLA.
The actual same-tenant coverage is therefore not guaranteed to be 70%.
Fixing generator tenant propagation is separate work.

Uniqueness is an input contract, not an assumed transport guarantee:
continuous generation retries entire batches after partial sends, and repeated
seeds/runs can replay IDs. No source-enforced primary key or deduplication
exists in the base/staging SQL. The error-level
`assert_interaction_enrichment_input_keys` test rejects null keys and repeated
composite keys in **either** stream, including identical copies. It replaces
the staging interaction ID's overly strong global uniqueness test. It does
not collapse rows, average scores, or choose an arbitrary timestamp winner.
`warn_interaction_enrichment_orphans` reports unmatched AI without failing
the build, since independent tenants and arrival ordering can produce it.

Use `dbt build` including upstream staging tests (for example the existing
whole-project build), not an unchecked `dbt run` or a leaf-only selection.
These are dbt test guards, not database constraints or an atomic rollback:
invalid inputs can fan out a directly queried view; no grain or successful
publication claim is valid until checks pass. A duplicate batch is a visible
contract failure requiring source remediation or a separately approved
business policy, not permission to silently change aggregate weighting.

## Rollout and unchanged limits

The tenant-aware join deliberately changes results for cross-tenant collisions
and today's mismatched generator telemetry. Intermediate grain is not mart
grain: the mart remains one tenant + merchant, with `date_day = min(timestamp)`
rather than a daily grouping. No new daily/adoption/fleet metrics are added.

The existing global incremental watermark, `>=` timestamp filter and
replace-at-merchant-key behavior remain: batch-only aggregates can overwrite
history, late AI/interaction data can be missed, and asynchronous tenants are
not handled. Downstream averages of averages/rates are still unweighted;
there is no new percentile or weighting policy.

Do **not** apply this join change incrementally to the saved target and call
it repaired history. A reviewed full refresh or new target, source-contract
validation, and replacement evidence snapshots need separate approval.
This change does not regenerate saved manifests/docs, reload definitions,
start schedules, build/query the real warehouse, or publish dashboards.

## Isolated verification

`TMPDIR=/tmp/opencode uv run python -m unittest src.test_interaction_enrichment -v`
executes the checked-in SQL and dbt test queries against temporary DuckDB
fixtures only. It covers composite keys, missing AI, replay rejection,
orphans, empty inputs and full-computation equivalence to the former valid
single-tenant unique-input query. It does not validate incremental correctness
or claim a warehouse rebuild.
