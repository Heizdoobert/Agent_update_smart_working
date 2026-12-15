"""Slice 0 golden: byte-for-byte MCP responses for a fixed request list.

Baseline for runtime-truth slices 1 to 5 (flag off must not change responses).
Regenerate only with ``GOLDEN_UPDATE=1`` (never silent). Normalizations:
``serverInfo.version`` becomes ``<VERSION>`` and the fixture root becomes ``<ROOT>``.
The oversize case monkeypatches one handler; the golden proves the comparison
harness, not a product guard.
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
from typing import Any

from agent_system import __version__
from agent_system.core.truncator import ContextBudget
from agent_system.mcp import tools as mcp_tools
from agent_system.mcp.server import MCPServer

GOLDEN = Path(__file__).parent / "golden" / "mcp_responses.json"
VERSION_TOKEN = "<VERSION>"
ROOT_TOKEN = "<ROOT>"


def _rpc(req_id: int, method: str, params: dict[str, Any] | None = None) -> str:
    msg: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        msg["params"] = params
    return json.dumps(msg)


REQUESTS: list[tuple[str, str]] = [
    ("initialize", _rpc(1, "initialize", {})),
    ("ping", _rpc(2, "ping", {})),
    ("tools_list", _rpc(3, "tools/list", {})),
    ("parse_error", "{not json"),
    ("invalid_request_array", "[1, 2]"),
    ("notification", json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})),
    ("tools_call_invalid_params", _rpc(4, "tools/call", ["not", "an", "object"])),
    ("unknown_method", _rpc(5, "nope/unknown", {})),
    ("tools_call_unknown_tool", _rpc(6, "tools/call", {"name": "no_such_tool", "arguments": {}})),
    (
        "tools_call_oversize",
        _rpc(7, "tools/call", {"name": "agent_memory_search", "arguments": {"query": "golden"}}),
    ),
]


def _oversize_handler(self: Any, args: dict[str, Any]) -> dict[str, Any]:
    # Deterministic payload larger than the default MCP egress budget.
    return {"blob": "x" * (ContextBudget.MCP_DEFAULT_BYTES * 2), "query": args.get("query")}


def _normalize(text: str | None, root: Path, real_root: Path) -> str | None:
    if text is None:
        return None
    text = text.replace(f'"version": "{__version__}"', f'"version": "{VERSION_TOKEN}"')
    for candidate in {str(root), str(real_root)}:
        text = text.replace(candidate, ROOT_TOKEN)
    return text


def _run(tmp_path: Path, monkeypatch: Any) -> dict[str, str | None]:
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path / "db"))
    monkeypatch.setenv("AGENT_SYSTEM_NO_EMBED", "1")
    monkeypatch.setattr(mcp_tools.CognitiveToolsDispatcher, "_tool_agent_memory_search", _oversize_handler)
    root = tmp_path / "fixture"
    root.mkdir()
    real_root = root.resolve()
    server = MCPServer(root_path=real_root, stderr=io.StringIO())
    out: dict[str, str | None] = {}
    for name, line in REQUESTS:
        out[name] = _normalize(server.handle_message(line), root, real_root)
    return out


def test_mcp_responses_match_golden(tmp_path: Path, monkeypatch: Any) -> None:
    actual = _run(tmp_path, monkeypatch)
    if os.environ.get("GOLDEN_UPDATE") == "1":
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(json.dumps(actual, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    expected = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert list(actual) == list(expected)
    for name in expected:
        assert actual[name] == expected[name], f"golden mismatch: {name}"
