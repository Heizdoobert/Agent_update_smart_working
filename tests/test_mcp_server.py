"""Unit tests for agent_system.mcp.server and tools."""
import io
import json
import os
import sys

import pytest

from agent_system import __version__
from agent_system.core.session import SessionManager
from agent_system.mcp.server import PROTOCOL_VERSION, MCPServer, _json_error, _json_result


@pytest.fixture(autouse=True)
def _isolate_default_db(tmp_path, monkeypatch):
    """Every test in this module runs against a throwaway DB.

    ``MCPServer()`` (and the dispatcher) self-construct a default ``SQLiteStore``
    whose path falls back to ``~/.agent_system/agent_system.db`` unless
    ``AGENT_SYSTEM_DB_DIR`` is set. Pinning it to ``tmp_path`` here guarantees
    the bare ``MCPServer()`` tests (handshake, tools/list, tools/call, error
    handling) never create or write the user's real store.
    """
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path))


def test_mcp_handshake_and_ping():
    server = MCPServer()

    # 1. Initialize
    init_req = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "test-client", "version": "1.0.0"},
        },
    }
    resp_str = server.handle_message(json.dumps(init_req))
    assert resp_str is not None
    resp = json.loads(resp_str)
    assert resp["id"] == 1
    assert resp["result"]["protocolVersion"] == "2024-11-05"
    assert resp["result"]["serverInfo"]["name"] == "agent-system"
    assert "tools" in resp["result"]["capabilities"]

    # 2. Initialized notification (no response)
    notif_req = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    assert server.handle_message(json.dumps(notif_req)) is None

    # 3. Ping
    ping_req = {"jsonrpc": "2.0", "id": 2, "method": "ping"}
    resp_ping = json.loads(server.handle_message(json.dumps(ping_req)))
    assert resp_ping["id"] == 2
    assert resp_ping["result"] == {}


def test_mcp_tools_list():
    server = MCPServer()
    list_req = {"jsonrpc": "2.0", "id": 10, "method": "tools/list"}
    resp = json.loads(server.handle_message(json.dumps(list_req)))
    assert resp["id"] == 10
    tools = resp["result"]["tools"]
    tool_names = [t["name"] for t in tools]

    assert "agent_plan" in tool_names
    assert "agent_critic" in tool_names
    assert "agent_reflect" in tool_names
    assert "agent_memory_search" in tool_names
    assert "agent_scan" in tool_names
    assert "agent_init_auto" in tool_names

    # Check schema structure of agent_critic
    critic_tool = next(t for t in tools if t["name"] == "agent_critic")
    assert "inputSchema" in critic_tool
    assert "code" in critic_tool["inputSchema"]["properties"]


def test_mcp_tools_call_critic_and_reflect():
    server = MCPServer()

    # Tool call: agent_critic
    critic_req = {
        "jsonrpc": "2.0",
        "id": 20,
        "method": "tools/call",
        "params": {
            "name": "agent_critic",
            "arguments": {
                "code": "def valid_func():\n    return 42\n",
                "language": "python",
            },
        },
    }
    resp = json.loads(server.handle_message(json.dumps(critic_req)))
    assert resp["id"] == 20
    assert resp["result"]["isError"] is False
    content_text = resp["result"]["content"][0]["text"]
    assert "PASS" in content_text

    # Tool call: agent_reflect
    reflect_req = {
        "jsonrpc": "2.0",
        "id": 21,
        "method": "tools/call",
        "params": {
            "name": "agent_reflect",
            "arguments": {
                "code": "import pdb\ndef fn(): pass\n",
                "max_iterations": 2,
            },
        },
    }
    resp_ref = json.loads(server.handle_message(json.dumps(reflect_req)))
    assert resp_ref["id"] == 21
    ref_text = resp_ref["result"]["content"][0]["text"]
    assert "# [Self-Reflection" in ref_text

    # Tool call: agent_critic on markdown rules
    critic_md_req = {
        "jsonrpc": "2.0",
        "id": 22,
        "method": "tools/call",
        "params": {
            "name": "agent_critic",
            "arguments": {
                "code": "# Project Rules\n\n```python\nprint('safe')\n```\n",
            },
        },
    }
    resp_md = json.loads(server.handle_message(json.dumps(critic_md_req)))
    assert resp_md["id"] == 22
    assert resp_md["result"]["isError"] is False
    assert "PASS" in resp_md["result"]["content"][0]["text"]


