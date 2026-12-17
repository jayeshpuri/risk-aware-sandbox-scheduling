// src/metrics/metrics.hpp
#pragma once

#include <unordered_map>
#include <unordered_set>
#include <vector>
#include <utility>
#include <cstdint>
#include <algorithm>
#include <deque>

#include "common/types.hpp"
#include "model/platform_state.hpp"
#include "model/app.hpp"
#include "model/sandbox.hpp"
#include "core/trace_logger.hpp"

namespace kumo {

/**
 * Hash for std::pair<TenantId, TenantId> to use in unordered_map.
 * We normalize the pair (min, max) so (A,B) and (B,A) are identical.
 */
struct TenantPairHash {
    std::size_t operator()(const std::pair<TenantId, TenantId>& p) const noexcept {
        std::uint64_t a = p.first;
        std::uint64_t b = p.second;
        std::uint64_t x = (a << 32) ^ b;
        x ^= (x >> 33);
        x *= 0xff51afd7ed558ccdULL;
        x ^= (x >> 33);
        x *= 0xc4ceb9fe1a85ec53ULL;
        x ^= (x >> 33);
        return static_cast<std::size_t>(x);
    }
};

/// One active invocation, as tracked for co-location-violation accounting.
struct SandboxActive {
    TenantId     tenant = 0;
    SandboxLevel level  = SandboxLevel::Container;
    int          req    = 0;
    double       risk   = 0.0;
};

/**
 * MetricsCollector tracks:
 *  - per-worker invocation counts,
 *  - per-tenant total invocations,
 *  - co-location counts between tenants sharing a worker,
 *  - per-function cold / warm starts (NEW).
 *
 * Engine (or scenario driver) should call:
 *  - on_invocation_start(inv, worker, platform)
 *  - on_invocation_complete(inv, worker, platform)
 *  - on_cold_start(inv, worker, platform)   // NEW
 *  - on_warm_start(inv, worker, platform)   // NEW
 */
class MetricsCollector {
public:
    // Called when an invocation arrives into the system (before placement).
    void on_invocation_arrival(const Invocation& inv) {
        tenant_arrivals_[inv.tenant_id()] += 1;
    }

    // Called when an invocation is dropped (e.g., queue full).
    void on_invocation_drop(const Invocation& inv, WorkerId wid, TimePoint now) {
        (void)wid; (void)now;
        tenant_drops_[inv.tenant_id()] += 1;
    }

    // Called when an invocation actually begins execution (after queueing).
    void on_invocation_execute(const Invocation& inv, WorkerId wid, TimePoint now) {
        (void)wid;
        inv_exec_start_[inv.id()] = now;
    }

    std::uint64_t arrivals_total() const {
        std::uint64_t s = 0;
        for (auto& kv : tenant_arrivals_) s += kv.second;
        return s;
    }

    std::uint64_t drops_total() const {
        std::uint64_t s = 0;
        for (auto& kv : tenant_drops_) s += kv.second;
        return s;
    }

    std::uint64_t arrivals_for_tenant_or_zero(TenantId t) const { return arrivals_for_tenant(t); }
    std::uint64_t drops_for_tenant_or_zero(TenantId t) const { return drops_for_tenant(t); }

    /// Called when an invocation starts running on a worker (placement).
    void on_invocation_start(const Invocation& inv,
                             WorkerId worker_id,
                             const PlatformState&,
                             TimePoint now)
    {
        TenantId t = inv.tenant_id();

        // Per-worker and per-tenant counts.
        worker_invocations_[worker_id] += 1;
        tenant_invocations_[t]         += 1;

        auto& tenant_counts = active_tenants_per_worker_[worker_id];

        // Before we add this tenant, any *existing* tenant on this worker
        // is now co-located with t.
        for (const auto& kv : tenant_counts) {
            TenantId other = kv.first;
            if (other == t) continue;

            std::pair<TenantId, TenantId> key{t, other};
            
            bool first = (colocations_.find(key) == colocations_.end());
            
            colocations_[key] += 1;

            // if this is the first co-location for this pair, record time
            if (first) {
                first_coloc_time_[key] = now;
            }

            if (TraceLogger::enabled()) {
                TraceLogger::log("[coloc]",
                                 " tenant_a=", t,
                                 " tenant_b=", other,
                                 " worker=", worker_id,
                                 " count=", colocations_[key]);
            }
        }

        // Mark tenant as active on this worker.
        tenant_counts[t] += 1;
    }

