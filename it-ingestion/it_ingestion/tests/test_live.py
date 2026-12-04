"""Live ingestion tests (need real services, skipped otherwise):

* DB reconnect: CITADEL_TEST_DB_DSN (digest-pinned TimescaleDB).
* End to end: Virtual PLC -> OT gateway -> Mosquitto -> worker -> TimescaleDB, needs both
  CITADEL_TEST_DB_DSN and MQTT_TEST_HOST/MQTT_TEST_PORT (see ot-gateway/ot_gateway/tests/test_live.py).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import uuid
from collections.abc import Iterator
from typing import Any

import aiomqtt
import psycopg
import pytest
from ot_gateway import payload as gw
from ot_gateway.runtime import GatewayConfig
from ot_gateway.runtime import run as run_gateway
from ot_gateway.tests.test_live import TICK_S, live_plant, run_async

from it_ingestion.batching import Batch
from it_ingestion.db import DbSink, Stats
from it_ingestion.parse import TOPICS, parse_telemetry
from it_ingestion.runtime import WorkerConfig, run

DSN = os.environ.get("CITADEL_TEST_DB_DSN", "")
MQTT_HOST = os.environ.get("MQTT_TEST_HOST", "")
MQTT_PORT = int(os.environ.get("MQTT_TEST_PORT", "1883"))
needs_db = pytest.mark.skipif(not DSN, reason="CITADEL_TEST_DB_DSN not set (needs TimescaleDB)")
needs_all = pytest.mark.skipif(not (DSN and MQTT_HOST), reason="needs CITADEL_TEST_DB_DSN and MQTT_TEST_HOST")


@pytest.fixture
def fresh_db() -> Iterator[None]:
    """Empty database; the worker under test must create the schema itself."""
    with psycopg.connect(DSN, autocommit=True) as c:
        c.execute(b"DROP VIEW IF EXISTS v_active_alarms, v_latest_scan, v_readings_wide")
        for table in (b"sensor_readings", b"alarm_events"):  # one hypertable per DROP
            c.execute(b"DROP TABLE IF EXISTS " + table)
    yield


def count(sql: bytes) -> int:
    with psycopg.connect(DSN) as c:
        row = c.execute(sql).fetchone()
        assert row is not None
        return int(str(row[0]))


@needs_db
def test_sink_reconnects_after_losing_the_connection(fresh_db: None) -> None:
    async def main() -> None:
        stats = Stats()
        sink = DbSink(DSN, stats, asyncio.Event())
        assert await sink.start()  # creates the schema
        batch = Batch()
        batch.add(parse_telemetry(gw.encode(_scan(1))))
        assert sink.conn is not None
        await sink.conn.close()  # connection dropped underneath the worker
        await sink.flush(batch, final=False)
        await sink.flush(batch, final=False)  # redelivery
        await sink.close()
        assert (stats.readings_inserted, stats.duplicates, stats.rows_dropped) == (7, 7, 0)

    run_async(main)
    assert count(b"SELECT count(*) FROM sensor_readings") == 7


def _scan(heartbeat: int) -> dict[str, Any]:
    from datetime import UTC, datetime

    from ot_gateway.opcua_source import PLANT_TAGS

    snap = gw.ScanSnapshot(datetime.now(UTC), heartbeat, dict.fromkeys(PLANT_TAGS, 1.0), False)
    return gw.telemetry_message(snap, gw.QUALITY_GOOD)


@needs_all
def test_end_to_end_plc_to_timescaledb_with_fault_and_replay(fresh_db: None) -> None:
    tag = uuid.uuid4().hex[:8]

    async def main() -> None:
        async with live_plant() as plant:
            port = int(plant.opcua.endpoint.split(":")[2].split("/")[0])
            gw_cfg = GatewayConfig(
                plant_host="127.0.0.1",
                opcua_port=port,
                mqtt_host=MQTT_HOST,
                mqtt_port=MQTT_PORT,
                scan_seconds=TICK_S,
                client_id=f"citadel-test-gw-{tag}",
            )
            wk_cfg = WorkerConfig(
                mqtt_host=MQTT_HOST,
                mqtt_port=MQTT_PORT,
                client_id=f"citadel-test-ingest-{tag}",
                dsn=DSN,
                batch_rows=50,
                batch_seconds=0.2,
            )
            captured: list[tuple[str, bytes]] = []
            stats = Stats()
            async with aiomqtt.Client(MQTT_HOST, MQTT_PORT) as tap:
                for topic in TOPICS:
                    await tap.subscribe(topic, qos=1)

                async def collect() -> None:
                    async for msg in tap.messages:
                        assert isinstance(msg.payload, bytes)
                        captured.append((str(msg.topic), msg.payload))

                collector = asyncio.create_task(collect())
                wk_stop, gw_stop = asyncio.Event(), asyncio.Event()
                worker = asyncio.create_task(run(wk_cfg, wk_stop, stats))
                await _until(lambda: count(b"SELECT count(*) FROM pg_tables WHERE tablename='alarm_events'") == 1)
                await asyncio.sleep(0.5)  # worker subscribed
                gateway = asyncio.create_task(run_gateway(gw_cfg, gw_stop))
                try:
                    await _until(lambda: count(b"SELECT count(DISTINCT time) FROM sensor_readings") >= 5)
                    # vault radiation fault: alarm row, FAULT_TRIGGER=1 rows, and the dose rate spike
                    plant.plc.trigger_fault()
                    await _until(lambda: count(b"SELECT count(*) FROM alarm_events WHERE alarm='VAULT_FAULT'") == 1)
                    await _until(
                        lambda: (
                            count(b"SELECT count(*) FROM sensor_readings WHERE tag='VAULT_RAD_USVH' AND value > 10") > 0
                        ),
                        timeout=20,
                    )
                    # a malformed message is counted and skipped, the worker keeps going
                    await tap.publish(gw.TOPIC_TELEMETRY, b"{not json", qos=1)
                    await _until(lambda: stats.malformed == 1)
                finally:
                    gw_stop.set()
                    await gateway
                await asyncio.sleep(1.0)  # last messages through the broker and the batcher
                rows_before = count(b"SELECT count(*) FROM sensor_readings")
                alarms_before = count(b"SELECT count(*) FROM alarm_events")
                inserted = stats.readings_inserted

                # replay everything the tap saw (QoS 1 redelivery / broker replay): no new rows
                for topic, body in list(captured):  # snapshot: the tap also hears the replay
                    await tap.publish(topic, body, qos=1)
                await _until(lambda: stats.duplicates == stats.readings_inserted + stats.alarms_inserted)
                wk_stop.set()
                await worker  # graceful: flushes what is buffered
                collector.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await collector

            assert count(b"SELECT count(*) FROM sensor_readings") == rows_before == inserted
            assert count(b"SELECT count(*) FROM alarm_events") == alarms_before
            assert stats.rows_dropped == 0 and stats.malformed == 2  # the bad message, seen live and replayed

            # every stored scan has exactly 7 rows and matches what the gateway published
            telemetry = [json.loads(b) for t, b in captured if t == gw.TOPIC_TELEMETRY and b.startswith(b'{"')]
            with psycopg.connect(DSN) as c:
                per_scan = c.execute(b"SELECT count(*) FROM sensor_readings GROUP BY time").fetchall()
                assert per_scan and all(n == 7 for (n,) in per_scan)
                last = telemetry[-1]
                rows: dict[object, object] = dict(
                    c.execute(
                        b"SELECT tag, value FROM sensor_readings WHERE plc_heartbeat = %s AND quality = 'GOOD'",
                        (last["plc_heartbeat"],),
                    ).fetchall()
                )
            assert rows == {**last["tags"], "FAULT_TRIGGER": float(last["fault_active"])}
            spike = max(m["tags"]["VAULT_RAD_USVH"] for m in telemetry)
            assert spike > 10, "vault dose rate climbs toward the 25-80 uSv/h fault level"

    run_async(main, timeout=90)


async def _until(predicate: Any, timeout: float = 15.0) -> None:
    async with asyncio.timeout(timeout):
        while not await asyncio.to_thread(predicate):
            await asyncio.sleep(0.1)
