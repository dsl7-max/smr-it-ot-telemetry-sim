"""Container liveness via a heartbeat file (no network listener to probe).

The service touches ``HEALTH_FILE`` while it is doing its job; the image HEALTHCHECK runs
``python -m it_ingestion.healthcheck``, which fails if the file is missing or older than ``HEALTH_MAX_AGE_S``.
Outside a container ``HEALTH_FILE`` is unset and touching is a no-op.
"""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Mapping
from pathlib import Path

DEFAULT_MAX_AGE_S = 30.0


def touch(env: Mapping[str, str] = os.environ) -> None:
    path = env.get("HEALTH_FILE", "")
    if path:
        Path(path).touch()


def is_healthy(env: Mapping[str, str], now: float) -> bool:
    path = env.get("HEALTH_FILE", "")
    if not path:
        return False
    try:
        age = now - Path(path).stat().st_mtime
    except OSError:
        return False
    return age <= float(env.get("HEALTH_MAX_AGE_S", DEFAULT_MAX_AGE_S))


def main() -> int:
    return 0 if is_healthy(os.environ, time.time()) else 1


if __name__ == "__main__":
    sys.exit(main())
