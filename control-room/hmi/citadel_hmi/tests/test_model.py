"""Pure HMI state: comms supervision, alarms, shielding factor, JSON view, setpoint parsing."""

from __future__ import annotations

import json
from typing import Any

import pytest

from citadel_hmi import model as m
from simulators.citadel_reactor import CONTROL_ROOM_RAD_USVH, CORE_TEMP_C, VAULT_RAD_USVH
from simulators.virtual_plc.tag_map import (
    FAULT_TRIGGER,
    OPCUA_VARIABLES,
    PLC_HEARTBEAT_COUNT,
    POWER_SETPOINT_PCT,
)

ENDPOINT = "opc.tcp://plc:4840/citadel/plant"


def scan(heartbeat: int = 1, fault: bool = False, vault: float = 1.5, room: float = 0.2) -> dict[str, Any]:
    values: dict[str, Any] = {v.tag: 1.0 for v in OPCUA_VARIABLES}
    values.update(
        {
            PLC_HEARTBEAT_COUNT: heartbeat,
            FAULT_TRIGGER: fault,
            VAULT_RAD_USVH: vault,
            CONTROL_ROOM_RAD_USVH: room,
            POWER_SETPOINT_PCT: 100.0,
        }
    )
    return values


def test_read_tags_are_every_opcua_variable() -> None:
    assert set(m.READ_TAGS) == {v.tag for v in OPCUA_VARIABLES}


def test_display_tags_are_all_bound() -> None:
    assert set(m.GAUGE_TAGS) | set(m.SHIELDING_TAGS) <= set(m.READ_TAGS)


def test_new_store_is_not_comms_ok() -> None:
    assert not m.comms_ok(m.HmiStore(), now=0.0)


def test_comms_ok_while_heartbeat_moves() -> None:
    store = m.HmiStore()
    store.apply_scan(scan(heartbeat=1), now=10.0)
    store.apply_scan(scan(heartbeat=2), now=11.0)
    assert m.comms_ok(store, now=13.9)


def test_stalled_heartbeat_fails_comms_after_window() -> None:
    store = m.HmiStore()
    store.apply_scan(scan(heartbeat=7), now=10.0)
    store.apply_scan(scan(heartbeat=7), now=12.0)  # connected, but the PLC CPU stopped scanning
    assert m.comms_ok(store, now=13.0)
    assert not m.comms_ok(store, now=13.1)
    assert [a.code for a in m.active_alarms(store, now=13.1)] == [m.ALARM_COMMS_LOST]


def test_disconnect_keeps_values_but_raises_comms_alarm() -> None:
    store = m.HmiStore()
    store.apply_scan(scan(), now=1.0)
    store.mark_disconnected("ConnectionError: gone")
    assert store.values[VAULT_RAD_USVH] == 1.5
    alarms = m.active_alarms(store, now=1.0)
    assert alarms[0].code == m.ALARM_COMMS_LOST
    assert "ConnectionError" in alarms[0].text


def test_reconnect_clears_error() -> None:
    store = m.HmiStore()
    store.mark_disconnected("boom")
    store.apply_scan(scan(), now=1.0)
    assert store.connected
    assert store.last_error == ""


def test_vault_fault_alarm_carries_dose_rate() -> None:
    store = m.HmiStore()
    store.apply_scan(scan(fault=True, vault=42.34), now=1.0)
    alarms = m.active_alarms(store, now=1.0)
    assert [a.code for a in alarms] == [m.ALARM_VAULT_FAULT]
    assert alarms[0].severity == "HIGH"
    assert "42.3 uSv/h" in alarms[0].text


def test_no_alarms_in_normal_operation() -> None:
    store = m.HmiStore()
    store.apply_scan(scan(), now=1.0)
    assert m.active_alarms(store, now=1.5) == []


@pytest.mark.parametrize(
    ("vault", "room", "expected"),
    [(1.5, 0.2, 7.5), (40.0, 0.2, 200.0), (1.0, 0.0, None), (float("nan"), 0.2, None)],
)
def test_shielding_factor(vault: float, room: float, expected: float | None) -> None:
    factor = m.shielding_factor(vault, room)
    assert factor == (None if expected is None else pytest.approx(expected))


def test_view_is_json_and_complete() -> None:
    store = m.HmiStore()
    store.apply_scan(scan(heartbeat=5, fault=True, vault=30.0, room=0.2), now=100.0)
    view = m.build_view(store, now=100.5, endpoint=ENDPOINT)
    json.dumps(view)  # must serialise as-is
    assert view["endpoint"] == ENDPOINT
    assert view["connected"] and view["comms_ok"] and view["fault_active"]
    assert view["heartbeat"] == 5
    assert view["heartbeat_age_s"] == 0.5
    assert view["setpoint_pct"] == 100.0
    assert view["setpoint_range"] == [0.0, 100.0]
    assert list(view["gauges"]) == list(m.GAUGE_TAGS)
    assert view["gauges"][CORE_TEMP_C] == {"value": 1.0, "unit": "°C", "low": 0.0, "high": 1500.0}
    assert view["shielding"][VAULT_RAD_USVH]["value"] == 30.0
    assert view["shielding_factor"] == 150.0
    assert [a["code"] for a in view["alarms"]] == [m.ALARM_VAULT_FAULT]


def test_view_before_first_scan_has_no_values() -> None:
    view = m.build_view(m.HmiStore(), now=0.0, endpoint=ENDPOINT)
    assert not view["connected"]
    assert view["heartbeat"] is None and view["setpoint_pct"] is None and view["shielding_factor"] is None
    assert all(g["value"] is None for g in view["gauges"].values())
    assert [a["code"] for a in view["alarms"]] == [m.ALARM_COMMS_LOST]


@pytest.mark.parametrize(
    ("body", "expected"), [(b'{"pct": 50}', 50.0), (b'{"pct": 12.5}', 12.5), (b'{"pct": 120}', 120.0)]
)
def test_parse_setpoint_accepts_numbers_and_leaves_range_to_the_plc(body: bytes, expected: float) -> None:
    assert m.parse_setpoint(body) == expected


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"50",
        b"not json",
        b'{"pct": "50"}',
        b'{"pct": true}',
        b'{"pct": null}',
        b'{"pct": NaN}',
        b'{"pct": Infinity}',
        b'{"pct": 1e400}',
        b'{"pct": ' + b"9" * 400 + b"}",
        b'{"pct": 50, "extra": 1}',
        b"\xff\xfe",
    ],
)
def test_parse_setpoint_rejects_bad_bodies(body: bytes) -> None:
    with pytest.raises(ValueError):
        m.parse_setpoint(body)
