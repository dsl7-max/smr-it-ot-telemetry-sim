"""Stale-scan detection on PLC_HEARTBEAT_COUNT (pure; driven by an injected monotonic clock)."""

from __future__ import annotations

from ot_gateway.payload import STATE_CLEARED, STATE_RAISED

DEFAULT_STALE_SCANS = 3


class StaleDetector:
    """Raises when the heartbeat has not changed for ``stale_scans`` scan periods; clears when it moves.

    Any change counts as progress, so the INT16 wrap (32767 -> 0) and a PLC restart (-> 0) are not stale.
    Before the first heartbeat is seen nothing is raised: "never connected" is the status topic's job.
    """

    def __init__(self, scan_seconds: float, stale_scans: int = DEFAULT_STALE_SCANS) -> None:
        if scan_seconds <= 0:
            raise ValueError("scan_seconds must be > 0")
        if stale_scans < 1:
            raise ValueError("stale_scans must be >= 1")
        self.stale_scans = stale_scans
        self.limit_seconds = scan_seconds * stale_scans
        self._heartbeat: int | None = None
        self._changed_at: float | None = None
        self._stale = False

    @property
    def stale(self) -> bool:
        return self._stale

    @property
    def heartbeat(self) -> int | None:
        return self._heartbeat

    def observe(self, heartbeat: int, now: float) -> str | None:
        """Record a heartbeat reading; returns ``CLEARED`` when it ends a stale period."""
        if heartbeat == self._heartbeat:
            return None
        self._heartbeat = heartbeat
        self._changed_at = now
        if self._stale:
            self._stale = False
            return STATE_CLEARED
        return None

    def check(self, now: float) -> str | None:
        """Call periodically; returns ``RAISED`` once when the heartbeat goes stale."""
        if self._stale or self._changed_at is None:
            return None
        if now - self._changed_at >= self.limit_seconds:
            self._stale = True
            return STATE_RAISED
        return None
