"""Aggregate Kumo + spawner results into tables and plots."""

from __future__ import annotations

import argparse
import json
import logging
import os
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

from logging_utils import logs_dir_for, setup_logging


logger = logging.getLogger("kumo.bench")

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
except Exception:  # pragma: no cover - plotting is optional
    plt = None


KEY_METRICS = [
    "violations_per_1k",
    "exposed_invocations",
    "p95_latency_all",
    "mean_latency_all",
    "slo_miss_rate",
    "cold_count",
    "cost_per_invocation",
    "cost_total",
    "overhead_total",
]

REAL_METRICS = [
    "violations_per_1k",
    "exposed_invocations",
    "p95_latency_ms",
    "mean_latency_ms",
    "slo_miss_rate",
    "cold_count",
    "cost_per_invocation",
    "cost_total",
    "overhead_total_ms",
]


def _read_csv(path: Path) -> Optional[pd.DataFrame]:
    candidates = [path]
    if path.parent.name != "sim":
        candidates.append(path.parent / "sim" / path.name)
    for candidate in candidates:
        if candidate.exists() and candidate.stat().st_size > 0:
            return pd.read_csv(candidate)
    return None


def _aggregate(df: pd.DataFrame, group: List[str], metrics: List[str]) -> pd.DataFrame:
    metrics = [m for m in metrics if m in df.columns]
    grouped = df.groupby(group, dropna=False)[metrics]
    mean = grouped.mean().add_suffix("_mean")
    std = grouped.std(ddof=1).add_suffix("_std").fillna(0.0)
    return pd.concat([mean, std], axis=1).reset_index()


def _md_table(df: pd.DataFrame, columns: List[str], floatfmt: str = ".3f") -> str:
    columns = [c for c in columns if c in df.columns]
    if not columns:
        return "_no columns_"
    header = "| " + " | ".join(str(c) for c in columns) + " |"
    sep = "|" + "|".join(["---"] * len(columns)) + "|"
    rows = []
    for _, row in df.iterrows():
        cells = []
        for c in columns:
            v = row[c]
            if isinstance(v, float):
                cells.append(format(v, floatfmt))
            else:
                cells.append(str(v))
        rows.append("| " + " | ".join(cells) + " |")
    return "\n".join([header, sep, *rows])


def _plot_e2(e2: pd.DataFrame, out: Path) -> Optional[Path]:
    if plt is None or e2.empty:
        return None
    grouped = (
        e2.groupby(["scheduler", "attack_intensity"])["violations_per_1k"]
        .mean()
        .reset_index()
    )
    fig, ax = plt.subplots(figsize=(7.0, 4.2))
    for sched, sub in grouped.groupby("scheduler"):
        sub = sub.sort_values("attack_intensity")
        ax.plot(sub["attack_intensity"], sub["violations_per_1k"],
                marker="o", linewidth=1.6, label=sched)
    ax.set_xlabel("Attacker intensity (attacks per benign invocation)")
    ax.set_ylabel("Violations per 1,000 invocations")
    ax.set_yscale("symlog")
    ax.grid(True, alpha=0.3)
    ax.legend(fontsize=8, ncol=2)
    fig.tight_layout()
    path = out / "violations_vs_attack.png"
    fig.savefig(path, dpi=160)
    plt.close(fig)
    return path


def _plot_tradeoff(e1: pd.DataFrame, out: Path) -> Optional[Path]:
    if plt is None or e1.empty:
        return None
    grouped = e1.groupby("scheduler")[
        ["cost_per_invocation", "violations_per_1k", "p95_latency_all"]
    ].mean().reset_index()
    fig, ax = plt.subplots(figsize=(6.8, 4.2))
    ax.scatter(grouped["cost_per_invocation"], grouped["violations_per_1k"],
               s=grouped["p95_latency_all"].clip(lower=10) * 0.5,
               alpha=0.75)
    for _, row in grouped.iterrows():
        ax.annotate(row["scheduler"],
                    (row["cost_per_invocation"], row["violations_per_1k"]),
                    xytext=(4, 4), textcoords="offset points", fontsize=8)
    ax.set_xlabel("Cost per invocation")
    ax.set_ylabel("Violations per 1,000 invocations")
    ax.set_yscale("symlog")
    ax.grid(True, alpha=0.3)
    fig.tight_layout()
    path = out / "violation_cost_tradeoff.png"
    fig.savefig(path, dpi=160)
    plt.close(fig)
    return path


