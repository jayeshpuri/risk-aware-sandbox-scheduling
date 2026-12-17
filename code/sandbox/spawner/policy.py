"""Placement policies for the real-function spawner.

The risk-aware policy mirrors the C++ Kumo scheduler:

    score(worker, level) = wr * V + wl * L + wc * C + ws * O

with a tier floor (level >= required_level(risk)), a weakest-link violation
term, warm reuse, and an adaptive risk weight.
"""

from __future__ import annotations

import hashlib
import logging
import random
from dataclasses import dataclass, field
from typing import List, Optional


logger = logging.getLogger("kumo.policy")


def required_level(risk: float, theta1: float = 0.3, theta2: float = 0.7) -> int:
    if risk < theta1:
        return 0
    if risk < theta2:
        return 1
    return 2


def normalize_policy(name: str) -> str:
    key = (name or "riskaware").strip().lower().replace("_", "-")
    aliases = {
        "risk-aware": "riskaware",
        "risk": "riskaware",
        "ours": "riskaware",
        "always-isolate": "alwaysiso",
        "always-isolation": "alwaysiso",
        "always-iso": "alwaysiso",
        "risk-static": "riskstatic",
        "static": "riskstatic",
        "segregation": "segregate",
        "segregation-only": "segregate",
        "double-dip": "double-dip",
        "doubledip": "double-dip",
        "container-only": "container",
        "open-whisk": "openwhisk",
    }
    return aliases.get(key, key)


@dataclass
class Profile:
    cold_ms: float
    warm_ms: float
    overhead_ms: float
    cost_per_ms: float


@dataclass
class Active:
    tenant: int
    function: str
    level: int
    req: int
    risk: float
    cpu: float = 0.25
    invocation_id: str = ""


@dataclass
class Idle:
    tenant: int
    function: str
    level: int


@dataclass
class WorkerState:
    id: int
    capacity_cpu: float = 4.0
    max_concurrency: int = 4
    active: List[Active] = field(default_factory=list)
    idle: List[Idle] = field(default_factory=list)

    @property
    def active_count(self) -> int:
        return len(self.active)

    @property
    def used_cpu(self) -> float:
        return sum(a.cpu for a in self.active)

    def has_capacity(self, cpu: float) -> bool:
        return (
            self.active_count < self.max_concurrency
            and self.used_cpu + cpu <= self.capacity_cpu
        )

    def warm(self, function: str, level: int) -> bool:
        return any(i.function == function and i.level == level for i in self.idle)

    def distinct_tenants(self) -> int:
        return len({a.tenant for a in self.active})


@dataclass
class PolicyContext:
    profiles: List[Profile]
    wr: float = 1000.0
    wl: float = 1.0
    wc: float = 50.0
    ws: float = 1.0
    sticky: float = 0.05
    adaptive: bool = True
    target_viol_rate: float = 0.001
    theta1: float = 0.3
    theta2: float = 0.7
    rng: random.Random = field(default_factory=random.Random)
    ewma: float = 0.0

    def req(self, risk: float) -> int:
        return required_level(risk, self.theta1, self.theta2)


@dataclass
class Decision:
    worker: int
    level: int
    warm: bool
    score: float
    unsafe: bool = False
    reason: str = ""


def _jitter(ctx: PolicyContext) -> float:
    return ctx.rng.uniform(0.0, 0.05)


def _cpu_ratio(worker: WorkerState) -> float:
    if worker.capacity_cpu <= 0:
        return 0.0
    return worker.used_cpu / worker.capacity_cpu


def _expected_violation(worker: WorkerState, spec_tenant: int,
                        level: int, req: int) -> bool:
    for a in worker.active:
        if a.tenant == spec_tenant:
            continue
        if min(level, a.level) < max(req, a.req):
            return True
    return False


def _sticky_hazard(worker: WorkerState, spec_tenant: int) -> bool:
    return any(i.tenant != spec_tenant for i in worker.idle)


def _least_loaded(workers: List[WorkerState], function: str, level: int,
                  ctx: PolicyContext, cpu: float = 0.25) -> Optional[Decision]:
    best: Optional[Decision] = None
    for w in workers:
        if not w.has_capacity(cpu):
            continue
        warm = w.warm(function, level)
        score = (0.0 if warm else 1000.0) + 100.0 * _cpu_ratio(w)
        score += w.active_count + _jitter(ctx)
        if best is None or score < best.score:
            best = Decision(w.id, level, warm, score)
    return best


def _choose_riskaware(workers: List[WorkerState], function: str,
                      tenant: int, risk: float, service_ms: float,
                      ctx: PolicyContext, cpu: float = 0.25) -> Optional[Decision]:
    req = ctx.req(risk)
    best: Optional[Decision] = None

    for w in workers:
        if not w.has_capacity(cpu):
            continue
        for level in range(req, 3):
            p = ctx.profiles[level]
            V = 1.0 if _expected_violation(w, tenant, level, req) else 0.0
            if V == 0.0 and _sticky_hazard(w, tenant):
                V += ctx.sticky

            warm = w.warm(function, level)
            start = p.warm_ms if warm else p.cold_ms
            latency = start + service_ms + p.overhead_ms
            latency += 2.0 * w.active_count + 40.0 * _cpu_ratio(w)
            cost = p.cost_per_ms * (start + service_ms + p.overhead_ms)

            score = (
                ctx.wr * V
                + ctx.wl * latency
                + ctx.wc * cost
                + ctx.ws * p.overhead_ms
                + _jitter(ctx)
            )
            if warm:
                score -= 0.01

            unsafe = V >= 0.5
            if best is None or score < best.score:
                best = Decision(w.id, level, warm, score, unsafe,
                                f"V={V:.3f}")
    if best is None:
        return None

    if ctx.adaptive:
        ctx.ewma = 0.98 * ctx.ewma + 0.02 * (1.0 if best.unsafe else 0.0)
        if ctx.ewma > ctx.target_viol_rate:
            ctx.wr = min(ctx.wr * 1.05, 10000.0)
        else:
            ctx.wr = max(ctx.wr * 0.995, 50.0)
    return best


