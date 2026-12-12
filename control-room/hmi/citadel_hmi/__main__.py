"""Run the Citadel Control Room operator HMI: ``python -m citadel_hmi``, then open http://localhost:8080.

Environment (all optional):
  PLANT_HOST          Virtual PLC host (OPC UA)                 (default localhost)
  PLC_OPCUA_PORT      OPC UA port                               (default 4840)
  HMI_BIND_HOST       interface the console listens on          (default 127.0.0.1; the image sets 0.0.0.0)
  HMI_PORT            console HTTP port                         (default 8080)
  HMI_POLL_SECONDS    OPC UA read period, seconds               (default 0.5)
  HMI_COMMS_WINDOW_S  heartbeat stall before "comms lost", s    (default 3.0)
  OPCUA_TIMEOUT_S     OPC UA request timeout, seconds           (default 4.0)
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import time
from collections.abc import Mapping
from dataclasses import dataclass

from citadel_hmi.app import HmiApp
from citadel_hmi.http_server import start_http
from citadel_hmi.model import DEFAULT_COMMS_WINDOW_S, HmiStore
from citadel_hmi.plc_link import PlcSession, endpoint, poll_loop

log = logging.getLogger("citadel.hmi")


def _positive(env: Mapping[str, str], name: str, default: float) -> float:
    value = float(env.get(name, default))
    if not value > 0:
        raise ValueError(f"{name} must be > 0, got {value}")
    return value


def _port(env: Mapping[str, str], name: str, default: int) -> int:
    value = int(env.get(name, default))
    if not 0 <= value <= 65535:
        raise ValueError(f"{name} must be 0-65535, got {value}")
    return value


@dataclass(frozen=True, slots=True)
class HmiConfig:
    plant_host: str = "localhost"
    opcua_port: int = 4840
    bind_host: str = "127.0.0.1"
    http_port: int = 8080
    poll_s: float = 0.5
    comms_window_s: float = DEFAULT_COMMS_WINDOW_S
    timeout_s: float = 4.0

    @property
    def endpoint(self) -> str:
        return endpoint(self.plant_host, self.opcua_port)

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> HmiConfig:
        d = cls()  # defaults (slots dataclass: no class-level attributes to read)
        return cls(
            plant_host=env.get("PLANT_HOST", d.plant_host) or d.plant_host,
            opcua_port=_port(env, "PLC_OPCUA_PORT", d.opcua_port),
            bind_host=env.get("HMI_BIND_HOST", d.bind_host) or d.bind_host,
            http_port=_port(env, "HMI_PORT", d.http_port),
            poll_s=_positive(env, "HMI_POLL_SECONDS", d.poll_s),
            comms_window_s=_positive(env, "HMI_COMMS_WINDOW_S", d.comms_window_s),
            timeout_s=_positive(env, "OPCUA_TIMEOUT_S", d.timeout_s),
        )


async def run(cfg: HmiConfig, stop: asyncio.Event) -> None:
    store = HmiStore()
    session = PlcSession()
    app = HmiApp(store, session, cfg.endpoint, time.monotonic, cfg.comms_window_s)
    server = await start_http(app, cfg.bind_host, cfg.http_port)
    log.info("Operator console on http://%s:%d  (PLC %s)", cfg.bind_host, cfg.http_port, cfg.endpoint)
    poller = asyncio.create_task(poll_loop(cfg.endpoint, store, session, stop, cfg.poll_s, cfg.timeout_s))
    try:
        await stop.wait()
    finally:
        server.close()
        await server.wait_closed()
        await poller


async def _main(cfg: HmiConfig) -> None:
    stop = asyncio.Event()
    with contextlib.suppress(NotImplementedError):  # no signal handlers on Windows
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
    await run(cfg, stop)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("asyncua").setLevel(logging.ERROR)
    cfg = HmiConfig.from_env(os.environ)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_main(cfg))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
