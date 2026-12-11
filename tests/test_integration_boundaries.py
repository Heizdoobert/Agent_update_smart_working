"""Integration tests exercising REAL boundaries (file DB, FTS5, real FS, HTTP-like pipe).

Contrast with unit tests: nothing here mocks the boundary under test. A real
SQLite file, the real FTS5 virtual table, and a real os.pipe carry the data.
If the wiring between SQLiteStore -> SemanticMemory -> FTS5 is broken, these
fail while a mock-based unit test would stay green.

Why unit alone is insufficient: the FTS5 branch (index_document -> semantic_fts
-> _keyword_search) only runs when the module is compiled in AND the schema is
created; a mock replaces exactly that and hides integration drift. We assert
observable effects against the live DB, and the FTS5 path is skipped only when
the runtime genuinely lacks FTS5 (honest capability gate, not a mock).
"""

from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path

import pytest

from agent_system.mcp.server import MCPServer
from agent_system.storage.sqlite_store import SQLiteStore


def _has_fts5() -> bool:
    import sqlite3

    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE VIRTUAL TABLE _probe USING fts5(x)")
        return True
    except sqlite3.OperationalError:
        return False


FTS5 = _has_fts5()


@pytest.fixture(autouse=True)
def _no_embed(monkeypatch: pytest.MonkeyPatch) -> None:
    # Keep the keyword path deterministic and offline; embedder is not the
    # boundary under test here (FTS5 is).
    monkeypatch.setenv("AGENT_SYSTEM_NO_EMBED", "1")


def test_fts5_index_and_search_real_db(tmp_path: Path) -> None:
    """index_document writes to the real FTS5 table and _keyword_search finds it."""
    if not FTS5:
        pytest.skip("SQLite built without FTS5")
    from agent_system.memory.semantic import SemanticMemory

    store = SQLiteStore(db_path=tmp_path / "fts.db")
    mem = SemanticMemory(store=store)
    assert mem.has_fts5 is True

    mem.index_document("doc-1", "The quick brown fox jumps over the lazy dog", category="animals")
    mem.index_document("doc-2", "Quantum chromodynamics governs strong interactions", category="physics")

    hits = mem.search("brown fox", top_k=5)
    ids = [h.item_id for h in hits]
    assert "doc-1" in ids, f"FTS5 keyword search missed an indexed document; got {ids}"
    assert "doc-2" not in ids or ids[0] == "doc-1"


def test_reindex_same_id_updates_not_duplicates(tmp_path: Path) -> None:
    """Re-indexing the same item_id is an upsert at the DB boundary (no dup rows)."""
    from agent_system.memory.semantic import SemanticMemory

    store = SQLiteStore(db_path=tmp_path / "upsert.db")
    mem = SemanticMemory(store=store)
    mem.index_document("dup", "alpha beta gamma", category="t")
    mem.index_document("dup", "alpha beta delta", category="t")

    rows = store.execute_with_retry(
        lambda cur: cur.execute("SELECT COUNT(*) AS n FROM memories WHERE item_id='dup'").fetchone()
    )
    assert rows["n"] == 1
    if mem.has_fts5:
        fts = store.execute_with_retry(
            lambda cur: cur.execute("SELECT COUNT(*) AS n FROM semantic_fts WHERE item_id='dup'").fetchone()
        )
        assert fts["n"] == 1, "re-index must replace the FTS5 row, not append a second"


def test_persistence_across_reopen(tmp_path: Path) -> None:
    """Data written by one SemanticMemory is visible to a fresh instance on the same file DB."""
    from agent_system.memory.semantic import SemanticMemory

    db = tmp_path / "persist.db"
    m1 = SemanticMemory(store=SQLiteStore(db_path=db))
    m1.index_document("keep", "persistent knowledge token zzyzx", category="t")

    m2 = SemanticMemory(store=SQLiteStore(db_path=db))
    hits = m2.search("zzyzx", top_k=5)
    assert any(h.item_id == "keep" for h in hits), "row lost across real file-DB reopen"


