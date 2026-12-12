"""Container HEALTHCHECK: ``python -m citadel_hmi.healthcheck`` -> exit 0 if the console answers /healthz.

Healthy means the operator console is serving. A lost PLC link is not a container fault: the console
must stay up to show the operator "PLC COMMS LOST", so it is reported in the body but not failed on.
"""

from __future__ import annotations

import os
import sys
import urllib.request
from collections.abc import Mapping

TIMEOUT_S = 3.0


def health_url(env: Mapping[str, str]) -> str:
    return f"http://127.0.0.1:{int(env.get('HMI_PORT', '8080'))}/healthz"


def check(url: str, timeout_s: float = TIMEOUT_S) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout_s) as resp:  # fixed loopback http URL
            return int(resp.status) == 200
    except OSError:
        return False


def main() -> int:
    return 0 if check(health_url(os.environ)) else 1


if __name__ == "__main__":
    sys.exit(main())
