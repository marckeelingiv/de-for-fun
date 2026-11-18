# Isolated legacy compatibility tooling (Linux x64)

This is a **local compiler fixture**, not approval to deploy. The main project
remains on dbt-core 1.11.11. Only this opt-in tooling environment uses Core
1.9.11 / dbt-trino 1.9.3 / Python 3.13, with @lightdash/{cli,common,warehouses}
0.1575.0 and Node 22.23.5. `package-lock.json` and `dbt/uv.lock` pin transitives
and distribution integrity. Neither lock is a vulnerability certification.

**Legacy risk:** Core 1.9 is deprecated. This environment
exists for bounded local compatibility with the retained server pin, not to
recommend these versions for a new production deployment. CLI dependencies
include deprecated packages. A supported production-stack upgrade requires a
separate server/database migration decision; do not change k3s to fix tooling.

## Provision explicitly, never as a command fallback

Requires installed uv, Linux Bubblewrap/user namespaces, make and g++; no global
tool installation/change. Use the normal project environment for the checker.
Run from the repository root. Public package downloads are the only network IO:

```sh
uv sync --project lightdash/dbt --locked --python 3.13 --no-build
curl --fail --location https://nodejs.org/dist/v22.23.5/node-v22.23.5-linux-x64.tar.xz \
  --output /tmp/opencode/node-v22.23.5-linux-x64.tar.xz
echo 'cdeb8670a0c81f51b4dc4ac61919f9b1ad917b304bf8221eb939570663d240f8  /tmp/opencode/node-v22.23.5-linux-x64.tar.xz' | sha256sum --check
mkdir -p lightdash/.tools
tar -xJf /tmp/opencode/node-v22.23.5-linux-x64.tar.xz -C lightdash/.tools
env -i HOME=/tmp/opencode PATH="$PWD/lightdash/.tools/node-v22.23.5-linux-x64/bin:/usr/bin:/bin" \
  lightdash/.tools/node-v22.23.5-linux-x64/bin/npm \
  --userconfig=/tmp/opencode/npm-user-empty --globalconfig=/tmp/opencode/npm-global-empty \
  --cache=/tmp/opencode/npm-cache --prefix lightdash ci --ignore-scripts \
  --engine-strict --no-audit --no-fund --registry=https://registry.npmjs.org
uv run --offline --no-sync python -m scripts.check_lightdash --build-native
```

Use nonexistent/empty dedicated npm config paths, not user credential-bearing
configuration. The official archive's published SHA256 is checked above; the
wrapper additionally checks the extracted Node binary SHA256. This is integrity
pinning against the public official release, not independent signed provenance.
Python wheels/archives are hashed in the uv lock. The npm lock contains only
public npm registry URLs and integrity hashes (474 package records).

`--ignore-scripts` is essential: the old CLI's install hooks send tracking.
Node 20 is only the old CLI's optimization recommendation, not an engine gate.
It does **not** meet the current locked Azure/sanitize-html transitive engines.
Node 22.23.5 satisfies those declarations (`npm ci --engine-strict`) and is
exercised by the full compiler fixture; no engine override or ignored gate.
The transitive lz4 0.6.5 tarball includes Mach-O binaries, so loading the CLI on
Linux before rebuilding fails `invalid ELF header`. `--build-native` runs only
the bundled node-gyp 11.5.0 against bundled Node headers, with network denied,
and makes **only lz4's installed package directory** writable. It does not run
npm hooks or download headers. Other package hooks (CLI, cpu-features, fsevents,
ssh2) remain disabled; tested Trino compilation needs none of them.

## Repeat offline proof

```sh
uv run --offline --no-sync python -m scripts.check_lightdash
```

The checker fails if a tool, runtime/checksum, namespace sandbox or assertion is
unavailable. It does not install anything or fall back to global CLI/dbt.
The old compiler runs with cleared environment, isolated PID/proc and network namespaces,
minimal read-only runtime/tool mounts, isolated HOME/config and a writable
temporary `/work` backed by `/tmp/opencode/lightdash-proof-*`. No original
`dbt_project/target`, private home/config, credentials or warehouse is mounted.
Only this owned bounded process group is cleaned up, then temporary files.

The check:

1. Copies source models/macros/tests/project/profile, never saved artifacts.
   **Staging only:** moves column `config.meta` to column `meta`. Core 1.9
   otherwise leaves these definitions in `column.config.meta`, invisible to
   0.1575.0. It rejects ambiguous duplicate metadata rather than choosing a winner.
   Model `config.meta`, SQL, semantic models and metrics remain unchanged.
2. Parses all 14 current models, four semantic models and eight MetricFlow
   definitions with real Core 1.9.11/Trino 1.9.3. Checks manifest v12 and exact
   native model/column metadata. Parse makes no warehouse connection.
3. Creates an **explicitly synthetic compiled fixture** for the four marts,
   derived from that parse. It does not label a parse manifest compiled or
   overwrite the saved manifest. Synthetic `compiled_code` is not production SQL.
4. Executes the actual pinned CLI command entry point, `getDbtVersion`, Nunjucks profile renderer,
   AJV Trino converter and compile handler, without mocking compiler/analytics.
   Outbound telemetry fails in the denied-network sandbox; any config writes
   stay in its temporary HOME. Default and overridden transport/port are tested.
5. Requires four non-error explores, all eight metric keys/labels/types/inputs,
   actual quoted Trino relations/dimension types, and exact generated aggregate
   SQL, including ratio-of-sums with `NULLIF`. An empty compilation cannot pass.
6. Proves parse-only skipped compilation returns zero explores, and a real
   metric/dimension collision produces a compiler error. Those intentional
   negative outputs are not the successful acceptance result.

The manual deploy Make target explicitly selects `lightdash/dbt` for the wrapper
and its child uv command. It requires the exact 1.9.11 launcher in that environment
and absolute checksum-pinned Node binary. Root dbt 1.11.11, another supported
external environment, missing tools and injected Node override variables cannot
silently change the compiler. The normal deploy path retains real dbt
compilation/catalog access (no fixture skip flags), closed stdin, suppressed
third-party output, owned-process cleanup and explicit remote configuration.
It was tested with mocks only; no deploy command has been executed here.

This proves local metadata/compiler compatibility, **not** actual full-project
warehouse compilation, Trino SQL execution/freshness, configured project
ownership, live server version, schema sync or dashboard publication. Warehouse
compilation/catalog access still requires real serving relations and approved
runtime access. The sixteen missing charts and publication guard are unchanged.

## Runtime gate

Unauthenticated loopback checks during this work found no listeners at
`127.0.0.1:8080/api/v1/health` or `127.0.0.1:8081/v1/info`.
No service was started/stopped/reloaded. No private configuration or credential
store was read. The remaining choice is to authorize access to the intended
existing retained-version Lightdash/Trino services and verify their version,
project and serving release, or separately plan a supported-stack upgrade.
Do not infer server health/version from this compiler fixture.
