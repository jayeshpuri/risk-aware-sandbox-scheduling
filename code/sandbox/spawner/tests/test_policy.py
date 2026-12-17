import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from policy import (  # noqa: E402
    Active,
    PolicyContext,
    Profile,
    WorkerState,
    choose,
    normalize_policy,
    required_level,
)


def make_ctx(**kwargs):
    profiles = [
        Profile(100, 1, 0, 0.001),
        Profile(250, 5, 3, 0.0014),
        Profile(400, 10, 1, 0.0022),
    ]
    return PolicyContext(profiles=profiles, **kwargs)


def test_required_level():
    assert required_level(0.1) == 0
    assert required_level(0.5) == 1
    assert required_level(0.9) == 2


def test_policy_aliases():
    assert normalize_policy("risk-aware") == "riskaware"
    assert normalize_policy("always-isolate") == "alwaysiso"
    assert normalize_policy("doubledip") == "double-dip"


def test_riskaware_enforces_tier_floor():
    workers = [WorkerState(id=0), WorkerState(id=1)]
    ctx = make_ctx()
    decision = choose("riskaware", workers, "f", 1, 0.9, 20, ctx)
    assert decision is not None
    assert decision.level == 2


def test_riskaware_avoids_weak_cotenant():
    w0 = WorkerState(id=0)
    w0.active.append(Active(tenant=2, function="g", level=0, req=0,
                            risk=0.1, invocation_id="a"))
    w1 = WorkerState(id=1)
    ctx = make_ctx()
    decision = choose("riskaware", [w0, w1], "f", 1, 0.9, 20, ctx)
    assert decision is not None
    assert decision.worker == 1
    assert decision.level == 2


def test_alwaysiso_uses_kata():
    workers = [WorkerState(id=0)]
    ctx = make_ctx()
    decision = choose("alwaysiso", workers, "f", 1, 0.1, 20, ctx)
    assert decision is not None
    assert decision.level == 2


def test_double_dip_prefers_same_tenant():
    w0 = WorkerState(id=0)
    w0.active.append(Active(tenant=1, function="g", level=0, req=0,
                            risk=0.1, invocation_id="a"))
    w1 = WorkerState(id=1)
    w1.active.append(Active(tenant=2, function="h", level=0, req=0,
                            risk=0.1, invocation_id="b"))
    ctx = make_ctx()
    decision = choose("double-dip", [w0, w1], "f", 1, 0.1, 20, ctx)
    assert decision is not None
    assert decision.worker == 0
    assert decision.level == 0


def test_riskaware_adaptive_weight_moves():
    workers = [WorkerState(id=0)]
    workers[0].active.append(Active(tenant=2, function="g", level=0, req=2,
                                    risk=0.9, invocation_id="a"))
    ctx = make_ctx(wr=1000, adaptive=True, target_viol_rate=0.0)
    before = ctx.wr
    for _ in range(50):
        choose("riskaware", workers, "f", 1, 0.9, 20, ctx)
    assert ctx.wr > before
