"""Historical demo releases only. Fresh namespaces, source-only staging, no cleanup."""

import base64
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import time

import trino.dbapi
import yaml

from scripts import lightdash, serving_stack

LABEL = "Historical generated demo snapshot inputs; current-source Trino rebuild; NOT live ingestion"
EXISTING = {"id": "20261118_01", "bucket": "lesson-de-for-fun-20261118-01",
            "prefix": "historical-demo-v1"}
TABLES = {"fan_pings": 10000, "pos_transactions": 10000,
          "interaction_events": 10000, "ai_telemetry": 7000}
TENANTS = {"fan_pings": [3241, 3421, 3338], "pos_transactions": [3241, 3421, 3338],
           "interaction_events": [3313, 3358, 3329], "ai_telemetry": [2271, 2383, 2346]}


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def identity(release):
    import re
    if not re.fullmatch(r"[a-z0-9_]{8,48}", release["id"]):
        raise ValueError("Invalid lesson release identity")
    expected_bucket = "lesson-de-for-fun-" + release["id"].replace("_", "-")
    if release["bucket"] != expected_bucket or release["prefix"] != "historical-demo-v1":
        raise ValueError("Invalid lesson bucket/prefix")
    return {name: f"lesson_{release['id']}_{name}"
            for name in ("raw_arena", "raw_podium", "analytics")}


def stage(root, project, release):
    schemas = identity(release)
    lightdash.stage_project(root, project)
    source_path = project / "models/sources.yml"
    sources = yaml.safe_load(source_path.read_text())
    for source in sources["sources"]:
        source.update(schema=schemas[source["name"]], database="hive")
        source.pop("meta", None)
    source_path.write_text(yaml.safe_dump(sources, sort_keys=False))
    profile_path = project / "profiles.yml"
    profile = yaml.safe_load(profile_path.read_text())
    profile["project_sandbox"]["outputs"]["trino"].update(
        host="127.0.0.1", port=8081, schema=schemas["analytics"], database="hive",
        user="lesson_release", password="", http_scheme="http")
    # Old CLI renders Jinja before parsing YAML; safe_dump escapes quotes in
    # unrelated dev expressions. Stage only the explicit, concrete Trino target.
    profile["project_sandbox"] = {
        "target": "trino",
        "outputs": {"trino": profile["project_sandbox"]["outputs"]["trino"]},
    }
    profile_path.write_text(yaml.safe_dump(profile, sort_keys=False))
    macro = project / "macros/cross_database.sql"
    text = macro.read_text()
    if "s3://data-lakehouse/analytics/" not in text:
        raise ValueError("S3 staging contract changed; review release isolation")
    macro.write_text(text.replace("s3://data-lakehouse/analytics/",
                                 f"s3://{release['bucket']}/{release['prefix']}/analytics/"))


def query(sql):
    connection = trino.dbapi.connect(host="127.0.0.1", port=8081, user="lesson_release",
                                    catalog="hive", request_timeout=20, max_attempts=1)
    try:
        cursor = connection.cursor()
        cursor.execute(sql)
        return cursor.fetchall()
    finally:
        connection.close()


def verify(release):
    """Bounded read-only reuse gate; never silently rebuild a partial release."""
    schemas = identity(release)
    for table in TABLES:
        schema = schemas["raw_arena" if table in ("fan_pings", "pos_transactions") else "raw_podium"]
        for relation in (f"{schema}.{table}", f"{schemas['analytics']}.base_{table}"):
            rows = query(f"SELECT tenant_id, count(*), count(generated_at) FROM hive.{relation} "
                         "GROUP BY 1 ORDER BY 1")
            prefix = "seg" if schema == schemas["raw_arena"] else "podium"
            expected = [[f"{prefix}_00{i}", n, 0] for i, n in enumerate(TENANTS[table], 1)]
            if rows != expected:
                raise ValueError("Historical demo release counts/provenance mismatch; explicit rebuild required")
    relations = query("SELECT table_name FROM hive.information_schema.tables "
                      f"WHERE table_schema = '{schemas['analytics']}'")
    if len(relations) != 14:
        raise ValueError("Expected 14 lesson models; refusing partial release")
    for table in [f"base_{name}" for name in TABLES] + [
        "mtt_arena_bottlenecks", "mtt_dynamic_pricing", "mtt_merchant_sentiment", "mtt_ai_slas", "time_spine_daily"
    ]:
        ddl = query(f"SHOW CREATE TABLE hive.{schemas['analytics']}.{table}")[0][0]
        if f"s3://{release['bucket']}/{release['prefix']}/analytics/{table}" not in ddl:
            raise ValueError("Lesson table storage isolation mismatch")
    return schemas


