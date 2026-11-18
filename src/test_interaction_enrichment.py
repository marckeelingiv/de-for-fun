"""Execute real model/test SQL on isolated fixtures; never open the warehouse."""

from pathlib import Path
import tempfile
import unittest

import duckdb
from jinja2 import Environment, StrictUndefined
import yaml


PROJECT = Path(__file__).resolve().parent.parent / "dbt_project"
INTERMEDIATE = "models/intermediate/podium/int_interaction_enriched.sql"
KEY_CHECK = "tests/assert_interaction_enrichment_input_keys.sql"
ORPHAN_CHECK = "tests/warn_interaction_enrichment_orphans.sql"
MART = "models/marts/podium/mtt_merchant_sentiment.sql"

# Previous full-computation semantics, on its valid single-tenant unique input.
LEGACY_SQL = """
with joined as (
    select i.*, t.sentiment_score
    from stg_interaction_events i
    left join stg_ai_telemetry t on i.interaction_id = t.interaction_id
)
select tenant_id, merchant_id, cast(min(timestamp) as date) as date_day,
    max(timestamp) as latest_timestamp, count(*) as interaction_count,
    count(sentiment_score) as ai_interaction_count,
    avg(sentiment_score) as avg_sentiment,
    count(*) filter (where sentiment_score >= 0.5) as positive_sentiment_count,
    count(*) filter (where sentiment_score < 0.0) as negative_sentiment_count,
    coalesce(round(avg(sentiment_score), 2), 0.0) as sentiment_score,
    cast(count(*) filter (where sentiment_score >= 0.5) as double)
        / nullif(count(sentiment_score), 0) as sentiment_ratio,
    cast(count(*) filter (where is_inbound) as double)
        / nullif(count(*), 0) as inbound_ratio,
    cast(count(*) filter (where is_sms) as double)
        / nullif(count(*), 0) as sms_ratio
from joined group by tenant_id, merchant_id
"""


def render(path):
    # Only dbt wiring is stubbed; the checked-in SELECTs run unchanged in DuckDB.
    env = Environment(undefined=StrictUndefined)
    return env.from_string((PROJECT / path).read_text()).render(
        config=lambda **kwargs: "",
        ref=lambda name: name,
        is_incremental=lambda: False,
        trino_s3_properties=lambda name: None,
        date_from_timestamp=lambda expression: f"cast({expression} as date)",
        as_double=lambda expression: f"cast({expression} as double)",
    )


class InteractionEnrichmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(
            prefix="interaction-enrichment-", dir="/tmp/opencode"
        )
        self.addCleanup(self.temp.cleanup)
        self.db = duckdb.connect(str(Path(self.temp.name) / "fixture.duckdb"))
        self.addCleanup(self.db.close)
        self.db.execute("""
            create table stg_interaction_events (
                tenant_id varchar, merchant_id varchar, interaction_id varchar,
                timestamp timestamp, is_inbound boolean, is_sms boolean
            );
            create table stg_ai_telemetry (
                tenant_id varchar, interaction_id varchar, sentiment_score double
            );
        """)
        self.db.execute("create view int_interaction_enriched as " + render(INTERMEDIATE))

    def interaction(self, tenant="a", interaction="i", merchant="m",
                    inbound=True, sms=True):
        self.db.execute(
            "insert into stg_interaction_events values (?, ?, ?, "
            "'2024-01-01 10:00:00', ?, ?)",
            [tenant, merchant, interaction, inbound, sms],
        )

    def telemetry(self, tenant="a", interaction="i", score=0.8):
        self.db.execute("insert into stg_ai_telemetry values (?, ?, ?)",
                        [tenant, interaction, score])

    def query(self, path):
        return self.db.execute(render(path)).fetchall()

    def test_tenant_collision_does_not_cross_join(self):
        self.interaction()
        self.interaction(tenant="b")
        self.telemetry()
        self.telemetry(tenant="b", score=-0.4)
        self.assertEqual(self.query(KEY_CHECK), [])
        self.assertEqual(
            self.db.execute("select tenant_id, sentiment_score from "
                            "int_interaction_enriched order by tenant_id").fetchall(),
            [("a", 0.8), ("b", -0.4)],
        )
        self.assertEqual(len(self.query(MART)), 2)

    def test_non_ai_and_null_score_preserve_interactions(self):
        self.interaction()
        self.interaction(interaction="unscored")
        self.telemetry(interaction="unscored", score=None)
        self.assertEqual(self.query(KEY_CHECK), [])
        self.assertEqual(self.query(ORPHAN_CHECK), [])
        rows = self.query(MART)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][4:11], (2, 0, None, 0, 0, 0.0, None))

    def test_duplicates_are_rejected_not_deduplicated(self):
        for source in ("telemetry", "interactions"):
            for score in (0.8, -0.4):
                with self.subTest(source=source, second_score=score):
                    self.db.execute("delete from stg_interaction_events")
                    self.db.execute("delete from stg_ai_telemetry")
                    self.interaction()
                    self.telemetry()
                    if source == "telemetry":
                        self.telemetry(score=score)
                    else:
                        self.interaction()
                    self.assertEqual(self.query(KEY_CHECK), [(source, "a", "i", 2)])
                    # Deliberately no hidden winner/averaging. Invalid input must
                    # fail the dbt error test, not be presented as valid grain.
                    self.assertEqual(len(self.query(INTERMEDIATE)), 2)

    def test_null_keys_are_rejected(self):
        self.interaction(tenant=None)
        self.telemetry(interaction=None)
        self.assertEqual(
            sorted(self.query(KEY_CHECK), key=lambda row: row[0]),
            [("interactions", None, "i", 1), ("telemetry", "a", None, 1)],
        )

    def test_orphan_ai_is_reported_and_not_attributed(self):
        self.interaction()
        self.telemetry(tenant="b")  # ID exists, tenant does not match.
        self.telemetry(interaction="missing")
        self.assertEqual(set(self.query(ORPHAN_CHECK)),
                         {("b", "i"), ("a", "missing")})
        self.assertEqual(self.query(KEY_CHECK), [])
        self.assertEqual(self.query(MART)[0][4:6], (1, 0))
        self.assertEqual(self.db.execute(
            "select count(*) from stg_ai_telemetry").fetchone(), (2,))
        sla = (PROJECT / "models/marts/podium/mtt_ai_slas.sql").read_text()
        self.assertIn("ref('stg_ai_telemetry')", sla)
        self.assertNotIn("int_interaction_enriched", sla)

    def test_equivalence_to_previous_valid_full_computation(self):
        for interaction, merchant, inbound, sms, score in (
            ("positive", "m", True, True, 0.8),
            ("negative", "m", False, False, -0.4),
            ("neutral", "m", True, False, 0.2),
            ("no-ai", "m", False, True, None),
            ("other-merchant", "n", True, True, 0.6),
        ):
            self.interaction(interaction=interaction, merchant=merchant,
                             inbound=inbound, sms=sms)
            if score is not None:
                self.telemetry(interaction=interaction, score=score)
        self.assertEqual(self.query(KEY_CHECK), [])
        self.assertEqual(self.query(ORPHAN_CHECK), [])
        self.assertEqual(
            sorted(self.query(MART)),
            sorted(self.db.execute(LEGACY_SQL).fetchall()),
        )

    def test_empty_inputs(self):
        for path in (INTERMEDIATE, KEY_CHECK, ORPHAN_CHECK, MART):
            with self.subTest(path=path):
                self.assertEqual(self.query(path), [])

    def test_dbt_guard_severity_and_documented_grain(self):
        self.assertIn("config(severity='error')", (PROJECT / KEY_CHECK).read_text())
        self.assertIn("config(severity='warn')", (PROJECT / ORPHAN_CHECK).read_text())
        schema = yaml.safe_load(
            (PROJECT / "models/intermediate/podium/schema.yml").read_text()
        )["models"][0]
        self.assertEqual(schema["name"], "int_interaction_enriched")
        self.assertIn("one row per (tenant_id, interaction_id)", schema["description"])
        self.assertIn("assert_interaction_enrichment_input_keys", schema["description"])


if __name__ == "__main__":
    unittest.main()
