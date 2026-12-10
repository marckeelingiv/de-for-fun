"""Source contracts and synthetic in-memory SQL only; no CLI or warehouse IO."""

from copy import deepcopy
from pathlib import Path
import re
import shutil
import tempfile
import unittest

import duckdb
import yaml

from src.lightdash_content import CONTENT, missing_chart_references, require_chart_references


MARTS = Path(__file__).resolve().parent.parent / "dbt_project/models/marts"
SEMANTIC_TO_NATIVE = {
    "total_revenue": "total_revenue_sum",
    "transaction_count": "transaction_count_sum",
    "sales_velocity": "sales_velocity",
    "average_dwell_time": "average_dwell_time",
    "arena_bottleneck_ratio": "arena_bottleneck_ratio",
    "merchant_sentiment_score": "merchant_sentiment_score",
    "ai_sla_compliance": "ai_sla_compliance",
    "ai_token_consumption": "ai_token_consumption",
}


def load_yaml(path):
    return yaml.safe_load(path.read_text())


def native_models():
    return {
        model["name"]: model
        for domain in ("seg", "podium")
        for model in load_yaml(MARTS / domain / "schema.yml")["models"]
    }


class LightdashCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.models = native_models()
        self.metrics = load_yaml(MARTS / "metrics.yml")["metrics"]
        self.semantic = load_yaml(MARTS / "semantic_models.yml")["semantic_models"]

    def assert_parity(self, models):
        for model_name, model in models.items():
            # Lightdash 0.1575.0 translator.ts keys dimensions by column.name.
            # Hidden dimensions / display names do not bypass this intersection.
            dimensions = {column["name"] for column in model["columns"]}
            collisions = dimensions.intersection(model["config"]["meta"]["metrics"])
            self.assertFalse(
                collisions,
                f"Lightdash 0.1575.0 metric/dimension collision in {model_name}: "
                f"{sorted(collisions)}",
            )
        native = {
            name: (model_name, metric)
            for model_name, model in models.items()
            for name, metric in model["config"]["meta"]["metrics"].items()
        }
        self.assertEqual(len(native), sum(
            len(model["config"]["meta"]["metrics"]) for model in models.values()
        ))  # No duplicate metric names hidden by the lookup.
        lightdash_metrics = [m for m in self.metrics if m["type"] != "ratio"]
        self.assertEqual(set(SEMANTIC_TO_NATIVE), {metric["name"] for metric in lightdash_metrics})
        self.assertEqual(set(native), set(SEMANTIC_TO_NATIVE.values()))
        measures = {}
        for semantic in self.semantic:
            model = re.fullmatch(r"ref\('(\w+)'\)", semantic["model"]).group(1)
            for measure in semantic["measures"]:
                self.assertNotIn(measure["name"], measures)
                measures[measure["name"]] = (model, measure)
        for metric in lightdash_metrics:
            name = metric["name"]
            model_name, actual = native[SEMANTIC_TO_NATIVE[name]]
            self.assertEqual(actual["label"], metric["label"], name)
            self.assertIn("stored mart-row grain", actual["description"], name)
            if metric["type"] == "simple":
                expected_model, measure = measures[metric["type_params"]["measure"]]
                self.assertEqual(model_name, expected_model, name)
                self.assertEqual(actual["type"], measure["agg"], name)
                self.assertEqual(actual["sql"], "${TABLE}." + measure["expr"], name)
                columns = {column["name"]: column for column in models[model_name]["columns"]}
                self.assertEqual(
                    columns[measure["expr"]]["config"]["meta"]["dimension"]["type"],
                    "number", name,
                )
            else:
                self.assertEqual(metric["type"], "derived")
                dependencies = [item["name"] for item in metric["type_params"]["metrics"]]
                expression = metric["type_params"]["expr"]
                for dependency in dependencies:
                    self.assertEqual(native[SEMANTIC_TO_NATIVE[dependency]][0], model_name)
                    expression = re.sub(
                        rf"\b{re.escape(dependency)}\b",
                        lambda match: "${" + SEMANTIC_TO_NATIVE[match.group()] + "}",
                        expression,
                    )
                self.assertEqual(actual["type"], "number")
                self.assertEqual(actual["sql"], expression)
                self.assertEqual(set(re.findall(r"\$\{(\w+)\}", actual["sql"])),
                                 {SEMANTIC_TO_NATIVE[name] for name in dependencies})

    def test_source_derived_parity_and_dimension_types(self):
        lightdash_metrics = [m for m in self.metrics if m["type"] != "ratio"]
        self.assertEqual(len(lightdash_metrics), 8)
        self.assertTrue(any(m["type"] == "ratio" for m in self.metrics))
        self.assert_parity(self.models)
        for model in self.models.values():
            columns = {column["name"]: column for column in model["columns"]}
            self.assertEqual(columns["date_day"]["config"]["meta"]["dimension"]["type"],
                             "date")
            for column in columns.values():
                self.assertIn(column["config"]["meta"]["dimension"]["type"],
                              {"string", "number", "date", "timestamp", "boolean"})

    def test_derived_contract_is_ratio_of_aggregate_sums(self):
        metrics = self.models["mtt_dynamic_pricing"]["config"]["meta"]["metrics"]
        self.assertEqual(metrics["sales_velocity"]["sql"],
                         "${total_revenue_sum} / NULLIF(${transaction_count_sum}, 0)")
        for name in ("total_revenue", "transaction_count"):
            self.assertEqual(metrics[SEMANTIC_TO_NATIVE[name]]["type"], "sum")
        sentiment = self.models["mtt_merchant_sentiment"]["config"]["meta"]["metrics"]
        self.assertEqual(sentiment["merchant_sentiment_score"]["sql"],
                         "${TABLE}.sentiment_score")

    def test_mutations_are_rejected(self):
        for model, name, field, value in (
            ("mtt_dynamic_pricing", "transaction_count_sum", "type", "count"),
            ("mtt_dynamic_pricing", "sales_velocity", "sql",
             "${total_revenue_sum} / ${transaction_count_sum}"),
            ("mtt_dynamic_pricing", "sales_velocity", "sql",
             "${total_revenue_sum} / NULLIF(${missing_count}, 0)"),
            ("mtt_dynamic_pricing", "sales_velocity", "sql",
             "${total_revenue} / NULLIF(${transaction_count}, 0)"),
            ("mtt_merchant_sentiment", "merchant_sentiment_score", "sql",
             "${TABLE}.avg_sentiment"),
            ("mtt_arena_bottlenecks", "average_dwell_time", "label", "Changed"),
        ):
            with self.subTest(name=name, field=field, value=value):
                mutated = deepcopy(self.models)
                mutated[model]["config"]["meta"]["metrics"][name][field] = value
                with self.assertRaises(AssertionError):
                    self.assert_parity(mutated)
        mutated = deepcopy(self.models)
        metric = mutated["mtt_ai_slas"]["config"]["meta"]["metrics"].pop("ai_token_consumption")
        mutated["mtt_dynamic_pricing"]["config"]["meta"]["metrics"]["ai_token_consumption"] = metric
        with self.assertRaises(AssertionError):
            self.assert_parity(mutated)
        for name in ("total_revenue", "transaction_count"):
            with self.subTest(restored_collision=name):
                mutated = deepcopy(self.models)
                metrics = mutated["mtt_dynamic_pricing"]["config"]["meta"]["metrics"]
                metrics[name] = metrics.pop(SEMANTIC_TO_NATIVE[name])
                with self.assertRaisesRegex(AssertionError, "metric/dimension collision"):
                    self.assert_parity(mutated)
        for model_name, model in self.models.items():
            with self.subTest(collision_model=model_name):
                mutated = deepcopy(self.models)
                mutated[model_name]["columns"].append({
                    "name": next(iter(model["config"]["meta"]["metrics"])),
                    "config": {"meta": {"dimension": {
                        "type": "number", "hidden": True, "name": "different_display_name",
                    }}},
                })
                with self.assertRaisesRegex(AssertionError, "metric/dimension collision"):
                    self.assert_parity(mutated)

    def test_synthetic_sql_semantics_from_native_expressions(self):
        # Test evaluator for this bounded native subset, NOT the old CLI compiler.
        def expression(metrics, name):
            metric = metrics[name]
            if metric["type"] in ("sum", "average"):
                aggregate = {"sum": "sum", "average": "avg"}[metric["type"]]
                return f"{aggregate}({metric['sql'].replace('${TABLE}.', '')})"
            return re.sub(r"\$\{(\w+)\}",
                          lambda match: expression(metrics, match.group(1)),
                          metric["sql"])

        fixtures = {
            "mtt_dynamic_pricing": (
                "select * from (values (90.0, 9), (30.0, 1)) "
                "t(total_revenue, transaction_count)",
                {"total_revenue": 120, "transaction_count": 10, "sales_velocity": 12},
            ),
            "mtt_arena_bottlenecks": (
                "select * from (values (10.0, 0.1, 1), (30.0, 0.9, 99)) "
                "t(avg_dwell_time, bottleneck_ratio, ping_count)",
                {"average_dwell_time": 20, "arena_bottleneck_ratio": 0.5},
            ),
            "mtt_merchant_sentiment": (
                "select *, coalesce(round(avg_sentiment, 2), 0.0) as sentiment_score "
                "from (values (0.126, 1), (0.234, 99), (NULL, 5)) "
                "t(avg_sentiment, interaction_count)",
                {"merchant_sentiment_score": 0.12},
            ),
            "mtt_ai_slas": (
                "select * from (values (0.1, 100, 1), (0.9, 900, 99)) "
                "t(sla_compliance_rate, total_tokens_consumed, telemetry_count)",
                {"ai_sla_compliance": 0.5, "ai_token_consumption": 1000},
            ),
        }
        with duckdb.connect(":memory:") as db:
            for model, (rows, expected) in fixtures.items():
                metrics = self.models[model]["config"]["meta"]["metrics"]
                for name, value in expected.items():
                    with self.subTest(metric=name):
                        result = db.execute(
                            f"select {expression(metrics, SEMANTIC_TO_NATIVE[name])} "
                            f"from ({rows}) fixture"
                        ).fetchone()[0]
                        self.assertAlmostEqual(float(result), value)
            metrics = self.models["mtt_dynamic_pricing"]["config"]["meta"]["metrics"]
            for rows in ("(10.0, 0), (20.0, 0)", "(10.0, 1), (20.0, -1)"):
                self.assertIsNone(db.execute(
                    f"select {expression(metrics, 'sales_velocity')} "
                    f"from (values {rows}) t(total_revenue, transaction_count)"
                ).fetchone()[0])


