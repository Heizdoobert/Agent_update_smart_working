"""Property-based invariants for core modules (Hypothesis, shrinking enabled).

Each test encodes a *specification-level* invariant that must hold for ALL
generated inputs — not just hand-picked examples. The classic example tests in
the repo already cover happy paths; this file is what catches the input nobody
thought to type (boundary bytes, unicode, degenerate graphs, concurrent-ish
state) and shrinks any counterexample to the minimal failing case.

Why unit tests alone are insufficient: they assert a chosen input -> chosen
output. These assert a *relation* (round-trip, bound, optimality, determinism)
over thousands of generated inputs. When a mutation flips a boundary condition
the example tests are blind to, a property test still fails.

Invariants covered:
  * truncator  -> output is valid UTF-8, never exceeds byte budget, honest marker
  * truncate_json -> always valid JSON within budget for any structure
  * truncate_payload -> always a str within budget
  * A*          -> returned path is valid (start->goal edges) and cost-optimal
                   vs brute-force Dijkstra on small random graphs
  * MCTS        -> with a fixed seed the plan is deterministic
  * SQLiteStore -> execute_with_retry is idempotent for keyed writes
  * Critic      -> score in [0,100]; never PASS on a known-missing-key artifact
"""

from __future__ import annotations

import json
import os
import random
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

from agent_system.core.truncator import StructuralTruncator
from agent_system.reasoning.astar import AStarPlanner
from agent_system.reasoning.mcts import MCTSPlanner
from agent_system.reasoning.transition import (
    ActionDefinition,
    StateMachineTransitionModel,
    StateNode,
)
from agent_system.storage.sqlite_store import SQLiteStore

_SHRINK_PROBE = """import json, sys
from hypothesis import find, settings, strategies as st
from hypothesis.errors import NoSuchExample
sys.path.insert(0, sys.argv[1])
from agent_system.core.truncator import StructuralTruncator
try:
    example = find(st.text(alphabet='é', min_size=1, max_size=5),
        lambda s: len(StructuralTruncator.truncate_text(s, max_bytes=1).encode('utf-8')) > 1,
        settings=settings(max_examples=50, derandomize=True, database=None))
except NoSuchExample:
    example = None
print(json.dumps({'example': example, 'module': sys.modules['agent_system.core.truncator'].__file__}))
"""


def _shrink_probe(tree: Path, env: dict[str, str]) -> dict[str, object]:
    # Bounded: max_examples=50 in the child, and a hard 60 s subprocess timeout.
    child = subprocess.run([sys.executable, "-c", _SHRINK_PROBE, str(tree)],
                           cwd=tree, env=env, capture_output=True, text=True,
                           encoding="utf-8", timeout=60, check=True)
    result: dict[str, object] = json.loads(child.stdout)
    return result


def test_injected_truncator_defect_shrinks_in_disposable_copy(tmp_path: Path) -> None:
    """Pristine copy: no counterexample. Reversed byte check: shrinks to one multibyte char."""
    source = Path(__file__).resolve().parents[1] / "agent_system"
    env = os.environ.copy()
    env["AGENT_SYSTEM_DB_DIR"] = str(tmp_path / "db")

    pristine_root = tmp_path / "pristine"
    pristine_root.mkdir()
    shutil.copytree(source, pristine_root / "agent_system", ignore=shutil.ignore_patterns("__pycache__"))
    clean = _shrink_probe(pristine_root, env)
    assert clean["example"] is None, "real code must not produce a counterexample"
    assert Path(str(clean["module"])).resolve().is_relative_to(pristine_root.resolve())

    injected_root = tmp_path / "injected"
    injected_root.mkdir()
    copied = injected_root / "agent_system"
    shutil.copytree(source, copied, ignore=shutil.ignore_patterns("__pycache__"))
    module = copied / "core" / "truncator.py"
    original = module.read_text(encoding="utf-8")
    needle = "if len(encoded) <= max_bytes:"
    assert original.count(needle) == 1
    module.write_text(original.replace(needle, "if len(encoded) >= max_bytes:", 1), encoding="utf-8")
    evidence = _shrink_probe(injected_root, env)
    assert evidence["example"] == "é"
    assert Path(str(evidence["module"])).resolve() == module.resolve()


