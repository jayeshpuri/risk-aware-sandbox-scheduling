"""Standalone runtime preflight check.

Usage:
    python preflight.py

Exits 0 only when the function image exists and the container, gVisor and
Kata runtimes all pass a smoke test.
"""

from __future__ import annotations

import json
import logging
import sys

from config import Settings
from logging_utils import setup_logging
from runtime import RuntimeUnavailable, make_runtime


def main() -> int:
    logger = setup_logging("kumo.preflight", "preflight.log")
    runtime_logger = logging.getLogger("kumo.runtime")
    runtime_logger.setLevel(logging.INFO)
    runtime_logger.handlers = logger.handlers
    runtime_logger.propagate = False
    settings = Settings()
    logger.info("preflight backend=%s image=%s runtimes=%s",
                settings.backend, settings.image, settings.level_runtimes)
    try:
        runtime = make_runtime(settings)
        result = runtime.preflight(settings.image)
        runtime.close()
    except RuntimeUnavailable as exc:
        logger.error("PREFLIGHT FAILED: %s", exc)
        print(f"PREFLIGHT FAILED: {exc}", file=sys.stderr)
        return 1
    logger.info("preflight ok: %s", result)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
