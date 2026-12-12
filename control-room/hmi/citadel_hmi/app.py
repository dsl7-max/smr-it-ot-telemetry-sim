"""HMI web routes: the console's static files, live state as JSON, and the three operator actions.

    GET  /                   console page (+ /hmi.css, /hmi.js)
    GET  /api/state          latest scan, comms status, alarms (polled by the console)
    POST /api/setpoint       {"pct": 50}  -> OPC UA write to POWER_SETPOINT_PCT
    POST /api/fault/trigger  -> OPC UA method TriggerFault on Citadel/Radiation/Vault
    POST /api/fault/clear    -> OPC UA method ClearFault
    GET  /healthz            container liveness (the web server answers; PLC state is reported, not required)

Operator actions need ``Content-Type: application/json``, and any ``Origin`` header must match ``Host``.
Browsers cannot send that cross-origin without a CORS preflight, which this server never approves, so
another web page cannot press the fault buttons. The PLC, not the HMI, enforces the setpoint range:
an out-of-range value is passed through so the console shows the PLC's own BadOutOfRange answer.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from importlib import resources
from urllib.parse import urlsplit

from citadel_hmi.http_server import Request, Response, error_response, json_response
from citadel_hmi.model import HmiStore, build_view, parse_setpoint
from citadel_hmi.plc_link import NOT_CONNECTED, CommandResult, PlcCommands

log = logging.getLogger("citadel.hmi.app")

STATIC_FILES: dict[str, tuple[str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/hmi.css": ("hmi.css", "text/css; charset=utf-8"),
    "/hmi.js": ("hmi.js", "text/javascript; charset=utf-8"),
}

# PLC status -> HTTP status for an operator action.
REJECTED_BY_PLC = frozenset({"BadOutOfRange", "BadTypeMismatch", "BadUserAccessDenied", "BadNotWritable"})


def load_static() -> dict[str, tuple[bytes, str]]:
    """Read the console files once at startup (the image filesystem is read-only anyway)."""
    root = resources.files("citadel_hmi") / "static"
    return {path: ((root / name).read_bytes(), ctype) for path, (name, ctype) in STATIC_FILES.items()}


def command_http_status(result: CommandResult) -> int:
    if result.ok:
        return 200
    if result.status == NOT_CONNECTED:
        return 503
    return 422 if result.status in REJECTED_BY_PLC else 502


def post_allowed(request: Request) -> str | None:
    """None if this POST may act on the plant, else the reason it may not."""
    ctype = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if ctype != "application/json":
        return "operator actions require Content-Type: application/json"
    origin = request.headers.get("origin")
    if origin is not None and urlsplit(origin).netloc.lower() != request.headers.get("host", "").lower():
        return "cross-origin operator actions are refused"
    return None


class HmiApp:
    def __init__(
        self,
        store: HmiStore,
        commands: PlcCommands,
        endpoint: str,
        clock: Callable[[], float],
        comms_window_s: float,
        static: dict[str, tuple[bytes, str]] | None = None,
    ) -> None:
        self._store = store
        self._commands = commands
        self._endpoint = endpoint
        self._clock = clock
        self._window = comms_window_s
        self._static = load_static() if static is None else static

    async def __call__(self, request: Request) -> Response:
        if request.path in self._static:
            if request.method != "GET":
                return error_response(405, "GET only")
            body, ctype = self._static[request.path]
            return Response(200, body, ctype)
        if request.path in ("/api/state", "/healthz"):
            if request.method != "GET":
                return error_response(405, "GET only")
            view = build_view(self._store, self._clock(), self._endpoint, self._window)
            if request.path == "/healthz":
                return json_response(200, {"ok": True, "plc_connected": view["connected"]})
            return json_response(200, view)
        if request.path in ("/api/setpoint", "/api/fault/trigger", "/api/fault/clear"):
            if request.method != "POST":
                return error_response(405, "POST only")
            if (reason := post_allowed(request)) is not None:
                return error_response(415 if "Content-Type" in reason else 403, reason)
            return await self._command(request)
        return error_response(404, "not found")

    async def _command(self, request: Request) -> Response:
        if request.path == "/api/setpoint":
            try:
                pct = parse_setpoint(request.body)
            except ValueError as exc:
                return error_response(400, str(exc))
            result = await self._commands.write_setpoint(pct)
            action = f"POWER_SETPOINT_PCT := {pct:g}"
        elif request.path == "/api/fault/trigger":
            result = await self._commands.trigger_fault()
            action = "TriggerFault()"
        else:
            result = await self._commands.clear_fault()
            action = "ClearFault()"
        log.info("operator action %s -> %s %s", action, result.status, result.detail)
        status = command_http_status(result)
        return json_response(status, {"ok": result.ok, "status": result.status, "detail": result.detail})
