# A modular local stack for DE for Fun

## Outcome

Run the same arena workload through two local stacks, switch one component at a time, and show which results agree. Start with named, tested combinations. Add a provider when there is a second real implementation or a new episode that needs it. A profile is ready to film when a fresh local deployment can reproduce the input, build the tables, and query the result through the advertised dashboard.

## Starting point

The five reels describe the logical stack. The physical paths in this repo differ. The development path can mount Parquet in DuckDB and build dbt models into a local file. The recorded serving rebuild used historical snapshot input, RustFS, Trino and dbt. Its receipt verifies the tables and representative queries and explicitly records that Lightdash schema sync was skipped. The Makefile also describes the legacy deployment as using RustFS. Capture the actual store, build engine, serving engine and publication status for each run before labeling it MinIO or calling it live. See [serving release](../lightdash/SERVING_RELEASE.md), [lesson lifecycle](lesson.md) and [serving stack](serving-stack.md).

## Proposed profile and command surface

Keep the current bare `make demo` behavior for the recorded lesson. Add a separate entry point such as `make stack-check STACK=arena-trino`. Implement describe, start, build, check and stop through one profile resolver used by Make, Python and orchestration. Describe should show the resolved services, input, destinations and enabled features without starting anything. Start should reuse healthy dependencies. Stop should target only services owned by that profile. A new build gets a separate destination from the last successful build.

Example profile, proposed rather than executable today:

```yaml
dataset: arena-snapshot-v1
storage: minio
build_engine: trino
transform: dbt-core
orchestrator: dagster
serve_engine: trino
dashboard: superset
```

Keep provider defaults in one place. Profiles select providers and may override resource limits, ports and dataset locations. Resolve host and in-cluster addresses separately. Supply credentials through environment variables or Kubernetes Secrets. Validate combinations before deployment: a DuckDB build followed by a Trino-served dashboard requires an explicit export and registration step. A snapshot-only run can omit the broker, generators and consumer entirely. Pin local service images, adapters and dashboard drivers per supported profile and document first-run downloads, licenses and observed memory usage.

## Implementation sequence

| Phase | Repository work | Acceptance check |
|---|---|---|
| 1. Freeze the reference | Select a bounded historical fixture with provenance and checksum. Define the four source tables, types, tenant partitions and stable business keys using the existing definitions in `src/config.py`. Record a baseline dbt result and one arena query for a fixed tenant and date. Keep the historical release read-only. | Repeated reference builds produce the same key sets, counts and chart result. Capture what was built fresh versus reused. |
| 2. Resolve configuration once | Extend the existing config and serving lifecycle. Pass the resolved S3 bucket, prefix, endpoint, region, path style, TLS settings, catalog, schemas and DuckDB path to bootstrap, buffer, mount, dbt and serving steps. Replace the literal analytics path in `dbt_project/macros/cross_database.sql`. Pass an explicit kubeconfig/context through Trino commands instead of changing the current context in `scripts/dbt_trino.sh`. | Two profiles can read one immutable prefix, write to distinct destinations, and run consecutively without changing the active cluster context or reusing a stale dbt manifest. |
| 3. Separate dataset registration from building | Wrap the existing DuckDB mount and Trino catalog/table registration behind the same operation: register this dataset in this engine. Keep engine-specific SQL and metadata services alongside each implementation. Run the shared dbt project with an explicit target, profiles directory and per-run artifact directory. Keep dialect differences in the existing cross-database macros. | Build both targets against identical Parquet inputs. Compare full mart key sets, null handling and integer counts, then compare float measures using documented tolerances. Test exact versus approximate percentiles only on models that actually use them. |
| 4. Separate work from scheduling | Expose independently callable operations for register, build, validate and publish with explicit dataset, run ID and optional affected date or partition. Adapt `src/orchestration/assets.py` to call them while retaining Dagster's dbt asset lineage. Add a local Prefect flow only after the same operations succeed from the CLI. Have both record the input version, parameters, output location and failure stage. | Trigger the same bounded build from CLI, Dagster and Prefect. Interrupt it before publication, retry the same input, and verify one completed result with no duplicate rows. Keep concurrent builds in separate destinations and serialize promotion of the active result. |
| 5. Make serving explicit | Use Trino directly for Trino-built tables. For a DuckDB-built mart served by Trino, export the completed mart to versioned Parquet, register it, and verify source and served totals before promoting the view used by BI. Keep chart definitions in provider-specific directories. Start with one Superset chart and one equivalent Lightdash chart. Keep the existing Lightdash publication checks and local credential setup. Declare the DuckDB-direct MCP reader as a separate consumer capability. | Query the published relation through the actual dashboard connection. Check that one pinned tenant/date returns the same ranking and totals as the build output. Record a dashboard read separately from a successful dbt build. |
| 6. Package and exercise the combinations | Reuse `k3s/` manifests and `scripts/serving_stack.py` to deploy only selected dependencies. Add focused config and contract tests to the existing unittest workflow. Run existing lesson, serving and MCP tests against their original entry points. Supply the snapshot and semantic manifest when checking MCP so a skipped test is visible. | From a clean local setup, bring up each supported profile, build, open the chart, stop and restart. Verify the existing lesson still opens and a failed experimental build leaves the previous chart readable. |

