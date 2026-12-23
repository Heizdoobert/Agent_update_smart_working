"""Tests for agent_system.memory.approved (F-7): the read-only approved.db reader."""

from __future__ import annotations

import json
import os
import sqlite3
import urllib.parse
from pathlib import Path
from typing import Any

import pytest

from agent_system.memory import approved
from agent_system.memory.inbox import APPROVED_DDL

ROW1 = ("a" * 64, "mem", "", "alpha note", "t", 1.0)
ROW2 = ("b" * 64, "rcp", "k", "beta note", "t", 2.0)


def _publish(path: Path, rows: list[tuple[Any, ...]]) -> None:
    tmp = path.with_suffix(".tmp")
    con = sqlite3.connect(tmp)
    con.execute(APPROVED_DDL)
    con.executemany("INSERT INTO approved VALUES (?, ?, ?, ?, ?, ?)", rows)
    con.commit()
    con.close()
    os.replace(tmp, path)


@pytest.fixture
def db(tmp_path: Path) -> Path:
    p = tmp_path / "approved.db"
    _publish(p, [ROW1])
    return p


def test_open_is_read_only(db: Path) -> None:
    con = approved.open_approved(db)
    with pytest.raises(sqlite3.OperationalError):
        con.execute("DELETE FROM approved")
    con.close()


def test_search_sees_a_store_published_later(db: Path) -> None:
    assert approved.approved_search("alpha", path=db) == [approved.Hit(*ROW1[:5], score=1)]
    assert approved.approved_search("beta", path=db) == []
    _publish(db, [ROW1, ROW2])
    assert approved.approved_search("beta", path=db) == [approved.Hit(*ROW2[:5], score=1)]
    assert [h.sha256 for h in approved.approved_search("beta note", path=db)] == [ROW2[0], ROW1[0]]


def test_each_search_opens_a_new_connection(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real, opened = approved.open_approved, []

    def spy(path: Path) -> sqlite3.Connection:
        opened.append(path)
        return real(path)

    monkeypatch.setattr(approved, "open_approved", spy)
    for _ in range(3):
        approved.approved_search("alpha", path=db)
    assert opened == [db] * 3


def test_open_uri(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(sqlite3, "connect", lambda name, **kw: calls.append((name, kw)))
    approved.open_approved(tmp_path / "a b#.db")
    ((name, kw),) = calls
    assert name.endswith(urllib.parse.quote(os.sep) + "a%20b%23.db?mode=ro&immutable=1") and kw == {"uri": True}


def test_missing_file_is_not_created(tmp_path: Path) -> None:
    assert approved.approved_search("alpha", path=tmp_path / "no.db") == []
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("top_k,n", [(-1, 1), (0, 1), (3, 3), (99, 10)])
def test_top_k_is_clamped(db: Path, top_k: int, n: int) -> None:
    _publish(db, [(f"{i:064x}", "mem", "", "alpha", "t", 1.0) for i in range(12)])
    assert len(approved.approved_search("alpha", top_k, db)) == n


def test_main_prints_json(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert approved.main(["--query", "alpha", "--approved", str(db)]) == 0
    assert json.loads(capsys.readouterr().out) == [
        {"sha256": ROW1[0], "kind": "mem", "key": "", "text": "alpha note", "source": "t", "score": 1}
    ]
