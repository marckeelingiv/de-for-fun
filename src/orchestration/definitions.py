from dagster import Definitions

from src.orchestration.assets import (
    dbt_rebuild_job,
    dbt_rebuild_schedule,
    external_dashboard_specs,
    minio_data_verified,
    project_sandbox_dbt,
)
from src.orchestration.resources import dbt_resource

defs = Definitions(
    assets=[
        minio_data_verified,
        project_sandbox_dbt,
        *external_dashboard_specs,
    ],
    resources={
        "dbt": dbt_resource,
    },
    jobs=[dbt_rebuild_job],
    schedules=[dbt_rebuild_schedule],
)
