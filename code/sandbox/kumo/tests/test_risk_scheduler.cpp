// tests/test_risk_scheduler.cpp
#include <cassert>
#include <iostream>

#include "core/engine.hpp"
#include "metrics/metrics.hpp"
#include "model/app.hpp"
#include "model/platform_state.hpp"
#include "model/sandbox.hpp"
#include "scheduler/registry.hpp"
#include "scheduler/risk_aware_scheduler.hpp"

using namespace kumo;

static Invocation make_inv(InvocationId id, FunctionId fid, TenantId tenant) {
    return Invocation(id, fid, tenant, tenant, 0.0, 20.0);
}

int main() {
    PlatformState ps;

    FunctionProfile high;
    high.id = 1;
    high.tenant = 1;
    high.owner = 1;
    high.resources = ResourceConfig{ .cpu_cores = 0.25, .memory_mb = 64, .storage_mb = 5 };
    high.risk = 0.9;
    ps.add_function(high);

    FunctionProfile low;
    low.id = 2;
    low.tenant = 2;
    low.owner = 2;
    low.resources = high.resources;
    low.risk = 0.1;
    ps.add_function(low);

    ResourceConfig cap{ .cpu_cores = 4.0, .memory_mb = 4096, .storage_mb = 200 };
    ps.add_worker(cap);
    ps.add_worker(cap);

    // Worker 0 has a weak (container) co-tenant; worker 1 is clean.
    ps.mutable_worker(0).active_tenants.push_back(
        ActiveTenant{2, SandboxLevel::Container, 0, 0.1});

    auto& reg = SchedulerRegistry::instance();
    assert(reg.has("riskaware"));
    assert(reg.has("riskstatic"));
    assert(reg.has("alwaysiso"));
    assert(reg.has("segregate"));
    assert(reg.has("double-dip"));

    SchedulerRuntimeConfig cfg;
    cfg.sandbox = SandboxModel::defaults();

    auto riskaware = reg.create("riskaware", 7, cfg);
    auto decision = riskaware->schedule(make_inv(1, 1, 1), ps);
    assert(decision.success);
    assert(decision.worker_id == 1);
    assert(decision.sandbox == SandboxLevel::Kata);

    auto alwaysiso = reg.create("alwaysiso", 7, cfg);
    auto iso = alwaysiso->schedule(make_inv(2, 1, 1), ps);
    assert(iso.success);
    assert(iso.sandbox == SandboxLevel::Kata);

    auto riskstatic = reg.create("riskstatic", 7, cfg);
    auto stat = riskstatic->schedule(make_inv(3, 1, 1), ps);
    assert(stat.success);
    assert(stat.sandbox == SandboxLevel::Kata);

    // Weakest-link violation accounting: high-risk and low-risk both in
    // plain containers on the same worker.
    MetricsCollector m;
    m.set_sandbox_enabled(true);
    auto hi = make_inv(10, 1, 1);
    auto lo = make_inv(11, 2, 2);
    m.on_sandbox_start(hi, 0, SandboxLevel::Container, 2, 0.9, false, 0.0);
    m.on_sandbox_start(lo, 0, SandboxLevel::Container, 0, 0.1, false, 1.0);
    assert(m.violations_total() == 1);
    assert(m.exposed_invocations() == 2);

    // Upgrading both sides removes the violation.
    MetricsCollector m2;
    m2.set_sandbox_enabled(true);
    m2.on_sandbox_start(hi, 0, SandboxLevel::Kata, 2, 0.9, false, 0.0);
    m2.on_sandbox_start(lo, 0, SandboxLevel::Kata, 0, 0.1, false, 1.0);
    assert(m2.violations_total() == 0);

    std::cout << "risk-aware scheduler tests passed\n";
    return 0;
}
