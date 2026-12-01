"""Live gateway tests against an in-process Virtual PLC (real scan loop + OPC UA server).

* PLC -> gateway (fake publisher): always runs.
* PLC -> gateway -> Mosquitto -> subscriber: runs when MQTT_TEST_HOST is set, e.g.
      docker run -d --rm --name citadel-test-mqtt -p 51883:1883 <eclipse-mosquitto image> \\
          mosquitto -c /mosquitto-no-auth.conf
      MQTT_TEST_HOST=127.0.0.1 MQTT_TEST_PORT=51883 pytest ot-gateway
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import random
import sys
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import aiomqtt
import pytest
from asyncua import Client

from ot_gateway import payload as pl
from ot_gateway.core import GatewayCore
from ot_gateway.opcua_source import PLANT_TAGS
from ot_gateway.runtime import GatewayConfig, pump, run, tick_loop
from simulators.citadel_reactor import CitadelReactor
from simulators.virtual_plc.opcua_server import OpcUaPlcServer
from simulators.virtual_plc.plc import VirtualPlc
from simulators.virtual_plc.runtime import scan_loop

TICK_S = 0.1
MQTT_HOST = os.environ.get("MQTT_TEST_HOST", "")
MQTT_PORT = int(os.environ.get("MQTT_TEST_PORT", "1883"))
needs_broker = pytest.mark.skipif(not MQTT_HOST, reason="MQTT_TEST_HOST not set (needs a Mosquitto broker)")


def run_async(main: Callable[[], Awaitable[None]], timeout: float = 60) -> None:
    # aiomqtt (paho) needs a selector loop on Windows; asyncua is fine with either.
    factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    asyncio.run(asyncio.wait_for(main(), timeout), loop_factory=factory)


@dataclass
class Plant:
    plc: VirtualPlc
    opcua: OpcUaPlcServer
    _stop: asyncio.Event
    _task: asyncio.Task[None] | None = None

    def start_scanning(self) -> None:
        self._stop = asyncio.Event()
        self._task = asyncio.create_task(scan_loop(self.plc, TICK_S, self._stop, on_scan=[self.opcua.publish]))

    async def freeze(self) -> None:
        """Stop the PLC scan loop while the OPC UA server stays up (a hung PLC CPU)."""
        self._stop.set()
        if self._task is not None:
            await self._task


@asynccontextmanager
async def live_plant(seed: int = 3) -> AsyncIterator[Plant]:
    plc = VirtualPlc(CitadelReactor(rng=random.Random(seed)))
    opcua = OpcUaPlcServer(plc, "127.0.0.1", 0)
    await opcua.start()
    plant = Plant(plc, opcua, asyncio.Event())
    plant.start_scanning()
    try:
        await asyncio.sleep(3 * TICK_S)
        yield plant
    finally:
        await plant.freeze()
        await opcua.stop()


class Recorder:
    def __init__(self) -> None:
        self.messages: list[tuple[str, dict[str, Any]]] = []

    async def publish(self, topic: str, payload: bytes, qos: int, retain: bool) -> None:
        assert qos == 1
        self.messages.append((topic, json.loads(payload)))

    def on(self, topic: str) -> list[dict[str, Any]]:
        return [m for t, m in self.messages if t == topic]

    async def until(self, predicate: Callable[[], bool], timeout: float = 10.0) -> None:
        async with asyncio.timeout(timeout):
            while not predicate():
                await asyncio.sleep(0.02)


def test_gateway_publishes_scans_faults_and_stale_alarms() -> None:
    async def main() -> None:
        async with live_plant() as plant:
            rec = Recorder()
            core = GatewayCore(rec, TICK_S, stale_scans=3)
            stop = asyncio.Event()
            async with Client(plant.opcua.endpoint, timeout=5) as opc:
                tasks = [
                    asyncio.create_task(pump(opc, core, stop)),
                    asyncio.create_task(tick_loop(core, TICK_S, stop)),
                ]
                try:
                    # 1) one GOOD message per scan, values exactly the PLC's latched image for that scan
                    await rec.until(lambda: len(rec.on(pl.TOPIC_TELEMETRY)) >= 5)
                    telemetry = rec.on(pl.TOPIC_TELEMETRY)
                    beats = [m["plc_heartbeat"] for m in telemetry]
                    assert beats == sorted(set(beats)), "every scan once, in order"
                    assert all(m["quality"] == "GOOD" and set(m["tags"]) == set(PLANT_TAGS) for m in telemetry)
                    image = plant.plc.image
                    await rec.until(lambda: rec.on(pl.TOPIC_TELEMETRY)[-1]["plc_heartbeat"] >= image.heartbeat)
                    same = [m for m in rec.on(pl.TOPIC_TELEMETRY) if m["plc_heartbeat"] == image.heartbeat]
                    assert same and same[0]["tags"] == {t: image.values[t] for t in PLANT_TAGS}

                    # 2) a fault edge in the PLC becomes a VAULT_FAULT alarm
                    plant.plc.trigger_fault()
                    await rec.until(lambda: any(a["alarm"] == "VAULT_FAULT" for a in rec.on(pl.TOPIC_ALARMS)))
                    assert rec.on(pl.TOPIC_ALARMS)[-1]["state"] == "RAISED"

                    # 3) frozen PLC scan loop (server still up) -> STALE_SCAN raised + STALE telemetry
                    await plant.freeze()
                    await rec.until(lambda: any(a["alarm"] == "STALE_SCAN" for a in rec.on(pl.TOPIC_ALARMS)))
                    await rec.until(lambda: rec.on(pl.TOPIC_TELEMETRY)[-1]["quality"] == "STALE")

                    # 4) scans resume -> STALE_SCAN cleared, GOOD again
                    plant.start_scanning()
                    await rec.until(
                        lambda: any(
                            a["alarm"] == "STALE_SCAN" and a["state"] == "CLEARED" for a in rec.on(pl.TOPIC_ALARMS)
                        )
                    )
                    await rec.until(lambda: rec.on(pl.TOPIC_TELEMETRY)[-1]["quality"] == "GOOD")
                    stale = [(a["alarm"], a["state"]) for a in rec.on(pl.TOPIC_ALARMS) if a["alarm"] == "STALE_SCAN"]
                    assert stale == [("STALE_SCAN", "RAISED"), ("STALE_SCAN", "CLEARED")]
                finally:
                    stop.set()
                    await asyncio.gather(*tasks)

    run_async(main)


@needs_broker
def test_end_to_end_through_mosquitto() -> None:
    """Full runtime (MQTT session + OPC UA session) -> real broker -> independent subscriber."""

    async def main() -> None:
        async with live_plant() as plant:
            port = int(plant.opcua.endpoint.split(":")[2].split("/")[0])
            cfg = GatewayConfig(
                plant_host="127.0.0.1",
                opcua_port=port,
                mqtt_host=MQTT_HOST,
                mqtt_port=MQTT_PORT,
                scan_seconds=TICK_S,
                client_id=f"citadel-test-{uuid.uuid4().hex[:8]}",
            )
            received: list[tuple[str, dict[str, Any], bool]] = []
            async with aiomqtt.Client(MQTT_HOST, MQTT_PORT) as sub:
                await sub.subscribe("citadel/#", qos=1)

                async def collect() -> None:
                    async for msg in sub.messages:
                        assert isinstance(msg.payload, bytes)
                        received.append((str(msg.topic), json.loads(msg.payload), msg.retain))

                collector = asyncio.create_task(collect())
                stop = asyncio.Event()
                gateway = asyncio.create_task(run(cfg, stop))

                def count(topic: str) -> int:
                    return sum(1 for t, _, _ in received if t == topic)

                try:
                    async with asyncio.timeout(15):
                        while count(pl.TOPIC_TELEMETRY) < 5:
                            await asyncio.sleep(0.05)
                    plant.plc.trigger_fault()
                    async with asyncio.timeout(10):
                        while count(pl.TOPIC_ALARMS) < 1:
                            await asyncio.sleep(0.05)
                finally:
                    stop.set()
                    await gateway
                async with asyncio.timeout(5):  # clean shutdown publishes "offline"
                    while not any(t == pl.TOPIC_STATUS and m["state"] == "offline" for t, m, _ in received):
                        await asyncio.sleep(0.05)
                collector.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await collector

            statuses = [m["state"] for t, m, _ in received if t == pl.TOPIC_STATUS]
            assert "online" in statuses and statuses[-1] == "offline"
            telemetry = [m for t, m, _ in received if t == pl.TOPIC_TELEMETRY]
            assert all(m["schema"] == 1 and m["quality"] == "GOOD" for m in telemetry)
            alarm = next(m for t, m, _ in received if t == pl.TOPIC_ALARMS)
            assert (alarm["alarm"], alarm["state"]) == ("VAULT_FAULT", "RAISED")

            # status is retained: a late subscriber still learns the gateway's last state
            async with aiomqtt.Client(MQTT_HOST, MQTT_PORT) as late:
                await late.subscribe(pl.TOPIC_STATUS, qos=1)
                async with asyncio.timeout(5):
                    msg = await anext(aiter(late.messages))
                assert msg.retain
                assert isinstance(msg.payload, bytes)
                assert json.loads(msg.payload) == {"schema": 1, "state": "offline"}

    run_async(main)
