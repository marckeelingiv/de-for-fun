"""Bounded offline lifecycle regressions. No real cluster, service stop, build or browser."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

from scripts import lesson, lesson_release, lightdash


class LessonTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir="/tmp/opencode")
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(lesson, "STATE", self.state))

    def mock(self, target, name, **kwargs):
        return self.stack.enter_context(patch.object(target, name, **kwargs))

    def config(self):
        snapshot = self.state / "snapshot"
        manifest = self.state / "manifest"
        snapshot.write_text("untouched historical fixture")
        manifest.write_text("{}")
        return {"studio": str(self.state), "snapshot": str(snapshot), "manifest": str(manifest),
                "release": dict(lesson_release.EXISTING), "project_uuid": "12345678-1234-4234-8234-123456789abc",
                "source_hashes": {str(p): lesson_release.digest(p) for p in (snapshot, manifest)}}

    def test_private_state_refuses_public_files_and_symlinks(self):
        path = self.state / "config.json"
        lesson.save(path, {"sentinel": "kept"})
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(lesson.private_file(path)), {"sentinel": "kept"})
        link = self.state / "link"
        link.symlink_to(path)
        with self.assertRaises(OSError):
            lesson.private_file(link)
        path.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "owner-only"):
            lesson.private_file(path)

    def test_port_collision_never_spawns_or_kills_occupant(self):
        self.mock(lesson, "free_port", side_effect=ValueError("occupied"))
        popen = self.mock(lesson.subprocess, "Popen")
        kill = self.mock(lesson, "pidfd_call")
        with self.assertRaisesRegex(ValueError, "occupied"):
            lesson.launch("studio", 4173, ["node", "fixture"], self.state, {})
        popen.assert_not_called()
        kill.assert_not_called()

    def test_stop_stale_identity_does_not_signal_or_stop_any_cluster(self):
        self.mock(lesson, "matches", return_value=False)
        send = self.mock(lesson, "pidfd_call")
        command = self.mock(lesson, "command")
        lesson.stop({"studio": {"pid": 123, "start": "stale", "argv": [], "cwd": "/fixture"}})
        send.assert_not_called()
        command.assert_not_called()

    def test_stop_uses_pidfd_recheck_and_sigterm_only(self):
        process = {"pid": 123, "start": "42", "argv": ["node", "lesson_studio/serve.mjs"], "cwd": "/fixture"}
        self.mock(lesson, "matches", side_effect=[True, True, False, False])
        close = self.mock(lesson.os, "close")
        send = self.mock(lesson, "pidfd_call", side_effect=[7, 0])
        command = self.mock(lesson, "command")
        processes = {"studio": process}
        lesson.stop(processes)
        self.assertEqual(send.call_args_list[0].args, ("pidfd_open", 123, 0))
        self.assertEqual(send.call_args_list[1].args, ("pidfd_send_signal", 7, signal.SIGTERM, None, 0))
        close.assert_called_once_with(7)
        self.assertEqual(processes, {})
        command.assert_not_called()

    def test_cluster_stop_requires_exact_persisted_identity_and_owner(self):
        lesson.save(self.state / "cluster.json", {"id": "owned-original"})
        self.mock(lesson.serving_stack, "local_docker")
        self.mock(lesson.serving_stack, "output", side_effect=["replacement", "de-for-fun-serving"])
        command = self.mock(lesson, "command")
        with self.assertRaisesRegex(ValueError, "identity changed"):
            lesson.stop({})
        command.assert_not_called()

    def test_identity_change_after_pidfd_open_never_sends_signal(self):
        self.mock(lesson, "matches", side_effect=[True, False, False, False])
        self.mock(lesson.os, "close")
        call = self.mock(lesson, "pidfd_call", return_value=7)
        lesson.stop({"studio": {"pid": 123}})
        call.assert_called_once_with("pidfd_open", 123, 0)

    def test_stop_cluster_is_narrow_and_never_supabase_or_docker_stop(self):
        lesson.save(self.state / "cluster.json", {"id": "owned"})
        self.mock(lesson.serving_stack, "local_docker")
        self.mock(lesson.serving_stack, "output", side_effect=["owned", "de-for-fun-serving"])
        self.mock(lesson.serving_stack, "loopback_endpoint")
        command = self.mock(lesson, "command")
        lesson.stop({})
        command.assert_called_once_with("k3d", "cluster", "stop", "sandbox")

    def test_start_existing_release_never_rebuilds_and_opens_only_after_readiness(self):
        config = self.config()
        lesson.save(self.state / "config.json", config)
        key = self.state / "lightdash-api-key"
        key.write_text("fixture-key")
        key.chmod(0o600)
        self.mock(lesson, "cluster")
        self.mock(lesson, "dagster_environment", return_value={})
        self.mock(lesson, "free_port")
        self.mock(lesson, "launch")
        self.mock(lesson, "wait", return_value={})
        self.mock(lesson_release, "query", return_value=[["lesson_20261118_01_analytics"]])
        verify = self.mock(lesson_release, "verify")
        rebuild = self.mock(lesson_release, "rebuild")
        self.mock(lightdash, "owned_command", return_value=subprocess.CompletedProcess([], 0))
        publish = self.mock(lesson, "publish_lesson_dashboards")
        services = {name: {"reachable": True, "url": f"http://127.0.0.1:{port}",
                           "missing_prerequisites": []}
                    for name, port in (("docs", 8085), ("dagster", 3000))}
        self.mock(lesson, "http", side_effect=[{"token": "private-token"}, {"services": services}])
        self.mock(lesson, "dashboard_urls", return_value=["http://127.0.0.1:8080/projects/example/dashboards/example"])
        command = self.mock(lesson, "command")
        lesson.start(config, {}, open_tabs=False)
        publish.assert_called_once_with(config, "lesson_20261118_01_analytics")
        rebuild.assert_not_called()
        verify.assert_called_once_with(config["release"])
        command.assert_not_called()

        lesson.http.side_effect = [{"token": "private-token"}, {"services": services}]
        lesson.start(config, {}, open_tabs=True)
        self.assertEqual([call.args for call in command.call_args_list], [
            ("xdg-open", "http://127.0.0.1:4173/dashboard.html"),
            ("xdg-open", "http://127.0.0.1:3000/asset-groups"),
            ("xdg-open", "http://127.0.0.1:8085/"),
            ("xdg-open", f"http://127.0.0.1:8080/projects/{config['project_uuid']}/home"),
            ("xdg-open", "http://127.0.0.1:8080/projects/example/dashboards/example"),
        ])

        # A repeat start gets the API envelope, not a bare provenance object.
        def occupied_companion(port):
            if port == 4174:
                raise ValueError("occupied")

        lesson.free_port.side_effect = occupied_companion
        provenance = {"snapshot_path": config["snapshot"], "manifest_path": config["manifest"],
                      "mode": "saved_snapshot_read_only"}
        lesson.wait.side_effect = lambda url, *args, **kwargs: (
            {"api_version": 1, "provenance": provenance} if url.endswith("/api/provenance") else {})
        lesson.http.side_effect = [{"token": "private-token"}, {"services": services}]
        command.reset_mock()
        lesson.launch.reset_mock()
        lesson.start(config, {}, open_tabs=False)
        self.assertNotIn("companion", [call.args[0] for call in lesson.launch.call_args_list])

        provenance["snapshot_path"] = "/different/snapshot.duckdb"
        with self.assertRaisesRegex(ValueError, "different snapshot companion"):
            lesson.start(config, {}, open_tabs=True)
        command.assert_not_called()

    def test_retained_cluster_refreshes_private_api_port_before_verification(self):
        kube = self.state / "kubeconfig"
        kube.write_text("private fixture")
        kube.chmod(0o600)
        self.mock(lesson.serving_stack, "local_docker")
        self.mock(lesson.serving_stack, "output", side_effect=[
            '[{"name":"sandbox"}]', lesson.serving_stack.OWNER, "owned-id"])
        self.mock(lesson.serving_stack, "loopback_endpoint", return_value="https://127.0.0.1:54321")
        self.mock(lesson, "command")
        calls = []
        def kubectl(*args, **kwargs):
            calls.append(args)
            return Mock(stdout=json.dumps({"items": [
                {"metadata": {"name": name}} for name in ("rustfs", "postgres", "trino", "lightdash")]}))
        self.mock(lesson.serving_stack, "kubectl", side_effect=kubectl)
        def verify(path):
            self.assertEqual(calls[0], (kube, "config", "set-cluster", "k3d-sandbox",
                                       "--server", "https://127.0.0.1:54321"))
        self.mock(lesson.serving_stack, "verify_target", side_effect=verify)
        lesson.cluster()

    def test_dagster_environment_checks_real_release_inputs_before_ready(self):
        import base64
        self.mock(lesson, "launch")
        self.mock(lesson, "wait")
        self.mock(lesson.serving_stack, "kubectl", return_value=Mock(stdout=json.dumps(
            {"data": {key: base64.b64encode(b"fixture").decode() for key in
                      ("MINIO_ROOT_USER", "MINIO_ROOT_PASSWORD")}})))
        command = self.mock(lesson, "command")
        env = lesson.dagster_environment(self.config(), {})
        self.assertEqual(env["MINIO_BUCKET"], lesson_release.EXISTING["bucket"])
        self.assertEqual(env["MINIO_ARENA_PREFIX"], "historical-demo-v1/raw_arena")
        self.assertEqual(env["MINIO_S3_ENDPOINT"], env["MINIO_ENDPOINT"])
        self.assertEqual(lesson.launch.call_args.args[0:2], ("minio", 9000))
        self.assertEqual(command.call_args.args[-2:], ("src/verify_data.py", "--in-memory"))
        self.assertEqual(command.call_args.kwargs["env"]["MINIO_SECRET_KEY"], "fixture")
        command.side_effect = subprocess.CalledProcessError(1, "verify")
        with self.assertRaises(subprocess.CalledProcessError):
            lesson.dagster_environment(self.config(), {})

    def test_dashboard_discovery_is_read_only_and_rejects_invalid_ids(self):
        key = self.state / "lightdash-api-key"
        key.write_text("fixture-key")
        key.chmod(0o600)
        project = "12345678-1234-4234-8234-123456789abc"
        dashboard = "12345678-1234-4234-8234-123456789def"
        opener = MagicMock()
        response = opener.open.return_value.__enter__.return_value
        response.read.return_value = json.dumps({"status": "ok", "results": [
            {"uuid": dashboard, "name": "Revenue"}]}).encode()
        self.mock(lesson, "build_opener", return_value=opener)
        self.assertEqual(lesson.dashboard_urls(project), [
            f"http://127.0.0.1:8080/projects/{project}/dashboards/{dashboard}"])
        request = opener.open.call_args.args[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.full_url, f"http://127.0.0.1:8080/api/v1/projects/{project}/dashboards")
        response.read.return_value = json.dumps({"status": "ok", "results": [
            {"uuid": "https://untrusted.example", "name": "Invalid"}]}).encode()
        with self.assertRaisesRegex(ValueError, "Response suppressed"):
            lesson.dashboard_urls(project)

    def test_readiness_is_bounded(self):
        self.mock(lesson, "http", side_effect=OSError)
        self.mock(lesson.time, "monotonic", side_effect=[0, 2])
        with self.assertRaisesRegex(ValueError, "Readiness timeout"):
            lesson.wait("http://127.0.0.1:1/", seconds=1)

    def test_source_only_release_staging_isolates_all_three_destinations(self):
        source_manifest = lightdash.ROOT / "dbt_project/target/manifest.json"
        before = source_manifest.read_bytes() if source_manifest.exists() else None
        project = self.state / "dbt_project"
        lesson_release.stage(lightdash.ROOT, project, lesson_release.EXISTING)
        sources = (project / "models/sources.yml").read_text()
        self.assertIn("lesson_20261118_01_raw_arena", sources)
        self.assertIn("lesson_20261118_01_raw_podium", sources)
        self.assertNotIn("external_location", sources)
        self.assertIn("lesson_20261118_01_analytics", (project / "profiles.yml").read_text())
        import yaml
        profile = yaml.safe_load((project / "profiles.yml").read_text())["project_sandbox"]
        self.assertEqual(profile["target"], "trino")
        self.assertEqual(list(profile["outputs"]), ["trino"])
        self.assertNotIn("{{", (project / "profiles.yml").read_text())
        macro = (project / "macros/cross_database.sql").read_text()
        self.assertIn("s3://lesson-de-for-fun-20261118-01/historical-demo-v1/analytics/", macro)
        self.assertNotIn("s3://data-lakehouse/analytics/", macro)
        self.assertFalse((project / "target").exists())
        if before is not None:
            self.assertEqual(source_manifest.read_bytes(), before)

    def test_rebuild_changed_source_fails_before_any_sql_s3_or_build(self):
        config = self.config()
        Path(config["snapshot"]).write_text("changed")
        self.mock(lesson_release.serving_stack, "verify_target")
        query = self.mock(lesson_release, "query")
        import minio
        s3 = self.mock(minio, "Minio")
        build = self.mock(lightdash, "owned_command")
        with self.assertRaisesRegex(ValueError, "hashes changed"):
            lesson_release.rebuild(config, self.state)
        query.assert_not_called()
        s3.assert_not_called()
        build.assert_not_called()

    def test_failed_rebuild_does_not_change_persistent_release_config(self):
        config = self.config()
        lesson.save(self.state / "config.json", config)
        before = (self.state / "config.json").read_bytes()
        self.mock(lesson_release, "rebuild", side_effect=ValueError("isolated failure"))
        with self.assertRaisesRegex(ValueError, "isolated failure"):
            lesson.build_release(config)
        self.assertEqual((self.state / "config.json").read_bytes(), before)

    def test_rebuild_refuses_schema_collision_before_s3_and_preserves_previous_identity(self):
        config = self.config()
        original = dict(config["release"])
        self.mock(lesson_release.serving_stack, "verify_target")
        self.mock(lesson_release.time, "strftime", return_value="20261118_120000_")
        self.mock(lesson_release.secrets, "token_hex", return_value="abcdef12")
        query = self.mock(lesson_release, "query",
                          return_value=[["lesson_20261118_120000_abcdef12_analytics"]])
        import minio
        s3 = self.mock(minio, "Minio")
        build = self.mock(lightdash, "owned_command")
        with self.assertRaisesRegex(ValueError, "collision"):
            lesson_release.rebuild(config, self.state)
        s3.assert_not_called()
        build.assert_not_called()
        self.assertEqual(config["release"], original)
        self.assertEqual(query.call_args.args, ("SHOW SCHEMAS FROM hive",))

    def test_bad_release_identity_never_reaches_sql(self):
        query = self.mock(lesson_release, "query")
        for release in ({**lesson_release.EXISTING, "id": "x; DROP SCHEMA hive.analytics CASCADE"},
                        {**lesson_release.EXISTING, "bucket": "data-lakehouse"}):
            with self.assertRaises(ValueError):
                lesson_release.verify(release)
        query.assert_not_called()

    def test_mocked_failed_build_exports_readonly_and_never_promotes_or_destroys(self):
        import duckdb
        import minio
        config = self.config()
        original = dict(config["release"])
        self.mock(lesson_release.serving_stack, "verify_target")
        self.mock(lesson_release.serving_stack, "kubectl", return_value=Mock(stdout=json.dumps(
            {"data": {"MINIO_ROOT_USER": "Zml4dHVyZQ==", "MINIO_ROOT_PASSWORD": "Zml4dHVyZQ=="}})))
        query = self.mock(lesson_release, "query", return_value=[])
        connect = self.mock(duckdb, "connect", return_value=MagicMock())
        s3 = self.mock(minio, "Minio", return_value=Mock(bucket_exists=Mock(return_value=False)))
        forward = self.mock(lesson_release.subprocess, "Popen", return_value=Mock())
        sock = MagicMock()
        sock.__enter__.return_value.getsockname.return_value = ("127.0.0.1", 19001)
        self.mock(lesson_release.socket, "socket", return_value=sock)
        self.mock(lesson_release.socket, "create_connection", return_value=MagicMock())
        build = self.mock(lightdash, "owned_command", return_value=subprocess.CompletedProcess([], 1))
        with self.assertRaisesRegex(ValueError, "previous release unchanged"):
            lesson_release.rebuild(config, self.state)
        connect.assert_called_once_with(config["snapshot"], read_only=True)
        sql = "\n".join(call.args[0] for call in query.call_args_list)
        self.assertNotIn("DROP", sql.upper())
        self.assertNotIn("DELETE", sql.upper())
        self.assertNotIn("hive.analytics", sql)
        self.assertEqual(s3.return_value.fput_object.call_count, 4)
        s3.return_value.remove_objects.assert_not_called()
        s3.return_value.remove_bucket.assert_not_called()
        self.assertNotIn("--full-refresh", build.call_args.args[0])
        self.assertEqual(build.call_args.kwargs["timeout"], 600)
        self.assertEqual(config["release"], original)
        forward.return_value.terminate.assert_called_once()
        forward.return_value.wait.assert_called_once_with(timeout=10)

    def test_lifecycle_companion_cleanup_never_escalates(self):
        from src.evidence_server import Evidence
        evidence = Evidence.__new__(Evidence)
        process = Mock()
        evidence.process_groups = {"docs": 123}
        evidence.processes = {"docs": process}
        evidence.graceful_shutdown = True
        kill = self.mock(os, "killpg")
        evidence.stop_owned("docs")
        kill.assert_called_once_with(123, signal.SIGTERM)


class LightdashLessonTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir="/tmp/opencode")
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name)
        self.config = {"release": dict(lesson_release.EXISTING)}
        self.path = self.state / "config.json"
        lesson.save(self.path, self.config)
        key = self.state / "lightdash-api-key"
        key.write_text("never-print-fixture")
        key.chmod(0o600)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for name, value in (("local_cli", Path("/fixture/cli")), ("local_node", Path("/fixture/node")),
                            ("compatible_dbt", lightdash.ROOT / "lightdash/dbt/.venv/bin")):
            self.stack.enter_context(patch.object(lightdash, name, return_value=value))
        self.stack.enter_context(patch.object(lesson_release, "verify"))
        self.stack.enter_context(patch.object(lesson.serving_stack, "verify_target"))
        self.run = self.stack.enter_context(patch.object(lightdash, "run", return_value=0))
        self.opener = Mock()
        self.stack.enter_context(patch("urllib.request.build_opener", return_value=self.opener))
        self.uuid = "12345678-1234-4234-8234-123456789abc"
        self.project = {"name": "DE for Fun", "projectUuid": self.uuid}
        self.warehouse = {"warehouseConnection": {"type": "trino", "host": "trino",
                          "port": 8081, "dbname": "hive", "schema": "lesson_20261118_01_analytics"}}

    def responses(self, *values, empty=False):
        from io import BytesIO
        self.opener.open.side_effect = [
            BytesIO(json.dumps({"results": value}).encode())
            for value in ({"version": lightdash.VERSION, "healthy": True,
                           "requiresOrgRegistration": empty}, *values)]

    def test_duplicate_and_known_uuid_mismatch_never_mutate(self):
        for known, projects in ((None, [self.project, self.project]),
                                ("87654321-1234-4234-8234-123456789abc", [self.project])):
            if known:
                self.config["project_uuid"] = known
                lesson.save(self.path, self.config)
            self.responses(projects)
            with self.assertRaises(ValueError):
                lightdash.sync_lesson(self.path)
            self.run.assert_not_called()
            self.assertEqual(self.opener.open.call_args.args[0].get_method(), "GET")

    def test_guarded_create_persists_uuid_and_uses_server_not_loopback_warehouse(self):
        self.responses([], {}, [self.project], self.warehouse)
        lightdash.sync_lesson(self.path)
        calls = self.opener.open.call_args_list
        request = calls[2].args[0]
        self.assertEqual(request.get_method(), "POST")
        body = json.loads(request.data)
        self.assertEqual(body["name"], "DE for Fun")
        self.assertEqual(body["warehouseConnection"]["host"], "trino")
        self.assertNotIn("never-print-fixture", request.full_url)
        persisted = json.loads(lesson.private_file(self.path))
        self.assertEqual(persisted["project_uuid"], self.uuid)
        self.assertIn("lightdash_sync", persisted)
        self.run.assert_called_once()
        self.assertEqual(self.run.call_args.args[0], ["deploy", "--target", "trino"])
        self.assertEqual(self.run.call_args.kwargs["release"], lesson_release.EXISTING)
        self.assertNotIn("never-print-fixture", self.path.read_text())

    def test_current_sync_is_idempotent_and_warehouse_mismatch_is_not_overwritten(self):
        self.responses([self.project], self.warehouse)
        lightdash.sync_lesson(self.path)
        self.run.reset_mock()
        self.responses([self.project], self.warehouse)
        lightdash.sync_lesson(self.path)
        self.run.assert_not_called()
        bad = {"warehouseConnection": {**self.warehouse["warehouseConnection"], "schema": "analytics"}}
        self.responses([self.project], bad)
        with self.assertRaisesRegex(ValueError, "warehouse differs"):
            lightdash.sync_lesson(self.path)
        self.run.assert_not_called()

    def test_api_error_does_not_expose_key_and_does_not_deploy(self):
        self.opener.open.side_effect = OSError("never-print-fixture")
        with self.assertRaisesRegex(ValueError, "Response suppressed") as error:
            lightdash.sync_lesson(self.path)
        self.assertNotIn("never-print-fixture", str(error.exception))
        self.run.assert_not_called()

    def test_empty_instance_bootstraps_then_reuses_demo_token(self):
        from scripts.lesson_lightdash import ACCOUNT_FILE

        with patch("scripts.lesson_lightdash.require_owned_forward"):
            (self.state / "lightdash-api-key").unlink()
            self.config.update(project_uuid=self.uuid, lightdash_sync="old-server")
            lesson.save(self.path, self.config)
            self.responses({}, {"isSetupComplete": False}, {}, {"token": "demo-token"},
                           [self.project], self.warehouse, empty=True)
            lightdash.sync_lesson(self.path)
            self.assertEqual([call.args[0].get_method() for call in self.opener.open.call_args_list],
                             ["GET", "POST", "POST", "PATCH", "POST", "GET", "GET"])
            account_path = self.state / ACCOUNT_FILE
            self.assertEqual(json.loads(lesson.private_file(account_path))["api_key"], "demo-token")
            self.opener.open.reset_mock()
            self.responses([self.project], self.warehouse)
            lightdash.sync_lesson(self.path)
            self.assertTrue(all(call.args[0].get_method() == "GET"
                                for call in self.opener.open.call_args_list))

    def test_populated_instance_without_credentials_is_not_modified(self):
        (self.state / "lightdash-api-key").unlink()
        self.responses()
        with self.assertRaisesRegex(ValueError, "already has an organization"):
            lightdash.sync_lesson(self.path)
        self.assertEqual(self.opener.open.call_count, 1)
        self.run.assert_not_called()

    def test_browser_handoff_sets_session_cookie_and_redirects(self):
        from http.client import HTTPConnection
        from threading import Thread
        from types import SimpleNamespace
        from urllib.parse import urlsplit
        from scripts.lesson_lightdash import ACCOUNT_FILE, open_project

        lesson.save(self.state / ACCOUNT_FILE, {"email": "demo@example.invalid", "password": "fixture"})
        project = f"http://127.0.0.1:8080/projects/{self.uuid}/home"
        responses = []

        def fetch(url):
            target = urlsplit(url)
            connection = HTTPConnection(target.hostname, target.port, timeout=3)
            try:
                for path in ("/wrong", target.path):
                    connection.request("GET", path)
                    response = connection.getresponse()
                    responses.append((response.status, response.getheader("Set-Cookie"),
                                      response.getheader("Location")))
                    response.read()
            finally:
                connection.close()

        workers = []

        def open_url(url):
            worker = Thread(target=fetch, args=(url,))
            workers.append(worker)
            worker.start()

        with (patch("scripts.lesson_lightdash.require_owned_forward"),
              patch("scripts.lesson_lightdash.LightdashAPI") as api):
            api.return_value.cookies = [
                SimpleNamespace(name="connect.sid", value="fixture", path="/", secure=False),
            ]
            open_project(project, self.state, open_url)
        for worker in workers:
            worker.join(timeout=3)
        self.assertEqual(responses, [
            (404, None, None),
            (303, "connect.sid=fixture; Path=/; HttpOnly; SameSite=Lax", project),
        ])

    def test_failed_sync_keeps_confirmed_uuid_but_never_marks_success(self):
        self.responses([], {}, [self.project], self.warehouse)
        self.run.side_effect = ValueError("partial sync failure")
        with self.assertRaisesRegex(ValueError, "partial"):
            lightdash.sync_lesson(self.path)
        config = json.loads(lesson.private_file(self.path))
        self.assertEqual(config["project_uuid"], self.uuid)
        self.assertNotIn("lightdash_sync", config)
        self.responses([self.project], self.warehouse)
        self.run.side_effect = None
        self.opener.open.reset_mock()
        lightdash.sync_lesson(self.path)
        self.assertTrue(all(call.args[0].get_method() == "GET"
                            for call in self.opener.open.call_args_list))


if __name__ == "__main__":
    unittest.main()