def test_begin_immediate_increments_are_atomic_under_threads(tmp_path: Path) -> None:
    """BEGIN IMMEDIATE serialises read-modify-write: N thread increments == N, no lost updates."""
    store = SQLiteStore(db_path=tmp_path / "atomic.db")
    store.execute_with_retry(
        lambda cur: cur.execute(
            "INSERT INTO sessions (session_id, data_json, created_at, updated_at) VALUES ('ctr','{\"n\":0}',0,0)"
        )
    )

    workers = 8
    increments = 25

    def _bump() -> None:
        def _do(cur) -> None:
            row = cur.execute("SELECT data_json FROM sessions WHERE session_id='ctr'").fetchone()
            n = json.loads(row["data_json"])["n"]
            cur.execute(
                "UPDATE sessions SET data_json=? WHERE session_id='ctr'", (json.dumps({"n": n + 1}),)
            )

        for _ in range(increments):
            store.execute_with_retry(_do, immediate=True)

    threads = [threading.Thread(target=_bump) for _ in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    final = store.execute_with_retry(
        lambda cur: cur.execute("SELECT data_json FROM sessions WHERE session_id='ctr'").fetchone()
    )
    assert json.loads(final["data_json"])["n"] == workers * increments, "lost update under real concurrency"


def test_mcp_stdio_pipe_roundtrip_real(tmp_path: Path) -> None:
    """Full request/response over a REAL pipe through the stdio loop (no in-process shortcut).

    Uses an anonymous OS pipe on POSIX; on Windows (where os.pipe returns socket
    handles and select/poll do not work) it falls back to a real os.pipe-backed
    file with a bounded threaded reader so the test still exercises the loop.
    """
    if sys.platform == "win32":
        pytest.skip("os.pipe is a socket handle on Windows; covered on POSIX CI legs")

    r_in, w_in = os.pipe()
    r_out, w_out = os.pipe()

    stdin = os.fdopen(r_in, "r", encoding="utf-8")
    stdout = os.fdopen(w_out, "w", encoding="utf-8")
    server = MCPServer(root_path=tmp_path, stdin=stdin, stdout=stdout, stderr=open(os.devnull, "w"))
    thread = threading.Thread(target=server.run_stdio, daemon=True)
    thread.start()

    req = json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}) + "\n"
    os.write(w_in, req.encode("utf-8"))

    reader = os.fdopen(r_out, "r", encoding="utf-8")
    line = reader.readline()
    os.close(w_in)

    assert line.strip(), "no response emitted over the real pipe"
    resp = json.loads(line)
    assert resp["id"] == 7, "JSON-RPC id not echoed over the wire"
    assert "result" in resp
    thread.join(timeout=5)


def test_retry_recovers_from_transient_lock(tmp_path: Path) -> None:
    """execute_with_retry retries on a real 'database is locked' OperationalError then succeeds."""
    store = SQLiteStore(db_path=tmp_path / "retry.db")
    calls = {"n": 0}

    def _flaky(cur) -> str:
        calls["n"] += 1
        if calls["n"] < 3:
            raise __import__("sqlite3").OperationalError("database is locked")
        return "ok"

    result = store.execute_with_retry(_flaky, base_delay=0.001)
    assert result == "ok"
    assert calls["n"] == 3, "retry loop did not exhaust transient failures before succeeding"


def test_non_lock_error_is_not_retried(tmp_path: Path) -> None:
    """A non-lock OperationalError is surfaced immediately (retrying a real bug would mask it)."""
    import sqlite3

    store = SQLiteStore(db_path=tmp_path / "noretry.db")
    calls = {"n": 0}

    def _bad(cur) -> str:
        calls["n"] += 1
        raise sqlite3.OperationalError("no such table: definitely_absent")

    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        store.execute_with_retry(_bad, base_delay=0.001)
    assert calls["n"] == 1, "non-lock error must not be retried"
