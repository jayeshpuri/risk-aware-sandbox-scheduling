"""Measure real cold/warm timings and write results/calibration.json."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import json

from logging_utils import logs_dir_for, setup_logging

import requests


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--spawner-url", default=os.getenv("KUMO_SPAWNER_URL", "http://spawner:8080"))
    parser.add_argument("--results-dir", default=os.getenv("KUMO_RESULTS_DIR", "/results"))
    parser.add_argument("--logs-dir", default=os.getenv("KUMO_LOGS_DIR", ""))
    parser.add_argument("--repeats", type=int, default=10)
    parser.add_argument("--service-ms", type=float, default=10.0)
    parser.add_argument("--mode", default="sleep", choices=["sleep", "cpu", "io"])
    args = parser.parse_args()

    results_dir = Path(args.results_dir)
    results_dir.mkdir(parents=True, exist_ok=True)
    logs_dir = Path(args.logs_dir) if args.logs_dir else logs_dir_for(results_dir)
    logger = setup_logging("kumo.calibrate", logs_dir, "calibrate.log")
    output = str(results_dir / "calibration.json")

    payload = {
        "levels": [0, 1, 2],
        "repeats": args.repeats,
        "function_mode": args.mode,
        "service_ms": args.service_ms,
        "output": output,
    }
    logger.info("calibrate request url=%s payload=%s", args.spawner_url,
                json.dumps(payload, sort_keys=True))
    print(f"[calibrate] POST {args.spawner_url}/v1/calibrate")
    resp = requests.post(f"{args.spawner_url}/v1/calibrate", json=payload, timeout=900)
    logger.info("calibrate response status=%s body=%s", resp.status_code,
                resp.text[:4000])
    resp.raise_for_status()
    points = resp.json()

    print(f"{'level':<10} {'runtime':<14} {'cold_med':>10} {'cold_p95':>10} {'warm_med':>10}")
    for p in points:
        print(f"{p['level_name']:<10} {p['runtime']:<14} "
              f"{p['cold_ms_median']:10.1f} {p['cold_ms_p95']:10.1f} "
              f"{p['warm_ms_median']:10.1f}")
    print(f"[calibrate] wrote {output}")
    logger.info("calibrate wrote %s points=%d", output, len(points))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
