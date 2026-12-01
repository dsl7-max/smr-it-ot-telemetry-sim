"""Run the Citadel OT gateway: ``python -m ot_gateway``.

Environment (all optional):
  PLANT_HOST      Virtual PLC host (OPC UA)            (default localhost)
  PLC_OPCUA_PORT  OPC UA port                          (default 4840)
  MQTT_HOST       Mosquitto host                       (default localhost)
  MQTT_PORT       Mosquitto port                       (default 1883)
  SCAN_SECONDS    expected PLC scan period, seconds    (default 1.0)
  STALE_SCANS     unchanged scans before STALE_SCAN    (default 3)
  MQTT_CLIENT_ID  MQTT client identifier               (default citadel-ot-gateway)
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import sys

from ot_gateway.runtime import GatewayConfig, run


async def _main(cfg: GatewayConfig) -> None:
    stop = asyncio.Event()
    with contextlib.suppress(NotImplementedError):  # no signal handlers on Windows
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
    await run(cfg, stop)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("asyncua").setLevel(logging.WARNING)
    cfg = GatewayConfig.from_env(os.environ)
    # aiomqtt (paho) needs add_reader/add_writer, which Windows' default Proactor loop lacks.
    factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_main(cfg), loop_factory=factory)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
