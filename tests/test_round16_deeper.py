"""Round 16 — DEEPER adversarial audit (subsystems not read in Rounds 1-15).

Targets:
- ThoughtGraph (reasoning/graph.py) — 0 tests across all 15 rounds
- CriticEngine with 0 critics → ZeroDivisionError candidate
- StructuralTruncator edge cases (tiny budgets, deep nesting, huge dicts)
- MCP JSON-RPC parser (malformed JSON, wrong types)
- CriticReport.is_passed boundary (score=79.9, status=PASS)

Each test asserts CORRECT behavior. FAILED => real defect.
Run: python -m pytest tests/test_round16_deeper.py -v
"""

from __future__ import annotations

import json
import threading

# ── ThoughtGraph ──────────────────────────────────────────────────────────

def test_graph_basic_dag_construction():
    """A→B, A→C, B→D: valid DAG. topological_sort must return 4 nodes."""
    from agent_system.core.contracts import ThoughtNode
    from agent_system.reasoning.graph import ThoughtGraph

    g = ThoughtGraph()
    for nid in ["A", "B", "C", "D"]:
        g.add_node(ThoughtNode(node_id=nid, thought=f"thought-{nid}"))
    g.add_edge("A", "B")
    g.add_edge("A", "C")
    g.add_edge("B", "D")

    topo = g.topological_sort()
    assert len(topo) == 4, f"expected 4 nodes, got {len(topo)}"
    ids = {n.node_id for n in topo}
    assert ids == {"A", "B", "C", "D"}
    # A must come before B and C; B must come before D
    pos = {n.node_id: i for i, n in enumerate(topo)}
    assert pos["A"] < pos["B"], "A must precede B"
    assert pos["A"] < pos["C"], "A must precede C"
    assert pos["B"] < pos["D"], "B must precede D"


def test_graph_self_loop_rejected():
    """Self-loop must raise ValueError."""
    from agent_system.core.contracts import ThoughtNode
    from agent_system.reasoning.graph import ThoughtGraph

    g = ThoughtGraph()
    g.add_node(ThoughtNode(node_id="X", thought="x"))
    try:
        g.add_edge("X", "X")
        assert False, "self-loop should raise ValueError"
    except ValueError as e:
        assert "self-loop" in str(e).lower() or "cycle" in str(e).lower()


def test_graph_two_node_cycle_rejected():
    """A→B then B→A must raise ValueError (cycle)."""
    from agent_system.core.contracts import ThoughtNode
    from agent_system.reasoning.graph import ThoughtGraph

    g = ThoughtGraph()
    for nid in ["A", "B"]:
        g.add_node(ThoughtNode(node_id=nid, thought=nid))
    g.add_edge("A", "B")
    try:
        g.add_edge("B", "A")
        assert False, "2-cycle should raise ValueError"
    except ValueError:
        pass  # correct


def test_graph_three_node_cycle_rejected():
    """A→B, B→C, then C→A must raise ValueError."""
    from agent_system.core.contracts import ThoughtNode
    from agent_system.reasoning.graph import ThoughtGraph

    g = ThoughtGraph()
    for nid in ["A", "B", "C"]:
        g.add_node(ThoughtNode(node_id=nid, thought=nid))
    g.add_edge("A", "B")
    g.add_edge("B", "C")
    try:
        g.add_edge("C", "A")
        assert False, "3-cycle should raise ValueError"
    except ValueError:
        pass  # correct


def test_graph_duplicate_node_rejected():
    """Adding a node with an existing node_id must raise ValueError."""
    from agent_system.core.contracts import ThoughtNode
    from agent_system.reasoning.graph import ThoughtGraph

    g = ThoughtGraph()
    g.add_node(ThoughtNode(node_id="X", thought="x"))
    try:
        g.add_node(ThoughtNode(node_id="X", thought="x2"))
        assert False, "duplicate node should raise ValueError"
    except ValueError:
        pass  # correct


