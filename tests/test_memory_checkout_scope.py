"""`memory search` is scoped to the current git checkout; `--all` and non-git dirs search everything."""

import json
import subprocess

import pytest

from agent_system.cli.main import main
from agent_system.mcp.tools import CognitiveToolsDispatcher
from agent_system.memory import embedder


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path / "db"))
    monkeypatch.setattr(embedder, "embed", lambda texts, query=False: None)  # BM25 only, no model download


def _repo(path):
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path


def _index(root, doc_id, content, capsys, *extra):
    assert main(["memory", "index", "--id", doc_id, "--content", content, "--root", str(root), *extra]) == 0
    capsys.readouterr()


def _search(capsys, monkeypatch, cwd, *extra):
    monkeypatch.chdir(cwd)
    assert main(["memory", "search", "--query", "zebra", "--top-k", "10", *extra]) == 0
    out = capsys.readouterr()
    return {r["id"] for r in json.loads(out.out)}, out.err


def test_search_scoped_to_checkout_all_and_outside_git(tmp_path, capsys, monkeypatch):
    repo_a = _repo(tmp_path / "repo_a")
    repo_b = _repo(tmp_path / "repo_b")
    _index(repo_a, "a-doc", "zebra alpha release notes", capsys)
    _index(repo_b, "b-doc", "zebra beta deploy notes", capsys)

    ids, _ = _search(capsys, monkeypatch, repo_a)
    assert ids == {"a-doc"}

    ids, _ = _search(capsys, monkeypatch, repo_b)
    assert ids == {"b-doc"}

    ids, _ = _search(capsys, monkeypatch, repo_a, "--all")
    assert ids == {"a-doc", "b-doc"}

    plain = tmp_path / "plain"  # not a git checkout: no filter, old behaviour
    plain.mkdir()
    ids, _ = _search(capsys, monkeypatch, plain)
    assert ids == {"a-doc", "b-doc"}


def test_index_without_root_uses_cwd(tmp_path, capsys, monkeypatch):
    repo_a = _repo(tmp_path / "repo_a")
    repo_b = _repo(tmp_path / "repo_b")
    monkeypatch.chdir(repo_a)
    assert main(["memory", "index", "--id", "cwd-doc", "--content", "zebra from cwd"]) == 0
    capsys.readouterr()

    ids, _ = _search(capsys, monkeypatch, repo_a)
    assert ids == {"cwd-doc"}
    ids, _ = _search(capsys, monkeypatch, repo_b)
    assert ids == set()


def test_legacy_untagged_items_are_kept_with_a_stderr_note(tmp_path, capsys, monkeypatch):
    from agent_system.memory.semantic import SemanticMemory
    from agent_system.storage.sqlite_store import SQLiteStore

    repo_a = _repo(tmp_path / "repo_a")
    _index(repo_a, "tagged", "zebra tagged note", capsys)
    # Written the way the old CLI did: no checkout metadata.
    SemanticMemory(store=SQLiteStore()).index_document("legacy", "zebra legacy note")

    ids, err = _search(capsys, monkeypatch, repo_a)
    assert ids == {"tagged", "legacy"}  # kept, not silently dropped
    assert "1 memory item(s) have no checkout tag" in err

    repo_b = _repo(tmp_path / "repo_b")
    _index(repo_b, "other", "zebra other note", capsys)
    ids, err = _search(capsys, monkeypatch, repo_b)
    assert ids == {"other", "legacy"}

    ids, err = _search(capsys, monkeypatch, repo_a, "--all")
    assert ids == {"tagged", "legacy", "other"}
    assert "no checkout tag" not in err


def test_mcp_search_scoped_by_default_and_all_disables(tmp_path, monkeypatch):
    repo_a = _repo(tmp_path / "repo_a")
    repo_b = _repo(tmp_path / "repo_b")
    da = CognitiveToolsDispatcher(root_path=repo_a)
    db = CognitiveToolsDispatcher(root_path=repo_b)
    assert da.dispatch("agent_memory_index", {"text": "zebra insight A"}) == "indexed 1"
    assert db.dispatch("agent_memory_index", {"text": "zebra insight B"}) == "indexed 1"

    def contents(d, args):
        return {r["content"] for r in json.loads(d.dispatch("agent_memory_search", {"query": "zebra", **args}))}

    assert contents(da, {}) == {"zebra insight A"}
    assert contents(db, {}) == {"zebra insight B"}
    assert contents(da, {"all": True}) == {"zebra insight A", "zebra insight B"}
