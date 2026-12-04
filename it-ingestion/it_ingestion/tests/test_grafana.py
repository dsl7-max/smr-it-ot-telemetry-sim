"""US-401: the provisioned Grafana dashboard only queries what the schema provides.

Static checks always; with CITADEL_TEST_DB_DSN every panel query runs against the real schema.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import psycopg
import pytest
from ot_gateway.opcua_source import PLANT_TAGS

from it_ingestion import schema
from simulators.virtual_plc.tag_map import FAULT_TRIGGER

GRAFANA = Path(__file__).resolve().parents[3] / "deploy" / "grafana"
DASHBOARD = GRAFANA / "dashboards" / "citadel-overview.json"
DATASOURCE = GRAFANA / "provisioning" / "datasources" / "timescaledb.yml"
DSN = os.environ.get("CITADEL_TEST_DB_DSN", "")
KNOWN_TAGS = {*PLANT_TAGS, FAULT_TRIGGER}


def _panels() -> list[dict[str, Any]]:
    dash = json.loads(DASHBOARD.read_text(encoding="utf-8"))
    return [p for p in dash["panels"] if p["type"] != "row"]


def _queries() -> list[tuple[str, str]]:
    return [(p["title"], t["rawSql"]) for p in _panels() for t in p["targets"]]


def test_every_panel_uses_the_provisioned_datasource() -> None:
    uid = re.search(r"uid:\s*(\S+)", DATASOURCE.read_text(encoding="utf-8"))
    assert uid is not None
    for panel in _panels():
        assert panel["datasource"]["uid"] == uid.group(1), panel["title"]
        assert all(t["datasource"]["uid"] == uid.group(1) for t in panel["targets"]), panel["title"]


def test_datasource_password_is_not_committed() -> None:
    assert "password: ${POSTGRES_PASSWORD}" in DATASOURCE.read_text(encoding="utf-8")


def test_queries_only_name_real_tags() -> None:
    for title, sql in _queries():
        quoted = set(re.findall(r"'([A-Z][A-Z0-9_]+)'", sql)) | set(re.findall(r'"([A-Z][A-Z0-9_]+)"', sql))
        assert quoted <= KNOWN_TAGS | set(schema.ALARMS) | set(schema.ALARM_STATES), (title, quoted)


def test_panel_ids_are_unique() -> None:
    dash = json.loads(DASHBOARD.read_text(encoding="utf-8"))
    ids = [p["id"] for p in dash["panels"]]
    assert len(ids) == len(set(ids))


@pytest.mark.skipif(not DSN, reason="CITADEL_TEST_DB_DSN not set (needs TimescaleDB)")
def test_every_panel_query_runs_against_the_schema() -> None:
    with psycopg.connect(DSN, autocommit=True) as conn:
        schema.apply_schema(conn)
        for title, sql in _queries():
            concrete = sql.replace("$__timeFilter(time)", "time > now() - interval '5 minutes'")
            assert "$" not in concrete, title
            conn.execute(concrete.encode("utf-8")).fetchall()