    /// Called when an invocation completes on a worker.
    void on_invocation_complete(const Invocation& inv,
                                WorkerId worker_id,
                                const PlatformState& /*platform*/)
    {
        TenantId t = inv.tenant_id();

        auto worker_it = active_tenants_per_worker_.find(worker_id);
        if (worker_it == active_tenants_per_worker_.end()) {
            return;
        }

        auto& tenant_counts = worker_it->second;
        auto t_it = tenant_counts.find(t);
        if (t_it == tenant_counts.end()) {
            return;
        }

        if (t_it->second > 1) {
            t_it->second -= 1;
        } else {
            tenant_counts.erase(t_it);
        }

        // Latency accounting (finish - arrival) is done in on_invocation_finish().
        // Note: we do not know 'now' here, so we compute latency in Engine and call a new hook OR
        // store it via a separate on_invocation_finish(). Easiest: add a finish hook.
    }

    void on_invocation_finish(const Invocation& inv, TimePoint now) {
        // End-to-end latency includes waiting + cold/warm delay + service time
        double latency = now - inv.arrival_time();
        tenant_latencies_[inv.tenant_id()].push_back(latency);
        all_latencies_.push_back(latency);
        if (slo_enabled_ && latency > slo_latency_) {
            slo_misses_ += 1;
        }
        inv_exec_start_.erase(inv.id());
    }

    // ---- Risk-Aware Sandbox Scheduling hooks ---------------------------

    /// Enable / configure the end-to-end latency SLO (ms).
    void set_slo_latency(double ms) {
        slo_latency_ = ms;
        slo_enabled_ = (ms > 0.0);
    }

    /// Tell the collector whether the sandbox model is active.
    void set_sandbox_enabled(bool on) { sandbox_enabled_ = on; }

    /**
     * Called when an invocation is placed on (worker, sandbox level).
     *
     * A co-location violation is counted for every *overlapping* pair of
     * invocations from different tenants whose weakest sandbox boundary
     * is below the level required by the riskier of the two:
     *
     *     iso  = min(level_i, level_j)
     *     need = max(required(risk_i), required(risk_j))
     *     violation  <=>  iso < need
     *
     * (A shared host is only as safe as its weakest sandbox.)
     */
    void on_sandbox_start(const Invocation& inv, WorkerId wid,
                          SandboxLevel lvl, int req, double risk,
                          bool warm, TimePoint now)
    {
        if (sandbox_enabled_) {
            auto& act = active_sandbox_[wid];
            for (const auto& kv : act) {
                const auto& rec = kv.second;
                if (rec.tenant == inv.tenant_id()) continue;

                const int iso  = std::min(static_cast<int>(lvl),
                                          static_cast<int>(rec.level));
                const int need = std::max(req, rec.req);
                if (iso < need) {
                    violations_total_ += 1;
                    auto key = canonical_pair(rec.tenant, inv.tenant_id());
                    violations_by_pair_[key] += 1;
                    violations_by_tenant_[rec.tenant] += 1;
                    violations_by_tenant_[inv.tenant_id()] += 1;
                    exposed_invocations_.insert(inv.id());
                    exposed_invocations_.insert(kv.first);
                    if (first_violation_time_ < 0.0) {
                        first_violation_time_ = now;
                    }
                }
            }
            SandboxActive rec;
            rec.tenant = inv.tenant_id();
            rec.level  = lvl;
            rec.req    = req;
            rec.risk   = risk;
            act[inv.id()] = rec;
        }

        const int li = static_cast<int>(lvl);
        level_starts_[li] += 1;
        if (warm) level_warm_[li] += 1;
        else      level_cold_[li] += 1;
    }

    /// Called when an invocation using (worker, level) completes.
    void on_sandbox_finish(const Invocation& inv, WorkerId wid,
                           SandboxLevel lvl, Duration svc,
                           Duration overhead, Duration /*start_delay*/,
                           double cost)
    {
        if (sandbox_enabled_) {
            auto wit = active_sandbox_.find(wid);
            if (wit != active_sandbox_.end()) {
                wit->second.erase(inv.id());
                if (wit->second.empty()) {
                    active_sandbox_.erase(wit);
                }
            }
        }
        const int li = static_cast<int>(lvl);
        level_service_ms_[li] += svc;
        overhead_total_ += overhead;
        cost_total_ += cost;
    }


