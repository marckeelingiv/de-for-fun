#!/usr/bin/env bash
# Shared helpers for scripts/*.sh (sourced, not executed).
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${ROOT_DIR}/.env"

c_green() { printf '\033[32m%s\033[0m\n' "$*"; }
c_red()   { printf '\033[31m%s\033[0m\n' "$*"; }
c_yellow(){ printf '\033[33m%s\033[0m\n' "$*"; }

# Read a single KEY from .env without sourcing it (values may contain spaces).
env_get() {
  local key="$1" default="${2:-}" line value
  if [[ -f "$ENV_FILE" ]]; then
    line="$(grep -E "^[[:space:]]*${key}=" "$ENV_FILE" | tail -n1 || true)"
    if [[ -n "$line" ]]; then
      value="${line#*=}"
      value="$(printf '%s' "$value" | sed -E 's/[[:space:]]+#.*$//; s/^[[:space:]]+//; s/[[:space:]]+$//; s/^"(.*)"$/\1/; s/^'"'"'(.*)'"'"'$/\1/')"
      [[ -n "$value" ]] && { printf '%s' "$value"; return; }
    fi
  fi
  printf '%s' "$default"
}

compose() { (cd "$ROOT_DIR" && docker compose "$@"); }