def test_mcp_tools_call_plan():
    server = MCPServer()
    plan_req = {
        "jsonrpc": "2.0",
        "id": 30,
        "method": "tools/call",
        "params": {
            "name": "agent_plan",
            "arguments": {
                "initial": {"state_a": True, "state_b": False},
                "goal_key": "state_b",
                "goal_value": True,
                "actions": [
                    {
                        "name": "transform_a_to_b",
                        "cost": 1.0,
                        "preconditions": {"state_a": True},
                        "effects": {"state_b": True},
                    }
                ],
                "method": "astar",
            },
        },
    }
    resp = json.loads(server.handle_message(json.dumps(plan_req)))
    assert resp["id"] == 30
    assert resp["result"]["isError"] is False
    plan_text = resp["result"]["content"][0]["text"]
    assert "transform_a_to_b" in plan_text


def test_mcp_error_handling_parse_error_and_method_not_found():
    server = MCPServer()

    # Malformed JSON
    resp_parse = json.loads(server.handle_message("not valid json {"))
    assert resp_parse["error"]["code"] == -32700

    # Unknown method
    unknown_req = {"jsonrpc": "2.0", "id": 99, "method": "non_existent_method"}
    resp_unknown = json.loads(server.handle_message(json.dumps(unknown_req)))
    assert resp_unknown["error"]["code"] == -32601

    # Unknown tool in tools/call
    unknown_tool = {
        "jsonrpc": "2.0",
        "id": 100,
        "method": "tools/call",
        "params": {"name": "ghost_tool", "arguments": {}},
    }
    resp_tool = json.loads(server.handle_message(json.dumps(unknown_tool)))
    assert resp_tool["result"]["isError"] is True
    assert "Unknown tool" in resp_tool["result"]["content"][0]["text"]


# ── SessionManager wiring (session token accounting on by default) ─────────


def test_mcp_server_default_creates_session_manager(tmp_path, monkeypatch):
    # Isolate the default store so the auto-constructed manager is temp, not ~/.agent_system.
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path))
    server = MCPServer()
    assert isinstance(server.session_manager, SessionManager)
    # The manager is threaded into the dispatcher.
    assert server.tools.session_manager is server.session_manager


def test_mcp_server_accepts_injected_session_manager(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path))
    from agent_system.storage.sqlite_store import SQLiteStore

    injected = SessionManager(store=SQLiteStore(tmp_path / "injected.db"))
    server = MCPServer(session_manager=injected)
    assert server.session_manager is injected
    assert server.tools.session_manager is injected


def test_mcp_dispatch_with_session_id_persists_token_usage(tmp_path, monkeypatch):
    # End-to-end: an injected manager over an isolated store, dispatch one tool
    # carrying a session_id, and confirm the accounting lands in the manager.
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path))
    from agent_system.storage.sqlite_store import SQLiteStore

    store = SQLiteStore(tmp_path / "acct.db")
    manager = SessionManager(store=store)
    server = MCPServer(session_manager=manager)

    tool_call = {
        "jsonrpc": "2.0",
        "id": 50,
        "method": "tools/call",
        "params": {
            "name": "agent_critic",
            "arguments": {"code": "def f():\n    return 1\n", "language": "python", "session_id": "wiring-s1"},
        },
    }
    resp = json.loads(server.handle_message(json.dumps(tool_call)))
    assert resp["result"]["isError"] is False

    ta = manager.get_token_accounting("wiring-s1")
    assert ta is not None
    assert ta["tool_calls"] == 1
    assert ta["total_bytes"] > 0
    assert "agent_critic" in ta["by_tool"]


