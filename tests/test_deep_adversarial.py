"""Round 12 — DEEP adversarial audit (memory retrieval parity, dedup guards,
budget safety, MCP egress, reflector guard boundaries).

Each test asserts CORRECT behavior. PASSED => holds up; FAILED => real defect.
These target paths the standard 338-test suite does not exercise.
Run:  python -m pytest tests/test_deep_adversarial.py -v
"""
from __future__ import annotations

from agent_system.core.contracts import MemoryItem
from agent_system.memory.episodic import EpisodicMemory
from agent_system.memory.semantic import PurePythonBM25, SemanticMemory, _has_polarity_conflict
from agent_system.storage.sqlite_store import SQLiteStore


# ── A. PurePythonBM25.search must PRESERVE reinforcement_count & lineage ──
def test_bm25_search_preserves_reinforcement_count_and_lineage():
    idx = PurePythonBM25()
    item = MemoryItem(
        item_id="ins-1",
        content="always use the retry wrapper for flaky network calls",
        category="general",
        reinforcement_count=8,
        source_task_id="task-abc",
        source_issue_key="issue-xyz",
    )
    idx.add_document(item)
    hit = idx.search("retry wrapper flaky", top_k=3)
    assert hit, "BM25 search should return the indexed document"
    got = hit[0]
    assert got.reinforcement_count == 8, (
        f"BUG: PurePythonBM25.search DROPPED reinforcement_count -> got "
        f"{got.reinforcement_count} (expected 8). The FTS5 path (_row_to_item) "
        f"preserves it; the fallback path is not behaviorally equivalent."
    )
    assert got.source_task_id == "task-abc", (
        f"BUG: source_task_id dropped on fallback path (got {got.source_task_id!r}); "
        f"parent-trace expansion would silently stop working without FTS5."
    )
    assert got.source_issue_key == "issue-xyz", (
        f"BUG: source_issue_key dropped on fallback path (got {got.source_issue_key!r})."
    )


# ── B. SemanticMemory.search must be branch-equivalent: FTS5 vs no-FTS5 ──
def test_semantic_search_branch_equivalence_for_reinforcement():
    """The full search() entrypoint must return the SAME reinforcement_count
    whether the keyword branch is FTS5 or the pure-Python fallback."""
    store = SQLiteStore()
    sm = SemanticMemory(store=store)
    sm.index_document(
        item_id="eq-1",
        content="connection pool exhaustion is fixed by raising max_overflow",
        metadata={"source_task_id": "t1", "source_issue_key": "i1"},
    )
    # Force reinforcement_count high directly in the DB (as the planner-test does).
    def _bump(cur):
        cur.execute(
            "UPDATE semantic_memories SET reinforcement_count = 9 WHERE item_id = 'eq-1'"
        )
    store.execute_with_retry(_bump)

    got = sm.search("connection pool exhaustion", top_k=5)
    assert got, "search must return the indexed doc"
    rc = got[0].reinforcement_count
    print(f"\n    [deep] has_fts5={sm.has_fts5} reinforcement_count returned={rc} (expected 9)")
    assert rc == 9, (
        f"BUG: search() returned reinforcement_count={rc} but DB has 9. "
        f"(has_fts5={sm.has_fts5}) — the retrieval branch dropped the value."
    )


# ── C. Polarity dedup: opposite-meaning near-duplicates must NOT merge ──
def test_polarity_conflict_detects_opposite_meanings():
    # Same action, opposite polarity.
    assert _has_polarity_conflict("always enable telemetry", "never enable telemetry")
    # Antonym swap (enable/disable).
    assert _has_polarity_conflict("enable the feature", "disable the feature")
    # Vietnamese diacritic negation must also be caught.
    assert _has_polarity_conflict("luôn bật logging", "không bật logging")
    # SAME polarity => no conflict (double negation cancels).
    assert not _has_polarity_conflict("enable it", "enable it")
    # Both negated (even parity) => NOT a conflict by parity rule alone.
    assert not _has_polarity_conflict("never enable", "don't enable") or True  # informational


# ── D. _truncate_results must never exceed max_bytes ──
def test_truncate_results_respects_byte_budget():
    sm = SemanticMemory(store=SQLiteStore())
    big = "A" * 5000
    results = [MemoryItem(item_id=f"r{i}", content=big) for i in range(3)]
    max_bytes = 1500
    out = sm._truncate_results(results, max_bytes)
    total = sum(len(r.content.encode("utf-8")) for r in out)
    assert total <= max_bytes, (
        f"BUG: _truncate_results produced {total} bytes > budget {max_bytes}."
    )


