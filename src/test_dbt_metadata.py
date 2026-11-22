"""Metadata coverage against real SELECT outputs on empty in-memory sources."""

from pathlib import Path
import re
from types import SimpleNamespace
import unittest

import duckdb
from jinja2 import Environment, StrictUndefined
import yaml


PROJECT = Path(__file__).resolve().parent.parent / "dbt_project"


class DbtMetadataTests(unittest.TestCase):
    def test_raw_and_base_types_and_required_field_checks(self):
        sources = yaml.safe_load((PROJECT / "models/sources.yml").read_text())
        bases = yaml.safe_load((PROJECT / "models/base/schema.yml").read_text())
        tables = [table for source in sources["sources"] for table in source["tables"]]
        self.assertEqual(len(tables), 4)
        self.assertEqual(len(bases["models"]), 4)
        for node in tables + bases["models"]:
            for column in node["columns"]:
                label = f"{node['name']}.{column['name']}"
                self.assertTrue(column.get("data_type"), label)
                checks = column.get("data_tests", column.get("tests", []))
                if column["name"] == "generated_at":
                    self.assertNotIn("not_null", checks, label)
                else:
                    self.assertIn("not_null", checks, label)

    def test_every_model_output_and_source_column_is_described_once(self):
        patches = {}
        sources = {}
        for path in (PROJECT / "models").rglob("*.yml"):
            document = yaml.safe_load(path.read_text())
            for model in document.get("models", []):
                self.assertNotIn(model["name"], patches, f"Duplicate patch: {path}")
                patches[model["name"]] = model
            for source in document.get("sources", []):
                self.assertTrue(source.get("description", "").strip(), path)
                for table in source["tables"]:
                    self.assertTrue(table.get("description", "").strip(), path)
                    sources[source["name"], table["name"]] = table
                    self.assert_described_columns(table)

        # No saved DuckDB, target, remote service or dbt profile is opened.
        with duckdb.connect(":memory:") as db:
            for (source, name), table in sources.items():
                columns = ", ".join(f'"{c["name"]}" {c["data_type"]}'
                                    for c in table["columns"])
                db.execute(f'create table "{source}__{name}" ({columns})')
            env = Environment(undefined=StrictUndefined)
            env.globals["return"] = lambda value: value
            macros = (PROJECT / "macros/cross_database.sql").read_text()
            pending = {path.stem: path for path in
                       (PROJECT / "models").rglob("*.sql")}
            self.assertEqual(set(patches), set(pending))
            built = set()
            while pending:
                ready = [name for name, path in pending.items()
                         if set(re.findall(r"ref\('(\w+)'\)", path.read_text())) <= built]
                self.assertTrue(ready, f"Unresolved model dependencies: {pending}")
                for name in ready:
                    path = pending.pop(name)
                    sql = env.from_string(macros + path.read_text()).render(
                        target=SimpleNamespace(type="duckdb"),
                        config=lambda **kwargs: "",
                        ref=lambda model: f'"{model}"',
                        source=lambda source, table: f'"{source}__{table}"',
                        is_incremental=lambda: False,
                        trino_s3_properties=lambda model: None,
                    )
                    db.execute(f'create view "{name}" as {sql}')
                    actual = {row[0] for row in db.execute(
                        f'describe "{name}"').fetchall()}
                    model = patches[name]
                    self.assertTrue(model.get("description", "").strip(), name)
                    self.assert_described_columns(model)
                    self.assertEqual(actual, {c["name"] for c in model["columns"]},
                                     f"YAML/SELECT column mismatch: {name}")
                    built.add(name)

    def assert_described_columns(self, node):
        columns = node["columns"]
        self.assertEqual(len(columns), len({c["name"] for c in columns}),
                         f"Duplicate columns: {node['name']}")
        for column in columns:
            self.assertTrue(column.get("description", "").strip(),
                            f"{node['name']}.{column['name']}")
