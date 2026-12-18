"""JSON-RPC 2.0 envelope properties for MCPServer.handle_message (in-process).

Invariants for every reply: one line, a JSON object, jsonrpc "2.0", exactly one
of result/error, id echoed (null on parse/shape errors). Notifications (id
member absent) produce no reply; "id": null is a request and gets a reply.
"""
from __future__ import annotations

import io
import json
import math
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from agent_system.mcp.server import MCPServer


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[MCPServer]:
    root = tmp_path_factory.mktemp("mcp_envelope")
    yield MCPServer(root_path=root, stdin=io.StringIO(), stdout=io.StringIO(), stderr=io.StringIO())


def _same_json(a: Any, b: Any) -> bool:
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def _valid_id(value: Any) -> bool:
    """JSON-RPC 2.0 ids: string, number or null (bool is not a number here)."""
    if isinstance(value, float):
        return math.isfinite(value)
    return value is None or (isinstance(value, (str, int)) and not isinstance(value, bool))


def _assert_envelope(reply: str, expected_id: Any) -> dict[str, Any]:
    assert "\n" not in reply, "reply must be a single line"
    parsed = json.loads(reply)
    assert isinstance(parsed, dict)
    assert parsed.get("jsonrpc") == "2.0"
    assert ("result" in parsed) != ("error" in parsed), "exactly one of result/error"
    assert _same_json(parsed["id"], expected_id)
    return parsed


ID = st.one_of(
    st.none(),
    st.floats(allow_nan=True, allow_infinity=True),
    st.integers(min_value=-3, max_value=3),
    st.text(max_size=4),
    st.booleans(),
    st.dictionaries(st.text(max_size=3), st.integers(), max_size=2),
    st.lists(st.integers(), max_size=2),
)
METHOD = st.sampled_from(["initialize", "ping", "tools/list", "tools/call", "unknown/x", "notifications/initialized"])
PARAMS = st.one_of(
    st.none(),
    st.just({}),
    st.lists(st.integers(), max_size=2),
    st.text(max_size=3),
    st.integers(),
    st.just({"name": "no_such_tool", "arguments": {}}),
)


@settings(derandomize=True, deadline=None, max_examples=300)
@given(has_id=st.booleans(), req_id=ID, method=METHOD, has_params=st.booleans(), params=PARAMS)
def test_structured_messages_obey_envelope(
    server: MCPServer, has_id: bool, req_id: Any, method: str, has_params: bool, params: Any
) -> None:
    message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
    if has_id:
        message["id"] = req_id
    if has_params:
        message["params"] = params
    reply = server.handle_message(json.dumps(message))
    if not has_id:
        assert reply is None
        return
    assert reply is not None
    if not _valid_id(req_id):
        assert _assert_envelope(reply, None)["error"]["code"] == -32600
        return
    parsed = _assert_envelope(reply, req_id)
    effective_params = params if has_params else {}
    if method == "tools/call" and not isinstance(effective_params, dict):
        assert parsed["error"]["code"] == -32602
    elif method == "unknown/x" or method == "notifications/initialized":
        assert parsed["error"]["code"] == -32601
    else:
        assert "result" in parsed


@settings(derandomize=True, deadline=None, max_examples=300)
@given(text=st.text(alphabet='{}[]":,0123456789 nulltrue\\\n', max_size=60))
def test_arbitrary_text_obeys_envelope_or_is_silent(server: MCPServer, text: str) -> None:
    reply = server.handle_message(text)
    if not text.strip():
        assert reply is None
        return
    try:
        decoded = json.loads(text)
    except ValueError:
        parsed = _assert_envelope(reply or "", None)
        assert parsed["error"]["code"] == -32700
        return
    if not isinstance(decoded, dict):
        parsed = _assert_envelope(reply or "", None)
        assert parsed["error"]["code"] == -32600
        return
    if "id" not in decoded:
        # Absent id is a notification: no reply at all. Null id is a request.
        assert reply is None
    elif not _valid_id(decoded["id"]):
        assert _assert_envelope(reply or "", None)["error"]["code"] == -32600
    else:
        assert reply is not None
        _assert_envelope(reply, decoded["id"])


def test_parse_error_has_null_id_and_code(server: MCPServer) -> None:
    parsed = _assert_envelope(server.handle_message("{not json"), None)
    assert parsed["error"]["code"] == -32700


def test_array_request_is_invalid_request(server: MCPServer) -> None:
    parsed = _assert_envelope(server.handle_message("[1, 2]"), None)
    assert parsed["error"]["code"] == -32600


def test_unknown_method_is_method_not_found(server: MCPServer) -> None:
    parsed = _assert_envelope(server.handle_message('{"jsonrpc":"2.0","id":7,"method":"nope"}'), 7)
    assert parsed["error"]["code"] == -32601


def test_blank_message_is_silent(server: MCPServer) -> None:
    assert server.handle_message("   \n") is None


def test_notification_without_id_is_silent(server: MCPServer) -> None:
    assert server.handle_message('{"jsonrpc":"2.0","method":"ping"}') is None


def test_null_id_request_is_answered_with_null_id(server: MCPServer) -> None:
    """S2: owner-approved. "id": null is a request, not a notification; reply echoes null."""
    parsed = _assert_envelope(server.handle_message('{"jsonrpc":"2.0","id":null,"method":"ping"}'), None)
    assert parsed["result"] == {}


@pytest.mark.parametrize("raw_id", ['{"a":[1]}', "[1]", "true", "false", "NaN", "Infinity", "-Infinity"])
def test_non_scalar_id_is_invalid_request_with_null_id(server: MCPServer, raw_id: str) -> None:
    """S3: owner-approved. id must be String, Number or Null; otherwise -32600 with id null."""
    parsed = _assert_envelope(server.handle_message('{"jsonrpc":"2.0","id":' + raw_id + ',"method":"ping"}'), None)
    assert parsed["error"] == {"code": -32600, "message": "Invalid Request: id must be a string, number or null"}


def test_agent_plan_with_exiting_root_plugin_keeps_server_alive(tmp_path: Path) -> None:
    """SystemExit from a root plugin reached via agent_plan must not kill the MCP server."""
    (tmp_path / "agent_plugin.json").write_text(
        json.dumps({"name": "root_exit", "entrypoint": "plugin:RootExit"}), encoding="utf-8"
    )
    (tmp_path / "plugin.py").write_text("import sys\nsys.exit(3)\n", encoding="utf-8")
    server = MCPServer(root_path=tmp_path, stdin=io.StringIO(), stdout=io.StringIO(), stderr=io.StringIO())

    _assert_envelope(server.handle_message('{"jsonrpc":"2.0","id":1,"method":"ping"}'), 1)
    plan_req = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {"name": "agent_plan", "arguments": {"goal_key": "done"}},
    }
    plan = _assert_envelope(server.handle_message(json.dumps(plan_req)), 2)
    assert "result" in plan
    _assert_envelope(server.handle_message('{"jsonrpc":"2.0","id":3,"method":"ping"}'), 3)
