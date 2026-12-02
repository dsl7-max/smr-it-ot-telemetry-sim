"""Gateway runtime: MQTT session (with last will) around an OPC UA session, both reconnecting with backoff."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Mapping
from dataclasses import dataclass

import aiomqtt
from asyncua import Client, ua

from ot_gateway import healthcheck
from ot_gateway.core import QOS_AT_LEAST_ONCE, GatewayCore
from ot_gateway.opcua_source import READ_TAGS, HeartbeatHandler, ScanReadError, endpoint, read_scan
from ot_gateway.payload import TOPIC_STATUS, encode, status_message
from simulators.virtual_plc.tag_map import OPCUA_NAMESPACE_URI, PLC_HEARTBEAT_COUNT

log = logging.getLogger("citadel.gateway")

OPC_ERRORS = (OSError, TimeoutError, ConnectionError, ua.UaError, ScanReadError)
BACKOFF_MIN_S = 1.0
BACKOFF_MAX_S = 30.0


@dataclass(frozen=True)
class GatewayConfig:
    plant_host: str = "localhost"
    opcua_port: int = 4840
    mqtt_host: str = "localhost"
    mqtt_port: int = 1883
    scan_seconds: float = 1.0
    stale_scans: int = 3
    client_id: str = "citadel-ot-gateway"

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> GatewayConfig:
        cfg = cls(
            plant_host=env.get("PLANT_HOST", cls.plant_host),
            opcua_port=int(env.get("PLC_OPCUA_PORT", cls.opcua_port)),
            mqtt_host=env.get("MQTT_HOST", cls.mqtt_host),
            mqtt_port=int(env.get("MQTT_PORT", cls.mqtt_port)),
            scan_seconds=float(env.get("SCAN_SECONDS", cls.scan_seconds)),
            stale_scans=int(env.get("STALE_SCANS", cls.stale_scans)),
            client_id=env.get("MQTT_CLIENT_ID", cls.client_id),
        )
        for name, port in (("PLC_OPCUA_PORT", cfg.opcua_port), ("MQTT_PORT", cfg.mqtt_port)):
            if not 1 <= port <= 65535:
                raise ValueError(f"{name} {port} outside 1-65535")
        if cfg.scan_seconds <= 0:
            raise ValueError("SCAN_SECONDS must be > 0")
        if cfg.stale_scans < 1:
            raise ValueError("STALE_SCANS must be >= 1")
        return cfg


class MqttPublisher:
    def __init__(self, client: aiomqtt.Client) -> None:
        self._client = client

    async def publish(self, topic: str, payload: bytes, qos: int, retain: bool) -> None:
        await self._client.publish(topic, payload, qos=qos, retain=retain)
        healthcheck.touch()  # publishing every scan period (GOOD or STALE) = alive


async def _wait(stop: asyncio.Event, seconds: float) -> bool:
    """Sleep up to ``seconds``; True if ``stop`` was set meanwhile."""
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), seconds)
    return stop.is_set()


async def tick_loop(core: GatewayCore, scan_seconds: float, stop: asyncio.Event) -> None:
    """Stale checks run on their own timer, so a frozen or unreachable PLC is still detected."""
    while not await _wait(stop, scan_seconds):
        await core.on_tick()


async def pump(opc: Client, core: GatewayCore, stop: asyncio.Event) -> None:
    """Subscribe to the heartbeat and publish one scan per change until ``stop`` or a session error."""
    ns = await opc.get_namespace_index(OPCUA_NAMESPACE_URI)
    nodes = [opc.get_node(ua.NodeId(tag, ns)) for tag in READ_TAGS]
    handler = HeartbeatHandler()
    interval_ms = max(50, int(core.detector.limit_seconds / core.detector.stale_scans * 500))
    sub = await opc.create_subscription(interval_ms, handler)
    await sub.subscribe_data_change(opc.get_node(ua.NodeId(PLC_HEARTBEAT_COUNT, ns)))
    try:
        await core.on_scan(await read_scan(opc, nodes))  # publish the current scan right away
        while not stop.is_set():
            waiter = asyncio.ensure_future(handler.changed.wait())
            stopper = asyncio.ensure_future(stop.wait())
            try:
                # Bounded wait doubles as a session check: a dead session fails the read below.
                await asyncio.wait(
                    {waiter, stopper}, timeout=core.detector.limit_seconds, return_when="FIRST_COMPLETED"
                )
            finally:
                waiter.cancel()
                stopper.cancel()
            if stop.is_set():
                break
            handler.changed.clear()
            await core.on_scan(await read_scan(opc, nodes))
    finally:
        with contextlib.suppress(*OPC_ERRORS):
            await sub.delete()


async def opc_session_loop(cfg: GatewayConfig, core: GatewayCore, stop: asyncio.Event) -> None:
    backoff = BACKOFF_MIN_S
    url = endpoint(cfg.plant_host, cfg.opcua_port)
    while not stop.is_set():
        try:
            async with Client(url, timeout=5) as opc:
                log.info("OPC UA connected: %s", url)
                backoff = BACKOFF_MIN_S
                await pump(opc, core, stop)
        except OPC_ERRORS as exc:
            log.warning("OPC UA session lost (%r); retrying in %.0f s", exc, backoff)
            if await _wait(stop, backoff):
                break
            backoff = min(backoff * 2, BACKOFF_MAX_S)


async def run(cfg: GatewayConfig, stop: asyncio.Event) -> None:
    """Run until ``stop``. Stale-scan state survives OPC UA and MQTT reconnects."""
    core: GatewayCore | None = None
    backoff = BACKOFF_MIN_S
    will = aiomqtt.Will(TOPIC_STATUS, encode(status_message(False)), qos=QOS_AT_LEAST_ONCE, retain=True)
    while not stop.is_set():
        lost = False
        try:
            async with aiomqtt.Client(
                cfg.mqtt_host, cfg.mqtt_port, identifier=cfg.client_id, will=will, timeout=10
            ) as mqtt:
                publisher = MqttPublisher(mqtt)
                await publisher.publish(TOPIC_STATUS, encode(status_message(True)), QOS_AT_LEAST_ONCE, True)
                log.info("MQTT connected: %s:%d", cfg.mqtt_host, cfg.mqtt_port)
                backoff = BACKOFF_MIN_S
                if core is None:
                    core = GatewayCore(publisher, cfg.scan_seconds, cfg.stale_scans)
                core.publisher = publisher
                async with asyncio.TaskGroup() as tg:
                    tg.create_task(tick_loop(core, cfg.scan_seconds, stop))
                    tg.create_task(opc_session_loop(cfg, core, stop))
                # Clean shutdown: say so explicitly (the will only fires on an unclean disconnect).
                await publisher.publish(TOPIC_STATUS, encode(status_message(False)), QOS_AT_LEAST_ONCE, True)
        except* aiomqtt.MqttError as group:
            log.warning("MQTT session lost (%r); retrying in %.0f s", group.exceptions[0], backoff)
            lost = True
        if lost:
            if await _wait(stop, backoff):
                break
            backoff = min(backoff * 2, BACKOFF_MAX_S)
