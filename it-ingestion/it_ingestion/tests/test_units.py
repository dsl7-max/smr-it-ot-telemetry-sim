"""Unit tests for the ingestion worker: contract validation, row mapping, batching, config (no broker, no DB)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from typing import Any

import pytest
from ot_gateway import payload as gw
from ot_gateway.opcua_source import PLANT_TAGS

from it_ingestion import parse as p
from it_ingestion.batching import Batch, Item, writer_loop
from it_ingestion.db import Stats
from it_ingestion.runtime import WorkerConfig, handle_message

T0 = datetime(2026, 11, 30, 12, 0, 0, 123456, tzinfo=UTC)


def scan(heartbeat: int = 1234, fault: bool = False) -> dict[str, Any]:
    snap = gw.ScanSnapshot(T0, heartbeat, {t: float(i) + 0.5 for i, t in enumerate(PLANT_TAGS)}, fault)
    return gw.telemetry_message(snap, gw.QUALITY_GOOD)


def raw(msg: dict[str, Any]) -> bytes:
    return json.dumps(msg).encode()


def test_topics_match_the_gateway_contract() -> None:
    assert (p.TOPIC_TELEMETRY, p.TOPIC_ALARMS) == (gw.TOPIC_TELEMETRY, gw.TOPIC_ALARMS)
    assert p.SCHEMA_VERSION == gw.SCHEMA_VERSION


def test_gateway_telemetry_maps_to_seven_rows_per_scan() -> None:
    rows = p.parse_telemetry(gw.encode(scan(fault=True)))
    assert len(rows) == len(PLANT_TAGS) + 1 == 7
    assert {r.time for r in rows} == {T0} and {r.plc_heartbeat for r in rows} == {1234}
    assert {r.tag: r.value for r in rows} == {
        **{t: float(i) + 0.5 for i, t in enumerate(PLANT_TAGS)},
        "FAULT_TRIGGER": 1.0,
    }
    assert all(r.quality == "GOOD" for r in rows)
    assert p.parse_telemetry(gw.encode(scan(fault=False)))[-1].value == 0.0


def test_gateway_alarms_parse() -> None:
    for value in (1234, None):
        msg = gw.alarm_message(T0, gw.ALARM_STALE_SCAN, gw.STATE_RAISED, "PLC_HEARTBEAT_COUNT", value, "stale")
        alarm = p.parse_alarm(gw.encode(msg))
        assert alarm == p.Alarm(T0, "STALE_SCAN", "RAISED", "PLC_HEARTBEAT_COUNT", value, "stale")


def mutate(base: dict[str, Any], **changes: Any) -> bytes:
    out = dict(base)
    for k, v in changes.items():
        if v is ...:
            out.pop(k)
        else:
            out[k] = v
    return raw(out)


BAD_TELEMETRY = [
    b"\xff\xfe",
    b"not json",
    b"[1, 2]",
    b'{"schema": 1, "source_ts": "2026-11-30T12:00:00Z", "quality": "GOOD", "plc_heartbeat": 1,'
    b' "fault_active": false, "tags": {"CORE_TEMP_C": NaN}}',
    mutate(scan(), schema=2),
    mutate(scan(), schema=True),
    mutate(scan(), source_ts=...),
    mutate(scan(), source_ts="yesterday"),
    mutate(scan(), source_ts="2026-11-30T12:00:00"),  # naive
    mutate(scan(), quality="BAD"),
    mutate(scan(), plc_heartbeat=40000),
    mutate(scan(), plc_heartbeat=-1),
    mutate(scan(), plc_heartbeat=1.5),
    mutate(scan(), plc_heartbeat=True),
    mutate(scan(), fault_active=1),
    mutate(scan(), tags={}),
    mutate(scan(), tags=[1]),
    mutate(scan(), tags={"core_temp_c": 1.0}),
    mutate(scan(), tags={"CORE_TEMP_C": "hot"}),
    mutate(scan(), tags={"CORE_TEMP_C": True}),
    mutate(scan(), tags={"CORE_TEMP_C": 1e400}),  # json -> inf
    mutate(scan(), tags={"FAULT_TRIGGER": 1.0}),
]


@pytest.mark.parametrize("payload", BAD_TELEMETRY)
def test_malformed_telemetry_is_rejected(payload: bytes) -> None:
    with pytest.raises(p.MalformedMessage):
        p.parse_telemetry(payload)


def alarm() -> dict[str, Any]:
    return gw.alarm_message(T0, gw.ALARM_VAULT_FAULT, gw.STATE_RAISED, "FAULT_TRIGGER", 42.0, "fault")


@pytest.mark.parametrize(
    "payload",
    [
        mutate(alarm(), alarm="FIRE"),
        mutate(alarm(), state="ACK"),
        mutate(alarm(), tag="bad tag"),
        mutate(alarm(), value=...),
        mutate(alarm(), value="x"),
        mutate(alarm(), message=3),
        mutate(alarm(), time=...),
    ],
)
def test_malformed_alarm_is_rejected(payload: bytes) -> None:
    with pytest.raises(p.MalformedMessage):
        p.parse_alarm(payload)


def test_handle_message_counts_and_never_raises() -> None:
    stats = Stats()
    assert handle_message(p.TOPIC_TELEMETRY, b"garbage", stats) is None
    assert handle_message("citadel/other", gw.encode(scan()), stats) is None
    assert handle_message(p.TOPIC_TELEMETRY, bytearray(b"{}"), stats) is None
    assert isinstance(handle_message(p.TOPIC_ALARMS, gw.encode(alarm()), stats), p.Alarm)
    assert (stats.received, stats.malformed) == (4, 3)


def test_config_from_env() -> None:
    assert WorkerConfig.from_env({}) == WorkerConfig()
    cfg = WorkerConfig.from_env(
        {
            "MQTT_HOST": "broker",
            "MQTT_PORT": "1884",
            "CITADEL_DB_DSN": "dbname=x",
            "BATCH_ROWS": "7",
            "BATCH_SECONDS": "0.5",
        }
    )
    assert (cfg.mqtt_host, cfg.mqtt_port, cfg.dsn, cfg.batch_rows, cfg.batch_seconds) == (
        "broker",
        1884,
        "dbname=x",
        7,
        0.5,
    )
    for bad in ({"MQTT_PORT": "0"}, {"BATCH_ROWS": "0"}, {"BATCH_SECONDS": "0"}):
        with pytest.raises(ValueError):
            WorkerConfig.from_env(bad)


class Sink:
    def __init__(self) -> None:
        self.flushes: list[tuple[int, int, bool]] = []

    async def flush(self, batch: Batch, final: bool) -> None:
        self.flushes.append((len(batch.readings), len(batch.alarms), final))


def readings() -> Item:
    return p.parse_telemetry(gw.encode(scan()))


def test_writer_flushes_by_size_time_and_on_shutdown() -> None:
    async def main() -> None:
        sink = Sink()
        q: asyncio.Queue[Item] = asyncio.Queue()
        task = asyncio.create_task(writer_loop(q, sink.flush, batch_rows=14, batch_seconds=0.2))
        # size: two scans = 14 rows -> immediate flush
        await q.put(readings())
        await q.put(readings())
        await asyncio.sleep(0.05)
        assert sink.flushes == [(14, 0, False)]
        # time: one scan + one alarm sit until batch_seconds elapse
        await q.put(readings())
        await q.put(p.parse_alarm(gw.encode(alarm())))
        await asyncio.sleep(0.05)
        assert len(sink.flushes) == 1
        await asyncio.sleep(0.3)
        assert sink.flushes[-1] == (7, 1, False)
        # shutdown: buffered rows flushed with final=True, then the loop ends
        await q.put(readings())
        await q.put(None)
        await asyncio.wait_for(task, 1)
        assert sink.flushes[-1] == (7, 0, True)
        assert len(sink.flushes) == 3

    asyncio.run(main())


def test_writer_shutdown_with_empty_buffer_does_not_flush() -> None:
    async def main() -> None:
        sink = Sink()
        q: asyncio.Queue[Item] = asyncio.Queue()
        await q.put(None)
        await asyncio.wait_for(writer_loop(q, sink.flush, 100, 1.0), 1)
        assert sink.flushes == []

    asyncio.run(main())
