# Semantic Layer Demo Runbook (Beats B5 & B6)

Turnkey demo runbook for the containerized dbt + MetricFlow semantic serving stack (`redis`, `dbt-runner`, `metricflow-server`, `nginx`, and optional `flowproxy`).

## Quick Start

```bash
# 1. Seed dev.duckdb, generate semantic_layer/.env if missing, and start services
make semantic-up

# 2. Verify health, endpoints, and cache behavior
make semantic-check

# 3. Stop all services (including optional bi-tools profile)
make semantic-down
```

Default endpoints after `make semantic-up`:
- OpenAPI docs: `http://localhost:8080/docs`
- Health check: `http://localhost:8080/health`
- MCP JSON-RPC: `http://localhost:8081/mcp`
- Nginx reverse proxy: `http://localhost`

---

## Beat B5: Metrics as Code

### 1. Inspect the Semantic Layer Definitions

- `dbt_project/models/marts/semantic_models.yml` — entities, dimensions, and measures over the four mart models (`arena_bottlenecks`, `dynamic_pricing`, `merchant_sentiment`, `ai_slas`).
- `dbt_project/models/marts/metrics.yml` — metric types:
  - `simple`: `total_revenue`, `transaction_count`, `average_dwell_time`, `arena_bottleneck_ratio`, `merchant_sentiment_score`, `ai_sla_compliance`, `ai_token_consumption`
  - `ratio`: `revenue_per_transaction` (numerator/denominator ratio metric)
  - `derived`: `sales_velocity` (`total_revenue / NULLIF(transaction_count, 0)`)
- `dbt_project/models/marts/saved_queries.yml` — pre-configured metric + dimension query definitions exposed via `/saved-queries`.
- `dbt_project/models/marts/time_spine.yml` — daily time spine (`time_spine_daily`) required by MetricFlow.

### 2. Parse & Hot-Reload

```bash
# Validate dbt + semantic manifest syntax locally
make dbt-parse

# Trigger hot-reload inside the running stack (calls POST /admin/refresh)
make semantic-refresh
```

Direct API equivalent:

```bash
API_KEY=$(grep -E '^API_KEY=' semantic_layer/.env | cut -d= -f2-)
curl -s -X POST http://localhost:8080/admin/refresh \
  -H "X-API-Key: ${API_KEY}" | jq .
```

---

## Beat B6: Live Serving Demo

Load `API_KEY` from `semantic_layer/.env` before running the `curl` commands below:

```bash
API_KEY=$(grep -E '^API_KEY=' semantic_layer/.env | cut -d= -f2-)
```

### 1. Discovery (`GET /health`, `/metrics`, `/dimensions`)

```bash
curl -s http://localhost:8080/health | jq .

curl -s http://localhost:8080/metrics \
  -H "X-API-Key: ${API_KEY}" | jq .

curl -s "http://localhost:8080/dimensions?metrics=total_revenue" \
  -H "X-API-Key: ${API_KEY}" | jq .
```

### 2. MetricFlow SQL Explain (`POST /query` with `"explain": true`)

```bash
curl -s -X POST http://localhost:8080/query \
  -H "Content-Type: application/json" \
  -H "X-API-Key: ${API_KEY}" \
  -d '{
    "metrics": ["total_revenue", "transaction_count"],
    "group_by": ["metric_time__day"],
    "explain": true
  }' | jq '{sql, cached, execution_ms}'
```

Expected JSON keys: `sql` (MetricFlow compiled SQL), `cached`, `execution_ms` (and `rows` / `data` when executed without `explain`-only mode).

### 3. Redis Cache Miss vs Hit (`"cached": false` vs `"cached": true`)

Run the same query twice back-to-back to observe the Redis cache hit and latency drop:

```bash
# First call: cache miss ("cached": false)
curl -s -X POST http://localhost:8080/query \
  -H "Content-Type: application/json" \
  -H "X-API-Key: ${API_KEY}" \
  -d '{
    "metrics": ["total_revenue", "transaction_count"],
    "group_by": ["metric_time__day"]
  }' | jq '{cached, execution_ms, row_count: (.data | length)}'

# Second call: cache hit ("cached": true, sub-millisecond/low-ms Redis response)
curl -s -X POST http://localhost:8080/query \
  -H "Content-Type: application/json" \
  -H "X-API-Key: ${API_KEY}" \
  -d '{
    "metrics": ["total_revenue", "transaction_count"],
    "group_by": ["metric_time__day"]
  }' | jq '{cached, execution_ms, row_count: (.data | length)}'
```

### 4. Saved Queries (`GET /saved-queries`, `POST /saved-queries/<name>/run`)

