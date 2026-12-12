"""Web layer: HTTP parsing limits, routes, CSRF guard, command -> HTTP status mapping, static file contract.

Runs a real asyncio server on an ephemeral loopback port with a fake PLC, so no OPC UA is involved.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from importlib import resources
from typing import Any

import pytest

from citadel_hmi import http_server as hs
from citadel_hmi.app import HmiApp, command_http_status, post_allowed
from citadel_hmi.model import GAUGE_TAGS, HmiStore
from citadel_hmi.plc_link import GOOD, NOT_CONNECTED, CommandResult

ENDPOINT = "opc.tcp://plc:4840/citadel/plant"
JSON_HEADERS = {"Content-Type": "application/json"}


# --- pure parsing ------------------------------------------------------------------------------


def test_parse_head_strips_query_and_lowercases_headers() -> None:
    method, path, headers = hs.parse_head(b"GET /api/state?x=1 HTTP/1.1\r\nHost: hmi:8080\r\nX-Thing:  a b ")
    assert (method, path) == ("GET", "/api/state")
    assert headers == {"host": "hmi:8080", "x-thing": "a b"}


@pytest.mark.parametrize(
    "raw",
    [
        b"GET /\r\n",
        b"GET / HTTP/2\r\n",
        b"get / HTTP/1.1\r\n",
        b"GET http://evil/ HTTP/1.1\r\n",
        b"GET / HTTP/1.1\r\nNoColon",
        b"GET / HTTP/1.1\r\n : empty-name",
    ],
)
def test_parse_head_rejects_malformed(raw: bytes) -> None:
    with pytest.raises(hs.HttpError) as exc:
        hs.parse_head(raw)
    assert exc.value.status == 400


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({"content-length": "abc"}, 400),
        ({"content-length": "-1"}, 400),
        ({"content-length": str(hs.MAX_BODY_BYTES + 1)}, 413),
        ({"transfer-encoding": "chunked"}, 400),
    ],
)
def test_content_length_limits(headers: dict[str, str], status: int) -> None:
    with pytest.raises(hs.HttpError) as exc:
        hs.content_length(headers)
    assert exc.value.status == status


def test_render_adds_security_headers_and_length() -> None:
    raw = hs.render(hs.json_response(200, {"a": 1}))
    head, body = raw.split(b"\r\n\r\n", 1)
    assert head.startswith(b"HTTP/1.1 200 OK")
    assert b"Content-Length: 8" in head
    assert b"Content-Security-Policy: default-src 'self'" in head
    assert b"X-Frame-Options: DENY" in head
    assert b"Connection: close" in head
    assert json.loads(body) == {"a": 1}


@pytest.mark.parametrize(
    ("result", "status"),
    [
        (CommandResult(True, GOOD), 200),
        (CommandResult(False, "BadOutOfRange"), 422),
        (CommandResult(False, "BadTypeMismatch"), 422),
        (CommandResult(False, NOT_CONNECTED), 503),
        (CommandResult(False, "BadInternalError"), 502),
    ],
)
def test_command_http_status(result: CommandResult, status: int) -> None:
    assert command_http_status(result) == status


@pytest.mark.parametrize(
    ("headers", "allowed"),
    [
        ({"content-type": "application/json", "host": "hmi:8080"}, True),
        ({"content-type": "application/json; charset=utf-8", "host": "hmi:8080"}, True),
        ({"content-type": "application/json", "host": "hmi:8080", "origin": "http://hmi:8080"}, True),
        ({"content-type": "application/json", "host": "hmi:8080", "origin": "http://evil.example"}, False),
        ({"content-type": "application/json", "host": "hmi:8080", "origin": "null"}, False),
        ({"content-type": "text/plain", "host": "hmi:8080"}, False),
        ({"host": "hmi:8080"}, False),
    ],
)
def test_post_allowed(headers: dict[str, str], allowed: bool) -> None:
    assert (post_allowed(hs.Request("POST", "/api/fault/trigger", headers)) is None) is allowed


# --- live server with a fake PLC ---------------------------------------------------------------


@dataclass
class FakePlc:
    answer: CommandResult = field(default_factory=lambda: CommandResult(True, GOOD, "ok"))
    calls: list[tuple[str, Any]] = field(default_factory=list)

    async def write_setpoint(self, pct: float) -> CommandResult:
        self.calls.append(("setpoint", pct))
        return self.answer

    async def trigger_fault(self) -> CommandResult:
        self.calls.append(("trigger", None))
        return self.answer

    async def clear_fault(self) -> CommandResult:
        self.calls.append(("clear", None))
        return self.answer


@dataclass
class Reply:
    status: int
    headers: dict[str, str]
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body)


async def send_raw(port: int, data: bytes) -> Reply:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(data)
    await writer.drain()
    raw = await reader.read()
    writer.close()
    head, _, body = raw.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    headers = {k.lower(): v.strip() for k, _, v in (line.partition(":") for line in lines[1:])}
    return Reply(int(lines[0].split(" ")[1]), headers, body)


async def request(port: int, method: str, path: str, body: bytes = b"", headers: dict[str, str] | None = None) -> Reply:
    all_headers = {"Host": f"127.0.0.1:{port}", **(headers or {})}
    if body or method == "POST":
        all_headers["Content-Length"] = str(len(body))
    head = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in all_headers.items())
    return await send_raw(port, head.encode("latin-1") + b"\r\n" + body)


def with_server(test: Callable[[int, FakePlc, HmiStore], Awaitable[None]], plc: FakePlc | None = None) -> None:
    async def main() -> None:
        store = HmiStore()
        fake = plc or FakePlc()
        app = HmiApp(store, fake, ENDPOINT, clock=lambda: 0.0, comms_window_s=3.0)
        server = await hs.start_http(app, "127.0.0.1", 0)
        port = int(server.sockets[0].getsockname()[1])
        try:
            await test(port, fake, store)
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(asyncio.wait_for(main(), 20))


def test_console_page_and_assets_are_served() -> None:
    async def check(port: int, plc: FakePlc, store: HmiStore) -> None:
        page = await request(port, "GET", "/")
        assert page.status == 200
        assert page.headers["content-type"].startswith("text/html")
        assert b"CITADEL CONTROL ROOM" in page.body
        for path, ctype in (("/hmi.css", "text/css"), ("/hmi.js", "text/javascript")):
            asset = await request(port, "GET", path)
            assert asset.status == 200 and asset.headers["content-type"].startswith(ctype)

    with_server(check)


def test_state_and_health() -> None:
    async def check(port: int, plc: FakePlc, store: HmiStore) -> None:
        state = await request(port, "GET", "/api/state")
        assert state.status == 200
        assert state.headers["cache-control"] == "no-store"
        assert state.json()["endpoint"] == ENDPOINT
        assert state.json()["connected"] is False
        health = await request(port, "GET", "/healthz")
        assert health.status == 200 and health.json() == {"ok": True, "plc_connected": False}

    with_server(check)


def test_operator_actions_reach_the_plc() -> None:
    async def check(port: int, plc: FakePlc, store: HmiStore) -> None:
        sp = await request(port, "POST", "/api/setpoint", b'{"pct": 55.5}', JSON_HEADERS)
        assert sp.status == 200 and sp.json()["ok"] is True
        assert (await request(port, "POST", "/api/fault/trigger", b"{}", JSON_HEADERS)).status == 200
        assert (await request(port, "POST", "/api/fault/clear", b"", JSON_HEADERS)).status == 200
        assert plc.calls == [("setpoint", 55.5), ("trigger", None), ("clear", None)]

    with_server(check)


def test_plc_rejection_is_passed_through() -> None:
    async def check(port: int, plc: FakePlc, store: HmiStore) -> None:
        reply = await request(port, "POST", "/api/setpoint", b'{"pct": 120}', JSON_HEADERS)
        assert reply.status == 422
        assert reply.json() == {"ok": False, "status": "BadOutOfRange", "detail": "PLC rejected 120 %"}

    with_server(check, FakePlc(CommandResult(False, "BadOutOfRange", "PLC rejected 120 %")))


def test_actions_refused_without_json_or_cross_origin() -> None:
    async def check(port: int, plc: FakePlc, store: HmiStore) -> None:
        form = await request(port, "POST", "/api/fault/trigger", b"x=1", {"Content-Type": "text/plain"})
        assert form.status == 415
        cross = await request(
            port, "POST", "/api/fault/trigger", b"{}", {**JSON_HEADERS, "Origin": "http://evil.example"}
        )
        assert cross.status == 403
        bad = await request(port, "POST", "/api/setpoint", b'{"pct": "high"}', JSON_HEADERS)
        assert bad.status == 400
        assert plc.calls == []

    with_server(check)


def test_wrong_method_and_unknown_path() -> None:
    async def check(port: int, plc: FakePlc, store: HmiStore) -> None:
        assert (await request(port, "GET", "/api/fault/trigger")).status == 405
        assert (await request(port, "POST", "/api/state", b"{}", JSON_HEADERS)).status == 405
        assert (await request(port, "DELETE", "/")).status == 405
        assert (await request(port, "GET", "/../etc/passwd")).status == 404
        assert plc.calls == []

    with_server(check)


def test_oversize_and_malformed_requests_are_answered_not_crashed() -> None:
    async def check(port: int, plc: FakePlc, store: HmiStore) -> None:
        huge = b"GET / HTTP/1.1\r\nX-Pad: " + b"a" * (hs.MAX_HEAD_BYTES + 10) + b"\r\n\r\n"
        assert (await send_raw(port, huge)).status == 431
        assert (await send_raw(port, b"NONSENSE\r\n\r\n")).status == 400
        body = await request(port, "POST", "/api/setpoint", b"x" * (hs.MAX_BODY_BYTES + 1), JSON_HEADERS)
        assert body.status == 413
        # and the server still works afterwards
        assert (await request(port, "GET", "/healthz")).status == 200

    with_server(check)


def test_handler_exception_becomes_500() -> None:
    async def boom(request: hs.Request) -> hs.Response:
        raise RuntimeError("bug")

    async def main() -> None:
        server = await hs.start_http(boom, "127.0.0.1", 0)
        port = int(server.sockets[0].getsockname()[1])
        try:
            assert (await request(port, "GET", "/")).status == 500
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(asyncio.wait_for(main(), 20))


# --- static console contract -------------------------------------------------------------------

STATIC = resources.files("citadel_hmi") / "static"
HTML = (STATIC / "index.html").read_text(encoding="utf-8")
JS = (STATIC / "hmi.js").read_text(encoding="utf-8")


def test_every_element_the_script_uses_exists() -> None:
    ids = set(re.findall(r'\bid="([^"]+)"', HTML))
    used = set(re.findall(r'\$\("([^"]+)"\)', JS))
    for key in ("vault", "room"):  # built as $(`${key}-value`) etc.
        used |= {f"{key}-value", f"{key}-bar", f"{key}-lamp", f"{key}-spark"}
    assert used, "no element lookups found in hmi.js"
    assert used <= ids, f"missing in index.html: {sorted(used - ids)}"


def test_console_gauges_match_model() -> None:
    assert re.findall(r'\{ tag: "([A-Z_]+)"', JS) == list(GAUGE_TAGS)


def test_console_is_self_contained_and_csp_clean() -> None:
    # Air gap + strict CSP: no external URLs, no inline scripts, handlers or style attributes.
    for text in (HTML, JS, (STATIC / "hmi.css").read_text(encoding="utf-8")):
        urls = re.findall(r"https?://[^\s\"'`)]+", text)
        assert urls in ([], ["http://www.w3.org/2000/svg"]), urls
    assert re.findall(r"<script(?![^>]*\bsrc=)", HTML) == []
    assert " style=" not in HTML
    assert re.findall(r"\son[a-z]+=", HTML) == []
    assert 'setAttribute("style"' not in JS
