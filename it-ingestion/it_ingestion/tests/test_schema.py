"""US-302 schema tests: static checks always; live checks against TimescaleDB when CITADEL_TEST_DB_DSN is set.

docker run -d --rm --name citadel-test-tsdb -e POSTGRES_PASSWORD=test -p 55432:5432 <timescaledb image>
CITADEL_TEST_DB_DSN=postgresql://postgres:test@127.0.0.1:55432/postgres pytest it-ingestion
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from ot_gateway.opcua_source import PLANT_TAGS

from it_ingestion import schema
from simulators.virtual_plc.tag_map import FAULT_TRIGGER, INPUT_REGISTERS, PLC_HEARTBEAT_COUNT

DSN = os.environ.get("CITADEL_TEST_DB_DSN", "")
needs_db = pytest.mark.skipif(not DSN, reason="CITADEL_TEST_DB_DSN not set (needs a TimescaleDB instance)")

TAG_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")  # mirrors the CHECK constraint in 001_schema.sql
T0 = datetime(2026, 11, 30, 12, 0, 0, tzinfo=UTC)
SCRIPTS = ["001_schema.sql", "002_views.sql"]
DROP_VIEWS = b"DROP VIEW IF EXISTS v_active_alarms, v_latest_scan, v_readings_wide"


# --- static -------------------------------------------------------------------------------------


def _all_sql() -> str:
    return "\n".join(sql for _, sql in schema.schema_scripts())


def test_scripts_are_bundled_in_order() -> None:
    names = [name for name, _ in schema.schema_scripts()]
    assert names == sorted(names)
    assert names[0] == "001_schema.sql"


def test_every_create_is_idempotent() -> None:
    sql = _all_sql()
    creates = re.findall(r"\bCREATE\s+(?:TABLE|INDEX|EXTENSION)\b(?!\s+IF NOT EXISTS)", sql, re.IGNORECASE)
    assert creates == [], "every CREATE must use IF NOT EXISTS"
    views = re.findall(r"\bCREATE\s+(?:OR\s+REPLACE\s+)?VIEW\b", sql, re.IGNORECASE)
    assert views and all("REPLACE" in v.upper() for v in views), "every view must be CREATE OR REPLACE"
    for fn in ("create_hypertable", "add_compression_policy", "add_retention_policy"):
        for call in re.findall(rf"{fn}\([^;]*\)", sql):
            assert "if_not_exists => TRUE" in call, call


def test_contract_constants_match_the_sql_checks() -> None:
    sql = _all_sql()
    for values in (schema.QUALITIES, schema.ALARMS, schema.ALARM_STATES):
        assert "IN (" + ", ".join(f"'{v}'" for v in values) + ")" in sql


def test_every_plc_tag_name_is_storable() -> None:
    for tag in (*(p.tag for p in INPUT_REGISTERS), FAULT_TRIGGER, PLC_HEARTBEAT_COUNT):
        assert TAG_RE.fullmatch(tag), tag


def test_wide_view_has_a_column_per_stored_tag() -> None:
    views = dict(schema.schema_scripts())["002_views.sql"]
    for tag in (*PLANT_TAGS, FAULT_TRIGGER):
        assert f"WHERE tag = '{tag}') AS \"{tag}\"" in views, tag


def test_dsn_from_env() -> None:
    assert schema.dsn_from_env({}) == ""  # libpq PG* fallback
    assert schema.dsn_from_env({"CITADEL_DB_DSN": "postgresql://x"}) == "postgresql://x"


# --- live TimescaleDB ---------------------------------------------------------------------------


@pytest.fixture
def conn() -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    with psycopg.connect(DSN, autocommit=True) as c:
        c.execute(DROP_VIEWS)  # views depend on the hypertables
        for table in (b"sensor_readings", b"alarm_events"):  # one hypertable per DROP
            c.execute(b"DROP TABLE IF EXISTS " + table)
        schema.apply_schema(c)
        yield c


def _scalar(conn: psycopg.Connection[tuple[object, ...]], sql: bytes) -> object:
    row = conn.execute(sql).fetchone()
    assert row is not None
    return row[0]


@needs_db
def test_schema_applies_twice(conn: psycopg.Connection[tuple[object, ...]]) -> None:
    assert schema.apply_schema(conn) == SCRIPTS  # second run: no error, no change
    hypertables = conn.execute(
        b"SELECT hypertable_name, compression_enabled FROM timescaledb_information.hypertables ORDER BY 1"
    ).fetchall()
    assert hypertables == [("alarm_events", False), ("sensor_readings", True)]
    jobs = conn.execute(
        b"SELECT hypertable_name, proc_name FROM timescaledb_information.jobs"
        b" WHERE hypertable_name IS NOT NULL ORDER BY 1, 2"
    ).fetchall()
    assert jobs == [
        ("alarm_events", "policy_retention"),
        ("sensor_readings", "policy_compression"),
        ("sensor_readings", "policy_retention"),
    ]


@needs_db
def test_redelivered_reading_is_ignored(conn: psycopg.Connection[tuple[object, ...]]) -> None:
    insert = (
        b"INSERT INTO sensor_readings (time, tag, value, quality, plc_heartbeat)"
        b" VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING"
    )
    row = (T0, "CORE_TEMP_C", 750.1, "GOOD", 42)
    assert conn.execute(insert, row).rowcount == 1
    assert conn.execute(insert, row).rowcount == 0  # QoS 1 duplicate absorbed by PRIMARY KEY (tag, time)
    assert conn.execute(insert, (T0, "HE_FLOW_KGS", 90.0, "GOOD", 42)).rowcount == 1  # same scan, other tag
    assert _scalar(conn, b"SELECT count(*) FROM sensor_readings") == 2


@needs_db
def test_redelivered_alarm_is_ignored(conn: psycopg.Connection[tuple[object, ...]]) -> None:
    insert = (
        b"INSERT INTO alarm_events (time, alarm, state, tag, value, message)"
        b" VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING"
    )
    row = (T0, "STALE_SCAN", "RAISED", PLC_HEARTBEAT_COUNT, 7.0, "heartbeat unchanged for 3 scans")
    assert conn.execute(insert, row).rowcount == 1
    assert conn.execute(insert, row).rowcount == 0
    assert conn.execute(insert, (T0, "STALE_SCAN", "CLEARED", PLC_HEARTBEAT_COUNT, 8.0, "")).rowcount == 1


@needs_db
@pytest.mark.parametrize(
    ("tag", "quality", "heartbeat"),
    [("core_temp_c", "GOOD", 1), ("CORE_TEMP_C", "BAD", 1), ("CORE_TEMP_C", "GOOD", 40000)],
)
def test_check_constraints_reject_bad_rows(
    conn: psycopg.Connection[tuple[object, ...]], tag: str, quality: str, heartbeat: int
) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            b"INSERT INTO sensor_readings (time, tag, value, quality, plc_heartbeat) VALUES (%s, %s, 1.0, %s, %s)",
            (T0, tag, quality, heartbeat),
        )


@needs_db
def test_reapply_after_chunks_are_compressed(conn: psycopg.Connection[tuple[object, ...]]) -> None:
    """Compression settings can't change once chunks are compressed; the DO-block guard must skip them."""
    conn.execute(
        b"INSERT INTO sensor_readings (time, tag, value, quality, plc_heartbeat)"
        b" VALUES (now() - interval '10 days', 'CORE_TEMP_C', 750.0, 'GOOD', 1)"
    )
    compressed = conn.execute(b"SELECT compress_chunk(c) FROM show_chunks('sensor_readings') c").fetchall()
    assert len(compressed) == 1
    assert schema.apply_schema(conn) == SCRIPTS
    assert _scalar(conn, b"SELECT count(*) FROM sensor_readings") == 1


