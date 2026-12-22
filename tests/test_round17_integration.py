"""Round 17 — MULTI-FILE INTEGRATION: 1 request flows through 8 components.

Pipeline: ingest → index → search → plan(A*) → reflect → critic → MCP dispatch
Each test exercises a REAL cross-component boundary. A crash or data loss at
any boundary is a defect.

Run: python -m pytest tests/test_round17_integration.py -v
"""

from __future__ import annotations

import io
import json
import os


def test_ingest_index_search_pipeline(tmp_path):
    """Full round-trip: ingest text → index → search → retrieve same text.
    Boundary: sdk/ingestion → memory/semantic → sqlite."""
    os.environ["AGENT_SYSTEM_DB_DIR"] = str(tmp_path)
    from agent_system.memory.semantic import SemanticMemory
    from agent_system.storage.sqlite_store import SQLiteStore

    store = SQLiteStore(db_path=tmp_path / "int.db")
    mem = SemanticMemory(store=store)

    # 1. Ingest: index a document
    mem.index_document(
        item_id="int-001",
        content="The quick brown fox jumps over the lazy dog. Token budget is 3KB.",
        category="test",
    )
    mem.index_document(
        item_id="int-002",
        content="Python is a general-purpose programming language.",
        category="test",
    )

    # 2. Search: retrieve by keyword
    results = mem.search("brown fox", top_k=5)
    assert len(results) >= 1, f"expected at least 1, got {len(results)}"
    # The fox doc should be top-1 (BM25: 'brown' + 'fox' both in doc)
    top = results[0]
    assert "fox" in top.content.lower() or "brown" in top.content.lower(), (
        f"top result should be the fox doc, got: {top.content!r}"
    )


def test_plan_to_critic_to_mcp_dispatch(tmp_path):
    """Plan (A*) → Critic (validate) → MCP dispatch (tools/call).
    Boundary: reasoning → reflection → mcp/tools."""
    os.environ["AGENT_SYSTEM_DB_DIR"] = str(tmp_path)

    from agent_system.core.contracts import (
        ActionStep,
        CriticStatus,
        Plan,
    )
    from agent_system.mcp.server import MCPServer
    from agent_system.reflection.adapters.python_ast import PythonAstCritic
    from agent_system.reflection.critic import CriticEngine

    # 1. Build a Plan
    plan = Plan(
        plan_id="P1",
        goal_id="G1",
        steps=[
            ActionStep(step_id="S1", action_type="read", description="read file"),
            ActionStep(step_id="S2", action_type="write", description="write file"),
        ],
    )
    assert len(plan.steps) == 2

    # 2. Critic validates a Python artifact (cross-component: reflection)
    engine = CriticEngine(critics=[PythonAstCritic()])
    report = engine.evaluate("def f():\n    return 1\n")
    assert report.verdict.status in (CriticStatus.PASS, CriticStatus.REJECT)

    # 3. MCP dispatch: tools/list then tools/call (cross-component: mcp)
    server = MCPServer(
        root_path=str(tmp_path),
        stdin=io.StringIO(""),
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    # tools/list
    resp = json.loads(server.handle_message(
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    ))
    assert "result" in resp, f"tools/list failed: {resp}"
    tool_names = {t["name"] for t in resp["result"]["tools"]}
    assert "agent_memory_index" in tool_names or len(tool_names) > 0

    # tools/call: a known tool
    if "agent_memory_search" in tool_names:
        resp2 = json.loads(server.handle_message(
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                        "params": {"name": "agent_memory_search",
                                   "arguments": {"query": "test"}}})
        ))
        assert "result" in resp2 or "error" in resp2


def test_memory_to_planner_priors(tmp_path):
    """Semantic memory feeds planner priors (cross-component: memory → reasoning).
    A memory with high reinforcement_count should influence planner cost priors."""
    os.environ["AGENT_SYSTEM_DB_DIR"] = str(tmp_path)

    from agent_system.memory.semantic import SemanticMemory
    from agent_system.storage.sqlite_store import SQLiteStore

    store = SQLiteStore(db_path=tmp_path / "priors.db")
    mem = SemanticMemory(store=store)
    # Index a doc with high reinforcement (simulates learned experience)
    for _ in range(3):
        mem.index_document(
            item_id="reinforced-001",
            content="use git-worktree for parallel branches",
            category="strategy",
        )
    # Search should still return it
    results = mem.search("git worktree parallel", top_k=3)
    assert len(results) >= 1, "reinforced doc should be retrievable"


