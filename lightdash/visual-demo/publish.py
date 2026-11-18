"""Create-only visual lesson content; reuse the reviewed fixed-project API guards."""

import argparse
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import stat
import sys

import jsonschema

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.lightdash_small_demo import (
    api, PROJECT, URL, SCHEMA_SHA256, require_created, verify_readback,
)

CONTENT = Path(__file__).with_name("content.json")


def documents():
    source = json.loads(CONTENT.read_text())
    common = {"version": 1, "spaceSlug": source["spaceSlug"], "updatedAt": source["updatedAt"]}
    charts = []
    for spec in source["charts"]:
        table, metric = spec["explore"], spec["metric"]
        field = table + "_" + metric
        dimension = spec.get("dimension")
        query = {
            "exploreName": table, "dimensions": [dimension] if dimension else [],
            "metrics": [field], "filters": {}, "limit": 100 if dimension else 1,
            "sorts": [{"fieldId": dimension if spec["type"] == "line" else field,
                       "descending": spec["type"] != "line"}] if dimension else [],
            "tableCalculations": [], "metricOverrides": {}, "additionalMetrics": [],
            "customDimensions": spec.get("customDimensions", []),
        }
        if spec["type"] == "big_number":
            config = {"type": "big_number", "config": {
                "selectedField": field, "showBigNumberLabel": False,
                "showComparison": False,
            }}
        else:
            config = {"type": "cartesian", "config": {
                "layout": {"xField": dimension, "yField": [field],
                           "flipAxes": spec["type"] == "bar", "showGridX": False,
                           "showGridY": True},
                "eChartsConfig": {
                    "legend": {"show": False},
                    "series": [{"type": spec["type"], "name": spec["seriesName"],
                                "color": spec["color"], "showSymbol": True, "smooth": False,
                                "encode": {"xRef": {"field": dimension},
                                           "yRef": {"field": field}}}],
                    "xAxis": [{"name": spec["axis"], "sortType": "default",
                               "inverse": spec["type"] == "bar"}],
                    "yAxis": [{"name": spec["unit"], "min": spec.get("min", "0"),
                               **({"max": spec["max"]} if "max" in spec else {})}],
                },
            }}
        charts.append({**common, "slug": spec["slug"], "name": spec["name"],
                       "description": spec["description"], "tableName": table,
                       "metricQuery": query, "chartConfig": config,
                       "tableConfig": {"columnOrder": query["dimensions"]
                                       + [d["name"] for d in query["customDimensions"]]
                                       + [field]}})
    tiles = []
    for tile in source["tiles"]:
        if "chart" in tile:
            tiles.append({
                "type": "saved_chart", "x": tile["x"], "y": tile["y"],
                "w": tile["w"], "h": tile["h"],
                "properties": {"chartSlug": source["charts"][tile["chart"]]["slug"],
                               "hideTitle": False},
            })
        else:
            tiles.append({"type": "markdown", **tile})
    dashboard = {**common, "slug": source["slug"], "name": source["name"],
                 "description": source["description"], "tiles": tiles, "tabs": [],
                 "filters": {"dimensions": [], "metrics": [], "tableCalculations": []}}
    return charts, dashboard


def validate(schema_path):
    raw = Path(schema_path).read_bytes()
    if hashlib.sha256(raw).hexdigest() != SCHEMA_SHA256:
        raise ValueError("Expected exact release 0.1575.0 schema")
    schema = json.loads(raw)
    charts, dashboard = documents()
    for kind, items in (("ChartAsCode", charts), ("DashboardAsCode", [dashboard])):
        validator = jsonschema.Draft7Validator({
            "$ref": "#/components/schemas/" + kind, "components": schema["components"],
        }, format_checker=jsonschema.FormatChecker())
        for item in items:
            validator.validate(item)
    return charts, dashboard