def _reading(conn: psycopg.Connection[tuple[object, ...]], time: datetime, tag: str, value: float, hb: int) -> None:
    conn.execute(
        b"INSERT INTO sensor_readings (time, tag, value, quality, plc_heartbeat) VALUES (%s, %s, %s, 'GOOD', %s)",
        (time, tag, value, hb),
    )


def _alarm(conn: psycopg.Connection[tuple[object, ...]], time: datetime, alarm: str, state: str) -> None:
    conn.execute(
        b"INSERT INTO alarm_events (time, alarm, state, tag, value, message) VALUES (%s, %s, %s, 'X', NULL, '')",
        (time, alarm, state),
    )


@needs_db
def test_wide_and_latest_views(conn: psycopg.Connection[tuple[object, ...]]) -> None:
    t1 = T0 + timedelta(seconds=1)
    for i, tag in enumerate((*PLANT_TAGS, FAULT_TRIGGER)):
        _reading(conn, T0, tag, float(i), 10)
        _reading(conn, t1, tag, float(i) + 100, 11)
    cur = conn.execute(b'SELECT time, plc_heartbeat, "CORE_TEMP_C", "FAULT_TRIGGER" FROM v_readings_wide ORDER BY time')
    core = (*PLANT_TAGS, FAULT_TRIGGER).index("CORE_TEMP_C")
    fault = len(PLANT_TAGS)
    assert cur.fetchall() == [(T0, 10, float(core), float(fault)), (t1, 11, core + 100.0, fault + 100.0)]
    latest = conn.execute(b"SELECT time, plc_heartbeat, age_s > 0 FROM v_latest_scan").fetchall()
    assert latest == [(t1, 11, True)]


@needs_db
def test_active_alarms_follow_the_last_transition(conn: psycopg.Connection[tuple[object, ...]]) -> None:
    def active() -> list[object]:
        return [r[0] for r in conn.execute(b"SELECT alarm FROM v_active_alarms ORDER BY alarm").fetchall()]

    assert active() == []
    _alarm(conn, T0, "VAULT_FAULT", "RAISED")
    _alarm(conn, T0, "STALE_SCAN", "RAISED")
    assert active() == ["STALE_SCAN", "VAULT_FAULT"]
    _alarm(conn, T0 + timedelta(seconds=5), "STALE_SCAN", "CLEARED")
    assert active() == ["VAULT_FAULT"]
    _alarm(conn, T0 + timedelta(seconds=9), "VAULT_FAULT", "CLEARED")
    assert active() == []
