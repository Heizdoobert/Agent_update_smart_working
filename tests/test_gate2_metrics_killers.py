"""Observable-behavior tests that kill surviving mutants in ``agent_system.metrics`` (Gate 2).

Pins exact metric names, levels, action strings (what the CLI prints), rounding
precision, boundary operators, the no-data contract and the runtime collector's
accumulation/reset semantics. Pure in-process: no I/O, no network, no embedding.
"""

from __future__ import annotations

import math

import pytest

from agent_system import metrics as M
from agent_system.core.budget import context_usage
from agent_system.metrics import (
    RuntimeTelemetryCollector,
    compute_runtime_metrics,
    context_usage_pct,
    flow_should_handoff,
    input_output_ratio,
    kv_cache_hit_rate,
    rollback_rate,
    self_verification_rate,
    token_shift_to_verification,
    tool_count,
)

KV_WARN = "below 80% target — batch similar prompts, reuse prefixes"
KV_CRIT = "far below 80% — restructure prompts to share prefixes"
IO_WARN = ">80:1 — trim context (FEATURE_MAP lazy loading)"
IO_CRIT = ">>80:1 — context bloat; reset session + re-verify from handoff files"
TOOL_WARN = ">15 tools — group rarely-used tools behind one dispatcher"
TOOL_CRIT = ">30 tools — PRUNE; every tool eats context budget"
RB_WARN = ">0.5% — run ERROR_ANALYSIS on trace-log to find the pattern"
RB_CRIT = "rollback storm — stop shipping, audit verification step"
SV_WARN = "<=90% — every 'done' must cite evidence + commit SHA (rules §8)"
SV_CRIT = "<<90% — verification theater; enforce SESSION_RITUAL step 3"
TS_SAFE = "near ~70% target (estimate)"
TS_WARN = "well below ~70% — verification under-invested; add verify_cli checks"
UTIL_WARN = "MCP output approaching budget — trim context"
UTIL_CRIT = "MCP output near budget ceiling — prune/compact"


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setenv("AGENT_SYSTEM_NO_EMBED", "1")
    monkeypatch.chdir(tmp_path)


def _check(m: M.Metric, name: str, value: float, level: str, action: str) -> None:
    assert m.name == name
    if math.isnan(value):
        assert math.isnan(m.value)
    else:
        assert m.value == value
    assert m.level == level
    assert m.action == action


# ── context_usage_pct: name, value, no-data action ─────────────────────────

def test_context_no_data_keeps_name_and_budget_action():
    m = context_usage_pct(None, None)
    _check(m, "context_usage_pct", math.nan, "no_data", context_usage(None, None)[2])
    assert m.action


@pytest.mark.parametrize(
    ("used", "window", "value", "level"),
    [(29, 100, 29.0, "safe"), (30, 100, 30.0, "warn"), (40, 100, 40.0, "critical"), (1, 3, 33.3, "warn")],
)
def test_context_value_name_and_level(used, window, value, level):
    _check(context_usage_pct(used, window), "context_usage_pct", value, level, context_usage(used, window)[2])


# ── kv_cache_hit_rate: boundaries, clamp, rounding, exact actions ──────────

@pytest.mark.parametrize(
    ("hits", "total", "value", "level", "action"),
    [
        (81, 100, 81.0, "safe", "target met"),
        (80, 100, 80.0, "warn", KV_WARN),
        (60, 100, 60.0, "warn", KV_WARN),
        (59, 100, 59.0, "critical", KV_CRIT),
        (1, 3, 33.3, "critical", KV_CRIT),
        (1, 2, 50.0, "critical", KV_CRIT),
        (150, 100, 100.0, "safe", "target met"),
        (0, 5, 0.0, "critical", KV_CRIT),
        (1, 1, 100.0, "safe", "target met"),
        (10, 12, 83.3, "safe", "target met"),
        (2, 3, 66.7, "warn", KV_WARN),
    ],
)
def test_kv_cache_levels_values_actions(hits, total, value, level, action):
    _check(kv_cache_hit_rate(hits, total), "kv_cache_hit_rate", value, level, action)


@pytest.mark.parametrize(("hits", "total"), [(None, None), (5, None), (None, 5), (5, 0), (5, -1)])
def test_kv_cache_no_data_for_any_missing_or_empty_total(hits, total):
    _check(kv_cache_hit_rate(hits, total), "kv_cache_hit_rate", math.nan, "no_data", "no data — pass hits + total requests")


# ── input_output_ratio ─────────────────────────────────────────────────────

