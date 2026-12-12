"""OPC UA client side of the HMI (L2 -> L1): reads, the setpoint write and the fault method calls.

Nodes are resolved by browse path from the tag map, the same way an HMI tool imports them, so a renamed
folder on the PLC shows up here as a bind error instead of a silent wrong value. ``poll_loop`` owns the
session: it connects, reads every bound variable each poll into the ``HmiStore``, and reconnects with
backoff when the PLC goes away. ``PlcCommands`` is what the web layer calls for operator actions.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from asyncua import Client, ua

from citadel_hmi.model import READ_TAGS, HmiStore
from simulators.virtual_plc.tag_map import (
    CLEAR_FAULT_METHOD,
    OPCUA_ENDPOINT_PATH,
    OPCUA_NAMESPACE_URI,
    OPCUA_VARIABLES,
    POWER_SETPOINT_PCT,
    TRIGGER_FAULT_METHOD,
    VAULT_FOLDER,
)

log = logging.getLogger("citadel.hmi.plc")

GOOD = "Good"
NOT_CONNECTED = "BadNotConnected"
SESSION_TIMEOUT_MS = 60_000
RECONNECT_MIN_S = 1.0
RECONNECT_MAX_S = 10.0

_FOLDERS: dict[str, tuple[str, ...]] = {v.tag: v.folder for v in OPCUA_VARIABLES}


def endpoint(host: str, port: int) -> str:
    return f"opc.tcp://{host}:{port}{OPCUA_ENDPOINT_PATH}"


def browse_path(folder: tuple[str, ...], name: str, ns: int) -> list[str]:
    """Qualified browse path below Objects, e.g. ['2:Citadel', '2:Reactor', '2:CORE_TEMP_C']."""
    return [f"{ns}:{part}" for part in (*folder, name)]


def next_backoff(current: float) -> float:
    return min(current * 2, RECONNECT_MAX_S)


@dataclass(frozen=True, slots=True)
class CommandResult:
    """Outcome of one operator action, as the PLC answered it (OPC UA status name)."""

    ok: bool
    status: str
    detail: str = ""


class PlcLink:
    """One OPC UA session to the Virtual PLC with every HMI node resolved."""

    def __init__(self, url: str, timeout_s: float) -> None:
        self.url = url
        self._client = Client(url, timeout=timeout_s)
        self._client.session_timeout = SESSION_TIMEOUT_MS
        self._ns = 0
        self._nodes: list[Any] = []
        self._setpoint: Any = None
        self._vault: Any = None

    async def connect(self) -> None:
        await self._client.connect()
        self._ns = await self._client.get_namespace_index(OPCUA_NAMESPACE_URI)
        objects = self._client.nodes.objects
        self._nodes = [await objects.get_child(browse_path(_FOLDERS[tag], tag, self._ns)) for tag in READ_TAGS]
        self._setpoint = self._nodes[READ_TAGS.index(POWER_SETPOINT_PCT)]
        self._vault = await objects.get_child([f"{self._ns}:{part}" for part in VAULT_FOLDER])

    async def disconnect(self) -> None:
        with contextlib.suppress(Exception):  # the session may already be gone; nothing left to clean
            await self._client.disconnect()

    async def read_values(self) -> dict[str, Any]:
        """One Read request for every bound variable; any bad status fails the whole read."""
        data_values = await self._client.read_attributes(self._nodes, ua.AttributeIds.Value)
        values: dict[str, Any] = {}
        for tag, dv in zip(READ_TAGS, data_values, strict=True):
            if dv.StatusCode is not None and not dv.StatusCode.is_good():
                raise ua.UaStatusCodeError(dv.StatusCode.value)
            values[tag] = dv.Value.Value
        return values

    async def write_setpoint(self, pct: float) -> CommandResult:
        try:
            await self._setpoint.write_value(ua.DataValue(ua.Variant(pct, ua.VariantType.Double)))
        except ua.UaStatusCodeError as exc:
            return CommandResult(False, ua.StatusCode(exc.code).name, f"PLC rejected {pct:g} %")
        return CommandResult(True, GOOD, f"setpoint {pct:g} %")

    async def call(self, method: str) -> CommandResult:
        try:
            out = await self._vault.call_method(f"{self._ns}:{method}")
        except ua.UaStatusCodeError as exc:
            return CommandResult(False, ua.StatusCode(exc.code).name, f"{method} failed")
        detail = f"fault level {float(out):.1f} uSv/h" if method == TRIGGER_FAULT_METHOD else method
        return CommandResult(True, GOOD, detail)


class PlcCommands(Protocol):
    """Operator actions the web layer can request; implemented by ``PlcSession`` (and fakes in tests)."""

    async def write_setpoint(self, pct: float) -> CommandResult: ...

    async def trigger_fault(self) -> CommandResult: ...

    async def clear_fault(self) -> CommandResult: ...


class PlcSession:
    """Routes operator actions to the live link; answers BadNotConnected while there is none."""

    def __init__(self) -> None:
        self.link: PlcLink | None = None

    async def _run(self, action: Callable[[PlcLink], Any]) -> CommandResult:
        link = self.link
        if link is None:
            return CommandResult(False, NOT_CONNECTED, "no OPC UA session to the PLC")
        try:
            result: CommandResult = await action(link)
        except (TimeoutError, ConnectionError, OSError, ua.UaError) as exc:
            return CommandResult(False, NOT_CONNECTED, f"PLC unreachable: {exc!r}")
        return result

    async def write_setpoint(self, pct: float) -> CommandResult:
        return await self._run(lambda link: link.write_setpoint(pct))

    async def trigger_fault(self) -> CommandResult:
        return await self._run(lambda link: link.call(TRIGGER_FAULT_METHOD))

    async def clear_fault(self) -> CommandResult:
        return await self._run(lambda link: link.call(CLEAR_FAULT_METHOD))


async def _sleep_or_stop(stop: asyncio.Event, seconds: float) -> None:
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), seconds)


async def poll_loop(
    url: str,
    store: HmiStore,
    session: PlcSession,
    stop: asyncio.Event,
    poll_s: float,
    timeout_s: float,
    clock: Callable[[], float] = time.monotonic,
    link_factory: Callable[[str, float], PlcLink] = PlcLink,
) -> None:
    """Keep one session up, poll it into ``store``; reconnect with backoff until ``stop`` is set."""
    backoff = RECONNECT_MIN_S
    while not stop.is_set():
        link = link_factory(url, timeout_s)
        try:
            await link.connect()
            session.link = link
            backoff = RECONNECT_MIN_S
            log.info("OPC UA session up: %s", url)
            while not stop.is_set():
                store.apply_scan(await link.read_values(), clock())
                await _sleep_or_stop(stop, poll_s)
        except Exception as exc:  # supervisor: any failure means "reconnect", never "crash the HMI"
            if store.connected or not store.last_error:
                log.warning("OPC UA session to %s lost: %r", url, exc)
            store.mark_disconnected(type(exc).__name__ if not str(exc) else f"{type(exc).__name__}: {exc}")
        finally:
            session.link = None
            await link.disconnect()
        if not stop.is_set():
            await _sleep_or_stop(stop, backoff)
            backoff = next_backoff(backoff)
