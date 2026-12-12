"""Loopback: real Virtual PLC (scan loop + OPC UA server) <-> HMI poll loop <-> HMI web server.

Proves the L2 <-> L1 contract end to end over real sockets: reads, the setpoint write (accepted and
BadOutOfRange), the TriggerFault / ClearFault method calls, comms-lost on PLC loss, and reconnect.
"""

from __future__ import annotations

import asyncio
import json
import random
import time
import urllib.error
import urllib.request
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from citadel_hmi.__main__ import HmiConfig, run
from citadel_hmi.app import HmiApp
from citadel_hmi.http_server import start_http
from citadel_hmi.model import ALARM_COMMS_LOST, ALARM_VAULT_FAULT, HmiStore
from citadel_hmi.plc_link import PlcSession, endpoint, poll_loop
from simulators.citadel_reactor import CitadelReactor
from simulators.virtual_plc.opcua_server import OpcUaPlcServer
from simulators.virtual_plc.plc import VirtualPlc
from simulators.virtual_plc.runtime import scan_loop

TICK_S = 0.1
POLL_S = 0.1


@dataclass
class Rig:
    plc: VirtualPlc
    opcua: OpcUaPlcServer
    http_port: int
    poll_task: asyncio.Task[None]

    async def get(self, path: str) -> dict[str, Any]:
        return await asyncio.to_thread(_http, self.http_port, "GET", path, None)

    async def post(self, path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        reply = await asyncio.to_thread(_http, self.http_port, "POST", path, payload)
        return int(reply["_status"]), reply

    async def wait_state(self, predicate: Callable[[dict[str, Any]], bool], timeout: float = 5.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        state = await self.get("/api/state")
        while not predicate(state):
            assert time.monotonic() < deadline, f"state never matched: {state}"
            await asyncio.sleep(POLL_S)
            state = await self.get("/api/state")
        return state


def _http(port: int, method: str, path: str, payload: dict[str, Any] | None) -> dict[str, Any]:
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            body: dict[str, Any] = json.loads(resp.read())
            status = resp.status
    except urllib.error.HTTPError as exc:
        body = json.loads(exc.read())
        status = exc.code
    return {**body, "_status": status}


@asynccontextmanager
async def rig(seed: int = 5) -> AsyncIterator[Rig]:
    plc = VirtualPlc(CitadelReactor(rng=random.Random(seed)))
    opcua = OpcUaPlcServer(plc, "127.0.0.1", 0)
    await opcua.start()
    scan_stop = asyncio.Event()
    scanner = asyncio.create_task(scan_loop(plc, TICK_S, scan_stop, on_scan=[opcua.publish]))
    store, session, stop = HmiStore(), PlcSession(), asyncio.Event()
    url = endpoint("127.0.0.1", opcua.port)
    server = await start_http(HmiApp(store, session, url, time.monotonic, 1.0), "127.0.0.1", 0)
    poller = asyncio.create_task(poll_loop(url, store, session, stop, POLL_S, 2.0))
    r = Rig(plc, opcua, int(server.sockets[0].getsockname()[1]), poller)
    try:
        await r.wait_state(lambda s: s["comms_ok"])
        yield r
    finally:
        stop.set()
        await poller
        server.close()
        await server.wait_closed()
        scan_stop.set()
        await scanner
        await opcua.stop()


def run_async(main: Callable[[], Awaitable[None]], timeout: float = 60) -> None:
    asyncio.run(asyncio.wait_for(main(), timeout))


def test_live_values_reach_the_console() -> None:
    async def main() -> None:
        async with rig() as r:
            first = await r.get("/api/state")
            later = await r.wait_state(lambda s: s["heartbeat"] > first["heartbeat"])
            assert later["connected"] and later["comms_ok"] and not later["alarms"]
            assert later["setpoint_pct"] == r.plc.power_setpoint_pct
            assert all(g["value"] is not None for g in later["gauges"].values())
            vault = later["shielding"]["VAULT_RAD_USVH"]["value"]
            room = later["shielding"]["CONTROL_ROOM_RAD_USVH"]["value"]
            assert vault > room > 0
            assert later["shielding_factor"] > 1

    run_async(main)


def test_setpoint_write_and_out_of_range_rejection() -> None:
    async def main() -> None:
        async with rig() as r:
            status, reply = await r.post("/api/setpoint", {"pct": 50})
            assert (status, reply["ok"], reply["status"]) == (200, True, "Good")
            assert r.plc.power_setpoint_pct == 50.0
            await r.wait_state(lambda s: s["setpoint_pct"] == 50.0)

            status, reply = await r.post("/api/setpoint", {"pct": 120})
            assert (status, reply["ok"], reply["status"]) == (422, False, "BadOutOfRange")
            assert r.plc.power_setpoint_pct == 50.0

    run_async(main)


def test_fault_methods_drive_the_vault_alarm() -> None:
    async def main() -> None:
        async with rig() as r:
            status, reply = await r.post("/api/fault/trigger", {})
            assert (status, reply["ok"]) == (200, True)
            assert "fault level" in reply["detail"]
            state = await r.wait_state(lambda s: s["fault_active"])
            assert [a["code"] for a in state["alarms"]] == [ALARM_VAULT_FAULT]
            assert r.plc.fault_active

            status, reply = await r.post("/api/fault/clear", {})
            assert (status, reply["ok"]) == (200, True)
            state = await r.wait_state(lambda s: not s["fault_active"])
            assert state["alarms"] == []
            assert not r.plc.fault_active

    run_async(main)


def test_plc_loss_shows_comms_lost_and_refuses_actions() -> None:
    async def main() -> None:
        async with rig() as r:
            await r.opcua.stop()
            state = await r.wait_state(lambda s: not s["connected"], timeout=10)
            assert ALARM_COMMS_LOST in [a["code"] for a in state["alarms"]]
            assert state["gauges"]["CORE_TEMP_C"]["value"] is not None  # last values kept, shown as stale
            status, reply = await r.post("/api/fault/trigger", {})
            assert (status, reply["status"]) == (503, "BadNotConnected")
            assert not r.plc.fault_active
            health = await r.get("/healthz")
            assert health == {"ok": True, "plc_connected": False, "_status": 200}

    run_async(main)


def test_reconnects_when_the_plc_comes_back() -> None:
    async def main() -> None:
        store, session, stop = HmiStore(), PlcSession(), asyncio.Event()
        plc = VirtualPlc(CitadelReactor(rng=random.Random(9)))
        first = OpcUaPlcServer(plc, "127.0.0.1", 0)
        await first.start()
        port = first.port
        poller = asyncio.create_task(poll_loop(endpoint("127.0.0.1", port), store, session, stop, POLL_S, 2.0))
        try:
            await _until(lambda: store.connected)
            await first.stop()
            await _until(lambda: not store.connected, timeout=10)
            second = OpcUaPlcServer(plc, "127.0.0.1", port)  # PLC restarts on the same port
            await second.start()
            try:
                await _until(lambda: store.connected and session.link is not None, timeout=15)
            finally:
                stop.set()
                await poller
                await second.stop()
        finally:
            stop.set()
            await poller

    run_async(main)


def test_run_entrypoint_serves_and_stops() -> None:
    async def main() -> None:
        cfg = HmiConfig(plant_host="127.0.0.1", opcua_port=1, bind_host="127.0.0.1", http_port=0)
        stop = asyncio.Event()
        task = asyncio.create_task(run(cfg, stop))
        await asyncio.sleep(0.5)
        stop.set()
        await asyncio.wait_for(task, 10)

    run_async(main)


async def _until(predicate: Callable[[], bool], timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "condition not reached"
        await asyncio.sleep(0.05)
