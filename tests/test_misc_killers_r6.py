"""Exact-value killers for mutation round 6 (misc modules).

Targets: ``agent_system.doctor``, ``agent_system.memory.scratchpad``,
``agent_system.memory.embedder``, ``agent_system.mcp.handlers.base`` and
``agent_system.mcp.handlers.memory``.

Every doctor/handler check runs against an isolated temp DB
(AGENT_SYSTEM_DB_DIR) and a temp HOME, so the real
~/.agent_system/agent_system.db and the real client config files are never
touched. The MCP handler tests go through ``MCPServer.handle_message`` with a
real ``tools/call`` envelope. The embedder tests replace only the optional
``fastembed`` backend (absent, raising, or a fake that returns vectors) so the
no-model-download path is exercised without a network or new dependency.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import sqlite3
import struct
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from agent_system import __version__, doctor
from agent_system.core.contracts import MemoryItem
from agent_system.core.session import SessionManager
from agent_system.core.truncator import ContextBudget
from agent_system.mcp.handlers.base import HandlerBase
from agent_system.mcp.server import MCPServer
from agent_system.memory import embedder
from agent_system.memory.episodic import EpisodicMemory
from agent_system.memory.scratchpad import WorkingScratchpad
from agent_system.memory.semantic import SemanticMemory, checkout_of
from agent_system.metrics import RuntimeTelemetryCollector, get_default_telemetry
from agent_system.sdk import installer
from agent_system.storage.sqlite_store import SQLiteStore

BUDGET = ContextBudget.SCRATCHPAD_STEP_BYTES
MARK = "\n... [TRUNCATED]"


# ── shared fixtures / helpers ─────────────────────────────────────────────


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Fresh DB dir, fresh HOME, no LLM/embed/flow overrides. Returns the DB dir."""
    db = tmp_path / "db"
    db.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(db))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # Path.home() on Windows
    monkeypatch.setenv("APPDATA", str(home / "AppData" / "Roaming"))  # Claude Desktop config on Windows
    monkeypatch.setenv("AGENT_SYSTEM_NO_EMBED", "1")
    monkeypatch.delenv("AGENT_SYSTEM_LLM_PATCH", raising=False)
    monkeypatch.delenv("AGENT_SYSTEM_CLAUDE", raising=False)
    monkeypatch.delenv("FLOW_TASK_BIN", raising=False)
    return db


