"""Gateway decisions: what to publish for each PLC scan and each timer tick (no I/O of its own)."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol

from ot_gateway.payload import (
    ALARM_STALE_SCAN,
    ALARM_VAULT_FAULT,
    QUALITY_GOOD,
    QUALITY_STALE,
    STATE_CLEARED,
    STATE_RAISED,
    TOPIC_ALARMS,
    TOPIC_TELEMETRY,
    ScanSnapshot,
    alarm_message,
    encode,
    telemetry_message,
)
from ot_gateway.stale import DEFAULT_STALE_SCANS, StaleDetector
from simulators.virtual_plc.tag_map import FAULT_TRIGGER, PLC_HEARTBEAT_COUNT

QOS_AT_LEAST_ONCE = 1


class Publisher(Protocol):
    async def publish(self, topic: str, payload: bytes, qos: int, retain: bool) -> None: ...


def _utcnow() -> datetime:
    return datetime.now(UTC)


class GatewayCore:
    """Turns scans into telemetry and alarm messages.

    * New scan (heartbeat or source timestamp moved): telemetry ``GOOD``; ``VAULT_FAULT`` on a fault edge;
      ``STALE_SCAN CLEARED`` if it ends a stale period.
    * Tick (every scan period): ``STALE_SCAN RAISED`` once the heartbeat is unchanged for N scans, then a
      hold-last-value telemetry message with quality ``STALE`` per tick, stamped with gateway time.
    """

    def __init__(
        self,
        publisher: Publisher,
        scan_seconds: float,
        stale_scans: int = DEFAULT_STALE_SCANS,
        monotonic: Callable[[], float] = time.monotonic,
        utcnow: Callable[[], datetime] = _utcnow,
    ) -> None:
        self.publisher = publisher
        self.detector = StaleDetector(scan_seconds, stale_scans)
        self._monotonic = monotonic
        self._utcnow = utcnow
        self._last: ScanSnapshot | None = None
        self._fault: bool | None = None
        self.scans_published = 0

    @property
    def last(self) -> ScanSnapshot | None:
        return self._last

    async def on_scan(self, snap: ScanSnapshot) -> bool:
        """Publish one scan; returns False if it duplicates the previous one (e.g. a spurious notification)."""
        last = self._last
        if last is not None and snap.heartbeat == last.heartbeat and snap.source_ts == last.source_ts:
            return False
        self._last = snap
        if self.detector.observe(snap.heartbeat, self._monotonic()) == STATE_CLEARED:
            await self._alarm(
                snap.source_ts, ALARM_STALE_SCAN, STATE_CLEARED, PLC_HEARTBEAT_COUNT, snap.heartbeat, "heartbeat moving"
            )
        await self.publisher.publish(
            TOPIC_TELEMETRY, encode(telemetry_message(snap, QUALITY_GOOD)), QOS_AT_LEAST_ONCE, False
        )
        self.scans_published += 1
        if snap.fault_active != self._fault and (self._fault is not None or snap.fault_active):
            state = STATE_RAISED if snap.fault_active else STATE_CLEARED
            text = "vault radiation fault active" if snap.fault_active else "vault radiation fault cleared"
            await self._alarm(snap.source_ts, ALARM_VAULT_FAULT, state, FAULT_TRIGGER, float(snap.fault_active), text)
        self._fault = snap.fault_active
        return True

    async def on_tick(self) -> None:
        if self.detector.check(self._monotonic()) == STATE_RAISED:
            n = self.detector.stale_scans
            await self._alarm(
                self._utcnow(),
                ALARM_STALE_SCAN,
                STATE_RAISED,
                PLC_HEARTBEAT_COUNT,
                self.detector.heartbeat,
                f"{PLC_HEARTBEAT_COUNT} unchanged for {n} scans",
            )
        if self.detector.stale and self._last is not None:
            message = telemetry_message(self._last, QUALITY_STALE, source_ts=self._utcnow())
            await self.publisher.publish(TOPIC_TELEMETRY, encode(message), QOS_AT_LEAST_ONCE, False)

    async def _alarm(self, when: datetime, alarm: str, state: str, tag: str, value: float | None, message: str) -> None:
        payload = encode(alarm_message(when, alarm, state, tag, value, message))
        await self.publisher.publish(TOPIC_ALARMS, payload, QOS_AT_LEAST_ONCE, False)
