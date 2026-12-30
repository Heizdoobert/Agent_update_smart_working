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
import queue
import sqlite3
import threading
import time
from pathlib import Path
from types import SimpleNamespace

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


PIPE_RESPONSE_LIMIT = 10  # seconds; a healthy stdio loop answers a ping in milliseconds


def _read_line_bounded(fd: int, timeout: float) -> str:
    """Return one newline-terminated line from fd, or whatever arrived before the deadline.

    select()/selectors only work on sockets on Windows, so a daemon reader thread
    does the blocking os.read and the caller waits on a queue with a timeout.
    """
    chunks: queue.Queue[bytes] = queue.Queue()

    def _pump() -> None:
        while True:
            chunk = os.read(fd, 65536)
            chunks.put(chunk)
            if not chunk or b"\n" in chunk:
                return

    threading.Thread(target=_pump, daemon=True).start()
    buf = b""
    deadline = time.monotonic() + timeout
    while b"\n" not in buf:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            chunk = chunks.get(timeout=remaining)
        except queue.Empty:
            break
        if not chunk:
            break
        buf += chunk
    return buf.split(b"\n", 1)[0].decode("utf-8", errors="replace")


def test_mcp_stdio_pipe_roundtrip_real(tmp_path: Path) -> None:
    """Full request/response over a REAL pipe through the stdio loop (no in-process shortcut).

    Portable: the response is read by a bounded threaded reader (no select on pipe fds),
    so the same test runs on POSIX and Windows.
    """
    r_in, w_in = os.pipe()
    r_out, w_out = os.pipe()

    stdin = os.fdopen(r_in, "r", encoding="utf-8")
    stdout = os.fdopen(w_out, "w", encoding="utf-8")
    devnull = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115 - closed in finally
    server = MCPServer(root_path=tmp_path, stdin=stdin, stdout=stdout, stderr=devnull)
    thread = threading.Thread(target=server.run_stdio, daemon=True)
    thread.start()
    try:
        req = json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}) + "\n"
        os.write(w_in, req.encode("utf-8"))
        # Bounded read: a hung server must fail here instead of blocking in readline forever.
        line = _read_line_bounded(r_out, PIPE_RESPONSE_LIMIT)
    finally:
        os.close(w_in)  # EOF lets a healthy stdio loop exit
        thread.join(timeout=5)
        stdout.close()
        stdin.close()
        devnull.close()
        os.close(r_out)

    assert line.strip(), f"no response emitted over the real pipe within {PIPE_RESPONSE_LIMIT}s"
    resp = json.loads(line)
    assert resp["id"] == 7, "JSON-RPC id not echoed over the wire"
    assert "result" in resp
    assert not thread.is_alive(), "stdio loop did not exit after EOF"


def test_retry_recovers_from_transient_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A second connection waits through a real writer lock and eventually commits."""
    db = tmp_path / "retry.db"
    SQLiteStore(db_path=db)
    class FastBusyStore(SQLiteStore):
        attempts = 0

        def get_connection(self):
            self.attempts += 1
            conn = super().get_connection()
            conn.execute("PRAGMA busy_timeout=1")
            return conn

    store = FastBusyStore(db_path=db)
    attempts_before = store.attempts
    owner = sqlite3.connect(db, timeout=1, check_same_thread=False)
    owner.execute("BEGIN IMMEDIATE")
    owner.execute("INSERT INTO sessions VALUES ('owner', '{}', 0, 0)")
    released = threading.Event()
    lock_observed = threading.Event()

    # The retry backoff is reached only after SQLite itself reports contention.
    # Hand the owner release signal there, avoiding scheduler-dependent sleeps.
    def signal_and_wait(_: float) -> None:
        lock_observed.set()
        assert released.wait(timeout=2), "lock owner failed to release after retry"

    monkeypatch.setattr("agent_system.storage.sqlite_store.time", SimpleNamespace(sleep=signal_and_wait))  # not every thread's sleep

    def release_owner() -> None:
        assert lock_observed.wait(timeout=2), "waiter never encountered the real lock"
        owner.commit()
        released.set()

    thread = threading.Thread(target=release_owner)
    thread.start()
    try:
        store.execute_with_retry(
            lambda cur: cur.execute("INSERT INTO sessions VALUES ('waiter', '{}', 0, 0)"),
            max_retries=8,
            base_delay=0.01,
            immediate=True,
        )
    finally:
        thread.join(timeout=2)
        owner.close()
    assert released.is_set()
    assert store.attempts - attempts_before >= 2, "real lock never exercised the retry loop"
    with sqlite3.connect(db) as check:
        assert check.execute("SELECT COUNT(*) FROM sessions WHERE session_id='waiter'").fetchone()[0] == 1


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
