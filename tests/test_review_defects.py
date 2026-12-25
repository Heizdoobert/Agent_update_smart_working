"""SB-20261225-02 review defects: CLI top-k clamp, ids cut by the caps, Deep fallback warning per checkout."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_system.cli.main import main
from agent_system.core.truncator import _fit
from agent_system.memory import embedder
from agent_system.memory.graph import rebuild_graph
from agent_system.memory.semantic import SemanticMemory, checkout_key
from agent_system.storage.sqlite_store import SQLiteStore


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SQLiteStore:
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path / "db"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(embedder, "embed", lambda texts, query=False: None)
    return SQLiteStore()


def _search(capsys: pytest.CaptureFixture[str], top_k: int) -> tuple[list[dict], str, int]:
    capsys.readouterr()
    assert main(["memory", "search", "--query", "zebra", "--top-k", str(top_k)]) == 0
    out, err = capsys.readouterr()
    return json.loads(out), err, len(out.encode("utf-8"))


def test_top_k_that_fits_is_not_clamped(db: SQLiteStore, capsys: pytest.CaptureFixture[str]) -> None:
    for i in range(25):
        SemanticMemory(store=db).index_document(f"m{i:02}", f"zebra number {i}")
    rows, err, size = _search(capsys, 25)
    assert len(rows) == 25 and size <= 9216 and "left out" not in err


def test_lowest_ranks_are_left_out_only_when_they_cannot_fit(
    db: SQLiteStore, capsys: pytest.CaptureFixture[str]
) -> None:
    for i in range(25):
        SemanticMemory(store=db).index_document(f"{'p' * 400}{i:02}", f"zebra number {i}")
    ranked = [r.item_id for r in SemanticMemory(store=db).search("zebra", top_k=25, max_bytes=10**9)]
    rows, err, size = _search(capsys, 25)
    assert 0 < len(rows) < 25 and size <= 9216
    assert {r["id"] for r in rows} == set(ranked[: len(rows)])
    assert all(r["content"].startswith("zebra") for r in rows)
    assert f"{25 - len(rows)} lowest-ranked" in err


@pytest.mark.parametrize(("n", "width", "whole"), [(23, 200, True), (30, 600, False), (1, 5000, False)])
def test_fit_keeps_ids_usable(n: int, width: int, whole: bool) -> None:
    ids = [f"doc:{'d' * width}.md:{i}" for i in range(n)]
    items = [{"item_id": i, "category": "docs", "content": "text " * 1000} for i in ids]
    budget = 9216 - 2 * n
    fitted = _fit(items, budget)
    got = [f["item_id"] for f in fitted]
    assert len(set(got)) == n and (got == ids) == whole
    sizes = [len(json.dumps(f, ensure_ascii=False).encode("utf-8")) for f in fitted]
    assert max(sizes) <= 3072 and sum(sizes) <= budget and all(f["content"] for f in fitted)


def test_deep_warns_when_only_another_checkout_has_edges(
    db: SQLiteStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pytest.importorskip("numpy")
    vecs = {"completely different words": [0.8, 0.6]}  # cosine 0.8: linked, but not merged as a duplicate
    monkeypatch.setattr(embedder, "embed", lambda texts, query=False: [vecs.get(t, [1.0, 0.0]) for t in texts])
    memory = SemanticMemory(store=db)
    lone, linked = checkout_key("/lone"), checkout_key("/linked")
    memory.index_document("a", "zebra alone", metadata={"checkout": lone})
    for item_id, text in (("b1", "zebra one"), ("b2", "completely different words")):
        memory.index_document(item_id, text, category=item_id, metadata={"checkout": linked})
    assert rebuild_graph(db)[1] >= 1
    capsys.readouterr()
    memory.search("zebra", checkout=linked, deep=True)
    assert "deep search unavailable" not in capsys.readouterr().err
    memory.search("zebra", checkout=lone, deep=True)
    assert "deep search unavailable" in capsys.readouterr().err


@pytest.mark.parametrize("vectors", [False, True])
def test_candidate_pool_covers_top_k(db: SQLiteStore, monkeypatch: pytest.MonkeyPatch, vectors: bool) -> None:
    if vectors:  # distinct directions, so nothing is merged as a duplicate
        monkeypatch.setattr(
            embedder, "embed", lambda texts, query=False: [[float(t.split()[-1] == str(i)) for i in range(60)] for t in texts]
        )
    memory = SemanticMemory(store=db)
    for i in range(60):
        memory.index_document(f"m{i:02}", f"zebra number {i}")

    def found(top_k: int) -> int:
        return len(memory.search("zebra 0", top_k=top_k, max_bytes=10**9))

    assert [found(k) for k in (-1, 0, 25, 40, 60)] == [0, 0, 25, 40, 60]


def test_deep_warns_when_edges_leave_the_category(
    db: SQLiteStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pytest.importorskip("numpy")
    vecs = {"zebra x1": [1.0, 0.0, 0.0], "zebra x2": [0.0, 0.0, 1.0], "zebra y1": [0.8, 0.6, 0.0]}
    monkeypatch.setattr(embedder, "embed", lambda texts, query=False: [vecs.get(t, [1.0, 0.0, 0.0]) for t in texts])
    memory = SemanticMemory(store=db)
    here = checkout_key("/here")
    for item_id, category in (("x1", "one"), ("x2", "one"), ("y1", "two")):
        memory.index_document(item_id, f"zebra {item_id}", category=category, metadata={"checkout": here})
    assert rebuild_graph(db)[1] == 1  # x1-y1 only
    capsys.readouterr()
    memory.search("zebra", checkout=here, deep=True)
    assert "deep search unavailable" not in capsys.readouterr().err
    memory.search("zebra", category="one", checkout=here, deep=True)
    assert "deep search unavailable" in capsys.readouterr().err


def test_fenced_results_are_not_left_out(db: SQLiteStore, capsys: pytest.CaptureFixture[str]) -> None:
    for i in range(80):
        SemanticMemory(store=db).index_document(f"m{i:02}", "```py\n" + f"zebra = {i}\n" * 40 + "```")
    for top_k in range(60, 81):
        rows, err, size = _search(capsys, top_k)
        assert (len(rows), "left out" in err) == (top_k, False) and size <= 9216
        assert all("zebra" in r["content"] and r["content"].count("```") % 2 == 0 for r in rows)


def test_huge_top_k_is_clamped(db: SQLiteStore, capsys: pytest.CaptureFixture[str]) -> None:
    SemanticMemory(store=db).index_document("m", "zebra")
    assert len(_search(capsys, 10**20)[0]) == 1
