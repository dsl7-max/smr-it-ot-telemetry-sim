"""Validate MQTT payloads against docs/mqtt-schema.md and map them to database rows (pure functions).

The worker never trusts the wire: anything that does not match the contract raises ``MalformedMessage``
and is logged and counted by the runtime, never inserted and never fatal.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from it_ingestion.schema import ALARM_STATES, ALARMS, QUALITIES

SCHEMA_VERSION = 1
TOPIC_TELEMETRY = "citadel/plant/telemetry"
TOPIC_ALARMS = "citadel/plant/alarms"
TOPICS = (TOPIC_TELEMETRY, TOPIC_ALARMS)

FAULT_TAG = "FAULT_TRIGGER"  # stored as a 0/1 reading so faults line up with the analog tags
HEARTBEAT_MAX = 32767
TAG_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")  # same rule as the sensor_readings CHECK


class MalformedMessage(ValueError):
    """The payload does not match the MQTT contract."""


@dataclass(frozen=True, slots=True)
class Reading:
    time: datetime
    tag: str
    value: float
    quality: str
    plc_heartbeat: int


@dataclass(frozen=True, slots=True)
class Alarm:
    time: datetime
    alarm: str
    state: str
    tag: str
    value: float | None
    message: str


def _reject_constant(name: str) -> float:
    raise MalformedMessage(f"non-finite number {name}")


def _decode(payload: bytes) -> dict[str, Any]:
    try:
        obj = json.loads(payload.decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MalformedMessage(f"not UTF-8 JSON: {exc}") from exc
    if not isinstance(obj, dict):
        raise MalformedMessage("payload is not a JSON object")
    if obj.get("schema") != SCHEMA_VERSION or isinstance(obj.get("schema"), bool):
        raise MalformedMessage(f"unsupported schema {obj.get('schema')!r}")
    return obj


def _field(obj: dict[str, Any], key: str) -> Any:
    if key not in obj:
        raise MalformedMessage(f"missing field {key!r}")
    return obj[key]


def _str(obj: dict[str, Any], key: str) -> str:
    value = _field(obj, key)
    if not isinstance(value, str):
        raise MalformedMessage(f"{key!r} must be a string")
    return value


def _number(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise MalformedMessage(f"{what} must be a number")
    out = float(value)
    if not math.isfinite(out):
        raise MalformedMessage(f"{what} must be finite")
    return out


def _time(obj: dict[str, Any], key: str) -> datetime:
    text = _str(obj, key)
    try:
        ts = datetime.fromisoformat(text)
    except ValueError as exc:
        raise MalformedMessage(f"{key!r} is not RFC 3339: {text!r}") from exc
    if ts.tzinfo is None:
        raise MalformedMessage(f"{key!r} has no UTC offset")
    return ts


def _tag(name: Any) -> str:
    if not isinstance(name, str) or not TAG_RE.match(name):
        raise MalformedMessage(f"bad tag name {name!r}")
    return name


def parse_telemetry(payload: bytes) -> list[Reading]:
    """One scan -> one row per plant tag plus ``FAULT_TRIGGER`` (0/1), all sharing ``source_ts``."""
    obj = _decode(payload)
    time = _time(obj, "source_ts")
    quality = _str(obj, "quality")
    if quality not in QUALITIES:
        raise MalformedMessage(f"unknown quality {quality!r}")
    heartbeat = _field(obj, "plc_heartbeat")
    if isinstance(heartbeat, bool) or not isinstance(heartbeat, int) or not 0 <= heartbeat <= HEARTBEAT_MAX:
        raise MalformedMessage(f"plc_heartbeat {heartbeat!r} outside 0-{HEARTBEAT_MAX}")
    fault = _field(obj, "fault_active")
    if not isinstance(fault, bool):
        raise MalformedMessage("fault_active must be true/false")
    tags = _field(obj, "tags")
    if not isinstance(tags, dict) or not tags:
        raise MalformedMessage("tags must be a non-empty object")
    if FAULT_TAG in tags:
        raise MalformedMessage(f"{FAULT_TAG} belongs in fault_active, not tags")
    rows = [
        Reading(time, _tag(name), _number(value, f"tags.{name}"), quality, heartbeat)
        for name, value in sorted(tags.items())
    ]
    rows.append(Reading(time, FAULT_TAG, 1.0 if fault else 0.0, quality, heartbeat))
    return rows


def parse_alarm(payload: bytes) -> Alarm:
    obj = _decode(payload)
    alarm = _str(obj, "alarm")
    if alarm not in ALARMS:
        raise MalformedMessage(f"unknown alarm {alarm!r}")
    state = _str(obj, "state")
    if state not in ALARM_STATES:
        raise MalformedMessage(f"unknown alarm state {state!r}")
    raw_value = _field(obj, "value")
    value = None if raw_value is None else _number(raw_value, "value")
    message = obj.get("message", "")
    if not isinstance(message, str):
        raise MalformedMessage("'message' must be a string")
    return Alarm(_time(obj, "time"), alarm, state, _tag(_field(obj, "tag")), value, message)


def parse(topic: str, payload: bytes) -> list[Reading] | Alarm:
    if topic == TOPIC_TELEMETRY:
        return parse_telemetry(payload)
    if topic == TOPIC_ALARMS:
        return parse_alarm(payload)
    raise MalformedMessage(f"unexpected topic {topic!r}")
