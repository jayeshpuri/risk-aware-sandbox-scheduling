import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from config import Settings  # noqa: E402
from models import BenchRequest, CalibrateRequest, FunctionSpec  # noqa: E402
from service import SpawnerService  # noqa: E402


def make_service(**kwargs):
    settings = Settings(backend="fake", num_workers=4, max_concurrency=4,
                        idle_ms=60000, **kwargs)
    return SpawnerService(settings)


def test_cold_then_warm():
    svc = make_service()
    svc.register_function(FunctionSpec(id="f", tenant=1, risk=0.9,
                                       service_ms=5))
    first = svc.invoke("f")
    second = svc.invoke("f")
    assert first.cold is True
    assert second.cold is False
    assert first.level == 2
    assert second.level == 2
    metrics = svc.metrics()
    assert metrics["completed"] == 2
    assert metrics["cold_count"] == 1
    assert metrics["warm_count"] == 1


def test_bench_produces_summary():
    svc = make_service()
    summary = svc.bench(BenchRequest(
        policy="riskaware",
        num_workers=4,
        num_tenants=6,
        functions_per_tenant=2,
        total_invocations=40,
        attack_per_victim=1.0,
        concurrency=4,
    ))
    assert summary.completed > 0
    assert summary.total_invocations == 40
    assert summary.violations_per_1k >= 0.0
    assert summary.slo_ms == 300.0


def test_calibration_reports_all_levels():
    svc = make_service()
    points = svc.calibrate(CalibrateRequest(levels=[0, 1, 2], repeats=2,
                                            service_ms=5))
    assert len(points) == 3
    assert [p.level for p in points] == [0, 1, 2]
    assert all(p.cold_ms_median >= 0 for p in points)


def test_worker_resize():
    svc = make_service()
    svc.set_num_workers(8)
    assert len(svc.worker_ids) == 8
    assert svc.settings.num_workers == 8
