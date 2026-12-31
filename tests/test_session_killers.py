"""Exact-output killers for core.session (mutation campaign survivors).

Targets: default-tool key, id generation length, Session.get defaults,
per-tool slot defaults for partially written accounting, and the exact key
names of the persisted last_* fields.
"""
from __future__ import annotations

import re
import time
from pathlib import Path

import pytest

from agent_system.core.budget import context_usage
from agent_system.core.session import Session, SessionManager, estimate_tokens
from agent_system.storage.sqlite_store import SQLiteStore


@pytest.fixture
def manager(tmp_path: Path) -> SessionManager:
    return SessionManager(store=SQLiteStore(db_path=tmp_path / "killers.db"))


def test_generated_session_id_is_eight_hex_chars(manager: SessionManager) -> None:
    session = manager.create_session()
    assert re.fullmatch(r"[0-9a-f]{8}", session.session_id)


def test_session_get_returns_given_default_for_missing_key() -> None:
    assert Session(session_id="s").get("missing", "dflt") == "dflt"
    assert Session(session_id="s").get("missing") is None


def test_session_set_refreshes_updated_at() -> None:
    session = Session(session_id="s", updated_at=0.0)
    before = time.time()
    session.set("k", 1)
    assert isinstance(session.updated_at, float)
    assert session.updated_at >= before


def test_default_tool_bucket_is_unknown_key(manager: SessionManager) -> None:
    manager.create_session(session_id="s")
    manager.record_token_usage("s", 8)
    accounting = manager.get_session("s").data["token_accounting"]
    assert set(accounting["by_tool"]) == {"_unknown"}
    assert accounting["by_tool"]["_unknown"] == {"bytes": 8, "tokens_est": 2, "calls": 1}


def test_persisted_last_fields_use_exact_keys(manager: SessionManager) -> None:
    manager.create_session(session_id="s")
    manager.record_token_usage("s", 400, tool_name="t", budget_bytes=1000, window_tokens=256_000)
    accounting = manager.get_session("s").data["token_accounting"]
    assert accounting["window_tokens"] == 256_000
    assert accounting["last_budget_bytes"] == 1000
    assert accounting["last_tool"] == "t"
    assert accounting["last_level"] == "safe"
    assert accounting["last_action"] == "continue"
    assert accounting["last_usage_pct"] == context_usage(100, 256_000)[0]


def test_returned_state_has_exact_fields(manager: SessionManager) -> None:
    manager.create_session(session_id="s")
    state = manager.record_token_usage("s", 400, tool_name="t")
    assert state["session_id"] == "s"
    assert state["total_bytes"] == 400
    assert state["total_tokens_est"] == estimate_tokens(400) == 100
    assert state["tool_calls"] == 1
    assert state["by_tool"] == {"t": {"bytes": 400, "tokens_est": 100, "calls": 1}}
    assert state["window_tokens"] == 256_000


def test_partial_by_tool_slot_defaults_to_zero(manager: SessionManager) -> None:
    manager.create_session(session_id="s")
    manager.record_token_usage("s", 4, tool_name="t")
    session = manager.get_session("s")
    session.data["token_accounting"]["by_tool"]["t"] = {}  # partially written slot
    manager.save_session(session)
    state = manager.record_token_usage("s", 8, tool_name="t")
    assert state["by_tool"]["t"] == {"bytes": 8, "tokens_est": 2, "calls": 1}


@pytest.mark.parametrize(("raw", "expected"), [(0, 0), (1, 1), (3, 1), (4, 1), (7, 1), (8, 2), (-5, 0), (5, 1), (1000, 250)])
def test_estimate_tokens_exact_values(raw: int, expected: int) -> None:
    assert estimate_tokens(raw) == expected