def _checks(rep: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {c["name"]: c for c in rep["checks"]}


# ══════════════════════════════════════════════════════════════════════════
# doctor
# ══════════════════════════════════════════════════════════════════════════


def test_doctor_fresh_store_exact_details(isolated_env: Path) -> None:
    checks = _checks(doctor.run())
    db_path = isolated_env / "agent_system.db"
    assert checks["memory-db"] == {
        "name": "memory-db",
        "ok": True,
        "detail": f"{db_path} (semantic_memories=0, recovery_recipes=0, sessions=0)",
        "required": True,
    }
    assert checks["schema-v2"] == {
        "name": "schema-v2",
        "ok": True,
        "detail": "semantic_memories schema-v2 OK (embedding, source_task_id, source_issue_key, reinforcement_count)",
        "required": True,
    }
    assert checks["python"]["ok"] is True
    assert checks["python"]["detail"] == f"{sys.version.split()[0]} (requires >=3.14)"
    assert checks["version"]["ok"] is True and checks["version"]["detail"] == __version__
    assert checks["llm-patcher"]["detail"] == "off (AGENT_SYSTEM_LLM_PATCH=1 to enable)"
    assert checks["llm-patcher"]["required"] is False


def test_doctor_memory_counts_reflect_store_contents(isolated_env: Path) -> None:
    store = SQLiteStore()
    EpisodicMemory(store).record_recipe("some-issue", "fix it")
    checks = _checks(doctor.run())
    assert "(semantic_memories=0, recovery_recipes=1, sessions=0)" in checks["memory-db"]["detail"]


def test_doctor_unopenable_store_reports_error_text(isolated_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    blocker = tmp_path / ("n" * 200)  # long name so the OS error text exceeds 201 chars
    blocker.write_text("x")
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(blocker))
    expected = None
    try:
        SQLiteStore()
    except Exception as e:  # the exact error text doctor must echo (truncated to 200 / 160 / 120)
        expected = str(e)
    rep = doctor.run()
    assert expected is not None and len(expected) > 201
    checks = _checks(rep)
    assert checks["schema-v2"]["ok"] is False and checks["schema-v2"]["required"] is True
    assert checks["priors-smoke"]["ok"] is False and checks["priors-smoke"]["required"] is True
    assert checks["memory-db"]["ok"] is False and checks["memory-db"]["required"] is True
    assert checks["memory-db"]["detail"] == expected[:200]
    assert checks["schema-v2"]["detail"] == f"could not initialize/inspect schema: {expected[:120]}"
    assert checks["priors-smoke"]["detail"] == f"priors path raised: {expected[:160]}"
    assert rep["ok"] is False


def test_doctor_corrupt_db_file_reports_connection_failure(isolated_env: Path) -> None:
    (isolated_env / "agent_system.db").write_bytes(b"garbage, not sqlite" * 10)
    checks = _checks(doctor.run())
    assert checks["memory-db"]["ok"] is False
    assert checks["memory-db"]["detail"] == "file is not a database"
    assert checks["schema-v2"]["detail"] == "could not initialize/inspect schema: file is not a database"


def test_doctor_embeddings_check_follows_env_and_fastembed_presence(isolated_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real_find_spec = importlib.util.find_spec

    def fake_find_spec(name: str, *a: Any, **k: Any) -> Any:
        if name == "fastembed":
            return None
        return real_find_spec(name, *a, **k)

    monkeypatch.setattr(importlib.util, "find_spec", fake_find_spec)
    monkeypatch.setenv("AGENT_SYSTEM_NO_EMBED", "0")
    emb = _checks(doctor.run())["embeddings"]
    assert emb == {"name": "embeddings", "ok": False, "detail": "BM25 only (pip install 'agent-system[embed]')", "required": False}

    monkeypatch.setattr(
        importlib.util, "find_spec", lambda name, *a, **k: object() if name == "fastembed" else real_find_spec(name, *a, **k)
    )
    assert _checks(doctor.run())["embeddings"] == {"name": "embeddings", "ok": True, "detail": "fastembed", "required": False}

    monkeypatch.setenv("AGENT_SYSTEM_NO_EMBED", "1")
    assert _checks(doctor.run())["embeddings"]["ok"] is False


def test_doctor_llm_patcher_env_switch(isolated_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_SYSTEM_LLM_PATCH", "1")
    assert _checks(doctor.run())["llm-patcher"] == {"name": "llm-patcher", "ok": True, "detail": "on", "required": False}
    monkeypatch.setenv("AGENT_SYSTEM_LLM_PATCH", "true")
    assert _checks(doctor.run())["llm-patcher"]["detail"] == "off (AGENT_SYSTEM_LLM_PATCH=1 to enable)"


def test_doctor_mcp_clients_detects_registered_configs(isolated_env: Path, tmp_path: Path) -> None:
    home = Path(os.environ["HOME"])
    registered = json.dumps({"mcpServers": {"agent-system": {"command": "x"}, "other": {}}})
    desktop = installer.get_claude_desktop_config_path()  # per OS; the exact paths are pinned in the installer tests
    assert desktop is not None and desktop.is_relative_to(home)
    desktop.parent.mkdir(parents=True)
    desktop.write_text(registered, encoding="utf-8")
    cursor = home / ".cursor" / "mcp.json"
    cursor.parent.mkdir(parents=True)
    cursor.write_text(json.dumps({"mcpServers": {"other": {}}}), encoding="utf-8")
    windsurf = home / ".codeium" / "windsurf" / "mcp_config.json"
    windsurf.parent.mkdir(parents=True)
    windsurf.write_text("{not json", encoding="utf-8")
    antigravity = home / ".gemini" / "config" / "mcp_config.json"
    antigravity.parent.mkdir(parents=True)
    antigravity.write_text(json.dumps({"mcpServers": {"agent-system": {}}}), encoding="utf-8")

    mc = _checks(doctor.run())["mcp-clients"]
    assert mc == {"name": "mcp-clients", "ok": True, "detail": "claude-desktop, antigravity", "required": False}


def test_doctor_mcp_clients_none_when_no_config(isolated_env: Path) -> None:
    mc = _checks(doctor.run())["mcp-clients"]
    assert mc["ok"] is False
    assert mc["detail"] == "none registered (agent-system install)"
    assert mc["required"] is False


def test_doctor_registered_key_must_be_exact(isolated_env: Path) -> None:
    home = Path(os.environ["HOME"])
    cfg = home / ".cursor" / "mcp.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({"mcpServers": {"agent-system-x": {}}}), encoding="utf-8")
    assert _checks(doctor.run())["mcp-clients"]["ok"] is False
    cfg.write_text(json.dumps({"mcpServers": ["agent-system"]}), encoding="utf-8")
    assert _checks(doctor.run())["mcp-clients"]["ok"] is True


def test_doctor_priors_smoke_detects_non_neutral_prior(isolated_env: Path) -> None:
    store = SQLiteStore()
    EpisodicMemory(store).record_recipe("doctor_smoke", "a recipe for the smoke action")
    pr = _checks(doctor.run())["priors-smoke"]
    assert pr == {
        "name": "priors-smoke",
        "ok": True,
        "detail": "MemoryPriorEstimator.estimate() ran clean (non-neutral prior observed)",
        "required": True,
    }


def test_doctor_flow_task_found_and_missing(isolated_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = tmp_path / "flow-task"
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o755)
    monkeypatch.setenv("FLOW_TASK_BIN", str(fake))
    assert _checks(doctor.run())["flow-task"] == {"name": "flow-task", "ok": True, "detail": str(fake), "required": False}

    monkeypatch.setenv("FLOW_TASK_BIN", str(tmp_path / "absent"))
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert _checks(doctor.run())["flow-task"] == {
        "name": "flow-task",
        "ok": False,
        "detail": "not found: agent -> task engine bridge disabled",
        "required": False,
    }


def test_doctor_overall_ok_ignores_optional_failures(isolated_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_SYSTEM_NO_EMBED", "1")
    rep = doctor.run()
    required = {c["name"] for c in rep["checks"] if c["required"]}
    optional = {c["name"] for c in rep["checks"] if not c["required"]}
    assert required == {"python", "version", "memory-db", "schema-v2", "priors-smoke"}
    assert optional == {"embeddings", "mcp-clients", "llm-patcher", "flow-task"}
    failed_optional = {c["name"] for c in rep["checks"] if not c["required"] and not c["ok"]}
    assert {"embeddings", "mcp-clients"} <= failed_optional  # no backend, no client config
    assert all(c["ok"] for c in rep["checks"] if c["name"] in required)
    assert rep["ok"] is True


def test_doctor_render_exact_lines() -> None:
    report: doctor.DoctorReport = {
        "ok": False,
        "checks": [
            {"name": "python", "ok": True, "detail": "3.14.10", "required": True},
            {"name": "memory-db", "ok": False, "detail": "broken", "required": True},
            {"name": "embeddings", "ok": False, "detail": "BM25 only", "required": False},
        ],
    }
    assert doctor.render(report) == ("OK   python       3.14.10\nFAIL  memory-db    broken\nwarn  embeddings   BM25 only\n")


# ══════════════════════════════════════════════════════════════════════════
# scratchpad
# ══════════════════════════════════════════════════════════════════════════


def test_scratchpad_default_session_roundtrip_and_default_argument() -> None:
    sp = WorkingScratchpad()
    assert sp.get("missing") is None
    assert sp.get("missing", default="d") == "d"
    sp.set("k", 1)
    assert sp.get("k") == 1
    assert sp.get("k", session_id="default") == 1
    assert sp.get("k", session_id="") == 1  # empty id falls back to the default session
    assert sp.export_dict() == {"k": 1}


def test_scratchpad_sessions_are_isolated() -> None:
    sp = WorkingScratchpad()
    sp.set("a", "one", session_id="s1")
    assert sp.get("a", session_id="s2") is None
    assert sp.has("a", session_id="s2") is False
    assert sp.has("a", session_id="s1") is True
    assert sp.has("a") is False
    assert sp.export_dict("s1") == {"a": "one"}
    assert sp.export_dict("s2") == {}


def test_scratchpad_has_and_delete_return_values() -> None:
    sp = WorkingScratchpad()
    sp.set("x", None)
    assert sp.has("x") is True  # stored None still counts as present
    assert sp.get("x", default="fallback") is None
    assert sp.delete("x") is True
    assert sp.has("x") is False
    assert sp.delete("x") is False
    assert sp.delete("never", session_id="other") is False


def test_scratchpad_delete_only_touches_its_session() -> None:
    sp = WorkingScratchpad()
    sp.set("k", "d")
    sp.set("k", "s", session_id="s1")
    assert sp.delete("k", session_id="s1") is True
    assert sp.get("k") == "d"
    assert sp.get("k", session_id="s1") is None


def test_scratchpad_clear_scopes_to_one_session() -> None:
    sp = WorkingScratchpad()
    sp.set("d", 1)
    sp.set("a", 2, session_id="s1")
    sp.set("b", 3, session_id="s2")
    sp.clear("s1")
    assert sp.export_dict("s1") == {}
    assert sp.export_dict("s2") == {"b": 3}
    assert sp.export_dict() == {"d": 1}
    sp.clear()
    assert sp.export_dict() == {}
    assert sp.export_dict("s2") == {"b": 3}
    sp.clear("never-created")  # no-op, must not raise
    assert sp.export_dict("never-created") == {}


def test_scratchpad_export_is_a_copy() -> None:
    sp = WorkingScratchpad()
    sp.set("k", "v")
    snap = sp.export_dict()
    snap["k"] = "mutated"
    snap["extra"] = 1
    assert sp.export_dict() == {"k": "v"}


def test_scratchpad_session_context_yields_live_bucket() -> None:
    sp = WorkingScratchpad()
    with sp.session("s1") as bucket:
        assert bucket == {}
        bucket["live"] = 42
    assert sp.get("live", session_id="s1") == 42
    with pytest.raises(RuntimeError, match="boom"):
        with sp.session("s1"):
            raise RuntimeError("boom")
    # the session lock must be released even when the body raises
    assert sp.set("after", 1, session_id="s1") is None
    assert sp.get("after", session_id="s1") == 1


def test_scratchpad_string_budget_boundary() -> None:
    sp = WorkingScratchpad()
    exact = "x" * BUDGET
    sp.set("exact", exact)
    assert sp.get("exact") == exact
    assert len(sp.get("exact").encode("utf-8")) == BUDGET

    over = "x" * (BUDGET + 1)
    sp.set("over", over)
    got = sp.get("over")
    assert got.endswith(MARK)
    assert len(got.encode("utf-8")) <= BUDGET
    assert got.startswith("x" * 100)


def test_scratchpad_multibyte_string_budget_is_bytes_not_chars() -> None:
    sp = WorkingScratchpad()
    chars = "é" * (BUDGET // 2)  # exactly BUDGET bytes, half the char count
    sp.set("m", chars)
    assert sp.get("m") == chars
    sp.set("m2", chars + "é")  # one more char -> over budget in bytes
    got = sp.get("m2")
    assert got.endswith(MARK)
    assert len(got.encode("utf-8")) <= BUDGET


def test_scratchpad_bytes_budget_and_utf8_cut() -> None:
    sp = WorkingScratchpad()
    sp.set("exact", b"b" * BUDGET)
    assert sp.get("exact") == b"b" * BUDGET

    sp.set("over", b"b" * (BUDGET + 1))
    assert sp.get("over") == "b" * BUDGET + "… [TRUNCATED]"

    # cut lands inside a 2-byte char: the dangling byte is dropped, not raised
    sp.set("split", ("a" + "é" * BUDGET).encode("utf-8"))
    assert sp.get("split") == "a" + "é" * ((BUDGET - 1) // 2) + "… [TRUNCATED]"


def test_scratchpad_dict_and_list_budget() -> None:
    sp = WorkingScratchpad()
    small = {"k": "v"}
    sp.set("small", small)
    assert sp.get("small") is small  # under budget: stored as the same object

    lst = [1, 2, 3]
    sp.set("lst", lst)
    assert sp.get("lst") is lst

    big = {"blob": "y" * (BUDGET * 2)}
    sp.set("big", big)
    got = sp.get("big")
    assert isinstance(got, str)
    assert len(got.encode("utf-8")) <= BUDGET
    assert got != json.dumps(big)

    big_list = ["z" * 100] * 400
    sp.set("biglist", big_list)
    got_list = sp.get("biglist")
    assert isinstance(got_list, str) and len(got_list.encode("utf-8")) <= BUDGET


def test_scratchpad_non_serialisable_structures_use_repr_path() -> None:
    sp = WorkingScratchpad()
    small = {"o": object()}
    sp.set("small", small)
    assert sp.get("small") is small  # repr is small, so the value is kept as-is

    big = {"o": object(), "pad": "p" * (BUDGET * 2)}
    sp.set("big", big)
    got = sp.get("big")
    assert isinstance(got, str)
    assert len(got.encode("utf-8")) <= BUDGET


def test_scratchpad_scalars_and_none_pass_through_unchanged() -> None:
    sp = WorkingScratchpad()
    obj = object()
    for key, val in [("i", 7), ("f", 2.5), ("b", True), ("n", None), ("o", obj)]:
        sp.set(key, val)
        assert sp.get(key) is val


def test_scratchpad_small_bytes_and_ints_are_stored_unchanged() -> None:
    sp = WorkingScratchpad()
    sp.set("b", b"ok")
    sp.set("i", 3)
    assert sp.get("b") == b"ok"
    assert sp.get("i") == 3


def test_scratchpad_concurrent_sets_keep_every_key() -> None:
    sp = WorkingScratchpad()
    errors: list[BaseException] = []

    def worker(n: int) -> None:
        try:
            for i in range(200):
                sp.set(f"{n}-{i}", i, session_id=f"s{n % 2}")
        except BaseException as e:  # pragma: no cover - failure path
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert len(sp.export_dict("s0")) == 400
    assert len(sp.export_dict("s1")) == 400


# ══════════════════════════════════════════════════════════════════════════
# embedder
# ══════════════════════════════════════════════════════════════════════════


@pytest.fixture
def fresh_embedder(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(embedder, "_model", None)
    monkeypatch.setattr(embedder, "_unavailable", False)
    monkeypatch.delenv("AGENT_SYSTEM_NO_EMBED", raising=False)
    return monkeypatch


class _Vec:
    def __init__(self, values: list[float]) -> None:
        self._values = values

    def tolist(self) -> list[float]:
        return list(self._values)


class _FakeTextEmbedding:
    """Stands in for the optional fastembed backend (no model download)."""

    instances: list[_FakeTextEmbedding] = []
    fail_ctor = False

    def __init__(self, model: str) -> None:
        if _FakeTextEmbedding.fail_ctor:
            raise RuntimeError("model load failed")
        self.model = model
        self.calls: list[list[str]] = []
        _FakeTextEmbedding.instances.append(self)

    def embed(self, texts: list[str]) -> list[_Vec]:
        self.calls.append(list(texts))
        return [_Vec([float(len(t)), 0.5]) for t in texts]


@pytest.fixture
def fake_fastembed(monkeypatch: pytest.MonkeyPatch) -> Any:
    import types

    _FakeTextEmbedding.instances = []
    _FakeTextEmbedding.fail_ctor = False
    mod = types.ModuleType("fastembed")
    setattr(mod, "TextEmbedding", _FakeTextEmbedding)
    monkeypatch.setitem(sys.modules, "fastembed", mod)
    return mod


def test_embed_disabled_by_env_returns_none_without_loading(fresh_embedder: Any, fake_fastembed: Any) -> None:
    fresh_embedder.setenv("AGENT_SYSTEM_NO_EMBED", "1")
    assert embedder.embed(["a"]) is None
    assert _FakeTextEmbedding.instances == []
    assert embedder._model is None and embedder._unavailable is False


def test_embed_env_other_than_one_does_not_disable(fresh_embedder: Any, fake_fastembed: Any) -> None:
    fresh_embedder.setenv("AGENT_SYSTEM_NO_EMBED", "0")
    assert embedder.embed(["abc"]) == [[3.0, 0.5]]


def test_embed_missing_backend_falls_back_and_sticks(fresh_embedder: Any) -> None:
    fresh_embedder.setitem(sys.modules, "fastembed", None)  # import raises ImportError: the real fallback path
    assert embedder.embed(["a"]) is None
    assert embedder._unavailable is True
    assert embedder._model is None


def test_embed_unavailable_flag_is_sticky_even_after_backend_appears(fresh_embedder: Any, fake_fastembed: Any) -> None:
    embedder._unavailable = True
    assert embedder.embed(["a"]) is None
    assert _FakeTextEmbedding.instances == []


def test_embed_constructor_failure_returns_none_and_marks_unavailable(fresh_embedder: Any, fake_fastembed: Any) -> None:
    _FakeTextEmbedding.fail_ctor = True
    assert embedder.embed(["a"]) is None
    assert embedder._unavailable is True


def test_embed_loads_model_once_and_applies_query_prefix(fresh_embedder: Any, fake_fastembed: Any) -> None:
    out_doc = embedder.embed(["alpha", 7])
    assert out_doc == [[5.0, 0.5], [1.0, 0.5]]
    out_q = embedder.embed(["beta"], query=True)
    assert out_q == [[float(len(embedder.QUERY_PREFIX + "beta")), 0.5]]
    assert len(_FakeTextEmbedding.instances) == 1
    inst = _FakeTextEmbedding.instances[0]
    assert inst.model == embedder.MODEL == "snowflake/snowflake-arctic-embed-xs"
    assert inst.calls == [["alpha", "7"], [embedder.QUERY_PREFIX + "beta"]]


def test_embed_query_prefix_constant_is_pinned() -> None:
    assert embedder.QUERY_PREFIX == "Represent this sentence for searching relevant passages: "


def test_pack_is_little_endian_float32() -> None:
    assert embedder.pack([1.0, -2.5]) == b"\x00\x00\x80\x3f\x00\x00\x20\xc0"
    assert embedder.pack([]) == b""
    assert len(embedder.pack([0.0] * 384)) == 384 * 4


def test_unpack_inverts_pack_and_rejects_partial_blobs() -> None:
    assert embedder.unpack(embedder.pack([1.0, -2.5])) == [1.0, -2.5]
    assert embedder.unpack(embedder.pack([0.1])) == [struct.unpack("<f", struct.pack("<f", 0.1))[0]]
    assert embedder.unpack(b"") == []
    # a blob whose length is not a multiple of 4 is rejected by struct (current behaviour, not a contract)
    with pytest.raises(struct.error, match="requires a buffer of 4 bytes"):
        embedder.unpack(b"\x00\x00\x80\x3f\xff")
    with pytest.raises(struct.error):
        embedder.unpack(b"\x00\x00")


def test_cosine_exact_cases_numpy_path() -> None:
    assert embedder.cosine([1.0, 0.0], [0.0, 1.0]) == 0.0
    assert embedder.cosine([1.0, 0.0], [-1.0, 0.0]) == pytest.approx(-1.0, abs=1e-6)
    assert embedder.cosine([3.0, 4.0], [3.0, 4.0]) == pytest.approx(1.0, abs=1e-6)
    assert embedder.cosine([2.0, 0.0], [5.0, 0.0]) == pytest.approx(1.0, abs=1e-6)  # unnormalised input
    assert embedder.cosine([0.0, 0.0], [1.0, 1.0]) == 0.0
    assert embedder.cosine([1.0, 1.0], [0.0, 0.0]) == 0.0


def test_cosine_pure_python_path_matches_numpy(monkeypatch: pytest.MonkeyPatch) -> None:
    cases = [([1.0, 2.0, 3.0], [4.0, 5.0, 6.0]), ([3.0, 4.0], [4.0, 3.0]), ([2.0, 0.0], [5.0, 0.0]), ([1.0, 0.0], [0.0, 1.0])]
    with_np = [embedder.cosine(a, b) for a, b in cases]
    monkeypatch.setattr(embedder, "_np", None)
    pure = [embedder.cosine(a, b) for a, b in cases]
    for x, y in zip(with_np, pure, strict=True):
        assert x == pytest.approx(y, abs=1e-6)
    assert pure[1] == pytest.approx(24 / 25, abs=1e-12)
    assert pure[2] == pytest.approx(1.0, abs=1e-12)
    assert embedder.cosine([0.0], [0.0]) == 0.0
    assert embedder.cosine([0.0, 0.0], [1.0, 2.0]) == 0.0


def test_cosine_ragged_inputs_fall_back_without_raising() -> None:
    # numpy rejects mismatched shapes; the pure-Python fallback zips the dot product (1.0)
    # but takes each norm over its full vector: 1 / sqrt(1 + 25). Current behaviour, not a contract.
    assert embedder.cosine([1.0, 0.0], [1.0, 0.0, 5.0]) == pytest.approx(1 / 26**0.5, abs=1e-12)


# ══════════════════════════════════════════════════════════════════════════
# mcp.handlers.base
# ══════════════════════════════════════════════════════════════════════════


def test_handler_base_resolves_root_and_keeps_session_manager(isolated_env: Path, tmp_path: Path) -> None:
    rel = tmp_path / "a" / ".." / "b"
    h = HandlerBase(root_path=str(rel), session_manager=None)
    assert h.root_path == (tmp_path / "b").resolve()
    assert isinstance(h.root_path, Path)
    assert h.session_manager is None
    manager = SessionManager(store=SQLiteStore())
    h2 = HandlerBase(root_path=tmp_path, session_manager=manager)
    assert h2.session_manager is manager


def test_handler_base_store_is_lazy_and_cached(isolated_env: Path) -> None:
    h = HandlerBase(root_path=isolated_env)
    assert h._store is None
    first = h.store
    assert isinstance(first, SQLiteStore)
    assert h._store is first
    assert h.store is first
    assert Path(first.db_path) == isolated_env / "agent_system.db"


def test_handler_base_telemetry_default_and_explicit(isolated_env: Path) -> None:
    assert HandlerBase(root_path=isolated_env)._telemetry is get_default_telemetry()
    tel = RuntimeTelemetryCollector()
    assert HandlerBase(root_path=isolated_env, telemetry=tel)._telemetry is tel


def test_memory_item_payload_exact_keys_and_values() -> None:
    item = MemoryItem(
        item_id="it-1",
        content="body",
        category="core_knowledge",
        score=0.25,
        source_task_id="T-1",
        source_issue_key="KEY-9",
        reinforcement_count=3,
    )
    assert HandlerBase._memory_item_payload(item) == {
        "item_id": "it-1",
        "score": 0.25,
        "category": "core_knowledge",
        "content": "body",
        "source_task_id": "T-1",
        "source_issue_key": "KEY-9",
        "reinforcement_count": 3,
    }


# ══════════════════════════════════════════════════════════════════════════
# mcp.handlers.memory (through MCPServer.handle_message)
# ══════════════════════════════════════════════════════════════════════════


@pytest.fixture
def server(isolated_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MCPServer:
    monkeypatch.setattr(embedder, "embed", lambda t, query=False: None)
    root = tmp_path / "project"
    root.mkdir()
    return MCPServer(root_path=root, stdin=io.StringIO(), stdout=io.StringIO(), stderr=io.StringIO())


def _call(srv: MCPServer, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    reply = srv.handle_message(
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}})
    )
    assert reply is not None
    body = json.loads(reply)
    assert "error" not in body, body
    return body["result"]


def _text(srv: MCPServer, name: str, arguments: dict[str, Any]) -> str:
    result = _call(srv, name, arguments)
    assert result["isError"] is False
    return str(result["content"][0]["text"])


def _search(srv: MCPServer, **args: Any) -> list[dict[str, Any]]:
    return json.loads(_text(srv, "agent_memory_search", args))


def test_index_returns_exact_status_strings(server: MCPServer) -> None:
    assert _text(server, "agent_memory_index", {"text": "gamma unique"}) == "indexed 1"
    assert _text(server, "agent_memory_index", {"text": ""}) == "error: empty text"
    assert _text(server, "agent_memory_index", {}) == "error: empty text"
    assert _text(server, "agent_memory_index", {"text": "   "}) == "indexed 1"  # whitespace is non-empty
    assert _text(server, "agent_memory_index", {"text": 12345}) == "indexed 1"  # coerced to str


def test_index_defaults_task_id_and_drops_empty_issue_key(server: MCPServer) -> None:
    _text(server, "agent_memory_index", {"text": "delta fact one"})
    _text(server, "agent_memory_index", {"text": "delta fact two", "task_id": "T-7", "issue_key": ""})
    _text(server, "agent_memory_index", {"text": "delta fact three", "task_id": "T-8", "issue_key": "PX-3"})
    rows = {r["content"]: r for r in _search(server, query="delta", top_k=10)}
    assert rows["delta fact one"]["source_task_id"] == "bridge"
    assert rows["delta fact one"]["source_issue_key"] is None
    assert rows["delta fact two"]["source_task_id"] == "T-7"
    assert rows["delta fact two"]["source_issue_key"] is None
    assert rows["delta fact three"]["source_task_id"] == "T-8"
    assert rows["delta fact three"]["source_issue_key"] == "PX-3"


def test_index_truncates_text_to_4096_bytes(server: MCPServer) -> None:
    _text(server, "agent_memory_index", {"text": "omega " + "q" * 6000})
    rows = SemanticMemory(store=server.tools.store).search("omega", top_k=1, max_bytes=10**6)  # egress caps at 3072
    assert len(rows) == 1
    body = rows[0].content
    assert body.endswith("\n... [TRUNCATED]")
    assert len(body.encode("utf-8")) <= 4096 + len("\n... [TRUNCATED]")
    assert len(body.encode("utf-8")) > 4000


def test_search_top_k_clamps_between_one_and_ten(server: MCPServer) -> None:
    for i in range(12):
        _text(server, "agent_memory_index", {"text": f"sigma record {i}"})
    assert len(_search(server, query="sigma", top_k=0)) == 1
    assert len(_search(server, query="sigma", top_k=-4)) == 1
    assert len(_search(server, query="sigma", top_k=3)) == 3
    assert len(_search(server, query="sigma", top_k="2")) == 2
    assert len(_search(server, query="sigma", top_k=50)) == 10
    assert len(_search(server, query="sigma")) == 5  # default top_k


def test_search_category_filter_is_exact(server: MCPServer) -> None:
    _text(server, "agent_memory_index", {"text": "theta filter entry"})
    assert len(_search(server, query="theta", category="core_knowledge")) == 1
    assert _search(server, query="theta", category="nosuch") == []


def test_search_payload_shape_is_exact(server: MCPServer) -> None:
    _text(server, "agent_memory_index", {"text": "kappa shape", "task_id": "T-S", "issue_key": "K-S"})
    (row,) = _search(server, query="kappa")
    assert set(row) == {"item_id", "score", "category", "content", "source_task_id", "source_issue_key", "reinforcement_count"}
    assert row["category"] == "core_knowledge"
    assert row["content"] == "kappa shape"
    assert row["source_task_id"] == "T-S"
    assert row["source_issue_key"] == "K-S"
    assert row["reinforcement_count"] == 1
    assert row["item_id"].startswith("ins-") and len(row["item_id"]) == len("ins-") + 12


def test_search_expanded_detail_attaches_recipe_parent(server: MCPServer) -> None:
    _text(server, "agent_memory_index", {"text": "lambda parent item", "issue_key": "PX-LP"})
    _text(server, "agent_memory_recipe_record", {"key": "PX-LP", "recipe": "RECIPE-BODY"})
    plain = _search(server, query="lambda")[0]["content"]
    assert plain == "lambda parent item"
    expanded = _search(server, query="lambda", detail_level="expanded")[0]["content"]
    assert expanded == "lambda parent item\n\n[RECOVERY RECIPE PX-LP]\nRECIPE-BODY"
    via_flag = _search(server, query="lambda", expand_parents=True)[0]["content"]
    assert via_flag == expanded
    assert _search(server, query="lambda", detail_level="summary")[0]["content"] == plain


def test_search_low_rank_items_are_clamped_to_insight_size(server: MCPServer) -> None:
    for i in range(6):
        _text(server, "agent_memory_index", {"text": f"mu clamp {i} " + "w" * 400})
    rows = _search(server, query="mu", top_k=10)
    assert len(rows) == 6
    # sandwich order: ranks 1, 3, 4, 5, 6, 2
    assert [len(r["content"]) for r in rows[2:5]] == [200, 200, 200]
    assert all(len(r["content"]) > 200 for r in [*rows[:2], rows[5]])


def test_recipe_record_and_get_exact_messages(server: MCPServer) -> None:
    assert _text(server, "agent_memory_recipe_record", {"key": "ERR-1", "recipe": "restart"}) == (
        "Successfully recorded recovery recipe for key 'ERR-1'."
    )
    assert _text(server, "agent_memory_recipe_get", {"key": "ERR-1"}) == "restart"
    assert _text(server, "agent_memory_recipe_get", {"key": "ERR-404"}) == "No recipe found for key 'ERR-404'."
    assert _text(server, "agent_memory_recipe_get", {}) == "No recipe found for key ''."


def test_recipe_record_overwrites_latest_body(server: MCPServer) -> None:
    _text(server, "agent_memory_recipe_record", {"key": "ERR-2", "recipe": "first"})
    _text(server, "agent_memory_recipe_record", {"key": "ERR-2", "recipe": "second"})
    assert _text(server, "agent_memory_recipe_get", {"key": "ERR-2"}) == "second"


def test_recipe_get_reads_the_same_store_the_episodic_layer_writes(server: MCPServer, isolated_env: Path) -> None:
    _text(server, "agent_memory_recipe_record", {"key": "ERR-3", "recipe": "via-mcp"})
    found = EpisodicMemory(SQLiteStore(), checkout=checkout_of(server.root_path)).lookup_recipe("ERR-3")
    assert found is not None and found["recipe"] == "via-mcp"


# ══════════════════════════════════════════════════════════════════════════
# second batch: killers for survivors of the first run (exact details)
# ══════════════════════════════════════════════════════════════════════════


def test_doctor_reinforced_semantic_memory_gives_non_neutral_prior(isolated_env: Path) -> None:
    SemanticMemory(store=SQLiteStore()).index_document(item_id="doc-smoke", content="doctor_smoke ran earlier", category="core_knowledge")
    assert _checks(doctor.run())["priors-smoke"]["detail"] == ("MemoryPriorEstimator.estimate() ran clean (non-neutral prior observed)")


def test_doctor_goal_context_is_empty_for_the_smoke_query(isolated_env: Path) -> None:
    # A memory that matches only the goal words must not change the smoke query (goal_context="").
    SemanticMemory(store=SQLiteStore()).index_document(item_id="doc-goal", content="XXXX None words only", category="core_knowledge")
    assert _checks(doctor.run())["priors-smoke"]["detail"] == ("MemoryPriorEstimator.estimate() ran clean (neutral prior on empty store)")


def test_doctor_fresh_store_priors_neutral_detail_exact(isolated_env: Path) -> None:
    assert _checks(doctor.run())["priors-smoke"] == {
        "name": "priors-smoke",
        "ok": True,
        "detail": "MemoryPriorEstimator.estimate() ran clean (neutral prior on empty store)",
        "required": True,
    }


def test_doctor_legacy_semantic_table_reports_missing_columns(isolated_env: Path) -> None:
    db = isolated_env / "agent_system.db"
    with sqlite3.connect(str(db)) as c:
        c.execute("CREATE TABLE semantic_memories (item_id TEXT)")
    sv2 = _checks(doctor.run())["schema-v2"]
    assert sv2 == {
        "name": "schema-v2",
        "ok": False,
        "detail": "semantic_memories missing schema-v2 columns: embedding",
        "required": True,
    }


def test_doctor_integrity_failure_is_reported(isolated_env: Path) -> None:
    db = isolated_env / "agent_system.db"
    SQLiteStore()
    c = sqlite3.connect(str(db))
    c.execute("CREATE TABLE zz(x TEXT)")
    c.execute("CREATE INDEX zzi ON zz(x)")
    for i in range(2000):
        c.execute("INSERT INTO zz VALUES(?)", (f"row{i:06d}",))
    c.commit()
    c.close()
    data = bytearray(db.read_bytes())
    for off in range(8192, len(data) - 64, 4096):
        data[off + 40 : off + 60] = b"\x7f" * 20
    db.write_bytes(bytes(data))
    checks = _checks(doctor.run())
    assert checks["memory-db"] == {
        "name": "memory-db",
        "ok": False,
        "detail": "DB integrity check failed (PRAGMA quick_check)",
        "required": True,
    }
    assert checks["schema-v2"]["detail"] == (
        "semantic_memories missing schema-v2 columns: embedding, reinforcement_count, source_issue_key, source_task_id"
    )


def test_doctor_registered_client_names_are_reported_exactly(isolated_env: Path) -> None:
    home = Path(os.environ["HOME"])
    for rel in (".cursor/mcp.json", ".codeium/windsurf/mcp_config.json"):
        cfg = home / rel
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(json.dumps({"mcpServers": {"agent-system": {}}}), encoding="utf-8")
    assert _checks(doctor.run())["mcp-clients"]["detail"] == "cursor, windsurf"


def test_scratchpad_dict_exactly_at_budget_stays_a_dict() -> None:
    sp = WorkingScratchpad()
    empty_json = len(json.dumps({"k": ""}, ensure_ascii=False).encode("utf-8"))
    value = {"k": "x" * (BUDGET - empty_json)}
    assert len(json.dumps(value, ensure_ascii=False).encode("utf-8")) == BUDGET
    sp.set("exact", value)
    assert sp.get("exact") is value


def test_scratchpad_budget_counts_utf8_bytes_not_ascii_escapes() -> None:
    sp = WorkingScratchpad()
    value = {"k": "é" * 6000}  # 12 KB of UTF-8, 36 KB if escaped as \u00e9
    assert len(json.dumps(value, ensure_ascii=False).encode("utf-8")) < BUDGET
    sp.set("accent", value)
    assert sp.get("accent") is value


def test_scratchpad_big_dict_is_json_truncated_at_scratchpad_budget() -> None:
    sp = WorkingScratchpad()
    big = {f"k{i}": "v" * 50 for i in range(400)}
    sp.set("big", big)
    got = sp.get("big")
    assert isinstance(got, str)
    assert got.startswith('{"k0": "vvvv')  # JSON preserved, not a Python repr
    size = len(got.encode("utf-8"))
    assert 3072 < size <= BUDGET  # not clamped to the default 3 KB budget


def test_scratchpad_big_string_is_truncated_at_scratchpad_budget() -> None:
    sp = WorkingScratchpad()
    sp.set("over", "x" * (BUDGET + 1))
    got = sp.get("over")
    assert got.endswith(MARK)
    assert len(got.encode("utf-8")) == BUDGET  # not clamped to the default 3 KB budget


def test_memory_search_without_query_matches_nothing(server: MCPServer) -> None:
    _text(server, "agent_memory_index", {"text": "None marker"})
    _text(server, "agent_memory_index", {"text": "XXXX marker"})
    assert _search(server) == []
    assert _search(server, query="") == []


def test_memory_index_caps_stored_text_at_4096_bytes(server: MCPServer) -> None:
    _text(server, "agent_memory_index", {"text": "zz " + "q" * 4094})  # exactly 4097 bytes
    (row,) = _search(server, query="zz", top_k=1)
    body = row["content"]
    assert body.endswith("\n... [TRUNCATED]")
    assert len(body.encode("utf-8")) <= 4096


def test_recipe_record_without_key_uses_empty_key(server: MCPServer) -> None:
    assert _text(server, "agent_memory_recipe_record", {"recipe": "R0"}) == ("Successfully recorded recovery recipe for key ''.")
    assert _text(server, "agent_memory_recipe_get", {}) == "R0"


def test_recipe_record_without_recipe_stores_empty_body(server: MCPServer) -> None:
    assert _text(server, "agent_memory_recipe_record", {"key": "K0"}) == "Successfully recorded recovery recipe for key 'K0'."
    assert _text(server, "agent_memory_recipe_get", {"key": "K0"}) == ""


def test_embedder_numpy_path_is_float32_exact() -> None:
    if embedder._np is None:
        pytest.skip("numpy not installed: the float32 numpy path is not exercised")
    assert embedder.cosine([1.0, 2.0, 3.0], [4.0, 5.0, 6.0]) == 0.9746317863464355


def test_handler_base_default_root_is_current_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert HandlerBase().root_path == tmp_path.resolve()


@pytest.mark.parametrize(
    "call",
    [
        lambda sp: sp.get("k", session_id="s1"),
        lambda sp: sp.has("k", session_id="s1"),
        lambda sp: sp.delete("k", session_id="s1"),
        lambda sp: sp.export_dict("s1"),
        lambda sp: sp.set("k", 1, session_id="s1"),
        lambda sp: sp.clear("s1"),
    ],
    ids=["get", "has", "delete", "export_dict", "set", "clear"],
)
def test_scratchpad_per_session_operations_wait_for_the_session_lock(call: Any) -> None:
    """A session() body holds that session's lock: other operations on it must block."""
    sp = WorkingScratchpad()
    sp.set("k", 0, session_id="s1")
    done = threading.Event()

    def worker() -> None:
        call(sp)
        done.set()

    with sp.session("s1"):
        t = threading.Thread(target=worker, daemon=True)
        t.start()
        assert not done.wait(0.3)  # blocked while the session is held
    assert done.wait(5)  # released once the session body exits
    t.join(5)


def test_scratchpad_first_session_use_holds_the_same_lock() -> None:
    """Holding session("x") on a fresh id must block a second thread's set() on "x".

    The first use of a session creates its lock and bucket together. If the lock
    object were replaced at that point, a later set() would take a different lock
    and run while the session body still holds the first one.
    """
    sp = WorkingScratchpad()
    done = threading.Event()

    def writer() -> None:
        sp.set("k", 1, session_id="x")
        done.set()

    with sp.session("x"):  # fresh id: no prior set() call
        t = threading.Thread(target=writer, daemon=True)
        t.start()
        assert not done.wait(0.3)  # blocked by the held session lock
    assert done.wait(5)
    t.join(5)
    assert sp.get("k", session_id="x") == 1

    # after the first write, the same session must still serialise against a holder
    done.clear()
    with sp.session("x"):
        t2 = threading.Thread(target=lambda: (sp.set("k", 2, session_id="x"), done.set()), daemon=True)
        t2.start()
        assert not done.wait(0.3)
    assert done.wait(5)
    t2.join(5)
    assert sp.get("k", session_id="x") == 2
