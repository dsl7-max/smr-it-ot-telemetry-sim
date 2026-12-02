"""Size-or-time batching between the MQTT consumer and the database (no I/O of its own)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from it_ingestion.parse import Alarm, Reading

# One queue item per accepted MQTT message; None = shutdown (flush what is buffered, then return).
Item = list[Reading] | Alarm | None
Flush = Callable[["Batch", bool], Awaitable[None]]


@dataclass
class Batch:
    readings: list[Reading] = field(default_factory=list)
    alarms: list[Alarm] = field(default_factory=list)

    def add(self, item: list[Reading] | Alarm) -> None:
        if isinstance(item, Alarm):
            self.alarms.append(item)
        else:
            self.readings.extend(item)

    @property
    def rows(self) -> int:
        return len(self.readings) + len(self.alarms)


async def writer_loop(
    queue: asyncio.Queue[Item],
    flush: Flush,
    batch_rows: int,
    batch_seconds: float,
    monotonic: Callable[[], float] = time.monotonic,
) -> None:
    """Flush when ``batch_rows`` are buffered or the oldest row is ``batch_seconds`` old, whichever is first.

    ``flush(batch, final)`` is awaited inline, so a slow or reconnecting database back-pressures the queue.
    """
    batch = Batch()
    opened = 0.0
    while True:
        try:
            if batch.rows:
                item = await asyncio.wait_for(queue.get(), max(0.0, opened + batch_seconds - monotonic()))
            else:
                item = await queue.get()
        except TimeoutError:
            await flush(batch, False)
            batch = Batch()
            continue
        if item is None:
            if batch.rows:
                await flush(batch, True)
            return
        if not batch.rows:
            opened = monotonic()
        batch.add(item)
        if batch.rows >= batch_rows:
            await flush(batch, False)
            batch = Batch()
