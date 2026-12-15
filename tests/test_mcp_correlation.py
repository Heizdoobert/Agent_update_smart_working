"""Per-request correlation and tool_error events in the MCP server (runtime-truth Slice 2)."""

from __future__ import annotations

import io
import json

import pytest

from agent_system.core import events
from agent_system.mcp.server import MCPServer


def _server() -> MCPServer:
    return MCPServer(stdin=io.StringIO(), stdout=io.StringIO(), stderr=io.StringIO())


def _call(server: MCPServer, req_id: int, name: str = "agent_critic") -> dict:
    req = {"jsonrpc": "2.0", "id": req_id, "method": "tools/call", "params": {"name": name, "arguments": {}}}
    return json.loads(server.handle_message(json.dumps(req)))


def _events(capsys) -> list[dict]:
    return [json.loads(line) for line in capsys.readouterr().err.splitlines() if line.strip()]


@pytest.fixture
def flag_on(monkeypatch):
    monkeypatch.setenv(events.ENV_FLAG, "1")


@pytest.fixture
def flag_off(monkeypatch):
    monkeypatch.delenv(events.ENV_FLAG, raising=False)


def test_flag_on_handler_error_emits_one_event_with_request_correlation_id(flag_on, monkeypatch, capsys):
    server = _server()
    seen: list[str | None] = []

    def boom(name, arguments):
        seen.append(events._correlation.get())
        raise RuntimeError("kaboom")

    monkeypatch.setattr(server.tools, "dispatch", boom)
    resp = _call(server, 7)
    assert resp["result"]["isError"] is True
    assert resp["result"]["content"][0]["text"] == "Error executing tool 'agent_critic': kaboom"
    evs = _events(capsys)
    assert len(evs) == 1
    assert evs[0]["kind"] == "tool_error"
    assert evs[0]["message"] == "agent_critic"
    assert evs[0]["error"] == "kaboom"
    assert evs[0]["error_type"] == "RuntimeError"
    assert seen[0] is not None and evs[0]["correlation_id"] == seen[0]


def test_correlation_ids_differ_per_request_and_reset_after(flag_on, monkeypatch, capsys):
    server = _server()
    seen: list[str | None] = []

    def record_then_fail(name, arguments):
        seen.append(events._correlation.get())
        raise RuntimeError("x")

    monkeypatch.setattr(server.tools, "dispatch", record_then_fail)
    _call(server, 1)
    _call(server, 2)
    capsys.readouterr()
    assert seen[0] is not None and seen[1] is not None
    assert seen[0] != seen[1]
    assert events._correlation.get() is None


def test_correlation_is_none_after_successful_request(flag_on, monkeypatch, capsys):
    server = _server()
    monkeypatch.setattr(server.tools, "dispatch", lambda name, arguments: "ok")
    resp = _call(server, 3)
    assert resp["result"]["isError"] is False
    assert events._correlation.get() is None
    assert _events(capsys) == []


def test_flag_off_writes_nothing_and_keeps_error_response(flag_off, monkeypatch, capsys):
    server = _server()

    def boom(name, arguments):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(server.tools, "dispatch", boom)
    resp = _call(server, 4)
    assert resp["result"] == {
        "content": [{"type": "text", "text": "Error executing tool 'agent_critic': kaboom"}],
        "isError": True,
    }
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out == ""
    assert events._correlation.get() is None


def test_raising_str_still_gets_error_response_and_one_event(flag_on, monkeypatch, capsys):
    class Unprintable(Exception):
        def __str__(self) -> str:
            raise ValueError("no str")

    server = _server()

    def boom(name, arguments):
        raise Unprintable("x")

    monkeypatch.setattr(server.tools, "dispatch", boom)
    resp = _call(server, 5)
    assert resp == {
        "jsonrpc": "2.0",
        "id": 5,
        "result": {
            "content": [{"type": "text", "text": "Error executing tool 'agent_critic': <unformattable: Unprintable>"}],
            "isError": True,
        },
    }
    evs = _events(capsys)
    assert len(evs) == 1
    assert evs[0]["error"] == "<unformattable: Unprintable>"
    assert evs[0]["error_type"] == "Unprintable"


def test_raising_str_with_flag_off_escapes_like_baseline(flag_off, monkeypatch, capsys):
    # Baseline (45a05ef): the handler's raising __str__ escapes handle_message; no response, no event.
    class Unprintable(Exception):
        def __str__(self) -> str:
            raise ValueError("no str")

    server = _server()

    def boom(name, arguments):
        raise Unprintable("x")

    monkeypatch.setattr(server.tools, "dispatch", boom)
    req = {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "agent_critic", "arguments": {}}}
    with pytest.raises(ValueError, match="no str"):
        server.handle_message(json.dumps(req))
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out == ""
    assert events._correlation.get() is None


