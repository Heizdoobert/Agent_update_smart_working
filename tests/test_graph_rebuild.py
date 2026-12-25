"""`memory rebuild-graph`: similarity edges from stored embeddings, per checkout, offline."""

from __future__ import annotations

import json
import socket
from pathlib import Path

import pytest

from agent_system.cli.main import main
from agent_system.memory import embedder
from agent_system.memory.graph import centrality
from agent_system.storage.sqlite_store import SQLiteStore

pytest.importorskip("numpy")


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SQLiteStore:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path / "db"))
    return SQLiteStore()


def _node(store: SQLiteStore, item_id: str, vec: list[float], checkout: str | None = "/a") -> None:
    meta = json.dumps({} if checkout is None else {"checkout": checkout})
    with store.transaction() as cur:
        cur.execute(
            "INSERT INTO memories (item_id, category, content, score, timestamp, metadata_json) VALUES (?,'g','c',1,0,?)",
            (item_id, meta),
        )
        cur.execute("INSERT INTO memory_vectors (item_id, vec) VALUES (?, ?)", (item_id, embedder.pack(vec)))


def _edges(store: SQLiteStore) -> list[tuple[str, str]]:
    with store.transaction() as cur:
        return [(r[0], r[1]) for r in cur.execute("SELECT src, dst FROM memory_edges ORDER BY src, dst")]


def _rebuild(capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    capsys.readouterr()
    code = main(["memory", "rebuild-graph"])
    out, err = capsys.readouterr()
    return code, out, err


def test_zero_edges_with_two_nodes_is_an_error(db: SQLiteStore, capsys: pytest.CaptureFixture[str]) -> None:
    _node(db, "x", [1.0, 0.0])
    _node(db, "y", [0.0, 1.0])
    code, out, err = _rebuild(capsys)
    assert code != 0 and out == "" and "error:" in err and "0 edges" in err


def test_too_few_nodes_only_warns(db: SQLiteStore, capsys: pytest.CaptureFixture[str]) -> None:
    assert _rebuild(capsys)[0] == 0  # empty DB
    _node(db, "x", [1.0, 0.0], "/a")
    _node(db, "y", [1.0, 0.0], "/b")
    _node(db, "u1", [1.0, 0.0], None)  # untagged rows have no checkout, so they are never linked
    _node(db, "u2", [1.0, 0.0], None)
    code, _, err = _rebuild(capsys)
    assert code == 0 and "warning:" in err and "2 untagged" in err
    assert _edges(db) == []


def test_edges_two_way_per_checkout_and_idempotent(db: SQLiteStore, capsys: pytest.CaptureFixture[str]) -> None:
    _node(db, "a1", [1.0, 0.0], "/a")
    _node(db, "a2", [0.8, 0.6], "/a")  # cosine 0.8 with a1
    _node(db, "a3", [0.0, 1.0], "/a")  # 0.6 with a2: below threshold
    _node(db, "b1", [1.0, 0.0], "/b")  # identical to a1, other checkout
    _node(db, "b2", [1.0, 0.0], "/b")
    expected = [("a1", "a2"), ("a2", "a1"), ("b1", "b2"), ("b2", "b1")]
    for _ in range(2):
        code, out, _err = _rebuild(capsys)
        assert code == 0 and "5 node(s), 2 edge(s)" in out
        assert _edges(db) == expected


def test_mixed_vector_sizes_in_one_checkout_still_count_as_two_nodes(
    db: SQLiteStore, capsys: pytest.CaptureFixture[str]
) -> None:
    _node(db, "x", [1.0, 0.0])
    _node(db, "y", [1.0, 0.0, 0.0])
    code, _, err = _rebuild(capsys)
    assert code != 0 and "error:" in err


def test_centrality_is_weight_sum_over_checkout_max(db: SQLiteStore, capsys: pytest.CaptureFixture[str]) -> None:
    assert centrality(db) == {}  # never rebuilt
    _node(db, "a1", [1.0, 0.0], "/a")
    _node(db, "a2", [0.8, 0.6], "/a")  # 0.8 with a1, 0.96 with a3
    _node(db, "a3", [0.6, 0.8], "/a")  # 0.6 with a1: no edge
    _node(db, "b1", [1.0, 0.0], "/b")
    _node(db, "b2", [0.8, 0.6], "/b")
    _node(db, "lonely", [0.0, 1.0], "/b")
    assert _rebuild(capsys)[0] == 0
    scores = centrality(db)
    assert scores == pytest.approx({"a1": 0.8 / 1.76, "a2": 1.0, "a3": 0.96 / 1.76, "b1": 1.0, "b2": 1.0})


def test_degree_is_capped_at_k(db: SQLiteStore, capsys: pytest.CaptureFixture[str]) -> None:
    for i in range(12):
        _node(db, f"n{i:02}", [1.0, 0.0])
    assert _rebuild(capsys)[0] == 0
    sources = [src for src, _ in _edges(db)]
    assert sources and max(sources.count(s) for s in set(sources)) <= 8
    assert all((dst, src) in _edges(db) and src != dst for src, dst in _edges(db))


def test_index_init_rebuild_make_no_network_calls(
    db: SQLiteStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[str] = []

    def _blocked(*args: object, **kwargs: object) -> None:
        calls.append("net")
        raise OSError("network blocked")

    for name in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, name, _blocked)
    monkeypatch.setattr(socket, "getaddrinfo", _blocked)
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "README.md").write_text("# Notes\n\nBilling is owned by one service.\n", encoding="utf-8")
    monkeypatch.chdir(repo)
    # A stand-in for the local model: the real one may download weights on first use.
    monkeypatch.setattr(embedder, "embed", lambda texts, query=False: [[1.0, 0.0] for _ in texts])

    assert main(["memory", "index", "--id", "one", "--content", "alpha"]) == 0
    assert main(["init", "--memory-only", "--root", "."]) == 0

    def _no_embed(*args: object, **kwargs: object) -> None:
        raise AssertionError("rebuild-graph must not embed")

    monkeypatch.setattr(embedder, "embed", _no_embed)
    code, _, err = _rebuild(capsys)
    assert code == 0, err
    assert _edges(db) and calls == []
