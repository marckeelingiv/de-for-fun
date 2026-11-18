# Small historical-demo dashboard

Separate approved six-chart subset, **not live ingestion**. `content.json`
defines the exact native fields and complete eight-tile layout (two notices,
six aggregate big numbers). No tenant/merchant/interaction detail is displayed.
All original six tenants are covered across their respective domains, not joined
into an invented cross-domain tenant. Date, grain, unweighted averaging and
tenant-safe match limitations are prominent notices; no shared filters or trends.
AI SLA is a fraction (about 0.888), not an already-scaled percentage.

Published project: `8f398e45-220e-4c65-b153-50ee54af03a7` (**DE for Fun**).
Dashboard:
<http://127.0.0.1:8080/projects/8f398e45-220e-4c65-b153-50ee54af03a7/dashboards/ba07f1e1-16ca-4f78-b105-7bac00a40791>

Publication/readback and six actual uncached metric queries were verified on
Lightdash **0.1575.0**, pointing at `hive.lesson_20261118_01_analytics`.
This is API/query acceptance, **not browser visual acceptance**.
See `lightdash/SERVING_RELEASE.md` for source/rebuild provenance.

## Focused validation

From the repository root, using the existing environment:

```sh
uv run --offline --no-sync python -m unittest src.test_lightdash_small_demo -v
curl --fail --location \
  https://raw.githubusercontent.com/lightdash/lightdash/0.1575.0/packages/backend/src/generated/swagger.json \
  --output /tmp/opencode/lightdash-0.1575-swagger.json
uv run --offline --no-sync python -m scripts.lightdash_small_demo \
  --schema /tmp/opencode/lightdash-0.1575-swagger.json
```

The helper requires the exact schema SHA256
`5bfffa765c2b2dd4c5ae25829c58015db4b6f06ae2fb9e27849e5253f19d7984`;
it validates expanded `ChartAsCode` and `DashboardAsCode` documents using the
already-installed `jsonschema`. Validation is offline after the explicit fetch.
No npm/global CLI, tool provisioning, schema sync, build, or legacy-layout
publication is involved. The existing sixteen-missing-chart guard is unchanged.

## Bounded API check / create-only publication

Adding `--key-file /home/marc/.local/state/de-for-fun-lesson/lightdash-api-key`
performs authenticated read-only checks plus six aggregate and four tenant-scope
queries, bounded to 1/10 rows. The key is read privately into memory, never argv,
output, or a config mutation. Each HTTP request has a 60-second timeout.
The fixed endpoint/project/version/release checks fail closed.

`--publish` additionally enables the explicitly approved content writes:
check duplicates, create six charts before the layout, verify every creation
outcome and read back each item. Existing slugs are refused, never overwritten.
This initial publication is already complete: **do not rerun to update content**.
`--resume-verified` is solely for a reviewed partial creation: matching existing
items must pass readback equality and are skipped without any POST. A mismatch
or unexpected per-item outcome stops immediately; no automatic retry/rollback.

Initial publication stopped after the first chart because the server added empty
`metricOverrides`, `additionalMetrics`, and `customDimensions` defaults. Those
exact defaults are now explicit. The reviewed resume verified/reused that chart
and created the other five plus layout; no existing content was overwritten.