def test_non_str_dunder_str_with_flag_off_escapes_like_baseline(flag_off, monkeypatch):
    class IntStr(Exception):
        def __str__(self):
            return 5

    server = _server()

    def boom(name, arguments):
        raise IntStr("x")

    monkeypatch.setattr(server.tools, "dispatch", boom)
    req = {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "agent_critic", "arguments": {}}}
    with pytest.raises(TypeError, match="non-string"):
        server.handle_message(json.dumps(req))


def test_flag_on_reraise_chains_original_exception(flag_on, monkeypatch, capsys):
    original = RuntimeError("chained")

    server = _server()

    def boom(name, arguments):
        raise original

    monkeypatch.setattr(server.tools, "dispatch", boom)
    with pytest.raises(RuntimeError, match="chained") as info:
        server._dispatch_with_correlation("agent_critic", {})
    assert info.value.__cause__ is original
    assert _events(capsys)[0]["error_type"] == "RuntimeError"


def test_error_type_is_capped_in_event_only(flag_on, monkeypatch, capsys):
    long_cls = type("E" * 5000, (RuntimeError,), {})
    server = _server()

    def boom(name, arguments):
        raise long_cls("m")

    monkeypatch.setattr(server.tools, "dispatch", boom)
    resp = _call(server, 11)
    assert resp["result"]["isError"] is True
    evs = _events(capsys)
    assert len(evs) == 1
    assert evs[0]["error_type"] == "E" * 256


def test_long_fields_are_capped_in_event_only(flag_on, monkeypatch, capsys):
    server = _server()
    long_text = "e" * 1000

    def boom(name, arguments):
        raise RuntimeError(long_text)

    monkeypatch.setattr(server.tools, "dispatch", boom)
    resp = _call(server, 8, name="t" * 1000)
    # Response keeps the full error text; only the event line is capped.
    assert resp["result"]["content"][0]["text"] == f"Error executing tool '{'t' * 1000}': {long_text}"
    evs = _events(capsys)
    assert len(evs) == 1
    assert evs[0]["error"] == "e" * 256
    assert evs[0]["message"] == "t" * 256


def test_flag_off_binds_no_correlation_id(flag_off, monkeypatch, capsys):
    server = _server()
    seen: list[str | None] = []

    def record(name, arguments):
        seen.append(events._correlation.get())
        return "ok"

    monkeypatch.setattr(server.tools, "dispatch", record)
    _call(server, 9)
    assert seen == [None]
    assert capsys.readouterr().err == ""


class _SwitchableStdout:
    """Stdout that fails every write while ``broken`` is set."""

    def __init__(self) -> None:
        self.broken = False

    def write(self, s: str) -> int:
        if self.broken:
            raise BrokenPipeError(32, "Broken pipe")
        return len(s)

    def flush(self) -> None:
        return None


def test_flag_is_read_per_request_not_cached_on_one_server(monkeypatch, capsys):
    # One server instance across requests: toggling the env between requests must take effect
    # on the correlation binding and on the event, in both directions.
    monkeypatch.delenv(events.ENV_FLAG, raising=False)
    stdout = _SwitchableStdout()
    server = MCPServer(stdin=io.StringIO(), stdout=stdout, stderr=io.StringIO())
    seen: list[str | None] = []

    def boom(name, arguments):
        seen.append(events._correlation.get())
        raise RuntimeError("kaboom")

    monkeypatch.setattr(server.tools, "dispatch", boom)

    _call(server, 1)  # flag unset: no correlation bound, no event
    assert seen == [None]
    assert _events(capsys) == []

    monkeypatch.setenv(events.ENV_FLAG, "1")
    _call(server, 2)  # flag set now: correlation bound, exactly one tool_error event
    assert seen[1] is not None
    evs = _events(capsys)
    assert [e["kind"] for e in evs] == ["tool_error"]
    assert evs[0]["correlation_id"] == seen[1]

    monkeypatch.delenv(events.ENV_FLAG)
    stdout.broken = True
    with pytest.raises(BrokenPipeError):
        server._write_response("{}")  # flag unset: re-raised, no event
    assert _events(capsys) == []

    monkeypatch.setenv(events.ENV_FLAG, "1")
    with pytest.raises(BrokenPipeError):
        server._write_response("{}")  # flag set: re-raised after one correlated stdio_write_failed event
    evs = _events(capsys)
    assert [e["kind"] for e in evs] == ["stdio_write_failed"]
    assert evs[0]["correlation_id"] is not None
