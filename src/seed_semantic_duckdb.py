"""Deterministic local DuckDB seeder for the Arena/Podium semantic layer."""

import argparse
import os
import random
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import duckdb
import polars as pl
from jinja2 import Environment, StrictUndefined

from src.generator_podium import (
    AI_COVERAGE,
    _generate_pools,
    generate_ai_telemetry,
    generate_interaction_events,
)
from src.generator_seg import generate_fan_pings, generate_pos_transactions

REPO_ROOT = Path(__file__).resolve().parent.parent
DBT_PROJECT_DIR = REPO_ROOT / "dbt_project"
DEFAULT_DB_PATH = DBT_PROJECT_DIR / "target" / "dev.duckdb"

REQUIRED_TABLES = (
    "mtt_arena_bottlenecks",
    "mtt_dynamic_pricing",
    "mtt_merchant_sentiment",
    "mtt_ai_slas",
    "time_spine_daily",
)

SEED_BASE_DATE = datetime(2025, 7, 12)
SEED_GENERATED_AT = datetime(2025, 7, 14, 0, 0, 0)


def _is_already_seeded(db_path: Path) -> bool:
    """Return True if all required mart/time-spine base tables exist with rows."""
    if not db_path.exists():
        return False
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        rows = con.execute(
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = 'main' AND table_type = 'BASE TABLE'
            """
        ).fetchall()
        existing = {row[0] for row in rows}
        if not set(REQUIRED_TABLES).issubset(existing):
            return False
        for table in REQUIRED_TABLES:
            count = con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            if count <= 0:
                return False
        return True
    finally:
        con.close()


def _normalize_2025_timestamps(
    df: pl.DataFrame, *, preserve_time_of_day: bool = False
) -> pl.DataFrame:
    """Pin timestamps into 2025-07-12..2025-07-14 and ensure generated_at exists."""
    new_ts: list[datetime] = []
    for idx, ts in enumerate(df["timestamp"].to_list()):
        day_offset = idx % 3
        if preserve_time_of_day:
            new_ts.append(
                datetime(2025, 7, 12 + day_offset, ts.hour, ts.minute, ts.second)
            )
        else:
            new_ts.append(ts + timedelta(days=day_offset))
    return df.with_columns(
        pl.Series("timestamp", new_ts, dtype=pl.Datetime),
        pl.lit(SEED_GENERATED_AT).cast(pl.Datetime).alias("generated_at"),
    )


def _generate_raw_tables(seed: int = 42) -> dict[str, pl.DataFrame]:
    """Generate deterministic 2025 raw datasets using the repo generators."""
    fan_pings = _normalize_2025_timestamps(
        generate_fan_pings(num_rows=2000, seed=seed)
    )
    pos_transactions = _normalize_2025_timestamps(
        generate_pos_transactions(num_rows=1000, seed=seed + 1)
    )

    pools = _generate_pools(seed)
    interaction_events = _normalize_2025_timestamps(
        generate_interaction_events(num_rows=1500, seed=seed, pools=pools),
        preserve_time_of_day=True,
    )

    ai_rng = random.Random(seed)
    all_interaction_ids = interaction_events["interaction_id"].to_list()
    ai_count = int(len(all_interaction_ids) * AI_COVERAGE)
    ai_ids = ai_rng.sample(all_interaction_ids, ai_count)
    ai_telemetry = _normalize_2025_timestamps(
        generate_ai_telemetry(ai_ids, seed=seed + 2),
        preserve_time_of_day=True,
    )

    return {
        "raw_arena__fan_pings": fan_pings,
        "raw_arena__pos_transactions": pos_transactions,
        "raw_podium__interaction_events": interaction_events,
        "raw_podium__ai_telemetry": ai_telemetry,
    }


def seed_duckdb(db_path: Path, force: bool = False, seed: int = 42) -> dict[str, int]:
    """Seed raw tables and materialize all 14 dbt models into DuckDB."""
    if not force and _is_already_seeded(db_path):
        return {}

    db_path.parent.mkdir(parents=True, exist_ok=True)
    raw_tables = _generate_raw_tables(seed=seed)

    env = Environment(undefined=StrictUndefined)
    env.globals["return"] = lambda value: value
    macros = (DBT_PROJECT_DIR / "macros" / "cross_database.sql").read_text()

    pending = {path.stem: path for path in (DBT_PROJECT_DIR / "models").rglob("*.sql")}
    built: set[str] = set()
    counts: dict[str, int] = {}

    con = duckdb.connect(str(db_path))
    try:
        for table_name, df in raw_tables.items():
            con.register("_seed_df", df)
            con.execute(f'CREATE OR REPLACE TABLE "{table_name}" AS SELECT * FROM _seed_df')
            con.unregister("_seed_df")

        while pending:
            ready = sorted(
                name
                for name, path in pending.items()
                if set(re.findall(r"ref\('(\w+)'\)", path.read_text())) <= built
            )
            if not ready:
                raise RuntimeError(f"Unresolved model dependencies: {sorted(pending)}")
            for name in ready:
                path = pending.pop(name)
                sql = env.from_string(macros + path.read_text()).render(
                    target=SimpleNamespace(type="duckdb"),
                    config=lambda **kwargs: "",
                    ref=lambda model: f'"{model}"',
                    source=lambda src, tbl: f'"{src}__{tbl}"',
                    is_incremental=lambda: False,
                    trino_s3_properties=lambda model: None,
                )
                is_staging = "staging" in path.parts
                existing_type = con.execute(
                    """
                    SELECT table_type
                    FROM information_schema.tables
                    WHERE table_schema = 'main' AND table_name = ?
                    """,
                    [name],
                ).fetchone()
                if is_staging:
                    if existing_type and existing_type[0] == "BASE TABLE":
                        con.execute(f'DROP TABLE "{name}"')
                    con.execute(f'CREATE OR REPLACE VIEW "{name}" AS {sql}')
                else:
                    if existing_type and existing_type[0] == "VIEW":
                        con.execute(f'DROP VIEW "{name}"')
                    con.execute(f'CREATE OR REPLACE TABLE "{name}" AS {sql}')
                counts[name] = con.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
                built.add(name)
    finally:
        con.close()

    return counts


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Deterministically seed local DuckDB with Arena/Podium dbt models."
    )
    parser.add_argument(
        "--db-path",
        default=os.environ.get("DUCKDB_PATH") or str(DEFAULT_DB_PATH),
        help="Target DuckDB file path (defaults to $DUCKDB_PATH or dbt_project/target/dev.duckdb).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-seed and overwrite tables even if required tables already exist with rows.",
    )
    args = parser.parse_args()

    db_path = Path(args.db_path)
    counts = seed_duckdb(db_path=db_path, force=args.force)
    if not counts:
        print(f"[seed_semantic_duckdb] Already seeded: {db_path}")
        return 0

    print(f"[seed_semantic_duckdb] Seeded {len(counts)} models into {db_path}:")
    for name in sorted(counts):
        print(f"  {name}: {counts[name]} rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())
