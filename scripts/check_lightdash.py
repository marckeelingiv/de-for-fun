"""Bounded, network-denied exact compiler proof. Never opens a saved warehouse."""

import json
from pathlib import Path
import shutil
import signal
import sys
import tempfile

from scripts.lightdash import ROOT, local_cli, local_node, owned_command, stage_project
from src.test_lightdash_compatibility import SEMANTIC_TO_NATIVE, native_models


def sandbox(root, work):
    """Minimal read-only tool/runtime mounts; no home, credentials, repo target or net."""
    python = (root / "lightdash/dbt/.venv/bin/python").resolve()
    # uv-managed interpreter alias must resolve inside the sandbox too.
    runtime = python.parent.parent.parent
    uv = Path(shutil.which("uv")).resolve()
    command = [
        "bwrap", "--unshare-net", "--unshare-pid", "--die-with-parent",
        "--ro-bind", "/usr", "/usr",
        "--symlink", "usr/bin", "/bin", "--symlink", "usr/lib", "/lib",
        "--symlink", "usr/lib", "/lib64", "--proc", "/proc", "--dev", "/dev",
        "--tmpfs", "/tmp",
        "--ro-bind", str(runtime), str(runtime),
        "--ro-bind", str(root / "lightdash"), str(root / "lightdash"),
        "--ro-bind", str(uv), "/uv", "--bind", str(work), "/work",
        "--chdir", "/work", "--clearenv",
    ]
    env = {
        "HOME": "/work/home", "XDG_CONFIG_HOME": "/work/home/.config",
        "PATH": f"{local_node(root).parent}:{root}/lightdash/dbt/.venv/bin:/usr/bin",
        "UV_CACHE_DIR": "/work/cache", "UV_PYTHON_DOWNLOADS": "never",
        "DBT_SEND_ANONYMOUS_USAGE_STATS": "false", "DBT_LOG_PATH": "/work/logs",
        "PYTHONDONTWRITEBYTECODE": "1", "DO_NOT_TRACK": "1",
    }
    for key, value in env.items():
        command.extend(["--setenv", key, value])
    return command + ["--"]