@pytest.mark.parametrize(
    ("tin", "tout", "value", "level", "action"),
    [
        (79, 1, 79.0, "safe", "continue"),
        (80, 1, 80.0, "warn", IO_WARN),
        (159, 1, 159.0, "warn", IO_WARN),
        (160, 1, 160.0, "critical", IO_CRIT),
        (200, 1, 200.0, "critical", IO_CRIT),
        (10, 3, 3.3, "safe", "continue"),
        (256, 3, 85.3, "warn", IO_WARN),
        (500, 3, 166.7, "critical", IO_CRIT),
    ],
)
def test_io_ratio_levels_values_actions(tin, tout, value, level, action):
    _check(input_output_ratio(tin, tout), "input_output_ratio", value, level, action)


@pytest.mark.parametrize(("tin", "tout"), [(None, None), (5, None), (None, 5), (0, 5), (5, 0)])
def test_io_ratio_no_data(tin, tout):
    _check(input_output_ratio(tin, tout), "input_output_ratio", math.nan, "no_data", "no data — pass in_tokens + out_tokens")


# ── tool_count ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    ("n", "value", "level", "action"),
    [
        (0, 0.0, "safe", "continue"),
        (14, 14.0, "safe", "continue"),
        (15, 15.0, "warn", TOOL_WARN),
        (30, 30.0, "warn", TOOL_WARN),
        (31, 31.0, "critical", TOOL_CRIT),
    ],
)
def test_tool_count_levels_values_actions(n, value, level, action):
    _check(tool_count(n), "tool_count", value, level, action)


@pytest.mark.parametrize("n", [None, -1])
def test_tool_count_no_data(n):
    _check(tool_count(n), "tool_count", math.nan, "no_data", "no data — pass registered tool count")


# ── rollback_rate: 0.5% / 2.5% boundaries, rounding to 4 places ────────────

@pytest.mark.parametrize(
    ("reverted", "total", "value", "level", "action"),
    [
        (0, 1, 0.0, "safe", "within 0.5% target"),
        (1, 200, 0.005, "safe", "within 0.5% target"),
        (1, 300, 0.0033, "safe", "within 0.5% target"),
        (5, 200, 0.025, "warn", RB_WARN),
        (2, 300, 0.0067, "warn", RB_WARN),
        (27, 1000, 0.027, "critical", RB_CRIT),
        (1, 3, 0.3333, "critical", RB_CRIT),
    ],
)
def test_rollback_levels_values_actions(reverted, total, value, level, action):
    _check(rollback_rate(reverted, total), "rollback_rate", value, level, action)


@pytest.mark.parametrize(("reverted", "total"), [(None, None), (1, None), (None, 5), (1, 0)])
def test_rollback_no_data(reverted, total):
    _check(rollback_rate(reverted, total), "rollback_rate", math.nan, "no_data",
           "no data — count reverts (git 'Revert' + features.json rolled_back)")


# ── self_verification_rate: >90% target, >=80% warn band ───────────────────

@pytest.mark.parametrize(
    ("proven", "total", "value", "level", "action"),
    [
        (91, 100, 0.91, "safe", "target met (>90%)"),
        (29, 30, 0.9667, "safe", "target met (>90%)"),
        (24, 27, 0.8889, "warn", SV_WARN),
        (1, 1, 1.0, "safe", "target met (>90%)"),
        (90, 100, 0.9, "warn", SV_WARN),
        (80, 100, 0.8, "warn", SV_WARN),
        (79, 100, 0.79, "critical", SV_CRIT),
        (1, 3, 0.3333, "critical", SV_CRIT),
    ],
)
def test_self_verification_levels_values_actions(proven, total, value, level, action):
    _check(self_verification_rate(proven, total), "self_verification_rate", value, level, action)


@pytest.mark.parametrize(("proven", "total"), [(None, None), (5, None), (None, 5), (5, 0), (1, 0)])
def test_self_verification_no_data(proven, total):
    _check(self_verification_rate(proven, total), "self_verification_rate", math.nan, "no_data",
           "no data — mark proven/total in features.json")


# ── token_shift_to_verification: 60% band, clamp at 1.0, round to 3 ────────

@pytest.mark.parametrize(
    ("verify", "total", "value", "level", "action"),
    [
        (60, 100, 0.6, "safe", TS_SAFE),
        (2, 3, 0.667, "safe", TS_SAFE),
        (70, 100, 0.7, "safe", TS_SAFE),
        (1, 1, 1.0, "safe", TS_SAFE),
        (150, 100, 1.0, "safe", TS_SAFE),
        (59, 100, 0.59, "warn", TS_WARN),
        (0, 5, 0.0, "warn", TS_WARN),
        (1, 3, 0.333, "warn", TS_WARN),
    ],
)
def test_token_shift_levels_values_actions(verify, total, value, level, action):
    _check(token_shift_to_verification(verify, total), "token_shift_to_verification", value, level, action)


