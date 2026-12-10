# dbt-runner: keeps semantic_manifest.json fresh (dbt parse loop) and
# hot-reloads metricflow-server after every successful parse.
FROM python:3.11-slim

ARG DBT_ADAPTERS="dbt-duckdb dbt-trino dbt-postgres dbt-snowflake dbt-bigquery dbt-databricks dbt-redshift"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DO_NOT_TRACK=1 \
    DBT_SEND_ANONYMOUS_USAGE_STATS=false \
    DBT_PROFILES_DIR=/dbt/profiles \
    DBT_PROJECT_DIR=/dbt/project \
    MANIFEST_DIR=/manifest

RUN apt-get update \
    && apt-get install -y --no-install-recommends git curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Same engine versions as the serving image so manifests are compatible.
RUN pip install "dbt-core~=1.12.0" "dbt-metricflow~=0.16.0" ${DBT_ADAPTERS}

COPY entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh && mkdir -p /dbt/profiles /manifest /data

WORKDIR /dbt/project
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