def test_mcp_dispatch_without_session_id_does_not_account(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path))
    from agent_system.storage.sqlite_store import SQLiteStore

    store = SQLiteStore(tmp_path / "acct2.db")
    manager = SessionManager(store=store)
    server = MCPServer(session_manager=manager)

    tool_call = {
        "jsonrpc": "2.0",
        "id": 51,
        "method": "tools/call",
        "params": {"name": "agent_critic", "arguments": {"code": "def f():\n    return 1\n", "language": "python"}},
    }
    resp = json.loads(server.handle_message(json.dumps(tool_call)))
    assert resp["result"]["isError"] is False
    # No session_id passed -> nothing recorded for any session.
    assert manager.get_token_accounting("ghost") is None


# ── JSON-RPC wire contract: exact envelopes, error codes and messages ──────
# These assert whole response objects (not just keys/ids) so that a changed
# key name, code, message literal or id-propagation fails loudly.


def _server(**kwargs):
    return MCPServer(stdin=io.StringIO(), stdout=io.StringIO(), stderr=io.StringIO(), **kwargs)


def test_json_helpers_emit_exact_envelopes():
    assert json.loads(_json_result(7, {"a": 1})) == {"jsonrpc": "2.0", "id": 7, "result": {"a": 1}}
    assert json.loads(_json_error(7, -32000, "boom")) == {
        "jsonrpc": "2.0",
        "id": 7,
        "error": {"code": -32000, "message": "boom"},
    }
    assert json.loads(_json_error(None, -1, "m"))["id"] is None


def test_parse_error_envelope_is_exact_and_has_null_id():
    resp = json.loads(_server().handle_message("not valid json {"))
    assert resp == {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": -32700, "message": "Parse error: Expecting value: line 1 column 1 (char 0)"},
    }


@pytest.mark.parametrize("raw", ["", "   \n", "\t"])
def test_blank_input_yields_no_response(raw):
    assert _server().handle_message(raw) is None


@pytest.mark.parametrize("raw", ["[1, 2]", "42", '"text"', "null", "true"])
def test_non_object_json_is_invalid_request(raw):
    reply = _server().handle_message(raw)
    assert "\n" not in reply, "reply must be a single line"
    resp = json.loads(reply)
    assert resp == {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": -32600, "message": "Invalid Request: expected JSON object"},
    }


def test_initialized_notification_is_silent_and_logged_to_stderr_only():
    server = _server()
    msg = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert server.handle_message(msg) is None
    assert server.stdout.getvalue() == ""
    assert server.stderr.getvalue() == "[agent-system:mcp] Client completed MCP initialization.\n"


def test_other_notifications_are_silent_and_unlogged():
    server = _server()
    assert server.handle_message(json.dumps({"jsonrpc": "2.0", "method": "notifications/cancelled"})) is None
    assert server.stderr.getvalue() == ""


def test_zero_id_is_a_request_not_a_notification():
    resp = json.loads(_server().handle_message(json.dumps({"jsonrpc": "2.0", "id": 0, "method": "ping"})))
    assert resp == {"jsonrpc": "2.0", "id": 0, "result": {}}


def test_initialize_response_is_exact_and_echoes_string_id():
    resp = json.loads(
        _server().handle_message(json.dumps({"jsonrpc": "2.0", "id": "init-1", "method": "initialize", "params": {}}))
    )
    assert PROTOCOL_VERSION == "2024-11-05"
    assert resp == {
        "jsonrpc": "2.0",
        "id": "init-1",
        "result": {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "agent-system", "version": __version__},
        },
    }


