"""Layered search: cosine + centrality rerank (Fast), plus 1-hop neighbours (Deep)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_system.memory import embedder
from agent_system.memory.semantic import SemanticMemory, checkout_key
from agent_system.storage.sqlite_store import SQLiteStore


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SQLiteStore:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path / "db"))
    monkeypatch.setattr(embedder, "embed", lambda texts, query=False: [[1.0, 0.0] for _ in texts])
    return SQLiteStore()


def _node(store: SQLiteStore, item_id: str, cos: float, checkout: str = "/a") -> None:
    """A memory whose cosine with the query is ``cos``."""
    with store.transaction() as cur:
        cur.execute(
            "INSERT INTO memories (item_id, category, content, score, timestamp, metadata_json) VALUES (?,'g',?,1,0,?)",
            (item_id, f"text {item_id}", json.dumps({"checkout": checkout_key(checkout)})),
        )
        cur.execute(
            "INSERT INTO memory_vectors (item_id, vec) VALUES (?, ?)",
            (item_id, embedder.pack([cos, (1 - cos * cos) ** 0.5])),
        )


def _link(store: SQLiteStore, *pairs: tuple[str, str]) -> None:
    with store.transaction() as cur:
        cur.execute("CREATE TABLE IF NOT EXISTS memory_edges (src TEXT, dst TEXT, weight REAL, PRIMARY KEY (src, dst))")
        for a, b in pairs:
            cur.executemany("INSERT INTO memory_edges VALUES (?, ?, 0.8)", [(a, b), (b, a)])


def _ids(store: SQLiteStore, **kwargs: Any) -> list[str]:
    return [item.item_id for item in SemanticMemory(store).search("zzz", top_k=3, **kwargs)]


def _graph(store: SQLiteStore) -> None:
    for item_id, cos in (("a", 0.9), ("b", 0.8), ("c", 0.7), ("x", 0.1)):
        _node(store, item_id, cos)
    _link(store, ("a", "x"))


def test_deep_adds_the_neighbour_that_fast_lacks(store: SQLiteStore) -> None:
    _graph(store)
    assert _ids(store) == ["a", "b", "c"]
    assert _ids(store, deep=True) == ["a", "b", "c", "x"]


def test_neighbours_stay_in_the_searched_checkout(store: SQLiteStore) -> None:
    _graph(store)
    _node(store, "other", 0.5, "/b")
    _link(store, ("a", "other"))
    assert _ids(store, deep=True, checkout="/a") == ["a", "b", "c", "x"]


def test_fast_never_calls_the_deep_function(store: SQLiteStore, monkeypatch: pytest.MonkeyPatch) -> None:
    _graph(store)
    calls: list[object] = []
    monkeypatch.setattr(SemanticMemory, "_deep_expand", lambda *a: calls.append(a) or [])
    _ids(store)
    assert calls == []
    _ids(store, deep=True)
    assert len(calls) == 1


def test_top_cosine_item_without_centrality_stays_in_top_k(store: SQLiteStore) -> None:
    _node(store, "top", 0.9)
    for item_id in ("p", "q", "r"):
        _node(store, item_id, 0.85)
    _link(store, ("p", "q"), ("q", "r"), ("r", "p"))
    items = SemanticMemory(store).search("zzz", top_k=3)
    assert [i.item_id for i in items] == ["p", "q", "top"]
    assert items[0].score == pytest.approx(0.95, abs=1e-4) and items[2].score == pytest.approx(0.9, abs=1e-4)


@pytest.mark.parametrize("table", [False, True], ids=["no-table", "no-edges"])
def test_deep_without_edges_is_fast_with_a_warning(
    store: SQLiteStore, capsys: pytest.CaptureFixture[str], table: bool
) -> None:
    _node(store, "a", 0.9)
    if table:
        _link(store)
    assert _ids(store, deep=True) == _ids(store) == ["a"]
    assert capsys.readouterr().err.count("warning: deep search") == 1


def test_without_an_embedder_scores_stay_rrf(
    store: SQLiteStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _graph(store)
    monkeypatch.setattr(embedder, "embed", lambda texts, query=False: None)
    SemanticMemory(store)  # creates semantic_fts, which the raw inserts of _node skip
    with store.transaction() as cur:
        cur.execute("INSERT INTO semantic_fts (item_id, category, content) SELECT item_id, category, content FROM memories")
    for deep in (False, True):
        items = SemanticMemory(store).search("text", top_k=3, deep=deep)
        assert [i.score for i in items] == [round(1 / (60 + rank), 6) for rank in (1, 2, 3)]
    assert capsys.readouterr().err.count("warning: deep search") == 1
