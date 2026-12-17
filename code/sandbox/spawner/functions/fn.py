#!/usr/bin/env python3
"""Tiny function workload used by the Kumo spawner benchmark.

The container idles; the spawner measures cold start by creating/starting it
and measures execution by running this script through `docker exec`.
"""

import argparse
import hashlib
import json
import os
import tempfile
import time


def work_sleep(ms: float) -> None:
    time.sleep(max(ms, 0.0) / 1000.0)


def work_cpu(ms: float) -> None:
    deadline = time.perf_counter() + max(ms, 0.0) / 1000.0
    digest = b"kumo"
    while time.perf_counter() < deadline:
        digest = hashlib.sha256(digest).digest()


def work_io(ms: float) -> None:
    deadline = time.perf_counter() + max(ms, 0.0) / 1000.0
    with tempfile.NamedTemporaryFile(delete=False) as fh:
        path = fh.name
    try:
        while time.perf_counter() < deadline:
            with open(path, "wb") as fh:
                fh.write(os.urandom(64 * 1024))
            with open(path, "rb") as fh:
                fh.read()
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["sleep", "cpu", "io"], default="sleep")
    parser.add_argument("--ms", type=float, default=20.0)
    args = parser.parse_args()

    start = time.perf_counter()
    if args.mode == "sleep":
        work_sleep(args.ms)
    elif args.mode == "cpu":
        work_cpu(args.ms)
    else:
        work_io(args.ms)
    elapsed = (time.perf_counter() - start) * 1000.0
    print(json.dumps({"mode": args.mode, "requested_ms": args.ms,
                      "actual_ms": elapsed}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
