"""MQTT contract between the OT gateway (PC #3) and IT ingestion (PC #4). Documented in docs/mqtt-schema.md.

Pure functions only: build plain dicts, encode them as compact JSON bytes.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

SCHEMA_VERSION = 1

TOPIC_TELEMETRY = "citadel/plant/telemetry"  # one message per PLC scan, QoS 1
TOPIC_ALARMS = "citadel/plant/alarms"  # raise/clear transitions, QoS 1
TOPIC_STATUS = "citadel/gateway/status"  # retained; "offline" is the MQTT last will

QUALITY_GOOD = "GOOD"
QUALITY_STALE = "STALE"

ALARM_STALE_SCAN = "STALE_SCAN"
ALARM_VAULT_FAULT = "VAULT_FAULT"
STATE_RAISED = "RAISED"
STATE_CLEARED = "CLEARED"

STATUS_ONLINE = "online"
STATUS_OFFLINE = "offline"


@dataclass(frozen=True, slots=True)
class ScanSnapshot:
    """One PLC scan as read over OPC UA: every value shares ``source_ts``."""

    source_ts: datetime
    heartbeat: int
    tags: Mapping[str, float]
    fault_active: bool


def iso_utc(ts: datetime) -> str:
    """RFC 3339 UTC with microseconds and a ``Z`` suffix; rejects naive datetimes."""
    if ts.tzinfo is None:
        raise ValueError("timestamp must be timezone-aware")
    return ts.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def telemetry_message(snap: ScanSnapshot, quality: str, source_ts: datetime | None = None) -> dict[str, Any]:
    """``source_ts`` overrides the scan time (used for STALE hold-last-value messages)."""
    if quality not in (QUALITY_GOOD, QUALITY_STALE):
        raise ValueError(f"unknown quality {quality!r}")
    return {
        "schema": SCHEMA_VERSION,
        "source_ts": iso_utc(source_ts or snap.source_ts),
        "plc_heartbeat": snap.heartbeat,
        "quality": quality,
        "tags": {tag: float(value) for tag, value in sorted(snap.tags.items())},
        "fault_active": snap.fault_active,
    }


def alarm_message(
    time: datetime, alarm: str, state: str, tag: str, value: float | None, message: str
) -> dict[str, Any]:
    if alarm not in (ALARM_STALE_SCAN, ALARM_VAULT_FAULT):
        raise ValueError(f"unknown alarm {alarm!r}")
    if state not in (STATE_RAISED, STATE_CLEARED):
        raise ValueError(f"unknown state {state!r}")
    return {
        "schema": SCHEMA_VERSION,
        "time": iso_utc(time),
        "alarm": alarm,
        "state": state,
        "tag": tag,
        "value": value,
        "message": message,
    }


def status_message(online: bool) -> dict[str, Any]:
    return {"schema": SCHEMA_VERSION, "state": STATUS_ONLINE if online else STATUS_OFFLINE}


def encode(message: Mapping[str, Any]) -> bytes:
    """Compact, key-sorted JSON; NaN/Infinity are refused (not valid JSON, not storable)."""
    return json.dumps(message, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
