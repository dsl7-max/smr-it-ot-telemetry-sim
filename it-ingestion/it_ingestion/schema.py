"""Apply the Citadel TimescaleDB schema (US-302): ``python -m it_ingestion.schema``.

Every script under ``sql/`` is idempotent and applied in file-name order inside one transaction,
so a deploy (or each ingestion-worker start) can run this unconditionally.

Connection: ``CITADEL_DB_DSN`` if set, otherwise the standard libpq variables
(``PGHOST``, ``PGPORT``, ``PGUSER``, ``PGPASSWORD``, ``PGDATABASE``).
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from importlib import resources

import psycopg

SQL_PACKAGE = "it_ingestion.sql"

# Contract shared with the OT gateway payload (PM Decisions 1-3).
SENSOR_READINGS = "sensor_readings"
ALARM_EVENTS = "alarm_events"
QUALITIES = ("GOOD", "STALE")
ALARMS = ("STALE_SCAN", "VAULT_FAULT")
ALARM_STATES = ("RAISED", "CLEARED")


def schema_scripts() -> list[tuple[str, str]]:
    """(file name, SQL text) for every bundled script, in apply order."""
    files = sorted(
        (f for f in resources.files(SQL_PACKAGE).iterdir() if f.name.endswith(".sql")),
        key=lambda f: f.name,
    )
    return [(f.name, f.read_text(encoding="utf-8")) for f in files]


def dsn_from_env(env: Mapping[str, str]) -> str:
    """Explicit DSN, or "" so libpq falls back to the PG* environment variables."""
    return env.get("CITADEL_DB_DSN", "")


def apply_schema(conn: psycopg.Connection[tuple[object, ...]]) -> list[str]:
    """Apply all scripts in one transaction; returns the applied file names."""
    applied: list[str] = []
    with conn.transaction():
        for name, sql in schema_scripts():
            conn.execute(sql.encode("utf-8"))
            applied.append(name)
    return applied


def main() -> int:
    with psycopg.connect(dsn_from_env(os.environ), autocommit=True) as conn:
        applied = apply_schema(conn)
    print(f"schema applied: {', '.join(applied)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
