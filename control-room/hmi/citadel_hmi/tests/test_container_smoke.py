"""Smoke test against a running HMI container wired to a running plant container (CI, or by hand).

    HMI_SMOKE_URL=http://127.0.0.1:8080 pytest control-room/hmi/citadel_hmi/tests/test_container_smoke.py

Skipped unless HMI_SMOKE_URL is set. Leaves the plant as it found it: setpoint restored, fault cleared.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Any

import pytest

URL = os.environ.get("HMI_SMOKE_URL", "").rstrip("/")
pytestmark = pytest.mark.skipif(not URL, reason="HMI_SMOKE_URL not set (needs running plant + HMI containers)")


def call(method: str, path: str, payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(URL + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def wait_state(key: str, expected: Any, timeout: float = 10.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while True:
        _, state = call("GET", "/api/state")
        if state.get(key) == expected:
            return state
        assert time.monotonic() < deadline, f"{key} never became {expected!r}: {state}"
        time.sleep(0.25)


def test_console_and_live_plc_link() -> None:
    req = urllib.request.Request(URL + "/")
    with urllib.request.urlopen(req, timeout=5) as resp:
        assert resp.status == 200
        assert b"CITADEL CONTROL ROOM" in resp.read()
        assert "default-src 'self'" in resp.headers["Content-Security-Policy"]
    state = wait_state("comms_ok", True, timeout=30)
    assert state["heartbeat"] is not None
    assert all(g["value"] is not None for g in state["gauges"].values())


def test_setpoint_write_round_trip_and_rejection() -> None:
    _, state = call("GET", "/api/state")
    original = state["setpoint_pct"]
    try:
        assert call("POST", "/api/setpoint", {"pct": 55})[0] == 200
        wait_state("setpoint_pct", 55.0)
        status, reply = call("POST", "/api/setpoint", {"pct": 120})
        assert (status, reply["status"]) == (422, "BadOutOfRange")
    finally:
        call("POST", "/api/setpoint", {"pct": original})


def test_fault_methods_round_trip() -> None:
    try:
        assert call("POST", "/api/fault/trigger", {})[0] == 200
        state = wait_state("fault_active", True)
        assert "VAULT_FAULT" in [a["code"] for a in state["alarms"]]
    finally:
        assert call("POST", "/api/fault/clear", {})[0] == 200
    wait_state("fault_active", False)
