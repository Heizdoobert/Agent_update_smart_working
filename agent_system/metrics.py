"""Metrics & KPIs — domain-agnostic, file-based (no server, no DB).

Sources: claude-progress.txt, features.json, docs/trace-log/ — computed on demand.
Thresholds are HARD per THIẾT §14.5 / §22 / §18.5:
  context warn@30 / critical@40, KV-cache >80%, in:out <80:1,
  tool count <15 safe / >30 prune, rollback <=0.5%, self-verification >90%,
  token shift ~70%, FLOW retry ceiling = 2.
"""

from __future__ import annotations

import threading
from dataclasses import asdict, dataclass
from typing import Any

# ── Hard ceilings (THIẾT §18.5 / §22) ──────────────────────────────────────
FLOW_RETRY_CEILING = 2          # parallel FLOW loop: fail 2 rounds -> Human Gate (M4)
FLOW_RETRY_CEILING_SINGLE = 3   # single-agent loop keeps 3 (reflect ceiling unchanged)

CONTEXT_WARN = 30               # % of context window
CONTEXT_CRITICAL = 40           # % -> suggest "reset session"
KV_CACHE_TARGET = 80.0          # hit-rate % target
IN_OUT_RATIO_MAX = 80.0         # tokens-in : tokens-out
TOOL_COUNT_SAFE = 15
TOOL_COUNT_PRUNE = 30
ROLLBACK_RATE_MAX = 0.005       # 0.5%
SELF_VERIFICATION_TARGET = 0.90  # 90%
TOKEN_SHIFT_TARGET = 0.70       # ~70%


@dataclass
class Metric:
    name: str
    value: float
    level: str   # safe | warn | critical | no_data
    action: str

    def to_dict(self) -> dict:
        return asdict(self)


def _metric(name: str, value: float, level: str, action: str) -> Metric:
    return Metric(name=name, value=value, level=level, action=action)


def _no_data(name: str, action: str) -> Metric:
    return Metric(name=name, value=float("nan"), level="no_data", action=action)


# ── Context economy (M1, THIẾT §14.5) ──────────────────────────────────────

def context_usage_pct(tokens_used: int | None, window: int | None) -> Metric:
    """Context usage %; warn @30, critical @40 (reset session, no summarization)."""
    # tokens_used=0 is a valid measurement (empty context) — must be 'safe',
    # not 'no_data'. Only None means "caller didn't measure".
    if tokens_used is None or window is None or window <= 0:
        return _no_data("context_usage_pct", "no data — pass tokens_used + context window")
    pct = min(100.0, (tokens_used / window) * 100.0)
    if pct >= CONTEXT_CRITICAL:
        return _metric("context_usage_pct", round(pct, 1), "critical",
                       "RESET SESSION NOW (context >40% — no summarization)")
    if pct >= CONTEXT_WARN:
        return _metric("context_usage_pct", round(pct, 1), "warn",
                       "compact via handoff files (claude-progress.txt) before continuing")
    return _metric("context_usage_pct", round(pct, 1), "safe", "continue")


def kv_cache_hit_rate(hits: int | None, total: int | None) -> Metric:
    """KV-cache hit rate %; target > 80."""
    # hits=0 is a valid (critical) measurement — must not be 'no_data'.
    # Only None means "caller didn't measure".
    if hits is None or total is None or total <= 0:
        return _no_data("kv_cache_hit_rate", "no data — pass hits + total requests")
    rate = min(100.0, (hits / total) * 100.0)
    if rate > KV_CACHE_TARGET:
        return _metric("kv_cache_hit_rate", round(rate, 1), "safe", "target met")
    if rate >= KV_CACHE_TARGET - 20:
        return _metric("kv_cache_hit_rate", round(rate, 1), "warn",
                       "below 80% target — batch similar prompts, reuse prefixes")
    return _metric("kv_cache_hit_rate", round(rate, 1), "critical",
                   "far below 80% — restructure prompts to share prefixes")


def input_output_ratio(in_tokens: int | None, out_tokens: int | None) -> Metric:
    """Tokens-in : tokens-out ratio; target < 80:1."""
    if not in_tokens or not out_tokens or out_tokens <= 0:
        return _no_data("input_output_ratio", "no data — pass in_tokens + out_tokens")
    ratio = in_tokens / out_tokens
    if ratio < IN_OUT_RATIO_MAX:
        return _metric("input_output_ratio", round(ratio, 1), "safe", "continue")
    if ratio < IN_OUT_RATIO_MAX * 2:
        return _metric("input_output_ratio", round(ratio, 1), "warn",
                       ">80:1 — trim context (FEATURE_MAP lazy loading)")
    return _metric("input_output_ratio", round(ratio, 1), "critical",
                   ">>80:1 — context bloat; reset session + re-verify from handoff files")