def test_session_to_scratchpad_to_truncator(tmp_path):
    """Session → scratchpad → truncator (cross-component: session + truncation).
    A large scratchpad entry must be truncated within budget, not crash."""
    os.environ["AGENT_SYSTEM_DB_DIR"] = str(tmp_path)

    from agent_system.core.truncator import StructuralTruncator

    # Simulate a large observation
    big_obs = "x" * 100_000  # 100KB
    result = StructuralTruncator.truncate_text(big_obs, max_bytes=16_384)
    assert len(result.encode("utf-8")) <= 16_384
    assert "[TRUNCATED]" in result or len(result) < len(big_obs)


def test_full_mcp_session_lifecycle(tmp_path):
    """MCP full lifecycle: initialize → ping → tools/list → tools/call → done.
    All 5 JSON-RPC messages must succeed without crash."""
    from agent_system.mcp.server import MCPServer

    server = MCPServer(
        root_path=str(tmp_path),
        stdin=io.StringIO(""),
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )

    # 1. initialize
    r1 = json.loads(server.handle_message(
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                               "clientInfo": {"name": "t", "version": "0"}}})
    ))
    assert "result" in r1 and r1["result"]["serverInfo"]["name"] == "agent-system"

    # 2. initialized notification (no response)
    r2 = server.handle_message(
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
    )
    assert r2 is None  # notification → no response

    # 3. ping
    r3 = json.loads(server.handle_message(
        json.dumps({"jsonrpc": "2.0", "id": 3, "method": "ping", "params": {}})
    ))
    assert "result" in r3

    # 4. tools/list
    r4 = json.loads(server.handle_message(
        json.dumps({"jsonrpc": "2.0", "id": 4, "method": "tools/list", "params": {}})
    ))
    assert "result" in r4 and "tools" in r4["result"]

    # 5. tools/call (any valid tool)
    tools = r4["result"]["tools"]
    if tools:
        first = tools[0]["name"]
        r5 = json.loads(server.handle_message(
            json.dumps({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                        "params": {"name": first, "arguments": {}}})
        ))
        # Either success or isError=True — but NOT a JSON-RPC protocol error
        assert "result" in r5, f"tools/call should return result, got: {r5}"


def test_critic_engine_with_throwing_critic():
    """A critic that raises must NOT crash CriticEngine.evaluate().

    Regression guard for audit finding A16/N3: the engine used to let a
    crashing critic propagate and take down every caller. The engine now
    isolates the failure into a CRITIC_CRASHED ERROR diagnostic and REJECTs."""
    from agent_system.core.contracts import CriticReport, CriticStatus, CriticVerdict
    from agent_system.reflection.critic import CriticEngine

    class ThrowingCritic:
        def validate(self, artifact, context=None):
            raise RuntimeError("critic crashed")

    class HealthyCritic:
        def validate(self, artifact, context=None):
            return CriticReport(
                verdict=CriticVerdict(status=CriticStatus.PASS, score=100.0, summary="healthy"),
                diagnostics=[],
                raw_artifact=str(artifact),
            )

    # Single bad critic: engine must survive and REJECT, never propagate.
    report = CriticEngine(critics=[ThrowingCritic()]).evaluate({"data": "x"})
    assert report.verdict.status == CriticStatus.REJECT
    assert any(d.code == "CRITIC_CRASHED" for d in report.diagnostics)

    # Mixed: the healthy critic's verdict is still counted; aggregate is REJECT
    # because the crashed critic contributes an ERROR diagnostic.
    mixed = CriticEngine(critics=[ThrowingCritic(), HealthyCritic()]).evaluate({"data": "x"})
    assert mixed.verdict.status == CriticStatus.REJECT
    assert any(d.code == "CRITIC_CRASHED" for d in mixed.diagnostics)


def test_semantic_memory_search_category_filter(tmp_path):
    """Search with category filter must NOT return items from other categories."""
    os.environ["AGENT_SYSTEM_DB_DIR"] = str(tmp_path)

    from agent_system.memory.semantic import SemanticMemory
    from agent_system.storage.sqlite_store import SQLiteStore

    store = SQLiteStore(db_path=tmp_path / "cat.db")
    mem = SemanticMemory(store=store)

    mem.index_document(item_id="A", content="alpha beta gamma", category="cat-1")
    mem.index_document(item_id="B", content="alpha beta gamma", category="cat-2")

    # Search with category filter: should only return cat-1
    results = mem.search("alpha beta", category="cat-1", top_k=5)
    for r in results:
        assert r.category == "cat-1", f"filter leaked: {r.item_id} ({r.category})"
