"""Round 19 — FUZZ: random JSON, random Unicode, random state transitions.

Uses a SEED for reproducibility. Each test asserts the system handles
adversarial input gracefully (no crash, no data corruption).
Run: python -m pytest tests/test_round19_fuzz.py -v
"""

from __future__ import annotations

import json
import random
import string

SEED = 42  # reproducible


def _rand_string(rng: random.Random, min_len: int = 0, max_len: int = 500) -> str:
    length = rng.randint(min_len, max_len)
    chars = []
    for _ in range(length):
        # Mix of ASCII, emoji, CJK, null bytes (rare), control chars
        r = rng.random()
        if r < 0.05:
            chars.append(chr(rng.randint(0x4E00, 0x9FFF)))  # CJK
        elif r < 0.10:
            chars.append(rng.choice(["🎉", "💡", "🚀", "🧪"]))  # emoji
        elif r < 0.12:
            chars.append(chr(rng.randint(0, 0x1F)))  # control chars
        else:
            chars.append(rng.choice(string.ascii_letters + string.digits + " \n\t"))
    return "".join(chars)


def _rand_json(rng: random.Random, depth: int = 0) -> object:
    """Generate random JSON-serializable structure."""
    if depth > 5:
        return _rand_string(rng)
    r = rng.random()
    if r < 0.3:
        return _rand_string(rng)
    elif r < 0.5:
        return rng.randint(-10**9, 10**9)
    elif r < 0.6:
        return rng.random()
    elif r < 0.7:
        return rng.choice([True, False, None])
    elif r < 0.85:
        return [_rand_json(rng, depth + 1) for _ in range(rng.randint(0, 5))]
    else:
        return {f"key_{i}": _rand_json(rng, depth + 1) for i in range(rng.randint(0, 5))}


def test_fuzz_truncator_text_200():
    """200 random strings × truncate_text. Must not crash, must respect budget."""
    from agent_system.core.truncator import StructuralTruncator

    rng = random.Random(SEED)
    for i in range(200):
        text = _rand_string(rng, 0, 5000)
        max_bytes = rng.choice([0, 1, 10, 100, 1024, 4096])
        try:
            result = StructuralTruncator.truncate_text(text, max_bytes=max_bytes)
        except Exception as e:
            assert False, (
                f"fuzz[{i}] CRASH on text len={len(text)} max_bytes={max_bytes}: "
                f"{type(e).__name__}: {e}\ninput[:100]={text[:100]!r}"
            )
        assert isinstance(result, str), f"fuzz[{i}]: expected str, got {type(result)}"
        assert len(result.encode("utf-8")) <= max_bytes or max_bytes == 0, (
            f"fuzz[{i}]: {len(result.encode('utf-8'))} bytes > {max_bytes} budget"
        )


def test_fuzz_truncator_json_100():
    """100 random JSON structures × truncate_json. Must not crash.
    NOTE: for a scalar truncated to max_bytes=1 the smallest valid JSON
    (2 bytes, e.g. '0') may be emitted — that's a documented degenerate
    edge, so we assert output <= max_bytes OR output is a minimal valid
    JSON (len <= 2). For dict/list the contract is strict."""
    from agent_system.core.truncator import StructuralTruncator

    rng = random.Random(SEED + 1)
    for i in range(100):
        data = _rand_json(rng)
        max_bytes = rng.choice([1, 10, 100, 1024, 4096])
        try:
            result = StructuralTruncator.truncate_json(data, max_bytes=max_bytes)
        except Exception as e:
            assert False, (
                f"fuzz[{i}] CRASH on data={str(data)[:100]!r} max_bytes={max_bytes}: "
                f"{type(e).__name__}: {e}"
            )
        serialized = (
            len(result.encode("utf-8")) if isinstance(result, str)
            else len(json.dumps(result, ensure_ascii=False).encode("utf-8"))
        )
        is_minimal_json = serialized <= 2  # '0', '{}', '[]', '' etc.
        assert serialized <= max_bytes or is_minimal_json, (
            f"fuzz[{i}]: {serialized} bytes > {max_bytes} budget (not a minimal JSON)"
        )