def test_graph_orphan_parent_rejected():
    """Child referencing a parent that doesn't exist must raise KeyError."""
    from agent_system.core.contracts import ThoughtNode
    from agent_system.reasoning.graph import ThoughtGraph

    g = ThoughtGraph()
    try:
        g.add_node(ThoughtNode(node_id="B", thought="b", parent_ids=["GHOST"]))
        assert False, "orphan parent should raise KeyError"
    except KeyError:
        pass  # correct


def test_graph_prune_subgraph_removes_descendants():
    """Pruning B in A→B→D must remove B and D, keep A and C."""
    from agent_system.core.contracts import ThoughtNode
    from agent_system.reasoning.graph import ThoughtGraph

    g = ThoughtGraph()
    for nid in ["A", "B", "C", "D"]:
        g.add_node(ThoughtNode(node_id=nid, thought=nid))
    g.add_edge("A", "B")
    g.add_edge("A", "C")
    g.add_edge("B", "D")

    g.prune_subgraph("B")
    remaining = set(g.nodes.keys())
    assert "B" not in remaining, "B should be pruned"
    assert "D" not in remaining, "D (descendant of B) should be pruned"
    assert "A" in remaining, "A should remain"
    assert "C" in remaining, "C should remain"
    # A's children should no longer include B
    assert "B" not in g.nodes["A"].children_ids


def test_graph_prune_unknown_node_no_crash():
    """Pruning a node that doesn't exist must not crash."""
    from agent_system.reasoning.graph import ThoughtGraph

    g = ThoughtGraph()
    from agent_system.core.contracts import ThoughtNode
    g.add_node(ThoughtNode(node_id="A", thought="a"))
    g.prune_subgraph("GHOST")  # must not raise
    assert "A" in g.nodes


def test_graph_from_dict_roundtrip():
    """to_dict → from_dict must preserve nodes and edges."""
    from agent_system.core.contracts import ThoughtNode
    from agent_system.reasoning.graph import ThoughtGraph

    g = ThoughtGraph()
    for nid in ["A", "B", "C"]:
        g.add_node(ThoughtNode(node_id=nid, thought=f"t-{nid}", score=1.5))
    g.add_edge("A", "B")
    g.add_edge("A", "C")

    data = g.to_dict()
    g2 = ThoughtGraph.from_dict(data)
    assert set(g2.nodes.keys()) == {"A", "B", "C"}
    assert len(g2.nodes["B"].parent_ids) == 1
    assert "A" in g2.nodes["B"].parent_ids


def test_graph_get_roots_and_terminals():
    """In A→B→C: root=A, terminal=C."""
    from agent_system.core.contracts import ThoughtNode
    from agent_system.reasoning.graph import ThoughtGraph

    g = ThoughtGraph()
    for nid in ["A", "B", "C"]:
        g.add_node(ThoughtNode(node_id=nid, thought=nid))
    g.add_edge("A", "B")
    g.add_edge("B", "C")

    roots = {n.node_id for n in g.get_roots()}
    terminals = {n.node_id for n in g.get_terminals()}
    assert roots == {"A"}, f"roots should be {{A}}, got {roots}"
    assert terminals == {"C"}, f"terminals should be {{C}}, got {terminals}"


# ── CriticEngine: 0 critics → ZeroDivisionError ──────────────────────────

def test_critic_engine_zero_critics_no_crash():
    """CriticEngine with no critics + evaluate() must not ZeroDivisionError.
    Currently: sum([]) / len([]) → ZeroDivisionError (line 132 critic.py).
    Correct behavior: return a PASS/REJECT report with score 0 or 100,
    or raise a clear ValueError, NOT crash with ZeroDivisionError."""
    from agent_system.core.contracts import CriticStatus
    from agent_system.reflection.critic import CriticEngine

    engine = CriticEngine(critics=[])
    try:
        report = engine.evaluate({"data": "x"})
        # If it doesn't crash, it should return a valid report
        assert hasattr(report, "verdict"), "must return a CriticReport"
        assert report.verdict.status in (CriticStatus.PASS, CriticStatus.REJECT)
    except ZeroDivisionError:
        assert False, "ZeroDivisionError: CriticEngine crashes with 0 critics"
    except ValueError:
        pass  # acceptable: clear error instead of crash


