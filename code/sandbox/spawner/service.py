"""Spawner service: function registry, warm pool, policies, metrics."""

from __future__ import annotations

import json
import logging
import os
import random
import statistics
import threading
import time
import uuid
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from config import Settings
from models import (
    BenchRequest,
    BenchSummary,
    CalibrateRequest,
    CalibrationPoint,
    FunctionSpec,
    InvocationResult,
)
from policy import (
    Active,
    Decision,
    Idle,
    PolicyContext,
    Profile,
    WorkerState,
    choose,
    normalize_policy,
    required_level,
)
from runtime import ContainerHandle, make_runtime


logger = logging.getLogger("kumo.service")
invocation_logger = logging.getLogger("kumo.invocations")
bench_logger = logging.getLogger("kumo.bench_summaries")
calibration_logger = logging.getLogger("kumo.calibration")


class SaturatedError(RuntimeError):
    """No logical worker has room for another invocation."""


class SpawnError(RuntimeError):
    """The function container could not be started or executed."""


@dataclass
class ContainerRecord:
    handle: ContainerHandle
    worker: int
    tenant: int
    function: str
    level: int
    last_used: float

    def to_idle(self) -> Idle:
        return Idle(self.tenant, self.function, self.level)


def _p95(values: List[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(int(0.95 * (len(ordered) - 1)), len(ordered) - 1)
    return ordered[idx]


def _median(values: List[float]) -> float:
    return statistics.median(values) if values else 0.0


def _ensure_parent(path: str) -> None:
    if not path:
        return
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)


class SpawnerService:
    def __init__(self, settings: Settings, runtime=None):
        self.settings = settings
        self.runtime = runtime or make_runtime(settings)
        self.lock = threading.RLock()

        profiles = [
            Profile(
                cold_ms=settings.cold_ms[i],
                warm_ms=settings.warm_ms[i],
                overhead_ms=settings.overhead_ms[i],
                cost_per_ms=settings.cost_per_ms[i],
            )
            for i in range(3)
        ]
        self.ctx = PolicyContext(
            profiles=profiles,
            wr=settings.wr,
            wl=settings.wl,
            wc=settings.wc,
            ws=settings.ws,
            sticky=settings.sticky,
            adaptive=settings.adaptive,
            target_viol_rate=settings.target_viol_rate,
            theta1=settings.theta1,
            theta2=settings.theta2,
            rng=random.Random(settings.seed),
        )

        self.functions: Dict[str, FunctionSpec] = {}
        self.worker_ids: List[int] = list(range(settings.num_workers))
        self.active_by_worker: Dict[int, Dict[str, Active]] = {
            wid: {} for wid in self.worker_ids
        }
        self.pool: Dict[Tuple[int, str, int], List[ContainerRecord]] = defaultdict(list)

        self.started = 0
        self.completed = 0
        self.dropped = 0
        self.cold_count = 0
        self.warm_count = 0
        self.level_starts = [0, 0, 0]
        self.level_cold = [0, 0, 0]
        self.level_warm = [0, 0, 0]
        self.violations = 0
        self.exposed: set[str] = set()
        self.latencies: List[float] = []
        self.slo_misses = 0
        self.overhead_total = 0.0
        self.cost_total = 0.0

        self._last_preflight: Optional[Dict[str, Any]] = None
        logger.info("service initialised workers=%d max_concurrency=%d "
                    "image=%s backend=%s",
                    len(self.worker_ids), settings.max_concurrency,
                    settings.image, settings.backend)

    # ------------------------------------------------------------------
    # Lifecycle / registration
    # ------------------------------------------------------------------
    def preflight(self) -> Dict[str, Any]:
        logger.info("running runtime preflight")
        result = self.runtime.preflight(self.settings.image)
        self._last_preflight = result
        logger.info("runtime preflight ok")
        return result

    def register_function(self, spec: FunctionSpec) -> FunctionSpec:
        with self.lock:
            self.functions[spec.id] = spec
        logger.debug("registered function=%s tenant=%d risk=%.3f mode=%s "
                     "service_ms=%.1f force_level=%s",
                     spec.id, spec.tenant, spec.risk, spec.mode,
                     spec.service_ms, spec.force_level)
        return spec

    def get_function(self, function_id: str) -> FunctionSpec:
        with self.lock:
            spec = self.functions.get(function_id)
        if spec is None:
            raise KeyError(f"unknown function: {function_id}")
        return spec

    def list_functions(self) -> List[FunctionSpec]:
        with self.lock:
            return list(self.functions.values())

    def set_num_workers(self, n: int) -> None:
        if n < 1:
            raise ValueError("num_workers must be >= 1")
        with self.lock:
            if n == len(self.worker_ids):
                return
            if any(self.active_by_worker[wid] for wid in self.worker_ids):
                raise RuntimeError("cannot resize workers while invocations are active")
            for records in list(self.pool.values()):
                for rec in records:
                    self.runtime.remove(rec.handle)
            self.pool.clear()
            self.worker_ids = list(range(n))
            self.active_by_worker = {wid: {} for wid in self.worker_ids}
            self.settings.num_workers = n
            logger.info("resized logical workers to %d", n)

    def reset_run(self) -> None:
        """Clear the warm pool and per-run counters before a benchmark.

        Each (policy, seed) pair must start from a clean platform, otherwise
        warm containers from the previous run contaminate cold-start and
        latency measurements.
        """
        with self.lock:
            if any(self.active_by_worker[wid] for wid in self.worker_ids):
                raise RuntimeError("cannot reset while invocations are active")
            for records in list(self.pool.values()):
                for rec in records:
                    self.runtime.remove(rec.handle)
            self.pool.clear()

            self.started = 0
            self.completed = 0
            self.dropped = 0
            self.cold_count = 0
            self.warm_count = 0
            self.level_starts = [0, 0, 0]
            self.level_cold = [0, 0, 0]
            self.level_warm = [0, 0, 0]
            self.violations = 0
            self.exposed = set()
            self.latencies = []
            self.slo_misses = 0
            self.overhead_total = 0.0
            self.cost_total = 0.0

            self.ctx.wr = self.settings.wr
            self.ctx.ewma = 0.0
            logger.info("reset run: cleared pool and counters")

    def reload_calibration(self) -> None:
        """Load measured cold/warm timings, if results/calibration.json exists."""
        path = os.path.join(self.settings.results_dir, "calibration.json")
        if not os.path.exists(path):
            return
        try:
            with open(path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
        except Exception:
            return
        if isinstance(raw, dict):
            points = [{"level_name": k, **v} for k, v in raw.items()]
        else:
            points = raw
        with self.lock:
            for point in points:
                idx = {"container": 0, "gvisor": 1, "kata": 2}.get(
                    point.get("level_name")
                )
                if idx is None:
                    continue
                if "cold_ms_median" in point:
                    self.settings.cold_ms[idx] = float(point["cold_ms_median"])
                if "warm_ms_median" in point:
                    self.settings.warm_ms[idx] = float(point["warm_ms_median"])
                self.ctx.profiles[idx] = Profile(
                    cold_ms=self.settings.cold_ms[idx],
                    warm_ms=self.settings.warm_ms[idx],
                    overhead_ms=self.settings.overhead_ms[idx],
                    cost_per_ms=self.settings.cost_per_ms[idx],
                )
                logger.info("calibrated level=%s cold=%.3fms warm=%.3fms",
                            point.get("level_name"),
                            self.settings.cold_ms[idx],
                            self.settings.warm_ms[idx])

    # ------------------------------------------------------------------
    # State snapshots
    # ------------------------------------------------------------------
    def _reap_idle(self, now: Optional[float] = None) -> None:
        now = now or time.time()
        idle_s = self.settings.idle_ms / 1000.0
        for key in list(self.pool.keys()):
            keep: List[ContainerRecord] = []
            for rec in self.pool[key]:
                if now - rec.last_used > idle_s:
                    self.runtime.remove(rec.handle)
                else:
                    keep.append(rec)
            if keep:
                self.pool[key] = keep
            else:
                del self.pool[key]

    def _take_idle(self, worker: int, function: str, level: int) -> Optional[ContainerRecord]:
        key = (worker, function, level)
        records = self.pool.get(key)
        if not records:
            return None
        rec = records.pop()
        if not records:
            del self.pool[key]
        return rec

    def _put_idle(self, rec: ContainerRecord) -> None:
        self.pool[(rec.worker, rec.function, rec.level)].append(rec)

    def drop_function(self, function_id: str) -> None:
        """Remove all idle containers for a function (used by calibration)."""
        with self.lock:
            for key in list(self.pool.keys()):
                if key[1] != function_id:
                    continue
                for rec in self.pool.pop(key):
                    self.runtime.remove(rec.handle)

    def _worker_states(self) -> List[WorkerState]:
        states: List[WorkerState] = []
        for wid in self.worker_ids:
            idle = [
                rec.to_idle()
                for records in self.pool.values()
                for rec in records
                if rec.worker == wid
            ]
            states.append(WorkerState(
                id=wid,
                capacity_cpu=self.settings.worker_cpu_cores,
                max_concurrency=self.settings.max_concurrency,
                active=list(self.active_by_worker[wid].values()),
                idle=idle,
            ))
        return states

    # ------------------------------------------------------------------
    # Accounting
    # ------------------------------------------------------------------
    def _mark_active(self, inv_id: str, worker: int, tenant: int,
                     function: str, level: int, req: int, risk: float,
                     cpu: float) -> bool:
        violation = False
        for active in self.active_by_worker[worker].values():
            if active.tenant == tenant:
                continue
            if min(level, active.level) < max(req, active.req):
                violation = True
                self.violations += 1
                self.exposed.add(active.invocation_id)
                self.exposed.add(inv_id)
        self.active_by_worker[worker][inv_id] = Active(
            tenant=tenant,
            function=function,
            level=level,
            req=req,
            risk=risk,
            cpu=cpu,
            invocation_id=inv_id,
        )
        return violation

    def _unmark_active(self, inv_id: str, worker: int) -> None:
        self.active_by_worker[worker].pop(inv_id, None)

    def _record(self, level: int, cold: bool, latency_ms: float,
                overhead_ms: float, cost: float, slo_ms: float) -> None:
        self.completed += 1
        self.level_starts[level] += 1
        if cold:
            self.cold_count += 1
            self.level_cold[level] += 1
        else:
            self.warm_count += 1
            self.level_warm[level] += 1
        self.latencies.append(latency_ms)
        if slo_ms > 0 and latency_ms > slo_ms:
            self.slo_misses += 1
        self.overhead_total += overhead_ms
        self.cost_total += cost

    # ------------------------------------------------------------------
    # Invocation
    # ------------------------------------------------------------------
    def _forced_decision(self, states: List[WorkerState], spec: FunctionSpec,
                         level: int) -> Optional[Decision]:
        candidates = [w for w in states if w.has_capacity(spec.cpu_cores)]
        if not candidates:
            return None
        w = min(candidates, key=lambda x: (x.active_count, x.used_cpu))
        return Decision(
            worker=w.id,
            level=level,
            warm=w.warm(spec.id, level),
            score=0.0,
            reason="forced level",
        )

    def invoke(self, function_id: str, tenant_override: Optional[int] = None,
               policy: Optional[str] = None,
               slo_ms: Optional[float] = None) -> InvocationResult:
        spec = self.get_function(function_id)
        tenant = tenant_override if tenant_override is not None else spec.tenant
        policy_name = normalize_policy(policy or "riskaware")
        req = required_level(spec.risk, self.settings.theta1, self.settings.theta2)
        inv_id = uuid.uuid4().hex
        slo = self.settings.slo_ms if slo_ms is None else slo_ms
        logger.debug("invoke begin id=%s function=%s tenant=%d policy=%s "
                     "risk=%.3f req=%d service_ms=%.1f",
                     inv_id, spec.id, tenant, policy_name, spec.risk, req,
                     spec.service_ms)

        with self.lock:
            self._reap_idle()
            states = self._worker_states()
            if spec.force_level is not None:
                decision = self._forced_decision(states, spec, spec.force_level)
            else:
                decision = choose(
                    policy_name,
                    states,
                    spec.id,
                    tenant,
                    spec.risk,
                    spec.service_ms,
                    self.ctx,
                    spec.cpu_cores,
                )
            if decision is None:
                self.dropped += 1
                logger.warning("dropped id=%s function=%s tenant=%d: "
                               "all workers saturated", inv_id, spec.id, tenant)
                raise SaturatedError("all logical workers are saturated")

            rec = self._take_idle(decision.worker, spec.id, decision.level) \
                if decision.warm else None
            warm = rec is not None
            violation = self._mark_active(
                inv_id,
                decision.worker,
                tenant,
                spec.id,
                decision.level,
                req,
                spec.risk,
                spec.cpu_cores,
            )
            self.started += 1

        t0 = time.perf_counter()
        try:
            if rec is None:
                handle = self.runtime.create(
                    worker=decision.worker,
                    tenant=tenant,
                    function=spec.id,
                    level=decision.level,
                    image=spec.image or self.settings.image,
                    cpu_cores=spec.cpu_cores,
                    memory_mb=spec.memory_mb,
                )
                rec = ContainerRecord(
                    handle=handle,
                    worker=decision.worker,
                    tenant=tenant,
                    function=spec.id,
                    level=decision.level,
                    last_used=time.time(),
                )
            self.runtime.exec(rec.handle, spec.mode, spec.service_ms)
            t1 = time.perf_counter()
        except Exception as exc:
            with self.lock:
                self._unmark_active(inv_id, decision.worker)
                self.dropped += 1
                if rec is not None:
                    self.runtime.remove(rec.handle)
            logger.exception("spawn failed id=%s function=%s tenant=%d: %s",
                             inv_id, spec.id, tenant, exc)
            raise SpawnError(str(exc)) from exc

        latency_ms = (t1 - t0) * 1000.0
        overhead_ms = self.ctx.profiles[decision.level].overhead_ms
        cost = self.ctx.profiles[decision.level].cost_per_ms * (
            latency_ms + spec.service_ms
        )

        with self.lock:
            self._unmark_active(inv_id, decision.worker)
            rec.last_used = time.time()
            self._put_idle(rec)
            self._record(decision.level, not warm, latency_ms,
                         overhead_ms, cost, slo)
            risk_weight = self.ctx.wr

        result = InvocationResult(
            invocation_id=inv_id,
            function_id=spec.id,
            tenant=tenant,
            policy=policy_name,
            worker=decision.worker,
            level=decision.level,
            level_name=self.settings.level_name(decision.level),
            runtime=rec.handle.runtime,
            emulated=rec.handle.backend != "docker",
            cold=not warm,
            latency_ms=latency_ms,
            service_ms=spec.service_ms,
            overhead_ms=overhead_ms,
            cost=cost,
            violation=violation,
            risk=spec.risk,
            required_level=req,
            risk_weight=risk_weight,
            error=None,
        )
        logger.info("invoke done id=%s function=%s tenant=%d policy=%s "
                    "worker=%d level=%s warm=%s latency_ms=%.2f "
                    "violation=%s wr=%.1f",
                    inv_id, spec.id, tenant, policy_name, decision.worker,
                    result.level_name, not result.cold, latency_ms, violation,
                    risk_weight)
        invocation_logger.info(json.dumps(result.model_dump()))
        return result

    # ------------------------------------------------------------------
    # Metrics
    # ------------------------------------------------------------------
    def metrics(self) -> Dict[str, Any]:
        with self.lock:
            return {
                "started": self.started,
                "completed": self.completed,
                "dropped": self.dropped,
                "cold_count": self.cold_count,
                "warm_count": self.warm_count,
                "level0_starts": self.level_starts[0],
                "level1_starts": self.level_starts[1],
                "level2_starts": self.level_starts[2],
                "level0_cold": self.level_cold[0],
                "level1_cold": self.level_cold[1],
                "level2_cold": self.level_cold[2],
                "level0_warm": self.level_warm[0],
                "level1_warm": self.level_warm[1],
                "level2_warm": self.level_warm[2],
                "violations_total": self.violations,
                "exposed_invocations": len(self.exposed),
                "mean_latency_ms": statistics.mean(self.latencies) if self.latencies else 0.0,
                "p95_latency_ms": _p95(self.latencies),
                "slo_latency_ms": self.settings.slo_ms,
                "slo_misses": self.slo_misses,
                "overhead_total_ms": self.overhead_total,
                "cost_total": self.cost_total,
                "cost_per_invocation": (
                    self.cost_total / self.completed if self.completed else 0.0
                ),
                "risk_wr_final": self.ctx.wr,
                "active_invocations": sum(
                    len(v) for v in self.active_by_worker.values()
                ),
                "warm_containers": sum(len(v) for v in self.pool.values()),
            }

    def worker_snapshot(self) -> List[Dict[str, Any]]:
        with self.lock:
            return [
                {
                    "id": w.id,
                    "active": w.active_count,
                    "used_cpu": w.used_cpu,
                    "capacity_cpu": w.capacity_cpu,
                    "max_concurrency": w.max_concurrency,
                    "idle_containers": len(w.idle),
                }
                for w in self._worker_states()
            ]

    def _snapshot(self) -> Dict[str, Any]:
        with self.lock:
            return {
                "violations": self.violations,
                "exposed": len(self.exposed),
                "cold": self.cold_count,
                "warm": self.warm_count,
                "level_starts": list(self.level_starts),
                "level_cold": list(self.level_cold),
                "level_warm": list(self.level_warm),
                "slo_misses": self.slo_misses,
                "overhead": self.overhead_total,
                "cost": self.cost_total,
                "completed": self.completed,
                "dropped": self.dropped,
                "latency_len": len(self.latencies),
            }

    def _delta(self, before: Dict[str, Any], after: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "violations": after["violations"] - before["violations"],
            "exposed": after["exposed"] - before["exposed"],
            "cold": after["cold"] - before["cold"],
            "warm": after["warm"] - before["warm"],
            "level_starts": [
                after["level_starts"][i] - before["level_starts"][i]
                for i in range(3)
            ],
            "level_cold": [
                after["level_cold"][i] - before["level_cold"][i]
                for i in range(3)
            ],
            "level_warm": [
                after["level_warm"][i] - before["level_warm"][i]
                for i in range(3)
            ],
            "slo_misses": after["slo_misses"] - before["slo_misses"],
            "overhead": after["overhead"] - before["overhead"],
            "cost": after["cost"] - before["cost"],
            "completed": after["completed"] - before["completed"],
            "dropped": after["dropped"] - before["dropped"],
        }

    # ------------------------------------------------------------------
    # Benchmarks
    # ------------------------------------------------------------------
    def _risk_for_tenant(self, tenant: int, num_tenants: int,
                         explicit: Optional[List[float]]) -> float:
        if explicit:
            return explicit[(tenant - 1) % len(explicit)]
        # Three-tier mix that repeats for larger clusters.
        pattern = [0.9, 0.1, 0.5, 0.2, 0.8, 0.3, 0.6, 0.1, 0.4, 0.7]
        return pattern[(tenant - 1) % len(pattern)]

    def _build_bench_requests(self, req: BenchRequest) -> Tuple[List[Dict[str, Any]], int]:
        num_tenants = req.num_tenants
        funcs_per = req.functions_per_tenant
        for t in range(1, num_tenants + 1):
            risk = self._risk_for_tenant(t, num_tenants, req.tenants)
            for k in range(funcs_per):
                fid = f"f{t}-{k}"
                self.register_function(FunctionSpec(
                    id=fid,
                    tenant=t,
                    risk=risk,
                    mode=req.function_mode,
                    service_ms=req.service_ms,
                    image=self.settings.image,
                ))
        self.register_function(FunctionSpec(
            id="attacker",
            tenant=999,
            risk=0.9,
            mode=req.function_mode,
            service_ms=req.service_ms,
            image=self.settings.image,
        ))

        requests: List[Dict[str, Any]] = []
        victim_count = 0
        attacker_acc = 0.0
        for i in range(req.total_invocations):
            tenant = (i % num_tenants) + 1
            k = (i // num_tenants) % funcs_per
            fid = f"f{tenant}-{k}"
            requests.append({"function": fid, "tenant": tenant})
            if tenant == 1:
                victim_count += 1
                attacker_acc += req.attack_per_victim
                while attacker_acc >= 1.0:
                    requests.append({"function": "attacker", "tenant": 999})
                    attacker_acc -= 1.0

        return requests, victim_count

    def bench(self, req: BenchRequest) -> BenchSummary:
        started_at = time.perf_counter()
        logger.info("bench start policy=%s seed=%d tenants=%d funcs_per=%d "
                    "workers=%d invocations=%d attack=%.2f concurrency=%d",
                    req.policy, req.seed, req.num_tenants,
                    req.functions_per_tenant, req.num_workers,
                    req.total_invocations, req.attack_per_victim,
                    req.concurrency)
        self.reload_calibration()
        self.set_num_workers(req.num_workers)
        self.reset_run()
        self.ctx.rng = random.Random(req.seed)
        requests, victim_count = self._build_bench_requests(req)
        slo = self.settings.slo_ms if req.slo_ms is None else req.slo_ms
        policy = normalize_policy(req.policy)
        before = self._snapshot()
        latency_start = before["latency_len"]

        results: List[InvocationResult] = []
        errors: List[str] = []
        with ThreadPoolExecutor(max_workers=max(1, req.concurrency)) as pool:
            futures = [
                pool.submit(self.invoke, r["function"], r["tenant"], policy, slo)
                for r in requests
            ]
            for fut in as_completed(futures):
                try:
                    results.append(fut.result())
                except Exception as exc:
                    errors.append(str(exc))

        after = self._snapshot()
        delta = self._delta(before, after)
        with self.lock:
            latencies = self.latencies[latency_start:]
        mean_latency = statistics.mean(latencies) if latencies else 0.0
        p95_latency = _p95(latencies)
        completed = delta["completed"]
        slo_rate = (delta["slo_misses"] / completed) if completed else 0.0
        cold_rate = (delta["cold"] / completed) if completed else 0.0

        summary = BenchSummary(
            policy=policy,
            seed=req.seed,
            num_workers=req.num_workers,
            num_tenants=req.num_tenants,
            functions_per_tenant=req.functions_per_tenant,
            total_invocations=req.total_invocations,
            attack_per_victim=req.attack_per_victim,
            concurrency=req.concurrency,
            completed=completed,
            dropped=delta["dropped"],
            violations_total=delta["violations"],
            violations_per_1k=(
                1000.0 * delta["violations"] / completed if completed else 0.0
            ),
            exposed_invocations=delta["exposed"],
            cold_count=delta["cold"],
            warm_count=delta["warm"],
            cold_rate=cold_rate,
            level0_starts=delta["level_starts"][0],
            level1_starts=delta["level_starts"][1],
            level2_starts=delta["level_starts"][2],
            level0_cold=delta["level_cold"][0],
            level1_cold=delta["level_cold"][1],
            level2_cold=delta["level_cold"][2],
            level0_warm=delta["level_warm"][0],
            level1_warm=delta["level_warm"][1],
            level2_warm=delta["level_warm"][2],
            mean_latency_ms=mean_latency,
            p95_latency_ms=p95_latency,
            slo_ms=slo,
            slo_misses=delta["slo_misses"],
            slo_miss_rate=slo_rate,
            overhead_total_ms=delta["overhead"],
            cost_total=delta["cost"],
            cost_per_invocation=(
                delta["cost"] / completed if completed else 0.0
            ),
            risk_wr_final=self.ctx.wr,
            elapsed_s=time.perf_counter() - started_at,
            details={
                "requests_submitted": len(requests),
                "victim_invocations": victim_count,
                "errors": errors[:10],
                "error_count": len(errors),
            },
        )

        if req.output:
            _ensure_parent(req.output)
            with open(req.output, "a", encoding="utf-8") as fh:
                for r in results:
                    fh.write(r.model_dump_json() + "\n")
            with open(req.output + ".summary.json", "a", encoding="utf-8") as fh:
                fh.write(summary.model_dump_json() + "\n")
        logger.info("bench done policy=%s seed=%d completed=%d dropped=%d "
                    "violations=%d viol_per_1k=%.2f p95=%.2fms slo=%.3f "
                    "cold=%d cost=%.4f elapsed=%.2fs",
                    summary.policy, summary.seed, summary.completed,
                    summary.dropped, summary.violations_total,
                    summary.violations_per_1k, summary.p95_latency_ms,
                    summary.slo_miss_rate, summary.cold_count,
                    summary.cost_per_invocation, summary.elapsed_s)
        bench_logger.info(json.dumps(summary.model_dump()))
        return summary

    def calibrate(self, req: CalibrateRequest) -> List[CalibrationPoint]:
        logger.info("calibration start levels=%s repeats=%d mode=%s "
                    "service_ms=%.1f", req.levels, req.repeats,
                    req.function_mode, req.service_ms)
        self.reset_run()
        points: List[CalibrationPoint] = []
        for level in req.levels:
            cold: List[float] = []
            warm: List[float] = []
            execs: List[float] = []
            for i in range(req.repeats):
                fid = f"calib-L{level}-{i}"
                self.register_function(FunctionSpec(
                    id=fid,
                    tenant=900 + level,
                    risk=0.1,
                    mode=req.function_mode,
                    service_ms=req.service_ms,
                    image=self.settings.image,
                    force_level=level,
                ))
                cold_result = self.invoke(fid, policy="riskaware")
                warm_result = self.invoke(fid, policy="riskaware")
                cold.append(cold_result.latency_ms)
                warm.append(warm_result.latency_ms)
                execs.append(warm_result.latency_ms)
                self.drop_function(fid)
            point = CalibrationPoint(
                level=level,
                level_name=self.settings.level_name(level),
                runtime=self.settings.runtime_for(level),
                cold_ms_median=_median(cold),
                cold_ms_p95=_p95(cold),
                warm_ms_median=_median(warm),
                warm_ms_p95=_p95(warm),
                exec_ms_median=_median(execs),
                repeats=req.repeats,
            )
            points.append(point)
            logger.info("calibration level=%s runtime=%s cold_med=%.2fms "
                        "warm_med=%.2fms", point.level_name, point.runtime,
                        point.cold_ms_median, point.warm_ms_median)
            calibration_logger.info(json.dumps(point.model_dump()))

        if req.output:
            _ensure_parent(req.output)
            with open(req.output, "w", encoding="utf-8") as fh:
                json.dump([p.model_dump() for p in points], fh, indent=2)
            self.reload_calibration()
        return points