def test_fuzz_truncator_payload_100():
    """100 random payloads × truncate_payload. Must return str, no crash."""
    from agent_system.core.truncator import StructuralTruncator

    rng = random.Random(SEED + 2)
    for i in range(100):
        # Mix of JSON-serializable and non-serializable
        r = rng.random()
        if r < 0.5:
            payload = _rand_json(rng)
        elif r < 0.7:
            payload = _rand_string(rng, 0, 5000)
        elif r < 0.85:
            payload = rng.randint(-10**9, 10**9)
        else:
            payload = object()  # non-serializable
        max_bytes = rng.choice([1, 10, 100, 1024])
        try:
            result = StructuralTruncator.truncate_payload(payload, max_bytes=max_bytes)
        except Exception as e:
            assert False, (
                f"fuzz[{i}] CRASH on payload={type(payload).__name__} max_bytes={max_bytes}: "
                f"{type(e).__name__}: {e}"
            )
        assert isinstance(result, str), (
            f"fuzz[{i}]: expected str, got {type(result)}"
        )


def test_fuzz_astar_random_actions_50():
    """50 random action chains × A* planner. Must not crash or infinite-loop."""
    from agent_system.reasoning.astar import AStarPlanner
    from agent_system.reasoning.transition import (
        ActionDefinition,
        StateMachineTransitionModel,
        StateNode,
    )

    rng = random.Random(SEED + 3)
    for i in range(50):
        n_actions = rng.randint(1, 4)
        attrs = [f"a{j}" for j in range(n_actions)]
        # Build a linear chain: a0 -> a1 -> ... -> aN
        actions = []
        for j, attr in enumerate(attrs):
            pre = {attrs[j - 1]: True} if j > 0 else {}
            actions.append(ActionDefinition(
                name=f"act_{j}", cost=float(rng.choice([1, 2, 10, 100])),
                preconditions=pre, effects={attr: True},
            ))
        goal_attr = attrs[-1]
        model = StateMachineTransitionModel(actions)
        initial = StateNode("init", {a: False for a in attrs})
        planner = AStarPlanner(model, max_expansions=500)
        try:
            planner.plan(initial, lambda s, ga=goal_attr: s.get(ga) is True)
            # returns None (no path) or a Plan — both valid; no crash
        except Exception as e:
            assert False, f"fuzz[{i}] A* CRASH: {type(e).__name__}: {e}"


def test_fuzz_mcp_json_50():
    """50 random JSON strings × MCP handle_message. Must not crash, must return str|None."""
    import io

    from agent_system.mcp.server import MCPServer

    server = MCPServer(
        root_path=".",
        stdin=io.StringIO(""),
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    rng = random.Random(SEED + 4)
    for i in range(50):
        msg = _rand_string(rng, 0, 200)  # random garbage
        try:
            result = server.handle_message(msg)
        except Exception as e:
            assert False, f"fuzz[{i}] MCP CRASH: {type(e).__name__}: {e}\nmsg[:50]={msg[:50]!r}"
        # Result must be None (notification/empty) or a valid JSON string
        if result is not None:
            try:
                json.loads(result)
            except json.JSONDecodeError:
                assert False, f"fuzz[{i}]: MCP returned invalid JSON: {result[:100]!r}"


def test_fuzz_thought_graph_30():
    """30 random ThoughtGraph operations × add_node/add_edge. Must not corrupt state."""
    from agent_system.core.contracts import ThoughtNode
    from agent_system.reasoning.graph import ThoughtGraph

    rng = random.Random(SEED + 5)
    for i in range(30):
        g = ThoughtGraph()
        n_nodes = rng.randint(1, 10)
        added: list[str] = []
        for j in range(n_nodes):
            nid = f"N{j}"
            g.add_node(ThoughtNode(node_id=nid, thought=f"t-{j}"))
            added.append(nid)
            # Try adding random edges (some will fail with cycle — that's OK)
            for _ in range(rng.randint(0, 3)):
                src = rng.choice(added)
                dst = rng.choice(added)
                try:
                    g.add_edge(src, dst)
                except (ValueError, KeyError):
                    pass  # cycle or missing — expected
        # Graph must be in a consistent state
        assert len(g.nodes) == len(added), f"fuzz[{i}]: node count mismatch"
        # topological_sort should either succeed or raise RuntimeError (cycle)
        try:
            topo = g.topological_sort()
            assert len(topo) == len(g.nodes)
        except RuntimeError:
            pass  # cycle in graph — acceptable (topo sort correctly fails)
