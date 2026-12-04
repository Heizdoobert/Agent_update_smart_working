"""Working Scratchpad for isolated runtime session state and short-term reasoning."""

from __future__ import annotations

import json
import threading
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

from agent_system.core.truncator import ContextBudget, StructuralTruncator


class WorkingScratchpad:
    """Session-isolated, thread-safe short-term memory scratchpad.

    Values are capped at ``ContextBudget.SCRATCHPAD_STEP_BYTES`` (UTF-8) so a
    single oversized observation cannot blow the local model's context window.
    """

    _step_budget = ContextBudget.SCRATCHPAD_STEP_BYTES

    def __init__(self) -> None:
        self._meta_lock = threading.RLock()
        self._lock = self._meta_lock
        self._session_locks: dict[str, threading.RLock] = {}
        self._sessions: dict[str, dict[str, Any]] = {}
        self._default_session = "default"
        self._sessions[self._default_session] = {}
        self._session_locks[self._default_session] = threading.RLock()

    def _get_session_lock(self, session_id: str | None = None) -> threading.RLock:
        sid = session_id or self._default_session
        with self._meta_lock:
            if sid not in self._session_locks:
                self._session_locks[sid] = threading.RLock()
                if sid not in self._sessions:
                    self._sessions[sid] = {}
            return self._session_locks[sid]

    def _get_bucket(self, session_id: str | None = None) -> dict[str, Any]:
        sid = session_id or self._default_session
        with self._meta_lock:
            if sid not in self._sessions:
                self._sessions[sid] = {}
                self._session_locks[sid] = threading.RLock()
            return self._sessions[sid]

    def set(self, key: str, value: Any, session_id: str | None = None) -> None:
        """Store a key-value pair in scratchpad (value capped at SCRATCHPAD_STEP_BYTES)."""
        value = self._fit_value(value)
        lock = self._get_session_lock(session_id)
        with lock:
            bucket = self._get_bucket(session_id)
            bucket[key] = value

    @classmethod
    def _fit_value(cls, value: Any) -> Any:
        """Clamp oversized values to the per-step byte budget without crashing.

        - str / bytes: truncate to ``SCRATCHPAD_STEP_BYTES`` (UTF-8 safe).
        - dict / list / other structured data: JSON-serialize then truncate;
          fall back to a compact string repr if JSON fails.
        - Anything else (int, bool, objects, None): stored as-is — small by nature.
        """
        budget = cls._step_budget
        if isinstance(value, str):
            if len(value.encode("utf-8")) <= budget:
                return value
            return StructuralTruncator.truncate_text(value, max_bytes=budget)
        if isinstance(value, bytes):
            if len(value) <= budget:
                return value
            return value[:budget].decode("utf-8", errors="ignore") + "… [TRUNCATED]"
        if isinstance(value, (dict, list)):
            try:
                raw = json.dumps(value, ensure_ascii=False)
            except (TypeError, ValueError):
                raw = str(value)
            if len(raw.encode("utf-8")) <= budget:
                return value
            return StructuralTruncator.truncate_payload(raw, max_bytes=budget)
        return value

    def get(self, key: str, default: Any = None, session_id: str | None = None) -> Any:
        """Retrieve a value from scratchpad."""
        lock = self._get_session_lock(session_id)
        with lock:
            bucket = self._get_bucket(session_id)
            return bucket.get(key, default)

    def has(self, key: str, session_id: str | None = None) -> bool:
        """Check if key exists in scratchpad."""
        lock = self._get_session_lock(session_id)
        with lock:
            bucket = self._get_bucket(session_id)
            return key in bucket

    def delete(self, key: str, session_id: str | None = None) -> bool:
        """Delete key from scratchpad."""
        lock = self._get_session_lock(session_id)
        with lock:
            bucket = self._get_bucket(session_id)
            if key in bucket:
                del bucket[key]
                return True
            return False

    def clear(self, session_id: str | None = None) -> None:
        """Clear scratchpad contents."""
        sid = session_id or self._default_session
        lock = self._get_session_lock(sid)
        with lock, self._meta_lock:
            if sid in self._sessions:
                self._sessions[sid].clear()

    def export_dict(self, session_id: str | None = None) -> dict[str, Any]:
        """Export a copy of current scratchpad state."""
        lock = self._get_session_lock(session_id)
        with lock:
            bucket = self._get_bucket(session_id)
            return dict(bucket)

    @contextmanager
    def session(self, session_id: str) -> Generator[dict[str, Any]]:
        """Context manager scoping mutations to a specific session."""
        lock = self._get_session_lock(session_id)
        with lock:
            bucket = self._get_bucket(session_id)
            try:
                yield bucket
            finally:
                pass
