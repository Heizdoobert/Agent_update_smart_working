"""Observable-behavior tests that kill surviving mutants in the reasoning group (Gate 2).

Scope: ``reasoning/astar.py``, ``graph.py``, ``mcts.py`` and ``transition.py``.
Oracles are independent of the planners: exhaustive simple-path enumeration for
A*, a hand-derived rollout trace for MCTS on a chain world, and explicit expected
values for graph serialisation. Clocks and the ``random`` module are injected
with monkeypatch so every assertion is deterministic.
"""

from __future__ import annotations

import random

import pytest

from agent_system.core.contracts import ActionStep, ThoughtNode
from agent_system.reasoning import astar as astar_mod
from agent_system.reasoning import mcts as mcts_mod
from agent_system.reasoning.astar import AStarPlanner
from agent_system.reasoning.graph import ThoughtGraph
from agent_system.reasoning.mcts import MCTSNode, MCTSPlanner
from agent_system.reasoning.transition import (
    ActionDefinition,
    StateMachineTransitionModel,
    StateNode,
)

# ── shared helpers ────────────────────────────────────────────────────────────


class FrozenClock:
    """Reads ``t0`` on the first call and ``t1`` on every later call."""

    def __init__(self, t0: float, t1: float) -> None:
        self._t0 = t0
        self._t1 = t1
        self._calls = 0

    def time(self) -> float:
        self._calls += 1
        return self._t0 if self._calls == 1 else self._t1


class HeaviestPickRandom:
    """Stand-in for the ``random`` module: ``choices`` takes the heaviest option
    (the last one when unweighted), ``choice`` takes the last. Removes RNG noise
    from rollout policy tests."""

    def choice(self, seq):  # type: ignore[no-untyped-def]
        return seq[-1]

    def choices(self, population, weights=None, k=1):  # type: ignore[no-untyped-def]
        if weights is None:
            pick = population[-1]
        else:
            pick = population[max(range(len(population)), key=lambda i: weights[i])]
        return [pick] * k


def world(edges: list[tuple[str, str, float]]) -> StateMachineTransitionModel:
    """Each (src, dst, cost) edge is an action guarded on the ``at`` attribute."""
    return StateMachineTransitionModel(
        [
            ActionDefinition(name=f"{u}>{v}", cost=c, preconditions={"at": u}, effects={"at": v})
            for u, v, c in edges
        ]
    )


def start(label: str = "s") -> StateNode:
    # Built through apply() so its state_id has the same shape as successor ids.
    return ActionDefinition(name="_init", effects={"at": label}).apply(StateNode(state_id="root"))


def at_goal(state: StateNode) -> bool:
    return state.get("at") == "goal"


def brute_min_cost(edges: list[tuple[str, str, float]], src: str, goals: set[str]) -> float | None:
    """Exhaustive enumeration of simple paths: independent optimal-cost oracle."""
    best: float | None = None
    stack: list[tuple[str, float, frozenset[str]]] = [(src, 0.0, frozenset([src]))]
    while stack:
        node, cost, seen = stack.pop()
        if node in goals:
            best = cost if best is None else min(best, cost)
            continue
        for u, v, c in edges:
            if u == node and v not in seen:
                stack.append((v, cost + c, seen | {v}))
    return best


def random_dag(seed: int) -> list[tuple[str, str, float]]:
    rng = random.Random(seed)
    order = ["s", "n0", "n1", "n2", "n3", "n4", "goal"]
    edges: list[tuple[str, str, float]] = []
    for i, u in enumerate(order[:-1]):
        for v in order[i + 1 :]:
            if rng.random() < 0.4:
                edges.append((u, v, float(rng.randint(1, 9))))
    return edges


# ── A* ────────────────────────────────────────────────────────────────────────


def test_astar_default_expansion_budget_is_2000() -> None:
    assert AStarPlanner(world([])).max_expansions == 2000


