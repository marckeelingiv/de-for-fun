"""Definition-only checks; no warehouse, services, or dashboard publication."""

import importlib
import json
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

import yaml
from dagster import AssetKey, AssetSpec
from dagster_dbt import DagsterDbtTranslator


ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = ROOT / "dbt_project/target/manifest.json"
EXPECTED = {
    "seg_arena_dashboard": {"mtt_dynamic_pricing", "mtt_arena_bottlenecks"},
    "podium_ai_merchant_dashboard": {"mtt_ai_slas", "mtt_merchant_sentiment"},
}


class OrchestrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Reuse the saved model fixture without writing/regenerating any artifacts.
        cls.manifest = json.loads(MANIFEST_PATH.read_text())
        cls.exposures = yaml.safe_load(
            (ROOT / "dbt_project/models/exposures.yml").read_text()
        )["exposures"]
        cls.manifest["exposures"] = {}
        for exposure in cls.exposures:
            name = exposure["name"]
            parents = {
                re.fullmatch(r"ref\('(\w+)'\)", ref).group(1)
                for ref in exposure["depends_on"]
            }
            if parents != EXPECTED[name]:
                raise AssertionError((name, parents))
            unique_id = f"exposure.project_sandbox.{name}"
            cls.manifest["exposures"][unique_id] = {
                **exposure,
                "unique_id": unique_id,
                "resource_type": "exposure",
                "package_name": "project_sandbox",
                "depends_on": {"nodes": [
                    f"model.project_sandbox.{parent}" for parent in sorted(parents)
                ]},
            }

    def test_import_registration_selection_and_gate_without_io(self):
        original_read = Path.read_text

        def read(path, *args, **kwargs):
            if path == MANIFEST_PATH:
                return json.dumps(self.manifest)
            return original_read(path, *args, **kwargs)

        modules = ("src.orchestration.definitions", "src.orchestration.assets",
                   "src.orchestration.resources")
        previous = {name: sys.modules.pop(name, None) for name in modules}
        try:
            with patch.object(Path, "read_text", read), \
                 patch("subprocess.Popen", side_effect=AssertionError("subprocess")), \
                 patch("subprocess.run", side_effect=AssertionError("subprocess")), \
                 patch("socket.socket.connect", side_effect=AssertionError("network")), \
                 patch("socket.socket.connect_ex", side_effect=AssertionError("network")):
                definitions = importlib.import_module("src.orchestration.definitions")
                assets = importlib.import_module("src.orchestration.assets")
                graph = definitions.defs.resolve_asset_graph()
                specs = assets.external_dashboard_specs
                self.assertEqual(len(specs), 2)
                self.assertEqual(len({spec.key for spec in specs}), 2)
                for spec in specs:
                    self.assertIsInstance(spec, AssetSpec)
                    name = spec.key.path[-1]
                    self.assertEqual(spec.key.path,
                                     ["exposure", "project_sandbox", name])
                    self.assertEqual(
                        {dep.asset_key for dep in spec.deps},
                        {AssetKey([model]) for model in EXPECTED[name]},
                    )
                    self.assertIn(spec.key, graph.get_all_asset_keys())
                    self.assertFalse(graph.get(spec.key).is_executable)
                    self.assertFalse(graph.get(spec.key).is_materializable)
                    self.assertEqual(spec.metadata["deployment_status"], "unverified")
                    self.assertEqual(spec.metadata["definition_status"], "declared")
                    self.assertEqual(spec.metadata["ownership_status"], "unconfirmed")
                    self.assertEqual(spec.metadata["chart_definitions_status"], "missing")
                    self.assertEqual(spec.metadata["owner"], "project-maintainers")
                    self.assertTrue((ROOT / spec.metadata["repository_path"]).is_file())
                    self.assertIn("deployment unverified", spec.description)
                selected = assets.dbt_rebuild_job.selection.resolve(graph)
                self.assertEqual(selected, assets.project_sandbox_dbt.keys |
                                 {assets.VERIFIED_DATA_KEY})
                for key in assets.project_sandbox_dbt.keys:
                    self.assertIn(assets.VERIFIED_DATA_KEY,
                                  graph.get(key).parent_keys)
                self.assertEqual(assets.dbt_rebuild_schedule.cron_schedule,
                                 "*/30 * * * *")

                class PrefixedTranslator(DagsterDbtTranslator):
                    def get_asset_key(self, props):
                        return super().get_asset_key(props).with_prefix("custom")

                translated = assets.dashboard_specs(self.manifest, PrefixedTranslator())
                for spec in translated:
                    self.assertEqual(
                        {dep.asset_key for dep in spec.deps},
                        {AssetKey(["custom", model])
                         for model in EXPECTED[spec.key.path[-1]]},
                    )
                self.assertEqual(assets.dashboard_specs(
                    {**self.manifest, "exposures": {}}, assets.dbt_translator), [])
        finally:
            for name in modules:
                sys.modules.pop(name, None)
                if previous[name] is not None:
                    sys.modules[name] = previous[name]

    def test_truthful_yaml_and_exposure_parity(self):
        self.assertEqual({exposure["name"] for exposure in self.exposures},
                         set(EXPECTED))
        self.assertEqual(len(self.exposures), 2)
        for exposure in self.exposures:
            self.assertEqual(exposure["type"], "dashboard")
            self.assertEqual(exposure["owner"], {"name": "project-maintainers"})
            self.assertNotIn("url", exposure)
            self.assertNotIn("maturity", exposure)
            self.assertIn("Ownership is unconfirmed", exposure["description"])


if __name__ == "__main__":
    unittest.main()
