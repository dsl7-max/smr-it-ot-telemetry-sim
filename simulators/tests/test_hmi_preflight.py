"""hmi_preflight: pure helpers + integration against a live in-process PLC (real scan loop, OPC UA server)."""

from __future__ import annotations

import asyncio
import random
import socket
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import pytest
from asyncua import ua

from simulators import hmi_preflight as hp
from simulators.citadel_reactor import CitadelReactor
from simulators.virtual_plc.opcua_server import OpcUaPlcServer
from simulators.virtual_plc.plc import VirtualPlc
from simulators.virtual_plc.runtime import scan_loop
from simulators.virtual_plc.tag_map import (
    CLEAR_FAULT_METHOD,
    OPCUA_METHODS,
    OPCUA_VARIABLES,
    POWER_SETPOINT_PCT,
    TRIGGER_FAULT_METHOD,
)

TICK_S = 0.1
GOOD = ua.StatusCode(ua.StatusCodes.Good)
SETPOINT = next(v for v in OPCUA_VARIABLES if v.tag == POWER_SETPOINT_PCT)


# --- pure helpers ------------------------------------------------------------------------------


def test_browse_path_qualifies_every_segment() -> None:
    assert hp.browse_path(("Citadel", "Reactor"), "CORE_TEMP_C", 2) == ["2:Citadel", "2:Reactor", "2:CORE_TEMP_C"]


def test_data_type_ids_cover_every_bound_variable() -> None:
    assert {v.data_type for v in OPCUA_VARIABLES} <= set(hp.DATA_TYPE_IDS)


def test_variable_check_passes_a_correct_binding() -> None:
    check = hp.variable_check(SETPOINT, ua.NodeId(POWER_SETPOINT_PCT, 2), 2, ua.NodeId(ua.ObjectIds.Double), True, GOOD)
    assert check.ok, check.detail
    assert check.detail == "Citadel/Reactor Double R/W"


@pytest.mark.parametrize(
    ("node_id", "data_type", "writable", "status", "expected"),
    [
        (ua.NodeId("OTHER", 2), ua.NodeId(ua.ObjectIds.Double), True, GOOD, "NodeId"),
        (ua.NodeId(POWER_SETPOINT_PCT, 2), ua.NodeId(ua.ObjectIds.Float), True, GOOD, "DataType"),
        (ua.NodeId(POWER_SETPOINT_PCT, 2), ua.NodeId(ua.ObjectIds.Double), False, GOOD, "read-only (want R/W)"),
        (
            ua.NodeId(POWER_SETPOINT_PCT, 2),
            ua.NodeId(ua.ObjectIds.Double),
            True,
            ua.StatusCode(ua.StatusCodes.BadNotReadable),
            "BadNotReadable",
        ),
    ],
)
def test_variable_check_flags_each_mismatch(
    node_id: ua.NodeId, data_type: ua.NodeId, writable: bool, status: ua.StatusCode, expected: str
) -> None:
    check = hp.variable_check(SETPOINT, node_id, 2, data_type, writable, status)
    assert not check.ok
    assert expected in check.detail


def test_read_only_tag_that_turns_writable_fails() -> None:
    var = next(v for v in OPCUA_VARIABLES if not v.writable)
    check = hp.variable_check(var, ua.NodeId(var.tag, 2), 2, ua.NodeId(hp.DATA_TYPE_IDS[var.data_type]), True, GOOD)
    assert not check.ok and "writable (want R)" in check.detail


def test_format_report_and_verdict() -> None:
    checks = [hp.Check("a", True, "fine"), hp.Check("longer name", False, "broken")]
    report = hp.format_report(checks, "HEADER")
    assert report.splitlines() == [
        "HEADER",
        "PASS  a            fine",
        "FAIL  longer name  broken",
        "RESULT: FAIL (1 of 2 checks)",
    ]
    assert hp.verdict(checks) == hp.EXIT_FAIL
    assert hp.verdict(checks[:1]) == hp.EXIT_OK
    assert hp.format_report(checks[:1], "H").endswith("RESULT: PASS")


