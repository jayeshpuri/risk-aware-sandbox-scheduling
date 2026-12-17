// src/scheduler/scheduler.hpp
#pragma once

#include <string>
#include <memory>

#include "common/types.hpp"
#include "model/sandbox.hpp"

namespace kumo {

// Forward declarations to avoid circular dependencies.
// These will be defined in other headers (model / core).
class PlatformState;
class Invocation;

/**
 * Result of a scheduling decision.
 *
 * A placement is a (worker, sandbox level) pair: the scheduler chooses
 * both the host and the isolation level for the invocation.
 */
struct SchedulingDecision {
    bool     success   = false;
    WorkerId worker_id = 0;
    SandboxLevel sandbox = SandboxLevel::Container;  // requested isolation
    std::string reason;  // optional human-readable explanation

    static SchedulingDecision ok(WorkerId wid,
                                 SandboxLevel level = SandboxLevel::Container) {
        SchedulingDecision d;
        d.success   = true;
        d.worker_id = wid;
        d.sandbox   = level;
        return d;
    }

    static SchedulingDecision fail(std::string why = {}) {
        SchedulingDecision d;
        d.success = false;
        d.reason  = std::move(why);
        return d;
    }
};

/**
 * Abstract interface for all Kumo schedulers.
 *
 * Schedulers are *stateless* with respect to the request queue:
 * the simulation engine (or "driver") owns the queue of pending
 * invocations and calls `schedule()` one invocation at a time.
 *
 * The scheduler is allowed to maintain internal state (e.g.,
 * per-function warm-set statistics, frequency maps, etc.) as
 * member variables; it just doesn't own the global queue.
 */
class Scheduler {
public:
    virtual ~Scheduler() = default;

    /// A short human-readable name, e.g., "random", "openwhisk", "helper".
    virtual std::string name() const = 0;

    /// Current adaptive risk weight, when the scheduler has one.
    virtual double risk_weight() const noexcept { return 0.0; }

    /// Sandbox level to use when no worker passes the capacity check and the
    /// engine falls back to the least-loaded worker. Policies that promise a
    /// strength floor override this.
    virtual SandboxLevel fallback_level(const Invocation&,
                                        const PlatformState&) const {
        return SandboxLevel::Container;
    }

    /**
     * Choose a worker for a given invocation.
     *
     * @param inv    The invocation to place (contains tenant, function, etc.).
     * @param state  Read-only view of the current platform state, including
     *               workers, warm containers, and resource usage.
     *
     * @return       A SchedulingDecision: either success + worker_id,
     *               or failure (no suitable worker).
     */
    virtual SchedulingDecision schedule(const Invocation& inv,
                                        const PlatformState& state) = 0;
};

/**
 * Convenience alias for owning scheduler instances.
 *
 * You can later use factories/registries that return SchedulerPtr.
 */
using SchedulerPtr = std::unique_ptr<Scheduler>;

} // namespace kumo