def tool_count(n: int | None) -> Metric:
    """Registered tools; <15 safe, >30 prune."""
    if n is None or n < 0:
        return _no_data("tool_count", "no data — pass registered tool count")
    if n < TOOL_COUNT_SAFE:
        return _metric("tool_count", float(n), "safe", "continue")
    if n <= TOOL_COUNT_PRUNE:
        return _metric("tool_count", float(n), "warn",
                       ">15 tools — group rarely-used tools behind one dispatcher")
    return _metric("tool_count", float(n), "critical",
                   ">30 tools — PRUNE; every tool eats context budget")


# ── KPI North Star (M2, THIẾT §22) ─────────────────────────────────────────

def rollback_rate(reverted: int | None, total: int | None) -> Metric:
    """Reverted / total changes; North Star <= 0.5%."""
    if reverted is None or total is None or total <= 0:
        return _no_data("rollback_rate", "no data — count reverts (git 'Revert' + features.json rolled_back)")
    rate = reverted / total
    if rate <= ROLLBACK_RATE_MAX:
        return _metric("rollback_rate", round(rate, 4), "safe", "within 0.5% target")
    if rate <= ROLLBACK_RATE_MAX * 5:
        return _metric("rollback_rate", round(rate, 4), "warn",
                       ">0.5% — run ERROR_ANALYSIS on trace-log to find the pattern")
    return _metric("rollback_rate", round(rate, 4), "critical",
                   "rollback storm — stop shipping, audit verification step")


def self_verification_rate(proven: int | None, total: int | None) -> Metric:
    """Claims proven with evidence / total claims; target > 90%."""
    if proven is None or total is None or total <= 0:
        return _no_data("self_verification_rate", "no data — mark proven/total in features.json")
    rate = proven / total
    if rate > SELF_VERIFICATION_TARGET:
        return _metric("self_verification_rate", round(rate, 4), "safe", "target met (>90%)")
    if rate >= SELF_VERIFICATION_TARGET - 0.10:
        return _metric("self_verification_rate", round(rate, 4), "warn",
                       "<=90% — every 'done' must cite evidence + commit SHA (rules §8)")
    return _metric("self_verification_rate", round(rate, 4), "critical",
                   "<<90% — verification theater; enforce SESSION_RITUAL step 3")


def token_shift_to_verification(verify_tokens: int | None, total_tokens: int | None) -> Metric:
    """Share of tokens spent verifying; target ~70% (estimate from trace-log)."""
    if verify_tokens is None or total_tokens is None or total_tokens <= 0:
        return _no_data("token_shift_to_verification",
                        "no data — estimate verify tokens from trace-log (marked estimate)")
    share = min(1.0, verify_tokens / total_tokens)
    if share >= TOKEN_SHIFT_TARGET - 0.10:
        return _metric("token_shift_to_verification", round(share, 3), "safe",
                       "near ~70% target (estimate)")
    return _metric("token_shift_to_verification", round(share, 3), "warn",
                   "well below ~70% — verification under-invested; add verify_cli checks")


# ── Aggregate dashboard (M3/M6) ────────────────────────────────────────────

def compute_dashboard() -> list:
    """8-metric dashboard with whatever data is available (never crashes on missing files)."""
    return [
        context_usage_pct(None, None),
        kv_cache_hit_rate(None, None),
        input_output_ratio(None, None),
        tool_count(None),
        rollback_rate(None, None),
        self_verification_rate(None, None),
        token_shift_to_verification(None, None),
        Metric(name="flow_retry_ceiling", value=float(FLOW_RETRY_CEILING), level="safe",
               action="parallel FLOW loop: 2 fails -> Human Gate (THIẾT §18.5)"),
    ]


def flow_should_handoff(failed_rounds: int, parallel: bool = True) -> bool:
    """Human Gate policy (M4): parallel FLOW loop -> handoff after 2 failed rounds;
    single-agent loop keeps 3. NEVER higher than these ceilings."""
    ceiling = FLOW_RETRY_CEILING if parallel else FLOW_RETRY_CEILING_SINGLE
    return failed_rounds >= ceiling


# ── Runtime Telemetry (live in-process accounting, no files, no server) ─────
#
# Complements the file-based KPI dashboard above. The collector is an in-memory,
# thread-safe (RLock) accumulator for the three runtime hot paths of the MCP
# gateway: RRF semantic search, memory-prior estimation, and MCP dispatch
# (token budget accounting). It is stateless across processes by design — each
# process keeps its own view — which is exactly what a stateless MCP concurrency
# model needs. No persistence, no I/O, no new dependencies.


