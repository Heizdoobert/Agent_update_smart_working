"""v0.5 Polarity-Aware Semantic Dedup — tests.

Guards added in SemanticMemory._dedupe_or_none:
  1. Negation-parity / antonym conflict  -> near-duplicates of OPPOSITE
     meaning must NOT be merged (EN + VN).
  2. Mismatched source_issue_key         -> records from different issue
     lineages must NOT be cross-merged.

Strategy: deterministic fake embedder (same pattern as
tests/test_memory_upgrade.py) so cosine similarity is pinned >= 0.95 and the
tests never depend on the real embedding model's output.
"""

from __future__ import annotations

import sqlite3

import pytest

from agent_system.memory import embedder
from agent_system.memory.semantic import SemanticMemory, _has_polarity_conflict
from agent_system.storage.sqlite_store import SQLiteStore

# ── fake embedder: every text maps to one of two near-identical vectors ───
# cosine(BASE, NEAR) = 0.96 — pinned above DEDUP_THRESHOLD (0.90) and above
# 0.95, so dedup would merge any pair without the polarity/issue guards.
BASE = [1.0, 0.0, 0.0]
NEAR = [0.96, 0.28, 0.0]  # dot = 0.96, |BASE||NEAR| = 1.0 -> cosine = 0.96


def _cos(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(x * x for x in b) ** 0.5
    return dot / (na * nb)


@pytest.fixture
def fake_embedder_similar(monkeypatch):
    """All indexed/search texts embed to near-identical vectors (cos >= 0.95)."""
    assert _cos(BASE, NEAR) >= 0.95  # premise

    def fake_embed(texts: list[str], query: bool = False) -> list[list[float]]:
        # Alternate between BASE and NEAR by call parity — both within threshold.
        return [list(BASE if i % 2 == 0 else NEAR) for i in range(len(texts))]

    monkeypatch.setattr(embedder, "embed", fake_embed)


@pytest.fixture
def mem(tmp_path, fake_embedder_similar) -> SemanticMemory:
    return SemanticMemory(SQLiteStore(tmp_path / "polarity.db"))


def _row_ids(path) -> set[str]:
    conn = sqlite3.connect(str(path))
    ids = {r[0] for r in conn.execute("SELECT item_id FROM semantic_memories;")}
    conn.close()
    return ids


def _count_reinforcement(path, item_id: str) -> int:
    conn = sqlite3.connect(str(path))
    row = conn.execute(
        "SELECT reinforcement_count FROM semantic_memories WHERE item_id = ?;", (item_id,)
    ).fetchone()
    conn.close()
    return row[0]


# ── 1. Unit tests: _has_polarity_conflict ─────────────────────────────────


class TestHasPolarityConflict:
    def test_english_negation_parity_differs(self):
        # "don't" (1 negation, odd) vs clean (0 negations, even) -> conflict
        assert _has_polarity_conflict("don't enable the debug endpoint", "enable the debug endpoint")

    def test_english_both_odd_is_parity_match_but_antonym_free_no_conflict(self):
        # Both have exactly one negation -> parity matches; no antonym -> no conflict
        assert not _has_polarity_conflict(
            "never run the linter before commit", "never run the linter before push"
        )

    def test_english_double_negation_cancels(self):
        # "not not" = 2 negations (even) vs 0 (even) -> parity matches
        assert not _has_polarity_conflict("not not blocked", "blocked")

    def test_vietnamese_negation_parity_differs(self):
        assert _has_polarity_conflict("đừng bật cache trong production", "bật cache trong production")
        # "loại bỏ" (1 negation, odd) vs "giữ" (0 negations, even) -> conflict
        assert _has_polarity_conflict(
            "loại bỏ endpoint debug khi deploy", "giữ endpoint debug khi deploy"
        )
        # "không" (odd) vs clean (even) -> conflict
        assert _has_polarity_conflict("không deploy trong ngày lễ", "deploy trong ngày lễ")

    def test_english_antonym_enable_disable(self):
        assert _has_polarity_conflict(
            "always enable the debug endpoint", "never enable the debug endpoint"
        )
        assert _has_polarity_conflict("enable telemetry for prod", "disable telemetry for prod")

    def test_english_antonym_allow_deny_true_false(self):
        assert _has_polarity_conflict("allow anonymous access", "deny anonymous access")
        assert _has_polarity_conflict("set flag true by default", "set flag false by default")

    def test_vietnamese_antonym_bat_tat(self):
        assert _has_polarity_conflict("bật logging cho module", "tắt logging cho module")

    def test_vietnamese_phrase_cho_phep_cam(self):
        assert _has_polarity_conflict("cho phép deploy tự động", "cấm deploy tự động")

    def test_no_conflict_same_polarity(self):
        assert not _has_polarity_conflict(
            "cache invalidation rule: purge on deploy",
            "cache invalidation rule: purge during deploy",
        )

    def test_case_insensitive(self):
        assert _has_polarity_conflict("ALWAYS Enable the feature", "NEVER enable the feature")


# ── 2. Integration: dedup guard inside _dedupe_or_none ────────────────────


def test_negation_conflict_blocks_merge_en(mem: SemanticMemory, tmp_path):
    # cosines pinned >= 0.95 (would normally merge); opposite meaning must not.
    mem.index_document("a", "always enable the debug endpoint in prod", category="core")
    mem.index_document("b", "never enable the debug endpoint in prod", category="core")
    db = tmp_path / "polarity.db"
    ids = _row_ids(db)
    assert ids == {"a", "b"}, f"opposite-meaning records were merged: {ids}"


def test_negation_conflict_blocks_merge_vn(mem: SemanticMemory, tmp_path):
    mem.index_document("v1", "đừng bật cache trong môi trường production", category="core")
    mem.index_document("v2", "bật cache trong môi trường production", category="core")
    db = tmp_path / "polarity.db"
    assert _row_ids(db) == {"v1", "v2"}, "VN opposite-meaning records were merged"


def test_antonym_conflict_blocks_merge(mem: SemanticMemory, tmp_path):
    mem.index_document("e1", "enable telemetry for the production service", category="core")
    mem.index_document("e2", "disable telemetry for the production service", category="core")
    assert _row_ids(tmp_path / "polarity.db") == {"e1", "e2"}


def test_synonym_still_merges(mem: SemanticMemory, tmp_path):
    # Same polarity (no negation, no antonym) -> classic dedup merge is kept.
    mem.index_document("orig", "cache invalidation rule: purge on deploy", category="core")
    mem.index_document("dup", "cache invalidation rule: purge during deploy", category="core")
    db = tmp_path / "polarity.db"
    assert _row_ids(db) == {"orig"}, "synonyms must still merge into the original"
    assert _count_reinforcement(db, "orig") == 2


def test_mismatched_source_issue_key_blocks_merge(mem: SemanticMemory, tmp_path):
    # Identical-meaning texts from DIFFERENT issue lineages must not cross-merge.
    mem.index_document(
        "i1", "restart the listener service and re-run the deploy job",
        metadata={"issue_key": "ISSUE-A"},
    )
    mem.index_document(
        "i2", "restart the listener service and re-run the deploy job",
        metadata={"issue_key": "ISSUE-B"},
    )
    assert _row_ids(tmp_path / "polarity.db") == {"i1", "i2"}, (
        "records from different issues were cross-merged"
    )


def test_same_source_issue_key_still_merges(mem: SemanticMemory, tmp_path):
    mem.index_document(
        "s1", "restart the listener service and re-run the deploy job",
        metadata={"issue_key": "ISSUE-X"},
    )
    mem.index_document(
        "s2", "restart the listener service and re-run the deploy job",
        metadata={"issue_key": "ISSUE-X"},
    )
    db = tmp_path / "polarity.db"
    assert _row_ids(db) == {"s1"}, "same-issue duplicates must still merge"
    assert _count_reinforcement(db, "s1") == 2
