"""Concurrency-hardened SQLite store with WAL mode and exponential backoff retries."""

from __future__ import annotations

import os
import sqlite3
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from typing import TypeVar

T = TypeVar("T")


class SQLiteStore:
    """Thread-safe and multi-process friendly SQLite store configured with WAL mode."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        if db_path is None:
            # AGENT_SYSTEM_DB_DIR pins one DB for host and sandbox (Path.home() differs inside Docker)
            default_dir = Path(os.environ.get("AGENT_SYSTEM_DB_DIR") or Path.home() / ".agent_system")
            default_dir.mkdir(parents=True, exist_ok=True)
            self.db_path = default_dir / "agent_system.db"
        else:
            self.db_path = Path(db_path)
            self.db_path.parent.mkdir(parents=True, exist_ok=True)

        self._init_db()

    def get_connection(self) -> sqlite3.Connection:
        """Create and configure a connection with WAL and busy timeout."""
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=10.0,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        # Enforce WAL mode and 5000ms busy timeout
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    @contextmanager
    def transaction(self, immediate: bool = False) -> Generator[sqlite3.Cursor]:
        """Context manager for atomic transaction with auto-commit and rollback.

        ``immediate=True`` issues ``BEGIN IMMEDIATE`` before yielding, so the
        writer lock is acquired *before* the first statement. This serialises
        the whole read-compute-write window on SQLite's writer lock and is
        required for atomic counter increments under concurrent writers
        (deferred transactions — the default — let a second writer read the
        state before the first commits, causing last-writer-wins lost updates).
        """
        conn = self.get_connection()
        cursor = conn.cursor()
        try:
            if immediate:
                cursor.execute("BEGIN IMMEDIATE;")
            yield cursor
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def execute_with_retry(
        self,
        func: Callable[[sqlite3.Cursor], T],
        max_retries: int = 5,
        base_delay: float = 0.05,
        immediate: bool = False,
    ) -> T:
        """Execute a database function with exponential backoff on lock contention.

        ``immediate=True`` uses ``BEGIN IMMEDIATE`` (see :meth:`transaction`)
        so the entire func body runs under the writer lock — required for
        atomic read-modify-write of session state under concurrent dispatch.
        """
        last_error = None
        for attempt in range(max_retries):
            try:
                with self.transaction(immediate=immediate) as cursor:
                    return func(cursor)
            except sqlite3.OperationalError as e:
                if "locked" in str(e).lower() or "busy" in str(e).lower():
                    last_error = e
                    time.sleep(base_delay * (2**attempt))
                    continue
                raise
        raise sqlite3.OperationalError(f"Database locked after {max_retries} retries: {last_error}")

    def _init_db(self) -> None:
        """Initialize database schema tables."""

        def _init(cur: sqlite3.Cursor) -> None:
            # Sessions table
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    session_id TEXT PRIMARY KEY,
                    data_json TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                """
            )
            # Traces (Episodic) table
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS traces (
                    trace_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL,
                    step_index INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    observation TEXT NOT NULL,
                    reward REAL DEFAULT 0.0,
                    done INTEGER DEFAULT 0,
                    timestamp REAL NOT NULL,
                    metadata_json TEXT DEFAULT '{}'
                );
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_traces_task ON traces(task_id);")
            # Memories table
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS memories (
                    item_id TEXT PRIMARY KEY,
                    category TEXT NOT NULL,
                    content TEXT NOT NULL,
                    score REAL DEFAULT 1.0,
                    timestamp REAL NOT NULL,
                    metadata_json TEXT DEFAULT '{}'
                );
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_memories_cat ON memories(category);")
            # Optional embeddings (float32 blob) for semantic search
            cur.execute("CREATE TABLE IF NOT EXISTS memory_vectors (item_id TEXT PRIMARY KEY, vec BLOB NOT NULL);")
            # Persistent semantic memories with parent-child links to episodic tables.
            # Kept as a separate table so semantic rows survive restarts without
            # depending on the in-memory BM25 index; `memories` remains the
            # FTS/BM25 keyword source of truth.
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS semantic_memories (
                    item_id TEXT PRIMARY KEY,
                    content TEXT NOT NULL,
                    embedding BLOB,
                    source_task_id TEXT,
                    source_issue_key TEXT,
                    reinforcement_count INTEGER DEFAULT 1,
                    metadata_json TEXT,
                    updated_at REAL
                );
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_semantic_task_id ON semantic_memories(source_task_id);")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_semantic_issue_key ON semantic_memories(source_issue_key);")
            # Parent-child expansion ordering: traces by task then step
            cur.execute("CREATE INDEX IF NOT EXISTS idx_traces_task_step ON traces(task_id, step_index);")
            # v0.5.1: Incremental ingestion fingerprint table.
            # One row per documentation file the ingester has already indexed.
            # Used by KnowledgeIngester to SKIP unchanged files (0 re-embed,
            # 0 duplicate chunks) and by --force to bypass the skip.
            # Keyed by the POSIX-relative doc path (e.g. "docs/guide.md").
            # Fingerprint = sha256(first MAX_DOC_READ_BYTES) + ":" + st_size.
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS ingest_fingerprints (
                    rel_doc    TEXT PRIMARY KEY,
                    fingerprint TEXT NOT NULL,
                    size       INTEGER NOT NULL DEFAULT 0,
                    indexed_at REAL NOT NULL
                );
                """
            )
            # Backward-compat: legacy DBs created before this schema may lack columns.
            # ALTER TABLE ADD COLUMN is guarded so existing .db files migrate safely.
            for col, ddl in (
                ("source_task_id", "TEXT"),
                ("source_issue_key", "TEXT"),
                ("reinforcement_count", "INTEGER DEFAULT 1"),
            ):
                info = cur.execute("PRAGMA table_info(semantic_memories);").fetchall()
                if col not in {row["name"] for row in info}:
                    cur.execute(f"ALTER TABLE semantic_memories ADD COLUMN {col} {ddl};")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS checkout_documents (
                    checkout TEXT NOT NULL, rel_doc TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    PRIMARY KEY (checkout, rel_doc)
                )
            """)

        self.execute_with_retry(_init)