def test_astar_plan_payload_is_exact(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(astar_mod, "time", FrozenClock(1000.0, 1002.0))
    plan = AStarPlanner(world([("s", "goal", 2.0)])).plan(start(), at_goal)

    assert plan is not None
    assert plan.plan_id == "astar_plan_1002000"
    assert plan.goal_id == "goal"
    assert plan.total_score == 98.0
    assert plan.rationale == "Optimal A* path found in 2 expansions (2000.0ms). Total cost: 2.0"
    assert plan.metadata == {"cost": 2.0, "expansions": 2, "elapsed_ms": 2000.0}
    assert plan.steps == [
        ActionStep(
            step_id="step_1",
            action_type="s>goal",
            description="Apply s>goal",
            parameters={"at": "goal"},
            expected_outcome="State attributes: {'at': 'goal'}",
            status="PENDING",
        )
    ]


def test_astar_goal_id_is_passed_through() -> None:
    plan = AStarPlanner(world([("s", "goal", 1.0)])).plan(start(), at_goal, goal_id="custom")
    assert plan is not None and plan.goal_id == "custom"


def test_astar_total_score_floors_at_zero() -> None:
    plan = AStarPlanner(world([("s", "goal", 150.0)])).plan(start(), at_goal)
    assert plan is not None
    assert plan.total_score == 0.0


def test_astar_start_already_at_goal_counts_one_expansion() -> None:
    plan = AStarPlanner(world([])).plan(start("goal"), at_goal)
    assert plan is not None
    assert plan.steps == []
    assert plan.total_score == 100.0
    assert plan.metadata["expansions"] == 1


def test_astar_expansion_budget_is_a_strict_bound() -> None:
    # Chain s>a>b>goal pops 4 states, so the goal is found only with budget >= 4.
    model = world([("s", "a", 1.0), ("a", "b", 1.0), ("b", "goal", 1.0)])
    assert AStarPlanner(model, max_expansions=3).plan(start(), at_goal) is None
    plan = AStarPlanner(model, max_expansions=4).plan(start(), at_goal)
    assert plan is not None
    assert plan.metadata["expansions"] == 4


def test_astar_stale_queue_entry_is_skipped_not_terminal() -> None:
    # B is first queued at cost 5, then improved to 2 via A. The stale entry
    # must be skipped, not end the search before the goal (cost 12) is popped.
    model = world([("s", "A", 1.0), ("s", "B", 5.0), ("A", "B", 1.0), ("B", "goal", 10.0)])
    plan = AStarPlanner(model).plan(start(), at_goal)
    assert plan is not None
    assert plan.metadata["cost"] == 12.0
    assert plan.metadata["expansions"] == 5


def test_astar_equal_cost_duplicate_is_not_requeued() -> None:
    # X is reached at cost 2 through A and again through B at the same cost.
    model = world([("s", "A", 1.0), ("s", "B", 1.0), ("A", "X", 1.0), ("B", "X", 1.0), ("X", "goal", 1.0)])
    plan = AStarPlanner(model).plan(start(), at_goal)
    assert plan is not None
    assert plan.metadata["cost"] == 3.0
    assert plan.metadata["expansions"] == 5


def test_astar_ties_break_by_insertion_order() -> None:
    model = world([("s", "g1", 1.0), ("s", "g2", 1.0)])
    plan = AStarPlanner(model).plan(start(), lambda st: st.get("at") in {"g1", "g2"})
    assert plan is not None
    assert [step.action_type for step in plan.steps] == ["s>g1"]


def test_astar_self_loop_into_start_is_not_requeued(monkeypatch: pytest.MonkeyPatch) -> None:
    # The self-loop lands on the start state's own id at cost 0.5 > 0, so it must not be queued.
    model = world([("s", "goal", 1.0)])
    model.actions.append(ActionDefinition(name="stay", cost=0.5, preconditions={"at": "s"}, effects={"at": "s"}))
    plan = AStarPlanner(model).plan(start(), at_goal)
    assert plan is not None
    assert plan.metadata["expansions"] == 2


def test_astar_consults_heuristic_for_start_state() -> None:
    seen: list[str | None] = []

    def h(state: StateNode) -> float:
        seen.append(state.get("at"))
        return 0.0

    AStarPlanner(world([("s", "goal", 1.0)]), heuristic_fn=h).plan(start(), at_goal)
    assert seen[0] == "s"


def test_astar_perfect_heuristic_expands_only_the_optimal_path() -> None:
    # Unique optimum s-x1-goal (cost 2); alternative s-y1-y2-goal costs 3.
    edges = [("s", "x1", 1.0), ("x1", "goal", 1.0), ("s", "y1", 1.0), ("y1", "y2", 1.0), ("y2", "goal", 1.0)]
    remaining = {"s": 2.0, "x1": 1.0, "y1": 2.0, "y2": 1.0, "goal": 0.0}
    assert brute_min_cost(edges, "s", {"goal"}) == 2.0

    plan = AStarPlanner(world(edges), heuristic_fn=lambda st: remaining[st.get("at")]).plan(start(), at_goal)
    assert plan is not None
    assert [step.action_type for step in plan.steps] == ["s>x1", "x1>goal"]
    assert plan.metadata["expansions"] == 3


@pytest.mark.parametrize("seed", range(40))
def test_astar_matches_exhaustive_optimum_on_random_dags(seed: int) -> None:
    edges = random_dag(seed)
    expected = brute_min_cost(edges, "s", {"goal"})
    plan = AStarPlanner(world(edges)).plan(start(), at_goal)

    if expected is None:
        assert plan is None
        return
    assert plan is not None
    assert plan.metadata["cost"] == expected
    assert plan.total_score == max(0.0, 100.0 - expected)

    cost_of = {(u, v): c for u, v, c in edges}
    hops = [tuple(step.action_type.split(">")) for step in plan.steps]
    assert hops[0][0] == "s" and hops[-1][1] == "goal"
    assert all(a[1] == b[0] for a, b in zip(hops, hops[1:]))
    assert sum(cost_of[hop] for hop in hops) == expected


# ── graph ─────────────────────────────────────────────────────────────────────


def tnode(nid: str, parents: tuple[str, ...] = (), **kw: object) -> ThoughtNode:
    return ThoughtNode(node_id=nid, thought=f"thought {nid}", parent_ids=list(parents), **kw)  # type: ignore[arg-type]


def test_graph_rejects_duplicate_node_with_message() -> None:
    g = ThoughtGraph()
    g.add_node(tnode("a"))
    with pytest.raises(ValueError, match="Node 'a' already exists in graph."):
        g.add_node(tnode("a"))


def test_graph_rejects_child_before_parent() -> None:
    with pytest.raises(KeyError, match="Parent node 'zz' must be added before child 'b'"):
        ThoughtGraph().add_node(tnode("b", ("zz",)))


def test_graph_add_node_wires_every_declared_parent() -> None:
    g = ThoughtGraph()
    g.add_node(tnode("a"))
    g.add_node(tnode("b"))
    g.add_node(tnode("c", ("a", "b")))
    assert sorted(n.node_id for n in g.get_parents("c")) == ["a", "b"]
    assert [n.node_id for n in g.get_children("a")] == ["c"]
    assert [n.node_id for n in g.get_children("b")] == ["c"]
    assert g.nodes["a"].children_ids == ["c"]
    assert g.nodes["c"].parent_ids == ["a", "b"]


def test_graph_add_edge_endpoint_errors_name_the_missing_node() -> None:
    g = ThoughtGraph()
    g.add_node(tnode("a"))
    with pytest.raises(KeyError, match="Parent node 'zz' not found."):
        g.add_edge("zz", "a")
    with pytest.raises(KeyError, match="Child node 'zz' not found."):
        g.add_edge("a", "zz")


def test_graph_add_edge_is_idempotent_and_records_each_side_once() -> None:
    g = ThoughtGraph()
    g.add_node(tnode("a"))
    g.add_node(tnode("b"))
    g.add_edge("a", "b")
    g.add_edge("a", "b")
    assert g.nodes["a"].children_ids == ["b"]
    assert g.nodes["b"].parent_ids == ["a"]
    assert [n.node_id for n in g.get_children("a")] == ["b"]


def test_graph_rejects_self_loop_and_cycle_with_messages() -> None:
    g = ThoughtGraph()
    g.add_node(tnode("a"))
    g.add_node(tnode("b", ("a",)))
    with pytest.raises(ValueError, match="Self-loop cycle detected on node 'a'."):
        g.add_edge("a", "a")
    with pytest.raises(ValueError, match="would create a cycle"):
        g.add_edge("b", "a")


def test_graph_queries_on_unknown_ids_are_empty() -> None:
    g = ThoughtGraph()
    g.add_node(tnode("a"))
    assert g.get_children("missing") == []
    assert g.get_parents("missing") == []


def test_graph_to_dict_schema_is_exact() -> None:
    g = ThoughtGraph()
    g.add_node(ThoughtNode("a", "ta", score=0.5, depth=2, visits=3, is_terminal=True, metadata={"k": 1}))
    g.add_node(tnode("b", ("a",)))
    d = g.to_dict()
    assert set(d) == {"nodes"}
    by_id = {n["node_id"]: n for n in d["nodes"]}
    assert by_id["a"] == {
        "node_id": "a",
        "thought": "ta",
        "parent_ids": [],
        "children_ids": ["b"],
        "score": 0.5,
        "depth": 2,
        "visits": 3,
        "is_terminal": True,
        "metadata": {"k": 1},
    }
    assert by_id["b"] == {
        "node_id": "b",
        "thought": "thought b",
        "parent_ids": ["a"],
        "children_ids": [],
        "score": 0.0,
        "depth": 0,
        "visits": 0,
        "is_terminal": False,
        "metadata": {},
    }


def test_graph_from_dict_defaults_apply_only_to_missing_keys() -> None:
    g = ThoughtGraph.from_dict({"nodes": [{"node_id": "a", "thought": "ta"}]})
    assert g.nodes["a"] == ThoughtNode("a", "ta")
    assert ThoughtGraph.from_dict({}).to_dict() == {"nodes": []}


def test_graph_round_trip_preserves_every_field() -> None:
    g = ThoughtGraph()
    g.add_node(ThoughtNode("a", "ta", score=0.25, depth=2, visits=7, is_terminal=True, metadata={"m": [1, 2]}))
    g.add_node(ThoughtNode("b", "tb", score=0.75, depth=1, visits=4, metadata={"n": "x"}))
    g.add_node(tnode("c", ("a", "b")))
    d = g.to_dict()
    assert ThoughtGraph.from_dict(d).to_dict() == d


def test_graph_prune_removes_subtree_and_repairs_survivors() -> None:
    g = ThoughtGraph()
    g.add_node(tnode("r"))
    g.add_node(tnode("a", ("r",)))
    g.add_node(tnode("b", ("r",)))
    g.add_node(tnode("c", ("a", "b")))
    g.add_node(tnode("d", ("a",)))
    g.prune_subgraph("a")

    assert set(g.nodes) == {"r", "b"}
    assert g.nodes["r"].children_ids == ["b"]
    assert g.nodes["b"].children_ids == []
    assert [n.node_id for n in g.get_children("r")] == ["b"]
    assert [n.node_id for n in g.get_terminals()] == ["b"]
    assert [n.node_id for n in g.get_roots()] == ["r"]
    assert [n.node_id for n in g.topological_sort()] == ["r", "b"]


def test_graph_prune_root_keeps_other_roots_consistent() -> None:
    g = ThoughtGraph()
    g.add_node(tnode("x"))
    g.add_node(tnode("y", ("x",)))
    g.add_node(tnode("z"))
    g.prune_subgraph("x")
    assert [n.node_id for n in g.get_roots()] == ["z"]
    assert [n.node_id for n in g.get_terminals()] == ["z"]
    assert set(g.nodes) == {"z"}


# ── transition ────────────────────────────────────────────────────────────────


def test_state_get_honours_default() -> None:
    st = StateNode("s", {"k": 1})
    assert st.get("k", 5) == 1
    assert st.get("missing", 5) == 5
    assert st.get("missing") is None


def test_state_equality_requires_all_fields() -> None:
    assert (StateNode("s") == "s") is False
    assert StateNode("s", {"a": 1}) != StateNode("s", {"a": 2})
    assert StateNode("s", {"a": 1}) != StateNode("t", {"a": 1})
    assert StateNode("s", {"a": 1}, is_terminal=True) != StateNode("s", {"a": 1})


def test_state_hash_accepts_unhashable_attributes() -> None:
    a = StateNode("s", {"xs": [1, 2], "buf": bytearray(b"x"), "d": {"k": [3]}})
    b = StateNode("s", {"xs": [1, 2], "buf": bytearray(b"x"), "d": {"k": [3]}})
    assert a == b
    assert hash(a) == hash(b)


def test_apply_produces_terminal_false_and_merged_attributes() -> None:
    nxt = ActionDefinition(name="a", effects={"x": 1}).apply(StateNode("s", {"y": 2}))
    assert nxt.attributes == {"y": 2, "x": 1}
    assert nxt.is_terminal is False


def test_step_reports_negative_cost_as_reward() -> None:
    model = StateMachineTransitionModel([ActionDefinition(name="a", cost=2.5, effects={"x": 1})])
    nxt, reward, terminal, info = model.step(StateNode("s"), model.actions[0])
    assert reward == -2.5
    assert terminal is False
    assert info == {}
    assert nxt.attributes == {"x": 1}


# ── MCTS ──────────────────────────────────────────────────────────────────────


def test_mcts_planner_and_node_defaults() -> None:
    planner = MCTSPlanner(world([]))
    assert planner.c == 1.414
    assert planner.max_depth == 15
    assert planner.action_priors is None
    assert planner.eval_fn(start()) == 0.0

    parent = MCTSNode(state=start())
    child = MCTSNode(state=start(), parent=parent, action=ActionDefinition(name="a"))
    assert parent.parent is None
    assert child.parent is parent
    assert child.visits == 0
    assert child.total_value == 0.0
    assert child.q_value == 0.0


def test_mcts_default_simulation_budget_and_goal_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcts_mod, "random", HeaviestPickRandom())
    plan = MCTSPlanner(world([("s", "goal", 1.0)])).plan(start(), at_goal)
    assert plan is not None
    assert plan.goal_id == "mcts_goal"
    assert plan.metadata["simulations"] == 100


