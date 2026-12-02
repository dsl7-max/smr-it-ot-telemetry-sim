"""Ingestion worker runtime: TimescaleDB first (schema), then the MQTT subscription feeding the batch writer."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass

import aiomqtt

from it_ingestion import healthcheck
from it_ingestion.batching import Item, writer_loop
from it_ingestion.db import BACKOFF_MAX_S, BACKOFF_MIN_S, DbSink, Stats
from it_ingestion.parse import TOPICS, MalformedMessage, parse
from it_ingestion.schema import dsn_from_env

log = logging.getLogger("citadel.ingestion")

QOS_AT_LEAST_ONCE = 1
QUEUE_MESSAGES = 10_000  # back-pressure bound while the DB is reconnecting
HEALTH_TOUCH_S = 5.0  # connected and not blocked on a stuck DB -> touch the heartbeat file


@dataclass(frozen=True)
class WorkerConfig:
    mqtt_host: str = "localhost"
    mqtt_port: int = 1883
    client_id: str = "citadel-it-ingestion"
    dsn: str = ""  # "" -> libpq PG* variables
    batch_rows: int = 100
    batch_seconds: float = 1.0
    shutdown_flush_s: float = 10.0

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> WorkerConfig:
        cfg = cls(
            mqtt_host=env.get("MQTT_HOST", cls.mqtt_host),
            mqtt_port=int(env.get("MQTT_PORT", cls.mqtt_port)),
            client_id=env.get("MQTT_CLIENT_ID", cls.client_id),
            dsn=dsn_from_env(env),
            batch_rows=int(env.get("BATCH_ROWS", cls.batch_rows)),
            batch_seconds=float(env.get("BATCH_SECONDS", cls.batch_seconds)),
        )
        if not 1 <= cfg.mqtt_port <= 65535:
            raise ValueError(f"MQTT_PORT {cfg.mqtt_port} outside 1-65535")
        if cfg.batch_rows < 1:
            raise ValueError("BATCH_ROWS must be >= 1")
        if cfg.batch_seconds <= 0:
            raise ValueError("BATCH_SECONDS must be > 0")
        return cfg


async def _next(messages: AsyncIterator[aiomqtt.Message]) -> aiomqtt.Message:
    return await anext(messages)


def handle_message(topic: str, payload: object, stats: Stats) -> Item:
    """Parse one MQTT message; malformed ones are logged and counted, and return None."""
    stats.received += 1
    try:
        if not isinstance(payload, bytes):
            raise MalformedMessage("payload is not bytes")
        return parse(topic, payload)
    except MalformedMessage as exc:
        stats.malformed += 1
        log.warning("skipped malformed message on %s: %s", topic, exc)
        return None


async def mqtt_loop(cfg: WorkerConfig, queue: asyncio.Queue[Item], stats: Stats, stop: asyncio.Event) -> None:
    """Consume until ``stop``. A persistent session (clean_session=False) lets the broker queue QoS 1
    messages while the worker is reconnecting or restarting."""
    delay = BACKOFF_MIN_S
    while not stop.is_set():
        try:
            async with aiomqtt.Client(
                cfg.mqtt_host, cfg.mqtt_port, identifier=cfg.client_id, clean_session=False
            ) as client:
                for topic in TOPICS:
                    await client.subscribe(topic, qos=QOS_AT_LEAST_ONCE)
                log.info("subscribed to %s on %s:%d", ", ".join(TOPICS), cfg.mqtt_host, cfg.mqtt_port)
                delay = BACKOFF_MIN_S
                stopper = asyncio.create_task(stop.wait())
                messages = aiter(client.messages)
                nxt = asyncio.create_task(_next(messages))
                try:
                    while True:
                        healthcheck.touch()
                        done, _ = await asyncio.wait(
                            {nxt, stopper}, timeout=HEALTH_TOUCH_S, return_when=asyncio.FIRST_COMPLETED
                        )
                        if not done:
                            continue  # idle (no traffic) but connected
                        if nxt not in done:
                            nxt.cancel()
                            with contextlib.suppress(asyncio.CancelledError, aiomqtt.MqttError):
                                await nxt
                            return
                        msg = nxt.result()
                        nxt = asyncio.create_task(_next(messages))
                        item = handle_message(str(msg.topic), msg.payload, stats)
                        if item is not None:
                            await queue.put(item)
                finally:
                    stopper.cancel()
                    nxt.cancel()
        except aiomqtt.MqttError as exc:
            log.warning("MQTT connection lost (%s); retrying in %.0f s", exc, delay)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), delay)
            delay = min(delay * 2, BACKOFF_MAX_S)


async def run(cfg: WorkerConfig, stop: asyncio.Event, stats: Stats | None = None) -> Stats:
    """Apply the schema, then ingest until ``stop``; buffered rows are flushed before returning."""
    stats = stats if stats is not None else Stats()
    sink = DbSink(cfg.dsn, stats, stop, cfg.shutdown_flush_s)
    try:
        if not await sink.start():
            return stats
        queue: asyncio.Queue[Item] = asyncio.Queue(QUEUE_MESSAGES)
        async with asyncio.TaskGroup() as tg:
            tg.create_task(writer_loop(queue, sink.flush, cfg.batch_rows, cfg.batch_seconds))
            await mqtt_loop(cfg, queue, stats, stop)
            await queue.put(None)  # writer flushes what is left, then exits
    finally:
        await sink.close()
    log.info("stopped: %s", stats)
    return stats
