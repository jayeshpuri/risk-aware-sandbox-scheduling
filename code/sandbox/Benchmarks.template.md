# Kumo Benchmarks

Generated: `{{GENERATED_AT}}`
Results directory: `{{RESULTS_DIR}}`
Mode: `{{MODE}}` (simulator-only / simulator + real)
Calibration: `{{CALIBRATION_STATUS}}`

This is the generic template. `bench/summarize.py` fills the same sections and
writes the concrete results to `results/Benchmarks`. Keep this template short
and stable; add experiment-specific detail to `summary.md`.

## 1. Minimal comparison: with and without simulator

The simulator is Kumo with simulated sandbox parameters. "Without simulator"
means real Docker containers on the base VM using `runc`, `runsc` (gVisor) and
`kata-runtime` (Kata).

| Metric | With simulator (Kumo) | Without simulator (real Docker) | Difference |
|---|---:|---:|---:|
| Policies compared | `{{SIM_POLICY_COUNT}}` | `{{REAL_POLICY_COUNT}}` | |
| Invocations per run (mean) | `{{SIM_INVOCATIONS}}` | `{{REAL_INVOCATIONS}}` | scale differs |
| Violations / 1k | `{{SIM_VIOLATIONS_PER_1K}}` | `{{REAL_VIOLATIONS_PER_1K}}` | `{{DELTA_VIOLATIONS}}` |
| p95 latency (ms) | `{{SIM_P95_MS}}` | `{{REAL_P95_MS}}` | `{{DELTA_P95}}` |
| SLO miss rate | `{{SIM_SLO_MISS_RATE}}` | `{{REAL_SLO_MISS_RATE}}` | `{{DELTA_SLO}}` |
| Cold-start rate | `{{SIM_COLD_RATE}}` | `{{REAL_COLD_RATE}}` | `{{DELTA_COLD}}` |
| Cost / invocation | `{{SIM_COST}}` | `{{REAL_COST}}` | `{{DELTA_COST}}` |

Focused policy: `{{FOCUS_POLICY}}`.

### Per-policy E1 comparison

| Policy | Sim viol/1k | Real viol/1k | Sim p95 | Real p95 | Sim cost | Real cost |
|---|---:|---:|---:|---:|---:|---:|
| `{{POLICY}}` | `{{SIM_VIOL}}` | `{{REAL_VIOL}}` | `{{SIM_P95}}` | `{{REAL_P95}}` | `{{SIM_COST}}` | `{{REAL_COST}}` |

## 2. Calibration

| Level | Runtime | Cold median (ms) | Cold p95 (ms) | Warm median (ms) |
|---|---|---:|---:|---:|
| `{{LEVEL}}` | `{{RUNTIME}}` | `{{COLD_MEDIAN}}` | `{{COLD_P95}}` | `{{WARM_MEDIAN}}` |

If calibration is missing, the simulator uses its configured default values
and the real spawner uses the same defaults for policy scoring.

## 3. Attack-intensity sweep (simulator)

| Policy | 0 | 1 | 5 | 10 |
|---|---:|---:|---:|---:|
| `{{POLICY}}` | `{{VIOL_0}}` | `{{VIOL_1}}` | `{{VIOL_5}}` | `{{VIOL_10}}` |

## 4. Additional sweeps (E3–E5)

### E3 — cluster size (violations / 1k)

| Policy | 8 workers | 16 workers | 32 workers | 64 workers |
|---|---:|---:|---:|---:|
| `{{POLICY}}` | `{{E3_W8}}` | `{{E3_W16}}` | `{{E3_W32}}` | `{{E3_W64}}` |

### E4 — static risk weight

| wR | Viol./1k | p95 (ms) | Cost/inv. |
|---:|---:|---:|---:|
| `{{WR}}` | `{{E4_VIOL}}` | `{{E4_P95}}` | `{{E4_COST}}` |

### E5 — sandbox sensitivity (riskaware)

| Cold scale | overhead 0.5 | overhead 1 | overhead 2 |
|---|---:|---:|---:|
| `{{COLD_SCALE}}` | `{{E5_OH05}}` | `{{E5_OH1}}` | `{{E5_OH2}}` |

## 5. Artifacts

- Simulator E1: `sim/e1_schedulers.csv`, `sim/e1_schedulers.jsonl`
- Simulator E2: `sim/e2_attack_sweep.csv`, `sim/e2_attack_sweep.jsonl`
- Simulator E3: `sim/e3_cluster_sweep.csv`, `sim/e3_cluster_sweep.jsonl`
- Simulator E4: `sim/e4_weight_sweep.csv`, `sim/e4_weight_sweep.jsonl`
- Simulator E5: `sim/e5_sensitivity.csv`, `sim/e5_sensitivity.jsonl`
- Summary tables: `summary_e1.csv` ... `summary_e5.csv`
- Real runs: `real/*.jsonl`, `real_summaries.csv`
- Plots: `violations_vs_attack.png`, `violations_vs_workers.png`, `violations_vs_risk_weight.png`, `e5_sensitivity.png`, `violation_cost_tradeoff.png`, `p95_latency.png`
- Calibration: `calibration.json`
- Logs: `../logs/` (`bench.log`, `spawner.log`, `sim/*.log`, JSONL event logs)

## 6. Notes

- `_pending_` means that side has not been run yet.
- Simulator E1 uses 5,000 benign invocations; the real E1 scenario uses 60 to
  keep the VM run bounded. Rates, latency, SLO, cold-start rate and cost are
  comparable; absolute invocation counts are not.
- Simulator numbers use Kumo timing parameters; when `calibration.json` exists,
  the measured cold/warm values are substituted before the simulator run.
- Real numbers are measured on the base VM with actual Docker runtimes.
- On the VM, run `make calibrate` and then `make bench`; the summarizer rewrites
  `results/Benchmarks` with the real-container rows.