```bash
# List saved queries
curl -s http://localhost:8080/saved-queries \
  -H "X-API-Key: ${API_KEY}" | jq .

# Run a saved query (replace <name> with a query name from the list above)
SAVED_QUERY_NAME=$(curl -s http://localhost:8080/saved-queries \
  -H "X-API-Key: ${API_KEY}" | jq -r '.[0].name // .saved_queries[0].name')

curl -s -X POST "http://localhost:8080/saved-queries/${SAVED_QUERY_NAME}/run" \
  -H "X-API-Key: ${API_KEY}" | jq '{cached, execution_ms, data}'
```

### 5. MCP JSON-RPC (`POST /mcp` on `:8081`)

```bash
# List MCP tools
curl -s -X POST http://localhost:8081/mcp \
  -H "Content-Type: application/json" \
  -d '{
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/list",
    "params": {}
  }' | jq .

# Call query_metrics tool
curl -s -X POST http://localhost:8081/mcp \
  -H "Content-Type: application/json" \
  -d '{
    "jsonrpc": "2.0",
    "id": 2,
    "method": "tools/call",
    "params": {
      "name": "query_metrics",
      "arguments": {
        "metrics": ["total_revenue"],
        "group_by": ["metric_time__day"]
      }
    }
  }' | jq .
```

### 6. OpenAPI UI

Open `http://localhost:8080/docs` in a browser to explore and execute all REST endpoints interactively.

### 7. Optional FlowProxy BI Endpoint (`--profile bi-tools`, PG Wire `:5432`)

FlowProxy exposes the semantic layer over the PostgreSQL wire protocol (`:5432`) for BI tools (Tableau, Superset, DBeaver, `psql`).

> **DuckDB Single-Writer Lock Caveat:** Embedded DuckDB allows only one read-write process lock on `dbt_project/target/dev.duckdb` at a time. When `DBT_WAREHOUSE=duckdb`, running `flowproxy` concurrently with `metricflow-server` causes a DuckDB file lock conflict. `make semantic-bi-up` stops `metricflow-server` before starting `flowproxy`, and `make semantic-bi-down` reverses the swap. Cloud warehouses (Snowflake, BigQuery, Databricks, Redshift) and client-server databases (Postgres, Trino) do not hit this lock because connections are mediated by the warehouse server rather than a local file handle.

```bash
# Stop metricflow-server and start FlowProxy on :5432
make semantic-bi-up

# Verify via psql
psql -h localhost -p 5432 -U semantic -d semantic_layer -c "SHOW TABLES;"

# Stop FlowProxy and restore metricflow-server
make semantic-bi-down
```

---

## `DBT_WAREHOUSE` Swap Guide

Set `DBT_WAREHOUSE` and the matching connection variables in `semantic_layer/.env` (see `semantic_layer/.env.example` and `semantic_layer/profiles.yml`), then restart with `make semantic-up` (or `docker compose -f semantic_layer/docker-compose.yml up -d`).

| `DBT_WAREHOUSE` | Required `.env` Variables | `metricflow-server` | `flowproxy` (`--profile bi-tools`) | Notes |
| --- | --- | --- | --- | --- |
| `duckdb` (default) | `DUCKDB_PATH` | Supported | Supported (exclusive lock) | Local file; use `semantic-bi-up` / `semantic-bi-down` to swap |
| `trino` | `TRINO_HOST`, `TRINO_PORT`, `TRINO_USER`, `TRINO_CATALOG`, `TRINO_SCHEMA` | Supported | Not supported | Points to existing k3d Trino (`localhost:8081` / cluster service) |
| `postgres` | `PG_HOST`, `PG_PORT`, `PG_USER`, `PG_PASSWORD`, `PG_DBNAME`, `PG_SCHEMA` | Supported | Not supported | No local file lock |
| `snowflake` | `SNOWFLAKE_ACCOUNT`, `SNOWFLAKE_USER`, `SNOWFLAKE_PASSWORD`, `SNOWFLAKE_ROLE`, `SNOWFLAKE_DATABASE`, `SNOWFLAKE_WAREHOUSE`, `SNOWFLAKE_SCHEMA` | Supported | Supported | No local file lock |
| `bigquery` | `BIGQUERY_PROJECT`, `BIGQUERY_DATASET`, `BIGQUERY_KEYFILE` | Supported | Not supported | Service account JSON mounted into container |
| `databricks` | `DATABRICKS_HOST`, `DATABRICKS_HTTP_PATH`, `DATABRICKS_TOKEN`, `DATABRICKS_SCHEMA` | Supported | Not supported | SQL Warehouse / cluster |
| `redshift` | `REDSHIFT_HOST`, `REDSHIFT_PORT`, `REDSHIFT_USER`, `REDSHIFT_PASSWORD`, `REDSHIFT_DBNAME`, `REDSHIFT_SCHEMA` | Supported | Supported | No local file lock |
