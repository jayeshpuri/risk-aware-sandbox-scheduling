#!/usr/bin/env python3
"""Bootstrap confidence intervals for the real-container measurements.

The real E1/E2 runs are small (two seeds, 60/40 benign invocations per run),
so per-1k violation rates computed from means alone are anecdotal. This script
pools the per-invocation violation indicators recorded in results/real/*.jsonl
and reports raw counts plus a 95% percentile bootstrap CI for the rate.

Usage:
    python3 bench/bootstrap_ci.py <results_dir> [<output_csv>]

Writes one row per (scenario, attack intensity, policy):
    n_invocations, violations, rate_per_1k, ci_low, ci_high
"""

import csv
import glob
import json
import os
import random
import re
import sys

N_BOOTSTRAP = 10000
CI = 95.0


def load_records(results_dir: str):
    """Yield (scenario, attack, policy, flags) per real JSONL file."""
    pattern = re.compile(r"(e[12])_([a-z0-9\-]+)_s\d+_a([0-9.]+)\.jsonl$")
    for path in sorted(glob.glob(os.path.join(results_dir, "real", "*.jsonl"))):
        m = pattern.match(os.path.basename(path))
        if not m:
            continue
        scenario, policy, attack = m.group(1), m.group(2), float(m.group(3))
        flags = []
        with open(path) as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if rec.get("error"):
                    continue
                flags.append(1 if rec.get("violation") else 0)
        if flags:
            yield scenario, attack, policy, flags


def bootstrap_ci(flags, rng):
    n = len(flags)
    rate = 1000.0 * sum(flags) / n
    stats = []
    for _ in range(N_BOOTSTRAP):
        s = sum(flags[rng.randrange(n)] for _ in range(n))
        stats.append(1000.0 * s / n)
    stats.sort()
    lo = stats[int((100.0 - CI) / 200.0 * N_BOOTSTRAP)]
    hi = stats[min(N_BOOTSTRAP - 1, int((100.0 + CI) / 200.0 * N_BOOTSTRAP))]
    return rate, lo, hi


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    results_dir = sys.argv[1]
    out_csv = sys.argv[2] if len(sys.argv) > 2 else os.path.join(
        results_dir, "real_bootstrap.csv")

    rng = random.Random(20261117)
    rows = []
    for scenario, attack, policy, flags in load_records(results_dir):
        rate, lo, hi = bootstrap_ci(flags, rng)
        rows.append({
            "scenario": scenario,
            "attack_intensity": attack,
            "policy": policy,
            "n_invocations": len(flags),
            "violations": sum(flags),
            "violations_per_1k": round(rate, 1),
            "ci95_low": round(lo, 1),
            "ci95_high": round(hi, 1),
        })

    rows.sort(key=lambda r: (r["scenario"], r["attack_intensity"],
                             -r["violations_per_1k"]))
    with open(out_csv, "w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    print(f"{'scn':<4}{'atk':>5} {'policy':<12}{'n':>4} {'viol':>5} "
          f"{'rate/1k':>9} {'95% CI':>18}")
    for r in rows:
        print(f"{r['scenario']:<4}{r['attack_intensity']:>5} "
              f"{r['policy']:<12}{r['n_invocations']:>4} "
              f"{r['violations']:>5} {r['violations_per_1k']:>9} "
              f"[{r['ci95_low']}, {r['ci95_high']}]".rjust(18))
    print(f"\nwrote {out_csv}")


if __name__ == "__main__":
    main()
