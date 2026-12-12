"""Pure HMI state: the latest PLC scan as the operator sees it, comms supervision and alarm derivation.

No I/O here. ``HmiStore`` is fed by the OPC UA poll loop and rendered to JSON by ``build_view`` for the
browser. Times are monotonic seconds passed in by the caller, so every rule is testable without a clock.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from simulators.citadel_reactor import (
    CONTROL_ROOM_RAD_USVH,
    CORE_TEMP_C,
    DEFAULT_TAGS,
    HE_FLOW_KGS,
    HE_LOOP_PRESS_BAR,
    REACTOR_POWER_PCT,
    VAULT_RAD_USVH,
)
from simulators.virtual_plc.tag_map import (
    FAULT_TRIGGER,
    OPCUA_VARIABLES,
    PLC_HEARTBEAT_COUNT,
    POWER_SETPOINT_MAX_PCT,
    POWER_SETPOINT_MIN_PCT,
    POWER_SETPOINT_PCT,
)

DEFAULT_COMMS_WINDOW_S = 3.0  # heartbeat unchanged this long -> comms lost (binding checklist rule)

# Analog tags shown on the console (gauges + shielding panels), in display order.
GAUGE_TAGS: tuple[str, ...] = (REACTOR_POWER_PCT, CORE_TEMP_C, HE_LOOP_PRESS_BAR, HE_FLOW_KGS)
SHIELDING_TAGS: tuple[str, ...] = (VAULT_RAD_USVH, CONTROL_ROOM_RAD_USVH)
READ_TAGS: tuple[str, ...] = tuple(v.tag for v in OPCUA_VARIABLES)

ALARM_VAULT_FAULT = "VAULT_FAULT"
ALARM_COMMS_LOST = "PLC_COMMS_LOST"

_SPANS: dict[str, tuple[str, float, float]] = {t.name: (t.unit, t.span_low, t.span_high) for t in DEFAULT_TAGS}


@dataclass(frozen=True, slots=True)
class Alarm:
    code: str
    severity: str  # "HIGH" (process) or "COMMS"
    text: str


@dataclass(slots=True)
class HmiStore:
    """Mutable holder for the last good scan; only the poll loop writes it."""

    values: dict[str, float | int | bool] = field(default_factory=dict)
    connected: bool = False
    last_error: str = ""
    last_heartbeat: int | None = None
    heartbeat_changed_at: float | None = None
    last_read_at: float | None = None

    def apply_scan(self, values: Mapping[str, Any], now: float) -> None:
        """Store one read of every bound variable and track when the heartbeat last moved."""
        heartbeat = int(values[PLC_HEARTBEAT_COUNT])
        if heartbeat != self.last_heartbeat:
            self.last_heartbeat = heartbeat
            self.heartbeat_changed_at = now
        self.values = {tag: values[tag] for tag in READ_TAGS if tag in values}
        self.connected = True
        self.last_error = ""
        self.last_read_at = now

    def mark_disconnected(self, error: str) -> None:
        """Session lost: keep the last values for display, but the view greys them out."""
        self.connected = False
        self.last_error = error


def comms_ok(store: HmiStore, now: float, window_s: float = DEFAULT_COMMS_WINDOW_S) -> bool:
    """Connected and the PLC heartbeat moved within the comms window (a frozen PLC CPU fails this)."""
    if not store.connected or store.heartbeat_changed_at is None:
        return False
    return now - store.heartbeat_changed_at <= window_s


def active_alarms(store: HmiStore, now: float, window_s: float = DEFAULT_COMMS_WINDOW_S) -> list[Alarm]:
    alarms: list[Alarm] = []
    if not comms_ok(store, now, window_s):
        why = store.last_error or "heartbeat stalled"
        alarms.append(Alarm(ALARM_COMMS_LOST, "COMMS", f"PLC COMMS LOST - values frozen ({why})"))
    if bool(store.values.get(FAULT_TRIGGER, False)):
        vault = store.values.get(VAULT_RAD_USVH)
        level = f"{float(vault):.1f} uSv/h" if isinstance(vault, int | float) else "level unknown"
        alarms.append(Alarm(ALARM_VAULT_FAULT, "HIGH", f"VAULT RADIATION FAULT - vault dose rate {level}"))
    return alarms


def shielding_factor(vault_usvh: float, control_room_usvh: float) -> float | None:
    """Vault-to-control-room dose ratio across the two shielding layers (None if not meaningful)."""
    if control_room_usvh <= 0 or not math.isfinite(vault_usvh) or not math.isfinite(control_room_usvh):
        return None
    return vault_usvh / control_room_usvh


def _tag_view(tag: str, value: float | int | bool | None) -> dict[str, Any]:
    unit, low, high = _SPANS[tag]
    return {"value": None if value is None else float(value), "unit": unit, "low": low, "high": high}


def build_view(store: HmiStore, now: float, endpoint: str, window_s: float = DEFAULT_COMMS_WINDOW_S) -> dict[str, Any]:
    """Everything the browser needs for one repaint, as JSON-ready primitives."""
    values = store.values
    vault = values.get(VAULT_RAD_USVH)
    room = values.get(CONTROL_ROOM_RAD_USVH)
    factor = shielding_factor(float(vault), float(room)) if vault is not None and room is not None else None
    hb_age = None if store.heartbeat_changed_at is None else round(now - store.heartbeat_changed_at, 2)
    setpoint = values.get(POWER_SETPOINT_PCT)
    alarms = active_alarms(store, now, window_s)
    return {
        "endpoint": endpoint,
        "connected": store.connected,
        "comms_ok": comms_ok(store, now, window_s),
        "error": store.last_error,
        "heartbeat": store.last_heartbeat,
        "heartbeat_age_s": hb_age,
        "fault_active": bool(values.get(FAULT_TRIGGER, False)),
        "setpoint_pct": None if setpoint is None else float(setpoint),
        "setpoint_range": [POWER_SETPOINT_MIN_PCT, POWER_SETPOINT_MAX_PCT],
        "gauges": {tag: _tag_view(tag, values.get(tag)) for tag in GAUGE_TAGS},
        "shielding": {tag: _tag_view(tag, values.get(tag)) for tag in SHIELDING_TAGS},
        "shielding_factor": None if factor is None else round(factor, 1),
        "alarms": [{"code": a.code, "severity": a.severity, "text": a.text} for a in alarms],
    }


def _reject_constant(name: str) -> float:
    raise ValueError(f"{name} is not a number")


def parse_setpoint(body: bytes) -> float:
    """``{"pct": <number>}`` -> float. Range is NOT checked here: the PLC enforces it (BadOutOfRange)."""
    try:
        data = json.loads(body.decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("body must be JSON") from exc
    if not isinstance(data, dict) or set(data) != {"pct"}:
        raise ValueError('body must be {"pct": <number>}')
    pct = data["pct"]
    if isinstance(pct, bool) or not isinstance(pct, int | float):
        raise ValueError("pct must be a number")
    try:
        value = float(pct)  # "1e400" parses to inf, a 400-digit integer overflows
    except OverflowError as exc:
        raise ValueError("pct must be finite") from exc
    if not math.isfinite(value):
        raise ValueError("pct must be finite")
    return value
