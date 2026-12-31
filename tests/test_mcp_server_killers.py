"""Exact-output killers for mcp.server.MCPServer (round-2 survivors).

Pins exact JSON-RPC results and notification handling. Protocol
messages go through handle_message in-process; run_stdio timeouts from mutants
are reported separately (infinite loops), not counted here.
"""
from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from agent_system.mcp.server import MCPServer


@pytest.fixture
def server(tmp_path: Path) -> MCPServer:
    return MCPServer(root_path=tmp_path, stdin=io.StringIO(), stdout=io.StringIO(), stderr=io.StringIO())


def _json(reply: str | None) -> dict:
    assert reply is not None
    return json.loads(reply)


def test_ping_and_tools_list_results_shape(server: MCPServer) -> None:
    assert _json(server.handle_message('{"jsonrpc":"2.0","id":2,"method":"ping"}'))["result"] == {}
    tools = _json(server.handle_message('{"jsonrpc":"2.0","id":2,"method":"tools/list"}'))["result"]["tools"]
    assert isinstance(tools, list) and tools


def test_initialized_with_id_is_method_not_found_not_logged(server: MCPServer) -> None:
    reply = _json(server.handle_message('{"jsonrpc":"2.0","id":9,"method":"notifications/initialized"}'))
    assert reply["error"]["code"] == -32601
    assert server.stderr.getvalue() == ""
