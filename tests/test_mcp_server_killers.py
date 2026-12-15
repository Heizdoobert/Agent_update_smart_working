"""Exact-output killers for mcp.server.MCPServer (round-2 survivors).

Pins exact JSON-RPC error messages, the initialize payload, the stderr
diagnostics, notification handling, and constructor defaults. Protocol
messages go through handle_message in-process; run_stdio timeouts from mutants
are reported separately (infinite loops), not counted here.
"""
from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

from agent_system import __version__
from agent_system.mcp.server import PROTOCOL_VERSION, MCPServer


@pytest.fixture
def server(tmp_path: Path) -> MCPServer:
    return MCPServer(root_path=tmp_path, stdin=io.StringIO(), stdout=io.StringIO(), stderr=io.StringIO())


def _json(reply: str | None) -> dict:
    assert reply is not None
    return json.loads(reply)


def test_defaults_come_from_sys_streams(tmp_path: Path) -> None:
    s = MCPServer(root_path=tmp_path)
    assert s.stdin is sys.stdin
    assert s.stdout is sys.stdout
    assert s.stderr is sys.stderr
    assert s.root_path == tmp_path.resolve()


def test_explicit_streams_are_kept(server: MCPServer) -> None:
    assert isinstance(server.stderr, io.StringIO)
    assert isinstance(server.stdin, io.StringIO)


def test_parse_error_message_is_exact_prefix(server: MCPServer) -> None:
    err = _json(server.handle_message("{bad"))["error"]
    assert err["code"] == -32700
    assert err["message"].startswith("Parse error: ")
    assert len(err["message"]) > len("Parse error: ")


def test_non_object_request_message_is_exact(server: MCPServer) -> None:
    assert _json(server.handle_message("[1]"))["error"] == {
        "code": -32600, "message": "Invalid Request: expected JSON object",
    }


def test_method_not_found_message_names_method(server: MCPServer) -> None:
    assert _json(server.handle_message('{"jsonrpc":"2.0","id":3,"method":"zz/yy"}'))["error"] == {
        "code": -32601, "message": "Method not found: 'zz/yy'",
    }


def test_missing_method_is_empty_string_method_not_found(server: MCPServer) -> None:
    assert _json(server.handle_message('{"jsonrpc":"2.0","id":4}'))["error"]["message"] == "Method not found: ''"


def test_non_object_params_message_is_exact(server: MCPServer) -> None:
    reply = _json(server.handle_message('{"jsonrpc":"2.0","id":5,"method":"tools/call","params":"x"}'))
    assert reply["error"] == {"code": -32602, "message": "Invalid params: expected a JSON object"}


def test_initialize_payload_is_exact(server: MCPServer) -> None:
    reply = _json(server.handle_message('{"jsonrpc":"2.0","id":1,"method":"initialize"}'))
    assert reply["result"] == {
        "protocolVersion": PROTOCOL_VERSION,
        "capabilities": {"tools": {}},
        "serverInfo": {"name": "agent-system", "version": __version__},
    }
    assert PROTOCOL_VERSION == "2024-11-05"


def test_ping_and_tools_list_results_shape(server: MCPServer) -> None:
    assert _json(server.handle_message('{"jsonrpc":"2.0","id":2,"method":"ping"}'))["result"] == {}
    tools = _json(server.handle_message('{"jsonrpc":"2.0","id":2,"method":"tools/list"}'))["result"]["tools"]
    assert isinstance(tools, list) and tools


def test_initialized_notification_logs_exact_line_and_is_silent(server: MCPServer) -> None:
    assert server.handle_message('{"jsonrpc":"2.0","method":"notifications/initialized"}') is None
    assert server.stderr.getvalue() == "[agent-system:mcp] Client completed MCP initialization.\n"


def test_initialized_with_id_is_method_not_found_not_logged(server: MCPServer) -> None:
    reply = _json(server.handle_message('{"jsonrpc":"2.0","id":9,"method":"notifications/initialized"}'))
    assert reply["error"]["code"] == -32601
    assert server.stderr.getvalue() == ""


def test_other_notification_is_silent_without_log(server: MCPServer) -> None:
    assert server.handle_message('{"jsonrpc":"2.0","method":"tools/list"}') is None
    assert server.stderr.getvalue() == ""
