"""Tests for the runtime telemetry + session token accounting feature set.

Covers:
  1. ``RuntimeTelemetryCollector`` — precise aggregation, ``no_data`` state,
     thread-safety, and ``reset``/singleton behavior.
  2. ``SemanticMemory.search`` — RRF search records latency + parent bytes
     to the injected collector.
  3. ``MemoryPriorEstimator.estimate`` — prior-hit accounting.
  4. ``SessionManager.record_token_usage`` + ``MCP dispatch`` — persistent
     token accounting, safe/warn/critical thresholds, per-tool breakdown.

All tests use isolated temp SQLite DBs and inject explicit collector instances
so they never depend on (or leak into) the process-wide default.
"""

from __future__ import annotations

import math
import threading
import time

import pytest

from agent_system.core.contracts import TraceRecord
from agent_system.core.session import Session, SessionManager, estimate_tokens
from agent_system.mcp.tools import CognitiveToolsDispatcher
from agent_system.memory.episodic import EpisodicMemory
from agent_system.memory.semantic import SemanticMemory
from agent_system.metrics import (
    RuntimeTelemetryCollector,
    compute_runtime_metrics,
    get_default_telemetry,
)
from agent_system.reasoning.priors import MemoryPriorEstimator
from agent_system.reasoning.transition import ActionDefinition
from agent_system.storage.sqlite_store import SQLiteStore

# ── shared fixtures ────────────────────────────────────────────────────────


@pytest.fixture
def store(tmp_path) -> SQLiteStore:
    return SQLiteStore(tmp_path / "telemetry.db")


@pytest.fixture
def collector() -> RuntimeTelemetryCollector:
    return RuntimeTelemetryCollector()


@pytest.fixture
def semantic(store) -> SemanticMemory:
    return SemanticMemory(store=store)


# ── 1. RuntimeTelemetryCollector ──────────────────────────────────────────


def test_collector_empty_snapshot_all_zero():
    s = RuntimeTelemetryCollector().snapshot()
    assert s["rrf_search_count"] == 0
    assert s["rrf_latency_ms_avg"] == 0.0
    assert s["rrf_latency_ms_max"] == 0.0
    assert s["parent_expansion_bytes_total"] == 0
    assert s["parent_expansion_bytes_avg"] == 0
    assert s["prior_hit_rate"] == 0.0
    assert s["mcp_dispatch_count"] == 0
    assert s["token_budget_utilization_avg"] == 0.0
    assert s["token_budget_utilization_max"] == 0.0


def test_collector_records_rrf_search_aggregation(collector: RuntimeTelemetryCollector):
    collector.record_rrf_search(12.0, 300)
    collector.record_rrf_search(28.0, 500)
    collector.record_rrf_search(50.0, 200)
    s = collector.snapshot()
    assert s["rrf_search_count"] == 3
    assert s["rrf_latency_ms_avg"] == pytest.approx(30.0, abs=1e-6)  # (12+28+50)/3
    assert s["rrf_latency_ms_max"] == 50.0
    assert s["parent_expansion_bytes_total"] == 1000
    assert s["parent_expansion_bytes_avg"] == 333  # 1000 // 3


def test_collector_records_prior_estimation(collector: RuntimeTelemetryCollector):
    collector.record_prior_estimation(1, 2)
    collector.record_prior_estimation(2, 2)
    collector.record_prior_estimation(0, 2)
    s = collector.snapshot()
    assert s["prior_hit_rate"] == pytest.approx(0.5)  # (1+2+0) / (2+2+2) = 3/6


def test_collector_records_mcp_dispatch(collector: RuntimeTelemetryCollector):
    collector.record_mcp_dispatch("agent_scan", 8000, 16_384)
    collector.record_mcp_dispatch("agent_memory_search", 40_000, 49_152)
    s = collector.snapshot()
    assert s["mcp_dispatch_count"] == 2
    # avg = (8000/16384 + 40000/49152) / 2, rounded to 4 decimals by snapshot()
    expected = round((8000 / 16_384 + 40_000 / 49_152) / 2, 4)
    assert s["token_budget_utilization_avg"] == pytest.approx(expected, abs=1e-6)
    assert s["token_budget_utilization_max"] == pytest.approx(round(40_000 / 49_152, 4), abs=1e-6)


def test_collector_zero_budget_dispatch_is_safe(collector: RuntimeTelemetryCollector):
    # budget_bytes=0 -> utilization 0, no ZeroDivisionError
    collector.record_mcp_dispatch("t", 1000, 0)
    s = collector.snapshot()
    assert s["mcp_dispatch_count"] == 1
    assert s["token_budget_utilization_max"] == 0.0


def test_collector_reset_clears_state(collector: RuntimeTelemetryCollector):
    collector.record_rrf_search(10.0, 100)
    collector.record_mcp_dispatch("t", 100, 1000)
    collector.reset()
    s = collector.snapshot()
    assert s["rrf_search_count"] == 0
    assert s["mcp_dispatch_count"] == 0
    assert s["parent_expansion_bytes_total"] == 0
    assert s["token_budget_utilization_max"] == 0.0


def test_get_default_telemetry_is_singleton():
    assert get_default_telemetry() is get_default_telemetry()