def test_mcts_start_at_goal_payload_is_exact(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcts_mod, "time", FrozenClock(1000.0, 1002.0))
    plan = MCTSPlanner(world([])).plan(start("goal"), at_goal)
    assert plan is not None
    assert plan.plan_id == "mcts_plan_1002000"
    assert plan.goal_id == "mcts_goal"
    assert plan.steps == []
    assert plan.total_score == 100.0
    assert plan.rationale == "Initial state already satisfies goal (2000.0ms). Steps: 0"
    assert plan.metadata == {"simulations": 0, "elapsed_ms": 2000.0}


def test_mcts_found_plan_payload_is_exact(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcts_mod, "time", FrozenClock(1000.0, 1002.0))
    plan = MCTSPlanner(world([("s", "goal", 3.14159)])).plan(start(), at_goal, simulations=5, goal_id="g")
    assert plan is not None
    assert plan.plan_id == "mcts_plan_1002000"
    assert plan.goal_id == "g"
    assert isinstance(plan.total_score, float)
    assert plan.total_score == 96.86
    assert plan.rationale == "MCTS synthesized path in 5 simulations (2000.0ms). Steps: 1"
    assert plan.metadata == {"simulations": 5, "elapsed_ms": 2000.0, "cost": 3.14159}
    assert plan.steps == [
        ActionStep(
            step_id="mcts_step_1",
            action_type="s>goal",
            description="Execute s>goal",
            parameters={"at": "goal"},
            expected_outcome="Effects: {'at': 'goal'}",
            status="PENDING",
        )
    ]