def rebuild(config, state):
    """One fresh first-build; failures leave their isolated evidence, never DROP."""
    import duckdb
    from minio import Minio
    import urllib3
    serving_stack.verify_target(state / "kubeconfig")
    snapshot, manifest = Path(config["snapshot"]), Path(config["manifest"])
    before = {str(path): digest(path) for path in (snapshot, manifest)}
    if before != config["source_hashes"]:
        raise ValueError("Configured historical input hashes changed; review setup explicitly")
    release = {"id": time.strftime("%Y%m%d_%H%M%S_") + secrets.token_hex(4),
               "prefix": "historical-demo-v1"}
    release["bucket"] = "lesson-de-for-fun-" + release["id"].replace("_", "-")
    schemas = identity(release)
    work = state / "releases" / release["id"]
    work.mkdir(parents=True, mode=0o700)
    stage(lightdash.ROOT, work / "dbt_project", release)
    if any(row[0] in schemas.values() for row in query("SHOW SCHEMAS FROM hive")):
        raise ValueError("Fresh schema collision; nothing overwritten")
    secret = json.loads(serving_stack.kubectl(
        state / "kubeconfig", "get", "secret", "serving-credentials", "-o", "json",
        capture_output=True, timeout=30).stdout)["data"]
    credentials = {key: base64.b64decode(secret[key]).decode()
                   for key in ("MINIO_ROOT_USER", "MINIO_ROOT_PASSWORD")}
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    argv = ["kubectl", "--kubeconfig", str(state / "kubeconfig"), "--context", "k3d-sandbox",
            "-n", "default", "--request-timeout=15s", "port-forward", "--address", "127.0.0.1",
            "svc/minio", f"{port}:9000"]
    forward = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 20
        while True:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=.2):
                    break
            except OSError:
                if forward.poll() is not None or time.monotonic() > deadline:
                    raise ValueError("Owned S3 forward failed")
                time.sleep(.1)
        s3 = Minio(f"127.0.0.1:{port}", secure=False, access_key=credentials["MINIO_ROOT_USER"],
                   secret_key=credentials["MINIO_ROOT_PASSWORD"],
                   http_client=urllib3.PoolManager(
                       timeout=urllib3.Timeout(connect=2, read=20), retries=False))
        if s3.bucket_exists(release["bucket"]):
            raise ValueError("Fresh bucket collision; nothing overwritten")
        s3.make_bucket(release["bucket"])
        sources = yaml.safe_load((lightdash.ROOT / "dbt_project/models/sources.yml").read_text())
        with duckdb.connect(str(snapshot), read_only=True) as db:
            for source in sources["sources"]:
                schema = schemas[source["name"]]
                query(f"CREATE SCHEMA hive.{schema} WITH "
                      f"(location='s3://{release['bucket']}/{release['prefix']}/{source['name']}/')")
                for table in source["tables"]:
                    name = table["name"]
                    columns = ", ".join(f'"{column["name"]}"' for column in table["columns"]
                                        if column["name"] != "generated_at")
                    exported = work / f"{name}.parquet"
                    # Parameterized destination; original snapshot is always read_only.
                    db.execute(f"COPY (SELECT {columns}, CAST(NULL AS TIMESTAMP) AS generated_at "
                               f"FROM base_{name}) TO ? (FORMAT PARQUET)", [str(exported)])
                    key = f"{release['prefix']}/{source['name']}/{name}/snapshot.parquet"
                    s3.fput_object(release["bucket"], key, str(exported))
                    definitions = ", ".join(
                        f'"{c["name"]}" {("timestamp(3)" if c["data_type"] == "timestamp" else c["data_type"])}'
                        for c in table["columns"])
                    query(f"CREATE TABLE hive.{schema}.{name} ({definitions}) WITH "
                          f"(format='PARQUET', external_location='s3://{release['bucket']}/"
                          f"{release['prefix']}/{source['name']}/{name}/')")
        query(f"CREATE SCHEMA hive.{schemas['analytics']} WITH "
              f"(location='s3://{release['bucket']}/{release['prefix']}/analytics/')")
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("DBT_", "TRINO_", "LIGHTDASH_", "UV_"))}
        env.update(DBT_SEND_ANONYMOUS_USAGE_STATS="false", DBT_LOG_PATH=str(work / "logs"))
        result = lightdash.owned_command(
            ["uv", "run", "--offline", "--no-sync", "dbt", "build", "--project-dir",
             str(work / "dbt_project"), "--profiles-dir", str(work / "dbt_project"),
             "--target", "trino", "--no-partial-parse"],
            timeout=600, cwd=lightdash.ROOT, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if result.returncode:
            raise ValueError("Fresh release build failed; retained evidence, previous release unchanged")
        results = json.loads((work / "dbt_project/target/run_results.json").read_text())["results"]
        models = [r for r in results if r["unique_id"].startswith("model.")]
        tests = [r for r in results if r["unique_id"].startswith("test.")]
        if (len(models) != 14 or any(r["status"] != "success" for r in models)
                or sum(r["status"] == "pass" for r in tests) != 102
                or [r.get("failures") for r in tests if r["status"] == "warn"] != [4670]
                or len(tests) != 103):
            raise ValueError("Fresh release test contract changed; inspect retained run_results before promotion")
        verify(release)
        (work / "release.json").write_text(json.dumps(
            {"release": release, "label": LABEL, "source_hashes": before}, indent=2))
        return release
    finally:
        forward.terminate()
        forward.wait(timeout=10)
        if before != {str(path): digest(path) for path in (snapshot, manifest)}:
            raise ValueError("Original historical artifacts changed")