    /// NEW: record a cold start for this invocation's function.
    void on_cold_start(const Invocation& inv,
                       WorkerId /*worker_id*/,
                       const PlatformState& /*platform*/)
    {
        function_cold_starts_[inv.function_id()] += 1;
    }

    /// NEW: record a warm start for this invocation's function.
    void on_warm_start(const Invocation& inv,
                       WorkerId /*worker_id*/,
                       const PlatformState& /*platform*/)
    {
        function_warm_starts_[inv.function_id()] += 1;
    }

    //
    // ---- Read-side API ----
    //

    /// Total invocations started on each worker.
    const std::unordered_map<WorkerId, std::uint64_t>&
    worker_invocations() const noexcept
    {
        return worker_invocations_;
    }

    /// Total invocations per tenant.
    const std::unordered_map<TenantId, std::uint64_t>&
    tenant_invocations() const noexcept
    {
        return tenant_invocations_;
    }

    /// Co-location counts between tenant pairs (canonicalized pair).
    const std::unordered_map<std::pair<TenantId, TenantId>,
                             std::uint64_t,
                             TenantPairHash>&
    colocations() const noexcept
    {
        return colocations_;
    }

    // NEW: directional colocation count:
    // how many invocations from 'src' started on a worker that also had 'other'
    std::uint64_t colocation_count(TenantId src, TenantId other) const {
        std::pair<TenantId, TenantId> key{src, other};   // ORDER MATTERS NOW
        auto it = colocations_.find(key);
        return (it == colocations_.end()) ? 0 : it->second;
    }

    /// Order-independent co-location count for a tenant pair.
    std::uint64_t colocation_count_any(TenantId a, TenantId b) const {
        return colocation_count(a, b) + colocation_count(b, a);
    }

    /// NEW: per-function cold start counts.
    const std::unordered_map<FunctionId, std::uint64_t>&
    function_cold_starts() const noexcept
    {
        return function_cold_starts_;
    }

    /// NEW: per-function warm start counts.
    const std::unordered_map<FunctionId, std::uint64_t>&
    function_warm_starts() const noexcept
    {
        return function_warm_starts_;
    }

    /// NEW: convenience accessors for a single function.
    std::uint64_t cold_starts_for(FunctionId f) const noexcept {
        auto it = function_cold_starts_.find(f);
        return (it == function_cold_starts_.end()) ? 0 : it->second;
    }

    std::uint64_t warm_starts_for(FunctionId f) const noexcept {
        auto it = function_warm_starts_.find(f);
        return (it == function_warm_starts_.end()) ? 0 : it->second;
    }

    std::uint64_t invocations_for_tenant(TenantId t) const {
        auto it = tenant_invocations_.find(t);
        return (it == tenant_invocations_.end()) ? 0 : it->second;
    }

    // NEW: directional first-colocation time:
    // time of first invocation from 'src' that co-locates with 'other'
    double first_colocation_time(TenantId src, TenantId other) const {
        std::pair<TenantId, TenantId> key{src, other};
        auto it = first_coloc_time_.find(key);
        return (it == first_coloc_time_.end()) ? -1.0 : it->second;
    }

    /// Order-independent time to first co-location for a tenant pair.
    double first_colocation_time_any(TenantId a, TenantId b) const {
        const double ab = first_colocation_time(a, b);
        const double ba = first_colocation_time(b, a);
        if (ab < 0.0) return ba;
        if (ba < 0.0) return ab;
        return std::min(ab, ba);
    }

    std::uint64_t arrivals_for_tenant(TenantId t) const {
        auto it = tenant_arrivals_.find(t);
        return it == tenant_arrivals_.end() ? 0 : it->second;
    }

    std::uint64_t drops_for_tenant(TenantId t) const {
        auto it = tenant_drops_.find(t);
        return it == tenant_drops_.end() ? 0 : it->second;
    }

    double p95_latency_for_tenant(TenantId t) const {
        auto it = tenant_latencies_.find(t);
        if (it == tenant_latencies_.end() || it->second.empty()) return 0.0;
        auto v = it->second; // copy
        std::sort(v.begin(), v.end());
        std::size_t idx = static_cast<std::size_t>(0.95 * (v.size() - 1));
        return v[idx];
    }

    double mean_latency_for_tenant(TenantId t) const {
        auto it = tenant_latencies_.find(t);
        if (it == tenant_latencies_.end() || it->second.empty()) return 0.0;
        double sum = 0.0;
        for (double x : it->second) sum += x;
        return sum / static_cast<double>(it->second.size());
    }

