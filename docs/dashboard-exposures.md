# Declared dashboard lineage

`dbt_project/models/exposures.yml` documents the two tracked Lightdash dashboard
definitions: SEG consumes `mtt_dynamic_pricing` and `mtt_arena_bottlenecks`;
Podium consumes `mtt_ai_slas` and `mtt_merchant_sentiment`.

No dashboard owner is documented in this repository. `project-maintainers` is an
explicitly team-level placeholder, **not confirmed ownership**. No personal email,
deployed URL or maturity is asserted. The saved-chart definitions referenced by
both layouts remain missing; publication and deployment are unverified.

Dagster derives external `AssetSpec`s from dashboard entries in the loaded dbt
manifest. Model dependencies use the same translator as the dbt assets.
These specs have no compute: they do not materialize, refresh dashboards, sync
Lightdash, query data, clear caches or prove successful publication.
The existing verification gate, rebuild selection and schedule are unchanged.

## Activation is separate

The saved worktree manifest/docs and already loaded definitions were deliberately
not regenerated or reloaded for this source change. An old manifest without
exposures produces no dashboard specs. The running Dagster graph will not change
until separately authorized manifest regeneration and definitions reload.
Parsing into a temporary target only verifies definitions, not warehouse execution.

The evidence companion currently returns sources and models only. Exposure
payload expansion is deferred; even after a future Dagster reload, these nodes
will not automatically appear in the companion UI. No running UI update is claimed.