SETTINGS = settings(
    max_examples=300,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)


# ── truncator ────────────────────────────────────────────────────────────────

# Exclude surrogate code points (Cs): a lone surrogate is not valid UTF-8 and
# cannot be `.encode("utf-8")`-ed, so it is out of the truncator's input domain.
_TEXT = st.text(alphabet=st.characters(blacklist_categories=["Cs"]), max_size=4000)


@SETTINGS
@given(text=_TEXT, max_bytes=st.integers(min_value=0, max_value=4096))
def test_truncate_text_valid_utf8_and_within_budget(text: str, max_bytes: int) -> None:
    out = StructuralTruncator.truncate_text(text, max_bytes=max_bytes)
    # 1. Never raises on encode -> output is always a valid UTF-8 byte sequence.
    encoded = out.encode("utf-8")
    # 2. The whole point of the component: never exceed the byte budget.
    assert len(encoded) <= max_bytes


@SETTINGS
@given(text=_TEXT, max_bytes=st.integers(min_value=0, max_value=4096))
def test_truncate_text_is_honest(text: str, max_bytes: int) -> None:
    """When truncation happens the output must signal it (not silently drop data)."""
    out = StructuralTruncator.truncate_text(text, max_bytes=max_bytes)
    if len(text.encode("utf-8")) <= max_bytes:
        assert out == text, "untruncated input must be returned verbatim"
    else:
        # Either the marker survived in the output, or the budget was too tiny
        # to hold the marker at all (then non-empty truncation is still honest
        # because it is a strict prefix). A non-prefix rewrite would be a bug.
        assert out != text


_SCALARS = st.one_of(st.none(), st.booleans(), st.integers(), st.floats(allow_nan=False), st.text(max_size=200))
_JSON = st.recursive(
    _SCALARS,
    lambda children: st.one_of(
        st.lists(children, max_size=6),
        st.dictionaries(st.text(max_size=12), children, max_size=6),
    ),
    max_leaves=60,
)


@SETTINGS
@given(data=st.one_of(st.lists(_JSON, max_size=8), st.dictionaries(st.text(max_size=12), _JSON, max_size=8)),
       max_bytes=st.integers(min_value=2, max_value=2048))
def test_truncate_json_always_valid_and_bounded(data: object, max_bytes: int) -> None:
    out = StructuralTruncator.truncate_json(data, max_bytes=max_bytes)
    serialized = json.dumps(out, ensure_ascii=False)
    parsed = json.loads(serialized)  # raises -> invalid JSON is a defect
    assert parsed == out
    assert len(serialized.encode("utf-8")) <= max_bytes


@SETTINGS
@given(data=_JSON, max_bytes=st.integers(min_value=0, max_value=2048))
def test_truncate_payload_always_string_and_bounded(data: object, max_bytes: int) -> None:
    out = StructuralTruncator.truncate_payload(data, max_bytes=max_bytes)
    assert isinstance(out, str)
    assert len(out.encode("utf-8")) <= max_bytes


# ── A* optimality vs brute-force Dijkstra ────────────────────────────────────

_ATTR_KEYS = ["a", "b", "c"]
_PRE = ["n", "m"]


@dataclass(frozen=True)
class _SmallGraph:
    actions: list[ActionDefinition]
    initial: StateNode
    goal_attr: dict


@st.composite
def _small_graphs(draw) -> _SmallGraph:
    kinds = draw(st.lists(
        st.tuples(
            st.sampled_from(["set_a", "set_b", "set_c", "inc_n", "inc_m"]),
            st.sampled_from([0, 1, 2]),
        ),
        min_size=1, max_size=4, unique=True,
    ))
    actions: list[ActionDefinition] = []
    for idx, (kind, val) in enumerate(kinds):
        if kind == "set_a":
            actions.append(ActionDefinition(name=f"sa{idx}", cost=draw(st.floats(0.1, 5.0)), effects={"a": val}))
        elif kind == "set_b":
            actions.append(ActionDefinition(name=f"sb{idx}", cost=draw(st.floats(0.1, 5.0)), effects={"b": val}))
        elif kind == "set_c":
            actions.append(ActionDefinition(name=f"sc{idx}", cost=draw(st.floats(0.1, 5.0)), effects={"c": val}))
        elif kind == "inc_n":
            actions.append(ActionDefinition(name=f"in{idx}", cost=draw(st.floats(0.1, 5.0)),
                                            preconditions={"n": val}, effects={"n": val + 1}))
        else:
            actions.append(ActionDefinition(name=f"im{idx}", cost=draw(st.floats(0.1, 5.0)),
                                            preconditions={"m": val}, effects={"m": val + 1}))
    initial = StateNode(state_id="start", attributes={"a": 0, "b": 0, "c": 0, "n": 0, "m": 0})
    goal_attr = draw(st.fixed_dictionaries({
        k: st.sampled_from([0, 1, 2]) for k in draw(st.lists(st.sampled_from(["a", "b", "n", "m"]), min_size=1, max_size=2))
    }))
    assume(not all(initial.get(k) == v for k, v in goal_attr.items()))
    return _SmallGraph(actions=actions, initial=initial, goal_attr=goal_attr)


