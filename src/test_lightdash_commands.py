"""Offline command tests: fixture tools only; subprocess never executes a CLI."""

from contextlib import redirect_stdout
from contextvars import Context
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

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

    def test_deploy_fixed_argv_isolated_context_and_artifacts(self):
        binary = self.tool()
        self.env.update({
            "LIGHTDASH_PROXY_AUTHORIZATION": "do-not-inherit",
            "DBT_TARGET": "dev", "DBT_PROFILES_DIR": "/saved",
            "DBT_TARGET_PATH": "/saved/target", "DBT_LOG_PATH": "/saved/logs",
        })

        def inspect_call(argv, **kwargs):
            project = Path(argv[argv.index("--project-dir") + 1])
            env = kwargs["env"]
            self.assertEqual(argv, [
                "uv", "run", "--offline", "--no-sync", str(binary), "deploy",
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
            self.assertTrue(Path(env["HOME"]).is_dir())
            self.assertFalse((Path(env["HOME"]) / ".config/lightdash/config.yaml").exists())
            self.assertNotIn("LIGHTDASH_PROXY_AUTHORIZATION", env)
            self.assertNotIn("DBT_TARGET", env)
            self.assertNotIn("DBT_PROFILES_DIR", env)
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

        self.call.side_effect = inspect_call
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.run_command(["deploy", "--target", "trino"]), 0)
        self.call.assert_called_once()
        argv = self.call.call_args.args[0]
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
            self.call.side_effect = failure if isinstance(failure, Exception) else None
            self.call.return_value = failure
            with self.assertRaisesRegex(ValueError, "partially changed") as error:
                self.run_command(["deploy", "--target", "trino"])
            self.assertNotIn("secret-do-not-log", str(error.exception))

    def test_publication_blocked_before_cli_even_with_resolved_slugs(self):
        with self.assertRaisesRegex(ValueError, "16 unresolved"):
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

    def test_lint_is_only_local_source_tests_and_content_check(self):
        with self.assertRaisesRegex(ValueError, "16 unresolved"):
            lightdash.run(["lint"], lightdash.ROOT, self.env)
        self.assertEqual(self.call.call_args.args[0], [
            "uv", "run", "--offline", "--no-sync", "python", "-m", "unittest",
            "src.test_lightdash_compatibility", "-v",
        ])


class TrinoProfileContractTests(unittest.TestCase):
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
