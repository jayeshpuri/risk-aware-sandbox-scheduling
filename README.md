# Risk-Aware Sandbox Scheduling

Research artifact for the paper **"Risk-Aware Sandbox Scheduling."**
[Read the preprint (PDF)](manuscript/main.pdf).

Serverless platforms pack many tenants' functions onto shared workers. The
container sandboxes that make this packing efficient also put tenants within
reach of each other. This project studies a scheduler that treats the sandbox
level — shared container, gVisor, or microVM (Kata) — as a decision variable
alongside host choice and warm reuse, using a per-function risk score and a
weakest-link co-location violation model.

## Main result

| Setting | Helper | Risk-aware | Always-isolate |
|---|---:|---:|---:|
| Calibrated simulator, violations/1k | 15,482.1 | **4.6** | 0.0 |
| Calibrated simulator, p95 latency | 630.2 ms | 565.9 ms | 6,688.8 ms |
| Real Docker, violations/1k | 1,071.4 | **264.3** | 0.0 |
| Real Docker, p95 latency | 1,200.9 ms | 7,925.7 ms | 7,971.0 ms |

The calibrated simulator reduces violations by more than three orders of
magnitude at lower latency and cost than always-isolate. Small-scale real
measurements confirm the direction (75.3% fewer violations than Helper) but
expose a latency and cost penalty the model does not capture. Closing that gap
is the main open problem.

## Repository layout

```
manuscript/     LaTeX source, compiled PDF, bibliography, TikZ figures
results/        calibration, E1–E5 summary tables, plots, raw sim/real runs,
                E6 pair diagnostic, risk-weight trajectories, bootstrap CIs
code/sandbox/   Kumo simulator extension, FastAPI spawner, benchmark harness,
                Docker Compose stack, VM setup script
```

The simulator accepts two diagnostic hooks: `KUMO_PAIR_LOG=<path>` dumps
per-tenant-pair violation counts after each run, and `KUMO_WR_LOG=<path>`
records the adaptive risk weight after every scheduling decision.
`results/configs/e6_tier_diagnostic.cfg` and the two `*_wr_trajectory.cfg`
files use them and reproduce the mechanism and weight-dynamics figures in the
paper.

## Reproducing

Simulator-only (needs a C++17 compiler and `make`):

```bash
cd code/sandbox
make          # build Kumo and the function image
make bench    # run E1–E5, rewrite results/Benchmarks
```

Real-container runs need a Linux x86_64 VM with Docker Engine, Compose v2, and
the `runsc` and `kata-runtime` runtimes; Kata also needs `/dev/kvm`. See
[`code/sandbox/README.md`](code/sandbox/README.md) for the full setup and
`code/sandbox/vm_setup_arch.sh` for automated Arch Linux bootstrap.

The manuscript is built with Tectonic or pdfLaTeX:

```bash
cd manuscript
tectonic -X compile main.tex
```

## Citation

```bibtex
@misc{puri2026riskaware,
  title  = {Risk-Aware Sandbox Scheduling},
  author = {Puri, Jayesh},
  year   = {2026},
  url    = {https://github.com/jayeshpuri/risk-aware-sandbox-scheduling}
}
```

## License

GPL-3.0. See [LICENSE](LICENSE).
