"""OPC UA side of the gateway: heartbeat subscription as the scan trigger, one aligned batch read per scan."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from asyncua import Client, ua

from ot_gateway.payload import ScanSnapshot
from simulators.virtual_plc.tag_map import FAULT_TRIGGER, INPUT_REGISTERS, OPCUA_ENDPOINT_PATH, PLC_HEARTBEAT_COUNT

# Plant tags carried in the payload's "tags" object (heartbeat and fault have their own fields).
PLANT_TAGS: tuple[str, ...] = tuple(
    p.tag for p in sorted(INPUT_REGISTERS, key=lambda p: p.address) if p.tag != PLC_HEARTBEAT_COUNT
)
READ_TAGS: tuple[str, ...] = (*PLANT_TAGS, PLC_HEARTBEAT_COUNT, FAULT_TRIGGER)
ALIGN_ATTEMPTS = 5
ALIGN_RETRY_S = 0.02


class ScanReadError(Exception):
    """The PLC values could not be read as one consistent scan."""


def endpoint(host: str, port: int) -> str:
    return f"opc.tcp://{host}:{port}{OPCUA_ENDPOINT_PATH}"


def snapshot_from_values(values: Mapping[str, Any], stamps: Sequence[datetime | None]) -> ScanSnapshot | None:
    """Build a snapshot if every scan value carries the same SourceTimestamp, else None (torn read)."""
    if len(set(stamps)) != 1 or stamps[0] is None:
        return None
    return ScanSnapshot(
        source_ts=stamps[0],
        heartbeat=int(values[PLC_HEARTBEAT_COUNT]),
        tags={tag: float(values[tag]) for tag in PLANT_TAGS},
        fault_active=bool(values[FAULT_TRIGGER]),
    )


async def read_scan(client: Client, nodes: list[Any]) -> ScanSnapshot:
    """One Read request for all scan nodes; retried if a PLC publish was in progress."""
    for _ in range(ALIGN_ATTEMPTS):
        data_values = await client.read_attributes(nodes, ua.AttributeIds.Value)
        values: dict[str, Any] = {}
        stamps: list[datetime | None] = []
        for tag, dv in zip(READ_TAGS, data_values, strict=True):
            if dv.StatusCode is not None and not dv.StatusCode.is_good():
                raise ScanReadError(f"{tag}: {dv.StatusCode}")
            values[tag] = dv.Value.Value
            if tag != FAULT_TRIGGER:  # fault is also written on method calls, outside the scan
                stamps.append(dv.SourceTimestamp)
        snap = snapshot_from_values(values, stamps)
        if snap is not None:
            return snap
        await asyncio.sleep(ALIGN_RETRY_S)
    raise ScanReadError(f"no consistent scan after {ALIGN_ATTEMPTS} reads")


class HeartbeatHandler:
    """asyncua subscription handler: every heartbeat change wakes the scan reader."""

    def __init__(self) -> None:
        self.changed = asyncio.Event()

    def datachange_notification(self, node: Any, val: Any, data: Any) -> None:
        self.changed.set()
