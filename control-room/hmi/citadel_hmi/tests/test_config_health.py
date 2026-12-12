"""Environment config, link helpers and the container healthcheck."""

from __future__ import annotations

import asyncio
import socket

import pytest

from citadel_hmi import healthcheck
from citadel_hmi.__main__ import HmiConfig
from citadel_hmi.app import HmiApp
from citadel_hmi.http_server import start_http
from citadel_hmi.model import HmiStore
from citadel_hmi.plc_link import RECONNECT_MAX_S, PlcSession, browse_path, endpoint, next_backoff


def test_defaults_are_local_only() -> None:
    cfg = HmiConfig.from_env({})
    assert cfg.bind_host == "127.0.0.1"  # a dev run never exposes plant controls on the LAN
    assert (cfg.http_port, cfg.opcua_port, cfg.poll_s, cfg.comms_window_s) == (8080, 4840, 0.5, 3.0)
    assert cfg.endpoint == "opc.tcp://localhost:4840/citadel/plant"


def test_env_overrides() -> None:
    cfg = HmiConfig.from_env(
        {"PLANT_HOST": "10.10.0.10", "HMI_BIND_HOST": "0.0.0.0", "HMI_PORT": "9090", "HMI_POLL_SECONDS": "0.25"}
    )
    assert cfg.endpoint == "opc.tcp://10.10.0.10:4840/citadel/plant"
    assert (cfg.bind_host, cfg.http_port, cfg.poll_s) == ("0.0.0.0", 9090, 0.25)


@pytest.mark.parametrize(
    "env", [{"HMI_PORT": "70000"}, {"HMI_POLL_SECONDS": "0"}, {"HMI_COMMS_WINDOW_S": "-1"}, {"HMI_PORT": "x"}]
)
def test_bad_env_is_refused(env: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        HmiConfig.from_env(env)


def test_link_helpers() -> None:
    assert endpoint("plc", 4840) == "opc.tcp://plc:4840/citadel/plant"
    assert browse_path(("Citadel", "PLC"), "PLC_HEARTBEAT_COUNT", 2) == ["2:Citadel", "2:PLC", "2:PLC_HEARTBEAT_COUNT"]
    assert next_backoff(1.0) == 2.0
    assert next_backoff(RECONNECT_MAX_S) == RECONNECT_MAX_S


def test_session_without_link_answers_not_connected() -> None:
    result = asyncio.run(PlcSession().trigger_fault())
    assert (result.ok, result.status) == (False, "BadNotConnected")


def test_health_url_follows_hmi_port() -> None:
    assert healthcheck.health_url({}) == "http://127.0.0.1:8080/healthz"
    assert healthcheck.health_url({"HMI_PORT": "9090"}) == "http://127.0.0.1:9090/healthz"


def test_healthcheck_fails_when_nothing_listens() -> None:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]  # bound but not listening: connection refused
        assert not healthcheck.check(f"http://127.0.0.1:{port}/healthz", timeout_s=1)


def test_healthcheck_passes_against_the_console() -> None:
    async def main() -> None:
        app = HmiApp(HmiStore(), PlcSession(), "opc.tcp://x:4840/citadel/plant", lambda: 0.0, 3.0)
        server = await start_http(app, "127.0.0.1", 0)
        port = int(server.sockets[0].getsockname()[1])
        try:
            assert await asyncio.to_thread(healthcheck.check, f"http://127.0.0.1:{port}/healthz")
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(main())