def test_parse_args_defaults_env_and_flags() -> None:
    assert hp.parse_args([], {}) == hp.PreflightConfig()
    cfg = hp.parse_args(["--exercise-fault", "--port", "4841"], {"PLANT_HOST": "10.10.0.10"})
    assert cfg.host == "10.10.0.10" and cfg.port == 4841 and cfg.exercise_fault
    assert cfg.endpoint == "opc.tcp://10.10.0.10:4841/citadel/plant"


# --- live in-process PLC -----------------------------------------------------------------------


@asynccontextmanager
async def live_plc(seed: int = 5) -> AsyncIterator[tuple[VirtualPlc, int]]:
    plc = VirtualPlc(CitadelReactor(rng=random.Random(seed)))
    opcua = OpcUaPlcServer(plc, "127.0.0.1", 0)
    await opcua.start()
    stop = asyncio.Event()
    loop_task = asyncio.create_task(scan_loop(plc, TICK_S, stop, on_scan=[opcua.publish]))
    try:
        await asyncio.sleep(3 * TICK_S)
        yield plc, opcua.port
    finally:
        stop.set()
        await loop_task
        await opcua.stop()


def run(scenario: Callable[[VirtualPlc, int], Awaitable[None]]) -> None:
    async def main() -> None:
        async with live_plc() as (plc, port):
            await scenario(plc, port)

    asyncio.run(asyncio.wait_for(main(), timeout=60))


def _config(port: int, **kwargs: bool) -> hp.PreflightConfig:
    return hp.PreflightConfig(host="127.0.0.1", port=port, timeout_s=3.0, **kwargs)


def test_preflight_passes_against_the_real_plc_without_side_effects() -> None:
    async def scenario(plc: VirtualPlc, port: int) -> None:
        before = plc.power_setpoint_pct
        code, report = await hp.preflight(_config(port))
        assert code == hp.EXIT_OK, report
        for var in OPCUA_VARIABLES:
            assert f"PASS  bind {var.tag}" in report
        for name, _ in OPCUA_METHODS:
            assert f"PASS  method {name}" in report
        assert "PASS  heartbeat advancing" in report
        assert "PASS  setpoint out-of-range rejected" in report and "BadOutOfRange" in report
        assert "call " not in report  # fault methods only with --exercise-fault
        assert plc.power_setpoint_pct == before
        assert not plc.fault_active

    run(scenario)


def test_preflight_exercise_fault_triggers_then_clears() -> None:
    async def scenario(plc: VirtualPlc, port: int) -> None:
        code, report = await hp.preflight(_config(port, exercise_fault=True))
        assert code == hp.EXIT_OK, report
        assert f"PASS  call {TRIGGER_FAULT_METHOD}" in report
        assert f"PASS  call {CLEAR_FAULT_METHOD}" in report
        assert not plc.fault_active

    run(scenario)


def test_preflight_flags_a_frozen_plc() -> None:
    async def scenario(plc: VirtualPlc, port: int) -> None:
        opcua = OpcUaPlcServer(plc, "127.0.0.1", 0)  # second server with no scan loop: heartbeat never moves
        await opcua.start()
        try:
            cfg = hp.PreflightConfig(host="127.0.0.1", port=opcua.port, timeout_s=3.0, heartbeat_window_s=0.5)
            code, report = await hp.preflight(cfg)
        finally:
            await opcua.stop()
        assert code == hp.EXIT_FAIL, report
        assert "FAIL  heartbeat advancing" in report and "comms lost" in report

    run(scenario)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


def test_preflight_reports_unreachable_server() -> None:
    cfg = hp.PreflightConfig(host="127.0.0.1", port=_free_port(), timeout_s=1.0)
    code, report = asyncio.run(asyncio.wait_for(hp.preflight(cfg), timeout=30))
    assert code == hp.EXIT_ERROR
    assert "unreachable" in report


def test_cli_main_end_to_end(capsys: pytest.CaptureFixture[str]) -> None:
    async def scenario(plc: VirtualPlc, port: int) -> None:
        assert await asyncio.to_thread(hp.main, ["--host", "127.0.0.1", "--port", str(port)]) == hp.EXIT_OK

    run(scenario)
    out = capsys.readouterr().out
    assert "Optix HMI preflight @ opc.tcp://127.0.0.1:" in out and out.rstrip().endswith("RESULT: PASS")