def _plot_latency(e1: pd.DataFrame, out: Path) -> Optional[Path]:
    if plt is None or e1.empty:
        return None
    grouped = e1.groupby("scheduler")["p95_latency_all"].mean().sort_values()
    fig, ax = plt.subplots(figsize=(6.8, 3.8))
    ax.barh(grouped.index, grouped.values, color="#3B6EA5")
    ax.set_xlabel("Mean p95 end-to-end latency (ms)")
    ax.grid(True, axis="x", alpha=0.3)
    fig.tight_layout()
    path = out / "p95_latency.png"
    fig.savefig(path, dpi=160)
    plt.close(fig)
    return path



def _plot_e3(e3: pd.DataFrame, out: Path) -> Optional[Path]:
    if plt is None or e3.empty:
        return None
    grouped = (
        e3.groupby(["scheduler", "num_workers"])["violations_per_1k"]
        .mean()
        .reset_index()
    )
    fig, ax = plt.subplots(figsize=(7.0, 4.2))
    for sched, sub in grouped.groupby("scheduler"):
        sub = sub.sort_values("num_workers")
        ax.plot(sub["num_workers"], sub["violations_per_1k"],
                marker="o", linewidth=1.6, label=sched)
    ax.set_xlabel("Number of workers")
    ax.set_ylabel("Violations per 1,000 invocations")
    ax.set_yscale("symlog")
    ax.grid(True, alpha=0.3)
    ax.legend(fontsize=8, ncol=2)
    fig.tight_layout()
    path = out / "violations_vs_workers.png"
    fig.savefig(path, dpi=160)
    plt.close(fig)
    return path


def _plot_e4(e4: pd.DataFrame, out: Path) -> Optional[Path]:
    if plt is None or e4.empty or "risk_wr_final" not in e4.columns:
        return None
    grouped = (
        e4.groupby("risk_wr_final")[
            ["violations_per_1k", "p95_latency_all", "cost_per_invocation"]
        ]
        .mean()
        .reset_index()
        .sort_values("risk_wr_final")
    )
    fig, ax = plt.subplots(figsize=(6.8, 4.0))
    ax.plot(grouped["risk_wr_final"], grouped["violations_per_1k"],
            marker="o", color="#3B6EA5", linewidth=1.8)
    ax.set_xscale("log")
    ax.set_yscale("symlog")
    ax.set_xlabel("Static risk weight $w_R$")
    ax.set_ylabel("Violations per 1,000 invocations")
    ax.grid(True, alpha=0.3)
    fig.tight_layout()
    path = out / "violations_vs_risk_weight.png"
    fig.savefig(path, dpi=160)
    plt.close(fig)
    return path


def _plot_e5(e5: pd.DataFrame, out: Path) -> Optional[Path]:
    if plt is None or e5.empty:
        return None
    focus = e5[e5["scheduler"] == "riskaware"]
    if focus.empty:
        focus = e5
    pivot = (
        focus.groupby(["sandbox_cold_scale", "sandbox_overhead_scale"])
        ["violations_per_1k"]
        .mean()
        .unstack("sandbox_overhead_scale")
    )
    if pivot.empty:
        return None
    fig, ax = plt.subplots(figsize=(5.8, 4.2))
    image = ax.imshow(pivot.values, aspect="auto", cmap="viridis")
    ax.set_xticks(range(len(pivot.columns)))
    ax.set_xticklabels([f"{v:g}" for v in pivot.columns])
    ax.set_yticks(range(len(pivot.index)))
    ax.set_yticklabels([f"{v:g}" for v in pivot.index])
    ax.set_xlabel("Overhead scale")
    ax.set_ylabel("Cold-start scale")
    for i in range(pivot.shape[0]):
        for j in range(pivot.shape[1]):
            value = pivot.values[i, j]
            ax.text(j, i, f"{value:.1f}", ha="center", va="center",
                    color="white", fontsize=8)
    fig.colorbar(image, ax=ax, label="Violations / 1k (riskaware)")
    fig.tight_layout()
    path = out / "e5_sensitivity.png"
    fig.savefig(path, dpi=160)
    plt.close(fig)
    return path

