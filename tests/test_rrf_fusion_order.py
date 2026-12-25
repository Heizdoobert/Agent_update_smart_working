"""Ranking at the two production call sites, without a production refactor.

Branch outputs are injected at the ranking's input boundary (the branch
methods); ranking, ordering and finalisation run as in production.

SemanticMemory: without vectors the score is RRF over the keyword ranks,
1/(60+rank), rounded to 6 dp; exact scores kill an off-by-one. With vectors the
score is cosine + 0.1 * centrality.

SkillRegistry exposes only the ordering. The fixture has a tie (A and C at
1/61), resolved by insertion order (keyword branch first). This pins production
tie behaviour on purpose, because the score is not exposed. Keyword-only and
vector-only off-by-one mutants each change the order. A both-site off-by-one
(RRF_K+rank+1 on both branches) is killed by the rank-13 fixture, which flips X
and Y when the mutant is applied (ranks above 5 matter).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from agent_system.core.contracts import MemoryItem
from agent_system.memory.semantic import SemanticMemory
from agent_system.skills.registry import SkillDefinition, SkillRegistry
from agent_system.storage.sqlite_store import SQLiteStore


def _item(item_id: str) -> MemoryItem:
    return MemoryItem(item_id=item_id, content=f"content {item_id}", category="general")


@pytest.fixture
def semantic(tmp_path: Path) -> SemanticMemory:
    sm = SemanticMemory(store=SQLiteStore(db_path=tmp_path / "sem.db"))
    sm._keyword_search = lambda *a, **k: [_item(n) for n in "DABC"]  # type: ignore[method-assign]
    sm._vector_search = lambda *a, **k: []  # type: ignore[method-assign]
    return sm


def test_semantic_fused_scores_are_exact(semantic: SemanticMemory) -> None:
    results = semantic.search("anything", top_k=4, expand_parents=False)
    assert [(r.item_id, r.score) for r in results] == [
        ("D", round(1 / 61, 6)),
        ("A", round(1 / 62, 6)),
        ("B", round(1 / 63, 6)),
        ("C", round(1 / 64, 6)),
    ]


def test_semantic_top_k_keeps_highest_fused_scores(semantic: SemanticMemory) -> None:
    results = semantic.search("anything", top_k=2, expand_parents=False)
    assert [r.item_id for r in results] == ["D", "A"]


def test_semantic_vector_scores_are_cosines(semantic: SemanticMemory) -> None:
    semantic._vector_search = lambda *a, **k: [  # type: ignore[method-assign]
        MemoryItem(item_id=n, content=n, category="general", score=c) for n, c in (("A", 0.9), ("B", 0.8))
    ]
    results = semantic.search("anything", top_k=5, expand_parents=False)
    assert [(r.item_id, r.score) for r in results][:2] == [("A", 0.9), ("B", 0.8)]
    assert [(r.item_id, r.score) for r in results][2:] == [("D", 0.0), ("C", 0.0)]  # keyword hits without a vector


def _skill(name: str) -> SkillDefinition:
    return SkillDefinition(name=name, description="d", instructions="i", path=f"/x/{name}.md", sha256="0")


def test_skill_fusion_order_pins_both_branches() -> None:
    """Keyword ranks A=1,B=2; vector rank C=1. Base scores: A=C=1/61 (tie, keyword branch inserted
    first so A precedes C), B=1/62. A keyword-only or vector-only off-by-one flips the order."""
    reg = SkillRegistry(allowed_roots=["/"])
    reg._skills = {n: _skill(n) for n in ["A", "B", "C"]}
    reg._keyword_rank = lambda skills, query: [("A", 2.0), ("B", 1.0)]  # type: ignore[method-assign]
    reg._vector_rank = lambda skills, query, embedder: [("C", 0.9)]  # type: ignore[method-assign]
    assert [s.name for s in reg.search_skills("q", top_k=3)] == ["A", "C", "B"]


def test_skill_fusion_order_rank_above_five_both_sites() -> None:
    """Evaluator fixture: keyword X..Y at ranks 1 and 5; vector X at rank 13, Y at rank 8.
    Base scores X=0.030092 > Y=0.030091. A both-site +1 (RRF_K=61) gives Y > X, so this
    kills the both-site mutant that the rank-1..3 fixture above cannot see."""
    reg = SkillRegistry(allowed_roots=["/"])
    names = ["X", "F1", "F2", "F3", "Y"] + [f"G{i}" for i in range(1, 14)]
    reg._skills = {n: _skill(n) for n in names}
    keyword = ["X", "F1", "F2", "F3", "Y"]
    vector = [f"G{i}" for i in range(1, 14)]
    vector[12] = "X"
    vector[7] = "Y"
    reg._keyword_rank = lambda skills, query: [(n, 1.0) for n in keyword]  # type: ignore[method-assign]
    reg._vector_rank = lambda skills, query, embedder: [(n, 1.0) for n in vector]  # type: ignore[method-assign]
    assert [s.name for s in reg.search_skills("q", top_k=2)] == ["X", "Y"]


def test_semantic_fusion_order_rank_above_five_both_sites(tmp_path: Path) -> None:
    """Keyword ranks above 5 score 1/(60+rank) too, and order the results."""
    sm = SemanticMemory(store=SQLiteStore(db_path=tmp_path / "sem2.db"))
    keyword = ["X", "F1", "F2", "F3", "Y", "F5", "F6"]
    sm._keyword_search = lambda *a, **k: [_item(n) for n in keyword]  # type: ignore[method-assign]
    sm._vector_search = lambda *a, **k: []  # type: ignore[method-assign]
    results = sm.search("anything", top_k=7, expand_parents=False)
    assert [(r.item_id, r.score) for r in results] == [(n, round(1 / (60 + i), 6)) for i, n in enumerate(keyword, 1)]
