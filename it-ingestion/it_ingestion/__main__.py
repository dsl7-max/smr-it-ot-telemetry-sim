"""Run the Citadel IT ingestion worker: ``python -m it_ingestion``.

Environment (all optional):
  MQTT_HOST       Mosquitto host on PC #3 (compose: ${CONTROL_ROOM_HOST})  (default localhost)
  MQTT_PORT       Mosquitto port                                           (default 1883)
  MQTT_CLIENT_ID  persistent-session client id                             (default citadel-it-ingestion)
  CITADEL_DB_DSN  libpq DSN; if unset the PG* variables are used
  BATCH_ROWS      flush after this many rows                               (default 100)
  BATCH_SECONDS   or when the oldest buffered row is this old              (default 1.0)
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import sys

from it_ingestion.runtime import WorkerConfig, run


async def _main(cfg: WorkerConfig) -> None:
    stop = asyncio.Event()
    with contextlib.suppress(NotImplementedError):  # no signal handlers on Windows
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
    await run(cfg, stop)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = WorkerConfig.from_env(os.environ)
    # aiomqtt (paho) and psycopg async both need a selector loop on Windows.
    factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_main(cfg), loop_factory=factory)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
