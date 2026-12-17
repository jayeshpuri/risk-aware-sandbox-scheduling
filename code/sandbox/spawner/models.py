"""Request / response models for the spawner API."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class FunctionSpec(BaseModel):
    id: str
    tenant: int
    risk: float = Field(0.1, ge=0.0, le=1.0)
    mode: str = "sleep"          # sleep | cpu | io
    service_ms: float = Field(20.0, ge=0.0)
    cpu_cores: float = Field(0.25, gt=0.0)
    memory_mb: int = Field(256, gt=0)
    image: Optional[str] = None
    force_level: Optional[int] = Field(None, ge=0, le=2)


class InvokeRequest(BaseModel):
    function_id: str
    tenant: Optional[int] = None
    policy: Optional[str] = None
    count: int = Field(1, ge=1, le=1000)


class InvocationResult(BaseModel):
    invocation_id: str
    function_id: str
    tenant: int
    policy: str
    worker: int
    level: int
    level_name: str
    runtime: str
    emulated: bool
    cold: bool
    latency_ms: float
    service_ms: float
    overhead_ms: float
    cost: float
    violation: bool
    risk: float
    required_level: int
    risk_weight: float
    error: Optional[str] = None


class BenchRequest(BaseModel):
    policy: str = "riskaware"
    num_tenants: int = Field(10, ge=1, le=200)
    functions_per_tenant: int = Field(2, ge=1, le=20)
    num_workers: int = Field(4, ge=1, le=256)
    total_invocations: int = Field(200, ge=1, le=100000)
    attack_per_victim: float = Field(0.0, ge=0.0, le=100.0)
    seed: int = 1
    concurrency: int = Field(4, ge=1, le=256)
    slo_ms: Optional[float] = None
    function_mode: str = "sleep"
    service_ms: float = 20.0
    tenants: Optional[List[float]] = None
    output: Optional[str] = None


class BenchSummary(BaseModel):
    policy: str
    seed: int
    num_workers: int
    num_tenants: int
    functions_per_tenant: int
    total_invocations: int
    attack_per_victim: float
    concurrency: int
    completed: int
    dropped: int
    violations_total: int
    violations_per_1k: float
    exposed_invocations: int
    cold_count: int
    warm_count: int
    cold_rate: float
    level0_starts: int
    level1_starts: int
    level2_starts: int
    level0_cold: int
    level1_cold: int
    level2_cold: int
    level0_warm: int
    level1_warm: int
    level2_warm: int
    mean_latency_ms: float
    p95_latency_ms: float
    slo_ms: float
    slo_misses: int
    slo_miss_rate: float
    overhead_total_ms: float
    cost_total: float
    cost_per_invocation: float
    risk_wr_final: float
    elapsed_s: float
    details: Dict[str, Any] = Field(default_factory=dict)


class CalibrateRequest(BaseModel):
    levels: List[int] = Field(default_factory=lambda: [0, 1, 2])
    repeats: int = Field(5, ge=1, le=100)
    function_mode: str = "sleep"
    service_ms: float = 10.0
    output: Optional[str] = None


class CalibrationPoint(BaseModel):
    level: int
    level_name: str
    runtime: str
    cold_ms_median: float
    cold_ms_p95: float
    warm_ms_median: float
    warm_ms_p95: float
    exec_ms_median: float
    repeats: int