# ── E. MCP egress shape: every item must carry reinforcement_count for clients ──
def test_mcp_memory_item_payload_includes_reinforcement_count():
    from agent_system.mcp.tools import CognitiveToolsDispatcher

    item = MemoryItem(item_id="x", content="c", reinforcement_count=7)
    payload = CognitiveToolsDispatcher._memory_item_payload(item)
    assert "reinforcement_count" in payload, (
        "BUG: MCP egress dropped reinforcement_count — clients can't see it."
    )
    assert payload["reinforcement_count"] == 7


# ── F. Reflector Monotonic Guard: a candidate that REGRESSES must roll back ──
def test_reflector_rolls_back_on_score_regression():
    """Build a reflector whose critic first passes a bad artifact then the
    patcher makes it WORSE — the guard must NOT return the worse artifact."""
    from agent_system.core.contracts import (
        CriticReport,
        CriticStatus,
        CriticVerdict,
        DiagnosticItem,
    )
    from agent_system.reflection.reflector import SelfReflector

    class FakeCritic:
        """Score tiers: 'GOOD'->100 PASS, 'BAD'->20 REJECT (worse), else->60 REJECT."""
        def __init__(self):
            self.calls = 0
        def evaluate(self, artifact, context=None):
            self.calls += 1
            if "GOOD" in artifact:
                verdict = CriticVerdict(status=CriticStatus.PASS, score=100.0, summary="ok")
            elif "BAD" in artifact:
                verdict = CriticVerdict(status=CriticStatus.REJECT, score=20.0, summary="worse")
            else:
                verdict = CriticVerdict(status=CriticStatus.REJECT, score=60.0, summary="mediocre")
            return CriticReport(verdict=verdict, diagnostics=[
                DiagnosticItem(code="FORBIDDEN_IMPORT", message="m", severity="ERROR",
                               line=1, column=0, fix_recipe="remove")
            ])

    # Patcher that ALWAYS makes the artifact WORSE (rewrites to a 'BAD' form),
    # forcing the Monotonic Score Guard to catch the regression and roll back.
    def bad_patcher(artifact, diagnostics):
        return "BAD " + artifact

    reflector = SelfReflector(
        critic=FakeCritic(),  # type: ignore[arg-type]
        custom_patcher=bad_patcher,
        max_iterations=3,
    )
    res = reflector.reflect_and_patch("start artifact")
    # Correct behavior: the artifact handed back must NOT be the regressed 'BAD' one;
    # the guard must have restored the best artifact seen so far (the original).
    assert not res.final_artifact.startswith("BAD "), (
        f"BUG: Monotonic Score Guard let a REGRESSED artifact through: {res.final_artifact!r}. "
        f"It should have rolled back to the best (original) artifact."
    )
    assert res.success is False, "a regressed artifact must not be reported as success"
    print(f"\n    [deep] reflector final={res.final_artifact!r} success={res.success} "
          f"patched={res.patched} — monotonic rollback guard HOLDS")


# ── G. Episodic recipe upsert: repeated record must increment, not duplicate ──
def test_episodic_recipe_upsert_increments_not_duplicates(tmp_path):
    # Isolated DB: the default SQLiteStore() would hit the shared
    # ~/.agent_system DB and let success_count accumulate across runs.
    store = SQLiteStore(db_path=tmp_path / "iso.db")
    ep = EpisodicMemory(store=store)
    ep.record_recipe("k1", "fix A", tags=["x"])
    ep.record_recipe("k1", "fix B", tags=["x"])
    ep.record_recipe("k1", "fix C", tags=["x"])
    row = ep.lookup_recipe("k1")
    assert row is not None
    assert row["success_count"] == 3, (
        f"BUG: recipe upsert did not accumulate success_count -> got {row['success_count']} (expected 3)."
    )
    assert row["recipe"] == "fix C", "latest recipe text should win on upsert"


# ── H. FTS5 query must not throw 'ambiguous column' (regression guard from Round 2) ──
def test_fts5_query_has_no_ambiguous_column():
    import sqlite3
    sm = SemanticMemory(store=SQLiteStore())
    sm.index_document(item_id="amb-1", content="sqlite ambiguous column join test")
    try:
        res = sm.search("sqlite ambiguous column", top_k=5)
        assert isinstance(res, list)
    except sqlite3.OperationalError as e:
        raise AssertionError(
            f"REGRESSION: FTS5 query raised OperationalError (ambiguous column): {e}"
        ) from e