def test_mcts_total_score_floors_at_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcts_mod, "random", HeaviestPickRandom())
    plan = MCTSPlanner(world([("s", "goal", 150.0)])).plan(start(), at_goal, simulations=3)
    assert plan is not None
    assert plan.total_score == 0.0


def test_mcts_rollout_trace_on_chain_follows_depth_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    # Chain s0->s1->...->s8 with no goal. Each node has a single action, so
    # selection is forced and the rollout from the freshly expanded node walks
    # at most max_rollout_depth=3 steps before evaluation. Hand-derived trace:
    # sim k expands s_k and rolls out to s_{k+3}, clipped at the chain end s8.
    monkeypatch.setattr(mcts_mod, "random", HeaviestPickRandom())
    edges = [(f"s{i}", f"s{i + 1}", 1.0) for i in range(8)]
    seen: list[str | None] = []

    def record(state: StateNode) -> float:
        seen.append(state.get("at"))
        return 0.0

    planner = MCTSPlanner(world(edges), evaluation_fn=record, max_rollout_depth=3)
    plan = planner.plan(start("s0"), at_goal, simulations=8)
    assert plan is None
    assert seen == ["s4", "s5", "s6", "s7", "s8", "s8", "s8", "s8"]


def test_mcts_rollout_stops_at_dead_end_and_still_finishes_simulations(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcts_mod, "random", HeaviestPickRandom())
    seen: list[str | None] = []

    def record(state: StateNode) -> float:
        seen.append(state.get("at"))
        return 0.0

    edges = [(f"s{i}", f"s{i + 1}", 1.0) for i in range(8)]
    MCTSPlanner(world(edges), evaluation_fn=record, max_rollout_depth=3).plan(start("s0"), at_goal, simulations=10)
    assert len(seen) == 10


