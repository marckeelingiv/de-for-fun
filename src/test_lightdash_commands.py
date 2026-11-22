"""Offline fixtures/mocks and harmless synthetic processes; never execute a CLI."""

from contextlib import redirect_stdout
from contextvars import Context
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from dbt.adapters.trino.connections import HttpScheme, TrinoCredentialsFactory
from dbt.config.renderer import ProfileRenderer
from dbt_common.context import set_invocation_context
from jinja2 import Environment
import yaml

from scripts import lightdash


class LightdashCommandTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir="/tmp/opencode")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.env = {
            "PATH": "/fixture/bin",
            "HOME": "/not-to-be-read",
            "LIGHTDASH_URL": "https://example.invalid",
            "LIGHTDASH_PROJECT": "12345678-1234-4234-8234-123456789abc",
            "LIGHTDASH_API_KEY": "secret-do-not-log",
        }
        project = self.root / "dbt_project"
        project.mkdir()
        for name in ("dbt_project.yml", "profiles.yml"):
            (project / name).write_text((lightdash.ROOT / "dbt_project" / name).read_text())
        for name in ("models", "macros", "tests", "target", "logs"):
            (project / name).mkdir()
            (project / name / "sentinel").write_text("untouched")
        self.subprocess = patch.object(lightdash.subprocess, "run")
        self.call = self.subprocess.start()
        self.addCleanup(self.subprocess.stop)
        self.call.return_value = subprocess.CompletedProcess([], 0)
        self.owned = patch.object(lightdash, "owned_command")
        self.deploy_call = self.owned.start()
        self.addCleanup(self.owned.stop)
        self.deploy_call.return_value = subprocess.CompletedProcess([], 0)
        self.dbt_bin = self.root / "lightdash/dbt/.venv/bin"
        self.node = self.root / "lightdash/.tools/fixture/bin/node"
        self.dbt = patch.object(lightdash, "compatible_dbt", return_value=self.dbt_bin)
        self.dbt.start()
        self.addCleanup(self.dbt.stop)
        self.node_patch = patch.object(lightdash, "local_node", return_value=self.node)
        self.node_patch.start()
        self.addCleanup(self.node_patch.stop)

    def tool(self, version=lightdash.VERSION):
        package = self.root / "lightdash/node_modules/@lightdash/cli"
        package.mkdir(parents=True, exist_ok=True)
        (package / "package.json").write_text(json.dumps({
            "name": "@lightdash/cli", "version": version,
            "bin": {"lightdash": "index.js"},
        }))
        entry = package / "index.js"
        entry.write_text("NOT A REAL CLI")
        entry.chmod(0o700)
        binary = self.root / "lightdash/node_modules/.bin/lightdash"
        binary.parent.mkdir(parents=True, exist_ok=True)
        if not binary.exists():
            binary.symlink_to(entry)
        return binary

    def run_command(self, args):
        return lightdash.run(args, self.root, self.env)

    def test_missing_wrong_and_malformed_local_tool_never_execute(self):
        with self.assertRaisesRegex(ValueError, "project-local"):
            self.run_command(["deploy", "--target", "trino"])
        self.tool("0.3416.2")
        with self.assertRaisesRegex(ValueError, "exactly 0.1575.0"):
            self.run_command(["deploy", "--target", "trino"])
        package = self.root / "lightdash/node_modules/@lightdash/cli/package.json"
        package.write_text("not-json secret-do-not-log")
        with self.assertRaisesRegex(ValueError, "project-local"):
            self.run_command(["deploy", "--target", "trino"])
        self.call.assert_not_called()
        self.deploy_call.assert_not_called()

    def test_untrusted_binary_and_escaping_entry_are_rejected(self):
        binary = self.tool()
        binary.unlink()
        binary.write_text("WRONG TOOL")
        binary.chmod(0o700)
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.run_command(["deploy", "--target", "trino"])
        package = self.root / "lightdash/node_modules/@lightdash/cli/package.json"
        metadata = json.loads(package.read_text())
        metadata["bin"]["lightdash"] = "../../outside"
        package.write_text(json.dumps(metadata))
        with self.assertRaisesRegex(ValueError, "escapes"):
            self.run_command(["deploy", "--target", "trino"])
        self.call.assert_not_called()
        self.deploy_call.assert_not_called()

    def test_explicit_configuration_required_without_values_in_errors(self):
        self.tool()
        for key in ("LIGHTDASH_URL", "LIGHTDASH_PROJECT", "LIGHTDASH_API_KEY"):
            with self.subTest(key=key):
                value = self.env.pop(key)
                with self.assertRaisesRegex(ValueError, "requires explicit"):
                    self.run_command(["deploy", "--target", "trino"])
                self.env[key] = value
        for key, value in (
            ("LIGHTDASH_PROJECT", "$(echo secret-do-not-log)"),
            ("LIGHTDASH_URL", "https://user:secret-do-not-log@example.invalid"),
            ("LIGHTDASH_URL", "https://example.invalid?key=secret-do-not-log"),
        ):
            original = self.env[key]
            self.env[key] = value
            with self.assertRaises(ValueError) as error:
                self.run_command(["deploy", "--target", "trino"])
            self.assertNotIn("secret-do-not-log", str(error.exception))
            self.env[key] = original
        self.call.assert_not_called()
        self.deploy_call.assert_not_called()

    def test_unsupported_or_ambiguous_arguments_never_execute(self):
        for args in (
            [], ["deploy"], ["deploy", "--target", "dev"],
            ["deploy", "--target", "trino", "--create", "oops"],
            ["deploy", "--target", "trino; echo secret-do-not-log"],
            ["download"], ["preview"], ["stop-preview"], ["config"], ["compile"],
            ["upload", "--force"], ["lint", "--path", "somewhere"],
        ):
            with self.subTest(args=args), self.assertRaisesRegex(ValueError, "Unsupported"):
                self.run_command(args)
        self.call.assert_not_called()
        self.deploy_call.assert_not_called()

    def test_lesson_deploy_selects_only_metric_marts_with_real_compile(self):
        from scripts import lesson_release
        self.tool()
        original_stage = lesson_release.stage
        with patch.object(lesson_release, "stage",
                          side_effect=lambda root, project, release:
                          original_stage(lightdash.ROOT, project, release)):
            lightdash.run(["deploy", "--target", "trino"], self.root, self.env,
                          release=lesson_release.EXISTING)
        argv = self.deploy_call.call_args.args[0]
        self.assertEqual(argv[argv.index("--select") + 1:], list(lightdash.LESSON_MODELS))
        self.assertEqual(set(lightdash.LESSON_MODELS), {
            "mtt_arena_bottlenecks", "mtt_dynamic_pricing",
            "mtt_merchant_sentiment", "mtt_ai_slas",
        })
        self.assertNotIn("--skip-dbt-compile", argv)
        self.assertNotIn("--skip-warehouse-catalog", argv)
        self.assertNotIn("--ignore-errors", argv)

    def test_deploy_fixed_argv_isolated_context_and_artifacts(self):
        binary = self.tool()
        self.env.update({
            "CI": "true",
            "LIGHTDASH_PROXY_AUTHORIZATION": "do-not-inherit",
            "DBT_TARGET": "dev", "DBT_PROFILES_DIR": "/saved",
            "DBT_TARGET_PATH": "/saved/target", "DBT_LOG_PATH": "/saved/logs",
            "NODE_OPTIONS": "--require=/saved/inject.js", "NODE_PATH": "/saved/modules",
            "UV_PROJECT_ENVIRONMENT": "/saved/env", "UV_CONFIG_FILE": "/saved/uv.toml",
        })

        def inspect_call(argv, **kwargs):
            project = Path(argv[argv.index("--project-dir") + 1])
            env = kwargs["env"]
            self.assertEqual(argv, [
                "uv", "run", "--offline", "--no-sync", "--project",
                str(self.root / "lightdash/dbt"), str(self.node), str(binary), "deploy",
                "--project-dir", str(project), "--profiles-dir", str(project),
                "--target", "trino", "--use-dbt-list", "false",
            ])
            self.assertTrue(project.is_relative_to("/tmp/opencode"))
            self.assertNotEqual(project, self.root / "dbt_project")
            self.assertFalse((project / "target").exists())
            self.assertFalse((project / "logs").exists())
            self.assertEqual((project / "models/sentinel").read_text(), "untouched")
            self.assertEqual(env["DBT_TARGET_PATH"], str(project / "target"))
            self.assertTrue(Path(env["DBT_LOG_PATH"]).is_relative_to(project.parent))
            self.assertEqual(env["DBT_SEND_ANONYMOUS_USAGE_STATS"], "false")
            self.assertEqual(env["CI"], "true")  # Safety is the version gate, not CI stripping.
            self.assertEqual(env["PATH"], f"{self.node.parent}:{self.dbt_bin}:/fixture/bin")
            self.assertTrue(Path(env["HOME"]).is_dir())
            self.assertFalse((Path(env["HOME"]) / ".config/lightdash/config.yaml").exists())
            self.assertNotIn("LIGHTDASH_PROXY_AUTHORIZATION", env)
            self.assertNotIn("DBT_TARGET", env)
            self.assertNotIn("DBT_PROFILES_DIR", env)
            self.assertNotIn("NODE_OPTIONS", env)
            self.assertNotIn("NODE_PATH", env)
            self.assertNotIn("UV_CONFIG_FILE", env)
            self.assertEqual(env["UV_PROJECT_ENVIRONMENT"],
                             str(self.root / "lightdash/dbt/.venv"))
            self.assertEqual(env["UV_NO_CONFIG"], "true")
            self.assertEqual(env["UV_PYTHON_DOWNLOADS"], "never")
            for key in ("LIGHTDASH_URL", "LIGHTDASH_PROJECT", "LIGHTDASH_API_KEY"):
                self.assertEqual(env[key], self.env[key])
            self.assertNotIn(self.env["LIGHTDASH_API_KEY"], " ".join(argv))
            self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
            self.assertEqual(kwargs["stdout"], subprocess.DEVNULL)
            self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
            self.assertEqual(kwargs["timeout"], 300)
            self.assertFalse(kwargs.get("shell", False))
            self.assertEqual(kwargs["cwd"], self.root)
            return subprocess.CompletedProcess(argv, 0)

        self.deploy_call.side_effect = inspect_call
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.run_command(["deploy", "--target", "trino"]), 0)
        self.deploy_call.assert_called_once()
        lightdash.compatible_dbt.assert_called_once_with(expected="1.9.11")
        argv = self.deploy_call.call_args.args[0]
        self.assertFalse(Path(argv[argv.index("--project-dir") + 1]).exists())
        for name in ("target", "logs"):
            self.assertEqual((self.root / "dbt_project" / name / "sentinel").read_text(),
                             "untouched")

    def test_failure_and_timeout_are_secret_safe_and_warn_partial_change(self):
        self.tool()
        for failure in (
            subprocess.CompletedProcess([], 1),
            subprocess.TimeoutExpired(["secret-do-not-log"], 300, output="secret-do-not-log"),
            OSError("secret-do-not-log"),
        ):
            self.deploy_call.side_effect = failure if isinstance(failure, Exception) else None
            self.deploy_call.return_value = failure
            with self.assertRaisesRegex(ValueError, "partially changed") as error:
                self.run_command(["deploy", "--target", "trino"])
            self.assertNotIn("secret-do-not-log", str(error.exception))

    def test_inherited_ci_cannot_bypass_unsupported_dbt_gate(self):
        self.tool()
        self.dbt.stop()
        with patch.object(lightdash.metadata, "distribution") as distribution:
            distribution.return_value.version = "1.11.11"
            for ci in ("true", "false"):
                self.env["CI"] = ci
                with self.subTest(ci=ci), \
                        self.assertRaisesRegex(ValueError, "isolated locked"):
                    self.run_command(["deploy", "--target", "trino"])
        self.call.assert_not_called()
        self.deploy_call.assert_not_called()

    def test_supported_but_nonisolated_environment_is_rejected(self):
        self.tool()
        lightdash.compatible_dbt.return_value = Path("/other/environment/bin")
        with self.assertRaisesRegex(ValueError, "no environment fallback"):
            self.run_command(["deploy", "--target", "trino"])
        self.deploy_call.assert_not_called()

    def test_publication_blocked_before_cli_even_with_resolved_slugs(self):
        with patch.object(lightdash, "require_chart_references", side_effect=ValueError("16 unresolved")), \
                self.assertRaisesRegex(ValueError, "16 unresolved"):
            lightdash.run(["upload"], lightdash.ROOT, self.env)
        content = self.root / "lightdash"
        (content / "dashboards").mkdir(parents=True)
        (content / "charts").mkdir()
        (content / "dashboards/example.yml").write_text(yaml.safe_dump({
            "tiles": [{"type": "saved_chart", "properties": {"chartSlug": "example"}}],
        }))
        (content / "charts/example.yml").write_text("slug: example\n")
        with self.assertRaisesRegex(ValueError, "shape and compiled field readiness"):
            self.run_command(["upload"])
        self.call.assert_not_called()
        self.deploy_call.assert_not_called()

    def test_lint_is_only_local_source_tests_and_content_check(self):
        with patch.object(lightdash, "require_chart_references", side_effect=ValueError("16 unresolved")), \
                self.assertRaisesRegex(ValueError, "16 unresolved"):
            lightdash.run(["lint"], lightdash.ROOT, self.env)
        self.assertEqual(self.call.call_args.args[0], [
            "uv", "run", "--offline", "--no-sync", "python", "-m", "unittest",
            "src.test_lightdash_compatibility", "-v",
        ])