@pytest.mark.parametrize(("verify", "total"), [(None, None), (5, None), (None, 5), (1, 0), (5, 0)])
def test_token_shift_no_data(verify, total):
    _check(token_shift_to_verification(verify, total), "token_shift_to_verification", math.nan, "no_data",
           "no data — estimate verify tokens from trace-log (marked estimate)")


# ── flow_should_handoff: default is the parallel ceiling ───────────────────

def test_flow_handoff_default_uses_parallel_ceiling():
    assert flow_should_handoff(2) is True
    assert flow_should_handoff(1) is False


# ── RuntimeTelemetryCollector: accumulation, clamping, rounding ────────────

def test_rrf_snapshot_rounding_max_and_parent_average():
    c = RuntimeTelemetryCollector()
    c.record_rrf_search(1.23456, 7)
    c.record_rrf_search(0.5, 3)
    s = c.snapshot()
    assert s["rrf_search_count"] == 2
    assert s["rrf_latency_ms_avg"] == 0.867
    assert s["rrf_latency_ms_max"] == 1.235
    assert s["parent_expansion_bytes_total"] == 10
    assert s["parent_expansion_bytes_avg"] == 5

    c.record_rrf_search(0.1, 0)  # 10 bytes over 3 searches -> integer average 3
    assert c.snapshot()["parent_expansion_bytes_avg"] == 3


def test_dispatch_negative_and_zero_bytes_are_clamped_to_zero():
    c = RuntimeTelemetryCollector()
    c.record_mcp_dispatch("t", -5, 100)
    c.record_mcp_dispatch("t", 0, 100)
    assert c.snapshot()["by_tool"]["t"] == {
        "calls": 2,
        "total_bytes": 0,
        "avg_bytes": 0,
        "max_bytes": 0,
        "utilization_avg": 0.0,
        "utilization_max": 0.0,
    }


def test_dispatch_one_byte_and_budget_of_one_are_counted():
    c = RuntimeTelemetryCollector()
    c.record_mcp_dispatch("t", 1, 1)
    assert c.snapshot()["by_tool"]["t"] == {
        "calls": 1,
        "total_bytes": 1,
        "avg_bytes": 1,
        "max_bytes": 1,
        "utilization_avg": 1.0,
        "utilization_max": 1.0,
    }


def test_dispatch_utilization_rounds_to_four_places_globally_and_per_tool():
    c = RuntimeTelemetryCollector()
    c.record_mcp_dispatch("u", 1, 3)
    s = c.snapshot()
    assert s["token_budget_utilization_avg"] == 0.3333
    assert s["token_budget_utilization_max"] == 0.3333
    assert s["by_tool"]["u"]["utilization_avg"] == 0.3333
    assert s["by_tool"]["u"]["utilization_max"] == 0.3333


def test_dispatch_zero_budget_yields_zero_utilization():
    c = RuntimeTelemetryCollector()
    c.record_mcp_dispatch("t", 5, 0)
    assert c.snapshot()["token_budget_utilization_max"] == 0.0


def test_reset_restores_rrf_state():
    c = RuntimeTelemetryCollector()
    c.record_rrf_search(9.0, 9)
    c.reset()
    c.record_rrf_search(0.5, 0)
    s = c.snapshot()
    assert s["rrf_latency_ms_avg"] == 0.5
    assert s["rrf_latency_ms_max"] == 0.5


def test_reset_restores_prior_and_dispatch_state():
    c = RuntimeTelemetryCollector()
    c.record_prior_estimation(hits=3, total_actions=3)
    c.record_mcp_dispatch("t", 90, 100)
    c.reset()
    c.record_prior_estimation(hits=1, total_actions=2)
    c.record_mcp_dispatch("t", 50, 100)
    s = c.snapshot()
    assert s["prior_hit_rate"] == 0.5
    assert s["token_budget_utilization_avg"] == 0.5
    assert s["token_budget_utilization_max"] == 0.5


