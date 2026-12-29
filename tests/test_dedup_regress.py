"""Regressions: dedup must not merge into `doc:` chunks, and both vector stores must agree."""

from __future__ import annotations

import pytest

from agent_system.memory import embedder
from agent_system.memory.semantic import SemanticMemory
from agent_system.storage.sqlite_store import SQLiteStore


@pytest.fixture
def mem(tmp_path, monkeypatch):
    vecs = {"alpha": [1.0, 0.0], "alpha beta": [0.99, 0.1]}
    monkeypatch.setattr(embedder, "embed", lambda texts, **_: [vecs[t] for t in texts])
    return SemanticMemory(SQLiteStore(str(tmp_path / "m.db")))


def _rows(mem, sql):
    return mem.store.execute_with_retry(lambda cur: [tuple(r) for r in cur.execute(sql).fetchall()])


@pytest.mark.parametrize("meta", [{"task_id": "t1"}, {}])
def test_insight_does_not_merge_into_doc_chunk(mem, meta):
    mem.index_document("doc:a.md:0", "alpha", "brownfield_doc", metadata={"source_task_id": "doc:a.md"})
    mem.index_document("insight-1", "alpha beta", metadata=meta)
    assert _rows(mem, "SELECT item_id, content, source_task_id FROM semantic_memories ORDER BY item_id") == [
        ("doc:a.md:0", "alpha", "doc:a.md"),
        ("insight-1", "alpha beta", meta.get("task_id")),
    ]


def test_merge_updates_both_vector_stores(mem):
    mem.index_document("one", "alpha")
    mem.index_document("two", "alpha beta")
    vec = embedder.pack([0.99, 0.1])
    assert _rows(mem, "SELECT item_id, embedding FROM semantic_memories") == [("one", vec)]
    assert _rows(mem, "SELECT item_id, vec FROM memory_vectors") == [("one", vec)]


def test_write_without_embedding_drops_old_vector(mem, monkeypatch):
    mem.index_document("one", "alpha")
    monkeypatch.setattr(embedder, "embed", lambda texts, **_: None)
    mem.index_document("one", "gamma")
    assert _rows(mem, "SELECT embedding FROM semantic_memories") == [(None,)]
    assert _rows(mem, "SELECT * FROM memory_vectors") == []
