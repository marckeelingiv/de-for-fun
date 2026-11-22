# Visual lesson — historical generated demo, NOT LIVE

Separate dashboard, leaving the original six-metric dashboard intact:

<http://127.0.0.1:8080/projects/8f398e45-220e-4c65-b153-50ee54af03a7/dashboards/9e587da7-3c26-4040-bd37-86f82134b9b8>

- Three KPI cards: SEG revenue/transactions, Podium AI tokens.
- Blue line: observed SEG revenue by hour, **2025-07-12 only**, hours 18–22.
- Teal ranked vendor revenue bars (vendor IDs combined across SEG tenants).
- Purple tenant sentiment and amber tenant SLA bars, **Podium 2024**.
- Independent source periods, explicit weighting/matching/grain caveats.

`content.json` is the source. `publish.py` expands exact 0.1575.0
ChartAsCode/DashboardAsCode documents and reuses the reviewed API/secret/
readback guards from `scripts/lightdash_small_demo.py`. No CLI/schema sync,
dbt metadata edits, warehouse builds, infrastructure or schedules.

## Validate / query / publish

Use the already-installed repository environment. The isolated worktree need
not install dependencies: pass `--project` pointing at the existing checkout.
The commands below assume the environment is installed in the current checkout.

Download the exact release Swagger once, without replacing it with modern docs:
<https://raw.githubusercontent.com/lightdash/lightdash/0.1575.0/packages/backend/src/generated/swagger.json>
to `/tmp/opencode/lightdash-0.1575-swagger.json`.
Its SHA256 is checked before use:
`5bfffa765c2b2dd4c5ae25829c58015db4b6f06ae2fb9e27849e5253f19d7984`.

```sh
uv run --offline --no-sync python lightdash/visual-demo/publish.py \
  --schema /tmp/opencode/lightdash-0.1575-swagger.json
uv run --offline --no-sync python -m unittest discover \
  -s lightdash/visual-demo -p 'test_*.py' -v
```

Add `--key-file /home/marc/.local/state/de-for-fun-lesson/lightdash-api-key`
for bounded actual chart queries and fixed-project/version/release checks.
This also uses the existing Trino loopback forward `127.0.0.1:8081` to
**read** source timestamp coverage: exactly one day, 2025-07-12, 10,000 rows.
The chart-local SQL hour dimension is supported and query-verified on 0.1575.0;
it does not require changing the compiled explores. Never use this line for
multi-day input: the mart groups by hour but omits calendar date.

Publication requires explicit `--publish`; duplicate names/slugs fail closed.
`--resume-verified` permits reuse only after exact content readback, without
POSTing existing items. It is not an overwrite switch. The finished dashboard
was compacted and its category axis directions corrected through separately
scoped, reviewed API updates of **only this worker's own new assets**, then
all final content and tile queries were verified again. The publisher deliberately
has no general update path.

Browser review at 1785×863 confirmed readable rendered line/bar charts, original
three KPI values, separate periods and lower caveats. Top and lower screenshots
are recorded in the external evidence receipt, not source-controlled.

Remaining limitations: generated historical demo, not live; sentiment is a
merchant-row mean, SLA is a 0–1 stored tenant fraction, currency unit unspecified,
minimum dates are not daily history, missing hours are not zero-filled.
Native unweighted/incremental semantics remain unchanged. Legacy incomplete
layouts and upload guards are untouched.
