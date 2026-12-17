"""Runtime configuration for the Kumo function spawner."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Dict, List


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    return int(raw) if raw is not None and raw.strip() else default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    return float(raw) if raw is not None and raw.strip() else default


@dataclass
class Settings:
    # Docker image used for function containers.
    image: str = field(default_factory=lambda: os.getenv("KUMO_FUNCTION_IMAGE", "kumo-fn:latest"))
    backend: str = field(default_factory=lambda: os.getenv("KUMO_RUNTIME_BACKEND", "docker"))
    require_runtimes: bool = field(default_factory=lambda: _env_bool("KUMO_REQUIRE_RUNTIMES", True))

    # Logical cluster.
    num_workers: int = field(default_factory=lambda: _env_int("KUMO_NUM_WORKERS", 4))
    max_concurrency: int = field(default_factory=lambda: _env_int("KUMO_MAX_CONCURRENCY", 4))
    worker_cpu_cores: float = field(default_factory=lambda: _env_float("KUMO_WORKER_CPU", 4.0))
    idle_ms: int = field(default_factory=lambda: _env_int("KUMO_IDLE_MS", 60000))
    slo_ms: float = field(default_factory=lambda: _env_float("KUMO_SLO_MS", 300.0))

    # Default function behaviour.
    default_service_ms: float = field(default_factory=lambda: _env_float("KUMO_SERVICE_MS", 20.0))
    default_mode: str = field(default_factory=lambda: os.getenv("KUMO_FUNCTION_MODE", "sleep"))

    # Risk tiers.
    theta1: float = field(default_factory=lambda: _env_float("KUMO_THETA1", 0.3))
    theta2: float = field(default_factory=lambda: _env_float("KUMO_THETA2", 0.7))

    # Scheduler weights.
    wr: float = field(default_factory=lambda: _env_float("KUMO_WR", 1000.0))
    wl: float = field(default_factory=lambda: _env_float("KUMO_WL", 1.0))
    wc: float = field(default_factory=lambda: _env_float("KUMO_WC", 50.0))
    ws: float = field(default_factory=lambda: _env_float("KUMO_WS", 1.0))
    sticky: float = field(default_factory=lambda: _env_float("KUMO_STICKY", 0.05))
    adaptive: bool = field(default_factory=lambda: _env_bool("KUMO_ADAPTIVE", True))
    target_viol_rate: float = field(default_factory=lambda: _env_float("KUMO_TARGET_VIOL_RATE", 0.001))

    # Level profiles. Real timings are measured; these are used for scoring
    # and for the emulated fallback (when allowed).
    level_runtimes: List[str] = field(
        default_factory=lambda: [
            r.strip() for r in os.getenv(
                "KUMO_RUNTIMES", "runc,runsc,kata-runtime"
            ).split(",")
        ]
    )
    cold_ms: List[float] = field(default_factory=lambda: [100.0, 250.0, 400.0])
    warm_ms: List[float] = field(default_factory=lambda: [1.0, 5.0, 10.0])
    overhead_ms: List[float] = field(default_factory=lambda: [0.0, 3.0, 1.0])
    cost_per_ms: List[float] = field(default_factory=lambda: [0.001, 0.0014, 0.0022])

    results_dir: str = field(default_factory=lambda: os.getenv("KUMO_RESULTS_DIR", "/results"))
    bench_concurrency: int = field(default_factory=lambda: _env_int("KUMO_BENCH_CONCURRENCY", 8))
    seed: int = field(default_factory=lambda: _env_int("KUMO_SEED", 1))

    def __post_init__(self) -> None:
        if len(self.level_runtimes) != 3:
            raise ValueError(
                "KUMO_RUNTIMES must contain exactly three comma-separated "
                "runtimes: container,gVisor,Kata"
            )

    def level_name(self, level: int) -> str:
        return {0: "container", 1: "gvisor", 2: "kata"}.get(level, f"level{level}")

    def runtime_for(self, level: int) -> str:
        return self.level_runtimes[level]

    def profile(self, level: int) -> Dict[str, float]:
        return {
            "cold_ms": self.cold_ms[level],
            "warm_ms": self.warm_ms[level],
            "overhead_ms": self.overhead_ms[level],
            "cost_per_ms": self.cost_per_ms[level],
        }