## First two open-source video options

### A. Can two query engines find the same arena bottleneck?

**Stack:** MinIO / DuckDB then Trino / dbt Core / Dagster / Apache Superset. Use one verified local MinIO instance for both runs. If filming on the existing RustFS deployment, put RustFS on the reel. Superset connects to Trino for the final chart.

1. Freeze the same arena Parquet files and show their snapshot ID. Pick one tenant and date. Define the busiest zone by ping count, and the most congested by high-dwell share. The answer can differ.
2. Build with DuckDB, then change only the build engine and rerun with Trino. Compare the result tables before opening BI. Aggregate congestion by zone as the sum of high-dwell counts divided by the sum of ping counts. Break equal rankings by zone name for repeatable output.
3. Reveal the two rankings and the actual counts, then show the Trino result in Superset. For a shorter follow-up, hold the Trino tables fixed and spin only Lightdash to Superset. Use identical filters and metric definitions in both charts.

**Ready to film when** both engines pass the same fixture checks, the zone rankings are explained, and Superset reads the verified Trino relation. Phases 1–3 and the Trino-to-Superset portion of phase 5 deliver this episode without waiting for Prefect.

### B. What happens when yesterday’s concession sales arrive today?

**Stack:** MinIO / DuckDB / dbt Core / self-hosted Prefect / Lightdash open-source core. Show the local Trino serving hop in the diagram. Keep the input, dbt model, serving path and dashboard identical for the Dagster reference and Prefect run.

1. Split a fixed concession-sales fixture into an initial batch and a held-back batch with older event timestamps. Record expected daily transaction count and revenue from the complete fixture. Open the dashboard on the incomplete day.
2. Deliver the late batch. The current pricing mart filters incremental input using the maximum processed event timestamp. An older sale can be missed. Give the build an explicit affected-day input and recompute whole affected groups from source. Include the actual day in the grouping key: the current model derives it from the minimum timestamp while grouping by tenant, vendor, item and hour. Use a two-day fixture with matching hours to catch accidental merging. Recompute any rankings or window metrics whose scope extends beyond the repaired groups.
3. Run the repair from Prefect, publish the verified DuckDB output to the serving relation, and refresh Lightdash. Rerun the same repair. Show initial, corrected and repeated totals against a clean full rebuild.

**Ready to film when** both orchestrators reach the same result, the late sale is counted exactly once, the second day stays correct, and the dashboard displays the corrected total. A historical dashboard disconnected from the repaired output cannot establish this result.

## Adding a future provider

Start with a pair of profiles that differ in one field. Write down the input the new provider consumes, the output its downstream consumer needs and the existing acceptance query it must pass. Implement the smallest real integration at that boundary. For another S3-compatible store this may be just deployment and endpoint configuration. For a transformation tool replacing dbt it includes equivalent mart schemas, metric definitions and a way to supply metadata to any consumer that reads dbt artifacts. Mark optional features per profile until exercised. Add the working pair to the supported combinations table with its dependency versions, fixture ID and last verified source commit.

**First deliverable:** a single command that runs the frozen arena comparison on DuckDB and Trino and prints the two zone rankings alongside the fixture ID. This proves the modular boundary before investing in a second scheduler or dashboard.

Local component references: [dbt Core](https://github.com/dbt-labs/dbt-core), [MinIO community source](https://github.com/minio/minio), [DuckDB](https://github.com/duckdb/duckdb), [Trino](https://github.com/trinodb/trino), [Dagster](https://github.com/dagster-io/dagster), [Apache Superset](https://github.com/apache/superset), [Prefect](https://github.com/PrefectHQ/prefect), and [Lightdash open-source core](https://github.com/lightdash/lightdash).