def _choose_riskstatic(workers: List[WorkerState], function: str,
                       risk: float, ctx: PolicyContext,
                       cpu: float = 0.25) -> Optional[Decision]:
    req = ctx.req(risk)
    return _least_loaded(workers, function, req, ctx, cpu)


def _choose_alwaysiso(workers: List[WorkerState], function: str,
                      ctx: PolicyContext,
                      cpu: float = 0.25) -> Optional[Decision]:
    return _least_loaded(workers, function, 2, ctx, cpu)


def _choose_segregate(workers: List[WorkerState], function: str,
                      tenant: int, risk: float,
                      ctx: PolicyContext, cpu: float = 0.25) -> Optional[Decision]:
    req = ctx.req(risk)
    level = 0
    best: Optional[Decision] = None
    for w in workers:
        if not w.has_capacity(cpu):
            continue
        warm = w.warm(function, level)
        other_active = sum(1 for a in w.active if a.tenant != tenant)
        other_idle = 1 if _sticky_hazard(w, tenant) else 0
        score = (0.0 if warm else 1000.0) + 100.0 * _cpu_ratio(w)
        score += w.active_count
        if req > 0:
            score += 10000.0 * other_active + 200.0 * other_idle
        else:
            if any(a.tenant != tenant and a.req > 0 for a in w.active):
                score += 5000.0
        score += _jitter(ctx)
        if best is None or score < best.score:
            best = Decision(w.id, level, warm, score)
    return best


def _choose_helper(workers: List[WorkerState], function: str,
                   ctx: PolicyContext, cpu: float = 0.25) -> Optional[Decision]:
    return _least_loaded(workers, function, 0, ctx, cpu)


def _choose_container(workers: List[WorkerState], function: str,
                      ctx: PolicyContext,
                      cpu: float = 0.25) -> Optional[Decision]:
    return _least_loaded(workers, function, 0, ctx, cpu)


def _choose_openwhisk(workers: List[WorkerState], function: str,
                      ctx: PolicyContext, cpu: float = 0.25) -> Optional[Decision]:
    if not workers:
        return None
    digest = hashlib.sha256(function.encode()).digest()
    start = int.from_bytes(digest[:4], "big") % len(workers)
    for offset in range(len(workers)):
        w = workers[(start + offset) % len(workers)]
        if w.has_capacity(cpu):
            return Decision(w.id, 0, w.warm(function, 0), 0.0)
    return None


def _choose_double_dip(workers: List[WorkerState], function: str,
                       tenant: int, ctx: PolicyContext,
                       cpu: float = 0.25) -> Optional[Decision]:
    best: Optional[Decision] = None
    for w in workers:
        if not w.has_capacity(cpu):
            continue
        same = any(a.tenant == tenant for a in w.active)
        distinct = w.distinct_tenants()
        warm = w.warm(function, 0)
        score = 10000.0 * distinct
        if not same:
            score += 1000.0
        if warm:
            score -= 500.0
        score += 100.0 * _cpu_ratio(w) + w.active_count + _jitter(ctx)
        if best is None or score < best.score:
            best = Decision(w.id, 0, warm, score)
    return best


def choose(policy: str, workers: List[WorkerState], function: str,
           tenant: int, risk: float, service_ms: float,
           ctx: PolicyContext, cpu: float = 0.25) -> Optional[Decision]:
    """Return a placement decision, or None if every worker is saturated."""
    p = normalize_policy(policy)
    decision = _choose(p, workers, function, tenant, risk, service_ms, ctx, cpu)
    if decision is not None:
        logger.debug("choose policy=%s function=%s tenant=%d risk=%.3f "
                     "worker=%d level=%d warm=%s score=%.3f unsafe=%s",
                     p, function, tenant, risk, decision.worker,
                     decision.level, decision.warm, decision.score,
                     decision.unsafe)
    else:
        logger.debug("choose policy=%s function=%s tenant=%d risk=%.3f "
                     "-> no capacity", p, function, tenant, risk)
    return decision


def _choose(policy: str, workers: List[WorkerState], function: str,
            tenant: int, risk: float, service_ms: float,
            ctx: PolicyContext, cpu: float = 0.25) -> Optional[Decision]:
    p = normalize_policy(policy)
    if p == "riskaware":
        return _choose_riskaware(workers, function, tenant, risk, service_ms,
                                 ctx, cpu)
    if p == "riskstatic":
        return _choose_riskstatic(workers, function, risk, ctx, cpu)
    if p == "alwaysiso":
        return _choose_alwaysiso(workers, function, ctx, cpu)
    if p == "segregate":
        return _choose_segregate(workers, function, tenant, risk, ctx, cpu)
    if p == "helper":
        return _choose_helper(workers, function, ctx, cpu)
    if p == "openwhisk":
        return _choose_openwhisk(workers, function, ctx, cpu)
    if p == "double-dip":
        return _choose_double_dip(workers, function, tenant, ctx, cpu)
    if p == "container":
        return _choose_container(workers, function, ctx, cpu)
    if p == "random":
        candidates = [w for w in workers if w.has_capacity(cpu)]
        if not candidates:
            return None
        w = ctx.rng.choice(candidates)
        return Decision(w.id, 0, w.warm(function, 0), 0.0)
    raise ValueError(f"unknown policy: {policy}")