# ── StructuralTruncator edge cases ───────────────────────────────────────

def test_truncator_text_max_bytes_1():
    """max_bytes=1: must return a string of ≤1 byte, no crash."""
    from agent_system.core.truncator import StructuralTruncator

    result = StructuralTruncator.truncate_text("hello world", max_bytes=1)
    assert len(result.encode("utf-8")) <= 1, f"exceeds 1 byte: {len(result.encode('utf-8'))}"


def test_truncator_text_max_bytes_0():
    """max_bytes=0: must return empty string, no crash."""
    from agent_system.core.truncator import StructuralTruncator

    result = StructuralTruncator.truncate_text("hello", max_bytes=0)
    assert result == "", f"expected empty, got {result!r}"


def test_truncator_json_500_keys():
    """500-key dict must be truncated without crash or exceeding budget."""
    from agent_system.core.truncator import StructuralTruncator

    data = {f"key_{i:04d}": "value_" + "x" * 20 for i in range(500)}
    result = StructuralTruncator.truncate_json(data, max_bytes=3072)
    # Must be valid JSON-serializable
    serialized = len(__import__("json").dumps(result, ensure_ascii=False).encode("utf-8"))
    assert serialized <= 3072, f"exceeds budget: {serialized}"


def test_truncator_json_deep_nesting_20():
    """20-level nested structure must not crash (recursion-safe)."""
    from agent_system.core.truncator import StructuralTruncator

    deep = {"k": "v" * 100}
    for _ in range(20):
        deep = {"nested": deep}

    result = StructuralTruncator.truncate_json(deep, max_bytes=1024)
    serialized = len(__import__("json").dumps(result, ensure_ascii=False).encode("utf-8"))
    assert serialized <= 1024, f"exceeds budget: {serialized}"


def test_truncator_chars_zero_budget():
    """truncate_chars with max_chars=0 must return empty string."""
    from agent_system.core.truncator import StructuralTruncator

    result = StructuralTruncator.truncate_chars("hello world", max_chars=0)
    assert result == "", f"expected empty, got {result!r}"


def test_truncator_payload_non_serializable():
    """truncate_payload with a non-JSON-serializable object must not crash."""
    from agent_system.core.truncator import StructuralTruncator

    class Unserializable:
        pass

    result = StructuralTruncator.truncate_payload(Unserializable(), max_bytes=1024)
    assert isinstance(result, str), f"expected str, got {type(result)}"


def test_truncator_unicode_emoji_boundary():
    """UTF-8 emoji (4-byte chars) must not produce broken multibyte sequences."""
    from agent_system.core.truncator import StructuralTruncator

    # 1000 emojis × 4 bytes each = 4000 bytes
    text = "🎉" * 1000
    result = StructuralTruncator.truncate_text(text, max_bytes=100)
    # Must be valid UTF-8 (no broken sequences)
    encoded = result.encode("utf-8")
    try:
        encoded.decode("utf-8")  # must not raise (no broken multibyte)
        assert len(encoded) <= 100
    except UnicodeDecodeError:
        assert False, "truncation produced broken UTF-8 sequence"


# ── MCP JSON-RPC parser ──────────────────────────────────────────────────

