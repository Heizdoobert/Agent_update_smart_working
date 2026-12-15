"""Shared state and helpers for the MCP tool handler mixins."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agent_system.core.contracts import MemoryItem
from agent_system.core.session import SessionManager
from agent_system.memory.semantic import checkout_key, git_toplevel
from agent_system.metrics import RuntimeTelemetryCollector, get_default_telemetry
from agent_system.storage.sqlite_store import SQLiteStore


class HandlerBase:
    """Dispatcher state (root, lazy store, session, telemetry) shared by all handler mixins."""

    def __init__(
        self,
        root_path: str | Path = ".",
        session_manager: SessionManager | None = None,
        telemetry: RuntimeTelemetryCollector | None = None,
    ) -> None:
        self.root_path = Path(root_path).resolve()
        self._store: SQLiteStore | None = None
        self.session_manager = session_manager
        self._telemetry = telemetry if telemetry is not None else get_default_telemetry()

    @property
    def store(self) -> SQLiteStore:
        """Lazily initialize shared concurrency-safe SQLite store."""
        if self._store is None:
            self._store = SQLiteStore()
        return self._store

    @staticmethod
    def _memory_scope(root: Path, args: dict[str, Any]) -> dict[str, Any]:
        """search() kwargs for the git checkout of ``root``; ``all: true`` or a non-git root = unscoped."""
        top = None if args.get("all") is True else git_toplevel(root)
        if top is None:
            return {}
        return {"checkout": checkout_key(top), "include_untagged": True}  # pre-checkout rows have no owner

    @staticmethod
    def _memory_item_payload(r: MemoryItem) -> dict[str, Any]:
        """Serialize one MemoryItem for MCP egress (full content when expanded)."""
        return {
            "item_id": r.item_id,
            "score": r.score,
            "category": r.category,
            "content": r.content,
            "source_task_id": r.source_task_id,
            "source_issue_key": r.source_issue_key,
            "reinforcement_count": r.reinforcement_count,
        }
