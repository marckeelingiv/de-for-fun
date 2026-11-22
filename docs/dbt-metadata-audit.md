# dbt metadata coverage and decisions

This is a source-metadata audit, not a warehouse release, quality certification,
access-control policy or Lightdash publication. Model/column descriptions explain
the existing SQL; they do not repair its aggregation or incremental behavior.

## Coverage

Baseline: `93d8b0c40e2baebd8e5c06f3a78ab38af1f3fe66`.
Counts are YAML descriptions, not successful data tests.

| Layer | Models described before → after | Output columns described before → after |
| --- | ---: | ---: |
| Base | 0/4 → 4/4 | 0/40 → 40/40 |
| Staging | 4/4 → 4/4 | 1/54 → 54/54 |
| Intermediate | 1/1 → 1/1 | 7/7 → 7/7 |
| Marts | 4/4 → 4/4 | 0/55 → 55/55 |
| Time spine | 1/1 → 1/1 | 0/1 → 1/1 |
| **All models** | **10/14 → 14/14** | **8/157 → 157/157** |

Four source tables already had descriptions; their 32 declared columns now all
have descriptions (previously zero). Source descriptions cover the declared
business schema, not every possible Hive partition column in external files.
Base `year`/`month` are recomputed from event timestamps by SQL.

The four base models now also declare all 40 column types. Source and base
columns have 64 `not_null` checks in total; historical `generated_at` remains
nullable. These are dbt data tests, not enforced database constraints. No
uniqueness or foreign-key policy is inferred from the demo generators.
`src/test_dbt_metadata.py` guards this type and required-field coverage too.

Missing metadata in the served docs can also reflect saved artifacts:
`make lesson-docs` uses `--no-compile` with the saved manifest, and lesson startup
reuses existing docs artifacts. YAML edits alone therefore do not refresh that
publication. Keep retained build evidence intact; a current-source parse in an
isolated project verifies the new metadata without relabeling a historical build.

`src/test_dbt_metadata.py` checks exactly one patch per SQL model, no duplicate
column names, nonempty descriptions, and exact column-set parity against all
14 real SELECT outputs on empty in-memory DuckDB source fixtures. This catches
both undocumented outputs and invented YAML-only columns. It is a full-computation
schema check, not a test of incremental accuracy or Trino execution.

## Evidence and metadata conventions

- `src/config.py` declares four source schemas and six demo tenants.
  `src/generator_seg.py` / `src/generator_podium.py` establish demo values,
  independent telemetry tenant assignment, token/latency generation and optional
  generator batch timestamps. These are simulations, not customer-data evidence.
- `dbt_project/models/**/*.sql` and `macros/cross_database.sql` establish actual
  output expressions, joins, groupings, thresholds and adapter differences.
- `docs/interaction-enrichment.md` and `lightdash/README.md` establish the existing
  key-test contract and known grain/weighting/incremental limitations.
- The separately retained 2026-11-18 historical-demo Trino rebuild's
  `verification.json` records actual `SHOW CREATE TABLE` for the nine tables.
  Those column sets match the updated YAML; the remaining five views are covered
  by current-source fixture SELECTs. A retained release manifest is build
  evidence for that release, not evidence that new descriptions are served.

Native model metrics and column dimensions retain `config.meta`, consistent
with this project's modern dbt convention. Newly documented mart outputs have
source-derived dimension types, including boolean `is_peak_window` and timestamp
`latest_timestamp`; no new metric keys or aggregation expressions were added.
The old dbt 1.9 staging helper still lowers column `config.meta` to column `meta`
in temporary copies only. Modern semantic metric descriptions now explicitly
state stored-row weighting, without changing their definitions.

## Governance decisions still required

There is **no evidenced model/source owner or classification policy** here.
All 14 models / 157 model columns and four sources' 32 columns still have no
confirmed owner/classification. Do not infer a classification from a UUID, a
tenant key, simulation context or the absence of names/email. The evidence API
deliberately renders missing values as `not documented`; preserve that truthful
state until a human supplies decisions.

Existing exposure owner `project-maintainers` is explicitly an unconfirmed
placeholder, not authorization to assign it to models or columns. Exposure
ownership/deployment metadata was not changed. A separately managed publication
may supersede those declaration statuses; this audit does not synchronize them.

Owner decisions:

1. Confirm accountable model/source owners and any field-level exceptions.
2. Define classification categories and handling/access/retention rules,
   especially for device/customer/interaction identifiers and location telemetry.
   Tenant grouping and tenant-safe joins are not row-level security.
3. Confirm timestamp timezone/normalization, transaction currency/tax treatment,
   coordinate physical scale and dwell physical units. No timezone, currency or
   dwell-unit claim is invented from thresholds or display labels.
4. Decide formal uniqueness/replay policy, SLA/SLO contractual meaning, freshness
   expectations and incremental remediation separately. Existing tests are
   checks, not enforced database constraints or quality guarantees.

## Interpretation limits preserved

The retained serving release uses **37,000 historical generated demo rows, all
six tenants**, with unknown `generated_at` represented as typed NULL in all
source/base rows. Do not substitute event time/current time or claim live
ingestion. Staging deliberately omits `generated_at`; no downstream ingestion
freshness can be inferred from `latest_timestamp`.

The enrichment left join uses `(tenant_id, interaction_id)`. Its one-interaction
grain depends on passing input-key tests; unchecked duplicates can fan out.
The retained release reports 2,330 same-tenant matches, 7,670 unmatched
interactions and 4,670 orphan telemetry rows. Merchant AI counts count **non-null
matched scores**, not all executions. SLA intentionally retains all telemetry,
including orphans. These are retained-release observations, not fresh queries.

Arena and pricing group by hour without calendar date. Merchant groups by
tenant/merchant; SLA groups by tenant. Their `date_day = min(timestamp)::date`
is a label, not a daily grain. Declared semantic primary beacon/vendor/merchant
entities do not capture full composite row keys; descriptions flag that risk
without changing entity semantics.

Native averages of dwell, bottleneck ratios, merchant scores and tenant SLA
rates are unweighted across stored rows. Merchant scores are rounded and
zero-coalesced, so zero can mean missing scored matches. Sales velocity is the
ratio of revenue/count sums, NULL at a zero denominator. Tenant latency
percentiles cannot be averaged into a fleet percentile; Trino percentiles are
approximate while DuckDB uses continuous quantiles.

Pricing demand_index divides by the average count across **all processed
groups/tenants**, not a per-tenant baseline. Revenue rank is per tenant/vendor
over processed groups, not guaranteed all-history rank.

Global event-time watermarks, late arrivals, asynchronous tenants and batch-only
aggregate replacement remain unresolved. The 2025-only time spine does not cover
2024 Podium history. Metadata completion is not approval for daily trends,
cross-tenant serving, historical completeness or a production SLA.

## Bounded checks

Use the already provisioned environment; no installation or warehouse required:

```sh
uv run --offline --no-sync python -m unittest \
  src.test_dbt_metadata src.test_lightdash_commands \
  src.test_lightdash_compatibility src.test_interaction_enrichment -v
```

For parse, copy only project/profile/models/macros/tests to a fresh temporary
project, direct target/log output there, and pass both `--project-dir` and
`--profiles-dir`, `--target trino --no-partial-parse`. Never overwrite saved
artifacts to refresh metadata. The separately provisioned, network-denied
`scripts.check_lightdash` fixture verifies old-parser/compiler compatibility;
its synthetic compiled SQL is not warehouse-compilation evidence.
