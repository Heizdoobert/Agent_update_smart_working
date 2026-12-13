"""Tests for SQLiteStore (WAL mode, concurrency) and SessionManager."""

import concurrent.futures
import sqlite3
import tempfile
import threading
import time
from pathlib import Path

import pytest

from agent_system.core.session import SessionManager
from agent_system.storage import sqlite_store as sqlite_store_mod
from agent_system.storage.sqlite_store import SQLiteStore


@pytest.fixture
def temp_db():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        yield db_path
        # Force garbage collection to release any lingering SQLite handles
        # before attempting to release files and delete the directory.
        import gc
        gc.collect()
        _release_sqlite_files(db_path)


def _release_sqlite_files(db_path: Path) -> None:
    """Best-effort close of lingering handles + remove db files (WAL/SHM)."""
    for attempt in range(5):
        try:
            conn = sqlite3.connect(str(db_path), timeout=1.0)
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            conn.close()
            for suffix in ("", "-wal", "-shm", "-journal"):
                f = Path(str(db_path) + suffix)
                if f.exists():
                    f.unlink(missing_ok=True)
            return
        except OSError:
            time.sleep(0.05 * (attempt + 1))


def test_sqlite_store_wal_mode(temp_db):
    store = SQLiteStore(temp_db)
    conn = store.get_connection()
    cur = conn.cursor()
    cur.execute("PRAGMA journal_mode;")
    mode = cur.fetchone()[0]
    conn.close()
    assert mode.lower() == "wal"


def test_session_manager_lifecycle(temp_db):
    store = SQLiteStore(temp_db)
    mgr = SessionManager(store)

    session = mgr.create_session("sess-1", {"user": "tester", "step": 1})
    assert session.session_id == "sess-1"
    assert session.get("user") == "tester"

    # Fetch back
    fetched = mgr.get_session("sess-1")
    assert fetched is not None
    assert fetched.get("step") == 1

    # Update
    fetched.set("step", 2)
    fetched.set("status", "running")
    mgr.save_session(fetched)

    updated = mgr.get_session("sess-1")
    assert updated.get("step") == 2
    assert updated.get("status") == "running"

    # List & Delete
    sessions = mgr.list_sessions()
    assert "sess-1" in sessions

    mgr.delete_session("sess-1")
    assert mgr.get_session("sess-1") is None


def test_concurrent_writes(temp_db):
    store = SQLiteStore(temp_db)
    mgr = SessionManager(store)

    num_threads = 8
    num_writes_per_thread = 20

    def worker(worker_id):
        for i in range(num_writes_per_thread):
            sid = f"worker-{worker_id}-sess-{i}"
            sess = mgr.create_session(sid, {"data": i * 10})
            sess.set("updated", True)
            mgr.save_session(sess)
        return True

    with concurrent.futures.ThreadPoolExecutor(max_workers=num_threads) as executor:
        futures = [executor.submit(worker, w) for w in range(num_threads)]
        results = [f.result() for f in futures]

    assert all(results)
    all_sessions = mgr.list_sessions()
    assert len(all_sessions) == num_threads * num_writes_per_thread


def test_concurrent_store_init(temp_db):
    num_threads = 6

    def init_worker():
        # Explicitly manage connection to prevent WinError 32
        s = SQLiteStore(temp_db)
        try:
            exists = s.db_path.exists()
            # Ensure any internal handles are closed
            if hasattr(s, 'conn') and s.conn:
                s.conn.close()
        finally:
            pass
        return exists

    with concurrent.futures.ThreadPoolExecutor(max_workers=num_threads) as executor:
        futures = [executor.submit(init_worker) for _ in range(num_threads)]
        results = [f.result() for f in futures]

    assert all(results)


# ── Gate 2 mutation killers: SQLiteStore boundaries (real temp files) ──────
# Each test names the observable behaviour it pins. Retry timing is observed by
# recording the backoff schedule through a stub clock; the lock tests use real
# second connections, not injected OperationalError instances.


class _Clock:
    """Stub for the ``time`` module inside sqlite_store: records backoff sleeps."""

    def __init__(self) -> None:
        self.sleeps: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)


@pytest.fixture
def clock(monkeypatch):
    stub = _Clock()
    monkeypatch.setattr(sqlite_store_mod, "time", stub)
    return stub


