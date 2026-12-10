"""Isolated unit tests for the semantic layer Makefile targets, demo runbook, and YAML definitions."""

from pathlib import Path
import re
import subprocess
import unittest

import yaml


REPO_ROOT = Path(__file__).resolve().parent.parent
MAKEFILE_PATH = REPO_ROOT / "Makefile"
DEMO_DOC_PATH = REPO_ROOT / "docs" / "semantic-layer-demo.md"
MARTS_DIR = REPO_ROOT / "dbt_project" / "models" / "marts"
SEMANTIC_MODELS_PATH = MARTS_DIR / "semantic_models.yml"
METRICS_PATH = MARTS_DIR / "metrics.yml"
TIME_SPINE_PATH = MARTS_DIR / "time_spine.yml"
SAVED_QUERIES_PATH = MARTS_DIR / "saved_queries.yml"
SEMANTIC_LAYER_DIR = REPO_ROOT / "semantic_layer"
COMPOSE_PATH = SEMANTIC_LAYER_DIR / "docker-compose.yml"
PROFILES_PATH = SEMANTIC_LAYER_DIR / "profiles.yml"
ENV_EXAMPLE_PATH = SEMANTIC_LAYER_DIR / ".env.example"

SEMANTIC_TARGETS = (
    "semantic-seed",
    "semantic-up",
    "semantic-check",
    "semantic-refresh",
    "semantic-down",
    "semantic-bi-up",
    "semantic-bi-down",
    "test-semantic",
)


class SemanticStackTests(unittest.TestCase):
    def test_makefile_defines_semantic_targets_and_help(self):
        content = MAKEFILE_PATH.read_text(encoding="utf-8")
        phony_lines = [
            line for line in content.splitlines() if line.startswith(".PHONY:")
        ]
        phony_text = "\n".join(phony_lines)

        for target in SEMANTIC_TARGETS:
            self.assertIn(target, phony_text, f"{target} missing from .PHONY")
            self.assertRegex(
                content,
                rf"(?m)^{re.escape(target)}:",
                f"{target}: rule missing in Makefile",
            )
            self.assertIn(
                f"make {target}",
                content,
                f"help entry missing for make {target}",
            )

        bi_up_match = re.search(
            r"(?ms)^semantic-bi-up:\n(.*?)(?=^\S|\Z)", content
        )
        self.assertIsNotNone(bi_up_match)
        bi_up_body = bi_up_match.group(1)
        self.assertIn("stop metricflow-server", bi_up_body)
        self.assertIn("--profile bi-tools up -d --build flowproxy", bi_up_body)

    def test_makefile_dry_run_resolves_all_semantic_targets(self):
        result = subprocess.run(
            ["make", "-n", *SEMANTIC_TARGETS],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("src/seed_semantic_duckdb.py", result.stdout)
        self.assertIn("unittest src.test_semantic_stack", result.stdout)

    def test_demo_runbook_covers_beats_b5_b6_and_warehouse_swap(self):
        self.assertTrue(DEMO_DOC_PATH.is_file(), "docs/semantic-layer-demo.md missing")
        doc = DEMO_DOC_PATH.read_text(encoding="utf-8")

        required_snippets = (
            "make semantic-up",
            "make semantic-check",
            "make semantic-down",
            "Beat B5",
            "semantic_models.yml",
            "metrics.yml",
            "saved_queries.yml",
            "time_spine.yml",
            "make dbt-parse",
            "make semantic-refresh",
            "/admin/refresh",
            "Beat B6",
            "/health",
            "/metrics",
            "/dimensions",
            "/query",
            '"explain": true',
            '"cached": false',
            '"cached": true',
            "/saved-queries",
            "/mcp",
            "tools/list",
            "tools/call",
            "query_metrics",
            "http://localhost:8080/docs",
            "make semantic-bi-up",
            "make semantic-bi-down",
            "psql -h localhost -p 5432 -U semantic -d semantic_layer",
            "DBT_WAREHOUSE",
            "duckdb",
            "trino",
            "postgres",
            "snowflake",
            "bigquery",
            "databricks",
            "redshift",
        )
        for snippet in required_snippets:
            self.assertIn(snippet, doc, f"Demo doc missing expected content: {snippet}")
        self.assertIn("single-writer lock", doc.lower())

    def test_existing_dbt_semantic_yaml_files_are_valid(self):
        semantic_models = yaml.safe_load(
            SEMANTIC_MODELS_PATH.read_text(encoding="utf-8")
        )
        self.assertIsInstance(semantic_models, dict)
        self.assertGreaterEqual(len(semantic_models.get("semantic_models", [])), 4)

        metrics = yaml.safe_load(METRICS_PATH.read_text(encoding="utf-8"))
        self.assertIsInstance(metrics, dict)
        self.assertGreaterEqual(len(metrics.get("metrics", [])), 8)

        time_spine = yaml.safe_load(TIME_SPINE_PATH.read_text(encoding="utf-8"))
        self.assertIsInstance(time_spine, dict)
        self.assertEqual(time_spine["models"][0]["name"], "time_spine_daily")

    @unittest.skipUnless(
        SAVED_QUERIES_PATH.is_file(),
        "post-merge: saved_queries.yml not present in isolated w3 worktree",
    )
    def test_post_merge_saved_queries_and_ratio_metric(self):
        saved = yaml.safe_load(SAVED_QUERIES_PATH.read_text(encoding="utf-8"))
        self.assertIsInstance(saved, dict)
        self.assertGreaterEqual(len(saved.get("saved_queries", [])), 1)

        metrics = yaml.safe_load(METRICS_PATH.read_text(encoding="utf-8"))
        metric_types = {m.get("type") for m in metrics.get("metrics", [])}
        self.assertIn("ratio", metric_types)

    @unittest.skipUnless(
        COMPOSE_PATH.is_file(),
        "post-merge: semantic_layer/ not present in isolated w3 worktree",
    )
    def test_post_merge_semantic_layer_compose_and_profiles(self):
        compose = yaml.safe_load(COMPOSE_PATH.read_text(encoding="utf-8"))
        services = compose.get("services", {})
        for svc in ("redis", "dbt-runner", "metricflow-server", "nginx", "flowproxy"):
            self.assertIn(svc, services, f"Missing compose service: {svc}")
        self.assertIn("bi-tools", services["flowproxy"].get("profiles", []))

        self.assertTrue(PROFILES_PATH.is_file())
        profiles = yaml.safe_load(PROFILES_PATH.read_text(encoding="utf-8"))
        outputs = profiles["project_sandbox"]["outputs"]
        for warehouse in (
            "duckdb",
            "trino",
            "postgres",
            "snowflake",
            "bigquery",
            "databricks",
            "redshift",
        ):
            self.assertIn(warehouse, outputs, f"Missing profile output: {warehouse}")

        self.assertTrue(ENV_EXAMPLE_PATH.is_file())
        for script_name in ("setup.sh", "healthcheck.sh", "refresh.sh"):
            self.assertTrue((SEMANTIC_LAYER_DIR / "scripts" / script_name).is_file())


if __name__ == "__main__":
    unittest.main()