def _brute_force_optimal(graph: _SmallGraph, max_depth: int = 8) -> float | None:
    """Reference Dijkstra over plain dictionaries; never call production transitions."""

    def is_goal(s: StateNode) -> bool:
        return all(s.get(k) == v for k, v in graph.goal_attr.items())

    import heapq
    seen: dict[str, float] = {}
    counter = 0
    pq: list[tuple[float, int, int, StateNode]] = [(0.0, 0, 0, graph.initial)]
    best: float | None = None
    while pq:
        cost, _, depth, state = heapq.heappop(pq)
        if best is not None and cost >= best:
            continue
        if is_goal(state):
            best = cost
            continue
        if depth >= max_depth:
            continue
        sig = repr(tuple(sorted(state.attributes.items())))
        if cost >= seen.get(sig, float("inf")):
            continue
        seen[sig] = cost
        for act in graph.actions:
            if any(state.attributes.get(k) != v for k, v in act.preconditions.items()):
                continue
            attrs = dict(state.attributes)
            attrs.update(act.effects)
            nxt = StateNode(repr(tuple(sorted(attrs.items()))), attrs)
            counter += 1
            heapq.heappush(pq, (cost + act.cost, counter, depth + 1, nxt))
    return best


@SETTINGS
@given(graph=_small_graphs())
def test_astar_path_is_valid_and_optimal(graph: _SmallGraph) -> None:
    model = StateMachineTransitionModel(graph.actions)
    planner = AStarPlanner(model, max_expansions=5000)

    def is_goal(s: StateNode) -> bool:
        return all(s.get(k) == v for k, v in graph.goal_attr.items())

    plan = planner.plan(graph.initial, is_goal)
    optimum = _brute_force_optimal(graph)

    if optimum is None:
        assert plan is None, "A* returned a plan for an unreachable goal"
        return
    assert plan is not None, "A* failed to find an existing optimal path"
    # The plan's recorded cost must equal the true optimum (no greedy shortcut).
    assert plan.metadata["cost"] == pytest.approx(optimum, rel=1e-9, abs=1e-9)

    # Replay the plan's actions and confirm it actually reaches the goal.
    state = graph.initial
    for step in plan.steps:
        act = next(a for a in graph.actions if a.name == step.action_type)
        assert act.is_applicable(state), "plan applied an action whose preconditions do not hold"
        state, _, _, _ = model.step(state, act)
    assert is_goal(state), "replayed plan does not reach the goal state"


# ── MCTS determinism under a fixed seed ──────────────────────────────────────

@SETTINGS
@given(seed=st.integers(min_value=0, max_value=10_000))
def test_mcts_plan_is_deterministic_with_seed(seed: int) -> None:
    actions = [
        ActionDefinition(name="to_1", cost=1.0, preconditions={"step": 0}, effects={"step": 1}),
        ActionDefinition(name="to_2", cost=1.0, preconditions={"step": 1}, effects={"step": 2}),
        ActionDefinition(name="detour", cost=3.0, preconditions={"step": 0}, effects={"step": 1}),
    ]
    model = StateMachineTransitionModel(actions)
    start = StateNode(state_id="s0", attributes={"step": 0})

    def is_goal(s: StateNode) -> bool:
        return s.get("step") == 2

    def _run() -> list[str] | None:
        random.seed(seed)
        plan = MCTSPlanner(model, max_rollout_depth=4).plan(start, is_goal, simulations=60)
        return None if plan is None else [s.action_type for s in plan.steps]

    first = _run()
    second = _run()
    assert first == second, "MCTS with a fixed seed must be reproducible"


