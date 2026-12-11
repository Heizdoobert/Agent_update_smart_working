"""RRF fusion at the two production call sites, without a production refactor.

Branch outputs are injected at the fusion's input boundary (the branch
methods); fusion, ordering and finalisation run as in production.

SemanticMemory exposes its fused score (rounded to 6 dp). Fixture: keyword
rank D=1; vector ranks A=1, B=2, C=3. Exact scores are 1/61 (D, A), 1/62 (B),
1/63 (C). An off-by-one (1/(61+rank)) on either branch changes a score, so the
exact-score assertion kills both branch mutants.

SkillRegistry exposes only the ordering. The fixture has a tie (A and C at
1/61), resolved by insertion order (keyword branch first). This pins production
tie behaviour on purpose, because the score is not exposed. Keyword-only and
vector-only off-by-one mutants each change the order. A both-site off-by-one
does not: no fixture with up to 5 ranks per branch changes the order under it,
so it is reported as an equivalent survivor, not as killed.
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
    sm._keyword_search = lambda *a, **k: [_item("D")]  # type: ignore[method-assign]
    sm._vector_search = lambda *a, **k: [_item("A"), _item("B"), _item("C")]  # type: ignore[method-assign]
    return sm


def test_semantic_fused_scores_are_exact(semantic: SemanticMemory) -> None:
    results = semantic.search("anything", top_k=4, expand_parents=False)
    scores = {r.item_id: r.score for r in results}
    assert scores == {
        "A": round(1 / 61, 6),
        "D": round(1 / 61, 6),
        "B": round(1 / 62, 6),
        "C": round(1 / 63, 6),
    }
    assert [r.item_id for r in results][-2:] == ["B", "C"]


def test_semantic_top_k_keeps_highest_fused_scores(semantic: SemanticMemory) -> None:
    results = semantic.search("anything", top_k=2, expand_parents=False)
    assert {r.item_id for r in results} == {"A", "D"}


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
