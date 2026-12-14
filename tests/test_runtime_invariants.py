"""Session WARN and budget events in the MCP dispatcher (runtime-truth Slice 3).

Flag off: no events, WARN text unchanged, `_report_budget` never called.
Flag on: session_accounting_failed and budget_violation events; responses unchanged.
"""

from __future__ import annotations

import io
import json
from typing import Any

import pytest

from agent_system.core import events
from agent_system.core.truncator import ContextBudget
from agent_system.mcp.server import MCPServer
from agent_system.mcp.tools import CognitiveToolsDispatcher

WARN_LINE = "[agent_system] WARN: session token accounting failed: database is locked\n"


class _LockedSessions:
    """Session manager whose token accounting always fails (stands in for a locked SQLite)."""

    def __init__(self, exc: BaseException | None = None) -> None:
        self.exc = exc if exc is not None else RuntimeError("database is locked")

    def record_token_usage(self, *args: Any, **kwargs: Any) -> None:
        raise self.exc


def _dispatcher(tmp_path, session_manager=None) -> CognitiveToolsDispatcher:
    return CognitiveToolsDispatcher(root_path=tmp_path, session_manager=session_manager)


def _stub_tool(dispatcher: CognitiveToolsDispatcher, output: Any) -> None:
    # Instance attribute shadows the `_tool_agent_critic` method; dispatch looks it up by name.
    dispatcher._tool_agent_critic = lambda args: output


def _events(capsys) -> list[dict]:
    # Event lines are JSON objects; the WARN line is plain text and is skipped.
    return [json.loads(line) for line in capsys.readouterr().err.splitlines() if line.startswith("{")]


@pytest.fixture
def flag_on(monkeypatch):
    monkeypatch.setenv(events.ENV_FLAG, "1")


@pytest.fixture
def flag_off(monkeypatch):
    monkeypatch.delenv(events.ENV_FLAG, raising=False)


def test_flag_off_session_failure_prints_warn_only(tmp_path, flag_off, capsys):
    d = _dispatcher(tmp_path, _LockedSessions())
    _stub_tool(d, {"ok": True})
    out = d.dispatch("agent_critic", {"session_id": "s1"})
    captured = capsys.readouterr()
    assert captured.err == WARN_LINE
    assert captured.out == ""
    assert json.loads(out) == {"ok": True}


def test_flag_on_session_failure_emits_event_and_keeps_warn(tmp_path, flag_on, capsys):
    d = _dispatcher(tmp_path, _LockedSessions())
    _stub_tool(d, {"ok": True})
    out = d.dispatch("agent_critic", {"session_id": "s1"})
    captured = capsys.readouterr()
    lines = captured.err.splitlines()
    assert lines[0] == WARN_LINE.rstrip("\n")
    evs = [json.loads(line) for line in lines[1:]]
    assert len(evs) == 1
    assert evs[0] == {
        "kind": "session_accounting_failed",
        "correlation_id": None,  # direct dispatch, outside a request
        "message": "agent_critic",
        "error": "database is locked",
        "error_type": "RuntimeError",
    }
    assert captured.out == ""
    assert json.loads(out) == {"ok": True}


def test_flag_on_session_event_inside_request_has_correlation_id(tmp_path, flag_on, monkeypatch, capsys):
    server = MCPServer(stdin=io.StringIO(), stdout=io.StringIO(), stderr=io.StringIO())
    server.tools.session_manager = _LockedSessions()
    seen: list[str | None] = []
    server.tools._tool_agent_critic = lambda args: (seen.append(events._correlation.get()), {"ok": 1})[1]
    req = {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "agent_critic", "arguments": {"session_id": "s1"}}}
    resp = json.loads(server.handle_message(json.dumps(req)))
    assert resp["result"]["isError"] is False
    evs = [e for e in _events(capsys) if e["kind"] == "session_accounting_failed"]
    assert len(evs) == 1
    assert seen[0] is not None and evs[0]["correlation_id"] == seen[0]
    assert events._correlation.get() is None