def test_default_telemetry_is_lazy_singleton(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(M, "_DEFAULT_TELEMETRY", None)
    first = M.get_default_telemetry()
    assert isinstance(first, RuntimeTelemetryCollector)
    assert M.get_default_telemetry() is first


# ── compute_runtime_metrics: no-data block, levels, actions ────────────────

_RRF_NO = "no data — record RRF semantic searches"
_PAR_NO = "no data — expand parent traces/recipes"
_DISP_NO = "no data — dispatch MCP tools"
NO_DATA_ACTIONS = {
    "rrf_search_count": _RRF_NO,
    "rrf_latency_ms_avg": _RRF_NO,
    "rrf_latency_ms_max": _RRF_NO,
    "parent_expansion_bytes_total": _PAR_NO,
    "parent_expansion_bytes_avg": _PAR_NO,
    "prior_hit_rate": "no data — run memory-prior estimation",
    "mcp_dispatch_count": _DISP_NO,
    "token_budget_utilization_avg": _DISP_NO,
    "token_budget_utilization_max": _DISP_NO,
}


def _by_name(c: RuntimeTelemetryCollector) -> dict[str, M.Metric]:
    return {m.name: m for m in compute_runtime_metrics(c)}


def test_empty_collector_reports_all_nine_metrics_as_no_data():
    ms = compute_runtime_metrics(RuntimeTelemetryCollector())
    assert [m.name for m in ms] == list(NO_DATA_ACTIONS)
    for m in ms:
        _check(m, m.name, math.nan, "no_data", NO_DATA_ACTIONS[m.name])


def test_single_rrf_search_counts_as_data_without_prior_or_dispatch():
    c = RuntimeTelemetryCollector()
    c.record_rrf_search(2.0, 0)
    d = _by_name(c)
    _check(d["rrf_search_count"], "rrf_search_count", 1.0, "safe", "hybrid RRF semantic-search calls recorded")
    _check(d["rrf_latency_ms_avg"], "rrf_latency_ms_avg", 2.0, "safe", "avg RRF search latency (ms)")
    _check(d["rrf_latency_ms_max"], "rrf_latency_ms_max", 2.0, "safe", "max RRF search latency (ms)")
    _check(d["parent_expansion_bytes_total"], "parent_expansion_bytes_total", 0.0, "safe",
           "total parent trace/recipe bytes attached")
    _check(d["parent_expansion_bytes_avg"], "parent_expansion_bytes_avg", 0.0, "safe", "avg parent expansion bytes per search")
    _check(d["prior_hit_rate"], "prior_hit_rate", 0.0, "warn", "no prior hits")
    _check(d["mcp_dispatch_count"], "mcp_dispatch_count", 0.0, "safe", "no data")
    _check(d["token_budget_utilization_avg"], "token_budget_utilization_avg", 0.0, "safe", "within budget")
    _check(d["token_budget_utilization_max"], "token_budget_utilization_max", 0.0, "safe", "within budget")


def test_prior_only_estimation_counts_as_data():
    c = RuntimeTelemetryCollector()
    c.record_prior_estimation(hits=1, total_actions=2)
    d = _by_name(c)
    _check(d["prior_hit_rate"], "prior_hit_rate", 0.5, "safe", "share of actions with a non-neutral prior")
    _check(d["rrf_search_count"], "rrf_search_count", 0.0, "safe", "no data")


def test_zero_hit_prior_with_parent_expansion_still_labelled_as_share():
    c = RuntimeTelemetryCollector()
    c.record_rrf_search(1.0, 1)
    c.record_prior_estimation(hits=0, total_actions=4)
    d = _by_name(c)
    _check(d["prior_hit_rate"], "prior_hit_rate", 0.0, "warn", "share of actions with a non-neutral prior")


def test_all_prior_without_hits_or_parent_is_still_no_data():
    c = RuntimeTelemetryCollector()
    c.record_prior_estimation(hits=0, total_actions=5)
    assert all(m.level == "no_data" for m in compute_runtime_metrics(c))


@pytest.mark.parametrize(
    ("out", "budget", "level", "action"),
    [
        (79, 100, "safe", "within budget"),
        (80, 100, "warn", UTIL_WARN),
        (94, 100, "warn", UTIL_WARN),
        (95, 100, "critical", UTIL_CRIT),
    ],
)
def test_dispatch_only_budget_levels_and_actions(out, budget, level, action):
    c = RuntimeTelemetryCollector()
    c.record_mcp_dispatch("t", out, budget)
    d = _by_name(c)
    value = out / budget
    _check(d["mcp_dispatch_count"], "mcp_dispatch_count", 1.0, "safe", "MCP tool dispatches recorded")
    _check(d["token_budget_utilization_avg"], "token_budget_utilization_avg", value, level, action)
    _check(d["token_budget_utilization_max"], "token_budget_utilization_max", value, level, action)


def test_budget_level_follows_maximum_not_average():
    c = RuntimeTelemetryCollector()
    c.record_mcp_dispatch("t", 10, 100)
    c.record_mcp_dispatch("t", 90, 100)
    d = _by_name(c)
    _check(d["token_budget_utilization_avg"], "token_budget_utilization_avg", 0.5, "warn", UTIL_WARN)
    _check(d["token_budget_utilization_max"], "token_budget_utilization_max", 0.9, "warn", UTIL_WARN)
