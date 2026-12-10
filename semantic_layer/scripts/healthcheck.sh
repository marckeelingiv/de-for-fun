#!/usr/bin/env bash
# Checks that every service is up and the semantic layer answers queries.
#   ./scripts/healthcheck.sh          # exit code 0 = healthy
#   ./scripts/healthcheck.sh --quick  # skip the test query
source "$(dirname "$0")/_common.sh"
set +e

QUICK=false; [[ "${1:-}" == "--quick" ]] && QUICK=true
API_KEY="$(env_get API_KEY)"
PORT="$(env_get SERVING_PORT 8080)"
MCP_PORT="$(env_get MCP_PORT 8081)"
CACHE_ENABLED="$(env_get CACHE_ENABLED true)"
AUTH=(-H "Authorization: Bearer ${API_KEY}")
FAIL=0

ok()   { c_green  "  ✔ $*"; }
bad()  { c_red    "  ✘ $*"; FAIL=1; }
warn() { c_yellow "  • $*"; }

echo "== Containers =="
for svc in dbt-runner metricflow-server nginx redis; do
  st="$(compose ps --format '{{.State}} {{.Health}}' "$svc" 2>/dev/null | head -n1)"
  if [[ -z "$st" ]]; then
    [[ "$svc" == "redis" && "$CACHE_ENABLED" != "true" ]] && warn "$svc not running (cache disabled)" || bad "$svc is not running"
  elif [[ "$st" == running* && "$st" != *unhealthy* ]]; then ok "$svc: $st"
  else bad "$svc: $st"; fi
done
fl="$(compose --profile bi-tools ps --format '{{.State}}' flowproxy 2>/dev/null | head -n1)"
[[ -n "$fl" ]] && ok "flowproxy (bi-tools): $fl" || warn "flowproxy not running (optional, --profile bi-tools)"

echo "== Redis =="
if [[ "$CACHE_ENABLED" == "true" ]]; then
  [[ "$(compose exec -T redis redis-cli ping 2>/dev/null | tr -d '\r')" == "PONG" ]] && ok "redis PONG" || bad "redis not responding"
else
  warn "cache disabled (CACHE_ENABLED=false)"
fi

echo "== Manifest =="
if compose exec -T dbt-runner test -s /manifest/semantic_manifest.json 2>/dev/null; then
  ok "semantic_manifest.json published ($(compose exec -T dbt-runner cat /manifest/.last_published 2>/dev/null | tr -d '\r'))"
else
  bad "no semantic_manifest.json yet - check: docker compose logs dbt-runner"
fi

echo "== metricflow-server =="
health="$(curl -fsS -m 10 "http://localhost:${PORT}/health" 2>/dev/null)"
if [[ -n "$health" ]]; then
  echo "$health" | grep -q '"manifest_loaded":true' && ok "REST :${PORT} healthy, manifest loaded" || bad "REST :${PORT} up but manifest not loaded: $health"
else
  bad "REST :${PORT} not reachable"
fi
code="$(curl -s -o /dev/null -w '%{http_code}' -m 10 "http://localhost:${PORT}/docs")"
[[ "$code" == "200" ]] && ok "REST :${PORT}/docs -> 200" || bad "REST :${PORT}/docs returned HTTP $code"
code="$(curl -s -o /dev/null -w '%{http_code}' -m 10 "${AUTH[@]}" -H 'Content-Type: application/json' -X POST \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' "http://localhost:${MCP_PORT}/mcp")"
[[ "$code" == "200" ]] && ok "MCP :${MCP_PORT} tools/list OK" || bad "MCP :${MCP_PORT} returned HTTP $code"

echo "== nginx =="
code="$(curl -s -o /dev/null -w '%{http_code}' -m 10 http://localhost/health)"
[[ "$code" == "200" ]] && ok "http://localhost/health -> 200" || bad "nginx /health returned HTTP $code"
code="$(curl -s -o /dev/null -w '%{http_code}' -m 10 http://localhost/metrics)"
[[ "$code" == "401" ]] && ok "unauthenticated /metrics -> 401 (auth enforced)" || bad "unauthenticated /metrics returned HTTP $code (expected 401)"
code="$(curl -s -o /dev/null -w '%{http_code}' -m 10 "${AUTH[@]}" http://localhost/metrics)"
[[ "$code" == "200" ]] && ok "authenticated /metrics -> 200" || bad "authenticated /metrics returned HTTP $code"

if ! $QUICK; then
  echo "== Test query =="
  out="$(curl -sS -m 300 "${AUTH[@]}" -H 'Content-Type: application/json' -X POST http://localhost/query \
    -d '{"metrics":["total_revenue"],"group_by":["vendor_id__item_id"],"limit":3}')"
  echo "$out" | grep -q '"columns"' && ok "query OK: $(echo "$out" | head -c 160)..." || bad "query failed: $(echo "$out" | head -c 400)"
fi

echo
if [[ $FAIL -eq 0 ]]; then c_green "All checks passed."; else c_red "Some checks failed. Logs: docker compose logs --tail=100 <service>"; fi
exit $FAIL