def test_tools_list_result_is_exactly_the_dispatcher_schema():
    server = _server()
    resp = json.loads(server.handle_message(json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})))
    assert list(resp) == ["jsonrpc", "id", "result"]
    assert resp["result"] == {"tools": json.loads(json.dumps(server.tools.get_tool_definitions()))}


@pytest.mark.parametrize("params", [[], ["agent_scan"], "agent_scan", 3, None])
def test_tools_call_non_object_params_is_invalid_params(params):
    req = {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": params}
    resp = json.loads(_server().handle_message(json.dumps(req)))
    assert resp == {
        "jsonrpc": "2.0",
        "id": 5,
        "error": {"code": -32602, "message": "Invalid params: expected a JSON object"},
    }


def test_tools_call_success_envelope_is_exact():
    req = {
        "jsonrpc": "2.0",
        "id": 8,
        "method": "tools/call",
        "params": {"name": "agent_memory_recipe_get", "arguments": {"key": "nope"}},
    }
    resp = json.loads(_server().handle_message(json.dumps(req)))
    assert resp == {
        "jsonrpc": "2.0",
        "id": 8,
        "result": {"content": [{"type": "text", "text": "No recipe found for key 'nope'."}], "isError": False},
    }


def test_tools_call_without_arguments_passes_empty_dict(monkeypatch):
    server = _server()
    seen = []

    def spy(name, arguments):
        seen.append((name, arguments))
        return "ok"

    monkeypatch.setattr(server.tools, "dispatch", spy)
    req = {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "agent_scan"}}
    resp = json.loads(server.handle_message(json.dumps(req)))
    assert seen == [("agent_scan", {})]
    assert resp["result"] == {"content": [{"type": "text", "text": "ok"}], "isError": False}


def test_tools_call_missing_params_reports_unknown_tool_as_is_error():
    resp = json.loads(_server().handle_message(json.dumps({"jsonrpc": "2.0", "id": 6, "method": "tools/call"})))
    assert resp == {
        "jsonrpc": "2.0",
        "id": 6,
        "result": {
            "content": [{"type": "text", "text": "Error executing tool '': Unknown tool: ''"}],
            "isError": True,
        },
    }


def test_tool_exception_becomes_is_error_result_and_keeps_request_id(monkeypatch):
    server = _server()

    def boom(name, arguments):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(server.tools, "dispatch", boom)
    req = {"jsonrpc": "2.0", "id": "x9", "method": "tools/call", "params": {"name": "agent_critic", "arguments": {}}}
    resp = json.loads(server.handle_message(json.dumps(req)))
    assert resp == {
        "jsonrpc": "2.0",
        "id": "x9",
        "result": {
            "content": [{"type": "text", "text": "Error executing tool 'agent_critic': kaboom"}],
            "isError": True,
        },
    }


def _error_text(monkeypatch, message, name="agent_critic"):
    server = _server()

    def boom(tool, arguments):
        raise RuntimeError(message)

    monkeypatch.setattr(server.tools, "dispatch", boom)
    req = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": {}}}
    result = json.loads(server.handle_message(json.dumps(req)))["result"]
    assert result["isError"] is True
    return result["content"][0]["text"]


def test_huge_tool_error_and_name_are_bounded_with_head_and_tail(monkeypatch):
    text = _error_text(monkeypatch, "HEAD" + "e" * 499_992 + "TAIL", name="t" * 5000)
    head = "HEAD" + "e" * 1496
    tail = "e" * 496 + "TAIL"
    assert text == f"Error executing tool '{'t' * 1000}': {head}\n...[498000 characters cut]...\n{tail}"


def test_tool_error_secret_is_masked(monkeypatch):
    text = _error_text(monkeypatch, "bad key sk-" + "A" * 40 + " rejected")
    assert text == "Error executing tool 'agent_critic': bad key [REDACTED] rejected"


@pytest.mark.parametrize("start", [1490, 1497, 1499])
def test_tool_error_secret_across_the_cut_does_not_leak(monkeypatch, start):
    text = _error_text(monkeypatch, "x" * start + "sk-" + "A" * 40 + "y" * 3000)
    assert "sk-" not in text
    assert "AAA" not in text