def test_session_event_fields_are_capped_at_256(tmp_path, flag_on, capsys):
    long_cls = type("E" * 300, (RuntimeError,), {})
    d = _dispatcher(tmp_path, _LockedSessions(long_cls("x" * 1000)))
    _stub_tool(d, {"ok": True})
    d.dispatch("agent_critic", {"session_id": "s1"})
    ev = [e for e in _events(capsys) if e["kind"] == "session_accounting_failed"][0]
    assert len(ev["error"]) == 256
    assert len(ev["error_type"]) == 256
    assert ev["error"] == "x" * 256


def test_flag_off_never_calls_report_budget(tmp_path, flag_off, monkeypatch):
    calls: list[int] = []
    monkeypatch.setattr(CognitiveToolsDispatcher, "_report_budget", lambda self, *a: calls.append(1))
    d = _dispatcher(tmp_path)
    _stub_tool(d, "x" * (ContextBudget.MCP_DEFAULT_BYTES + 10))
    d.dispatch("agent_critic", {})
    assert calls == []


def test_flag_on_oversize_emits_one_budget_violation_and_same_response(tmp_path, monkeypatch, capsys):
    raw = {"blob": "x" * (ContextBudget.MCP_DEFAULT_BYTES * 2)}
    d = _dispatcher(tmp_path)
    _stub_tool(d, raw)
    monkeypatch.delenv(events.ENV_FLAG, raising=False)
    off = d.dispatch("agent_critic", {})
    capsys.readouterr()
    monkeypatch.setenv(events.ENV_FLAG, "1")
    on = d.dispatch("agent_critic", {})
    evs = _events(capsys)
    assert on == off
    assert len(evs) == 1
    assert evs[0]["kind"] == "budget_violation"
    assert evs[0]["correlation_id"] is None
    assert evs[0]["message"] == "output over budget"
    assert evs[0]["tool"] == "agent_critic"
    assert evs[0]["budget"] == ContextBudget.MCP_DEFAULT_BYTES
    assert evs[0]["raw_bytes"] == len(json.dumps(raw, ensure_ascii=False).encode("utf-8"))


@pytest.mark.parametrize(("extra", "expect_event"), [(0, False), (1, True)])
def test_budget_event_fires_exactly_when_guard_triggers(tmp_path, flag_on, capsys, extra, expect_event):
    text = "y" * (ContextBudget.MCP_DEFAULT_BYTES + extra)
    d = _dispatcher(tmp_path)
    _stub_tool(d, text)
    out = d.dispatch("agent_critic", {})
    fired = [e for e in _events(capsys) if e["kind"] == "budget_violation"]
    assert bool(fired) is expect_event
    assert (out != text) is expect_event  # shaping truncates exactly when the event fires


def test_report_budget_survives_serializer_fault(tmp_path, monkeypatch, capsys):
    raw = {"blob": "x" * (ContextBudget.MCP_DEFAULT_BYTES * 2)}
    d = _dispatcher(tmp_path)
    _stub_tool(d, raw)
    monkeypatch.delenv(events.ENV_FLAG, raising=False)
    off = d.dispatch("agent_critic", {})

    real_dumps = json.dumps
    state = {"first": True}

    def one_shot_fault(*args: Any, **kwargs: Any) -> str:
        # The budget measure runs before shaping, so the first dumps call is _report_budget's.
        if state["first"]:
            state["first"] = False
            raise RuntimeError("serializer broke once")
        return real_dumps(*args, **kwargs)

    monkeypatch.setattr(json, "dumps", one_shot_fault)
    monkeypatch.setenv(events.ENV_FLAG, "1")
    capsys.readouterr()
    on = d.dispatch("agent_critic", {})
    assert on == off
    assert [e for e in _events(capsys) if e["kind"] == "budget_violation"] == []