def test_mcts_rollout_passes_real_states_to_evaluation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcts_mod, "random", HeaviestPickRandom())
    seen: list[str | None] = []

    def record(state: StateNode) -> float:
        seen.append(state.get("at"))
        return 0.0

    # Two dead ends: the rollout from either is evaluated once per simulation.
    world_model = world([("s", "d1", 1.0), ("s", "d2", 1.0)])
    MCTSPlanner(world_model, evaluation_fn=record).plan(start(), at_goal, simulations=2)
    assert sorted(seen) == ["d1", "d2"]


def test_mcts_explores_equal_value_children_evenly() -> None:
    # Two dead-end children with identical value 0: UCB exploration must alternate them.
    seen: list[str | None] = []

    def record(state: StateNode) -> float:
        seen.append(state.get("at"))
        return 0.0

    world_model = world([("s", "da", 1.0), ("s", "db", 1.0)])
    MCTSPlanner(world_model, evaluation_fn=record).plan(start(), at_goal, simulations=20)
    assert abs(seen.count("da") - seen.count("db")) <= 1


def test_mcts_prefers_the_rewarding_branch_over_a_dead_end() -> None:
    # Winning action is listed first, so it is the second child created. Picking the
    # first child, or dropping the best child in the loop, would strand the search.
    world_model = world([("s", "goal", 1.0), ("s", "dead", 1.0)])
    plan = MCTSPlanner(world_model).plan(start(), at_goal, simulations=60)
    assert plan is not None
    assert [step.action_type for step in plan.steps] == ["s>goal"]