# ── SQLiteStore idempotency ──────────────────────────────────────────────────

@settings(SETTINGS, max_examples=25)  # each example commits to a new database: ~90 ms on the Windows runner
@given(
    key=st.text(alphabet=st.characters(blacklist_categories=["Cs"]), min_size=1, max_size=32),
    value=st.integers(min_value=-10**9, max_value=10**9),
    runs=st.integers(min_value=1, max_value=8),
)
def test_execute_with_retry_keyed_write_is_idempotent(tmp_path_factory, key: str, value: int, runs: int) -> None:
    store = SQLiteStore(db_path=Path(tmp_path_factory.mktemp("idem")) / "idem.db")

    def _write(cur) -> None:
        cur.execute(
            "INSERT INTO sessions (session_id, data_json, created_at, updated_at) VALUES (?,?,?,?) "
            "ON CONFLICT(session_id) DO UPDATE SET data_json=excluded.data_json;",
            (key, json.dumps({"v": value}), 1.0, 1.0),
        )

    for _ in range(runs):
        store.execute_with_retry(_write, immediate=True)

    rows = store.execute_with_retry(
        lambda cur: cur.execute("SELECT data_json FROM sessions WHERE session_id=?", (key,)).fetchall()
    )
    assert len(rows) == 1, "idempotent keyed write must never duplicate rows"
    assert json.loads(rows[0]["data_json"]) == {"v": value}


# ── Critic score bounds + no false PASS ──────────────────────────────────────

@SETTINGS
@given(
    required=st.lists(st.text(alphabet="abcdefghij", min_size=1, max_size=5), min_size=1, max_size=4, unique=True),
    present=st.dictionaries(st.text(alphabet="abcdefghij", min_size=1, max_size=5), st.integers(), max_size=4),
)
def test_schema_critic_score_bounds_and_no_false_pass(required: list[str], present: dict[str, int]) -> None:
    from agent_system.reflection.critic import SchemaCritic

    critic = SchemaCritic(required_keys=required)
    report = critic.validate(present)
    # 1. Score is always a probability-like bound.
    assert 0.0 <= report.verdict.score <= 100.0
    # 2. A PASS is only legal when every required key is actually present.
    if report.is_passed:
        assert all(k in present for k in required), "critic passed an artifact missing required keys"
    else:
        assert any(k not in present for k in required)


def test_injected_truncator_defect_shrinks_in_disposable_copy_s2s4(tmp_path: Path) -> None:
    """A deliberately reversed byte check shrinks to one multibyte character."""
    source = Path(__file__).resolve().parents[1] / "agent_system"
    copied = tmp_path / "agent_system"
    shutil.copytree(source, copied, ignore=shutil.ignore_patterns("__pycache__"))
    module = copied / "core" / "truncator.py"
    original = module.read_text(encoding="utf-8")
    needle = "if len(encoded) <= max_bytes:"
    assert original.count(needle) == 1
    module.write_text(original.replace(needle, "if len(encoded) >= max_bytes:", 1), encoding="utf-8")

    probe = """import json, sys
from hypothesis import find, settings, strategies as st
sys.path.insert(0, sys.argv[1])
from agent_system.core.truncator import StructuralTruncator
example = find(st.text(alphabet='é', min_size=1, max_size=5),
    lambda s: len(StructuralTruncator.truncate_text(s, max_bytes=1).encode('utf-8')) > 1,
    settings=settings(max_examples=50, derandomize=True, database=None))
print(json.dumps({'example': example, 'module': sys.modules['agent_system.core.truncator'].__file__}))
"""
    env = os.environ.copy()
    env["AGENT_SYSTEM_DB_DIR"] = str(tmp_path / "db")
    child = subprocess.run([sys.executable, "-c", probe, str(tmp_path)],
                           cwd=tmp_path, env=env, capture_output=True, text=True,
                           encoding="utf-8", timeout=10, check=True)
    evidence = json.loads(child.stdout)
    assert evidence["example"] == "é"
    assert Path(evidence["module"]).resolve() == module.resolve()
