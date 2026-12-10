#!/usr/bin/env bash
# Initial setup: checks prerequisites, creates .env with a random API_KEY,
# validates the compose file and pre-pulls / builds images.
#
#   ./scripts/setup.sh            # setup + build
#   ./scripts/setup.sh --no-build # setup only
source "$(dirname "$0")/_common.sh"

BUILD=true
[[ "${1:-}" == "--no-build" ]] && BUILD=false

echo "== Self-hosted dbt Semantic Layer: setup =="

# 1. Prerequisites
command -v docker >/dev/null 2>&1 || { c_red "Docker is not installed: https://docs.docker.com/get-docker/"; exit 1; }
docker compose version >/dev/null 2>&1 || { c_red "Docker Compose v2 plugin is required ('docker compose')."; exit 1; }
docker info >/dev/null 2>&1 || { c_red "Docker daemon is not running (or no permission to use it)."; exit 1; }
c_green "✔ docker $(docker version --format '{{.Server.Version}}') / $(docker compose version --short)"

# 2. .env
if [[ ! -f "$ENV_FILE" ]]; then
  cp "${ROOT_DIR}/.env.example" "$ENV_FILE"
  c_green "✔ created .env from .env.example"
else
  c_yellow "• .env already exists - leaving it untouched"
fi

if grep -qE '^API_KEY=(change-me-to-a-long-random-string)?[[:space:]]*$' "$ENV_FILE"; then
  if command -v openssl >/dev/null 2>&1; then
    key="$(openssl rand -hex 32)"
  else
    key="$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')"
  fi
  # portable in-place edit (GNU + BSD sed)
  sed -i.bak -E "s/^API_KEY=.*/API_KEY=${key}/" "$ENV_FILE" && rm -f "${ENV_FILE}.bak"
  c_green "✔ generated a random API_KEY in .env"
fi

mkdir -p "${ROOT_DIR}/secrets" "${ROOT_DIR}/nginx/certs"
chmod +x "${ROOT_DIR}"/scripts/*.sh "${ROOT_DIR}/dbt_runner/entrypoint.sh" 2>/dev/null || true

# 3. Warehouse sanity check
wh="$(env_get DBT_WAREHOUSE duckdb)"
case "$wh" in
  duckdb)    c_yellow "• DBT_WAREHOUSE=duckdb (local Arena DuckDB at ../dbt_project/target/dev.duckdb)";;
  trino)     [[ -n "$(env_get TRINO_HOST)" ]] || c_yellow "! TRINO_HOST is empty - fill in Trino settings in .env";;
  snowflake) [[ -n "$(env_get DBT_SNOWFLAKE_ACCOUNT)" ]] || c_yellow "! DBT_SNOWFLAKE_ACCOUNT is empty - fill in Snowflake credentials in .env";;
  bigquery)  [[ -n "$(env_get DBT_BIGQUERY_PROJECT)" ]] || c_yellow "! DBT_BIGQUERY_PROJECT is empty - fill in BigQuery settings in .env"
             ls "${ROOT_DIR}"/secrets/*.json >/dev/null 2>&1 || c_yellow "! put your service-account key in ./secrets/ (see GOOGLE_APPLICATION_CREDENTIALS)";;
  postgres)  [[ -n "$(env_get DBT_POSTGRES_HOST)" ]] || c_yellow "! DBT_POSTGRES_HOST is empty - fill in Postgres credentials in .env";;
  databricks)[[ -n "$(env_get DBT_DATABRICKS_HOST)" ]] || c_yellow "! DBT_DATABRICKS_HOST is empty - fill in Databricks settings in .env";;
  redshift)  [[ -n "$(env_get DBT_REDSHIFT_HOST)" ]] || c_yellow "! DBT_REDSHIFT_HOST is empty - fill in Redshift credentials in .env";;
  *) c_red "Unknown DBT_WAREHOUSE='$wh' (expected duckdb|trino|snowflake|bigquery|postgres|databricks|redshift)"; exit 1;;
esac

# 4. Validate compose + pull/build
compose config --quiet && c_green "✔ docker-compose.yml is valid"
if $BUILD; then
  echo "Pulling base images..."
  compose pull redis nginx --quiet || c_yellow "! could not pull some images (offline?)"
  echo "Building dbt-runner and metricflow-server (first build takes a few minutes)..."
  compose build dbt-runner metricflow-server
  c_green "✔ images built"
fi

cat <<MSG

Next steps:
  1. Review .env (warehouse: ${wh})
  2. docker compose up -d
  3. ./scripts/healthcheck.sh
  4. curl -H "Authorization: Bearer \$API_KEY" http://localhost/metrics

Your API key:  $(env_get API_KEY)
MSG
