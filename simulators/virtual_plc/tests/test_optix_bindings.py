"""US-402: the Optix binding checklist must cover the PLC's OPC UA contract exactly."""

from __future__ import annotations

import re
from pathlib import Path

from simulators.virtual_plc.tag_map import OPCUA_ENDPOINT_PATH, OPCUA_METHODS, OPCUA_NAMESPACE_URI, OPCUA_VARIABLES

CHECKBOX_ROW = re.compile(r"^\| \[[ xX]\] \|")
DOC = Path(__file__).resolve().parents[3] / "control-room" / "optix" / "README.md"


def _rows(text: str) -> list[list[str]]:
    """Checklist rows, ticked or not (`| [ ] |` / `| [x] |`), split into cells."""
    return [[c.strip() for c in line.strip("|").split("|")] for line in text.splitlines() if CHECKBOX_ROW.match(line)]


def test_every_variable_is_bound_with_the_right_path_type_and_access() -> None:
    rows = {r[2].strip("`"): r for r in _rows(DOC.read_text(encoding="utf-8")) if len(r) == 7}
    assert set(rows) == {v.tag for v in OPCUA_VARIABLES}
    for v in OPCUA_VARIABLES:
        _, _, _, path, dtype, access, _ = rows[v.tag]
        assert path == "/".join(v.folder), v.tag
        assert dtype == v.data_type, v.tag
        assert ("W" in access) == v.writable, v.tag


def test_every_method_is_bound_on_its_object() -> None:
    rows = {r[2].strip("`"): r for r in _rows(DOC.read_text(encoding="utf-8")) if len(r) == 5}
    assert set(rows) == {name for name, _ in OPCUA_METHODS}
    for name, folder in OPCUA_METHODS:
        assert rows[name][3] == "/".join(folder), name


def test_ticking_a_row_keeps_it_parsed() -> None:
    assert _rows("| [x] | Gauge | `CORE_TEMP_C` |\n| [ ] | Lamp | `X` |\n| Done | header |") == [
        ["[x]", "Gauge", "`CORE_TEMP_C`"],
        ["[ ]", "Lamp", "`X`"],
    ]


def test_connection_endpoints_and_namespace() -> None:
    text = DOC.read_text(encoding="utf-8")
    endpoints = set(re.findall(r"opc\.tcp://[^`\s]+", text))
    assert endpoints == {f"opc.tcp://{h}:4840{OPCUA_ENDPOINT_PATH}" for h in ("localhost", "10.10.0.10")}
    assert OPCUA_NAMESPACE_URI in text