def main():
    if not __debug__:
        raise RuntimeError("Compiler assertions must not be disabled with Python optimization.")
    if sys.argv[1:] not in ([], ["--build-native"]):
        raise ValueError("Only --build-native is supported (local lz4 rebuild, no installs).")
    local_cli(ROOT)  # No executable or network fallback.
    models = native_models()
    with tempfile.TemporaryDirectory(prefix="lightdash-proof-", dir="/tmp/opencode") as tmp:
        work = Path(tmp)
        (work / "home").mkdir()
        project = work / "dbt_project"
        stage_project(ROOT, project)
        base = sandbox(ROOT, work)

        def run(argv):
            result = owned_command(base + argv, timeout=90)
            if result.returncode:
                raise ValueError("Isolated compatibility fixture failed; not a deployment proof.")

        if sys.argv[1:] == ["--build-native"]:
            # npm ci --ignore-scripts suppresses the CLI's tracking hooks, but lz4
            # ships Mach-O binaries. Rebuild ONLY that reviewed native dependency
            # with bundled headers/node-gyp, offline; never run npm lifecycle hooks.
            package = ROOT / "lightdash/node_modules/lz4"
            build = base[:-1] + ["--bind", str(package), str(package), "--"]
            node = local_node(ROOT)
            tools = node.parent.parent
            result = owned_command(build + [
                str(node), str(tools / "lib/node_modules/npm/node_modules/node-gyp/bin/node-gyp.js"),
                "rebuild", "--directory", str(package), "--nodedir", str(tools),
                "--python", str(ROOT / "lightdash/dbt/.venv/bin/python"),
            ], timeout=90)
            if result.returncode:
                raise ValueError("Offline native dependency build failed.")

        run(["/uv", "run", "--offline", "--no-sync", "--project",
             str(ROOT / "lightdash/dbt"), "python", "-c",
             "from importlib.metadata import version; "
             "assert version('dbt-core') == '1.9.11'; "
             "assert version('dbt-trino') == '1.9.3'"])
        run(["/uv", "run", "--offline", "--no-sync", "--project",
             str(ROOT / "lightdash/dbt"), "dbt", "parse",
             "--project-dir", "/work/dbt_project", "--profiles-dir", "/work/dbt_project",
             "--target", "trino", "--no-partial-parse"])
        manifest_path = project / "target/manifest.json"
        manifest = json.loads(manifest_path.read_text())
        assert manifest["metadata"]["dbt_version"] == "1.9.11"
        assert manifest["metadata"]["adapter_type"] == "trino"
        assert manifest["metadata"]["dbt_schema_version"].endswith("/v12.json")
        assert len(manifest["semantic_models"]) == 4
        assert len(manifest["metrics"]) >= 8
        assert len([m for m in manifest["metrics"].values() if m["type"] != "ratio"]) == 8
        assert len([n for n in manifest["nodes"].values()
                    if n["resource_type"] == "model"]) == 14
        # Build an explicitly synthetic compiled-model fixture from parsed metadata.
        # No original target was read; parse-only nodes are NOT compiled evidence.
        fixture_nodes = {}
        for key, node in manifest["nodes"].items():
            if node["name"] not in models:
                continue
            source = models[node["name"]]
            assert node["meta"] == source["config"]["meta"]
            for column in source["columns"]:
                assert node["columns"][column["name"]]["meta"] == column["config"]["meta"]
            node.update(compiled=True, compiled_code="select 1 as synthetic_fixture")
            fixture_nodes[key] = node
        assert len(fixture_nodes) == 4
        manifest["nodes"] = fixture_nodes
        manifest_path.write_text(json.dumps(manifest))
        run([str(local_node(ROOT)), str(ROOT / "lightdash/check-compiler.cjs")])
        # Also prove the actual CLI command parser/entry point, not only its
        # exported compiler. These skip flags are confined to synthetic fixtures.
        run(["/uv", "run", "--offline", "--no-sync", "--project",
             str(ROOT / "lightdash/dbt"), str(local_node(ROOT)), str(local_cli(ROOT)),
             "compile", "--project-dir", "/work/dbt_project",
             "--profiles-dir", "/work/dbt_project", "--target", "trino",
             "--skip-dbt-compile", "--skip-warehouse-catalog"])
        explores = json.loads((work / "explores.json").read_text())
        actual = {}
        for explore in explores:
            model = models[explore["name"]]
            table = explore["tables"][explore["name"]]
            assert table["sqlTable"] == f'"hive"."analytics"."{explore["name"]}"'
            for name, metric in table["metrics"].items():
                expected = model["config"]["meta"]["metrics"][name]
                assert metric["type"] == expected["type"]
                assert metric["label"] == expected["label"]
                assert metric["sql"] == expected["sql"]
                sql = metric["compiledSql"]
                assert "${" not in sql
                assert metric["tablesReferences"] == [explore["name"]]
                actual[name] = sql
            for column in model["columns"]:
                assert table["dimensions"][column["name"]]["type"] == (
                    column["config"]["meta"]["dimension"]["type"])
        assert set(actual) == set(SEMANTIC_TO_NATIVE.values())
        assert actual == {
            "total_revenue_sum": 'SUM("mtt_dynamic_pricing".total_revenue)',
            "transaction_count_sum": 'SUM("mtt_dynamic_pricing".transaction_count)',
            "sales_velocity": '(SUM("mtt_dynamic_pricing".total_revenue)) / NULLIF('
                              '(SUM("mtt_dynamic_pricing".transaction_count)), 0)',
            "average_dwell_time": 'AVG("mtt_arena_bottlenecks".avg_dwell_time)',
            "arena_bottleneck_ratio": 'AVG("mtt_arena_bottlenecks".bottleneck_ratio)',
            "merchant_sentiment_score": 'AVG("mtt_merchant_sentiment".sentiment_score)',
            "ai_sla_compliance": 'AVG("mtt_ai_slas".sla_compliance_rate)',
            "ai_token_consumption": 'SUM("mtt_ai_slas".total_tokens_consumed)',
        }
        for name, sql in sorted(actual.items()):
            print(f"{name}: {sql}")
        print("PASS: dbt 1.9.11/Trino parse, old profile parser, four synthetic explores, "
              "eight native metrics. No live compilation, query, sync or content publication.")
    return 0


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    sys.exit(main())