def test_mcp_malformed_json():
    """Malformed JSON must return a parse error (code -32700), not crash."""
    import io

    from agent_system.mcp.server import MCPServer

    server = MCPServer(
        root_path=".",
        stdin=io.StringIO(""),
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    result = server.handle_message("{bad json here")
    assert result is not None, "must return an error response"
    parsed = json.loads(result)
    assert "error" in parsed, f"expected error, got {parsed}"
    assert parsed["error"]["code"] == -32700, f"expected -32700, got {parsed['error']['code']}"


def test_mcp_json_array_not_object():
    """JSON array (not object) must return Invalid Request (-32600)."""
    import io

    from agent_system.mcp.server import MCPServer

    server = MCPServer(
        root_path=".",
        stdin=io.StringIO(""),
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    result = server.handle_message('[1, 2, 3]')
    assert result is not None
    parsed = json.loads(result)
    assert "error" in parsed
    assert parsed["error"]["code"] == -32600


def test_mcp_empty_string():
    """Empty string must return None (no response for empty input)."""
    import io

    from agent_system.mcp.server import MCPServer

    server = MCPServer(
        root_path=".",
        stdin=io.StringIO(""),
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    assert server.handle_message("") is None
    assert server.handle_message("   ") is None  # whitespace only


def test_mcp_unknown_method():
    """Unknown method must return a method-not-found error, not crash."""
    import io

    from agent_system.mcp.server import MCPServer

    server = MCPServer(
        root_path=".",
        stdin=io.StringIO(""),
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    msg = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "nonexistent_method", "params": {}})
    result = server.handle_message(msg)
    assert result is not None
    parsed = json.loads(result)
    assert "error" in parsed, f"expected error for unknown method, got {parsed}"


def test_mcp_notification_no_id():
    """Notification (no 'id') must not produce a response (None)."""
    import io

    from agent_system.mcp.server import MCPServer

    server = MCPServer(
        root_path=".",
        stdin=io.StringIO(""),
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    # A valid notification: initialize (no id)
    msg = json.dumps({"jsonrpc": "2.0", "method": "initialize", "params": {
        "protocolVersion": "2024-11-05",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0.1"},
    }})
    result = server.handle_message(msg)
    # Notifications should return None (no response)
    assert result is None, f"notification should return None, got {result}"


# ── CriticReport.is_passed boundary ──────────────────────────────────────

def test_is_passed_score_79_9_pass_status():
    """score=79.9 with PASS status: is_passed must be False (threshold is 80.0)."""
    from agent_system.core.contracts import CriticReport, CriticStatus, CriticVerdict

    report = CriticReport(
        verdict=CriticVerdict(status=CriticStatus.PASS, score=79.9, summary="edge"),
    )
    assert report.is_passed is False, "79.9 < 80.0 must be is_passed=False"


def test_is_passed_score_80_0_pass_status():
    """score=80.0 with PASS status: is_passed must be True (inclusive threshold)."""
    from agent_system.core.contracts import CriticReport, CriticStatus, CriticVerdict

    report = CriticReport(
        verdict=CriticVerdict(status=CriticStatus.PASS, score=80.0, summary="edge"),
    )
    assert report.is_passed is True, "80.0 >= 80.0 must be is_passed=True"


def test_is_passed_score_100_reject_status():
    """score=100 with REJECT status: is_passed must be False (status gate)."""
    from agent_system.core.contracts import CriticReport, CriticStatus, CriticVerdict

    report = CriticReport(
        verdict=CriticVerdict(status=CriticStatus.REJECT, score=100.0, summary="edge"),
    )
    assert report.is_passed is False, "REJECT status must be is_passed=False"


# ── SemanticMemory concurrency ──────────────────────────────────────────

def test_semantic_memory_concurrent_add_search(tmp_path):
    """4 threads adding items concurrently. Must not crash.
    index_document(item_id, content, category) is the write API."""
    import os
    os.environ["AGENT_SYSTEM_DB_DIR"] = str(tmp_path)

    from agent_system.memory.semantic import SemanticMemory
    from agent_system.storage.sqlite_store import SQLiteStore

    store = SQLiteStore(db_path=tmp_path / "conc.db")
    mem = SemanticMemory(store=store)

    errors: list[Exception] = []

    def add(i: int):
        try:
            mem.index_document(
                item_id=f"conc-{i}",
                content=f"concurrent item {i} unique-word-{i}",
                category="test",
            )
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=add, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert not errors, f"concurrent add errors: {errors}"
    # At least 1 item must be retrievable (dedup may merge identical content,
    # but our contents are unique per i).
    results = mem.search("concurrent item", top_k=10)
    assert len(results) >= 1, f"expected at least 1 result, got {len(results)}"
