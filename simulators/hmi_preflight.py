"""HMI preflight: check the Virtual PLC's OPC UA server exactly as the Optix HMI will use it (US-402).

    python -m simulators.hmi_preflight --host localhost
    python -m simulators.hmi_preflight --host 10.10.0.10 --exercise-fault

Walks the binding checklist in control-room/optix/README.md from the client side:
every variable resolved by browse path (as Optix Browse/import does), with the right data type and
write access; the setpoint write path (same-value write accepted, out-of-range write answered with
BadOutOfRange and nothing changed); the heartbeat advancing inside the HMI's 3 s comms-lost window;
and both fault methods present. --exercise-fault also calls TriggerFault then ClearFault.

Run it before opening Optix: if it passes and Optix cannot bind, the problem is in the Optix project.
Exit codes: 0 = all checks pass, 1 = a check failed, 2 = connection/protocol error.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass

from asyncua import Client, Node, ua

from simulators.virtual_plc.tag_map import (
    CLEAR_FAULT_METHOD,
    FAULT_TRIGGER,
    OPCUA_BOOLEAN,
    OPCUA_DOUBLE,
    OPCUA_ENDPOINT_PATH,
    OPCUA_INT32,
    OPCUA_METHODS,
    OPCUA_NAMESPACE_URI,
    OPCUA_VARIABLES,
    PLC_HEARTBEAT_COUNT,
    POWER_SETPOINT_MAX_PCT,
    POWER_SETPOINT_PCT,
    TRIGGER_FAULT_METHOD,
    VAULT_FOLDER,
    OpcUaVariable,
)

DEFAULT_HOST = "localhost"
DEFAULT_OPCUA_PORT = 4840
HEARTBEAT_WINDOW_S = 3.0  # matches the HMI's "comms OK" lamp rule in the binding checklist
POLL_S = 0.1
SESSION_TIMEOUT_MS = 60_000
OUT_OF_RANGE_PCT = POWER_SETPOINT_MAX_PCT + 20.0

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_ERROR = 2

DATA_TYPE_IDS: dict[str, int] = {
    OPCUA_DOUBLE: ua.ObjectIds.Double,
    OPCUA_INT32: ua.ObjectIds.Int32,
    OPCUA_BOOLEAN: ua.ObjectIds.Boolean,
}


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    ok: bool
    detail: str = ""


@dataclass(frozen=True, slots=True)
class PreflightConfig:
    host: str = DEFAULT_HOST
    port: int = DEFAULT_OPCUA_PORT
    exercise_fault: bool = False
    timeout_s: float = 5.0
    heartbeat_window_s: float = HEARTBEAT_WINDOW_S

    @property
    def endpoint(self) -> str:
        return f"opc.tcp://{self.host}:{self.port}{OPCUA_ENDPOINT_PATH}"


# --- pure helpers ------------------------------------------------------------------------------


def browse_path(folder: Sequence[str], name: str, ns: int) -> list[str]:
    """Qualified browse path below Objects, e.g. ['2:Citadel', '2:Reactor', '2:CORE_TEMP_C']."""
    return [f"{ns}:{part}" for part in (*folder, name)]


def variable_check(
    var: OpcUaVariable, node_id: ua.NodeId, ns: int, data_type: ua.NodeId, writable: bool, status: ua.StatusCode
) -> Check:
    """Judge one resolved variable against the tag map (NodeId, data type, access, readable)."""
    problems: list[str] = []
    if node_id != ua.NodeId(var.node_id, ns):
        problems.append(f"NodeId {node_id.to_string()} (want ns={ns};s={var.node_id})")
    if data_type != ua.NodeId(DATA_TYPE_IDS[var.data_type]):
        problems.append(f"DataType {data_type.to_string()} (want {var.data_type})")
    if writable != var.writable:
        problems.append(f"{'writable' if writable else 'read-only'} (want {'R/W' if var.writable else 'R'})")
    if not status.is_good():
        problems.append(f"read status {status.name}")
    access = "R/W" if writable else "R"
    detail = "; ".join(problems) if problems else f"{'/'.join(var.folder)} {var.data_type} {access}"
    return Check(f"bind {var.tag}", not problems, detail)


def format_report(checks: Sequence[Check], header: str) -> str:
    width = max((len(c.name) for c in checks), default=0)
    lines = [header]
    lines += [f"{'PASS' if c.ok else 'FAIL'}  {c.name:<{width}}  {c.detail}".rstrip() for c in checks]
    failed = sum(not c.ok for c in checks)
    lines.append("RESULT: PASS" if not failed else f"RESULT: FAIL ({failed} of {len(checks)} checks)")
    return "\n".join(lines)


def verdict(checks: Sequence[Check]) -> int:
    return EXIT_OK if all(c.ok for c in checks) else EXIT_FAIL


# --- checks against a live server --------------------------------------------------------------


async def _resolve(client: Client, path: list[str]) -> Node | None:
    try:
        return await client.nodes.objects.get_child(path)
    except ua.UaStatusCodeError:
        return None


async def check_variables(client: Client, ns: int) -> tuple[list[Check], dict[str, Node]]:
    checks: list[Check] = []
    nodes: dict[str, Node] = {}
    for var in OPCUA_VARIABLES:
        node = await _resolve(client, browse_path(var.folder, var.tag, ns))
        if node is None:
            checks.append(Check(f"bind {var.tag}", False, f"browse path {'/'.join(var.folder)} not found"))
            continue
        nodes[var.tag] = node
        data_type = await node.read_data_type()
        writable = ua.AccessLevel.CurrentWrite in await node.get_user_access_level()
        dv = await node.read_data_value(raise_on_bad_status=False)
        checks.append(variable_check(var, node.nodeid, ns, data_type, writable, dv.StatusCode or ua.StatusCode()))
    return checks, nodes


async def check_methods(client: Client, ns: int) -> list[Check]:
    checks: list[Check] = []
    for name, folder in OPCUA_METHODS:
        node = await _resolve(client, browse_path(folder, name, ns))
        if node is None:
            checks.append(Check(f"method {name}", False, f"not found on {'/'.join(folder)}"))
        elif (cls := await node.read_node_class()) != ua.NodeClass.Method:
            checks.append(Check(f"method {name}", False, f"node class {cls.name}"))
        else:
            checks.append(Check(f"method {name}", True, f"on {'/'.join(folder)}"))
    return checks


async def check_heartbeat(node: Node, window_s: float) -> Check:
    first = await node.read_value()
    deadline = time.monotonic() + window_s
    while time.monotonic() < deadline:
        await asyncio.sleep(POLL_S)
        if (now := await node.read_value()) != first:
            return Check("heartbeat advancing", True, f"{first} -> {now}")
    return Check("heartbeat advancing", False, f"stuck at {first} for {window_s:.0f} s (HMI would show comms lost)")


async def _write_setpoint(node: Node, value: float) -> ua.StatusCode:
    try:
        await node.write_value(ua.DataValue(ua.Variant(value, ua.VariantType.Double)))
    except ua.UaStatusCodeError as exc:
        return ua.StatusCode(exc.code)
    return ua.StatusCode(ua.StatusCodes.Good)


async def check_setpoint(node: Node) -> list[Check]:
    """Non-disruptive: writes the current setpoint back, then an out-of-range value that must bounce."""
    original = float(await node.read_value())
    status = await _write_setpoint(node, original)
    same = Check("setpoint write accepted", status.is_good(), f"{original:.1f} % written back: {status.name}")

    status = await _write_setpoint(node, OUT_OF_RANGE_PCT)
    after = float(await node.read_value())
    bounced = status.value == ua.StatusCodes.BadOutOfRange and after == original
    rejected = Check(
        "setpoint out-of-range rejected",
        bounced,
        f"{OUT_OF_RANGE_PCT:.0f} % -> {status.name}, setpoint now {after:.1f} %",
    )
    return [same, rejected]


async def _wait_for(predicate: Callable[[], Awaitable[bool]], window_s: float) -> bool:
    deadline = time.monotonic() + window_s
    while time.monotonic() < deadline:
        if await predicate():
            return True
        await asyncio.sleep(POLL_S)
    return await predicate()


async def check_fault_methods(client: Client, ns: int, fault: Node, window_s: float) -> list[Check]:
    vault = await client.nodes.objects.get_child([f"{ns}:{p}" for p in VAULT_FOLDER])

    async def fault_is(expected: bool) -> bool:
        return bool(await fault.read_value()) is expected

    level = float(await vault.call_method(f"{ns}:{TRIGGER_FAULT_METHOD}"))
    on = await _wait_for(lambda: fault_is(True), window_s)
    await vault.call_method(f"{ns}:{CLEAR_FAULT_METHOD}")
    off = await _wait_for(lambda: fault_is(False), window_s)
    return [
        Check(
            f"call {TRIGGER_FAULT_METHOD}",
            on,
            f"level {level:.1f} uSv/h, {FAULT_TRIGGER} {'ON' if on else 'stayed off'}",
        ),
        Check(f"call {CLEAR_FAULT_METHOD}", off, f"{FAULT_TRIGGER} {'off' if off else 'stayed ON'}"),
    ]


async def preflight(config: PreflightConfig) -> tuple[int, str]:
    """Run every check; returns (exit code, report). Never raises for an unreachable server."""
    client = Client(config.endpoint, timeout=config.timeout_s)
    client.session_timeout = SESSION_TIMEOUT_MS
    try:
        await client.connect()
    except (TimeoutError, OSError, ua.UaError) as exc:
        return EXIT_ERROR, f"RESULT: ERROR OPC UA {config.endpoint} unreachable: {exc!r}"
    try:
        try:
            ns = await client.get_namespace_index(OPCUA_NAMESPACE_URI)
        except ValueError:
            return EXIT_ERROR, f"RESULT: ERROR namespace {OPCUA_NAMESPACE_URI} not on {config.endpoint}"
        checks, nodes = await check_variables(client, ns)
        checks += await check_methods(client, ns)
        if PLC_HEARTBEAT_COUNT in nodes:
            checks.append(await check_heartbeat(nodes[PLC_HEARTBEAT_COUNT], config.heartbeat_window_s))
        if POWER_SETPOINT_PCT in nodes:
            checks += await check_setpoint(nodes[POWER_SETPOINT_PCT])
        if config.exercise_fault and FAULT_TRIGGER in nodes:
            checks += await check_fault_methods(client, ns, nodes[FAULT_TRIGGER], config.heartbeat_window_s)
        header = f"Optix HMI preflight @ {config.endpoint}  (namespace {OPCUA_NAMESPACE_URI} = ns={ns})"
        return verdict(checks), format_report(checks, header)
    except (TimeoutError, ua.UaError, ConnectionError) as exc:
        return EXIT_ERROR, f"RESULT: ERROR {exc!r}"
    finally:
        await client.disconnect()


# --- CLI ---------------------------------------------------------------------------------------


def parse_args(argv: Sequence[str] | None, env: Mapping[str, str]) -> PreflightConfig:
    parser = argparse.ArgumentParser(prog="python -m simulators.hmi_preflight", description=__doc__.split("\n")[0])
    parser.add_argument(
        "--host", default=env.get("PLANT_HOST", DEFAULT_HOST), help="plant PLC host (default: $PLANT_HOST or localhost)"
    )
    parser.add_argument("--port", type=int, default=DEFAULT_OPCUA_PORT, help="OPC UA port (default 4840)")
    parser.add_argument(
        "--exercise-fault",
        action="store_true",
        help="also call TriggerFault then ClearFault (leaves the fault cleared)",
    )
    parser.add_argument("--timeout", type=float, default=5.0, help="per-request timeout, seconds")
    args = parser.parse_args(argv)
    return PreflightConfig(host=args.host, port=args.port, exercise_fault=args.exercise_fault, timeout_s=args.timeout)


def main(argv: Sequence[str] | None = None) -> int:
    code, report = asyncio.run(preflight(parse_args(argv, os.environ)))
    print(report)
    return code


if __name__ == "__main__":
    sys.exit(main())