def test_default_db_dir_from_env_is_created(tmp_path, monkeypatch):
    # AGENT_SYSTEM_DB_DIR pins the DB location and missing directories are created.
    target = tmp_path / "pinned" / "db"
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(target))
    store = SQLiteStore()
    assert store.db_path == target / "agent_system.db"
    assert store.db_path.is_file()


def test_default_db_dir_falls_back_to_home_dot_agent_system(tmp_path, monkeypatch):
    # With no env override the store lives in ~/.agent_system (HOME drives Path.home on POSIX).
    monkeypatch.delenv("AGENT_SYSTEM_DB_DIR", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    store = SQLiteStore()
    assert store.db_path == tmp_path / ".agent_system" / "agent_system.db"
    assert store.db_path.is_file()


def test_explicit_path_creates_nested_missing_parents(tmp_path):
    # parents=True is required: a deep, not-yet-existing directory must be created.
    db = tmp_path / "a" / "b" / "c" / "store.db"
    SQLiteStore(db)
    assert db.is_file()


def test_connection_usable_from_another_thread(temp_db):
    # check_same_thread=False: the store hands connections to worker threads.
    store = SQLiteStore(temp_db)
    conn = store.get_connection()
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(lambda: conn.execute("SELECT 41 + 1").fetchone()[0]).result() == 42
    finally:
        conn.close()


def test_connection_applies_wal_and_busy_timeout_pragmas(temp_db):
    store = SQLiteStore(temp_db)
    conn = store.get_connection()
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1  # NORMAL
        assert isinstance(conn.execute("SELECT 1").fetchone(), sqlite3.Row)
    finally:
        conn.close()


def test_default_transaction_is_deferred_and_immediate_takes_writer_lock(temp_db):
    store = SQLiteStore(temp_db)
    seen: dict[str, bool] = {}

    def probe(cur: sqlite3.Cursor) -> None:
        seen["in_tx"] = cur.connection.in_transaction

    store.execute_with_retry(probe)
    assert seen["in_tx"] is False  # deferred: nothing started before the first statement
    store.execute_with_retry(probe, immediate=True)
    assert seen["in_tx"] is True  # BEGIN IMMEDIATE issued before the body runs


def test_retry_gives_up_after_five_attempts_with_exponential_backoff(temp_db, clock):
    store = SQLiteStore(temp_db)
    calls: list[int] = []

    def always_locked(cur: sqlite3.Cursor) -> None:
        calls.append(1)
        raise sqlite3.OperationalError("database is locked")

    with pytest.raises(sqlite3.OperationalError, match=r"^Database locked after 5 retries: database is locked$"):
        store.execute_with_retry(always_locked)
    assert len(calls) == 5
    assert clock.sleeps == pytest.approx([0.05, 0.1, 0.2, 0.4, 0.8])


def test_transient_lock_is_retried_until_success(temp_db, clock):
    store = SQLiteStore(temp_db)
    attempts = {"n": 0}

    def flaky(cur: sqlite3.Cursor) -> str:
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise sqlite3.OperationalError("database table is locked")
        return "committed"

    assert store.execute_with_retry(flaky) == "committed"
    assert attempts["n"] == 3
    assert clock.sleeps == pytest.approx([0.05, 0.1])


@pytest.mark.parametrize("message", ["database is busy", "DATABASE IS BUSY", "database table is locked"])
def test_busy_and_locked_messages_are_both_retryable(temp_db, clock, message):
    store = SQLiteStore(temp_db)
    calls: list[int] = []

    def busy(cur: sqlite3.Cursor) -> None:
        calls.append(1)
        raise sqlite3.OperationalError(message)

    with pytest.raises(sqlite3.OperationalError):
        store.execute_with_retry(busy)
    assert len(calls) == 5


def test_non_lock_operational_error_surfaces_immediately(temp_db, clock):
    store = SQLiteStore(temp_db)
    calls: list[int] = []

    def broken(cur: sqlite3.Cursor) -> None:
        calls.append(1)
        raise sqlite3.OperationalError("no such table: missing_table")

    with pytest.raises(sqlite3.OperationalError, match="no such table: missing_table"):
        store.execute_with_retry(broken)
    assert len(calls) == 1
    assert clock.sleeps == []


def test_real_writer_lock_is_waited_out_then_retried(temp_db):
    # A second connection holds the writer lock past busy_timeout (5 s), so the
    # first attempt fails with a genuine "database is locked"; the retry succeeds
    # once the holder commits. Costs ~5.5 s by design.
    store = SQLiteStore(temp_db)
    holder = sqlite3.connect(str(temp_db), timeout=0, check_same_thread=False)
    holder.execute("BEGIN IMMEDIATE")
    release = threading.Timer(5.5, holder.rollback)
    release.start()
    try:
        started = time.monotonic()
        result = store.execute_with_retry(lambda cur: "wrote", immediate=True)
        elapsed = time.monotonic() - started
    finally:
        release.join()
        holder.close()
    assert result == "wrote"
    assert elapsed >= 5.0  # the first attempt really blocked on the lock


def test_real_writer_lock_released_quickly_needs_no_retry(temp_db, clock):
    store = SQLiteStore(temp_db)
    holder = sqlite3.connect(str(temp_db), timeout=0, check_same_thread=False)
    holder.execute("BEGIN IMMEDIATE")
    release = threading.Timer(0.2, holder.rollback)
    release.start()
    try:
        assert store.execute_with_retry(lambda cur: 7, immediate=True) == 7
    finally:
        release.join()
        holder.close()
    assert clock.sleeps == []  # busy_timeout absorbed the contention; no backoff needed


def _legacy_semantic_db(path: Path, columns: str, rows: str) -> None:
    raw = sqlite3.connect(str(path))
    raw.execute(f"CREATE TABLE semantic_memories ({columns})")
    raw.execute(rows)
    raw.commit()
    raw.close()


def test_legacy_semantic_table_gains_reinforcement_count_with_default(tmp_path):
    # Pre-reinforcement DB (source columns present) gains reinforcement_count as
    # INTEGER DEFAULT 1, keeps existing rows, and a second open does not re-add it.
    db = tmp_path / "legacy.db"
    _legacy_semantic_db(
        db,
        "item_id TEXT PRIMARY KEY, content TEXT NOT NULL, embedding BLOB, source_task_id TEXT, "
        "source_issue_key TEXT, metadata_json TEXT, updated_at REAL",
        "INSERT INTO semantic_memories (item_id, content, source_task_id) VALUES ('legacy-1', 'old text', 'T-1')",
    )
    SQLiteStore(db)
    SQLiteStore(db)

    conn = sqlite3.connect(str(db))
    try:
        info = conn.execute("PRAGMA table_info(semantic_memories)").fetchall()
        assert [row[1] for row in info] == [
            "item_id",
            "content",
            "embedding",
            "source_task_id",
            "source_issue_key",
            "metadata_json",
            "updated_at",
            "reinforcement_count",
        ]  # no duplicate or stray columns
        by_name = {row[1]: row for row in info}
        assert by_name["reinforcement_count"][2] == "INTEGER"
        assert by_name["reinforcement_count"][4] == "1"
        assert conn.execute("SELECT content, source_task_id, reinforcement_count FROM semantic_memories").fetchall() == [
            ("old text", "T-1", 1)
        ]
    finally:
        conn.close()


@pytest.mark.xfail(
    strict=True,
    reason="PRODUCT BUG (not fixed, source is off-limits): _init_db creates idx_semantic_task_id/"
    "idx_semantic_issue_key before ALTER TABLE adds source_task_id/source_issue_key, so a legacy "
    "semantic_memories table without those columns cannot be opened (sqlite3 'no such column').",
)
def test_legacy_semantic_table_without_source_columns_opens(tmp_path):
    db = tmp_path / "legacy_no_source.db"
    _legacy_semantic_db(
        db,
        "item_id TEXT PRIMARY KEY, content TEXT NOT NULL, embedding BLOB, metadata_json TEXT, updated_at REAL",
        "INSERT INTO semantic_memories (item_id, content) VALUES ('legacy-1', 'old text')",
    )
    SQLiteStore(db)
    conn = sqlite3.connect(str(db))
    try:
        names = [row[1] for row in conn.execute("PRAGMA table_info(semantic_memories)")]
    finally:
        conn.close()
    assert {"source_task_id", "source_issue_key", "reinforcement_count"} <= set(names)


def test_store_tables_and_indexes_exist_after_init(temp_db):
    SQLiteStore(temp_db)
    conn = sqlite3.connect(str(temp_db))
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    finally:
        conn.close()
    assert {"sessions", "traces", "memories", "memory_vectors", "semantic_memories", "checkout_documents"} <= tables
    assert {
        "idx_traces_task",
        "idx_memories_cat",
        "idx_semantic_task_id",
        "idx_semantic_issue_key",
        "idx_traces_task_step",
    } <= indexes
