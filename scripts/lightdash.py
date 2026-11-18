"""Guarded 0.1575.0 command surface; no install or implicit user context."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
from uuid import UUID

from src.lightdash_content import require_chart_references


ROOT = Path(__file__).resolve().parent.parent
VERSION = "0.1575.0"


def local_cli(root):
    package = root / "lightdash/node_modules/@lightdash/cli"
    binary = root / "lightdash/node_modules/.bin/lightdash"
    try:
        metadata = json.loads((package / "package.json").read_text())
        if not isinstance(metadata, dict):
            raise ValueError("Local CLI package metadata must be an object.")
        if metadata.get("name") != "@lightdash/cli" or metadata.get("version") != VERSION:
            raise ValueError(f"Provision project-local @lightdash/cli exactly {VERSION}.")
        entry = metadata["bin"]
        if isinstance(entry, dict):
            entry = entry["lightdash"]
        if not isinstance(entry, str):
            raise ValueError("Local CLI package entry point must be a string.")
        expected = (package / entry).resolve()
        if not expected.is_relative_to(package.resolve()):
            raise ValueError("Local CLI entry point escapes its package.")
        if binary.resolve(strict=True) != expected or not os.access(binary, os.X_OK):
            raise ValueError("Local CLI binary does not match its package metadata.")
    except (OSError, KeyError, TypeError, json.JSONDecodeError):
        raise ValueError(f"Provision project-local @lightdash/cli exactly {VERSION}; no global fallback.") from None
    return binary


def deploy_config(env):
    required = ("LIGHTDASH_URL", "LIGHTDASH_PROJECT", "LIGHTDASH_API_KEY")
    if any(not env.get(key, "").strip() for key in required):
        raise ValueError("Deploy requires explicit LIGHTDASH_URL, LIGHTDASH_PROJECT and LIGHTDASH_API_KEY.")
    try:
        url = urlsplit(env["LIGHTDASH_URL"])
        if (url.scheme not in ("http", "https") or not url.hostname
                or url.username or url.password or url.query or url.fragment):
            raise ValueError
        UUID(env["LIGHTDASH_PROJECT"])
    except ValueError:
        raise ValueError("Deploy requires an HTTP(S) URL without credentials/query/fragment and a project UUID.") from None
    return {key: env[key] for key in required}


def run(args, root=ROOT, env=None):
    env = dict(os.environ if env is None else env)
    if args == ["lint"]:
        result = subprocess.run(
            ["uv", "run", "--offline", "--no-sync", "python", "-m", "unittest",
             "src.test_lightdash_compatibility", "-v"],
            cwd=root, env=env, check=False,
        )
        if result.returncode:
            return 1
        require_chart_references(root / "lightdash")
        print("References resolved; exact-version schema/field validation still required.")
        return 0
    if args == ["upload"]:
        require_chart_references(root / "lightdash")
        raise ValueError("Publication blocked: 0.1575.0 content shape and compiled field readiness are not validated.")
    if args != ["deploy", "--target", "trino"]:
        raise ValueError("Unsupported command/arguments. Use lint, upload (blocked), or deploy --target trino. Download, preview, stop-preview and config are unsupported.")

    config = deploy_config(env)
    binary = local_cli(root)  # Metadata only: even `--version` can touch user config.
    with tempfile.TemporaryDirectory(prefix="lightdash-", dir="/tmp/opencode") as directory:
        work = Path(directory)
        project = work / "dbt_project"
        # Old getDbtContext ignores DBT_TARGET_PATH; stage source, never saved outputs.
        project.mkdir()
        for name in ("dbt_project.yml", "profiles.yml"):
            shutil.copyfile(root / "dbt_project" / name, project / name)
        for name in ("models", "macros", "tests"):
            shutil.copytree(root / "dbt_project" / name, project / name)
        home = work / "home"
        home.mkdir()
        child_env = {
            key: value for key, value in env.items()
            if not key.startswith(("LIGHTDASH_", "DBT_"))
        }
        child_env.update(config)
        child_env.update({
            "HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config"),
            "DBT_TARGET_PATH": str(project / "target"),
            "DBT_LOG_PATH": str(work / "logs"),
            "DBT_SEND_ANONYMOUS_USAGE_STATS": "false",
        })
        try:
            result = subprocess.run(
                ["uv", "run", "--offline", "--no-sync", str(binary), "deploy",
                 "--project-dir", str(project), "--profiles-dir", str(project),
                 "--target", "trino", "--use-dbt-list", "false"],
                cwd=root, env=child_env, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=300, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise ValueError("Deploy failed or timed out; remote schema may be partially changed. Raw CLI output suppressed to protect secrets.") from None
        if result.returncode:
            raise ValueError("Deploy failed; remote schema may be partially changed. Raw CLI output suppressed to protect secrets.")
    print("Schema deploy command completed; this is not content publication or warehouse query verification.")
    return 0


def main():
    try:
        return run(sys.argv[1:])
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    except OSError:
        print("Local source/tooling unavailable; no successful deploy established.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
