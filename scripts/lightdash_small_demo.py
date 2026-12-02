"""Separate, create-only publisher for the explicitly approved six-metric demo.

Never invokes the CLI, schema sync, legacy layouts, or a data build.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import urllib.error
import urllib.request

import jsonschema


ROOT = Path(__file__).resolve().parents[1]
CONTENT = ROOT / "lightdash/small-demo/content.json"
SCHEMA_SHA256 = "5bfffa765c2b2dd4c5ae25829c58015db4b6f06ae2fb9e27849e5253f19d7984"
PROJECT = "8f398e45-220e-4c65-b153-50ee54af03a7"
ANALYTICS = "lesson_20261118_01_analytics"
URL = "http://127.0.0.1:8080"
EXPECTED = [
    ("mtt_dynamic_pricing", "total_revenue_sum"),
    ("mtt_dynamic_pricing", "transaction_count_sum"),
    ("mtt_arena_bottlenecks", "average_dwell_time"),
    ("mtt_merchant_sentiment", "merchant_sentiment_score"),
    ("mtt_ai_slas", "ai_sla_compliance"),
    ("mtt_ai_slas", "ai_token_consumption"),
]


def documents():
    source = json.loads(CONTENT.read_text())
    if [(c["explore"], c["metric"]) for c in source["charts"]] != EXPECTED:
        raise ValueError("Only the approved six native metrics may be published")
    common = {k: source[k] for k in ("spaceSlug", "updatedAt")}
    common["version"] = 1
    charts = []
    for c in source["charts"]:
        field = c["explore"] + "_" + c["metric"]
        charts.append({
            **common, "slug": c["slug"], "name": c["name"],
            "description": c["description"], "tableName": c["explore"],
            "metricQuery": {
                "exploreName": c["explore"], "dimensions": [], "metrics": [field],
                "filters": {}, "sorts": [], "limit": 1, "tableCalculations": [],
                "metricOverrides": {}, "additionalMetrics": [], "customDimensions": [],
            },
            "chartConfig": {"type": "big_number", "config": {
                "selectedField": field, "showBigNumberLabel": False,
                "showComparison": False,
            }},
            "tableConfig": {"columnOrder": [field]},
        })
    tiles = [{
        "type": "markdown", "x": 0, "y": 0, "w": 36, "h": 7,
        "properties": {"title": "Historical generated demo — NOT LIVE", "content": source["notice"]},
    }]
    tiles.extend({
        "type": "saved_chart", "x": i % 3 * 12, "y": 7 + i // 3 * 6,
        "w": 12, "h": 6, "properties": {"chartSlug": c["slug"], "hideTitle": False},
    } for i, c in enumerate(charts))
    tiles.append({
        "type": "markdown", "x": 0, "y": 19, "w": 36, "h": 8,
        "properties": {"title": "Grain, coverage and weighting limitations", "content": source["limitations"]},
    })
    dashboard = {
        **common, "slug": source["slug"], "name": source["name"],
        "description": source["notice"], "tabs": [], "tiles": tiles,
        "filters": {"dimensions": [], "metrics": [], "tableCalculations": []},
    }
    return charts, dashboard


def validate(schema_path):
    return validate_documents(Path(schema_path).read_bytes(), *documents())


def validate_documents(raw, charts, dashboard):
    if hashlib.sha256(raw).hexdigest() != SCHEMA_SHA256:
        raise ValueError("Expected exact release-tag 0.1575.0 Swagger schema")
    schema = json.loads(raw)
    for kind, items in (("ChartAsCode", charts), ("DashboardAsCode", [dashboard])):
        validator = jsonschema.Draft7Validator({
            "$ref": "#/components/schemas/" + kind, "components": schema["components"],
        }, format_checker=jsonschema.FormatChecker())
        for item in items:
            validator.validate(item)
    return charts, dashboard


def api(key, path, body=None):
    request = urllib.request.Request(
        URL + path, data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": "ApiKey " + key, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            result = json.load(response)
    except (urllib.error.URLError, ValueError):
        raise RuntimeError("Lightdash request failed; raw response suppressed") from None
    if result.get("status") != "ok":
        raise RuntimeError("Lightdash returned non-success; response suppressed")
    return result["results"]


def require_created(result, kind, slug):
    changes = result[kind]
    if len(changes) != 1 or changes[0]["action"] != "create" or changes[0]["data"]["slug"] != slug:
        raise ValueError("Unexpected publication outcome; stop and inspect scoped remote state")
    other = "dashboards" if kind == "charts" else "charts"
    if result.get(other):
        raise ValueError("Unexpected changes to other content")
    if any(s["action"] != "create" for s in result.get("spaces", [])):
        raise ValueError("Unexpected mutation of an existing space")
    return changes[0]["data"]


def verify_readback(item, saved, kind):
    keys = ["name", "description", "spaceSlug"]
    keys += ["metricQuery", "chartConfig", "tableConfig"] if kind == "charts" else ["filters", "tabs"]
    if any(saved.get(k) != item[k] for k in keys):
        raise ValueError("Published content changed unexpectedly")
    if kind == "dashboards":
        if len(saved["tiles"]) != len(item["tiles"]):
            raise ValueError("Published dashboard tile count differs")
        for expected, actual in zip(item["tiles"], saved["tiles"]):
            for key, value in expected.items():
                if key == "properties":
                    if any(actual[key].get(k) != v for k, v in value.items()):
                        raise ValueError("Published dashboard tile properties differ")
                elif actual.get(key) != value:
                    raise ValueError("Published dashboard tile geometry/type differs")


def execute(schema_path, key_path, publish=False, resume_verified=False):
    charts, dashboard = validate(schema_path)
    key_path = Path(key_path)
    metadata = key_path.lstat()
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid() or stat.S_IMODE(metadata.st_mode) != 0o600:
        raise ValueError("API key must be an owner-only regular file")
    key = key_path.read_text().strip()
    return publish_content(charts, dashboard, key, PROJECT, ANALYTICS, publish, resume_verified)


def publish_content(charts, dashboard, key, project, analytics, publish, resume_verified):
    base = f"/api/v1/projects/{project}"
    if api(key, "/api/v1/health")["version"] != "0.1575.0":
        raise ValueError("Unexpected running Lightdash version")
    if api(key, base)["name"] != "DE for Fun":
        raise ValueError("Confirmed project identity mismatch")
    evidence = {"projectUuid": project, "metrics": [], "tenantCoverage": {}}
    for c in charts:
        explore = c["tableName"]
        spec = next(x for x in EXPECTED if explore + "_" + x[1] == c["metricQuery"]["metrics"][0])
        compiled = api(key, base + "/explores/" + explore)
        if compiled["tables"][explore]["sqlTable"] != f'"hive"."{analytics}"."{explore}"':
            raise ValueError("Explore no longer points at the approved serving release")
        if spec[1] not in compiled["tables"][explore]["metrics"]:
            raise ValueError("Missing actual compiled native metric")
        result = api(key, base + "/explores/" + explore + "/runQuery", c["metricQuery"])
        field = c["metricQuery"]["metrics"][0]
        if len(result["rows"]) != 1 or result["rows"][0][field]["value"]["raw"] is None:
            raise ValueError("Tile query did not return a non-null aggregate")
        evidence["metrics"].append({
            "slug": c["slug"], "field": field, "query": c["metricQuery"],
            "rows": result["rows"], "cacheMetadata": result.get("cacheMetadata"),
            "compiledSql": compiled["tables"][explore]["metrics"][spec[1]]["compiledSql"],
            "sqlTable": compiled["tables"][explore]["sqlTable"],
        })
        if explore not in evidence["tenantCoverage"]:
            dimension = explore + "_tenant_id"
            query = {**c["metricQuery"], "dimensions": [dimension], "limit": 10}
            rows = api(key, base + "/explores/" + explore + "/runQuery", query)["rows"]
            tenants = sorted(r[dimension]["value"]["raw"] for r in rows)
            prefix = "seg" if explore in ("mtt_dynamic_pricing", "mtt_arena_bottlenecks") else "podium"
            if tenants != [prefix + "_00" + str(i) for i in range(1, 4)]:
                raise ValueError("Unexpected tenant coverage")
            evidence["tenantCoverage"][explore] = tenants
    if publish:
        # No retry/upsert of existing slugs: even our own partial run requires review.
        reusable = {}
        for kind, items in (("charts", charts), ("dashboards", [dashboard])):
            existing = api(key, base + "/" + kind + "/code")
            if existing["total"] != len(existing[kind]):
                raise ValueError("Unbounded content listing; review before publication")
            for item in items:
                matches = [c for c in existing[kind] if c["slug"] == item["slug"] or c["name"] == item["name"]]
                if matches:
                    if not resume_verified or len(matches) != 1 or matches[0]["slug"] != item["slug"]:
                        raise ValueError("Refusing to overwrite existing content")
                    verify_readback(item, matches[0], kind)
                    reusable[item["slug"]] = True
        evidence["created"] = []
        evidence["reusedVerified"] = list(reusable)
        for kind, items in (("charts", charts), ("dashboards", [dashboard])):
            for item in items:
                if item["slug"] in reusable:
                    continue  # Readback-verified; never POST existing content.
                result = api(key, base + "/" + kind + "/" + item["slug"] + "/code", item)
                created = require_created(result, kind, item["slug"])
                saved = api(key, base + "/" + kind + "/code?ids=" + item["slug"])[kind]
                if len(saved) != 1 or saved[0]["slug"] != item["slug"]:
                    raise ValueError("Published content readback failed")
                verify_readback(item, saved[0], kind)
                if kind == "dashboards":
                    evidence["dashboardUrl"] = URL + f"/projects/{project}/dashboards/" + created["uuid"]
                evidence["created"].append({"kind": kind, "slug": item["slug"], "uuid": created["uuid"]})
    return evidence


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schema", required=True)
    parser.add_argument("--key-file")
    parser.add_argument("--publish", action="store_true")
    parser.add_argument("--resume-verified", action="store_true",
                        help="Skip exact readback-matching partial content; never overwrite")
    args = parser.parse_args()
    if args.key_file:
        print(json.dumps(execute(args.schema, args.key_file, args.publish, args.resume_verified), indent=2))
    elif args.publish:
        parser.error("--publish requires --key-file")
    else:
        validate(args.schema)
        print("Exact 0.1575.0 schema: six charts and separate complete layout valid.")
