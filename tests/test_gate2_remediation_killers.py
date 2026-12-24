"""Gate 2 remediation killers (2026-12-13).

Targets mutants that the Evaluator rejected as equivalent but that are killable:
- ``SQLiteStore._init_db``: ``"XXTEXTXX"`` declared type on the migrated
  ``source_task_id`` / ``source_issue_key`` columns (ALTER TABLE path).
- ``SessionManager.record_token_usage``: ``if (session) or True`` re-read guard.
- ``SemanticMemory.index_document``: writes to the public ``fallback_bm25``
  in-memory index (add call and canonical-id merge).

Pure in-process: tmp SQLite files, no network, no embedder (``embedder.embed`` is
monkeypatched).
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from agent_system.core.session import SessionManager
from agent_system.core.truncator import StructuralTruncator
from agent_system.memory import embedder
from agent_system.memory.semantic import SemanticMemory
from agent_system.storage.sqlite_store import SQLiteStore


# ── sqlite _init_db: migrated column declared types ──────────────────────────
def _legacy_semantic_without_source_columns(path: Path) -> None:
    raw = sqlite3.connect(str(path))
    raw.execute(
        "CREATE TABLE semantic_memories (item_id TEXT PRIMARY KEY, content TEXT NOT NULL, "
        "embedding BLOB, metadata_json TEXT, updated_at REAL)"
    )
    raw.execute("INSERT INTO semantic_memories (item_id, content) VALUES ('legacy-1', 'old text')")
    raw.commit()
    raw.close()


def test_migrated_source_columns_declare_text_and_integer_types(tmp_path: Path) -> None:
    db = tmp_path / "legacy_types.db"
    _legacy_semantic_without_source_columns(db)
    SQLiteStore(db)

    conn = sqlite3.connect(str(db))
    try:
        info = {row[1]: row for row in conn.execute("PRAGMA table_info(semantic_memories)")}
        kept = conn.execute("SELECT content, source_task_id FROM semantic_memories").fetchall()
    finally:
        conn.close()

    assert info["source_task_id"][2] == "TEXT"
    assert info["source_issue_key"][2] == "TEXT"
    assert info["reinforcement_count"][2] == "INTEGER"
    assert kept == [("old text", None)]


# ── session record_token_usage: re-read guard ────────────────────────────────
def test_record_token_usage_does_not_crash_when_reread_returns_none(tmp_path: Path, monkeypatch) -> None:
    sm = SessionManager(store=SQLiteStore(tmp_path / "sess.db"))
    monkeypatch.setattr(sm, "get_session", lambda session_id: None)

    out = sm.record_token_usage("sess-1", 40, tool_name="probe")

    assert out["session_id"] == "sess-1"
    assert out["level"] == "safe"
    assert out["action"] == "continue"
    assert out["window_tokens"] == 256_000


def test_record_token_usage_persists_before_reread(tmp_path: Path) -> None:
    sm = SessionManager(store=SQLiteStore(tmp_path / "sess.db"))
    sm.record_token_usage("sess-2", 40, tool_name="probe")
    session = sm.get_session("sess-2")
    assert session is not None
    assert session.data["token_accounting"]["total_bytes"] == 40
    assert session.data["token_accounting"]["tool_calls"] == 1


# ── semantic index_document: public fallback_bm25 mirror ─────────────────────
@pytest.fixture
def no_embedding(monkeypatch):
    monkeypatch.setattr(embedder, "embed", lambda texts, query=False: None)


@pytest.fixture
def identical_embedding(monkeypatch):
    # cosine 1.0 for every text, so a second identical document merges (dedup).
    monkeypatch.setattr(embedder, "embed", lambda texts, query=False: [[1.0, 0.0, 0.0] for _ in texts])


def test_index_document_mirrors_item_into_fallback_bm25(tmp_path: Path, no_embedding) -> None:
    mem = SemanticMemory(store=SQLiteStore(tmp_path / "sem.db"))
    assert mem.fallback_bm25.doc_count == 0

    mem.index_document(
        "doc-a", "alpha beta gamma", category="ops", score=0.5, metadata={"task_id": "T1", "issue_key": "K1"}
    )

    assert set(mem.fallback_bm25.docs) == {"doc-a"}
    item = mem.fallback_bm25.docs["doc-a"]
    assert item.item_id == "doc-a"
    assert item.content == "alpha beta gamma"
    assert item.category == "ops"
    assert item.score == 0.5
    assert item.timestamp > 0
    assert item.metadata["task_id"] == "T1"
    assert item.source_task_id == "T1"
    assert item.source_issue_key == "K1"
    assert item.reinforcement_count == 1
    assert mem.fallback_bm25.doc_count == 1
    assert "doc-a" in mem.fallback_bm25.inverted_index["alpha"]


def test_dedup_merge_keys_fallback_bm25_by_canonical_id(tmp_path: Path, identical_embedding) -> None:
    mem = SemanticMemory(store=SQLiteStore(tmp_path / "sem.db"))
    mem.index_document("doc-a", "alpha beta gamma")
    mem.index_document("doc-b", "alpha beta gamma")  # near-duplicate: merges into doc-a

    assert set(mem.fallback_bm25.docs) == {"doc-a"}
    assert mem.fallback_bm25.docs["doc-a"].reinforcement_count == 2
    assert mem.fallback_bm25.doc_count == 1


# ── session create_session: created_at clock (#13) ───────────────────────────
def test_create_session_stamps_created_and_updated_from_clock(tmp_path: Path, monkeypatch) -> None:
    import time as _time

    monkeypatch.setattr(_time, "time", lambda: 1000.0)
    sm = SessionManager(store=SQLiteStore(tmp_path / "clock.db"))

    session = sm.create_session("clock-1")

    assert session.created_at == 1000.0
    assert session.updated_at == 1000.0


# ── session record_token_usage: re-read after a concurrent overwrite ─────────
def _hook_after_first_write(sm: SessionManager, monkeypatch, write) -> None:
    """Run ``write(cur)`` once, right after the first transaction commits.

    Simulates another writer changing the row between the commit and the
    re-read in ``record_token_usage``. ``write`` runs through the real store.
    """
    store = sm.store
    real = store.execute_with_retry
    fired = {"done": False}

    def wrapped(func, **kwargs):
        result = real(func, **kwargs)
        if not fired["done"]:
            fired["done"] = True
            real(write)
        return result

    monkeypatch.setattr(store, "execute_with_retry", wrapped)


def _overwrite_data(session_id: str, data: dict):
    import json as _json

    payload = _json.dumps(data)

    def write(cur) -> None:
        cur.execute("UPDATE sessions SET data_json = ? WHERE session_id = ?", (payload, session_id))

    return write


def test_record_token_usage_when_row_deleted_before_reread(tmp_path: Path, monkeypatch) -> None:
    sm = SessionManager(store=SQLiteStore(tmp_path / "race.db"))

    def delete(cur) -> None:
        cur.execute("DELETE FROM sessions WHERE session_id = ?", ("sess-del",))

    _hook_after_first_write(sm, monkeypatch, delete)
    out = sm.record_token_usage("sess-del", 40, tool_name="probe")

    assert out["session_id"] == "sess-del"
    assert out["tool_calls"] == 0
    assert out["level"] == "safe"


def test_record_token_usage_when_token_accounting_not_a_dict(tmp_path: Path, monkeypatch) -> None:
    sm = SessionManager(store=SQLiteStore(tmp_path / "race.db"))
    _hook_after_first_write(sm, monkeypatch, _overwrite_data("sess-str", {"token_accounting": "x"}))

    out = sm.record_token_usage("sess-str", 40, tool_name="probe")

    assert out["total_bytes"] == 0
    assert out["tool_calls"] == 0
    assert out["by_tool"] == {}


@pytest.mark.parametrize("field_name", ["total_bytes", "total_tokens_est", "tool_calls"])
def test_record_token_usage_defaults_are_zero_when_reread_lacks_keys(tmp_path: Path, monkeypatch, field_name: str) -> None:
    sm = SessionManager(store=SQLiteStore(tmp_path / "race.db"))
    _hook_after_first_write(sm, monkeypatch, _overwrite_data("sess-empty", {"token_accounting": {}}))

    out = sm.record_token_usage("sess-empty", 40, tool_name="probe")

    assert out[field_name] == 0


# ── Final Gate 2 conditions: connection timeout, retry diagnostics, truncator ──


def test_get_connection_uses_ten_second_busy_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = SQLiteStore(tmp_path / "timeout.db")
    seen: dict[str, object] = {}
    real_connect = sqlite3.connect

    def spy(*args: object, **kwargs: object) -> sqlite3.Connection:
        seen.update(kwargs)
        return real_connect(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(sqlite3, "connect", spy)
    store.get_connection().close()
    assert seen["timeout"] == 10.0


def test_execute_with_retry_zero_attempts_reports_none_as_last_error(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "retry0.db")
    with pytest.raises(sqlite3.OperationalError) as exc:
        store.execute_with_retry(lambda cur: 1, max_retries=0)
    assert str(exc.value) == "Database locked after 0 retries: None"


def test_execute_with_retry_exhaustion_reports_last_lock_error(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "retry2.db")
    calls: list[int] = []

    def locked(cur: sqlite3.Cursor) -> int:
        calls.append(1)
        raise sqlite3.OperationalError("database is locked")

    with pytest.raises(sqlite3.OperationalError) as exc:
        store.execute_with_retry(locked, max_retries=2, base_delay=0.0)
    assert len(calls) == 2
    assert str(exc.value) == "Database locked after 2 retries: database is locked"


def test_truncate_json_counts_keys_dropped_after_oversized_nested_value() -> None:
    assert StructuralTruncator.truncate_json({"k" * 80: {"a": "x" * 40, "b": "y" * 40}}, 150) == {"_omitted": "1 keys"}


def test_truncate_payload_list_at_one_byte_budget_is_empty_string() -> None:
    assert StructuralTruncator.truncate_payload("[1,2]", max_bytes=1) == ""


def test_truncate_json_list_at_two_byte_budget_is_empty_list() -> None:
    # "[]" is exactly 2 bytes: pins `max_bytes >= 2` at truncator.py (fallback branch).
    assert StructuralTruncator.truncate_json([1, 2, 3], max_bytes=2) == []


def test_truncate_json_dict_omitted_count_at_exact_budget_116() -> None:
    # Witness for truncator #36 (`>` vs `>=` on the dict candidate): the count must include "a".
    assert StructuralTruncator.truncate_json({"a": {"x": "y" * 100}, "b": 1}, 116) == {"a": {"_omitted": "1 keys"}, "b": 1}


def test_truncate_json_dict_candidate_of_exactly_the_budget_is_taken_whole() -> None:
    # `>` vs `>=`: {"b": 1, "a": ...} is exactly 116 bytes, so "a" goes in whole and then makes room
    # for the marker; it must not be shrunk as an oversize value.
    data = {"b": 1, "a": {"x": "y" * 92}, "c": "z" * 200}
    assert StructuralTruncator.truncate_json(data, 116) == {"b": 1, "_omitted": "2 keys"}


# ── truncate_json byte cap for max_bytes < 2 (user-approved 2026-12-14) ──────
def _rendered_bytes(out: object) -> int:
    text = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)
    return len(text.encode("utf-8"))


_TINY_CAP_INPUTS: list[object] = [
    {"a": 1},
    {},
    {"a": {"b": [1, 2, 3]}},
    {"k": "x" * 50, "j": "y" * 50},
    [1, 2, 3],
    [],
    [[1], [2]],
    ["x" * 50],
]


@pytest.mark.parametrize("max_bytes", [0, 1])
@pytest.mark.parametrize("data", _TINY_CAP_INPUTS)
def test_truncate_json_honors_byte_cap_below_two(data: object, max_bytes: int) -> None:
    assert _rendered_bytes(StructuralTruncator.truncate_json(data, max_bytes=max_bytes)) <= max_bytes


@pytest.mark.parametrize("max_bytes", [0, 1])
@pytest.mark.parametrize("data", _TINY_CAP_INPUTS)
def test_truncate_payload_honors_byte_cap_below_two(data: object, max_bytes: int) -> None:
    out = StructuralTruncator.truncate_payload(data, max_bytes=max_bytes)
    assert len(out.encode("utf-8")) <= max_bytes
