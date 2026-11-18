"""Focused offline checks; no server, key file, or warehouse access."""

import json
import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import lightdash_small_demo as demo
from src.lightdash_content import missing_chart_references


class SmallDemoTests(unittest.TestCase):
    def test_complete_separate_scope_and_no_shared_filters(self):
        charts, dashboard = demo.documents()
        self.assertEqual(len(charts), 6)
        self.assertEqual(len({c["tableName"] for c in charts}), 4)
        self.assertEqual(
            [t["properties"]["chartSlug"] for t in dashboard["tiles"] if t["type"] == "saved_chart"],
            [c["slug"] for c in charts],
        )
        self.assertEqual(dashboard["filters"], {"dimensions": [], "metrics": [], "tableCalculations": []})
        self.assertIn("NOT LIVE", dashboard["name"])
        for c in charts:
            self.assertIn("NOT LIVE", c["description"])
            self.assertEqual(c["metricQuery"]["dimensions"], [])
            self.assertEqual(c["metricQuery"]["filters"], {})
            self.assertEqual(c["chartConfig"]["config"]["selectedField"], c["metricQuery"]["metrics"][0])
        self.assertEqual(len(missing_chart_references()), 16)

    def test_scope_mutation_rejected(self):
        source = json.loads(demo.CONTENT.read_text())
        source["charts"][0]["metric"] = "invented_metric"
        with patch.object(Path, "read_text", return_value=json.dumps(source)):
            with self.assertRaisesRegex(ValueError, "approved six"):
                demo.documents()

    def test_schema_bytes_are_exactly_pinned(self):
        with tempfile.TemporaryDirectory() as directory:
            schema = Path(directory) / "schema.json"
            schema.write_text("{}")
            with self.assertRaisesRegex(ValueError, "exact release-tag"):
                demo.validate(schema)

    def test_create_only_per_item_outcomes(self):
        good = {"charts": [{"action": "create", "data": {"slug": "test"}}], "dashboards": [], "spaces": []}
        self.assertEqual(demo.require_created(good, "charts", "test"), {"slug": "test"})
        good["charts"][0]["action"] = "update"
        with self.assertRaisesRegex(ValueError, "Unexpected publication"):
            demo.require_created(good, "charts", "test")
        good["charts"][0]["action"] = "create"
        good["spaces"] = [{"action": "update"}]
        with self.assertRaisesRegex(ValueError, "existing space"):
            demo.require_created(good, "charts", "test")

    def test_readback_rejects_changed_query_notice_and_geometry(self):
        charts, dashboard = demo.documents()
        for item, kind in ((charts[0], "charts"), (dashboard, "dashboards")):
            demo.verify_readback(item, copy.deepcopy(item), kind)
        changed = copy.deepcopy(charts[0])
        changed["metricQuery"]["filters"] = {"dimensions": {"and": []}}
        with self.assertRaisesRegex(ValueError, "changed unexpectedly"):
            demo.verify_readback(charts[0], changed, "charts")
        for path in ("notice", "geometry"):
            changed = copy.deepcopy(dashboard)
            if path == "notice":
                changed["tiles"][0]["properties"]["content"] = "LIVE!"
            else:
                changed["tiles"][1]["y"] = 0
            with self.assertRaisesRegex(ValueError, "dashboard tile"):
                demo.verify_readback(dashboard, changed, "dashboards")


if __name__ == "__main__":
    unittest.main()
