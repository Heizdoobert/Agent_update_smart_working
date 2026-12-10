"""Session management for persistent state across CLI and multi-agent processes."""

from __future__ import annotations

import json
import math
import time
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from agent_system.core.budget import context_usage

if TYPE_CHECKING:
    import sqlite3

    from agent_system.storage.sqlite_store import SQLiteStore


def estimate_tokens(byte_count: int) -> int:
    """Estimate tokens from UTF-8 bytes, consistent with :class:`ContextBudget`.

    Convention: ``byte_count // 4`` (the same ~4 bytes/token factor used across
    the context budgets). At least 1 token for any non-zero byte count, 0 when
    the byte count is exactly 0 — so empty payloads never register usage.
    """
    if byte_count <= 0:
        return 0
    return max(1, byte_count // 4)



def _sanitize_floats(obj: Any) -> Any:
    """Recursively replace NaN/Inf with 0.0 for JSON compatibility."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else 0.0
    if isinstance(obj, dict):
        return {k: _sanitize_floats(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_floats(i) for i in obj]
    return obj


@dataclass
class Session:
    session_id: str
    data: dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self.data[key] = value
        self.updated_at = time.time()


class SessionManager:
    """Manages persistent sessions backed by SQLiteStore."""

    def __init__(self, store: SQLiteStore | None = None):
        # Imported lazily so the core layer has no module-level dependency on
        # storage (core stays importable on its own); the default is unchanged.
        if store is None:
            from agent_system.storage.sqlite_store import SQLiteStore as _SQLiteStore

            store = _SQLiteStore()
        self.store = store

    def create_session(
        self,
        session_id: str | None = None,
        initial_data: dict[str, Any] | None = None,
    ) -> Session:
        sid = session_id or str(uuid.uuid4())[:8]
        now = time.time()
        session = Session(
            session_id=sid,
            data=initial_data or {},
            created_at=now,
            updated_at=now,
        )
        self.save_session(session)
        return session

    def get_session(self, session_id: str) -> Session | None:
        def _fetch(cur: sqlite3.Cursor) -> Session | None:
            cur.execute(
                "SELECT session_id, data_json, created_at, updated_at FROM sessions WHERE session_id = ?;",
                (session_id,),
            )
            row = cur.fetchone()
            if not row:
                return None
            return Session(
                session_id=row["session_id"],
                data=json.loads(row["data_json"]),
                created_at=row["created_at"],
                updated_at=row["updated_at"],
            )

        return self.store.execute_with_retry(_fetch)

    def get_or_create(self, session_id: str) -> Session:
        existing = self.get_session(session_id)
        if existing:
            return existing
        return self.create_session(session_id=session_id)

    def record_token_usage(
        self,
        session_id: str,
        out_bytes: int,
        tool_name: str | None = None,
        budget_bytes: int | None = None,
        window_tokens: int = 256_000,
    ) -> dict[str, Any]:
        """Accumulate token-usage accounting for a session and persist it.

        Token estimation is consistent with :class:`ContextBudget` (~4 bytes/token)
        and the budget level is derived from :func:`agent_system.core.budget.context_usage`
        (warn @30% / critical @40%). The state lives under
        ``session.data["token_accounting"]`` so the ``sessions`` SQLite schema is
        untouched. Returns the current accounting state.
        """
        # Atomic read-modify-write in ONE transaction: the previous split (a read
        # txn in get_or_create + a write txn in save_session) was not atomic, so
        # two concurrent dispatches on the same session could interleave
        # read→compute→write and the later write would drop the earlier update
        # (last-writer-wins lost-update race). Doing the SELECT + compute +
        # UPSERT in a single cursor/transaction serializes on SQLite's writer
        # lock, so no update is lost under concurrent dispatch.
        now = time.time()
        safe_bytes = max(0, int(out_bytes))
        token_inc = estimate_tokens(safe_bytes)
        key = tool_name or "_unknown"
        usage_pct: float | None = None
        usage_level = "safe"
        usage_action = "continue"

        def _apply(cur: sqlite3.Cursor) -> None:
            nonlocal usage_pct, usage_level, usage_action
            cur.execute(
                "SELECT data_json, created_at, updated_at FROM sessions WHERE session_id = ?;",
                (session_id,),
            )
            row = cur.fetchone()
            if row is not None:
                data = json.loads(row["data_json"])
                created_at = row["created_at"]
            else:
                data = {}
                created_at = now

            ta = data.get("token_accounting")
            if not isinstance(ta, dict):
                ta = {}
            total_bytes = int(ta.get("total_bytes", 0)) + safe_bytes
            total_tokens_est = int(ta.get("total_tokens_est", 0)) + token_inc
            tool_calls = int(ta.get("tool_calls", 0)) + 1

            by_tool = ta.get("by_tool")
            if not isinstance(by_tool, dict):
                by_tool = {}
            slot = by_tool.get(key)
            if not isinstance(slot, dict):
                slot = {"bytes": 0, "tokens_est": 0, "calls": 0}
            slot["bytes"] = int(slot.get("bytes", 0)) + safe_bytes
            slot["tokens_est"] = int(slot.get("tokens_est", 0)) + token_inc
            slot["calls"] = int(slot.get("calls", 0)) + 1
            by_tool[key] = slot

            usage_pct, usage_level, usage_action = context_usage(total_tokens_est, window_tokens)
            ta.update(
                {
                    "total_bytes": total_bytes,
                    "total_tokens_est": total_tokens_est,
                    "tool_calls": tool_calls,
                    "window_tokens": window_tokens,
                    "by_tool": by_tool,
                    "last_budget_bytes": budget_bytes,
                    "last_tool": tool_name,
                    "last_usage_pct": usage_pct,
                    "last_level": usage_level,
                    "last_action": usage_action,
                }
            )
            data["token_accounting"] = ta
            data_json = json.dumps(_sanitize_floats(data), ensure_ascii=False, allow_nan=False)
            cur.execute(
                """
                INSERT INTO sessions (session_id, data_json, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    data_json = excluded.data_json,
                    updated_at = excluded.updated_at;
                """,
                (session_id, data_json, created_at, now),
            )

        # execute_with_retry wraps _apply in a single transaction (see
        # SQLiteStore.transaction) and backs off on lock contention. With
        # immediate=True the writer lock is held from before the SELECT to
        # after the UPSERT, so concurrent dispatches on the same session
        # fully serialize and no update is lost.
        self.store.execute_with_retry(_apply, immediate=True)

        # usage_* were set inside _apply (the transaction guarantees a single
        # writer per call, so the values are stable here); recompute only if the
        # callback never ran (defensive, same as the old fallback).
        if usage_pct is None:
            usage_pct, usage_level, usage_action = context_usage(0, window_tokens)
        session = self.get_session(session_id)
        ta = session.data.get("token_accounting") if session else {}
        if not isinstance(ta, dict):
            ta = {}
        return {
            "session_id": session_id,
            "total_bytes": int(ta.get("total_bytes", 0)),
            "total_tokens_est": int(ta.get("total_tokens_est", 0)),
            "tool_calls": int(ta.get("tool_calls", 0)),
            "window_tokens": window_tokens,
            "by_tool": dict(ta.get("by_tool") or {}),
            "usage_pct": usage_pct,
            "level": usage_level,
            "action": usage_action,
        }

    def get_token_accounting(self, session_id: str) -> dict[str, Any] | None:
        """Return the current token-accounting state for a session (or ``None``)."""
        session = self.get_session(session_id)
        if session is None:
            return None
        ta = session.data.get("token_accounting")
        if not isinstance(ta, dict):
            return None
        return dict(ta)

    def save_session(self, session: Session) -> None:
        session.updated_at = time.time()
        data_json = json.dumps(_sanitize_floats(session.data), ensure_ascii=False, allow_nan=False)

        def _save(cur: sqlite3.Cursor) -> None:
            cur.execute(
                """
                INSERT INTO sessions (session_id, data_json, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    data_json = excluded.data_json,
                    updated_at = excluded.updated_at;
                """,
                (session.session_id, data_json, session.created_at, session.updated_at),
            )

        self.store.execute_with_retry(_save)

    def delete_session(self, session_id: str) -> bool:
        def _delete(cur: sqlite3.Cursor) -> bool:
            cur.execute("DELETE FROM sessions WHERE session_id = ?;", (session_id,))
            return cur.rowcount > 0

        return self.store.execute_with_retry(_delete)

    def list_sessions(self) -> list[str]:
        def _list(cur: sqlite3.Cursor) -> list[str]:
            cur.execute("SELECT session_id FROM sessions ORDER BY updated_at DESC;")
            return [row["session_id"] for row in cur.fetchall()]

        return self.store.execute_with_retry(_list)