class RuntimeTelemetryCollector:
    """Thread-safe in-memory accumulator for runtime telemetry counters.

    Every ``record_*`` method is guarded by a single :class:`threading.RLock`,
    so concurrent dispatches from multiple MCP threads accumulate consistently.
    The collector stores raw sums/counts and derives its snapshot on demand
    (``snapshot()``); ``reset()`` clears all state for test isolation.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        # RRF semantic search
        self._rrf_count: int = 0
        self._rrf_latency_ms_sum: float = 0.0
        self._rrf_latency_ms_max: float = 0.0
        self._parent_bytes_total: int = 0
        # Memory-prior estimation
        self._prior_total_actions: int = 0
        self._prior_hit_actions: int = 0
        # MCP dispatch token-budget accounting
        self._dispatch_count: int = 0
        self._dispatch_util_sum: float = 0.0
        self._dispatch_util_max: float = 0.0
        # v0.5 per-tool breakdown (populated by record_mcp_dispatch)
        self._by_tool: dict[str, dict[str, float | int]] = {}

    # ── recorders ──────────────────────────────────────────────────────────
    def record_rrf_search(self, latency_ms: float, parent_expansion_bytes: int) -> None:
        """Accumulate one hybrid (RRF) semantic-search call."""
        with self._lock:
            self._rrf_count += 1
            self._rrf_latency_ms_sum += latency_ms
            if latency_ms > self._rrf_latency_ms_max:
                self._rrf_latency_ms_max = latency_ms
            self._parent_bytes_total += parent_expansion_bytes

    def record_prior_estimation(self, hits: int, total_actions: int) -> None:
        """Accumulate one prior-estimation pass (hits = non-neutral actions)."""
        with self._lock:
            self._prior_total_actions += total_actions
            self._prior_hit_actions += hits

    def record_mcp_dispatch(self, tool_name: str, out_bytes: int, budget_bytes: int) -> None:
        """Accumulate one MCP dispatch (token-budget utilization is derived).

        v0.5: also tracks a per-tool breakdown (``snapshot()["by_tool"]``) so
        the CLI ``metrics --by-tool`` can show which tool drives the budget.
        """
        key = str(tool_name or "unknown").strip() or "unknown"
        with self._lock:
            self._dispatch_count += 1
            # Clamp to >=0 so a negative out_bytes (defensive misuse) cannot
            # drag the utilization average below zero — mirrors record_token_usage.
            out = out_bytes if out_bytes > 0 else 0
            utilization = (out / budget_bytes) if budget_bytes > 0 else 0.0
            self._dispatch_util_sum += utilization
            if utilization > self._dispatch_util_max:
                self._dispatch_util_max = utilization
            # Per-tool accumulation (same lock, same clamped values).
            entry = self._by_tool.get(key)
            if entry is None:
                entry = {
                    "calls": 0,
                    "total_bytes": 0,
                    "max_bytes": 0,
                    "util_sum": 0.0,
                    "util_max": 0.0,
                }
                self._by_tool[key] = entry
            entry["calls"] += 1
            entry["total_bytes"] += out
            if out > entry["max_bytes"]:
                entry["max_bytes"] = out
            entry["util_sum"] += utilization
            if utilization > entry["util_max"]:
                entry["util_max"] = utilization

    # ── snapshot / reset ───────────────────────────────────────────────────
    def snapshot(self) -> dict[str, Any]:
        """Derive aggregate metrics from the accumulated raw state."""
        with self._lock:
            by_tool: dict[str, dict[str, float | int]] = {}
            for name, e in self._by_tool.items():
                calls = int(e["calls"])
                total_bytes = int(e["total_bytes"])
                by_tool[name] = {
                    "calls": calls,
                    "total_bytes": total_bytes,
                    "avg_bytes": round(total_bytes / calls) if calls else 0,
                    "max_bytes": int(e["max_bytes"]),
                    "utilization_avg": round(float(e["util_sum"]) / calls, 4) if calls else 0.0,
                    "utilization_max": round(float(e["util_max"]), 4),
                }
            return {
                "rrf_search_count": self._rrf_count,
                "rrf_latency_ms_avg": (
                    round(self._rrf_latency_ms_sum / self._rrf_count, 3) if self._rrf_count else 0.0
                ),
                "rrf_latency_ms_max": round(self._rrf_latency_ms_max, 3),
                "parent_expansion_bytes_total": self._parent_bytes_total,
                "parent_expansion_bytes_avg": (
                    self._parent_bytes_total // self._rrf_count if self._rrf_count else 0
                ),
                "prior_hit_rate": (
                    round(self._prior_hit_actions / self._prior_total_actions, 4)
                    if self._prior_total_actions
                    else 0.0
                ),
                "mcp_dispatch_count": self._dispatch_count,
                "token_budget_utilization_avg": (
                    round(self._dispatch_util_sum / self._dispatch_count, 4)
                    if self._dispatch_count
                    else 0.0
                ),
                "token_budget_utilization_max": round(self._dispatch_util_max, 4),
                # v0.5 per-tool breakdown (extra key — the 9 aggregate keys above
                # are unchanged, and compute_runtime_metrics still returns 9).
                "by_tool": by_tool,
            }

    def reset(self) -> None:
        """Clear all accumulated state (test isolation)."""
        with self._lock:
            self._rrf_count = 0
            self._rrf_latency_ms_sum = 0.0
            self._rrf_latency_ms_max = 0.0
            self._parent_bytes_total = 0
            self._prior_total_actions = 0
            self._prior_hit_actions = 0
            self._dispatch_count = 0
            self._dispatch_util_sum = 0.0
            self._dispatch_util_max = 0.0
            self._by_tool = {}


# Process-wide default instance (lazy, guarded). One collector per process is
# enough for stateless MCP concurrency; tests inject their own instance.
_DEFAULT_TELEMETRY: RuntimeTelemetryCollector | None = None
_DEFAULT_TELEMETRY_LOCK = threading.Lock()


def get_default_telemetry() -> RuntimeTelemetryCollector:
    """Return the process-wide default collector, creating it on first use."""
    global _DEFAULT_TELEMETRY
    if _DEFAULT_TELEMETRY is None:
        with _DEFAULT_TELEMETRY_LOCK:
            if _DEFAULT_TELEMETRY is None:
                _DEFAULT_TELEMETRY = RuntimeTelemetryCollector()
    return _DEFAULT_TELEMETRY


def compute_runtime_metrics(collector: RuntimeTelemetryCollector | None = None) -> list[Metric]:
    """Convert a collector's snapshot into a list of :class:`Metric`.

    Returns ``level="no_data"`` for every entry when no runtime call has been
    recorded yet, so ``cmd_metrics`` can append a Runtime Telemetry section
    without altering the 8-metric default of :func:`compute_dashboard`.
    """
    c = collector if collector is not None else get_default_telemetry()
    s = c.snapshot()
    has_rrf = s["rrf_search_count"] > 0
    # A collector that only ran memory-prior estimation (no search, no dispatch)
    # still has recorded data — treat prior_hit_rate > 0 as "has data" so we
    # don't report a prior-only collector as all-no_data.
    has_prior = s["prior_hit_rate"] > 0.0 or s["parent_expansion_bytes_total"] > 0
    has_dispatch = s["mcp_dispatch_count"] > 0

    if not (has_rrf or has_dispatch or has_prior):
        return [
            _no_data("rrf_search_count", "no data — record RRF semantic searches"),
            _no_data("rrf_latency_ms_avg", "no data — record RRF semantic searches"),
            _no_data("rrf_latency_ms_max", "no data — record RRF semantic searches"),
            _no_data("parent_expansion_bytes_total", "no data — expand parent traces/recipes"),
            _no_data("parent_expansion_bytes_avg", "no data — expand parent traces/recipes"),
            _no_data("prior_hit_rate", "no data — run memory-prior estimation"),
            _no_data("mcp_dispatch_count", "no data — dispatch MCP tools"),
            _no_data("token_budget_utilization_avg", "no data — dispatch MCP tools"),
            _no_data("token_budget_utilization_max", "no data — dispatch MCP tools"),
        ]

    # Level heuristic for token-budget utilization: warn >=80%, critical >=95%.
    util_max = s["token_budget_utilization_max"]
    if util_max >= 0.95:
        util_level, util_action = "critical", "MCP output near budget ceiling — prune/compact"
    elif util_max >= 0.80:
        util_level, util_action = "warn", "MCP output approaching budget — trim context"
    else:
        util_level, util_action = "safe", "within budget"

    return [
        _metric("rrf_search_count", float(s["rrf_search_count"]), "safe",
                "hybrid RRF semantic-search calls recorded" if has_rrf else "no data"),
        _metric("rrf_latency_ms_avg", s["rrf_latency_ms_avg"], "safe", "avg RRF search latency (ms)"),
        _metric("rrf_latency_ms_max", s["rrf_latency_ms_max"], "safe", "max RRF search latency (ms)"),
        _metric("parent_expansion_bytes_total", float(s["parent_expansion_bytes_total"]), "safe",
                "total parent trace/recipe bytes attached"),
        _metric("parent_expansion_bytes_avg", float(s["parent_expansion_bytes_avg"]), "safe",
                "avg parent expansion bytes per search"),
        _metric("prior_hit_rate", s["prior_hit_rate"],
                "safe" if s["prior_hit_rate"] > 0 else "warn",
                "share of actions with a non-neutral prior" if has_prior else "no prior hits"),
        _metric("mcp_dispatch_count", float(s["mcp_dispatch_count"]), "safe",
                "MCP tool dispatches recorded" if has_dispatch else "no data"),
        _metric("token_budget_utilization_avg", s["token_budget_utilization_avg"], util_level, util_action),
        _metric("token_budget_utilization_max", util_max, util_level, util_action),
    ]