def test_unknown_method_error_is_exact_and_keeps_id():
    resp = json.loads(_server().handle_message(json.dumps({"jsonrpc": "2.0", "id": 11, "method": "no/such"})))
    assert resp == {"jsonrpc": "2.0", "id": 11, "error": {"code": -32601, "message": "Method not found: 'no/such'"}}


def test_request_without_method_is_method_not_found_with_empty_name():
    resp = json.loads(_server().handle_message(json.dumps({"jsonrpc": "2.0", "id": 12})))
    assert resp == {"jsonrpc": "2.0", "id": 12, "error": {"code": -32601, "message": "Method not found: ''"}}


def test_constructor_keeps_injected_streams_and_resolves_root(tmp_path):
    out, err, inp = io.StringIO(), io.StringIO(), io.StringIO()
    server = MCPServer(root_path=tmp_path, stdin=inp, stdout=out, stderr=err)
    assert server.stdin is inp
    assert server.stdout is out
    assert server.stderr is err
    assert server.root_path == tmp_path.resolve()
    assert server.tools.root_path == tmp_path.resolve()


def test_constructor_defaults_to_process_streams_and_cwd(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    server = MCPServer()
    assert server.stdin is sys.stdin
    assert server.stdout is sys.stdout
    assert server.stderr is sys.stderr
    assert server.root_path == tmp_path.resolve()


def test_run_stdio_writes_one_line_per_response_and_stops_at_eof():
    inp = io.StringIO(
        '{"jsonrpc":"2.0","id":1,"method":"ping"}\n'
        "\n"
        '{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
        '{"jsonrpc":"2.0","id":2,"method":"ping"}\n'
    )
    out, err = io.StringIO(), io.StringIO()
    MCPServer(stdin=inp, stdout=out, stderr=err).run_stdio()
    lines = out.getvalue().splitlines()
    assert lines == ['{"jsonrpc": "2.0", "id": 1, "result": {}}', '{"jsonrpc": "2.0", "id": 2, "result": {}}']
    assert err.getvalue().startswith(f"[agent-system:mcp] agent-system MCP Server v{__version__} listening on stdio...\n")


def test_run_stdio_survives_handler_exception(monkeypatch):
    inp = io.StringIO('{"jsonrpc":"2.0","id":1,"method":"ping"}\n{"jsonrpc":"2.0","id":2,"method":"ping"}\n')
    server = MCPServer(stdin=inp, stdout=io.StringIO(), stderr=io.StringIO())
    real_handle = server.handle_message
    calls = []

    def flaky(message):
        calls.append(message)
        if len(calls) == 1:
            raise RuntimeError("bad")
        return real_handle(message)

    monkeypatch.setattr(server, "handle_message", flaky)
    server.run_stdio()
    assert len(calls) == 2
    assert "[agent-system:mcp] Unexpected error in MCP stdio loop: bad\n" in server.stderr.getvalue()
    assert [json.loads(line)["id"] for line in server.stdout.getvalue().splitlines()] == [2]


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="chmod 000 is not enforced on Windows or for root")
def test_agent_init_auto_payload_reports_documents_failed(tmp_path):
    from agent_system.mcp.handlers.project import ProjectHandlers

    root = tmp_path / "proj"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "guide.md").write_text("# Guide\n\nHello.\n", encoding="utf-8")
    readme = root / "README.md"
    readme.write_text("# Demo\n", encoding="utf-8")
    readme.chmod(0)
    try:
        payload = json.loads(ProjectHandlers(root_path=root)._tool_agent_init_auto({"root": str(root)}))
    finally:
        readme.chmod(0o644)
    assert payload["status"] == "SUCCESS"
    assert payload["documents_failed"] == 1
    assert payload["chunks_indexed"] == 1
