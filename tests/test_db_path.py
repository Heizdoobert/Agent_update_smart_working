"""init, CLI and MCP must read and write the same memory DB (workspace .agent/memory.db)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from agent_system.cli.main import main
from agent_system.mcp.server import MCPServer
from agent_system.memory.semantic import SemanticMemory
from agent_system.sdk.ingestion import KnowledgeIngester
from agent_system.storage.sqlite_store import SQLiteStore

TOKEN = "zebraquartz"


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    home, repo = tmp_path / "home", tmp_path / "repo"
    home.mkdir()
    repo.mkdir()
    (repo / "README.md").write_text(f"# Notes\n\nThe {TOKEN} service owns billing.\n", encoding="utf-8")
    monkeypatch.delenv("AGENT_SYSTEM_DB_DIR")
    monkeypatch.setenv("AGENT_SYSTEM_NO_EMBED", "1")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.chdir(repo)
    return home, repo


def _cli_search(capsys: pytest.CaptureFixture[str], query: str = TOKEN) -> tuple[list[str], str]:
    capsys.readouterr()
    assert main(["memory", "search", "--query", query]) == 0
    out, err = capsys.readouterr()
    return [item["id"] for item in json.loads(out)], err


def _mcp_search(server: MCPServer, query: str = TOKEN) -> list[str]:
    return [item["item_id"] for item in server.tools._tool_agent_memory_search({"query": query})]


def _seed_global(home: Path) -> tuple[Path, str]:
    db = home / ".agent_system" / "agent_system.db"
    SemanticMemory(store=SQLiteStore(db)).index_document("glob-1", "globalonly fact")
    return db, hashlib.sha256(db.read_bytes()).hexdigest()


def test_workspace_init_cli_mcp_share_one_db(env: tuple[Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
    home, repo = env
    db, before = _seed_global(home)
    server = MCPServer(root_path=repo)
    _mcp_search(server)  # store is cached on the global DB before the workspace exists

    assert main(["init", "--auto", "--root", "."]) == 0
    assert str(db) in capsys.readouterr().err
    ids, _ = _cli_search(capsys)

    assert ids and ids == _mcp_search(server) == _mcp_search(MCPServer(root_path=repo))
    assert main(["memory", "index", "--id", "new-1", "--content", "quokkafact"]) == 0
    assert _cli_search(capsys, "quokkafact")[0] == ["new-1"] == _mcp_search(server, "quokkafact")
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before


def test_memory_only_in_fresh_repo(env: tuple[Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
    _home, repo = env
    assert main(["init", "--memory-only", "--root", "."]) == 0
    ids, _ = _cli_search(capsys)
    assert ids and ids == _mcp_search(MCPServer(root_path=repo))
    assert not (repo / ".agent").exists()


def test_memory_only_in_workspace_subdir(env: tuple[Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
    home, repo = env
    (repo / ".agent").mkdir()
    (repo / ".agent" / "rules.md").write_text("# rules\n", encoding="utf-8")
    sub = repo / "pkg"
    sub.mkdir()
    (sub / "README.md").write_text(f"# Sub\n\n{TOKEN} lives here.\n", encoding="utf-8")

    assert main(["init", "--memory-only", "--root", "pkg"]) == 0

    ids, _ = _cli_search(capsys)
    assert not (home / ".agent_system" / "agent_system.db").exists()  # before MCP sessions create it
    assert ids and ids == _mcp_search(MCPServer(root_path=sub))
    assert (repo / ".agent" / "memory.db").is_file()


def test_outside_workspace_and_env_override(
    env: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home, repo = env
    (home / ".agent").mkdir()
    (home / ".agent" / "rules.md").write_text("# home is not a workspace\n", encoding="utf-8")
    server = MCPServer(root_path=repo)
    assert server.tools.store.db_path == home / ".agent_system" / "agent_system.db"

    (repo / ".agent").mkdir()
    (repo / ".agent" / "rules.md").write_text("# rules\n", encoding="utf-8")
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path / "pinned"))
    assert main(["init", "--auto", "--root", "."]) == 0
    assert MCPServer(root_path=repo).tools.store.db_path == tmp_path / "pinned" / "agent_system.db"
    ids, _ = _cli_search(capsys)
    assert ids and ids == _mcp_search(MCPServer(root_path=repo))
    assert not (repo / ".agent" / "memory.db").exists()


def test_explicit_relative_db_path_is_fixed_at_construction(
    env: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _home, repo = env
    ingester = KnowledgeIngester(repo, db_path="rel.db", memory_only=True)
    monkeypatch.chdir(tmp_path)
    assert ingester.db_path == repo / "rel.db"


def test_warning_goes_to_stderr_only(env: tuple[Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
    home, repo = env
    db, _ = _seed_global(home)
    (repo / ".agent").mkdir()
    (repo / ".agent" / "rules.md").write_text("# rules\n", encoding="utf-8")
    capsys.readouterr()

    MCPServer(root_path=repo).tools.store  # noqa: B018

    out, err = capsys.readouterr()
    assert out == ""
    assert str(db) in err
