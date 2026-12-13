"""Root containment for every MCP handler that takes a caller-supplied root (round 6).

``agent_scan``, ``agent_init_auto`` and ``agent_context_prepare`` all resolve their ``root``
argument through ``HandlerBase._resolve_root``. Every call goes through
``MCPServer.handle_message`` with a real ``tools/call`` envelope and a real tmp tree.
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest

from agent_system.mcp.handlers import context as context_mod
from agent_system.mcp.handlers.base import HandlerBase
from agent_system.mcp.server import MCPServer
from agent_system.mcp.tools import clear_skill_cache
from agent_system.memory import embedder
from agent_system.metrics import RuntimeTelemetryCollector, get_default_telemetry
from agent_system.storage.sqlite_store import SQLiteStore

HANDLERS = ["agent_scan", "agent_init_auto", "agent_context_prepare"]


def _rpc(srv: MCPServer, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    reply = srv.handle_message(
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}})
    )
    assert reply is not None
    return dict(json.loads(reply)["result"])


def _text(result: dict[str, Any]) -> str:
    return str(result["content"][0]["text"])


def _args(name: str, root: str | None) -> dict[str, Any]:
    args: dict[str, Any] = {} if root is None else {"root": root}
    if name == "agent_context_prepare":
        args["goal"] = "fix stale flow listener task queue"
    return args


def _write_project(root: Path, rule: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text('[project]\nname="x"\n[tool.pytest.ini_options]\n', encoding="utf-8")
    (root / "AGENTS.md").write_text(f"# Rules\n\n- {rule}\n", encoding="utf-8")


def _snapshot(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MCPServer:
    """Real server over ``tmp_path/project``, isolated DB, keyword-only search."""
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path / "db"))
    monkeypatch.delenv("AGENT_SYSTEM_LLM_PATCH", raising=False)
    monkeypatch.delenv("AGENT_SYSTEM_CLAUDE", raising=False)
    monkeypatch.setattr(embedder, "embed", lambda t, query=False: None)
    clear_skill_cache()
    root = tmp_path / "project"
    root.mkdir()
    return MCPServer(root_path=root, stdin=io.StringIO(), stdout=io.StringIO(), stderr=io.StringIO())


@pytest.mark.parametrize("name", HANDLERS)
@pytest.mark.parametrize("kind", ["absolute", "dotdot", "symlink", "sibling_prefix"])
def test_root_outside_server_root_is_refused_and_untouched(
    server: MCPServer, tmp_path: Path, name: str, kind: str
) -> None:
    root = server.root_path
    victim = tmp_path / ("project2" if kind == "sibling_prefix" else "elsewhere")
    _write_project(victim, "Victim rule.")
    if kind == "absolute" or kind == "sibling_prefix":
        raw = str(victim)
    elif kind == "dotdot":
        raw = str(root / ".." / "elsewhere")
    else:
        (root / "link").symlink_to(victim, target_is_directory=True)
        raw = str(root / "link")

    before = _snapshot(victim)
    result = _rpc(server, name, _args(name, raw))

    assert result["isError"] is True
    assert _text(result) == (
        f"Error executing tool '{name}': Security violation: path '{victim.resolve()}' "
        f"is outside whitelisted directories: [{root}]"
    )
    assert "Victim rule." not in _text(result)
    assert _snapshot(victim) == before
    assert not (victim / ".agent").exists()
    assert not (victim / "agent_plugin.json").exists()
    assert str(victim.resolve()) not in context_mod._SKILL_REGISTRY_CACHE


@pytest.mark.parametrize("name", HANDLERS)
@pytest.mark.parametrize("kind", ["omitted", "empty", "server_root", "nested_absolute", "relative"])
def test_allowed_roots_resolve_under_server_root(
    server: MCPServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, kind: str
) -> None:
    root = server.root_path
    nested = root / "sub"
    _write_project(root, "Server rule.")
    _write_project(nested, "Sub rule.")
    # A decoy "sub" under the process cwd: a relative root must NOT resolve here.
    decoy_cwd = tmp_path / "cwd"
    _write_project(decoy_cwd / "sub", "Cwd rule.")
    monkeypatch.chdir(decoy_cwd)

    raw, expected = {
        "omitted": (None, root),
        "empty": ("", root),
        "server_root": (str(root), root),
        "nested_absolute": (str(nested), nested),
        "relative": ("sub", nested),
    }[kind]

    clear_skill_cache()
    result = _rpc(server, name, _args(name, raw))
    assert result["isError"] is False, _text(result)
    text = _text(result)
    assert "Cwd rule." not in text
    assert not (decoy_cwd / "sub" / ".agent").exists()

    if name == "agent_scan":
        assert json.loads(text)["root_path"] == str(expected)
    elif name == "agent_init_auto":
        payload = json.loads(text)
        assert payload["rules_path"] == str(expected / ".agent" / "rules.md")
        assert payload["manifest"]["root_path"] == str(expected)
        assert (expected / ".agent" / "rules.md").is_file()
    else:
        assert str(expected) in context_mod._SKILL_REGISTRY_CACHE
        assert str(decoy_cwd / "sub") not in context_mod._SKILL_REGISTRY_CACHE


def test_handler_base_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """HandlerBase defaults: cwd as root, lazy unset store, process-wide telemetry; explicit telemetry wins."""
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path / "db"))
    monkeypatch.chdir(tmp_path)
    handler = HandlerBase()
    assert handler.root_path == tmp_path.resolve()
    assert handler._store is None
    assert handler._telemetry is get_default_telemetry()
    assert isinstance(handler.store, SQLiteStore)
    assert handler.store is handler.store
    collector = RuntimeTelemetryCollector()
    assert HandlerBase(telemetry=collector)._telemetry is collector


@pytest.mark.parametrize("name", HANDLERS)
def test_tool_schema_root_describes_server_root_contract(name: str) -> None:
    """The advertised root contract matches the enforced one (server root default, containment)."""
    from agent_system.mcp.tools import CognitiveToolsDispatcher

    tool = next(t for t in CognitiveToolsDispatcher().get_tool_definitions() if t["name"] == name)
    description = tool["inputSchema"]["properties"]["root"]["description"]
    assert "default current directory" not in description
    assert "Defaults to the server root; relative paths resolve under the server root; " in description
    assert description.endswith("paths outside the server root are refused.")
