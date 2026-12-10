#!/usr/bin/env bash
# Manually refresh the semantic manifest (e.g. right after editing YAML).
#
#   ./scripts/refresh.sh            # dbt parse -> publish -> hot-reload server
#   ./scripts/refresh.sh --build    # dbt build first (new/changed SQL models), then refresh
#   ./scripts/refresh.sh --flush    # also clear the Redis query cache
#   ./scripts/refresh.sh --server   # skip dbt-runner; ask the server to run `dbt parse` itself
source "$(dirname "$0")/_common.sh"

BUILD=false; FLUSH=false; SERVER_ONLY=false
for arg in "$@"; do
  case "$arg" in
    --build) BUILD=true;;
    --flush) FLUSH=true;;
    --server) SERVER_ONLY=true;;
    -h|--help) sed -n '2,8p' "$0"; exit 0;;
    *) c_red "unknown option: $arg"; exit 1;;
  esac
done

API_KEY="$(env_get API_KEY)"
PORT="$(env_get SERVING_PORT 8080)"
BASE="${SL_BASE_URL:-http://localhost:${PORT}}"
AUTH=(-H "Authorization: Bearer ${API_KEY}")

if $SERVER_ONLY; then
  echo "Asking metricflow-server to re-parse the project..."
  curl -fsS "${AUTH[@]}" -H 'Content-Type: application/json' -X POST "${BASE}/admin/refresh" \
    -d "{\"reparse\": true, \"flush_cache\": ${FLUSH}}"
  echo; exit 0
fi

if $BUILD; then
  echo "Running dbt build in dbt-runner..."
  compose exec -T -e DBT_RUNNER_TARGET_DIR=/tmp/dbt_target_manual dbt-runner /usr/local/bin/entrypoint.sh build
fi

echo "Running dbt parse in dbt-runner and publishing the manifest..."
# Separate target dir so we never collide with the background parse loop.
compose exec -T -e DBT_RUNNER_TARGET_DIR=/tmp/dbt_target_manual dbt-runner /usr/local/bin/entrypoint.sh once || {
  c_red "dbt parse failed - see output above"; exit 1; }

echo "Reloading metricflow-server..."
curl -fsS "${AUTH[@]}" -H 'Content-Type: application/json' -X POST "${BASE}/admin/refresh" \
  -d "{\"reparse\": false, \"flush_cache\": ${FLUSH}}"
echo
c_green "✔ refresh complete"