class DbtCompatibilityGateTests(unittest.TestCase):
    def test_exact_supported_core_range_and_cloud_launcher_rejection(self):
        with tempfile.TemporaryDirectory(dir="/tmp/opencode") as directory:
            binary = Path(directory) / "dbt"
            binary.write_text("from dbt.cli.main import cli\nsys.exit(cli())\n")
            binary.chmod(0o700)
            core = Mock(entry_points=[SimpleNamespace(
                group="console_scripts", name="dbt", value="dbt.cli.main:cli")])
            with patch.object(lightdash.metadata, "distribution", return_value=core), \
                    patch.object(lightdash.metadata, "version", return_value="1.9.3") as adapter, \
                    patch.object(lightdash.sys, "executable", str(Path(directory) / "python")), \
                    patch.dict(os.environ, {"CI": "true"}):
                for version in ("1.4.0", "1.5.9", "1.6.0", "1.7.0", "1.8.0", "1.9.99"):
                    with self.subTest(supported=version):
                        core.version = version
                        self.assertEqual(lightdash.compatible_dbt(), Path(directory))
                for version in ("1.3.9", "1.10.0", "1.11.11", "2.0.0", "1.9.0rc1", "garbage"):
                    with self.subTest(unsupported=version):
                        core.version = version
                        with self.assertRaisesRegex(ValueError, "fallback are forbidden"):
                            lightdash.compatible_dbt()
                core.version = "1.9.10"
                with self.assertRaisesRegex(ValueError, "Deploy blocked"):
                    lightdash.compatible_dbt(expected="1.9.11")
                core.version = "1.9.11"
                self.assertEqual(lightdash.compatible_dbt(expected="1.9.11"), Path(directory))
                adapter.return_value = "1.10.2"
                with self.assertRaisesRegex(ValueError, "Deploy blocked"):
                    lightdash.compatible_dbt(expected="1.9.11")
                adapter.return_value = "1.9.3"
                core.version = "1.9.0"
                binary.write_text("from dbt_cloud.cli import cli\nsys.exit(cli())\n")
                with self.assertRaisesRegex(ValueError, "Cloud CLI substitution"):
                    lightdash.compatible_dbt()
                binary.unlink()
                with self.assertRaisesRegex(ValueError, "Deploy blocked"):
                    lightdash.compatible_dbt()

    def test_missing_core_and_wrong_entrypoint_fail_closed(self):
        with patch.object(lightdash.metadata, "distribution",
                          side_effect=lightdash.metadata.PackageNotFoundError):
            with self.assertRaisesRegex(ValueError, "Deploy blocked"):
                lightdash.compatible_dbt()
        with patch.object(lightdash.metadata, "distribution") as distribution:
            distribution.return_value.version = "1.9.0"
            distribution.return_value.entry_points = []
            with self.assertRaisesRegex(ValueError, "Deploy blocked"):
                lightdash.compatible_dbt()