class LightdashContentTests(unittest.TestCase):
    def test_current_two_layouts_have_sixteen_unresolved_references(self):
        self.assertEqual(len(list((CONTENT / "dashboards").glob("*.yml"))), 2)
        # Local chart exports are ignored; test the tracked layouts in isolation.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copytree(CONTENT / "dashboards", root / "dashboards")
            missing = missing_chart_references(root)
            with self.assertRaisesRegex(ValueError, "16 unresolved"):
                require_chart_references(root)
        self.assertEqual(len(missing), 16)
        self.assertEqual(len({slug for _, slug, _ in missing}), 16)
        self.assertEqual({path.name for path, _, _ in missing},
                         {"seg-arena-dashboard.yml", "podium-ai-merchant-dashboard.yml"})
        for _, slug, path in missing:
            self.assertEqual(path, root / "charts" / f"{slug}.yml")

    def test_dangling_reference_rejected_and_resolved_reference_passes(self):
        with tempfile.TemporaryDirectory(dir="/tmp/opencode") as directory:
            root = Path(directory)
            (root / "dashboards").mkdir()
            (root / "charts").mkdir()
            (root / "dashboards/example.yml").write_text(yaml.safe_dump({
                "tiles": [{"type": "saved_chart", "properties": {"chartSlug": "missing"}}],
            }))
            with self.assertRaisesRegex(ValueError, "missing.yml"):
                require_chart_references(root)
            (root / "charts/missing.yml").write_text("slug: missing\n")
            self.assertEqual(missing_chart_references(root), [])
            require_chart_references(root)


if __name__ == "__main__":
    unittest.main()
