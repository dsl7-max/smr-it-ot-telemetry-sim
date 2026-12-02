"""TimescaleDB sink: schema on connect, idempotent batch inserts, reconnect with backoff."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from dataclasses import dataclass

import psycopg

from it_ingestion.batching import Batch
from it_ingestion.schema import schema_scripts

log = logging.getLogger("citadel.ingestion.db")

INSERT_READINGS = (
    b"INSERT INTO sensor_readings (time, tag, value, quality, plc_heartbeat)"
    b" VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING"
)
INSERT_ALARMS = (
    b"INSERT INTO alarm_events (time, alarm, state, tag, value, message)"
    b" VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING"
)
# Connection-level failures: keep the batch, reconnect, retry. Anything else is a bad batch.
RETRYABLE = (psycopg.OperationalError, psycopg.InterfaceError, OSError)
BACKOFF_MIN_S = 1.0
BACKOFF_MAX_S = 30.0


@dataclass
class Stats:
    received: int = 0
    malformed: int = 0
    readings_inserted: int = 0
    alarms_inserted: int = 0
    duplicates: int = 0  # rows absorbed by ON CONFLICT DO NOTHING (QoS 1 redelivery, replays)
    rows_dropped: int = 0  # rows lost to a rejected batch or an unreachable DB at shutdown


async def apply_schema_async(conn: psycopg.AsyncConnection[tuple[object, ...]]) -> None:
    async with conn.transaction():
        for _name, sql in schema_scripts():
            await conn.execute(sql.encode("utf-8"))


class DbSink:
    def __init__(self, dsn: str, stats: Stats, stop: asyncio.Event, shutdown_flush_s: float = 10.0) -> None:
        self._dsn = dsn
        self._stats = stats
        self._stop = stop
        self._shutdown_flush_s = shutdown_flush_s
        self.conn: psycopg.AsyncConnection[tuple[object, ...]] | None = None

    async def _connect(self) -> psycopg.AsyncConnection[tuple[object, ...]]:
        if self.conn is None or self.conn.closed:
            conn = await psycopg.AsyncConnection.connect(self._dsn, autocommit=True, connect_timeout=10)
            await apply_schema_async(conn)  # idempotent; also repairs a DB rebuilt while we were away
            self.conn = conn
            log.info("connected to TimescaleDB, schema applied")
        return self.conn

    async def _drop_connection(self) -> None:
        if self.conn is not None:
            with contextlib.suppress(Exception):
                await self.conn.close()
        self.conn = None

    async def start(self) -> bool:
        """Connect and apply the schema, retrying until success (True) or ``stop`` (False)."""
        delay = BACKOFF_MIN_S
        while not self._stop.is_set():
            try:
                await self._connect()
                return True
            except RETRYABLE as exc:
                log.warning("TimescaleDB unavailable (%s); retrying in %.0f s", exc, delay)
                await self._drop_connection()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._stop.wait(), delay)
                delay = min(delay * 2, BACKOFF_MAX_S)
        return False

    async def write(self, batch: Batch) -> None:
        conn = await self._connect()
        async with conn.transaction(), conn.cursor() as cur:
            readings = alarms = 0
            if batch.readings:
                await cur.executemany(
                    INSERT_READINGS,
                    [(r.time, r.tag, r.value, r.quality, r.plc_heartbeat) for r in batch.readings],
                )
                readings = max(cur.rowcount, 0)
            if batch.alarms:
                await cur.executemany(
                    INSERT_ALARMS,
                    [(a.time, a.alarm, a.state, a.tag, a.value, a.message) for a in batch.alarms],
                )
                alarms = max(cur.rowcount, 0)
        self._stats.readings_inserted += readings
        self._stats.alarms_inserted += alarms
        self._stats.duplicates += batch.rows - readings - alarms

    async def flush(self, batch: Batch, final: bool) -> None:
        """Write the batch, reconnecting on connection loss. Normally retries forever (back-pressure);
        on the final shutdown flush it gives up after ``shutdown_flush_s``."""
        deadline = time.monotonic() + self._shutdown_flush_s
        delay = BACKOFF_MIN_S
        while True:
            try:
                await self.write(batch)
                return
            except RETRYABLE as exc:
                await self._drop_connection()
                if final and time.monotonic() + delay > deadline:
                    log.error("shutdown flush failed (%s): %d rows dropped", exc, batch.rows)
                    self._stats.rows_dropped += batch.rows
                    return
                log.warning("insert failed (%s); reconnecting in %.0f s, %d rows held", exc, delay, batch.rows)
                await asyncio.sleep(delay)
                delay = min(delay * 2, BACKOFF_MAX_S)
            except psycopg.Error as exc:  # constraint/data error: the batch itself is bad, retrying won't help
                log.error("batch rejected by TimescaleDB (%s): %d rows dropped", exc, batch.rows)
                self._stats.rows_dropped += batch.rows
                return

    async def close(self) -> None:
        await self._drop_connection()