def run(schema, key_path, publish=False, resume=False):
    charts, dashboard = validate(schema)
    path = Path(key_path)
    mode = path.lstat()
    if (not stat.S_ISREG(mode.st_mode) or mode.st_uid != os.getuid()
            or stat.S_IMODE(mode.st_mode) != 0o600):
        raise ValueError("Expected private owner-only API key")
    key = path.read_text().strip()
    base = f"/api/v1/projects/{PROJECT}"
    if api(key, "/api/v1/health")["version"] != "0.1575.0":
        raise ValueError("Unexpected server version")
    if api(key, base)["name"] != "DE for Fun":
        raise ValueError("Unexpected project")
    # The mart drops calendar date from its GROUP BY. Refuse this line chart
    # unless the actual timestamp-backed input still covers just the named day.
    from trino.dbapi import connect
    connection = connect(host="127.0.0.1", port=8081, user="lesson-visual-readonly",
                         catalog="hive", schema="lesson_20261118_01_analytics",
                         request_timeout=30)
    try:
        cursor = connection.cursor()
        cursor.execute(
            "SELECT min(cast(timestamp as date)), max(cast(timestamp as date)), "
            "count(distinct cast(timestamp as date)), count(*) "
            "FROM hive.lesson_20261118_01_analytics.stg_pos_transactions"
        )
        coverage = cursor.fetchall()
        if coverage != [[date(2025, 7, 12), date(2025, 7, 12), 1, 10000]]:
            raise ValueError("Source no longer supports the historical single-day line")
    finally:
        connection.close()
    evidence = {"projectUuid": PROJECT, "sourceCoverage": [[str(x) for x in coverage[0]]],
                "queries": [], "created": []}
    for chart in charts:
        table, query = chart["tableName"], chart["metricQuery"]
        compiled = api(key, base + "/explores/" + table)["tables"][table]
        if compiled["sqlTable"] != f'"hive"."lesson_20261118_01_analytics"."{table}"':
            raise ValueError("Unexpected serving release")
        for field in query["metrics"]:
            if field.removeprefix(table + "_") not in compiled["metrics"]:
                raise ValueError("Missing native metric")
        for field in query["dimensions"]:
            if field != "lesson_seg_hour" and field.removeprefix(table + "_") not in compiled["dimensions"]:
                raise ValueError("Missing dimension")
        if query["customDimensions"] and query["customDimensions"] != [{
            "id": "lesson_seg_hour", "name": "Hour on 2025-07-12", "table": "mtt_dynamic_pricing",
            "type": "sql", "sql": "${TABLE}.hour", "dimensionType": "number",
        }]:
            raise ValueError("Only the verified physical hour dimension is allowed")
        result = api(key, base + "/explores/" + table + "/runQuery", query)
        rows = result["rows"]
        if not rows or any(r[query["metrics"][0]]["value"]["raw"] is None for r in rows):
            raise ValueError("Empty/null chart query")
        if query["dimensions"] == ["lesson_seg_hour"]:
            if [r["lesson_seg_hour"]["value"]["raw"] for r in rows] != [18, 19, 20, 21, 22]:
                raise ValueError("Historical single-day hour coverage changed")
        evidence["queries"].append({"slug": chart["slug"], "query": query,
                                    "rows": rows, "cacheMetadata": result.get("cacheMetadata")})
    # Verify both names and slugs, before any write. Resume skips exact matching
    # owned content only, never POSTs updates or overwrites existing dashboards.
    existing = {}
    for kind, items in (("charts", charts), ("dashboards", [dashboard])):
        listed = api(key, base + "/" + kind + "/code")
        if listed["total"] != len(listed[kind]):
            raise ValueError("Incomplete listing")
        for item in items:
            matches = [c for c in listed[kind] if c["slug"] == item["slug"] or c["name"] == item["name"]]
            if matches:
                if len(matches) != 1 or matches[0]["slug"] != item["slug"] or not resume:
                    raise ValueError("Refusing duplicate/overwrite")
                verify_readback(item, matches[0], kind)
                existing[item["slug"]] = matches[0]
    if publish:
        for kind, items in (("charts", charts), ("dashboards", [dashboard])):
            for item in items:
                if item["slug"] in existing:
                    continue
                result = api(key, base + "/" + kind + "/" + item["slug"] + "/code", item)
                created = require_created(result, kind, item["slug"])
                saved = api(key, base + "/" + kind + "/code?ids=" + item["slug"])[kind]
                if len(saved) != 1 or saved[0]["slug"] != item["slug"]:
                    raise ValueError("Unexpected readback")
                verify_readback(item, saved[0], kind)
                evidence["created"].append({"kind": kind, "slug": item["slug"], "uuid": created["uuid"]})
                if kind == "dashboards":
                    evidence["dashboardUrl"] = URL + f"/projects/{PROJECT}/dashboards/" + created["uuid"]
    return evidence


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schema", required=True)
    parser.add_argument("--key-file")
    parser.add_argument("--publish", action="store_true")
    parser.add_argument("--resume-verified", action="store_true")
    args = parser.parse_args()
    if args.key_file:
        print(json.dumps(run(args.schema, args.key_file, args.publish, args.resume_verified), indent=2))
    elif args.publish:
        parser.error("Publication requires private key file")
    else:
        validate(args.schema)
        print("Exact 0.1575.0 schema validation passed")
