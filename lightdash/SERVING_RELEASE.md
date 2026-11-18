# Local historical-demo serving release (2026-11-18)

The bounded first build of current dbt source at
`f2c2f68d859a53ae477d99cd4aa7233a0d87b740` succeeded on retained Trino 477 /
RustFS 1.0.6. This is **historical generated demo snapshot input, rebuilt with
current source; not live ingestion**. No Lightdash project or schema sync was
attempted: the approved API-key handoff was unavailable.

## Isolation and verification

- Release workspace: `/tmp/opencode/de-for-fun-serving/release_20261118_01`.
- Bucket: `lesson-de-for-fun-20261118-01`, prefix `historical-demo-v1`.
- Catalog: `hive`; schemas: `lesson_20261118_01_raw_arena`,
  `lesson_20261118_01_raw_podium`, `lesson_20261118_01_analytics`.
- Staged source schemas, profile and `trino_s3_properties` locations all use
  this release. No legacy initialization, old marts or saved target was used.
- All 37,000 original business rows compare equal as complete multisets between
  read-only snapshot, Trino raw tables and rebuilt bases. All six tenant keys
  are unchanged. Missing `generated_at` is typed NULL throughout.
- All 14 models built; 38 data tests passed and one warned on the expected
  4,670 orphan telemetry rows. Two exposures were no-ops, not publication.
- Marts contain 227 arena, 360 pricing, 596 merchant and 3 SLA rows.
  The intermediate preserves 10,000 interactions, with 2,330 composite-key
  telemetry matches and 7,670 unmatched interactions.
- Eight representative native metric expressions executed successfully in
  Trino. Original DuckDB and manifest SHA256 values remained unchanged.

Detailed external receipt:
`/home/marc/dev/agent-evidence/live-evidence-dashboard/lightdash-serving-rebuild.md`.
The workspace holds `provenance.json`, `verification.json`, Parquet inputs,
staged source, actual compiled SQL, build manifest/results and logs. `/tmp`
artifacts are local evidence, not durable backups.

## Remaining Lightdash handoff

Use the approved private API-key file only in process memory. Before creating
**DE for Fun**, list projects and reject duplicates. Creation/model sync still
requires a minimal tested extension to `scripts/lightdash.py`; do not invoke
the CLI directly or weaken its version, process, target, temporary-HOME,
source-staging, output-suppression or unconditional publication guards.

The staged profile used host `127.0.0.1:8081` for the local build. Lightdash's
backend must receive cluster host `trino`, port `8081`, catalog `hive`, and the
release analytics schema. Preserve raw-source and S3 release isolation when
the wrapper stages a project: its current default staging copies repository
source and **does not inherit this release's overrides**.

Keep main dbt Core 1.11.11 / Trino adapter 1.10.2 unchanged. Only the old
Lightdash CLI path uses locked Core 1.9.11 / Trino adapter 1.9.3 and staging-only
column metadata lowering. No real old-CLI warehouse compile, project creation,
schema sync, charts, dashboards or browser review is established by this build.

The grain, minimum-date labels, unweighted aggregates, global incremental
watermarks and late-arrival limitations in [README.md](README.md) remain.
The 365-row 2025 time spine does not cover Podium's 2024 history. This first
build is not evidence of reliable subsequent incremental updates.
