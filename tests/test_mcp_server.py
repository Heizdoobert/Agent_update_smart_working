"""Unit tests for agent_system.mcp.server and tools."""
import json
import os

import pytest

from agent_system.core.session import SessionManager
from agent_system.mcp.server import MCPServer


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


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads chmod 000 files")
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