def test_mcts_negative_goal_reward_does_not_outrank_neutral_branch() -> None:
    # Goal branch must be worth +100 to beat the neutral dead end (value 0).
    world_model = world([("s", "goal", 1.0), ("s", "dead", 1.0)])
    plan = MCTSPlanner(world_model).plan(start(), at_goal, simulations=60)
    assert plan is not None and plan.steps[0].action_type == "s>goal"


def test_mcts_prior_breaks_a_tie_between_equal_goal_branches() -> None:
    # Both branches reach the goal with the same reward. The prior favours "x",
    # which is the second child created, so an unbiased first-child tie-break fails.
    world_model = world([("s", "goal", 1.0)])
    world_model.actions = [
        ActionDefinition(name="x", cost=1.0, preconditions={"at": "s"}, effects={"at": "goal"}),
        ActionDefinition(name="y", cost=1.0, preconditions={"at": "s"}, effects={"at": "goal"}),
    ]
    planner = MCTSPlanner(world_model, action_priors={"x": 5.0})
    plan = planner.plan(start(), at_goal, simulations=10)
    assert plan is not None
    assert [step.action_type for step in plan.steps] == ["x"]


def test_mcts_priors_bias_rollout_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    # S1 offers a goal action "b" and a dead end "a". With prior 99 on "b" the
    # weighted rollout must take "b", so no dead-end evaluation happens.
    monkeypatch.setattr(mcts_mod, "random", HeaviestPickRandom())
    seen: list[str | None] = []

    def record(state: StateNode) -> float:
        seen.append(state.get("at"))
        return 0.0

    model = StateMachineTransitionModel(
        [
            ActionDefinition(name="go", cost=1.0, preconditions={"at": "s"}, effects={"at": "mid"}),
            ActionDefinition(name="b", cost=1.0, preconditions={"at": "mid"}, effects={"at": "goal"}),
            ActionDefinition(name="a", cost=1.0, preconditions={"at": "mid"}, effects={"at": "dead"}),
        ]
    )
    MCTSPlanner(model, evaluation_fn=record, action_priors={"b": 99.0}).plan(start(), at_goal, simulations=1)
    assert seen == []


