// src/scheduler/double_dip_scheduler.hpp
#pragma once

#include <random>
#include <vector>

#include "scheduler/scheduler.hpp"
#include "model/platform_state.hpp"
#include "model/app.hpp"
#include "model/sandbox.hpp"

namespace kumo {

/**
 * DoubleDipScheduler (Close Talker / Double-Dip baseline):
 *
 *  - Always uses the shared-kernel container level.
 *  - Prefers a worker where the same user/tenant is already active.
 *  - Otherwise picks the worker with the fewest distinct active tenants.
 *  - Breaks ties by warm reuse and current load.
 *
 * This is the paper's user-level isolation baseline: it lowers co-location
 * without modelling sandbox strength, risk scores, or cost.
 */
class DoubleDipScheduler : public Scheduler {
public:
    explicit DoubleDipScheduler(std::uint64_t seed)
        : rng_(seed)
    {}

    std::string name() const override {
        return "double-dip";
    }

    SchedulingDecision schedule(const Invocation& inv,
                                const PlatformState& state) override
    {
        const FunctionProfile* func = state.get_function(inv.function_id());
        if (!func) {
            return SchedulingDecision::fail("unknown function id");
        }

        const auto workers = state.workers();
        if (workers.empty()) {
            return SchedulingDecision::fail("no workers");
        }

        const SandboxLevel lvl = SandboxLevel::Container;
        WorkerId best = 0;
        double best_score = 1e18;
        bool found = false;

        std::uniform_real_distribution<double> jitter(0.0, 0.05);

        for (WorkerId wid : workers) {
            if (!state.can_host(wid, *func)) continue;
            const WorkerView& w = state.worker_view(wid);

            // Count distinct active tenants and detect same-tenant affinity.
            std::vector<TenantId> distinct;
            bool same_tenant = false;
            for (const auto& act : w.active_tenants) {
                if (act.tenant == inv.tenant_id()) {
                    same_tenant = true;
                } else if (std::find(distinct.begin(), distinct.end(), act.tenant)
                           == distinct.end()) {
                    distinct.push_back(act.tenant);
                }
            }
            if (!same_tenant) {
                for (TenantId t : w.tenants_present) {
                    if (t == inv.tenant_id()) { same_tenant = true; break; }
                }
            }

            bool warm = false;
            for (const auto& c : w.containers) {
                if (c.function_id == inv.function_id() &&
                    c.sandbox == lvl && c.is_idle()) {
                    warm = true;
                    break;
                }
            }

            const double cpu_ratio = (w.capacity.cpu_cores > 0.0)
                ? w.used.cpu_cores / w.capacity.cpu_cores : 0.0;

            double score = 10000.0 * static_cast<double>(distinct.size());
            if (!same_tenant) score += 1000.0;
            if (warm) score -= 500.0;
            score += 100.0 * cpu_ratio;
            score += static_cast<double>(w.active_invocations);
            score += jitter(rng_);

            if (score < best_score) {
                best_score = score;
                best = wid;
                found = true;
            }
        }

        if (!found) {
            return SchedulingDecision::fail("no worker has enough capacity");
        }
        return SchedulingDecision::ok(best, lvl);
    }

private:
    std::mt19937_64 rng_;
};

} // namespace kumo
