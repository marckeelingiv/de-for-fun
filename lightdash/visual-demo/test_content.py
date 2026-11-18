"""Offline contract checks; no warehouse, credential or browser access."""

import copy
from datetime import date
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("visual_publish", Path(__file__).with_name("publish.py"))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class ContentTest(unittest.TestCase):
    def test_complete_separate_layout_and_exact_version_schema(self):
        charts, dashboard = module.validate("/tmp/opencode/lightdash-0.1575-swagger.json")
        self.assertEqual(len(charts), 7)
        self.assertEqual(dashboard["filters"], {"dimensions": [], "metrics": [], "tableCalculations": []})
        self.assertIn("NOT LIVE", dashboard["name"])
        slugs = {c["slug"] for c in charts}
        references = {t["properties"]["chartSlug"] for t in dashboard["tiles"] if t["type"] == "saved_chart"}
        self.assertEqual(slugs, references)
        self.assertTrue(all(s.startswith("lesson-visual-") for s in slugs))
        self.assertEqual(sum(c["chartConfig"]["type"] == "big_number" for c in charts), 3)

    def test_hour_line_is_observed_ordered_not_daily(self):
        charts, _ = module.documents()
        line = charts[3]
        query = line["metricQuery"]
        self.assertEqual(query["dimensions"], ["lesson_seg_hour"])
        self.assertEqual(query["sorts"], [{"fieldId": "lesson_seg_hour", "descending": False}])
        self.assertEqual(query["customDimensions"][0]["sql"], "${TABLE}.hour")
        self.assertEqual(line["chartConfig"]["config"]["eChartsConfig"]["series"][0]["type"], "line")
        self.assertFalse(line["chartConfig"]["config"]["eChartsConfig"]["series"][0]["smooth"])
        self.assertIn("2025", line["name"])
        self.assertEqual(len(query["metrics"]), 1)

    def test_bar_bounds_ranking_and_readback_guards(self):
        charts, dashboard = module.documents()
        for chart in charts[4:]:
            config = chart["chartConfig"]["config"]
            self.assertTrue(config["layout"]["flipAxes"])
            self.assertEqual(config["eChartsConfig"]["series"][0]["type"], "bar")
            self.assertEqual(chart["metricQuery"]["sorts"][0]["descending"], True)
            self.assertEqual(config["layout"]["xField"], chart["metricQuery"]["dimensions"][0])
        self.assertEqual(charts[5]["chartConfig"]["config"]["eChartsConfig"]["yAxis"][0]["min"], "-1")
        self.assertEqual(charts[6]["chartConfig"]["config"]["eChartsConfig"]["yAxis"][0]["max"], "1")
        module.verify_readback(dashboard, copy.deepcopy(dashboard), "dashboards")
        changed = copy.deepcopy(dashboard)
        changed["tiles"][0]["properties"]["content"] = "Live"
        with self.assertRaises(ValueError):
            module.verify_readback(dashboard, changed, "dashboards")

    def test_multi_day_source_blocks_before_any_content_write(self):
        with tempfile.NamedTemporaryFile(mode="w") as key:
            key.write("unit-test-not-a-secret")
            key.flush()
            with patch.object(module, "api", side_effect=[
                {"version": "0.1575.0"}, {"name": "DE for Fun"},
            ]) as api, patch("trino.dbapi.connect") as connection:
                connection.return_value.cursor.return_value.fetchall.return_value = [
                    [date(2025, 7, 12), date(2025, 7, 13), 2, 10000]
                ]
                with self.assertRaisesRegex(ValueError, "single-day"):
                    module.run("/tmp/opencode/lightdash-0.1575-swagger.json", key.name, publish=True)
                self.assertEqual(api.call_count, 2)
                self.assertTrue(all(len(call.args) == 2 for call in api.call_args_list))
                connection.return_value.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
