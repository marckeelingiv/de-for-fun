# metricflow-server: FastAPI wrapper around the MetricFlow CLI (REST + MCP).
FROM python:3.11-slim

# Space-separated pip packages for the warehouse adapters to install.
# Slim this down to your warehouse to cut image size, e.g. "dbt-duckdb".
ARG DBT_ADAPTERS="dbt-duckdb dbt-trino dbt-postgres dbt-snowflake dbt-bigquery dbt-databricks dbt-redshift"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DO_NOT_TRACK=1 \
    DBT_SEND_ANONYMOUS_USAGE_STATS=false \
    DBT_PROFILES_DIR=/dbt/profiles \
    DBT_PROJECT_SRC=/dbt/project \
    MF_WORKDIR=/app/mf_project \
    MANIFEST_DIR=/manifest

RUN apt-get update \
    && apt-get install -y --no-install-recommends git curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt ${DBT_ADAPTERS}

COPY server.py .

RUN mkdir -p /dbt/profiles /manifest /data "${MF_WORKDIR}"

EXPOSE 8080 8081

HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=5 \
    CMD curl -fsS "http://localhost:${SERVING_PORT:-8080}/health" || exit 1

# Keep mounted /dbt/profiles/profiles.yml if present; only fall back to
# /dbt/project/profiles.yml when nothing is mounted at /dbt/profiles/profiles.yml.
CMD ["sh", "-c", "if [ ! -f /dbt/profiles/profiles.yml ] && [ -f /dbt/project/profiles.yml ]; then cp /dbt/project/profiles.yml /dbt/profiles/profiles.yml; fi && exec python /app/server.py"]