    // ---- Risk-aware sandbox accessors ----------------------------------

    std::uint64_t violations_total() const noexcept {
        return violations_total_;
    }

    const std::unordered_map<std::pair<TenantId, TenantId>,
                             std::uint64_t,
                             TenantPairHash>&
    violations_by_pair() const noexcept {
        return violations_by_pair_;
    }

    std::uint64_t violations_for_tenant(TenantId t) const {
        auto it = violations_by_tenant_.find(t);
        return (it == violations_by_tenant_.end()) ? 0 : it->second;
    }

    std::size_t exposed_invocations() const noexcept {
        return exposed_invocations_.size();
    }

    double first_violation_time() const noexcept {
        return first_violation_time_;
    }

    std::uint64_t level_starts(int level) const { return level_starts_[level]; }
    std::uint64_t level_cold(int level)   const { return level_cold_[level]; }
    std::uint64_t level_warm(int level)   const { return level_warm_[level]; }
    double level_service_ms(int level)    const { return level_service_ms_[level]; }

    double cost_total() const noexcept     { return cost_total_; }
    double overhead_total() const noexcept { return overhead_total_; }

    std::uint64_t slo_misses() const noexcept { return slo_misses_; }
    double slo_latency() const noexcept { return slo_latency_; }

    double mean_latency_all() const {
        if (all_latencies_.empty()) return 0.0;
        double sum = 0.0;
        for (double x : all_latencies_) sum += x;
        return sum / static_cast<double>(all_latencies_.size());
    }

    double p95_latency_all() const {
        if (all_latencies_.empty()) return 0.0;
        auto v = all_latencies_;
        std::sort(v.begin(), v.end());
        std::size_t idx = static_cast<std::size_t>(0.95 * (v.size() - 1));
        return v[idx];
    }


private:
    static std::pair<TenantId, TenantId> canonical_pair(TenantId a, TenantId b) {
        if (a < b) return {a, b};
        return {b, a};
    }

private:
    // How many invocations have started on each worker.
    std::unordered_map<WorkerId, std::uint64_t> worker_invocations_;

    // How many invocations each tenant has started in total.
    std::unordered_map<TenantId, std::uint64_t> tenant_invocations_;

    // For each worker, how many *active* invocations per tenant exist.
    // (Used internally to reason about co-location.)
    std::unordered_map<WorkerId,
        std::unordered_map<TenantId, std::uint64_t>> active_tenants_per_worker_;

    // Co-location counts between tenant pairs.
    std::unordered_map<std::pair<TenantId, TenantId>,
                       std::uint64_t,
                       TenantPairHash> colocations_;

    // per-function counts of cold vs warm starts.
    std::unordered_map<FunctionId, std::uint64_t> function_cold_starts_;
    std::unordered_map<FunctionId, std::uint64_t> function_warm_starts_;

    std::unordered_map<std::pair<TenantId, TenantId>, double, TenantPairHash> first_coloc_time_;

    std::unordered_map<TenantId, std::uint64_t> tenant_arrivals_;
    std::unordered_map<TenantId, std::uint64_t> tenant_drops_;
    std::unordered_map<TenantId, std::vector<double>> tenant_latencies_;
    std::unordered_map<InvocationId, TimePoint> inv_exec_start_;

    // ---- Risk-aware sandbox metrics ----
    bool sandbox_enabled_ = false;

    // Per worker: active invocations (for pair-wise violation checks).
    std::unordered_map<WorkerId,
        std::unordered_map<InvocationId, SandboxActive>> active_sandbox_;

    std::uint64_t violations_total_ = 0;
    std::unordered_map<std::pair<TenantId, TenantId>,
                       std::uint64_t,
                       TenantPairHash> violations_by_pair_;
    std::unordered_map<TenantId, std::uint64_t> violations_by_tenant_;
    std::unordered_set<InvocationId> exposed_invocations_;
    double first_violation_time_ = -1.0;

    std::uint64_t level_starts_[3] = {0, 0, 0};
    std::uint64_t level_cold_[3]   = {0, 0, 0};
    std::uint64_t level_warm_[3]   = {0, 0, 0};
    double        level_service_ms_[3] = {0.0, 0.0, 0.0};

    double overhead_total_ = 0.0;
    double cost_total_     = 0.0;

    bool          slo_enabled_ = false;
    double        slo_latency_ = 0.0;
    std::uint64_t slo_misses_  = 0;

    std::vector<double> all_latencies_;
};

} // namespace kumo
