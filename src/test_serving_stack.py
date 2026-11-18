import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import yaml

from scripts import serving_stack as stack
from src import bootstrap_storage


class ServingStackTests(unittest.TestCase):
    def test_s3_bootstrap_create_and_repeat_without_admin_calls(self):
        client = Mock()
        client.bucket_exists.side_effect = [False, True]
        bootstrap_storage.ensure_bucket(client, "synthetic-test")
        bootstrap_storage.ensure_bucket(client, "synthetic-test")
        client.make_bucket.assert_called_once_with("synthetic-test")
        self.assertEqual([call[0] for call in client.mock_calls],
                         ["bucket_exists", "make_bucket", "bucket_exists"])

    def test_s3_bootstrap_refuses_default_credentials(self):
        with patch.dict("os.environ", {}, clear=True), patch.object(bootstrap_storage, "Minio") as client:
            with self.assertRaises(SystemExit):
                bootstrap_storage.main()
            client.assert_not_called()

    def test_secret_randomness_and_uri_consistency(self):
        first, second = stack.credentials(), stack.credentials()
        self.assertTrue(first["immutable"])
        self.assertEqual(set(first["stringData"]), stack.KEYS)
        self.assertNotEqual(first["stringData"], second["stringData"])
        values = first["stringData"]
        self.assertIn(f':{values["POSTGRES_PASSWORD"]}@postgres:', values["PGCONNECTIONURI"])
        for value in values.values():
            self.assertGreaterEqual(len(value), 24)

    def test_owned_create_is_private_and_does_not_switch_context(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config"
            with patch.object(stack, "local_docker"), \
                    patch.object(stack, "output", side_effect=["[]", "private-config"]), \
                    patch.object(stack, "loopback_endpoint", return_value="https://127.0.0.1:1234"), \
                    patch.object(stack, "run") as run:
                stack.create(config)
            self.assertEqual(config.stat().st_mode & 0o777, 0o600)
            self.assertEqual(config.read_text(), "private-config")
            command = run.call_args_list[0].args
            self.assertIn("--kubeconfig-update-default=false", command)
            self.assertIn("--kubeconfig-switch-context=false", command)
            self.assertIn("127.0.0.1:0", command)
            self.assertNotIn("-p", command)
            with self.assertRaises(FileExistsError), patch.object(stack, "local_docker"), \
                    patch.object(stack, "output", return_value="[]"):
                stack.create(config)

    def test_create_refuses_existing_cluster(self):
        with patch.object(stack, "local_docker"), \
                patch.object(stack, "output", return_value='[{"name":"sandbox"}]'), \
                patch.object(stack, "run") as run:
            with self.assertRaises(ValueError):
                stack.create(Path("/unused"))
            run.assert_not_called()

    def test_secret_missing_on_existing_resources_fails_closed(self):
        with patch.object(stack, "kubectl", side_effect=[
            subprocess.CompletedProcess([], 0, ""),
            subprocess.CompletedProcess([], 0, '{"items":[{"kind":"PersistentVolumeClaim"}]}'),
        ]) as kubectl:
            with self.assertRaises(ValueError):
                stack.ensure_secret(Path("/private"), False)
            self.assertEqual(kubectl.call_count, 2)

    def test_secret_reused_without_values_or_mutation(self):
        result = subprocess.CompletedProcess([], 0, "\n".join(stack.KEYS))
        with patch.object(stack, "kubectl", return_value=result) as kubectl:
            stack.ensure_secret(Path("/private"), False)
            kubectl.assert_called_once()
            self.assertIn("go-template", kubectl.call_args.args[-1])

    def test_unknown_secret_keys_rejected(self):
        with patch.object(stack, "kubectl", return_value=subprocess.CompletedProcess([], 0, "wrong")):
            with self.assertRaises(ValueError):
                stack.ensure_secret(Path("/private"), False)

    def test_fresh_secret_uses_only_stdin_not_argv_or_apply(self):
        with patch.object(stack, "kubectl", side_effect=[
            subprocess.CompletedProcess([], 0, ""),
            subprocess.CompletedProcess([], 0, '{"items":[]}'),
            subprocess.CompletedProcess([], 0, ""),
        ]) as kubectl:
            stack.ensure_secret(Path("/private"), False)
            call = kubectl.call_args
            self.assertEqual(call.args[1:], ("create", "-f", "-"))
            self.assertEqual(json.loads(call.kwargs["input"])["kind"], "Secret")
            self.assertTrue(call.kwargs["capture_output"])

    def test_target_refuses_unowned_or_mismatched_api(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config"
            config.touch(mode=0o600)
            with patch.object(stack, "local_docker"), \
                    patch.object(stack, "output", return_value="unknown"), \
                    patch.object(stack, "kubectl") as kubectl:
                with self.assertRaises(ValueError):
                    stack.verify_target(config)
                kubectl.assert_not_called()
            bindings = json.dumps({"6443/tcp": [{"HostIp": "127.0.0.1", "HostPort": "1234"}]})
            wrong = json.dumps({"clusters": [{"cluster": {"server": "https://remote.example"}}]})
            with patch.object(stack, "local_docker"), \
                    patch.object(stack, "output", side_effect=[stack.OWNER, bindings]), \
                    patch.object(stack, "kubectl", return_value=subprocess.CompletedProcess([], 0, wrong)) as kubectl:
                with self.assertRaises(ValueError):
                    stack.verify_target(config)
                self.assertEqual(kubectl.call_count, 1)

    def test_check_only_server_dry_runs_manifests(self):
        with patch.object(stack, "verify_target"), patch.object(stack, "ensure_secret"), \
                patch.object(stack, "kubectl") as kubectl:
            stack.deploy(Path("/private"), True)
            self.assertEqual(kubectl.call_count, len(stack.FILES))
            for call in kubectl.call_args_list:
                self.assertIn("--dry-run=server", call.args)

    def test_pins_secrets_persistence_and_no_public_services(self):
        resources = []
        for name in stack.FILES:
            resources.extend(yaml.safe_load_all((stack.ROOT / "k3s" / f"{name}.yaml").read_text()))
        deployments = {r["metadata"]["name"]: r for r in resources if r["kind"] == "Deployment"}
        for name, deployment in deployments.items():
            self.assertEqual(deployment["spec"]["strategy"]["type"], "Recreate")
            spec = deployment["spec"]["template"]["spec"]
            self.assertTrue(all("emptyDir" not in volume for volume in spec["volumes"]))
            for env in spec["containers"][0].get("env", []):
                if any(key in env["name"] for key in ("PASSWORD", "SECRET", "ACCESS_KEY", "PGCONNECTIONURI")):
                    self.assertIn("secretKeyRef", env["valueFrom"])
            if name in {"lightdash", "trino"}:
                expected = {"lightdash": "lightdash/lightdash:0.1575.0", "trino": "trinodb/trino:477"}
                self.assertEqual(spec["containers"][0]["image"], expected[name])
        for resource in resources:
            if resource["kind"] == "Service":
                self.assertEqual(resource["spec"]["type"], "ClusterIP")
        trino = deployments["trino"]["spec"]["template"]["spec"]
        catalog = next(r for r in resources if r["metadata"]["name"] == "trino-config")["data"]["hive.properties"]
        self.assertIn("local.location=/data/trino\n", catalog)
        self.assertIn("hive.metastore.catalog.dir=local:///metastore\n", catalog)
        self.assertNotIn("local:///data/trino/metastore", catalog)
        self.assertEqual(trino["volumes"][1]["persistentVolumeClaim"]["claimName"], "trino-data-pvc")
        self.assertNotIn("777", json.dumps(trino))
        for probe in ("startupProbe", "readinessProbe"):
            self.assertEqual(trino["containers"][0][probe]["exec"]["command"],
                             ["/usr/lib/trino/bin/health-check"])
        lightdash = deployments["lightdash"]["spec"]["template"]["spec"]["containers"][0]
        environment = {entry["name"]: entry.get("value") for entry in lightdash["env"]}
        self.assertEqual(environment["RUDDERSTACK_ANALYTICS_DISABLED"], "true")
        self.assertEqual(environment["SCHEDULER_ENABLED"], "false")
        self.assertEqual(environment["INTERCOM_APP_ID"], "")
        self.assertIn("startupProbe", lightdash)

    def test_rustfs_is_pinned_isolated_and_ready_not_merely_live(self):
        resources = list(yaml.safe_load_all((stack.ROOT / "k3s/rustfs.yaml").read_text()))
        pvc, deployment, service = resources
        self.assertEqual(pvc["metadata"]["name"], "rustfs-pvc")
        spec = deployment["spec"]["template"]["spec"]
        self.assertEqual(spec["volumes"][0]["persistentVolumeClaim"]["claimName"], "rustfs-pvc")
        self.assertNotIn("minio-pvc", json.dumps(resources))
        self.assertEqual(spec["securityContext"], {
            "runAsUser": 10001, "runAsGroup": 10001, "fsGroup": 10001})
        self.assertEqual(spec["initContainers"][0]["command"][-1],
                         "chown 10001:10001 /data && chmod 700 /data")
        self.assertEqual(spec["initContainers"][0]["volumeMounts"][0]["name"], "rustfs-data")
        container = spec["containers"][0]
        self.assertEqual(container["image"], "rustfs/rustfs:1.0.6@sha256:ee717072290bec9b11abfc0365f8310b00df1cd9b3639943edae47bdef05044a")
        self.assertNotIn("args", container)
        self.assertFalse(container["securityContext"]["allowPrivilegeEscalation"])
        self.assertEqual(container["securityContext"]["capabilities"]["drop"], ["ALL"])
        env = {entry["name"]: entry for entry in container["env"]}
        self.assertEqual(env["RUSTFS_CONSOLE_ENABLE"]["value"], "false")
        for name, key in (("RUSTFS_ACCESS_KEY", "MINIO_ROOT_USER"),
                          ("RUSTFS_SECRET_KEY", "MINIO_ROOT_PASSWORD")):
            self.assertEqual(env[name]["valueFrom"]["secretKeyRef"],
                             {"name": "serving-credentials", "key": key})
        for probe in ("startupProbe", "readinessProbe"):
            self.assertEqual(container[probe]["httpGet"]["path"], "/health/ready")
        self.assertEqual(container["livenessProbe"]["httpGet"]["path"], "/health/live")
        self.assertEqual(service["metadata"]["name"], "minio")
        self.assertEqual(service["spec"]["selector"], {"app": "rustfs"})
        self.assertEqual([port["port"] for port in service["spec"]["ports"]], [9000])
        self.assertNotIn("minio", stack.FILES)

    def test_pipeline_clients_share_credentials_without_enabling_ingestion(self):
        for name in ("dagster", "buffer-writer", "generator-seg", "generator-podium"):
            deployment = next(r for r in yaml.safe_load_all(
                (stack.ROOT / "k3s" / f"{name}.yaml").read_text()) if r["kind"] == "Deployment")
            env = {entry["name"]: entry for entry in deployment["spec"]["template"]["spec"]["containers"][0]["env"]}
            for name, key in (("MINIO_ACCESS_KEY", "MINIO_ROOT_USER"),
                              ("MINIO_SECRET_KEY", "MINIO_ROOT_PASSWORD")):
                self.assertEqual(env[name]["valueFrom"]["secretKeyRef"],
                                 {"name": "serving-credentials", "key": key})
        trino = list(yaml.safe_load_all((stack.ROOT / "k3s/trino.yaml").read_text()))[1]
        command = trino["spec"]["template"]["spec"]["initContainers"][0]["command"][-1]
        self.assertIn("/health/ready", command)
        self.assertIn("exit 1", command)


if __name__ == "__main__":
    unittest.main()
