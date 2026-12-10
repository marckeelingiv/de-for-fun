#!/usr/bin/env bash
# -----------------------------------------------------------------------------
# dbt-runner entrypoint
#
#   entrypoint.sh            -> (optional) dbt build once, then `dbt parse` loop
#   entrypoint.sh once       -> single parse + publish + forced server refresh
#   entrypoint.sh build      -> run `dbt build` (models) once, then exit
#
# Each loop iteration:
#   1. dbt deps (only if packages.yml declares packages)
#   2. dbt parse  -> writes semantic_manifest.json to a private target dir
#   3. if the manifest changed: atomically publish it to the shared volume
#      ($MANIFEST_DIR) and POST /admin/refresh on metricflow-server
# -----------------------------------------------------------------------------
set -uo pipefail

PROJECT_DIR="${DBT_PROJECT_DIR:-/dbt/project}"
PROFILES_DIR="${DBT_PROFILES_DIR:-/dbt/profiles}"
MANIFEST_DIR="${MANIFEST_DIR:-/manifest}"
TARGET_DIR="${DBT_RUNNER_TARGET_DIR:-/tmp/dbt_target}"
LOG_DIR="${DBT_RUNNER_LOG_DIR:-/tmp/dbt_logs}"
INTERVAL="${MANIFEST_REFRESH_INTERVAL:-300}"
SERVER_URL="${METRICFLOW_SERVER_URL:-http://metricflow-server:8080}"
RUN_ON_START="${DBT_RUN_ON_START:-false}"
TRIGGER_FILE="${MANIFEST_DIR}/.refresh_requested"

log() { echo "$(date -u +'%Y-%m-%dT%H:%M:%SZ') [dbt-runner] $*"; }

DBT_FLAGS=(--project-dir "$PROJECT_DIR" --profiles-dir "$PROFILES_DIR" --target-path "$TARGET_DIR" --log-path "$LOG_DIR")

setup_profiles() {
  mkdir -p "$PROFILES_DIR" "$MANIFEST_DIR" "$TARGET_DIR" "$LOG_DIR"
  # Prefer the mounted /dbt/profiles/profiles.yml (env-driven DBT_WAREHOUSE);
  # never overwrite it with dbt_project/profiles.yml which hardcodes target: dev.
  if [[ -f "$PROFILES_DIR/profiles.yml" ]]; then
    log "using mounted profiles.yml at $PROFILES_DIR/profiles.yml (target: ${DBT_WAREHOUSE:-duckdb})"
  elif [[ -f "$PROJECT_DIR/profiles.yml" ]]; then
    cp "$PROJECT_DIR/profiles.yml" "$PROFILES_DIR/profiles.yml"
    log "using dbt_project/profiles.yml"
  else
    log "WARN: no profiles.yml found in $PROFILES_DIR or $PROJECT_DIR"
  fi
}

install_deps() {
  # Only run `dbt deps` when packages are actually declared.
  if [[ -f "$PROJECT_DIR/packages.yml" ]] && grep -Eq '^[[:space:]]*-[[:space:]]*(package|git|local|tarball):' "$PROJECT_DIR/packages.yml"; then
    log "installing dbt packages"
    dbt deps "${DBT_FLAGS[@]}" --quiet || log "WARN: dbt deps failed"
  fi
}

dbt_build() {
  log "running dbt build (warehouse=${DBT_WAREHOUSE:-duckdb})"
  if dbt build "${DBT_FLAGS[@]}"; then
    log "dbt build succeeded"
    return 0
  fi
  log "ERROR: dbt build failed - check warehouse credentials in .env"
  return 1
}

file_hash() { [[ -f "$1" ]] && sha256sum "$1" | cut -d' ' -f1 || echo "none"; }

notify_server() {
  local attempt
  for attempt in 1 2 3 4 5; do
    if curl -fsS -m 120 -X POST \
        -H "Authorization: Bearer ${API_KEY:-}" \
        -H "Content-Type: application/json" \
        -d '{"flush_cache": false}' \
        "${SERVER_URL}/admin/refresh" >/dev/null; then
      log "metricflow-server hot-reloaded"
      return 0
    fi
    sleep $((attempt * 3))
  done
  log "WARN: could not reach ${SERVER_URL}/admin/refresh (the server's file poller will still pick up the new manifest)"
  return 1
}

parse_and_publish() {
  local force="${1:-false}"
  install_deps
  if ! dbt parse "${DBT_FLAGS[@]}" --quiet; then
    log "ERROR: dbt parse failed - keeping the previously published manifest"
    dbt parse "${DBT_FLAGS[@]}" 2>&1 | tail -n 30
    return 1
  fi

  local new_manifest="$TARGET_DIR/semantic_manifest.json"
  if [[ ! -s "$new_manifest" ]]; then
    log "ERROR: dbt parse produced no semantic_manifest.json"
    return 1
  fi

  local old_hash new_hash
  old_hash="$(file_hash "$MANIFEST_DIR/semantic_manifest.json")"
  new_hash="$(file_hash "$new_manifest")"

  if [[ "$old_hash" == "$new_hash" && "$force" != "true" ]]; then
    log "manifest unchanged (${new_hash:0:12})"
    return 0
  fi

  # Atomic publish (rename within the same volume) so readers never see a partial file.
  cp "$new_manifest" "$MANIFEST_DIR/.semantic_manifest.json.tmp"
  mv -f "$MANIFEST_DIR/.semantic_manifest.json.tmp" "$MANIFEST_DIR/semantic_manifest.json"
  if [[ -f "$TARGET_DIR/manifest.json" ]]; then
    cp "$TARGET_DIR/manifest.json" "$MANIFEST_DIR/.manifest.json.tmp"
    mv -f "$MANIFEST_DIR/.manifest.json.tmp" "$MANIFEST_DIR/manifest.json"
  fi
  date -u +'%Y-%m-%dT%H:%M:%SZ' > "$MANIFEST_DIR/.last_published"
  log "published manifest ${new_hash:0:12} (was ${old_hash:0:12})"
  notify_server || true
}

# Sleep for INTERVAL seconds, waking early if scripts/refresh.sh drops a trigger file.
interruptible_sleep() {
  local waited=0
  while (( waited < INTERVAL )); do
    if [[ -f "$TRIGGER_FILE" ]]; then
      rm -f "$TRIGGER_FILE"
      log "refresh requested via trigger file"
      return 0
    fi
    sleep 5
    waited=$((waited + 5))
  done
}

main() {
  setup_profiles
  case "${1:-loop}" in
    once)
      parse_and_publish true
      exit $?
      ;;
    build)
      install_deps
      dbt_build
      exit $?
      ;;
    loop) ;;
    *)
      exec "$@"
      ;;
  esac

  log "starting (warehouse=${DBT_WAREHOUSE:-duckdb}, interval=${INTERVAL}s, run_on_start=${RUN_ON_START})"

  if [[ "$RUN_ON_START" == "true" ]]; then
    install_deps
    # Retry a few times (e.g. warehouse still starting), but never block forever.
    for attempt in 1 2 3; do
      dbt_build && break
      log "retrying dbt build in $((attempt * 20))s (attempt ${attempt}/3)"
      sleep $((attempt * 20))
    done
  fi

  while true; do
    parse_and_publish false && touch /tmp/runner_ready
    interruptible_sleep
  done
}

main "$@"