def test_mcts_unweighted_rollout_uses_plain_choice(monkeypatch: pytest.MonkeyPatch) -> None:
    # Without priors the rollout must go through random.choice, not choices with weights.
    calls: list[str] = []

    class Spy:
        def choice(self, seq):  # type: ignore[no-untyped-def]
            calls.append("choice")
            return seq[0]

        def choices(self, population, weights=None, k=1):  # type: ignore[no-untyped-def]
            calls.append(f"choices:{weights}:{k}")
            return [population[0]]

    monkeypatch.setattr(mcts_mod, "random", Spy())
    model = StateMachineTransitionModel(
        [
            ActionDefinition(name="go", cost=1.0, preconditions={"at": "s"}, effects={"at": "mid"}),
            ActionDefinition(name="b", cost=1.0, preconditions={"at": "mid"}, effects={"at": "goal"}),
            ActionDefinition(name="a", cost=1.0, preconditions={"at": "mid"}, effects={"at": "dead"}),
        ]
    )
    MCTSPlanner(model).plan(start(), at_goal, simulations=1)
    assert calls == ["choice"]


def test_mcts_rewarding_child_wins_the_third_selection() -> None:
    # Dead end "dead" is created first, goal second. At the third selection both have
    # one visit and the goal has value 100 against 0, so the goal must take the third visit.
    world_model = world([("s", "goal", 1.0), ("s", "dead", 1.0)])
    plan = MCTSPlanner(world_model).plan(start(), at_goal, simulations=3)
    assert plan is not None
    assert [step.action_type for step in plan.steps] == ["s>goal"]


def test_mcts_higher_evaluated_dead_end_gets_more_visits() -> None:
    seen: list[str | None] = []

    def record(state: StateNode) -> float:
        seen.append(state.get("at"))
        return 10.0 if state.get("at") == "da" else 0.0

    world_model = world([("s", "da", 1.0), ("s", "db", 1.0)])
    MCTSPlanner(world_model, evaluation_fn=record).plan(start(), at_goal, simulations=20)
    assert seen.count("da") > seen.count("db")


def test_mcts_priors_absent_from_the_action_set_leave_rollouts_unweighted(monkeypatch: pytest.MonkeyPatch) -> None:
    # A non-empty prior table that matches no action must not switch rollouts to weighted sampling.
    calls: list[str] = []

    class Spy:
        def choice(self, seq):  # type: ignore[no-untyped-def]
            calls.append("choice")
            return seq[-1]

        def choices(self, population, weights=None, k=1):  # type: ignore[no-untyped-def]
            calls.append("choices")
            return [population[-1]] * k

    model = StateMachineTransitionModel(
        [
            ActionDefinition(name="go", cost=1.0, preconditions={"at": "s"}, effects={"at": "mid"}),
            ActionDefinition(name="b", cost=1.0, preconditions={"at": "mid"}, effects={"at": "goal"}),
            ActionDefinition(name="a", cost=1.0, preconditions={"at": "mid"}, effects={"at": "dead"}),
        ]
    )
    monkeypatch.setattr(mcts_mod, "random", Spy())
    MCTSPlanner(model, action_priors={"unrelated": 3.0}).plan(start(), at_goal, simulations=1)
    assert calls == ["choice"]