def summarize(results_dir: Path) -> Dict[str, str]:
    results_dir.mkdir(parents=True, exist_ok=True)
    written: Dict[str, str] = {}

    e1 = _read_csv(results_dir / "e1_schedulers.csv")
    e2 = _read_csv(results_dir / "e2_attack_sweep.csv")
    e3 = _read_csv(results_dir / "e3_cluster_sweep.csv")
    e4 = _read_csv(results_dir / "e4_weight_sweep.csv")
    e5 = _read_csv(results_dir / "e5_sensitivity.csv")
    real = _read_csv(results_dir / "real_summaries.csv")

    md_lines: List[str] = ["# Kumo benchmark summary", ""]

    if e1 is not None and not e1.empty:
        agg = _aggregate(e1, ["scheduler"], KEY_METRICS)
        path = results_dir / "summary_e1.csv"
        agg.to_csv(path, index=False)
        written["summary_e1"] = str(path)
        md_lines += ["## E1 — scheduler comparison", ""]
        md_lines.append(_md_table(
            agg,
            ["scheduler", "violations_per_1k_mean", "p95_latency_all_mean",
             "slo_miss_rate_mean", "cost_per_invocation_mean",
             "cold_count_mean"],
        ))
        md_lines.append("")

        for fn in (_plot_tradeoff, _plot_latency):
            p = fn(e1, results_dir)
            if p:
                written[fn.__name__] = str(p)

    if e2 is not None and not e2.empty:
        agg = _aggregate(e2, ["scheduler", "attack_intensity"], KEY_METRICS)
        path = results_dir / "summary_e2.csv"
        agg.to_csv(path, index=False)
        written["summary_e2"] = str(path)
        md_lines += ["## E2 — attacker-intensity sweep", ""]
        pivot = (
            e2.groupby(["scheduler", "attack_intensity"])["violations_per_1k"]
            .mean()
            .unstack("attack_intensity")
            .reset_index()
        )
        md_lines.append(_md_table(pivot, list(pivot.columns)))
        md_lines.append("")
        p = _plot_e2(e2, results_dir)
        if p:
            written["violations_vs_attack"] = str(p)

    if e3 is not None and not e3.empty:
        agg = _aggregate(e3, ["scheduler", "num_workers"], KEY_METRICS)
        path = results_dir / "summary_e3.csv"
        agg.to_csv(path, index=False)
        written["summary_e3"] = str(path)
        md_lines += ["## E3 — cluster-size sweep", ""]
        pivot = (
            e3.groupby(["scheduler", "num_workers"])["violations_per_1k"]
            .mean()
            .unstack("num_workers")
            .reset_index()
        )
        md_lines.append(_md_table(pivot, list(pivot.columns)))
        md_lines.append("")
        p3 = _plot_e3(e3, results_dir)
        if p3:
            written["violations_vs_workers"] = str(p3)

    if e4 is not None and not e4.empty:
        agg = _aggregate(e4, ["risk_wr_final"], KEY_METRICS)
        path = results_dir / "summary_e4.csv"
        agg.to_csv(path, index=False)
        written["summary_e4"] = str(path)
        md_lines += ["## E4 — static risk-weight sweep", ""]
        md_lines.append(_md_table(
            agg,
            ["risk_wr_final", "violations_per_1k_mean",
             "p95_latency_all_mean", "cost_per_invocation_mean",
             "slo_miss_rate_mean"],
        ))
        md_lines.append("")
        p4 = _plot_e4(e4, results_dir)
        if p4:
            written["violations_vs_risk_weight"] = str(p4)

    if e5 is not None and not e5.empty:
        agg = _aggregate(
            e5, ["scheduler", "sandbox_cold_scale",
                 "sandbox_overhead_scale"], KEY_METRICS)
        path = results_dir / "summary_e5.csv"
        agg.to_csv(path, index=False)
        written["summary_e5"] = str(path)
        md_lines += ["## E5 — sandbox-parameter sensitivity", ""]
        focus = e5[e5["scheduler"] == "riskaware"]
        if focus.empty:
            focus = e5
        pivot = (
            focus.groupby(["sandbox_cold_scale", "sandbox_overhead_scale"])
            ["violations_per_1k"]
            .mean()
            .unstack("sandbox_overhead_scale")
            .reset_index()
        )
        md_lines.append(_md_table(pivot, list(pivot.columns)))
        md_lines.append("")
        p5 = _plot_e5(e5, results_dir)
        if p5:
            written["e5_sensitivity"] = str(p5)

    if real is not None and not real.empty:
        real_group = ["scenario", "policy"] if "scenario" in real.columns else ["policy"]
        agg = _aggregate(real, real_group, REAL_METRICS)
        path = results_dir / "summary_real.csv"
        agg.to_csv(path, index=False)
        written["summary_real"] = str(path)
        md_lines += ["## Real Docker benchmark", ""]
        cols = list(real_group) + [
            "violations_per_1k_mean", "p95_latency_ms_mean",
            "slo_miss_rate_mean", "cold_count_mean",
            "cost_per_invocation_mean",
        ]
        md_lines.append(_md_table(agg, cols))
        md_lines.append("")

    md_path = results_dir / "summary.md"
    md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    written["summary_md"] = str(md_path)

    benchmarks = build_benchmarks(results_dir, e1, e2, e3, e4, e5, real)
    bench_path = results_dir / "Benchmarks"
    bench_path.write_text(benchmarks, encoding="utf-8")
    written["benchmarks"] = str(bench_path)
    log_copy = logs_dir_for(results_dir) / "Benchmarks"
    log_copy.parent.mkdir(parents=True, exist_ok=True)
    log_copy.write_text(benchmarks, encoding="utf-8")
    written["benchmarks_log_copy"] = str(log_copy)
    logger.info("wrote %s and %s", bench_path, log_copy)
    return written


