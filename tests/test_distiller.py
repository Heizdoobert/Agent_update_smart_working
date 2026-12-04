"""Tests for Batch Prompt Distillation Engine."""

import json
import tempfile
from pathlib import Path

from agent_system.core.contracts import TraceRecord
from agent_system.distillation.distiller import DistillationEngine, PromptCandidate


def test_distillation_example_extraction():
    engine = DistillationEngine()
    engine.record_trace(TraceRecord("t1", 0, "read_spec", "spec loaded", reward=1.0))
    engine.record_trace(TraceRecord("t1", 1, "bad_step", "error occurred", reward=-0.5))
    engine.record_trace(TraceRecord("t1", 2, "heal_error", "healed successfully", reward=1.0))

    examples = engine.extract_distilled_examples(min_reward=0.5)
    assert len(examples) == 2
    assert "read_spec" in examples[0]["output"]
    assert "heal_error" in examples[1]["output"]


def test_distillation_candidate_generation_and_optimization():
    engine = DistillationEngine()
    # Add a high-reward trace
    engine.record_trace(TraceRecord("t1", 0, "optimal_plan", "passed", reward=1.0))

    candidates = engine.generate_candidate_prompts(
        base_instruction="You are an autonomous cognitive agent.",
        rules=["Never make up coordinates", "Always check invariants"],
    )

    assert len(candidates) >= 2

    # Benchmark dataset
    dataset = [
        {"test_id": "case1", "expected_rule": "Never make up coordinates"},
        {"test_id": "case2", "expected_rule": "Always check invariants"},
    ]

    # Evaluator giving higher score if candidate includes both rules
    def evaluator(cand: PromptCandidate, case: dict) -> float:
        score = 50.0
        if case["expected_rule"] in cand.system_prompt:
            score += 50.0
        return score

    best = engine.benchmark_and_optimize(candidates, dataset, evaluator)
    assert best is not None
    assert best.average_score >= 80.0
    rendered = best.render()
    assert "You are an autonomous cognitive agent." in rendered


def test_export_distilled_prompt():
    engine = DistillationEngine()
    cand = PromptCandidate(
        prompt_id="test_cand",
        system_prompt="Execute tasks cleanly.",
        average_score=95.0,
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        out_file = Path(tmpdir) / "distilled.json"
        engine.export_distilled_prompt(cand, out_file)
        assert out_file.exists()

        data = json.loads(out_file.read_text(encoding="utf-8"))
        assert data["prompt_id"] == "test_cand"
        assert data["average_score"] == 95.0


# ── Stage 2: SQLite store bridges ────────────────────────────────────────────


def test_load_traces_from_store_filters_reward_and_limit():
    from agent_system.memory.episodic import EpisodicMemory
    from agent_system.storage.sqlite_store import SQLiteStore

    with tempfile.TemporaryDirectory() as tmpdir:
        store = SQLiteStore(db_path=Path(tmpdir) / "test.db")
        episodic = EpisodicMemory(store=store)
        episodic.record_trace(TraceRecord("t-ok", 0, "good_action", "great observation", reward=1.0, done=True))
        episodic.record_trace(TraceRecord("t-ok", 1, "mid_action", "decent observation", reward=0.6))
        episodic.record_trace(TraceRecord("t-bad", 0, "bad_action", "failed badly", reward=-1.0, done=True))

        engine = DistillationEngine()
        loaded = engine.load_traces_from_store(store, min_reward=0.5, limit=50)
        assert loaded == 2
        assert {t.task_id for t in engine.traces} == {"t-ok"}

        # limit respected
        engine2 = DistillationEngine()
        assert engine2.load_traces_from_store(store, min_reward=0.5, limit=1) == 1

        # high min_reward filters everything out
        engine3 = DistillationEngine()
        assert engine3.load_traces_from_store(store, min_reward=0.99, limit=50) == 1


def test_persist_distilled_to_semantic_roundtrip():
    from agent_system.memory.semantic import SemanticMemory
    from agent_system.storage.sqlite_store import SQLiteStore

    with tempfile.TemporaryDirectory() as tmpdir:
        store = SQLiteStore(db_path=Path(tmpdir) / "test.db")
        memory = SemanticMemory(store=store)

        engine = DistillationEngine()
        engine.record_trace(TraceRecord("task-42", 0, "rebuild_cache", "cache restored", reward=1.0))
        candidates = engine.generate_candidate_prompts(base_instruction="You are a cache repair agent.")
        best = engine.benchmark_and_optimize(
            candidates,
            [{"case": "cache down"}],
            lambda cand, case: 90.0,
        )
        assert best.few_shot_examples, "benchmark candidate must carry at least one example"

        n = engine.persist_distilled_to_semantic(memory, best, task_id="task-42")
        assert n == len(best.few_shot_examples)

        # Round-trip: hybrid search finds the distilled example with the right metadata
        results = memory.search("rebuild_cache cache restored", top_k=3, expand_parents=False)
        assert results, "distilled example must be retrievable via semantic search"
        hit = next(r for r in results if r.item_id.startswith("distilled:task-42:"))
        assert hit.category == "distilled_example"
        assert hit.metadata.get("source_task_id") == "task-42"
        assert hit.metadata.get("prompt_id") == best.prompt_id
        assert "rebuild_cache" in hit.content

        # Empty candidate persists nothing
        empty = PromptCandidate(prompt_id="empty", system_prompt="no examples")
        assert engine.persist_distilled_to_semantic(memory, empty, task_id="task-42") == 0


def test_persist_distilled_expands_parent_trace_when_requested():
    """Gap #2 coverage: a distilled_example hit with expand_parents=True must attach
    its parent trace from the store's traces table (previously only the
    expand_parents=False round-trip was asserted)."""
    from agent_system.memory.episodic import EpisodicMemory
    from agent_system.memory.semantic import SemanticMemory
    from agent_system.storage.sqlite_store import SQLiteStore

    with tempfile.TemporaryDirectory() as tmpdir:
        store = SQLiteStore(db_path=Path(tmpdir) / "test.db")
        # Parent trace must live in the STORE's traces table (not the in-memory
        # engine) for expand_parents to find it.
        episodic = EpisodicMemory(store=store)
        episodic.record_trace(
            TraceRecord("task-77", 0, "diagnose_cache", "root cause found", reward=1.0, done=True)
        )

        memory = SemanticMemory(store=store)
        engine = DistillationEngine()
        engine.record_trace(TraceRecord("task-77", 1, "rebuild_cache", "cache restored", reward=1.0))
        candidates = engine.generate_candidate_prompts(base_instruction="You are a cache repair agent.")
        best = engine.benchmark_and_optimize(
            candidates,
            [{"case": "cache down"}],
            lambda cand, case: 90.0,
        )
        n = engine.persist_distilled_to_semantic(memory, best, task_id="task-77")
        assert n >= 1

        res = memory.search("rebuild_cache cache restored", top_k=3, expand_parents=True)
        hit = next(r for r in res if r.item_id.startswith("distilled:task-77:"))
        assert hit.category == "distilled_example"
        assert hit.source_task_id == "task-77"
        # Parent expansion must attach the trace from the store, proving
        # expand_parents=True works over a distilled_example row.
        assert "[PARENT TRACE task-77]" in hit.content
        assert "diagnose_cache" in hit.content
