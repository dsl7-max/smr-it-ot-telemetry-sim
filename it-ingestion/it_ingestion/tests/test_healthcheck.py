from __future__ import annotations

import time
from pathlib import Path

from it_ingestion.healthcheck import is_healthy, touch


def test_heartbeat_file(tmp_path: Path) -> None:
    env = {"HEALTH_FILE": str(tmp_path / "healthy"), "HEALTH_MAX_AGE_S": "30"}
    assert not is_healthy(env, time.time())  # never touched
    touch(env)
    assert is_healthy(env, time.time())
    assert not is_healthy(env, time.time() + 31)  # stale
    assert not is_healthy({}, time.time())
    touch({})  # no-op without HEALTH_FILE
