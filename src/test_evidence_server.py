"""Isolated evidence tests: never imports the MCP suite or touches charts."""

import http.client
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from urllib.parse import quote

import duckdb

from evidence_server import APIError, Evidence, MAX_RESPONSE, ORIGIN, Server, lightdash_config


MODEL = "model.demo.example"


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        target = self.root / "dbt_project/target"
        target.mkdir(parents=True)
        models = self.root / "dbt_project/models"
        models.mkdir()
        (models / "example.sql").write_text("select id, generated_at, latest_timestamp from upstream")
        self.db = target / "dev.duckdb"
        connection = duckdb.connect(str(self.db))
        connection.execute("CREATE TABLE example AS SELECT range AS id FROM range(120)")
        # An identifier containing a quote and SQL-like text remains one identifier.
        self.hostile = 'quoted"; DROP TABLE example; --'
        connection.execute('CREATE TABLE "' + self.hostile.replace('"', '""') + '" AS SELECT 42 AS id')
        connection.execute("CREATE VIEW external_view AS SELECT * FROM read_csv_auto('/etc/passwd')")
        connection.execute("CREATE VIEW expensive AS SELECT sum(sqrt(i)) AS total FROM range(1000000000) t(i)")
        connection.close()
        node = {
            "resource_type": "model", "name": "example", "alias": "example", "schema": "main",
            "original_file_path": "models/example.sql", "patch_path": "demo://models/schema.yml",
            "raw_code": "select id, generated_at from upstream",
            "compiled_code": "select id, generated_at from upstream",
            "columns": {"id": {"name": "id", "description": "key"},
                        "generated_at": {"name": "generated_at"}},
            "depends_on": {"nodes": ["source.demo.raw.upstream"]},
        }
        self.manifest = {"metadata": {"generated_at": "2020-01-01T00:00:00Z"},
                         "nodes": {MODEL: node,
                                   "model.demo.quoted": {**node, "alias": self.hostile},
                                   "model.demo.external": {**node, "alias": "external_view"},
                                   "model.demo.missing": {**node, "alias": "missing"},
                                   "model.demo.expensive": {**node, "alias": "expensive"},
                                   "test.demo.id_not_null": {
                                       "resource_type": "test", "name": "not_null",
                                       "column_name": "id", "test_metadata": {"name": "not_null"},
                                       "depends_on": {"nodes": [MODEL]}}},
                         "sources": {"source.demo.raw.upstream": {
                             "resource_type": "source", "name": "upstream", "schema": "raw",
                             "identifier": "upstream"}}}
        self.path = target / "manifest.json"
        self.path.write_text(json.dumps(self.manifest))
        self.evidence = Evidence(root=self.root)
        self.server = Server(("127.0.0.1", 0), self.evidence)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def request(self, path, method="GET", headers=None, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), json.loads(response.read())
        finally:
            connection.close()

    def mutation_headers(self):
        return {"Origin": ORIGIN, "Content-Type": "application/json",
                "X-Evidence-Token": self.evidence.token}

    def test_health_provenance_graph_and_detail(self):
        for route in ("health", "provenance", "services", "lineage"):
            status, _, body = self.request("/api/" + route)
            self.assertEqual(status, 200)
            self.assertIn("observed_at", body)
            self.assertEqual(body["api_version"], 1)
        provenance = self.request("/api/provenance")[2]["provenance"]
        self.assertEqual(provenance["snapshot_build_provenance"], "unknown")
        graph = self.request("/api/lineage")[2]
        self.assertIn({"source": "source.demo.raw.upstream", "target": MODEL}, graph["edges"])
        detail = self.request("/api/models/" + MODEL)[2]["model"]
        self.assertEqual(detail["owner"], "not documented")
        self.assertEqual(detail["classification"], "not documented")
        self.assertEqual(detail["columns"][0]["classification"], "not documented")
        self.assertEqual(detail["source_sql"]["status"], "current_worktree_source")
        self.assertEqual(len(detail["tests"]), 1)
        self.assertEqual(detail["metadata_provenance"]["kind"], "manifest_parsed_yaml")

    def test_real_readonly_bounded_snapshot_and_stale_schema(self):
        status, _, body = self.request("/api/models/" + MODEL + "/observation")
        self.assertEqual(status, 200)
        observation = body["observation"]
        self.assertEqual(observation["row_count"], 120)
        self.assertEqual(len(observation["rows"]), 50)
        self.assertEqual(observation["schema_comparison"]["documented_columns_missing"], ["generated_at"])
        self.assertEqual(observation["schema_comparison"]["freshness_sql_references_missing"],
                         ["generated_at", "latest_timestamp"])
        connection = duckdb.connect(str(self.db), read_only=True,
                                    config={"enable_external_access": "false"})
        try:
            with self.assertRaises(duckdb.Error):
                connection.execute("DELETE FROM example")
            with self.assertRaises(duckdb.Error):
                connection.execute("SELECT * FROM read_text('/etc/passwd')")
        finally:
            connection.close()

    def test_identifier_injection_unknown_source_and_missing_relations(self):
        for model in ("unknown", "source.demo.raw.upstream", quote("example; DROP TABLE example", safe="")):
            self.assertEqual(self.request(f"/api/models/{model}/observation")[0], 404)
        observation = self.request("/api/models/model.demo.quoted/observation")[2]["observation"]
        self.assertEqual(observation["rows"], [[42]])
        self.assertEqual(self.evidence.observation(MODEL)["row_count"], 120)
        status, _, body = self.request("/api/models/model.demo.missing/observation")
        self.assertEqual(status, 422)
        self.assertEqual(body["error"]["code"], "snapshot_query_unavailable")
        self.assertNotIn(str(self.root), json.dumps(body))

    def test_external_view_blocked_and_no_sql_or_file_routes(self):
        self.assertEqual(self.request("/api/models/model.demo.external/observation")[0], 422)
        for route in ("/api/query?sql=select+1", "/api/file/etc/passwd",
                      "/api/models/" + MODEL + "?sql=select+1"):
            self.assertEqual(self.request(route)[0], 404)

    def test_real_query_interruption_and_recovery(self):
        start = time.monotonic()
        with patch("evidence_server.QUERY_SECONDS", 0.03):
            self.assertEqual(self.request("/api/models/model.demo.expensive/observation")[0], 422)
        self.assertLess(time.monotonic() - start, 2)
        self.assertEqual(self.evidence.observation(MODEL)["row_count"], 120)

    def test_host_origin_token_and_preflight(self):
        self.assertEqual(self.request("/api/health", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.request("/api/health", headers={"Origin": "http://localhost:4173"})[0], 403)
        self.assertEqual(self.request("/api/session")[0], 403)
        status, headers, session = self.request("/api/session", headers={"Origin": ORIGIN})
        self.assertEqual(status, 200)
        self.assertEqual(headers["Access-Control-Allow-Origin"], ORIGIN)
        self.assertEqual(session["token"], self.evidence.token)
        self.assertEqual(headers["Cache-Control"], "no-store")
        status, headers, _ = self.request("/api/services/docs/start", "OPTIONS", {"Origin": ORIGIN})
        self.assertEqual(status, 200)
        self.assertIn("X-Evidence-Token", headers["Access-Control-Allow-Headers"])
        good = self.mutation_headers()
        for bad in ({}, {**good, "Origin": "http://evil.example"},
                    {**good, "X-Evidence-Token": "wrong"},
                    {key: value for key, value in good.items() if key != "Origin"}):
            self.assertEqual(self.request("/api/services/docs/start", "POST", bad, "{}")[0], 403)
        self.assertEqual(self.request("/api/services/docs/start", "POST",
                                      {**good, "Content-Type": "text/plain"}, "{}")[0], 415)
        self.assertEqual(self.request("/api/services/docs/start", "POST", good, '{"sql":"x"}')[0], 400)

    @patch("evidence_server.reachable", return_value=False)
    @patch("evidence_server.subprocess.Popen")
    def test_missing_docs_duplicate_start_and_fixed_command(self, popen, _probe):
        good = self.mutation_headers()
        status, _, body = self.request("/api/services/docs/start", "POST", good, "{}")
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "missing_artifacts")
        popen.assert_not_called()
        target = self.root / "dbt_project/target"
        (target / "catalog.json").write_text("{}")
        (target / "index.html").write_text("<html></html>")
        popen.return_value.poll.return_value = None
        for _ in range(2):
            status, _, body = self.request("/api/services/docs/start", "POST", good, "{}")
            self.assertEqual(status, 200)
            self.assertTrue(body["service"]["owned"])
        self.assertEqual(popen.call_count, 1)
        argv = popen.call_args.args[0]
        self.assertIn("--no-browser", argv)
        self.assertEqual(argv[argv.index("--host") + 1], "127.0.0.1")
        self.assertNotIn("shell", popen.call_args.kwargs)

    @patch("evidence_server.reachable", return_value=True)
    @patch("evidence_server.subprocess.Popen")
    @patch("evidence_server.os.killpg")
    def test_unrelated_service_never_adopted_or_killed(self, kill, popen, _probe):
        status, _, body = self.request("/api/services/docs/start", "POST", self.mutation_headers(), "{}")
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "port_in_use_unowned")
        self.evidence.close()
        popen.assert_not_called()
        kill.assert_not_called()

    @patch("evidence_server.reachable", return_value=False)
    @patch("evidence_server.subprocess.Popen")
    def test_dagster_requires_separate_runtime_database(self, popen, _probe):
        with self.assertRaises(ValueError):
            Evidence(root=self.root, runtime_db=self.db)
        with self.assertRaises(ValueError):
            Evidence(root=self.root, runtime_db=self.root / "outside.duckdb")
        with self.assertRaises(APIError) as raised:
            self.evidence.start("dagster")
        self.assertEqual(raised.exception.code, "missing_prerequisites")
        self.evidence.runtime_db = self.root / "dbt_project/target/runtime.duckdb"
        popen.return_value.poll.return_value = None
        state = self.evidence.start("dagster")
        self.assertTrue(state["runtime_differs_from_snapshot"])
        self.assertEqual(popen.call_args.args[0],
                         ["uv", "run", "dagster", "dev", "-h", "127.0.0.1", "-p", "3000",
                          "-f", "src/orchestration/definitions.py"])
        self.assertEqual(popen.call_args.kwargs["env"]["DUCKDB_PATH"], str(self.evidence.runtime_db))
        self.assertFalse(self.evidence.runtime_db.exists())

    def test_lightdash_url_validation(self):
        for url in ("https://example.com", "http://127.0.0.1@evil.com", "file:///etc/passwd",
                    "http://user:pass@localhost:8080", "http://localhost:8080/?token=secret",
                    "http://127.0.0.1:8080\n", "http://localhost\\:8080",
                    "http://127.0.0.1:99999", "http://127.0.0.1:8080/#secret"):
            with self.assertRaises(ValueError, msg=url):
                lightdash_config(url, "project", "dashboard")
        config = lightdash_config("http://127.0.0.1:8080", "project", "dashboard")
        self.assertEqual(config["missing_prerequisites"], [])
        self.assertEqual(self.evidence.services()["lightdash"]["state"], "external")

    def test_busy_response_cap_source_path_boundary_and_start_errors(self):
        self.evidence.query_lock.acquire()
        try:
            self.assertEqual(self.request("/api/models/" + MODEL + "/observation")[0], 429)
        finally:
            self.evidence.query_lock.release()
        self.evidence.models[MODEL]["description"] = "x" * MAX_RESPONSE
        self.assertEqual(self.request("/api/models/" + MODEL)[0], 413)
        self.evidence.models[MODEL]["original_file_path"] = "../../etc/passwd"
        self.assertEqual(self.evidence.detail(MODEL)["source_sql"]["status"], "unavailable")
        with patch("evidence_server.reachable", return_value=False), \
                patch("evidence_server.subprocess.Popen", side_effect=OSError("SECRET_PROFILE")):
            target = self.root / "dbt_project/target"
            (target / "catalog.json").write_text("{}")
            (target / "index.html").write_text("")
            status, _, body = self.request("/api/services/docs/start", "POST", self.mutation_headers(), "{}")
            self.assertEqual(status, 503)
            self.assertNotIn("SECRET", json.dumps(body))


if __name__ == "__main__":
    unittest.main()
