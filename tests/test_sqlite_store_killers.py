"""Real-SQLite killers for storage.sqlite_store (round-2 survivors).

Retry policy is exercised through the public execute_with_retry with a real
database; only time.sleep is recorded (monkeypatched) so backoff is exact and
the suite stays fast. Lock contention for the immediate/deferred default is
created with a second real connection.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_system.storage import sqlite_store as mod
from agent_system.storage.sqlite_store import SQLiteStore


@pytest.fixture
def store(tmp_path: Path) -> SQLiteStore:
    return SQLiteStore(db_path=tmp_path / "s.db")


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    recorded: list[float] = []
    # the name in the store's module only: `mod.time.sleep` is the sleep of every thread in the process
    monkeypatch.setattr(mod, "time", SimpleNamespace(sleep=recorded.append))
    return recorded


def _locked_func(calls: list[int], message: str):
    def func(cur: sqlite3.Cursor) -> None:
        calls.append(1)
        raise sqlite3.OperationalError(message)

    return func


def test_locked_error_retries_five_times_with_exact_backoff(store: SQLiteStore, sleeps: list[float]) -> None:
    calls: list[int] = []
    with pytest.raises(sqlite3.OperationalError) as info:
        store.execute_with_retry(_locked_func(calls, "database is locked"))
    assert len(calls) == 5
    assert sleeps == [0.05, 0.1, 0.2, 0.4, 0.8]
    assert str(info.value) == "Database locked after 5 retries: database is locked"


def test_busy_error_is_retried_and_message_is_exact(store: SQLiteStore, sleeps: list[float]) -> None:
    calls: list[int] = []
    with pytest.raises(sqlite3.OperationalError) as info:
        store.execute_with_retry(_locked_func(calls, "database is busy"), max_retries=2, base_delay=0.01)
    assert len(calls) == 2
    assert sleeps == [0.01, 0.02]
    assert str(info.value) == "Database locked after 2 retries: database is busy"


def test_uppercase_lock_message_is_still_retried(store: SQLiteStore, sleeps: list[float]) -> None:
    calls: list[int] = []
    with pytest.raises(sqlite3.OperationalError):
        store.execute_with_retry(_locked_func(calls, "DATABASE IS LOCKED"), max_retries=3, base_delay=0.0)
    assert len(calls) == 3


def test_non_lock_operational_error_is_raised_immediately(store: SQLiteStore, sleeps: list[float]) -> None:
    calls: list[int] = []
    with pytest.raises(sqlite3.OperationalError, match="no such table: nope"):
        store.execute_with_retry(_locked_func(calls, "no such table: nope"))
    assert len(calls) == 1
    assert sleeps == []


def test_success_after_transient_lock_returns_value(store: SQLiteStore, sleeps: list[float]) -> None:
    attempts: list[int] = []

    def flaky(cur: sqlite3.Cursor) -> str:
        attempts.append(1)
        if len(attempts) < 3:
            raise sqlite3.OperationalError("database is locked")
        return "ok"

    assert store.execute_with_retry(flaky) == "ok"
    assert len(attempts) == 3
    assert sleeps == [0.05, 0.1]


def test_default_transaction_is_deferred_and_immediate_takes_writer_lock(store: SQLiteStore) -> None:
    other = sqlite3.connect(str(store.db_path), timeout=0)
    try:
        def probe_deferred(cur: sqlite3.Cursor) -> None:
            cur.execute("SELECT 1").fetchall()
            other.execute("BEGIN IMMEDIATE")  # succeeds: deferred txn holds no writer lock yet
            other.rollback()

        store.execute_with_retry(probe_deferred)

        def probe_immediate(cur: sqlite3.Cursor) -> None:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                other.execute("BEGIN IMMEDIATE")

        store.execute_with_retry(probe_immediate, immediate=True)
    finally:
        other.close()


def test_failed_transaction_rolls_back_and_reraises(store: SQLiteStore) -> None:
    def write_then_fail(cur: sqlite3.Cursor) -> None:
        cur.execute("INSERT INTO checkout_documents VALUES ('c', 'r', 'f')")
        raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        with store.transaction() as cur:
            write_then_fail(cur)
    with store.transaction() as cur:
        assert cur.execute("SELECT COUNT(*) FROM checkout_documents").fetchone()[0] == 0


def test_connection_pragmas_are_exact(store: SQLiteStore) -> None:
    conn = store.get_connection()
    try:
        assert conn.execute("PRAGMA journal_mode;").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA synchronous;").fetchone()[0] == 1  # NORMAL
        assert conn.execute("PRAGMA busy_timeout;").fetchone()[0] == 5000
        assert conn.row_factory is sqlite3.Row
    finally:
        conn.close()


def test_schema_has_exact_tables_and_indexes(store: SQLiteStore) -> None:
    conn = store.get_connection()
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'idx_%'")}
    finally:
        conn.close()
    assert {"sessions", "traces", "memories", "memory_vectors", "semantic_memories", "checkout_documents"} <= tables
    assert indexes == {
        "idx_traces_task", "idx_memories_cat", "idx_semantic_task_id",
        "idx_semantic_issue_key", "idx_traces_task_step",
    }


def test_legacy_semantic_table_migrates_with_exact_columns(tmp_path: Path) -> None:
    db = tmp_path / "legacy.db"
    legacy = sqlite3.connect(str(db))
    legacy.execute(
        "CREATE TABLE semantic_memories (item_id TEXT PRIMARY KEY, content TEXT NOT NULL, "
        "embedding BLOB, metadata_json TEXT, updated_at REAL)"
    )
    legacy.execute("INSERT INTO semantic_memories (item_id, content) VALUES ('old', 'legacy row')")
    legacy.commit()
    legacy.close()

    SQLiteStore(db_path=db)  # runs guarded migration
    SQLiteStore(db_path=db)  # second init must be a no-op, not a duplicate-column error

    conn = sqlite3.connect(str(db))
    try:
        cols = {row[1]: (row[2], row[4]) for row in conn.execute("PRAGMA table_info(semantic_memories)")}
        row = conn.execute("SELECT content, reinforcement_count, source_task_id FROM semantic_memories").fetchone()
    finally:
        conn.close()
    assert cols["source_task_id"] == ("TEXT", None)
    assert cols["source_issue_key"] == ("TEXT", None)
    assert cols["reinforcement_count"] == ("INTEGER", "1")
    assert row == ("legacy row", 1, None)


def test_fresh_db_has_no_duplicate_migrated_columns(store: SQLiteStore) -> None:
    conn = store.get_connection()
    try:
        names = [row[1] for row in conn.execute("PRAGMA table_info(semantic_memories)")]
    finally:
        conn.close()
    assert len(names) == len(set(names))
    assert {"source_task_id", "source_issue_key", "reinforcement_count"} <= set(names)


def test_write_waits_for_real_writer_lock_then_succeeds(store: SQLiteStore) -> None:
    """Real contention: a second connection holds the writer lock; a timer thread releases it
    after a short bounded delay. The immediate write must wait and then commit."""
    import threading
    import time

    holder = sqlite3.connect(str(store.db_path), timeout=0, isolation_level=None, check_same_thread=False)
    holder.execute("BEGIN IMMEDIATE")
    release = threading.Timer(0.3, holder.rollback)
    release.start()
    try:
        def write(cur: sqlite3.Cursor) -> None:
            cur.execute("INSERT INTO checkout_documents VALUES ('c', 'r', 'f')")

        started = time.monotonic()
        store.execute_with_retry(write, immediate=True)
        waited = time.monotonic() - started
    finally:
        release.join()
        holder.close()
    assert waited >= 0.25  # the write really waited on the held writer lock
    conn = store.get_connection()
    try:
        assert conn.execute("SELECT COUNT(*) FROM checkout_documents").fetchone()[0] == 1
    finally:
        conn.close()


def test_default_db_dir_prefers_env_then_home_dot_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pinned = tmp_path / "pinned"
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(pinned))
    assert SQLiteStore().db_path == pinned / "agent_system.db"
    assert (pinned / "agent_system.db").exists()

    monkeypatch.delenv("AGENT_SYSTEM_DB_DIR")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))  # Path.home() on Windows
    default = SQLiteStore()
    assert default.db_path == tmp_path / "home" / ".agent_system" / "agent_system.db"
    assert default.db_path.exists()


def test_missing_parent_directories_are_created(tmp_path: Path) -> None:
    db = tmp_path / "a" / "b" / "s.db"
    store = SQLiteStore(db_path=db)
    assert store.db_path == db
    assert db.exists()


def test_non_operational_errors_are_never_retried(store: SQLiteStore, sleeps: list[float]) -> None:
    calls: list[int] = []

    def raise_value(cur: sqlite3.Cursor) -> None:
        calls.append(1)
        raise ValueError("database is locked")

    with pytest.raises(ValueError, match="database is locked"):
        store.execute_with_retry(raise_value)
    assert len(calls) == 1
    assert sleeps == []


def test_integrity_error_with_lock_text_is_not_retried(store: SQLiteStore, sleeps: list[float]) -> None:
    calls: list[int] = []

    def raise_integrity(cur: sqlite3.Cursor) -> None:
        calls.append(1)
        raise sqlite3.IntegrityError("database is locked")

    with pytest.raises(sqlite3.IntegrityError):
        store.execute_with_retry(raise_integrity)
    assert len(calls) == 1
    assert sleeps == []


def test_zero_retries_never_calls_func_and_reports_no_cause(store: SQLiteStore, sleeps: list[float]) -> None:
    calls: list[int] = []

    def func(cur: sqlite3.Cursor) -> None:
        calls.append(1)

    with pytest.raises(sqlite3.OperationalError) as info:
        store.execute_with_retry(func, max_retries=0)
    assert calls == []
    assert sleeps == []
    assert str(info.value) == "Database locked after 0 retries: None"


def test_success_returns_value_without_sleeping(store: SQLiteStore, sleeps: list[float]) -> None:
    assert store.execute_with_retry(lambda cur: 42) == 42
    assert sleeps == []


def test_transaction_commits_on_success_and_is_visible_to_new_connection(store: SQLiteStore) -> None:
    with store.transaction() as cur:
        cur.execute("INSERT INTO checkout_documents VALUES ('c', 'r', 'f')")
    conn = store.get_connection()
    try:
        assert conn.execute("SELECT fingerprint FROM checkout_documents").fetchall()[0][0] == "f"
    finally:
        conn.close()


def test_transaction_closes_connection_on_success_and_on_error(store: SQLiteStore) -> None:
    with store.transaction() as cur:
        pass
    with pytest.raises(sqlite3.ProgrammingError):
        cur.execute("SELECT 1")

    with pytest.raises(RuntimeError):
        with store.transaction() as failing:
            raise RuntimeError("x")
    with pytest.raises(sqlite3.ProgrammingError):
        failing.execute("SELECT 1")


def test_get_connection_passes_exact_connect_arguments(
    store: SQLiteStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    real_connect = sqlite3.connect

    def spy(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        seen.append((args, kwargs))
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(mod.sqlite3, "connect", spy)
    conn = store.get_connection()
    conn.close()
    assert len(seen) == 1
    args, kwargs = seen[0]
    assert args == (str(store.db_path),)
    assert kwargs == {"timeout": 10.0, "check_same_thread": False}


def test_index_columns_are_exact(store: SQLiteStore) -> None:
    conn = store.get_connection()
    try:
        cols = {
            name: [row[2] for row in conn.execute(f"PRAGMA index_info({name})")]
            for name in (
                "idx_traces_task",
                "idx_memories_cat",
                "idx_traces_task_step",
                "idx_semantic_task_id",
                "idx_semantic_issue_key",
            )
        }
        tables = {
            name: conn.execute(
                "SELECT tbl_name FROM sqlite_master WHERE type='index' AND name=?", (name,)
            ).fetchone()[0]
            for name in cols
        }
    finally:
        conn.close()
    assert cols == {
        "idx_traces_task": ["task_id"],
        "idx_memories_cat": ["category"],
        "idx_traces_task_step": ["task_id", "step_index"],
        "idx_semantic_task_id": ["source_task_id"],
        "idx_semantic_issue_key": ["source_issue_key"],
    }
    assert tables == {
        "idx_traces_task": "traces",
        "idx_memories_cat": "memories",
        "idx_traces_task_step": "traces",
        "idx_semantic_task_id": "semantic_memories",
        "idx_semantic_issue_key": "semantic_memories",
    }


def test_reinit_is_idempotent_and_keeps_rows(tmp_path: Path) -> None:
    db = tmp_path / "again.db"
    first = SQLiteStore(db_path=db)
    with first.transaction() as cur:
        cur.execute("INSERT INTO sessions VALUES ('s1', '{}', 1.0, 1.0)")
    second = SQLiteStore(db_path=db)  # CREATE ... IF NOT EXISTS and guarded ALTER must not fail
    conn = second.get_connection()
    try:
        assert [r[0] for r in conn.execute("SELECT session_id FROM sessions")] == ["s1"]
    finally:
        conn.close()


def test_table_not_null_and_primary_key_constraints_are_enforced(store: SQLiteStore) -> None:
    conn = store.get_connection()
    try:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO sessions (session_id, data_json, created_at, updated_at) VALUES ('s', NULL, 1, 1)")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO traces (task_id, step_index, action, observation, timestamp) VALUES ('t', 0, NULL, 'o', 1)")
        conn.execute("INSERT INTO checkout_documents VALUES ('c', 'r', 'f1')")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO checkout_documents VALUES ('c', 'r', 'f2')")
        # Composite key: same checkout, different doc is allowed.
        conn.execute("INSERT INTO checkout_documents VALUES ('c', 'other', 'f3')")
        conn.commit()
    finally:
        conn.close()


def test_column_defaults_on_fresh_tables(store: SQLiteStore) -> None:
    conn = store.get_connection()
    try:
        conn.execute("INSERT INTO traces (task_id, step_index, action, observation, timestamp) VALUES ('t', 0, 'a', 'o', 1.0)")
        conn.execute("INSERT INTO memories (item_id, category, content, timestamp) VALUES ('m', 'c', 'x', 1.0)")
        conn.execute("INSERT INTO semantic_memories (item_id, content) VALUES ('s', 'x')")
        trace = conn.execute("SELECT trace_id, reward, done, metadata_json FROM traces").fetchone()
        mem = conn.execute("SELECT score, metadata_json FROM memories").fetchone()
        sem = conn.execute("SELECT reinforcement_count FROM semantic_memories").fetchone()
    finally:
        conn.close()
    assert tuple(trace) == (1, 0.0, 0, "{}")
    assert tuple(mem) == (1.0, "{}")
    assert sem[0] == 1


def test_trace_ids_are_autoincrement_and_never_reused(store: SQLiteStore) -> None:
    with store.transaction() as cur:
        cur.execute("INSERT INTO traces (task_id, step_index, action, observation, timestamp) VALUES ('t', 0, 'a', 'o', 1.0)")
        cur.execute("INSERT INTO traces (task_id, step_index, action, observation, timestamp) VALUES ('t', 1, 'a', 'o', 1.0)")
        cur.execute("DELETE FROM traces WHERE trace_id = 2")
        cur.execute("INSERT INTO traces (task_id, step_index, action, observation, timestamp) VALUES ('t', 2, 'a', 'o', 1.0)")
        ids = [r[0] for r in cur.execute("SELECT trace_id FROM traces ORDER BY trace_id")]
    assert ids == [1, 3]