def test_collector_thread_safety():
    c = RuntimeTelemetryCollector()
    n_threads = 8
    per_thread = 100
    barrier = threading.Barrier(n_threads)

    def worker() -> None:
        barrier.wait()
        for _ in range(per_thread):
            c.record_rrf_search(1.0, 10)
            c.record_mcp_dispatch("t", 50, 100)
            c.record_prior_estimation(1, 2)

    threads = [threading.Thread(target=worker) for _ in range(n_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    s = c.snapshot()
    expected = n_threads * per_thread
    assert s["rrf_search_count"] == expected
    assert s["parent_expansion_bytes_total"] == expected * 10
    assert s["mcp_dispatch_count"] == expected
    assert s["prior_hit_rate"] == pytest.approx(0.5)


def test_compute_runtime_metrics_no_data_when_empty():
    metrics = compute_runtime_metrics(RuntimeTelemetryCollector())
    assert len(metrics) == 9
    assert all(m.level == "no_data" for m in metrics)
    names = {m.name for m in metrics}
    assert names == {
        "rrf_search_count",
        "rrf_latency_ms_avg",
        "rrf_latency_ms_max",
        "parent_expansion_bytes_total",
        "parent_expansion_bytes_avg",
        "prior_hit_rate",
        "mcp_dispatch_count",
        "token_budget_utilization_avg",
        "token_budget_utilization_max",
    }


def test_compute_runtime_metrics_reflects_snapshot(collector: RuntimeTelemetryCollector):
    collector.record_rrf_search(10.0, 200)
    collector.record_mcp_dispatch("t", 10_000, 16_384)
    metrics = {m.name: m for m in compute_runtime_metrics(collector)}
    assert metrics["rrf_search_count"].value == 1.0
    assert metrics["mcp_dispatch_count"].value == 1.0
    assert metrics["token_budget_utilization_max"].level == "safe"  # 0.61 < 0.80
    # all metric values must be numeric (no NaN in the data path)
    for m in metrics.values():
        assert isinstance(m.value, float)


def test_compute_runtime_metrics_utilization_levels():
    c = RuntimeTelemetryCollector()
    c.record_mcp_dispatch("t", 100, 100)  # utilization 1.0 -> critical
    m = {x.name: x for x in compute_runtime_metrics(c)}["token_budget_utilization_max"]
    assert m.level == "critical"

    c2 = RuntimeTelemetryCollector()
    c2.record_mcp_dispatch("t", 90, 100)  # 0.9 -> warn
    m2 = {x.name: x for x in compute_runtime_metrics(c2)}["token_budget_utilization_max"]
    assert m2.level == "warn"


# ── 2. SemanticMemory.search telemetry ────────────────────────────────────


def test_semantic_search_records_latency_and_count(store: SQLiteStore, collector: RuntimeTelemetryCollector):
    mem = SemanticMemory(store=store, telemetry=collector)
    mem.index_document("doc-1", "pipeline deploy step for the release gate", category="core")
    mem.index_document("doc-2", "cache invalidation rule for the release gate", category="core")

    before = collector.snapshot()["rrf_search_count"]
    results = mem.search("release gate pipeline", top_k=5, expand_parents=False)
    after = collector.snapshot()

    assert len(results) >= 1
    assert after["rrf_search_count"] == before + 1
    assert after["rrf_latency_ms_avg"] >= 0.0
    # no parent expansion in this call -> parent bytes unchanged
    assert after["parent_expansion_bytes_total"] == before + 0


def test_semantic_search_records_parent_expansion_bytes(
    store: SQLiteStore, collector: RuntimeTelemetryCollector
):
    # A trace + recipe for a task/issue key, then a memory linked to both.
    episodic = EpisodicMemory(store)
    trace_body = "\n".join(f"step-{i} did a measurable thing for the pipeline" for i in range(20))
    episodic.record_trace(TraceRecord(task_id="task-P", step_index=0, action="build", observation=trace_body))
    episodic.record_recipe("ISSUE-P", "restart the listener service and re-run the deploy job")

    mem = SemanticMemory(store=store, telemetry=collector)
    mem.index_document(
        "linked-1",
        "pipeline failed during the deploy phase",
        metadata={"task_id": "task-P", "issue_key": "ISSUE-P"},
    )

    before = collector.snapshot()
    results = mem.search("pipeline failed", top_k=5, expand_parents=True)
    after = collector.snapshot()

    assert len(results) >= 1
    assert after["rrf_search_count"] == before["rrf_search_count"] + 1
    # Parent bytes must be strictly greater than before (a real parent got attached).
    assert after["parent_expansion_bytes_total"] > before["parent_expansion_bytes_total"]
    # The top result's content actually carries the parent context.
    top = results[0]
    assert "[PARENT TRACE task-P]" in top.content or "[RECOVERY RECIPE ISSUE-P]" in top.content


def test_semantic_search_default_telemetry_not_used_when_injected(store: SQLiteStore, collector: RuntimeTelemetryCollector):
    # When an explicit collector is injected, the default one must stay untouched.
    default_before = get_default_telemetry().snapshot()["rrf_search_count"]
    mem = SemanticMemory(store=store, telemetry=collector)
    mem.index_document("d-1", "some indexed note about the build matrix")
    mem.search("build matrix", top_k=3, expand_parents=False)
    default_after = get_default_telemetry().snapshot()["rrf_search_count"]
    assert default_before == default_after  # default untouched
    assert collector.snapshot()["rrf_search_count"] >= 1  # injected one recorded


# ── 3. MemoryPriorEstimator telemetry ─────────────────────────────────────


def test_prior_estimator_records_one_of_two_hits(store: SQLiteStore, collector: RuntimeTelemetryCollector):
    semantic_mem = SemanticMemory(store=store)
    episodic = EpisodicMemory(store)
    # Exactly ONE action (build_risky) has a recovery recipe; the other (build_safe) has none.
    episodic.record_recipe("build_risky", "use build_safe instead: build_risky corrupted the index")

    est = MemoryPriorEstimator(semantic_memory=semantic_mem, episodic_memory=episodic, telemetry=collector)
    actions = [
        ActionDefinition(name="build_safe", cost=1.0, preconditions={}, effects={"done": True}),
        ActionDefinition(name="build_risky", cost=1.0, preconditions={}, effects={"done": True}),
    ]
    result = est.estimate(actions)

    # Semantic side: only build_risky got a non-neutral prior (recipe hit).
    assert result.cost_multipliers.get("build_risky") == 1.5
    assert "build_safe" not in result.cost_multipliers

    # Telemetry: 1 hit out of 2 actions -> prior_hit_rate == 0.5
    s = collector.snapshot()
    assert s["prior_hit_rate"] == pytest.approx(0.5)


def test_prior_estimator_empty_actions_no_record(store: SQLiteStore, collector: RuntimeTelemetryCollector):
    est = MemoryPriorEstimator(
        semantic_memory=SemanticMemory(store=store),
        episodic_memory=EpisodicMemory(store),
        telemetry=collector,
    )
    est.estimate([])
    assert collector.snapshot()["prior_hit_rate"] == 0.0
    assert collector.snapshot()["parent_expansion_bytes_total"] == 0


def test_prior_estimator_all_hits(store: SQLiteStore, collector: RuntimeTelemetryCollector):
    episodic = EpisodicMemory(store)
    episodic.record_recipe("act_a", "recipe A")
    episodic.record_recipe("act_b", "recipe B")
    est = MemoryPriorEstimator(
        semantic_memory=SemanticMemory(store=store),
        episodic_memory=episodic,
        telemetry=collector,
    )
    actions = [
        ActionDefinition(name="act_a", cost=1.0, effects={"x": True}),
        ActionDefinition(name="act_b", cost=1.0, effects={"y": True}),
        ActionDefinition(name="act_c", cost=1.0, effects={"z": True}),
    ]
    est.estimate(actions)
    assert collector.snapshot()["prior_hit_rate"] == pytest.approx(round(2 / 3, 4))


# ── 4. SessionManager + MCP dispatch ──────────────────────────────────────


def test_estimate_tokens_boundary():
    assert estimate_tokens(0) == 0
    assert estimate_tokens(1) == 1  # at least 1 for any non-zero byte count
    assert estimate_tokens(3) == 1
    assert estimate_tokens(4) == 1
    assert estimate_tokens(5) == 1
    assert estimate_tokens(1000) == 250


def test_session_record_token_usage_accumulates(store: SQLiteStore):
    sm = SessionManager(store=store)
    sm.record_token_usage("s-1", 1000, tool_name="agent_scan", budget_bytes=16_384)
    sm.record_token_usage("s-1", 2000, tool_name="agent_memory_search", budget_bytes=16_384)
    r3 = sm.record_token_usage("s-1", 3000, tool_name="agent_scan")

    assert r3["session_id"] == "s-1"
    assert r3["total_bytes"] == 6000
    assert r3["total_tokens_est"] == estimate_tokens(1000) + estimate_tokens(2000) + estimate_tokens(3000)
    assert r3["tool_calls"] == 3
    assert r3["window_tokens"] == 256_000

    # Per-tool breakdown
    by_tool = r3["by_tool"]
    assert by_tool["agent_scan"]["bytes"] == 4000
    assert by_tool["agent_scan"]["calls"] == 2
    assert by_tool["agent_memory_search"]["bytes"] == 2000
    assert by_tool["agent_memory_search"]["calls"] == 1

    # Level: 6000 bytes -> 1500 tokens -> 1500/256000 = 0.59% -> safe
    assert r3["level"] == "safe"


def test_session_get_token_accounting(store: SQLiteStore):
    sm = SessionManager(store=store)
    assert sm.get_token_accounting("no-such") is None
    sm.record_token_usage("s-9", 1000, tool_name="t")
    ta = sm.get_token_accounting("s-9")
    assert ta is not None
    assert ta["total_bytes"] == 1000
    assert ta["tool_calls"] == 1
    assert "agent_scan" not in ta["by_tool"]  # not the right key


def test_session_threshold_transitions(store: SQLiteStore):
    sm = SessionManager(store=store)
    # safe: 4000 bytes -> 1000 tokens -> 0.39% of 256k -> safe
    safe = sm.record_token_usage("s-thresh", 4000)
    assert safe["level"] == "safe"

    # warn: 100000 bytes -> 25000 tokens -> 9.77% (still < 30%, but let's push harder)
    # 100k bytes is not enough for warn on 256k window. Push to 30k tokens = 120k bytes.
    warn = sm.record_token_usage("s-thresh", 116_000)  # cumulative 120k bytes -> 30k tokens = 11.7% (still safe)
    # We need >= 30% of 256000 = 76800 tokens = 307200 bytes total.
    # Add another 307200 - 120000 = 187200 bytes.
    warn = sm.record_token_usage("s-thresh", 187_200)  # cumulative 307200 bytes -> 76800 tokens = 30% -> warn
    assert warn["total_bytes"] == 307_200
    assert warn["total_tokens_est"] == 76_800
    assert warn["level"] == "warn"
    assert warn["usage_pct"] == pytest.approx(30.0)

    # critical: push to >= 40% = 102400 tokens = 409600 bytes total.
    crit = sm.record_token_usage("s-thresh", 102_400)  # cumulative 409600 bytes -> 102400 tokens = 40%
    assert crit["total_bytes"] == 409_600
    assert crit["total_tokens_est"] == 102_400
    assert crit["level"] == "critical"
    assert crit["usage_pct"] == pytest.approx(40.0)


def test_session_persistence_survives_new_manager(store: SQLiteStore):
    sm1 = SessionManager(store=store)
    sm1.record_token_usage("s-persist", 5000, tool_name="t")
    sm1.record_token_usage("s-persist", 5000, tool_name="t")

    # A brand-new manager over the same SQLite file sees the same state.
    sm2 = SessionManager(store=store)
    ta = sm2.get_token_accounting("s-persist")
    assert ta is not None
    assert ta["total_bytes"] == 10_000
    assert ta["tool_calls"] == 2
    assert ta["by_tool"]["t"]["bytes"] == 10_000


def test_session_negative_or_zero_bytes_never_regress(store: SQLiteStore):
    sm = SessionManager(store=store)
    a = sm.record_token_usage("s-neg", 1000)
    b = sm.record_token_usage("s-neg", -500)  # negative clamped to 0
    c = sm.record_token_usage("s-neg", 0)
    assert a["total_bytes"] == 1000
    assert b["total_bytes"] == 1000  # negative ignored
    assert c["total_bytes"] == 1000
    assert c["tool_calls"] == 3


# ── MCP dispatch integration ───────────────────────────────────────────────


def test_dispatch_records_telemetry_and_session(store: SQLiteStore, collector: RuntimeTelemetryCollector):
    sm = SessionManager(store=store)
    dispatcher = CognitiveToolsDispatcher(root_path=".", session_manager=sm, telemetry=collector)
    dispatcher._store = store

    # Index one document so agent_memory_search returns a non-trivial payload.
    SemanticMemory(store=store).index_document(
        "d-telemetry",
        "zebra release pipeline note for the deploy gate",
        category="core",
    )

    # Two dispatches on the same session.
    d1 = dispatcher.dispatch(
        "agent_memory_search",
        {"query": "zebra release pipeline", "top_k": 3, "session_id": "mcp-s1"},
    )
    d2 = dispatcher.dispatch(
        "agent_memory_search",
        {"query": "zebra release pipeline", "top_k": 3, "session_id": "mcp-s1"},
    )

    # Both returned a valid JSON list.
    import json

    parsed1 = json.loads(d1)
    assert isinstance(parsed1, list)
    assert len(parsed1) >= 1
    assert d2 == d1  # deterministic for the same input

    # Telemetry: 2 dispatches recorded on the injected collector.
    s = collector.snapshot()
    assert s["mcp_dispatch_count"] == 2
    assert s["token_budget_utilization_max"] > 0.0

    # Session accounting: 2 tool calls, bytes = 2 * len(d1.encode('utf-8'))
    ta = sm.get_token_accounting("mcp-s1")
    assert ta is not None
    assert ta["tool_calls"] == 2
    assert ta["total_bytes"] == 2 * len(d1.encode("utf-8"))
    assert ta["by_tool"]["agent_memory_search"]["calls"] == 2
    assert ta["by_tool"]["agent_memory_search"]["bytes"] == 2 * len(d1.encode("utf-8"))
    assert ta["last_tool"] == "agent_memory_search"


def test_dispatch_without_session_id_does_not_record(store: SQLiteStore, collector: RuntimeTelemetryCollector):
    sm = SessionManager(store=store)
    dispatcher = CognitiveToolsDispatcher(root_path=".", session_manager=sm, telemetry=collector)
    dispatcher._store = store
    SemanticMemory(store=store).index_document("d-nosid", "indexed note without session id")

    dispatcher.dispatch("agent_memory_search", {"query": "indexed note", "top_k": 1})

    assert sm.get_token_accounting("any-sid") is None  # no session id was passed
    # But telemetry still recorded the dispatch itself.
    assert collector.snapshot()["mcp_dispatch_count"] == 1


def test_dispatch_without_session_manager_still_dispatches(store: SQLiteStore, collector: RuntimeTelemetryCollector):
    # No session_manager wired: dispatch works, telemetry records, no session write.
    dispatcher = CognitiveToolsDispatcher(root_path=".", telemetry=collector)
    dispatcher._store = store
    SemanticMemory(store=store).index_document("d-nosm", "indexed note without session manager")

    out = dispatcher.dispatch(
        "agent_memory_search",
        {"query": "indexed note", "session_id": "should-be-ignored"},
    )
    import json

    assert isinstance(json.loads(out), list)
    assert collector.snapshot()["mcp_dispatch_count"] == 1


def test_dispatch_budget_respected_even_with_session(store: SQLiteStore, collector: RuntimeTelemetryCollector):
    # Verify that when a session is wired, the budget still caps the output.
    sm = SessionManager(store=store)
    dispatcher = CognitiveToolsDispatcher(root_path=".", session_manager=sm, telemetry=collector)
    dispatcher._store = store
    # 30 documents of ~500 bytes each = ~15KB; well within the default 16KB budget.
    for i in range(30):
        SemanticMemory(store=store).index_document(
            f"bulk-{i}", f"bulk note number {i}: " + "payload detail " * 15, category="core"
        )

    out = dispatcher.dispatch(
        "agent_memory_search",
        {"query": "bulk note number", "top_k": 30, "session_id": "bulk-s1"},
    )
    # Must respect the default 16KB budget.
    assert len(out.encode("utf-8")) <= 16_384
    ta = sm.get_token_accounting("bulk-s1")
    assert ta is not None
    assert ta["total_bytes"] == len(out.encode("utf-8"))


# ── 5. Regression guards added during review (race, mutation, threshold) ──


def test_record_token_usage_no_lost_updates_under_concurrency(store: SQLiteStore):
    """Guard the CRITICAL lost-update race.

    Concurrent dispatches to the *same* session_id must not drop updates.
    Before the atomic (BEGIN IMMEDIATE) fix, 8 threads x 50 records lost
    ~80% of updates; after it, all 400 land exactly.
    """
    sm = SessionManager(store=store)
    sid = "conc-s1"
    n_threads, per_thread = 8, 50
    expected_calls = n_threads * per_thread
    barrier = threading.Barrier(n_threads)
    errors: list[str] = []

    def worker() -> None:
        barrier.wait()
        for _ in range(per_thread):
            try:
                sm.record_token_usage(sid, 1000, tool_name="t")
            except Exception as exc:  # pragma: no cover - surfaced, not swallowed
                errors.append(repr(exc))

    threads = [threading.Thread(target=worker) for _ in range(n_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    ta = sm.get_token_accounting(sid)
    assert ta is not None
    assert ta["tool_calls"] == expected_calls
    assert ta["total_bytes"] == expected_calls * 1000
    assert ta["by_tool"]["t"]["calls"] == expected_calls
    assert ta["by_tool"]["t"]["bytes"] == expected_calls * 1000
    assert ta["by_tool"]["t"]["tokens_est"] == expected_calls * estimate_tokens(1000)


def test_semantic_search_accumulates_parent_bytes_across_two_items(
    store: SQLiteStore, collector: RuntimeTelemetryCollector
):
    """M2 guard: ``parent_expansion_bytes += parent_bytes`` must SUM across
    results, not overwrite. With >=2 parent-expanded items an ``=`` mutation
    (keeping only the last item's bytes) would be caught by the exact sum."""
    # Two independent parent links (recipe + trace each), kept SHORT so
    # truncate_text is a no-op and the expected byte count is exact/deterministic.
    recipe_a = "restart the listener service"
    trace_a = "step-0 did a measurable build thing"
    recipe_b = "re-run the deploy job twice"
    trace_b = "step-0 ran a distinct verify pass"

    episodic = EpisodicMemory(store)
    episodic.record_recipe("ISSUE-A", recipe_a)
    episodic.record_trace(TraceRecord(task_id="task-A", step_index=0, action="build", observation=trace_a))
    episodic.record_recipe("ISSUE-B", recipe_b)
    episodic.record_trace(TraceRecord(task_id="task-B", step_index=0, action="verify", observation=trace_b))

    mem = SemanticMemory(store=store, telemetry=collector)
    mem.index_document("multi-A", "uniqueAlphaToken build pipeline failure note",
                       metadata={"task_id": "task-A", "issue_key": "ISSUE-A"})
    mem.index_document("multi-B", "uniqueBetaToken verify pipeline failure note",
                       metadata={"task_id": "task-B", "issue_key": "ISSUE-B"})

    before = collector.snapshot()["parent_expansion_bytes_total"]
    results = mem.search("uniqueAlphaToken uniqueBetaToken pipeline failure",
                         top_k=2, expand_parents=True)
    after = collector.snapshot()["parent_expansion_bytes_total"]

    assert len(results) == 2
    # Recompute the expected parent bytes using the memory's OWN helpers
    # (mirrors _finalize_item), so the expectation is exact and independent of
    # how _fetch_trace_text formats the rows.
    from agent_system.core.truncator import ContextBudget, StructuralTruncator

    def _expected_parent_bytes(issue: str, task: str) -> int:
        parent = ""
        recipe = mem._lookup_recipe(issue)
        if recipe:
            parent = f"[RECOVERY RECIPE {issue}]\n{recipe}"
        trace_text = mem._fetch_trace_text(task)
        if trace_text:
            trace_text = StructuralTruncator.truncate_text(
                trace_text, max_bytes=ContextBudget.EPISODIC_PARENT_BYTES
            )
            parent = (parent + "\n\n" if parent else "") + (
                f"[PARENT TRACE {task}]\n{trace_text}"
            )
        return len(parent.encode("utf-8")) if parent else 0

    expected_sum = _expected_parent_bytes("ISSUE-A", "task-A") + _expected_parent_bytes("ISSUE-B", "task-B")
    # Both items must actually have attached a parent (the M2 point).
    assert expected_sum > 0
    assert after == before + expected_sum  # exact sum across BOTH items, not last-only


def test_session_record_token_usage_per_tool_tokens_est(store: SQLiteStore):
    """M3 guard: per-tool ``tokens_est`` in the by_tool breakdown must be
    accumulated per tool (the top-level total is asserted elsewhere, but the
    per-tool token estimate was never pinned — a wrong-slot write was uncaught)."""
    sm = SessionManager(store=store)
    sm.record_token_usage("s-per-tool", 4000, tool_name="agent_scan")
    sm.record_token_usage("s-per-tool", 2000, tool_name="agent_memory_search")
    r = sm.record_token_usage("s-per-tool", 4000, tool_name="agent_scan")

    by_tool = r["by_tool"]
    assert by_tool["agent_scan"]["tokens_est"] == 2 * estimate_tokens(4000)
    assert by_tool["agent_memory_search"]["tokens_est"] == estimate_tokens(2000)
    # Cross-check the two per-tool estimates sum to the top-level total.
    assert (
        by_tool["agent_scan"]["tokens_est"] + by_tool["agent_memory_search"]["tokens_est"]
        == r["total_tokens_est"]
    )


def test_prior_estimator_counts_semantic_bonus_hit(store: SQLiteStore, collector: RuntimeTelemetryCollector):
    """Guard the SEMANTIC-reinforcement (bonus) hit path in prior-hit counting.

    The three pre-existing priors tests only use episodic *recipe* hits, so the
    semantic-reinforcement branch (which sets ``action_bonuses`` alongside a
    ``cost_multiplier``) was never exercised by a telemetry test. A reinforced
    (successful) semantic item mentioning the action must be counted as a hit.
    """
    semantic_mem = SemanticMemory(store=store)
    # A reinforced (rc>=1) semantic item that names the action and has NO issue
    # key (remediation notes must not count as reinforcement).
    semantic_mem.index_document(
        "reinforce-1",
        "build_fast action previously succeeded with a good cache warmup",
        category="core",
    )
    # index_document defaults reinforcement_count to 1, which satisfies the
    # `reinforcement_count >= 1` gate in the estimator.

    episodic = EpisodicMemory(store)  # no recipes -> only the semantic path fires
    est = MemoryPriorEstimator(
        semantic_memory=semantic_mem, episodic_memory=episodic, telemetry=collector
    )
    actions = [
        ActionDefinition(name="build_fast", cost=1.0, effects={"done": True}),
        ActionDefinition(name="build_slow", cost=1.0, effects={"done": True}),
    ]
    result = est.estimate(actions)

    # Semantic hit: non-neutral multiplier AND a positive bonus on build_fast.
    assert result.cost_multipliers.get("build_fast", 1.0) != 1.0
    assert result.action_bonuses.get("build_fast", 0.0) > 0.0
    # Telemetry: exactly 1 of 2 actions hit -> prior_hit_rate == 0.5.
    s = collector.snapshot()
    assert s["prior_hit_rate"] == pytest.approx(0.5)


def test_session_threshold_below_and_between_boundaries(store: SQLiteStore):
    """T1 guard: pin the level just BELOW and BETWEEN the warn/critical
    thresholds so a constant drift (CONTEXT_WARN 30->29 or CRITICAL 40->39)
    would be caught — the existing probes sit exactly on 30.0/40.0 and pass
    even if the constants are off by one.

    29% of 256_000 = 74_240 tokens = 296_960 bytes -> safe.
    39% of 256_000 = 99_840 tokens = 399_360 bytes -> warn (>=30, <40).
    """
    sm = SessionManager(store=store)

    below = sm.record_token_usage("s-below", 296_960)
    assert below["usage_pct"] == pytest.approx(29.0)
    assert below["level"] == "safe"

    between = sm.record_token_usage("s-between", 399_360)
    assert between["usage_pct"] == pytest.approx(39.0)
    assert between["level"] == "warn"


# ── 6. v0.5 per-tool telemetry (RuntimeTelemetryCollector.by_tool) ────────


def test_by_tool_two_tools_exact_math(collector: RuntimeTelemetryCollector):
    c = collector
    c.record_mcp_dispatch("agent_scan", 8000, 16_384)
    c.record_mcp_dispatch("agent_scan", 4000, 16_384)
    c.record_mcp_dispatch("agent_memory_search", 12000, 48_000)

    s = c.snapshot()
    bt = s["by_tool"]
    assert set(bt) == {"agent_scan", "agent_memory_search"}

    scan = bt["agent_scan"]
    assert scan["calls"] == 2
    assert scan["total_bytes"] == 12_000
    assert scan["avg_bytes"] == 6_000
    assert scan["max_bytes"] == 8_000
    # util per call: 8000/16384, 4000/16384
    assert scan["utilization_avg"] == pytest.approx(round((8000 / 16_384 + 4000 / 16_384) / 2, 4), abs=1e-6)
    assert scan["utilization_max"] == pytest.approx(round(8000 / 16_384, 4), abs=1e-6)

    ms = bt["agent_memory_search"]
    assert ms["calls"] == 1
    assert ms["total_bytes"] == 12_000
    assert ms["avg_bytes"] == 12_000
    assert ms["max_bytes"] == 12_000
    assert ms["utilization_avg"] == pytest.approx(round(12_000 / 48_000, 4), abs=1e-6)
    assert ms["utilization_max"] == pytest.approx(round(12_000 / 48_000, 4), abs=1e-6)

    # Aggregate metrics stay consistent with per-tool sums.
    assert s["mcp_dispatch_count"] == 3
    assert sum(t["calls"] for t in bt.values()) == s["mcp_dispatch_count"]
    assert sum(t["total_bytes"] for t in bt.values()) == 24_000


def test_by_tool_blank_name_normalized_to_unknown(collector: RuntimeTelemetryCollector):
    collector.record_mcp_dispatch("", 100, 1000)
    collector.record_mcp_dispatch("   ", 200, 1000)
    collector.record_mcp_dispatch(None, 300, 1000)  # type: ignore[arg-type]
    bt = collector.snapshot()["by_tool"]
    assert set(bt) == {"unknown"}
    assert bt["unknown"]["calls"] == 3
    assert bt["unknown"]["total_bytes"] == 600


def test_by_tool_thread_safety_two_tools():
    c = RuntimeTelemetryCollector()
    n_threads, per_thread = 8, 100
    barrier = threading.Barrier(n_threads)

    def worker(idx: int) -> None:
        barrier.wait()
        for i in range(per_thread):
            tool = "agent_scan" if (i % 2 == 0) else "agent_plan"
            c.record_mcp_dispatch(tool, 50, 100)

    threads = [threading.Thread(target=worker, args=(t,)) for t in range(n_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    s = c.snapshot()
    expected_per_tool = n_threads * (per_thread // 2)
    assert s["mcp_dispatch_count"] == n_threads * per_thread
    bt = s["by_tool"]
    assert set(bt) == {"agent_scan", "agent_plan"}
    for name in ("agent_scan", "agent_plan"):
        assert bt[name]["calls"] == expected_per_tool
        assert bt[name]["total_bytes"] == expected_per_tool * 50
        assert bt[name]["max_bytes"] == 50
        assert bt[name]["utilization_avg"] == pytest.approx(0.5)


def test_by_tool_reset_clears(collector: RuntimeTelemetryCollector):
    collector.record_mcp_dispatch("agent_scan", 1000, 2000)
    assert collector.snapshot()["by_tool"]["agent_scan"]["calls"] == 1
    collector.reset()
    assert collector.snapshot()["by_tool"] == {}
    assert collector.snapshot()["mcp_dispatch_count"] == 0


def test_by_tool_empty_snapshot_shape(collector: RuntimeTelemetryCollector):
    s = RuntimeTelemetryCollector().snapshot()
    assert s["by_tool"] == {}
    # 9 original keys preserved (back-compat shape).
    legacy = {
        "rrf_search_count", "rrf_latency_ms_avg", "rrf_latency_ms_max",
        "parent_expansion_bytes_total", "parent_expansion_bytes_avg",
        "prior_hit_rate", "mcp_dispatch_count",
        "token_budget_utilization_avg", "token_budget_utilization_max",
    }
    assert legacy <= set(s.keys())


def test_by_tool_zero_budget_still_tracked(collector: RuntimeTelemetryCollector):
    collector.record_mcp_dispatch("agent_scan", 500, 0)  # budget 0 -> util 0
    bt = collector.snapshot()["by_tool"]["agent_scan"]
    assert bt["calls"] == 1
    assert bt["total_bytes"] == 500
    assert bt["utilization_avg"] == 0.0
    assert bt["utilization_max"] == 0.0


def test_by_tool_dispatch_integration(store: SQLiteStore, collector: RuntimeTelemetryCollector):
    """End-to-end: MCP dispatcher dispatches -> by_tool reflects real tools."""
    from agent_system.mcp.tools import CognitiveToolsDispatcher

    sm = SessionManager(store=store)
    dispatcher = CognitiveToolsDispatcher(root_path=".", session_manager=sm, telemetry=collector)
    dispatcher._store = store
    SemanticMemory(store=store).index_document(
        "d-by-tool", "zebra release pipeline note for the deploy gate", category="core"
    )
    dispatcher.dispatch("agent_memory_search", {"query": "zebra", "top_k": 2, "session_id": "bt-s1"})
    dispatcher.dispatch("agent_scan", {"root": "."})

    bt = collector.snapshot()["by_tool"]
    assert "agent_memory_search" in bt
    assert bt["agent_memory_search"]["calls"] == 1
    assert bt["agent_memory_search"]["total_bytes"] > 0
    # Aggregate and per-tool must agree on the total number of dispatches.
    assert collector.snapshot()["mcp_dispatch_count"] == sum(t["calls"] for t in bt.values())


# ── 7. v0.5 CLI metrics --by-tool ─────────────────────────────────────────


def _cli_metrics_json(capsys, *extra: str):
    """Run the CLI `metrics` subcommand in-process and return (exit_code, stdout)."""
    import io
    from contextlib import redirect_stdout

    from agent_system.cli.main import main

    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = main(["metrics", *extra, "--json"])
    return rc, buf.getvalue()


def test_cli_metrics_json_returns_17_items(capsys):
    rc, out = _cli_metrics_json(capsys)
    assert rc == 0
    import json as _json

    items = _json.loads(out)
    assert len(items) == 17, f"expected 17 metrics (8 dashboard + 9 runtime), got {len(items)}"
    names = {m["name"] for m in items}
    assert "flow_retry_ceiling" in names
    assert "token_budget_utilization_max" in names


def test_cli_metrics_by_tool_json_runs_clean(capsys):
    # The default collector is process-wide; other tests in this pytest run
    # already recorded dispatches. Reset it so the assertion is order-proof.
    get_default_telemetry().reset()
    rc, out = _cli_metrics_json(capsys, "--by-tool")
    assert rc == 0
    import json as _json

    parsed = _json.loads(out)
    assert isinstance(parsed, dict)  # by_tool is a dict keyed by tool name
    # After reset, no dispatches are recorded -> empty dict.
    assert parsed == {}


def test_cli_metrics_by_tool_text_shows_section(capsys):
    import io
    from contextlib import redirect_stdout

    from agent_system.cli.main import main

    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = main(["metrics", "--by-tool"])
    out = buf.getvalue()
    assert rc == 0
    assert "Per-Tool Telemetry" in out


def test_cli_metrics_default_output_unchanged_shape(capsys):
    """No flag: dashboard + runtime sections both present (default behavior)."""
    import io
    from contextlib import redirect_stdout

    from agent_system.cli.main import main

    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = main(["metrics"])
    out = buf.getvalue()
    assert rc == 0
    assert "KPI Dashboard" in out
    assert "Runtime Telemetry" in out
    assert "Per-Tool Telemetry" not in out  # only with --by-tool



# ── Gate 2: core.session killers (observable state, not implementation) ─────


def test_session_get_returns_stored_value_or_caller_default():
    """Session.get: stored value wins; missing key yields the caller's default (None when omitted)."""
    s = Session(session_id="g-1", data={"a": 1})
    assert s.get("a") == 1
    assert s.get("a", 7) == 1
    assert s.get("missing") is None
    assert s.get("missing", 7) == 7


def test_session_set_stores_value_and_bumps_updated_at_only():
    s = Session(session_id="g-2", created_at=0.0, updated_at=0.0)
    s.set("k", {"v": 2})
    assert s.data == {"k": {"v": 2}}
    assert s.updated_at > 0.0
    assert s.created_at == 0.0


def test_create_session_generates_short_id_and_empty_data_by_default(store: SQLiteStore):
    sm = SessionManager(store=store)
    a = sm.create_session()
    b = sm.create_session()
    assert len(a.session_id) == 8
    assert a.session_id != b.session_id  # two anonymous sessions never collide
    assert a.data == {}
    persisted = sm.get_session(a.session_id)
    assert persisted is not None
    assert persisted.data == {}
    assert persisted.created_at == a.created_at  # REAL column round-trips exactly


def test_create_session_keeps_explicit_id_and_initial_data(store: SQLiteStore):
    sm = SessionManager(store=store)
    sm.create_session("named-1", initial_data={"goal": "ship"})
    got = sm.get_session("named-1")
    assert got is not None
    assert got.session_id == "named-1"
    assert got.data == {"goal": "ship"}


def test_get_session_missing_returns_none_and_get_or_create_is_idempotent(store: SQLiteStore):
    sm = SessionManager(store=store)
    assert sm.get_session("nope") is None
    sm.create_session("keep", initial_data={"a": 1})
    again = sm.get_or_create("keep")
    assert again.data == {"a": 1}  # existing data is not overwritten
    fresh = sm.get_or_create("fresh")
    assert fresh.session_id == "fresh"
    assert fresh.data == {}
    assert sm.get_session("fresh") is not None


def test_save_session_upserts_and_sanitizes_non_finite_floats(store: SQLiteStore):
    """NaN/Inf cannot be stored as JSON; they must round-trip as 0.0 rather than raise or corrupt."""
    sm = SessionManager(store=store)
    s = Session(session_id="s-float", data={"x": float("nan"), "y": [float("inf"), 2.5]})
    sm.save_session(s)
    got = sm.get_session("s-float")
    assert got is not None
    assert got.data == {"x": 0.0, "y": [0.0, 2.5]}

    s.data = {"x": 9}
    sm.save_session(s)  # second save overwrites the same row
    assert sm.get_session("s-float").data == {"x": 9}
    assert sm.list_sessions().count("s-float") == 1


def test_delete_session_reports_whether_a_row_was_removed(store: SQLiteStore):
    sm = SessionManager(store=store)
    sm.create_session("del-me")
    assert sm.delete_session("del-me") is True
    assert sm.get_session("del-me") is None
    assert sm.delete_session("del-me") is False


def test_list_sessions_most_recently_updated_first(store: SQLiteStore):
    sm = SessionManager(store=store)
    for sid in ("old", "mid", "new"):
        sm.create_session(sid)
        time.sleep(0.01)
    assert sm.list_sessions() == ["new", "mid", "old"]
    time.sleep(0.01)
    sm.save_session(sm.get_session("old"))  # touching a session moves it to the front
    assert sm.list_sessions() == ["old", "new", "mid"]


def test_record_token_usage_safe_verdict_is_continue_and_persisted(store: SQLiteStore):
    """Safe usage returns action 'continue' and persists last_* fields that a caller can read back."""
    sm = SessionManager(store=store)
    r = sm.record_token_usage("s-verdict", 4000, tool_name="agent_scan", budget_bytes=16_384)
    assert r["action"] == "continue"
    assert r["level"] == "safe"
    assert r["usage_pct"] == pytest.approx(0.4)  # 1000 tokens / 256_000 window, 1 decimal

    ta = sm.get_token_accounting("s-verdict")
    assert ta is not None
    assert ta["last_usage_pct"] == pytest.approx(0.4)
    assert ta["last_level"] == "safe"
    assert ta["last_action"] == "continue"
    assert ta["last_tool"] == "agent_scan"
    assert ta["last_budget_bytes"] == 16_384
    assert ta["window_tokens"] == 256_000


def test_record_token_usage_last_fields_track_warn_then_critical(store: SQLiteStore):
    """last_usage_pct / last_level / last_action follow the most recent call, not the first."""
    sm = SessionManager(store=store)
    # window 1000 tokens: 1200 bytes -> 300 tokens -> exactly 30% -> warn
    warn = sm.record_token_usage("s-track", 1200, window_tokens=1000)
    assert warn["level"] == "warn"
    assert warn["usage_pct"] == pytest.approx(30.0)
    assert warn["action"] != "continue"
    ta = sm.get_token_accounting("s-track")
    assert ta["last_usage_pct"] == pytest.approx(30.0)
    assert ta["last_level"] == "warn"
    assert ta["last_action"] == warn["action"]
    assert ta["last_budget_bytes"] is None  # budget not supplied -> recorded as None
    assert ta["last_tool"] is None

    # cumulative 2800 bytes -> 700 tokens -> 70% -> critical
    crit = sm.record_token_usage("s-track", 1600, window_tokens=1000)
    assert crit["level"] == "critical"
    assert crit["usage_pct"] == pytest.approx(70.0)
    ta = sm.get_token_accounting("s-track")
    assert ta["last_usage_pct"] == pytest.approx(70.0)
    assert ta["last_level"] == "critical"
    assert ta["last_action"] == crit["action"]
    assert ta["last_action"] != warn["action"]


def test_record_token_usage_clamps_pct_at_100_and_reports_unknown_tool(store: SQLiteStore):
    sm = SessionManager(store=store)
    r = sm.record_token_usage("s-over", 40_000, window_tokens=1000)  # 10_000 tokens in a 1000 window
    assert r["usage_pct"] == pytest.approx(100.0)
    assert r["level"] == "critical"
    ta = sm.get_token_accounting("s-over")
    assert ta["by_tool"]["_unknown"] == {"bytes": 40_000, "tokens_est": 10_000, "calls": 1}


def test_record_token_usage_zero_window_is_no_data_not_crash(store: SQLiteStore):
    """context_usage treats a non-positive window as unmeasured; the session call must still persist."""
    sm = SessionManager(store=store)
    r = sm.record_token_usage("s-nowin", 400, window_tokens=0)
    assert r["level"] == "no_data"
    assert math.isnan(r["usage_pct"])  # NaN is the no-data marker
    assert sm.get_token_accounting("s-nowin")["total_bytes"] == 400


def test_record_token_usage_recovers_from_corrupt_accounting_blobs(store: SQLiteStore):
    """Non-dict accounting containers are replaced, not propagated, so one bad write cannot brick a session."""
    sm = SessionManager(store=store)
    sm.create_session("s-bad-ta", initial_data={"token_accounting": "garbage"})
    r = sm.record_token_usage("s-bad-ta", 100, tool_name="t")
    assert r["total_bytes"] == 100
    assert r["tool_calls"] == 1

    sm.create_session("s-bad-tool", initial_data={"token_accounting": {"total_bytes": 50, "by_tool": "x"}})
    r = sm.record_token_usage("s-bad-tool", 100, tool_name="t")
    assert r["total_bytes"] == 150  # existing totals kept
    assert r["by_tool"] == {"t": {"bytes": 100, "tokens_est": 25, "calls": 1}}

    sm.create_session("s-bad-slot", initial_data={"token_accounting": {"by_tool": {"t": 5}}})
    r = sm.record_token_usage("s-bad-slot", 100, tool_name="t")
    assert r["by_tool"]["t"] == {"bytes": 100, "tokens_est": 25, "calls": 1}


def test_record_token_usage_return_contract_keys(store: SQLiteStore):
    sm = SessionManager(store=store)
    r = sm.record_token_usage("s-keys", 1000, tool_name="x", window_tokens=1000)
    assert set(r) == {
        "session_id",
        "total_bytes",
        "total_tokens_est",
        "tool_calls",
        "window_tokens",
        "by_tool",
        "usage_pct",
        "level",
        "action",
    }
    assert r["session_id"] == "s-keys"
    assert r["total_tokens_est"] == 250
    assert r["usage_pct"] == pytest.approx(25.0)
    assert r["level"] == "safe"
    assert r["action"] == "continue"


def test_session_timestamps_round_trip_exactly(store: SQLiteStore):
    sm = SessionManager(store=store)
    s = sm.create_session("ts-1")
    s.data = {"n": 1}
    sm.save_session(s)
    got = sm.get_session("ts-1")
    assert got is not None
    assert got.created_at == s.created_at
    assert got.updated_at == s.updated_at  # save_session stamps updated_at before writing


def test_session_manager_default_store_honours_db_dir(tmp_path, monkeypatch):
    """SessionManager() with no store must open the default SQLite store under AGENT_SYSTEM_DB_DIR."""
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path))
    sm = SessionManager()
    sm.create_session("dflt-1", initial_data={"x": 1})
    assert SessionManager().get_session("dflt-1").data == {"x": 1}
    assert any(tmp_path.iterdir())  # the store file landed in the pinned directory


def test_record_token_usage_fills_defaults_for_partial_by_tool_slot(store: SQLiteStore):
    """A by_tool slot that is a dict but lacks its counters starts from zero, not from None/1 defaults."""
    sm = SessionManager(store=store)
    sm.create_session("s-partial", initial_data={"token_accounting": {"by_tool": {"t": {}}}})
    r = sm.record_token_usage("s-partial", 100, tool_name="t")
    assert r["by_tool"]["t"] == {"bytes": 100, "tokens_est": 25, "calls": 1}
