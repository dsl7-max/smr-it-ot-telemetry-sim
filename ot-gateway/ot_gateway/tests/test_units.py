"""Pure gateway logic: payload contract, stale detector, core publish decisions, config."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest

from ot_gateway import payload as pl
from ot_gateway.core import GatewayCore
from ot_gateway.opcua_source import PLANT_TAGS, snapshot_from_values
from ot_gateway.runtime import GatewayConfig
from ot_gateway.stale import StaleDetector
from simulators.virtual_plc.tag_map import FAULT_TRIGGER, PLC_HEARTBEAT_COUNT

T0 = datetime(2026, 11, 30, 12, 0, 0, tzinfo=UTC)
TAGS = {tag: float(i) + 0.5 for i, tag in enumerate(PLANT_TAGS)}


def snap(heartbeat: int, fault: bool = False, dt: float = 0.0) -> pl.ScanSnapshot:
    return pl.ScanSnapshot(T0 + timedelta(seconds=heartbeat + dt), heartbeat, TAGS, fault)


# --- payload ------------------------------------------------------------------------------------


def test_iso_utc() -> None:
    assert pl.iso_utc(T0) == "2026-11-30T12:00:00.000000Z"
    assert pl.iso_utc(T0.astimezone(timezone(timedelta(hours=-5)))) == "2026-11-30T12:00:00.000000Z"
    with pytest.raises(ValueError):
        pl.iso_utc(datetime(2026, 11, 30))  # naive


def test_telemetry_message_matches_the_approved_contract() -> None:
    msg = pl.telemetry_message(snap(42, fault=True), pl.QUALITY_GOOD)
    assert set(msg) == {"schema", "source_ts", "plc_heartbeat", "quality", "tags", "fault_active"}
    assert msg["schema"] == 1 and msg["plc_heartbeat"] == 42 and msg["fault_active"] is True
    assert msg["tags"] == TAGS and list(msg["tags"]) == sorted(TAGS)
    stale = pl.telemetry_message(snap(42), pl.QUALITY_STALE, source_ts=T0)
    assert stale["quality"] == "STALE" and stale["source_ts"] == pl.iso_utc(T0)
    with pytest.raises(ValueError):
        pl.telemetry_message(snap(1), "BAD")


def test_alarm_and_status_messages() -> None:
    msg = pl.alarm_message(T0, pl.ALARM_STALE_SCAN, pl.STATE_RAISED, PLC_HEARTBEAT_COUNT, 7.0, "x")
    assert msg == {
        "schema": 1,
        "time": "2026-11-30T12:00:00.000000Z",
        "alarm": "STALE_SCAN",
        "state": "RAISED",
        "tag": PLC_HEARTBEAT_COUNT,
        "value": 7.0,
        "message": "x",
    }
    with pytest.raises(ValueError):
        pl.alarm_message(T0, "FIRE", pl.STATE_RAISED, "X", None, "")
    with pytest.raises(ValueError):
        pl.alarm_message(T0, pl.ALARM_VAULT_FAULT, "ACK", "X", None, "")
    assert pl.status_message(True) == {"schema": 1, "state": "online"}
    assert pl.status_message(False) == {"schema": 1, "state": "offline"}


def test_encode_is_compact_sorted_json_and_refuses_nan() -> None:
    assert pl.encode({"b": 1, "a": [1.5]}) == b'{"a":[1.5],"b":1}'
    with pytest.raises(ValueError):
        pl.encode({"v": float("nan")})


# --- OPC UA snapshot alignment --------------------------------------------------------------------


def test_snapshot_requires_one_source_timestamp() -> None:
    values: dict[str, Any] = {**TAGS, PLC_HEARTBEAT_COUNT: 9, FAULT_TRIGGER: True}
    good = snapshot_from_values(values, [T0] * 7)
    assert good is not None and good.heartbeat == 9 and good.fault_active and dict(good.tags) == TAGS
    assert snapshot_from_values(values, [T0] * 6 + [T0 + timedelta(seconds=1)]) is None  # torn read
    assert snapshot_from_values(values, [None] * 7) is None


# --- stale detector -------------------------------------------------------------------------------


def test_stale_raises_after_three_scans_once_and_clears_on_change() -> None:
    d = StaleDetector(scan_seconds=1.0)
    assert d.check(100.0) is None  # nothing seen yet: not stale
    assert d.observe(5, 0.0) is None
    assert d.observe(5, 2.0) is None  # same heartbeat is not progress
    assert d.check(2.99) is None
    assert d.check(3.0) == pl.STATE_RAISED
    assert d.stale
    assert d.check(10.0) is None  # raised once
    assert d.observe(6, 11.0) == pl.STATE_CLEARED
    assert not d.stale
    assert d.check(13.9) is None and d.check(14.0) == pl.STATE_RAISED


@pytest.mark.parametrize(("before", "after"), [(32767, 0), (1234, 0)])  # INT16 wrap, PLC restart
def test_wrap_and_restart_count_as_progress(before: int, after: int) -> None:
    d = StaleDetector(scan_seconds=1.0)
    d.observe(before, 0.0)
    d.observe(after, 2.5)
    assert d.check(5.0) is None


def test_stale_detector_rejects_bad_settings() -> None:
    with pytest.raises(ValueError):
        StaleDetector(0)
    with pytest.raises(ValueError):
        StaleDetector(1.0, stale_scans=0)


# --- core publish decisions -----------------------------------------------------------------------


class FakePublisher:
    def __init__(self) -> None:
        self.sent: list[tuple[str, dict[str, Any], int, bool]] = []

    async def publish(self, topic: str, payload: bytes, qos: int, retain: bool) -> None:
        self.sent.append((topic, json.loads(payload), qos, retain))

    def take(self) -> list[tuple[str, dict[str, Any]]]:
        out = [(t, m) for t, m, _, _ in self.sent]
        self.sent.clear()
        return out


class Clock:
    def __init__(self) -> None:
        self.mono = 0.0

    def monotonic(self) -> float:
        return self.mono

    def utcnow(self) -> datetime:
        return T0 + timedelta(hours=1, seconds=self.mono)


def make_core() -> tuple[GatewayCore, FakePublisher, Clock]:
    pub, clock = FakePublisher(), Clock()
    return GatewayCore(pub, 1.0, 3, monotonic=clock.monotonic, utcnow=clock.utcnow), pub, clock


async def _scan_publishes_good_telemetry_at_qos1_and_skips_duplicates() -> None:
    core, pub, _ = make_core()
    assert await core.on_scan(snap(1))
    assert pub.sent[0][0] == pl.TOPIC_TELEMETRY and pub.sent[0][2:] == (1, False)
    assert [m["quality"] for _, m in pub.take()] == ["GOOD"]
    assert not await core.on_scan(snap(1))  # same heartbeat + timestamp: spurious notification
    assert pub.take() == []
    assert core.scans_published == 1


async def _fault_edges_raise_and_clear_vault_fault() -> None:
    core, pub, _ = make_core()
    await core.on_scan(snap(1))
    await core.on_scan(snap(2, fault=True))
    await core.on_scan(snap(3, fault=True))
    await core.on_scan(snap(4, fault=False))
    alarms = [m for t, m in pub.take() if t == pl.TOPIC_ALARMS]
    assert [(a["alarm"], a["state"], a["value"]) for a in alarms] == [
        ("VAULT_FAULT", "RAISED", 1.0),
        ("VAULT_FAULT", "CLEARED", 0.0),
    ]
    assert alarms[0]["time"] == pl.iso_utc(snap(2).source_ts)  # stamped with PLC scan time


async def _gateway_start_during_active_fault_raises_it() -> None:
    core, pub, _ = make_core()
    await core.on_scan(snap(1, fault=True))
    assert [m["state"] for t, m in pub.take() if t == pl.TOPIC_ALARMS] == ["RAISED"]


async def _stale_raise_hold_last_value_then_clear() -> None:
    core, pub, clock = make_core()
    await core.on_scan(snap(7))
    pub.take()
    for t in (1.0, 2.0):
        clock.mono = t
        await core.on_tick()
    assert pub.take() == []  # under 3 scans: nothing
    clock.mono = 3.0
    await core.on_tick()
    raised = pub.take()
    assert [(t, m.get("alarm"), m.get("state"), m.get("quality")) for t, m in raised] == [
        (pl.TOPIC_ALARMS, "STALE_SCAN", "RAISED", None),
        (pl.TOPIC_TELEMETRY, None, None, "STALE"),
    ]
    assert raised[0][1]["value"] == 7 and raised[0][1]["tag"] == PLC_HEARTBEAT_COUNT
    assert raised[1][1]["source_ts"] == pl.iso_utc(clock.utcnow())  # gateway time, not the frozen scan time
    clock.mono = 4.0
    await core.on_tick()
    assert [(t, m["quality"]) for t, m in pub.take()] == [(pl.TOPIC_TELEMETRY, "STALE")]  # one per tick
    clock.mono = 4.5
    await core.on_scan(snap(8))
    resumed = pub.take()
    assert [(m.get("alarm"), m.get("state"), m.get("quality")) for _, m in resumed] == [
        ("STALE_SCAN", "CLEARED", None),
        (None, None, "GOOD"),
    ]


# --- config ---------------------------------------------------------------------------------------


def test_config_from_env() -> None:
    assert GatewayConfig.from_env({}) == GatewayConfig()
    cfg = GatewayConfig.from_env({"PLANT_HOST": "10.10.0.10", "MQTT_PORT": "11883", "SCAN_SECONDS": "0.5"})
    assert (cfg.plant_host, cfg.mqtt_port, cfg.scan_seconds) == ("10.10.0.10", 11883, 0.5)


@pytest.mark.parametrize(
    "env", [{"MQTT_PORT": "0"}, {"PLC_OPCUA_PORT": "70000"}, {"SCAN_SECONDS": "0"}, {"STALE_SCANS": "0"}]
)
def test_config_rejects_bad_values(env: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        GatewayConfig.from_env(env)


# --- sync wrappers (no pytest-asyncio dependency) -------------------------------------------------


def test_scan_publishes_good_telemetry_at_qos1_and_skips_duplicates() -> None:
    asyncio.run(_scan_publishes_good_telemetry_at_qos1_and_skips_duplicates())


def test_fault_edges_raise_and_clear_vault_fault() -> None:
    asyncio.run(_fault_edges_raise_and_clear_vault_fault())


def test_gateway_start_during_active_fault_raises_it() -> None:
    asyncio.run(_gateway_start_during_active_fault_raises_it())


def test_stale_raise_hold_last_value_then_clear() -> None:
    asyncio.run(_stale_raise_hold_last_value_then_clear())