class OwnedProcessTests(unittest.TestCase):
    def test_timeout_and_early_leader_exit_kill_children_without_late_writes(self):
        # Only synthetic stdlib children. An unrelated process must survive.
        with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"]) as unrelated:
            try:
                for early_exit in (False, True):
                    with self.subTest(early_exit=early_exit), \
                            tempfile.TemporaryDirectory(dir="/tmp/opencode") as directory:
                        work = Path(directory)
                        child_code = (
                            "import os, pathlib, signal, time; "
                            "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                            f"pathlib.Path({str(work / 'pid')!r}).write_text(str(os.getpid())); "
                            "time.sleep(1.5); "
                            f"pathlib.Path({str(work / 'late')!r}).write_text('orphan write'); "
                            "time.sleep(5)"
                        )
                        parent_code = (
                            "import pathlib, subprocess, sys, time; "
                            f"subprocess.Popen([sys.executable, '-c', {child_code!r}]); "
                            f"p = pathlib.Path({str(work / 'pid')!r}); "
                            "deadline = time.monotonic() + 2\n"
                            "while not p.exists() and time.monotonic() < deadline: time.sleep(.01)\n"
                            + ("" if early_exit else "time.sleep(5)\n")
                        )
                        start = time.monotonic()
                        kwargs = dict(timeout=0.5, stdin=subprocess.DEVNULL,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        if early_exit:
                            self.assertEqual(lightdash.owned_command(
                                [sys.executable, "-c", parent_code], **kwargs).returncode, 0)
                        else:
                            with self.assertRaises(subprocess.TimeoutExpired):
                                lightdash.owned_command(
                                    [sys.executable, "-c", parent_code], **kwargs)
                        self.assertLess(time.monotonic() - start, 3)
                        pid = int((work / "pid").read_text())
                        # Non-child zombies may await the host's init reaper;
                        # neither zombies nor absent processes can write.
                        stat = Path(f"/proc/{pid}/stat")
                        if stat.exists():
                            self.assertEqual(stat.read_text().split()[2], "Z")
                        time.sleep(1.6)
                        self.assertFalse((work / "late").exists())
                        self.assertIsNone(unrelated.poll())
            finally:
                unrelated.kill()
                unrelated.wait(timeout=2)

    def test_interruption_terminates_group_before_reaping_leader(self):
        process = Mock(pid=12345, returncode=-signal.SIGKILL)
        events = []
        with patch.object(lightdash.subprocess, "Popen", return_value=process) as popen, \
                patch.object(lightdash.os, "waitid", side_effect=KeyboardInterrupt), \
                patch.object(lightdash.os, "killpg",
                             side_effect=lambda pid, sig: events.append((pid, sig))), \
                patch.object(lightdash.time, "sleep"):
            process.wait.side_effect = lambda **kwargs: events.append("reap")
            with self.assertRaises(KeyboardInterrupt):
                lightdash.owned_command(["synthetic"], timeout=1)
        self.assertTrue(popen.call_args.kwargs["start_new_session"])
        self.assertEqual(events, [(12345, signal.SIGTERM), (12345, signal.SIGKILL), "reap"])
        process.wait.assert_called_once_with(timeout=2)

    def test_cleanup_grace_interrupt_still_escalates_checks_and_reaps(self):
        # Reviewer's exact reproduction: exited leader + interrupt in grace sleep.
        # Also cover a second interrupt while unwinding cancellation or timeout.
        for original in (None, KeyboardInterrupt("original"),
                         subprocess.TimeoutExpired(["synthetic"], 1)):
            with self.subTest(original=original):
                process = Mock(pid=12345, returncode=0)
                events = []
                interrupt = KeyboardInterrupt("grace")
                previous_mask = {signal.SIGUSR1}

                def mask(how, signals):
                    events.append(("mask", how, signals))
                    return previous_mask

                def quiescence(*args):
                    events.append("quiescence")
                    return []

                with patch.object(lightdash.subprocess, "Popen", return_value=process), \
                        patch.object(lightdash.os, "waitid", return_value=object(),
                                     side_effect=original), \
                        patch.object(lightdash.os, "killpg",
                                     side_effect=lambda pid, sig: events.append((pid, sig))), \
                        patch.object(lightdash.time, "sleep", side_effect=interrupt), \
                        patch.object(lightdash.Path, "glob", side_effect=quiescence), \
                        patch.object(lightdash.signal, "pthread_sigmask", side_effect=mask):
                    process.wait.side_effect = lambda **kwargs: events.append("reap")
                    with self.assertRaises(type(original or interrupt)) as error:
                        lightdash.owned_command(["synthetic"], timeout=1)
                self.assertIs(error.exception, original or interrupt)
                self.assertEqual(events, [
                    ("mask", signal.SIG_BLOCK, {signal.SIGINT, signal.SIGTERM}),
                    (12345, signal.SIGTERM), (12345, signal.SIGKILL),
                    "quiescence", "reap",
                    ("mask", signal.SIG_SETMASK, previous_mask),
                ])
                process.wait.assert_called_once_with(timeout=2)

    def test_pending_cleanup_interrupt_preserves_original_and_actual_failures(self):
        timeout = subprocess.TimeoutExpired(["synthetic"], 1)
        cancellation = KeyboardInterrupt("original")
        for original, cleanup_error, reap_error in (
            (None, None, None), (timeout, None, None), (cancellation, None, None),
            (timeout, OSError("escalation failed"), None),
            (None, None, subprocess.TimeoutExpired(["reap"], 2)),
        ):
            with self.subTest(original=original, cleanup=cleanup_error, reap=reap_error):
                process = Mock(pid=12345, returncode=0)
                interrupt = KeyboardInterrupt("pending signal")
                with patch.object(lightdash.subprocess, "Popen", return_value=process), \
                        patch.object(lightdash.os, "waitid", return_value=object(),
                                     side_effect=original), \
                        patch.object(lightdash.os, "killpg",
                                     side_effect=[None, cleanup_error]), \
                        patch.object(lightdash.time, "sleep"), \
                        patch.object(lightdash.Path, "glob", return_value=[]), \
                        patch.object(lightdash.signal, "pthread_sigmask",
                                     side_effect=[set(), interrupt]) as mask:
                    process.wait.side_effect = reap_error
                    expected = reap_error or cleanup_error or original or interrupt
                    with self.assertRaises(type(expected)) as error:
                        lightdash.owned_command(["synthetic"], timeout=1)
                self.assertIs(error.exception, expected)
                process.wait.assert_called_once_with(timeout=2)
                self.assertEqual(mask.call_args_list[-1].args,
                                 (signal.SIG_SETMASK, set()))


class TrinoProfileContractTests(unittest.TestCase):
    def test_staging_lowers_only_column_metadata_and_rejects_ambiguity(self):
        with tempfile.TemporaryDirectory(dir="/tmp/opencode") as directory:
            root = Path(directory)
            source = root / "dbt_project"
            source.mkdir()
            for name in ("dbt_project.yml", "profiles.yml"):
                (source / name).write_text("name: fixture\n")
            for name in ("models", "macros", "tests"):
                (source / name).mkdir()
            path = source / "models/schema.yml"
            model = {"name": "fixture", "config": {"meta": {"metrics": {}}},
                     "columns": [{"name": "amount", "config": {
                         "meta": {"dimension": {"type": "number"}}, "tags": ["keep"]}}]}
            path.write_text(yaml.safe_dump({"models": [model]}))
            before = path.read_bytes()
            staged = root / "staged"
            lightdash.stage_project(root, staged)
            actual = yaml.safe_load((staged / "models/schema.yml").read_text())["models"][0]
            self.assertEqual(actual["config"], model["config"])
            self.assertEqual(actual["columns"][0]["meta"], {"dimension": {"type": "number"}})
            self.assertEqual(actual["columns"][0]["config"], {"tags": ["keep"]})
            self.assertEqual(path.read_bytes(), before)
            model["columns"][0]["meta"] = {"dimension": {"type": "string"}}
            path.write_text(yaml.safe_dump({"models": [model]}))
            with self.assertRaisesRegex(ValueError, "Ambiguous column metadata"):
                lightdash.stage_project(root, root / "ambiguous")

    def test_isolated_node_has_no_global_or_wrong_checksum_fallback(self):
        with tempfile.TemporaryDirectory(dir="/tmp/opencode") as directory:
            root = Path(directory)
            with self.assertRaisesRegex(ValueError, "no PATH fallback"):
                lightdash.local_node(root)
            binary = root / f"lightdash/.tools/node-v{lightdash.NODE_VERSION}-linux-x64/bin/node"
            binary.parent.mkdir(parents=True)
            binary.write_text("not-node")
            binary.chmod(0o700)
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                lightdash.local_node(root)

    def test_shared_profile_matches_old_required_shape_and_installed_dbt(self):
        # Mirrors the documented old parser's string fallback contract; not a
        # substitute for running the provisioned Nunjucks/AJV compiler.
        raw = (lightdash.ROOT / "dbt_project/profiles.yml").read_text()
        source = yaml.safe_load(raw)["project_sandbox"]
        self.assertEqual(source["target"], "dev")
        self.assertEqual(source["outputs"]["trino"]["port"],
                         "{{ env_var('TRINO_PORT', '8081') | int }}")
        for overrides in ({}, {"TRINO_PORT": "8443", "TRINO_HTTP_SCHEME": "https"}):
            def env_var(key, fallback):
                self.assertIsInstance(fallback, str)
                return overrides.get(key, fallback)
            rendered = Environment().from_string(raw).render(env_var=env_var)
            profile = yaml.safe_load(rendered)["project_sandbox"]["outputs"]["trino"]
            for key in ("type", "schema", "host", "user", "password", "database", "http_scheme"):
                self.assertIsInstance(profile[key], str)
            self.assertEqual(profile["password"], "")
            profile["port"] = int(profile["port"])  # Old AJV coerceTypes: true.
            self.assertEqual(profile["port"], int(overrides.get("TRINO_PORT", "8081")))
            TrinoCredentialsFactory.validate(profile)
            credentials = TrinoCredentialsFactory.from_dict(profile)
            self.assertEqual(credentials.method, "none")
            self.assertEqual(credentials.http_scheme, HttpScheme(
                overrides.get("TRINO_HTTP_SCHEME", "http")))
            self.assertIsNone(credentials.trino_auth())

            def dbt_render():
                set_invocation_context(overrides)
                return ProfileRenderer().render_data(source)

            dbt_profile = Context().run(dbt_render)
            self.assertEqual(dbt_profile["target"], "dev")
            trino = dbt_profile["outputs"]["trino"]
            self.assertEqual(trino["port"], profile["port"])
            TrinoCredentialsFactory.validate(trino)
            self.assertIsNone(TrinoCredentialsFactory.from_dict(trino).trino_auth())


if __name__ == "__main__":
    unittest.main()
