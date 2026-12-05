"""Tests for the upgraded `agent_system.doctor` (schema-v2 + priors-smoke).

Covers:
  1. The Python floor check now requires >=3.14 (not the legacy 3.9).
  2. `memory-db` reports on the three core schema-v2 tables
     (semantic_memories, recovery_recipes, sessions) rather than the
     legacy `memories` table alone.
  3. The new required `schema-v2` check verifies the four semantic columns
     (embedding, source_task_id, source_issue_key, reinforcement_count).
  4. The new `priors-smoke` check (0-LLM) reports ok=True on a clean store.

All tests run against an isolated temp DB (AGENT_SYSTEM_DB_DIR) so they never
touch the real ~/.agent_system/agent_system.db.
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from agent_system import doctor
from agent_system.storage.sqlite_store import SQLiteStore

_CORE_TABLES = ("semantic_memories", "recovery_recipes", "sessions")
_SEMANTIC_V2_COLUMNS = ("embedding", "source_task_id", "source_issue_key", "reinforcement_count")


@pytest.fixture
def report(tmp_path, monkeypatch):
    """Run doctor against a fresh temp dir; return (report_dict, db_path)."""
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path))
    return doctor.run(), tmp_path / "agent_system.db"


def _by_name(rep: dict) -> dict:
    return {c["name"]: c for c in rep["checks"]}


def test_python_check_requires_3_14(report):
    rep, _ = report
    check = _by_name(rep)["python"]
    assert check["ok"] is True
    assert check["required"] is True
    # The detail must reflect the new >=3.14 floor (not the legacy 3.9 wording).
    assert "3.14" in check["detail"]


def test_memory_db_reports_three_core_tables(report):
    rep, _ = report
    check = _by_name(rep)["memory-db"]
    assert check["ok"] is True
    assert check["required"] is True
    detail = check["detail"]
    # All three core tables are named and reported with a row count.
    for table in _CORE_TABLES:
        assert table in detail
        assert f"{table}=" in detail


def test_schema_v2_check_present_and_ok(report):
    rep, _ = report
    check = _by_name(rep)["schema-v2"]
    assert check["ok"] is True
    assert check["required"] is True
    for col in _SEMANTIC_V2_COLUMNS:
        assert col in check["detail"]


def test_core_tables_actually_exist_in_store(report):
    """Guard the check against drift: verify the tables really are in the DB."""
    _, db_path = report
    with sqlite3.connect(str(db_path)) as c:
        names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    for table in _CORE_TABLES:
        assert table in names


def test_semantic_columns_actually_exist(report):
    _, db_path = report
    with sqlite3.connect(str(db_path)) as c:
        c.row_factory = sqlite3.Row
        cols = {r["name"] for r in c.execute("PRAGMA table_info(semantic_memories)").fetchall()}
    for col in _SEMANTIC_V2_COLUMNS:
        assert col in cols


def test_priors_smoke_is_ok_and_required(report):
    rep, _ = report
    check = _by_name(rep)["priors-smoke"]
    assert check["ok"] is True
    assert check["required"] is True
    assert "MemoryPriorEstimator" in check["detail"]


def test_all_required_checks_pass_and_json_serializable(report):
    rep, _ = report
    assert rep["ok"] is True
    required = [c for c in rep["checks"] if c["required"]]
    assert all(c["ok"] for c in required)
    # Must stay JSON-serializable (CI `agent-system doctor --json` + test contract).
    roundtripped = json.loads(json.dumps(rep))
    assert roundtripped["ok"] is True
    assert {c["name"] for c in roundtripped["checks"]} == {c["name"] for c in rep["checks"]}


def test_doctor_still_keeps_legacy_keys(report):
    """Backward-compat: the original check names must all still be present."""
    rep, _ = report
    names = {c["name"] for c in rep["checks"]}
    assert {"python", "version", "memory-db", "embeddings", "mcp-clients", "llm-patcher", "flow-task"} <= names
    # New required checks are additive.
    assert "schema-v2" in names
    assert "priors-smoke" in names


def test_store_can_be_inspected_cleanly(tmp_path):
    """A fresh store + EpisodicMemory (the doctor's production path) has all core tables.

    `SQLiteStore` creates semantic_memories + sessions; `EpisodicMemory` adds
    recovery_recipes. Together they form the schema-v2 surface doctor verifies.
    """
    from agent_system.memory.episodic import EpisodicMemory

    store = SQLiteStore(tmp_path / "iso.db")
    EpisodicMemory(store)
    with sqlite3.connect(str(store.db_path)) as c:
        names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert set(_CORE_TABLES) <= names