def _mean_value(df: pd.DataFrame, column: str) -> Optional[float]:
    if df is None or df.empty or column not in df.columns:
        return None
    series = pd.to_numeric(df[column], errors="coerce").dropna()
    if series.empty:
        return None
    return float(series.mean())


def _fmt(value: Optional[float], nd: int = 3) -> str:
    if value is None:
        return "_pending_"
    return f"{value:.{nd}f}"


def _delta(sim: Optional[float], real: Optional[float], nd: int = 3) -> str:
    if sim is None or real is None:
        return "_pending_"
    diff = real - sim
    if abs(sim) > 1e-12:
        pct = 100.0 * diff / sim
        return f"{diff:+.{nd}f} ({pct:+.1f}%)"
    return f"{diff:+.{nd}f}"


def _load_calibration(results_dir: Path) -> list:
    path = results_dir / "calibration.json"
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if isinstance(raw, dict):
        return [{"level_name": k, **v} for k, v in raw.items()]
    return raw


def build_benchmarks(results_dir: Path, e1: Optional[pd.DataFrame],
                     e2: Optional[pd.DataFrame],
                     e3: Optional[pd.DataFrame] = None,
                     e4: Optional[pd.DataFrame] = None,
                     e5: Optional[pd.DataFrame] = None,
                     real: Optional[pd.DataFrame] = None) -> str:
    """Build the minimal simulator-vs-real comparison file."""
    from datetime import datetime, timezone

    calibration = _load_calibration(results_dir)
    sim = e1.copy() if e1 is not None else None
    real_e1 = None
    if real is not None and not real.empty:
        real_e1 = real.copy()
        if "scenario" in real_e1.columns:
            real_e1 = real_e1[real_e1["scenario"] == "e1"]

    policies: List[str] = []
    if sim is not None and "scheduler" in sim.columns:
        policies.extend(str(p) for p in sim["scheduler"].dropna().unique())
    if real_e1 is not None and "policy" in real_e1.columns:
        policies.extend(str(p) for p in real_e1["policy"].dropna().unique())
    policies = sorted(set(policies))

    def sim_row(policy: str) -> Optional[pd.Series]:
        if sim is None or "scheduler" not in sim.columns:
            return None
        rows = sim[sim["scheduler"] == policy]
        if rows.empty:
            return None
        numeric = rows.select_dtypes(include="number").mean()
        numeric["scheduler"] = policy
        return numeric

    def real_row(policy: str) -> Optional[pd.Series]:
        if real_e1 is None or "policy" not in real_e1.columns:
            return None
        rows = real_e1[real_e1["policy"] == policy]
        if rows.empty:
            return None
        numeric = rows.select_dtypes(include="number").mean()
        numeric["policy"] = policy
        return numeric

    focus = "riskaware" if "riskaware" in policies else (policies[0] if policies else "")
    s_focus = sim_row(focus)
    r_focus = real_row(focus)

    def sv(row, col):
        if row is None or col not in row:
            return None
        try:
            return float(row[col])
        except Exception:
            return None

    lines: List[str] = []
    lines.append("# Kumo Benchmarks")
    lines.append("")
    lines.append(f"Generated: {datetime.now(timezone.utc).isoformat()}")
    lines.append(f"Results directory: `{results_dir}`")
    lines.append("")
    lines.append("This file is generated by `bench/summarize.py`. It contains the")
    lines.append("minimal comparison of **with the simulator** (Kumo, simulated")
    lines.append("sandbox parameters) and **without the simulator** (real Docker")
    lines.append("containers on the base VM, using runc/gVisor/Kata).")
    lines.append("")
    lines.append("## 1. Minimal comparison: with and without simulator")
    lines.append("")
    lines.append("E1 workload: 20 tenants x 2 functions, 16 workers, 5 seeds,")
    lines.append("5,000 benign invocations, 1 attack per benign invocation,")
    lines.append("300 ms SLO. The focused policy is `" + focus + "`.")
    lines.append("")
    lines.append("| Metric | With simulator (Kumo) | Without simulator (real Docker) | Difference |")
    lines.append("|---|---:|---:|---:|")
    real_policy_count = None
    if real_e1 is not None and "policy" in real_e1.columns and not real_e1.empty:
        real_policy_count = len(real_e1["policy"].dropna().unique())
    lines.append("| Policies compared | " + str(len(policies)) + " | "
                 + (_fmt(float(real_policy_count), 0)
                    if real_policy_count is not None else "_pending_") + " | |")
    lines.append("| Invocations per run (mean) | "
                 + _fmt(sv(s_focus, "total_arrivals"), 1) + " | "
                 + _fmt(sv(r_focus, "completed"), 1) + " | "
                 + "_scale differs_ |")
    lines.append("| Violations / 1k | "
                 + _fmt(sv(s_focus, "violations_per_1k"), 3) + " | "
                 + _fmt(sv(r_focus, "violations_per_1k"), 3) + " | "
                 + _delta(sv(s_focus, "violations_per_1k"),
                          sv(r_focus, "violations_per_1k"), 3) + " |")
    lines.append("| p95 latency (ms) | "
                 + _fmt(sv(s_focus, "p95_latency_all"), 2) + " | "
                 + _fmt(sv(r_focus, "p95_latency_ms"), 2) + " | "
                 + _delta(sv(s_focus, "p95_latency_all"),
                          sv(r_focus, "p95_latency_ms"), 2) + " |")
    lines.append("| SLO miss rate | "
                 + _fmt(sv(s_focus, "slo_miss_rate"), 4) + " | "
                 + _fmt(sv(r_focus, "slo_miss_rate"), 4) + " | "
                 + _delta(sv(s_focus, "slo_miss_rate"),
                          sv(r_focus, "slo_miss_rate"), 4) + " |")
    sim_cold_rate = None
    if s_focus is not None:
        total = sv(s_focus, "total_arrivals")
        cold = sv(s_focus, "cold_count")
        if total and cold is not None:
            sim_cold_rate = cold / total
    lines.append("| Cold-start rate | "
                 + _fmt(sim_cold_rate, 4) + " | "
                 + _fmt(sv(r_focus, "cold_rate"), 4) + " | "
                 + _delta(sim_cold_rate, sv(r_focus, "cold_rate"), 4) + " |")
    lines.append("| Cost / invocation | "
                 + _fmt(sv(s_focus, "cost_per_invocation"), 4) + " | "
                 + _fmt(sv(r_focus, "cost_per_invocation"), 4) + " | "
                 + _delta(sv(s_focus, "cost_per_invocation"),
                          sv(r_focus, "cost_per_invocation"), 4) + " |")
    lines.append("")

    lines.append("### Per-policy E1 comparison")
    lines.append("")
    lines.append("| Policy | Sim viol/1k | Real viol/1k | Sim p95 | Real p95 | Sim cost | Real cost |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    for p in policies:
        sr = sim_row(p)
        rr = real_row(p)
        lines.append(
            f"| {p} | {_fmt(sv(sr, 'violations_per_1k'), 3)} | "
            f"{_fmt(sv(rr, 'violations_per_1k'), 3)} | "
            f"{_fmt(sv(sr, 'p95_latency_all'), 2)} | "
            f"{_fmt(sv(rr, 'p95_latency_ms'), 2)} | "
            f"{_fmt(sv(sr, 'cost_per_invocation'), 4)} | "
            f"{_fmt(sv(rr, 'cost_per_invocation'), 4)} |"
        )
    lines.append("")

    lines.append("## 2. Calibration")
    lines.append("")
    if calibration:
        lines.append("| Level | Runtime | Cold median (ms) | Cold p95 (ms) | Warm median (ms) |")
        lines.append("|---|---|---:|---:|---:|")
        for point in calibration:
            lines.append(
                f"| {point.get('level_name', '?')} | "
                f"{point.get('runtime', '?')} | "
                f"{_fmt(point.get('cold_ms_median'), 2)} | "
                f"{_fmt(point.get('cold_ms_p95'), 2)} | "
                f"{_fmt(point.get('warm_ms_median'), 2)} |"
            )
    else:
        lines.append("_pending_ (run `make calibrate` on the VM).")
    lines.append("")

    if e2 is not None and not e2.empty:
        lines.append("## 3. Attack-intensity sweep (simulator)")
        lines.append("")
        pivot = (
            e2.groupby(["scheduler", "attack_intensity"])["violations_per_1k"]
            .mean()
            .unstack("attack_intensity")
            .reset_index()
        )
        cols = ["scheduler"] + [c for c in pivot.columns if c != "scheduler"]
        lines.append("| Policy | " + " | ".join(str(c) for c in cols[1:]) + " |")
        lines.append("|---|" + "|".join(["---:"] * len(cols[1:])) + "|")
        for _, row in pivot.iterrows():
            cells = [str(row["scheduler"])]
            for c in cols[1:]:
                cells.append(_fmt(row[c], 1))
            lines.append("| " + " | ".join(cells) + " |")
        lines.append("")

    if (e3 is not None and not e3.empty) or (e4 is not None and not e4.empty) or (e5 is not None and not e5.empty):
        lines.append("## 4. Additional sweeps (E3–E5)")
        lines.append("")

    if e3 is not None and not e3.empty:
        lines.append("### E3 — cluster size (violations / 1k)")
        lines.append("")
        pivot = (
            e3.groupby(["scheduler", "num_workers"])["violations_per_1k"]
            .mean()
            .unstack("num_workers")
            .reset_index()
        )
        cols = ["scheduler"] + [c for c in pivot.columns if c != "scheduler"]
        lines.append("| Policy | " + " | ".join(f"{c:g}" for c in cols[1:]) + " |")
        lines.append("|---|" + "|".join(["---:"] * len(cols[1:])) + "|")
        for _, row in pivot.iterrows():
            cells = [str(row["scheduler"])]
            cells.extend(_fmt(row[c], 1) for c in cols[1:])
            lines.append("| " + " | ".join(cells) + " |")
        lines.append("")

    if e4 is not None and not e4.empty:
        lines.append("### E4 — static risk weight")
        lines.append("")
        agg = (
            e4.groupby("risk_wr_final")[
                ["violations_per_1k", "p95_latency_all",
                 "cost_per_invocation"]
            ]
            .mean()
            .reset_index()
            .sort_values("risk_wr_final")
        )
        lines.append("| wR | Viol./1k | p95 (ms) | Cost/inv. |")
        lines.append("|---:|---:|---:|---:|")
        for _, row in agg.iterrows():
            lines.append(
                f"| {row['risk_wr_final']:g} | "
                f"{_fmt(row['violations_per_1k'], 2)} | "
                f"{_fmt(row['p95_latency_all'], 2)} | "
                f"{_fmt(row['cost_per_invocation'], 4)} |"
            )
        lines.append("")

    if e5 is not None and not e5.empty:
        lines.append("### E5 — sandbox sensitivity (riskaware)")
        lines.append("")
        focus = e5[e5["scheduler"] == "riskaware"]
        if focus.empty:
            focus = e5
        pivot = (
            focus.groupby(["sandbox_cold_scale", "sandbox_overhead_scale"])
            ["violations_per_1k"]
            .mean()
            .unstack("sandbox_overhead_scale")
            .reset_index()
        )
        cols = ["sandbox_cold_scale"] + [
            c for c in pivot.columns if c != "sandbox_cold_scale"
        ]
        lines.append("| Cold scale | " + " | ".join(
            f"overhead {c:g}" for c in cols[1:]) + " |")
        lines.append("|---|" + "|".join(["---:"] * len(cols[1:])) + "|")
        for _, row in pivot.iterrows():
            cells = [f"{row['sandbox_cold_scale']:g}"]
            cells.extend(_fmt(row[c], 1) for c in cols[1:])
            lines.append("| " + " | ".join(cells) + " |")
        lines.append("")

    lines.append("## 5. Artifacts")
    lines.append("")
    lines.append("- Simulator E1: `sim/e1_schedulers.csv`, `sim/e1_schedulers.jsonl`")
    lines.append("- Simulator E2: `sim/e2_attack_sweep.csv`, `sim/e2_attack_sweep.jsonl`")
    lines.append("- Simulator E3: `sim/e3_cluster_sweep.csv`, `sim/e3_cluster_sweep.jsonl`")
    lines.append("- Simulator E4: `sim/e4_weight_sweep.csv`, `sim/e4_weight_sweep.jsonl`")
    lines.append("- Simulator E5: `sim/e5_sensitivity.csv`, `sim/e5_sensitivity.jsonl`")
    lines.append("- Summary tables: `summary_e1.csv` ... `summary_e5.csv`")
    lines.append("- Real runs: `real/*.jsonl`, `real_summaries.csv`")
    lines.append("- Plots: `violations_vs_attack.png`, `violations_vs_workers.png`, `violations_vs_risk_weight.png`, `e5_sensitivity.png`, `violation_cost_tradeoff.png`, `p95_latency.png`")
    lines.append("- Calibration: `calibration.json`")
    lines.append("- Logs: `../logs/` (`bench.log`, `spawner.log`, `sim/*.log`, JSONL event logs)")
    lines.append("")
    lines.append("## 6. Notes")
    lines.append("")
    lines.append("- Simulator rows use Kumo's sandbox timing parameters. When")
    lines.append("  `calibration.json` exists, `bench/run_bench.py` substitutes the")
    lines.append("  measured cold/warm values before running the simulator.")
    lines.append("- Real rows use the `spawner` service and actual Docker runtimes.")
    lines.append("  They are measured on the base VM, not in the simulator.")
    lines.append("- `_pending_` means that side has not been run yet.")
    lines.append("- The simulator E1 runs 5,000 benign invocations; the real E1")
    lines.append("  scenario uses 60 to keep the VM run bounded. Rates, latency,")
    lines.append("  SLO, cold-start rate and cost are comparable; absolute")
    lines.append("  invocation counts are not.")
    lines.append("- On the VM, run `make calibrate` and then `make bench`; the")
    lines.append("  summarizer rewrites this file with the real-container rows.")
    lines.append("- This file is intentionally short: it is the minimal comparison,")
    lines.append("  not the full experimental report.")
    lines.append("")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results-dir", default=os.getenv("KUMO_RESULTS_DIR", "/results"))
    parser.add_argument("--logs-dir", default=os.getenv("KUMO_LOGS_DIR", ""))
    args = parser.parse_args()
    results_dir = Path(args.results_dir)
    logs_dir = Path(args.logs_dir) if args.logs_dir else logs_dir_for(results_dir)
    setup_logging("kumo.bench", logs_dir, "bench.log")
    logger.info("summarize start results=%s logs=%s", results_dir, logs_dir)
    written = summarize(results_dir)
    logger.info("summarize done %s", written)
    print(json.dumps(written, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


