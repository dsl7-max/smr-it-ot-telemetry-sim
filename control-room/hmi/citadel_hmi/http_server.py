"""Minimal HTTP/1.1 server on asyncio streams (stdlib only, nothing to download into the air gap).

Deliberately small: one request per connection (``Connection: close``), bounded head and body, read
timeouts, and no keep-alive, chunked bodies or pipelining. That is all a single-screen operator console
polling a JSON endpoint needs, and it keeps the image free of a web framework's dependency tree.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from functools import partial
from typing import Any

log = logging.getLogger("citadel.hmi.http")

MAX_HEAD_BYTES = 8192
MAX_BODY_BYTES = 1024
READ_TIMEOUT_S = 5.0

REASONS: dict[int, str] = {
    200: "OK",
    400: "Bad Request",
    403: "Forbidden",
    404: "Not Found",
    405: "Method Not Allowed",
    413: "Content Too Large",
    415: "Unsupported Media Type",
    422: "Unprocessable Content",
    431: "Request Header Fields Too Large",
    500: "Internal Server Error",
    502: "Bad Gateway",
    503: "Service Unavailable",
}

# Applied to every response. The console loads only its own files: no inline script, no framing.
SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    (
        "Content-Security-Policy",
        "default-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    ),
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
    ("Cache-Control", "no-store"),
)


class HttpError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True, slots=True)
class Request:
    method: str
    path: str
    headers: Mapping[str, str]  # lower-cased names
    body: bytes = b""


@dataclass(frozen=True, slots=True)
class Response:
    status: int
    body: bytes
    content_type: str = "text/plain; charset=utf-8"
    headers: tuple[tuple[str, str], ...] = ()


Handler = Callable[[Request], Awaitable[Response]]


def json_response(status: int, payload: Any, headers: tuple[tuple[str, str], ...] = ()) -> Response:
    return Response(status, json.dumps(payload).encode("utf-8"), "application/json", headers)


def error_response(status: int, message: str) -> Response:
    return json_response(status, {"ok": False, "status": REASONS.get(status, "Error"), "detail": message})


def parse_head(raw: bytes) -> tuple[str, str, dict[str, str]]:
    """Request line + headers -> (method, path without query, lower-cased headers)."""
    text = raw.decode("latin-1")
    lines = text.split("\r\n")
    parts = lines[0].split(" ")
    if len(parts) != 3 or not parts[2].startswith("HTTP/1."):
        raise HttpError(400, "malformed request line")
    method, target, _version = parts
    if not method.isalpha() or not method.isupper() or not target.startswith("/"):
        raise HttpError(400, "malformed request line")
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if not line:
            continue
        name, sep, value = line.partition(":")
        if not sep or not name or name != name.strip():
            raise HttpError(400, "malformed header")
        headers[name.lower()] = value.strip()
    return method, target.split("?", 1)[0], headers


def content_length(headers: Mapping[str, str]) -> int:
    if "transfer-encoding" in headers:
        raise HttpError(400, "chunked bodies are not supported")
    raw = headers.get("content-length", "0")
    if not raw.isdigit():
        raise HttpError(400, "bad Content-Length")
    length = int(raw)
    if length > MAX_BODY_BYTES:
        raise HttpError(413, f"body over {MAX_BODY_BYTES} bytes")
    return length


def render(response: Response) -> bytes:
    head = [
        f"HTTP/1.1 {response.status} {REASONS.get(response.status, 'Unknown')}",
        f"Content-Type: {response.content_type}",
        f"Content-Length: {len(response.body)}",
        "Connection: close",
        *(f"{name}: {value}" for name, value in (*SECURITY_HEADERS, *response.headers)),
    ]
    return ("\r\n".join(head) + "\r\n\r\n").encode("latin-1") + response.body


async def read_request(reader: asyncio.StreamReader) -> Request:
    try:
        raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), READ_TIMEOUT_S)
    except asyncio.LimitOverrunError as exc:
        raise HttpError(431, "request head too large") from exc
    method, path, headers = parse_head(raw[:-4])
    length = content_length(headers)
    body = await asyncio.wait_for(reader.readexactly(length), READ_TIMEOUT_S) if length else b""
    return Request(method, path, headers, body)


async def _discard_unread(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """After an early error reply: send FIN, then swallow what the client is still sending.

    Closing a socket with unread input makes the OS send RST, which can destroy the error reply
    before the client reads it. Bounded in bytes and time so a slow client cannot pin the task.
    """
    with contextlib.suppress(Exception):
        if writer.can_write_eof():
            writer.write_eof()
        budget = 64 * 1024
        while budget > 0:
            chunk = await asyncio.wait_for(reader.read(min(budget, 16 * 1024)), 0.5)
            if not chunk:
                break
            budget -= len(chunk)


async def serve_connection(handler: Handler, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    rejected = False
    try:
        try:
            request = await read_request(reader)
        except HttpError as exc:
            response = error_response(exc.status, str(exc))
            rejected = True
        except (TimeoutError, asyncio.IncompleteReadError, ConnectionError):
            return  # client went away or stalled: nothing useful to answer
        else:
            try:
                response = await handler(request)
            except Exception:  # one bad request must never take the console down
                log.exception("handler failed for %s %s", request.method, request.path)
                response = error_response(500, "internal error")
        writer.write(render(response))
        with contextlib.suppress(ConnectionError):
            await writer.drain()
        if rejected:
            await _discard_unread(reader, writer)
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()


async def start_http(handler: Handler, host: str, port: int) -> asyncio.Server:
    """Listen on host:port (``port=0`` picks a free port; read it from ``server.sockets``)."""
    return await asyncio.start_server(partial(serve_connection, handler), host, port, limit=MAX_HEAD_BYTES)
