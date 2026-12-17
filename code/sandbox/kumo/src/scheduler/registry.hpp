// src/scheduler/registry.hpp
#pragma once

#include <memory>
#include <string>
#include <unordered_map>
#include <functional>
#include <stdexcept>

#include "scheduler/scheduler.hpp"
#include "scheduler/random_scheduler.hpp"
#include "scheduler/spread_scheduler.hpp"
#include "scheduler/openwhisk_scheduler.hpp"
#include "scheduler/openwhisk_warm_scheduler.hpp"
#include "scheduler/helper_scheduler.hpp"
#include "scheduler/pasch_scheduler.hpp"
#include "scheduler/double_dip_scheduler.hpp"
#include "scheduler/risk_aware_scheduler.hpp"
#include "scheduler/risk_static_scheduler.hpp"
#include "scheduler/always_iso_scheduler.hpp"
#include "scheduler/segregate_scheduler.hpp"

namespace kumo {

/**
 * Runtime configuration passed to scheduler factories.
 *
 * Upstream schedulers ignore it. The risk-aware and baseline schedulers use
 * the sandbox model and the score weights so that the values in the
 * experiment config actually reach the scheduling decision.
 */
struct SchedulerRuntimeConfig {
    SandboxModel sandbox = SandboxModel::defaults();

    double wr = 1000.0;
    double wl = 1.0;
    double wc = 50.0;
    double ws = 1.0;

    bool   adaptive = true;
    double target_viol_rate = 0.001;
    double sticky = 0.05;
};

/**
 * SchedulerRegistry: maps string names to scheduler factory functions.
 *
 * Usage:
 *   auto& reg = SchedulerRegistry::instance();
 *   auto sched = reg.create("riskaware", 123, runtime_cfg);
 */
class SchedulerRegistry {
public:
    using Factory =
        std::function<SchedulerPtr(std::uint64_t, const SchedulerRuntimeConfig&)>;

    static SchedulerRegistry& instance() {
        static SchedulerRegistry inst;
        return inst;
    }

    /// Register a scheduler factory under a given name.
    void register_scheduler(const std::string& name, Factory factory) {
        factories_[name] = std::move(factory);
    }

    /// Create a scheduler with default runtime configuration.
    SchedulerPtr create(const std::string& name, std::uint64_t seed) const {
        return create(name, seed, SchedulerRuntimeConfig{});
    }

    /// Create a scheduler by name. Throws std::invalid_argument on unknown name.
    SchedulerPtr create(const std::string& name,
                        std::uint64_t seed,
                        const SchedulerRuntimeConfig& cfg) const {
        auto it = factories_.find(name);
        if (it == factories_.end()) {
            throw std::invalid_argument("unknown scheduler: " + name);
        }
        return it->second(seed, cfg);
    }

    /// Check if a scheduler name is known.
    bool has(const std::string& name) const noexcept {
        return factories_.find(name) != factories_.end();
    }

private:
    SchedulerRegistry() {
        register_scheduler("random",
            [](std::uint64_t seed, const SchedulerRuntimeConfig&) {
                return SchedulerPtr(new RandomScheduler(seed));
            });

        register_scheduler("spread",
            [](std::uint64_t seed, const SchedulerRuntimeConfig&) {
                return SchedulerPtr(new SpreadScheduler(seed));
            });

        register_scheduler("openwhisk",
            [](std::uint64_t seed, const SchedulerRuntimeConfig&) {
                return SchedulerPtr(new OpenWhiskScheduler(seed));
            });

        register_scheduler("openwhisk_warm",
            [](std::uint64_t seed, const SchedulerRuntimeConfig&) {
                return SchedulerPtr(new OpenWhiskWarmScheduler(seed));
            });

        register_scheduler("helper",
            [](std::uint64_t seed, const SchedulerRuntimeConfig&) {
                return SchedulerPtr(new HelperScheduler(seed));
            });

        register_scheduler("pasch",
            [](std::uint64_t seed, const SchedulerRuntimeConfig&) {
                return SchedulerPtr(new PASchScheduler(seed));
            });

        register_scheduler("double-dip",
            [](std::uint64_t seed, const SchedulerRuntimeConfig&) {
                return SchedulerPtr(new DoubleDipScheduler(seed));
            });

        register_scheduler("riskaware",
            [](std::uint64_t seed, const SchedulerRuntimeConfig& cfg) {
                RiskSchedulerParams p;
                p.sandbox = cfg.sandbox;
                p.wr = cfg.wr;
                p.wl = cfg.wl;
                p.wc = cfg.wc;
                p.ws = cfg.ws;
                p.adaptive = cfg.adaptive;
                p.target_viol_rate = cfg.target_viol_rate;
                p.sticky = cfg.sticky;
                return SchedulerPtr(new RiskAwareScheduler(seed, p));
            });

        register_scheduler("riskstatic",
            [](std::uint64_t seed, const SchedulerRuntimeConfig& cfg) {
                return SchedulerPtr(new RiskStaticScheduler(seed, cfg.sandbox));
            });

        register_scheduler("alwaysiso",
            [](std::uint64_t seed, const SchedulerRuntimeConfig&) {
                return SchedulerPtr(new AlwaysIsoScheduler(seed));
            });

        register_scheduler("segregate",
            [](std::uint64_t seed, const SchedulerRuntimeConfig& cfg) {
                return SchedulerPtr(new SegregateScheduler(seed, cfg.sandbox));
            });
    }

    std::unordered_map<std::string, Factory> factories_;
};

} // namespace kumo
