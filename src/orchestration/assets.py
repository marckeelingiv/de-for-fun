import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Mapping, Optional, Any

from dagster import (
    AssetDep,
    AssetExecutionContext,
    AssetKey,
    AssetSelection,
    AssetSpec,
    Config,
    ScheduleDefinition,
    asset,
    define_asset_job,
)
from dagster_dbt import DagsterDbtTranslator, DbtCliResource, dbt_assets

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DBT_MANIFEST_PATH = Path(os.environ.get(
    "DAGSTER_DBT_MANIFEST_PATH",
    PROJECT_ROOT / "dbt_project" / "target" / "manifest.json",
))
DBT_MANIFEST = json.loads(DBT_MANIFEST_PATH.read_text())

VERIFY_TIMEOUT = 120

VERIFIED_DATA_KEY = AssetKey(["minio_data_verified"])


class ProjectSandboxDbtTranslator(DagsterDbtTranslator):
    """Adds minio_data_verified as an upstream dependency for all dbt models."""

    def get_asset_spec(
        self,
        manifest: Mapping[str, Any],
        unique_id: str,
        project: Optional["DbtCliResource"],
    ):
        spec = super().get_asset_spec(manifest, unique_id, project)
        if unique_id.startswith("model."):
            spec = spec.merge_attributes(deps=[AssetDep(asset=VERIFIED_DATA_KEY)])
        return spec


def dashboard_specs(manifest, translator):
    """Declare external consumers from parsed dbt exposures, never dashboard compute."""
    return [
        AssetSpec(
            key=AssetKey(["exposure", exposure["package_name"], exposure["name"]]),
            deps=[
                translator.get_asset_key(manifest["nodes"][parent])
                for parent in exposure["depends_on"]["nodes"]
            ],
            description=exposure["description"],
            metadata={
                **exposure.get("meta", {}),
                "dbt_unique_id": unique_id,
                "definition_status": "declared",
                "deployment_status": "unverified",
                "owner": exposure["owner"]["name"],
            },
            group_name="dashboard_definitions",
        )
        for unique_id, exposure in manifest.get("exposures", {}).items()
        if exposure["type"] == "dashboard"
    ]


dbt_translator = ProjectSandboxDbtTranslator()
external_dashboard_specs = dashboard_specs(DBT_MANIFEST, dbt_translator)


@asset
def minio_data_verified(context: AssetExecutionContext) -> None:
    """Verify Parquet row counts, schema integrity, and partitions in MinIO."""
    context.log.info("Running data verification...")
    result = subprocess.run(
        [sys.executable, "src/verify_data.py"],
        capture_output=True,
        text=True,
        timeout=VERIFY_TIMEOUT,
        cwd=PROJECT_ROOT,
    )
    if result.returncode != 0:
        context.log.error(result.stdout[-2000:])
        context.log.error(result.stderr[-2000:])
        raise RuntimeError(
            f"Verification failed with code {result.returncode}\n"
            f"{result.stdout[-2000:]}\n{result.stderr[-2000:]}"
        )
    context.log.info(result.stdout[-2000:])


@dbt_assets(
    manifest=DBT_MANIFEST,
    dagster_dbt_translator=dbt_translator,
)
def project_sandbox_dbt(
    context: AssetExecutionContext,
    dbt: DbtCliResource,
):
    """Run dbt build (models + tests) for the project_sandbox dbt project."""
    yield from dbt.cli(["build"], context=context).stream()


dbt_rebuild_job = define_asset_job(
    name="dbt_rebuild_job",
    selection=AssetSelection.all(),
)


dbt_rebuild_schedule = ScheduleDefinition(
    name="dbt_rebuild_schedule",
    job=dbt_rebuild_job,
    cron_schedule="*/30 * * * *",
)
