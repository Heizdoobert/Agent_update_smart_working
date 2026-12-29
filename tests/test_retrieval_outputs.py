"""Every retrieval output (CLI and MCP) obeys the item/payload caps; Deep only on explicit request."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_system.cli.main import main
from agent_system.core.truncator import ContextBudget
from agent_system.mcp.tools import CognitiveToolsDispatcher
from agent_system.memory import embedder
from agent_system.memory.episodic import EpisodicMemory
from agent_system.memory.graph import rebuild_graph
from agent_system.memory.semantic import SemanticMemory, checkout_of
from agent_system.storage.sqlite_store import SQLiteStore

ITEM, PAYLOAD = ContextBudget.RETRIEVAL_ITEM_BYTES, ContextBudget.RETRIEVAL_PAYLOAD_BYTES
# multi-byte, and JSON escapes that inflate
BIG = 'zebra "đường"\\\n\x01 ```\n' * 600


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SQLiteStore:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path / "db"))
    monkeypatch.setenv("AGENT_SYSTEM_NO_EMBED", "1")
    monkeypatch.chdir(tmp_path)
    store = SQLiteStore()
    memory = SemanticMemory(store=store)
    for i in range(12):
        memory.index_document(f"doc-{i}", f"item {i} {BIG}", metadata={"checkout": checkout_of(tmp_path)})
    EpisodicMemory(store=store, checkout=checkout_of(tmp_path)).record_recipe("K", BIG)
    return store


def _nested_bytes(item: Any) -> int:
    """Bytes of one item as written inside an indented array."""
    return len(json.dumps([item], indent=2, ensure_ascii=False).encode()) - len("[\n\n]")


@pytest.mark.parametrize("flags", [[], ["--deep"]])
def test_cli_search_is_capped(db: SQLiteStore, capsys: pytest.CaptureFixture[str], flags: list[str]) -> None:
    assert main(["memory", "search", "--query", "zebra", "--top-k", "50", "--expand-parents", *flags]) == 0
    out = capsys.readouterr().out
    rows = json.loads(out)
    assert len(rows) == 12 and len({r["id"] for r in rows}) == 12  # all fit: top-k is not clamped
    assert len(out.encode()) <= PAYLOAD
    assert all(_nested_bytes(r) <= ITEM for r in rows)


def test_cli_recipe_get_is_capped(db: SQLiteStore, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["memory", "recipe-get", "--key", "K"]) == 0
    out = capsys.readouterr().out
    assert json.loads(out)["issue_key"] == "K"
    assert len(out.encode()) <= ITEM


@pytest.mark.parametrize("deep", [False, True])
def test_mcp_outputs_are_capped(db: SQLiteStore, deep: bool) -> None:
    server = CognitiveToolsDispatcher(root_path=".")
    search = server.dispatch("agent_memory_search", {"query": "zebra", "top_k": 10, "deep": deep, "expand_parents": True})
    context = server.dispatch("agent_context_prepare", {"goal": "zebra", "deep": deep})
    for text, rows in ((search, json.loads(search)), (context, json.loads(context)["memories"])):
        assert len(text.encode()) <= PAYLOAD
        assert rows and all(len(json.dumps(r, ensure_ascii=False).encode()) <= ITEM for r in rows)
    assert len(json.loads(search)) == 10
    assert len(server.dispatch("agent_memory_recipe_get", {"key": "K"}).encode()) <= ITEM


def test_outputs_are_sandwiched_once(db: SQLiteStore, capsys: pytest.CaptureFixture[str]) -> None:
    ranked = [r.item_id for r in SemanticMemory(store=db).search("zebra", top_k=5, max_bytes=10**9)]
    want = [ranked[0], *ranked[2:], ranked[1]]
    assert main(["memory", "search", "--query", "zebra", "--top-k", "5"]) == 0
    assert [r["id"] for r in json.loads(capsys.readouterr().out)] == want
    server = CognitiveToolsDispatcher(root_path=".")
    assert [r["item_id"] for r in json.loads(server.dispatch("agent_memory_search", {"query": "zebra"}))] == want


@pytest.mark.parametrize(("extra", "deep"), [({}, False), ({"deep": "true"}, False), ({"deep": True}, True)])
def test_deep_only_by_explicit_parameter(
    db: SQLiteStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], extra: dict[str, Any], deep: bool
) -> None:
    seen: list[bool] = []

    def spy(self: SemanticMemory, query: str, **kw: Any) -> list[Any]:
        seen.append(kw.get("deep", False))
        return []

    monkeypatch.setattr(SemanticMemory, "search", spy)
    server = CognitiveToolsDispatcher(root_path=".")
    server.dispatch("agent_memory_search", {"query": "zebra", **extra})
    server.dispatch("agent_context_prepare", {"goal": "zebra", **extra})
    main(["memory", "search", "--query", "zebra", *(["--deep"] if deep else [])])
    assert seen == [deep] * 3


def test_deep_neighbours_are_capped_too(db: SQLiteStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """With a real graph, Deep appends neighbours beyond top_k: cut further, none dropped."""
    pytest.importorskip("numpy")
    # pairwise cosine 0.8: over the edge floor, under the dedup merge
    def embed(texts: list[str], query: bool = False) -> list[list[float]]:
        return [[1.0, *(0.5 if str(i) == t.split()[1] else 0.0 for i in range(100, 124))] if t.startswith("node")
                else [1.0, *[0.0] * 24] for t in texts]

    monkeypatch.setattr(embedder, "embed", embed)
    memory = SemanticMemory(store=db)
    for i in range(100, 124):
        memory.index_document(f"node-{i}", f"node {i} {BIG}", category="graph", metadata={"checkout": "c"})
    assert rebuild_graph(db)[1] > 0

    argv = ["memory", "search", "--query", "zebra", "--category", "graph", "--top-k", "3"]
    assert main(argv) == 0
    fast = json.loads(capsys.readouterr().out)
    assert main([*argv, "--deep"]) == 0
    out = capsys.readouterr().out
    rows = json.loads(out)
    assert len(fast) == 3 < len(rows) and {r["id"] for r in fast} < {r["id"] for r in rows}
    assert len(out.encode()) <= PAYLOAD and all(_nested_bytes(r) <= ITEM for r in rows)
    server = CognitiveToolsDispatcher(root_path=".")
    args = {"query": "zebra", "category": "graph", "top_k": 3, "deep": True, "expand_parents": True}
    text = server.dispatch("agent_memory_search", args)
    assert len(json.loads(text)) > 3 and len(text.encode()) <= PAYLOAD
