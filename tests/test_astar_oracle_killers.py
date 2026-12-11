"""Oracle-based killers for reasoning.astar.

Every fixed graph is written as an explicit edge table. The expected optimal
cost comes from an independent Dijkstra oracle written here (it does not use
AStarPlanner or StateMachineTransitionModel search). Costs use binary-exact
floats so cost comparisons are exact.
"""

from __future__ import annotations

import heapq
import math

import pytest

from agent_system.reasoning import astar as astar_mod
from agent_system.reasoning.astar import AStarPlanner
from agent_system.reasoning.transition import (
    ActionDefinition,
    StateMachineTransitionModel,
    StateNode,
)

# name -> (src, dst, cost); action name is "src>dst"
Edges = dict[str, tuple[str, str, float]]


def _edges(*triples: tuple[str, str, float]) -> Edges:
    return {f"{s}>{d}": (s, d, c) for s, d, c in triples}


def _model(edges: Edges) -> StateMachineTransitionModel:
    actions = [
        ActionDefinition(
            name=name,
            cost=cost,
            preconditions={"node": src},
            effects={"node": dst},
        )
        for name, (src, dst, cost) in edges.items()
    ]
    return StateMachineTransitionModel(actions)


def _start(node: str = "S") -> StateNode:
    return StateNode(state_id="start", attributes={"node": node})


def _goal_is(node: str):
    return lambda s: s.get("node") == node


def _effective(cost: float, name: str, mult: dict[str, float] | None) -> float:
    # Documented rule: multiplier defaults to 1.0, effective cost floored at 0.01.
    factor = mult.get(name, 1.0) if mult else 1.0
    return max(0.01, cost * factor)


def _oracle(
    edges: Edges,
    start: str,
    goal: str,
    mult: dict[str, float] | None = None,
) -> tuple[float, list[str]] | None:
    """Independent Dijkstra: returns (optimal cost, one optimal action list) or None."""
    adj: dict[str, list[tuple[str, float, str]]] = {}
    for name, (src, dst, cost) in edges.items():
        adj.setdefault(src, []).append((dst, _effective(cost, name, mult), name))
    dist: dict[str, float] = {start: 0.0}
    prev: dict[str, tuple[str, str]] = {}
    heap: list[tuple[float, str]] = [(0.0, start)]
    while heap:
        d, u = heapq.heappop(heap)
        if d > dist[u]:
            continue
        for v, w, name in adj.get(u, []):
            nd = d + w
            if nd < dist.get(v, math.inf):
                dist[v] = nd
                prev[v] = (u, name)
                heapq.heappush(heap, (nd, v))
    if goal not in dist:
        return None
    path: list[str] = []
    node = goal
    while node != start:
        node, name = prev[node]
        path.append(name)
    return dist[goal], list(reversed(path))


def _must_oracle(
    edges: Edges,
    start: str,
    goal: str,
    mult: dict[str, float] | None = None,
) -> tuple[float, list[str]]:
    res = _oracle(edges, start, goal, mult)
    assert res is not None, "oracle says goal unreachable"
    return res


def _dist_to_goal(edges: Edges, goal: str) -> dict[str, float]:
    """Exact remaining cost per node (inf when goal unreachable), via oracle per node."""
    nodes = {s for s, _, _ in edges.values()} | {d for _, d, _ in edges.values()}
    table: dict[str, float] = {}
    for n in nodes:
        res = _oracle(edges, n, goal)
        table[n] = math.inf if res is None else res[0]
    return table


def _assert_walk(plan, edges: Edges, start: str, goal: str, cost: float, mult=None) -> list[str]:
    names = [s.action_type for s in plan.steps]
    node = start
    total = 0.0
    for name in names:
        src, dst, _ = edges[name]
        assert src == node, f"non-contiguous step {name} after {node}"
        total += _effective(edges[name][2], name, mult)
        node = dst
    assert node == goal
    assert total == pytest.approx(cost)
    assert plan.metadata["cost"] == pytest.approx(cost)
    return names


# Fixed graphs. Each value is (edges, start, goal).
GRAPHS = {
    "diamond": (_edges(("S", "A", 1.0), ("A", "G", 1.0), ("S", "B", 0.5), ("B", "G", 2.0)), "S", "G"),
    "expensive_shortcut": (
        _edges(("S", "A", 1.0), ("A", "B", 2.0), ("B", "G", 1.0), ("S", "G", 20.0)),
        "S",
        "G",
    ),
    "tied_optima": (_edges(("S", "A", 1.0), ("A", "G", 1.0), ("S", "B", 1.0), ("B", "G", 1.0)), "S", "G"),
    "cycle": (_edges(("S", "A", 1.0), ("A", "S", 1.0), ("A", "G", 1.0), ("S", "G", 10.0)), "S", "G"),
    "dead_end_branch": (
        _edges(("S", "A", 1.0), ("A", "G", 1.0), ("S", "X", 0.5), ("X", "Y", 0.5)),
        "S",
        "G",
    ),
    "wide": (
        _edges(("S", "A", 0.25), ("S", "B", 0.75), ("A", "C", 0.25), ("B", "C", 0.25), ("C", "G", 0.5)),
        "S",
        "G",
    ),
}


@pytest.mark.parametrize("label", sorted(GRAPHS))
def test_fixed_graph_cost_matches_independent_oracle(label: str) -> None:
    edges, start, goal = GRAPHS[label]
    expected_cost, _ = _must_oracle(edges, start, goal)
    plan = AStarPlanner(_model(edges)).plan(_start(start), _goal_is(goal), goal_id="g")
    assert plan is not None
    names = _assert_walk(plan, edges, start, goal, expected_cost)
    assert names
    assert plan.total_score == pytest.approx(max(0.0, 100.0 - expected_cost))
    assert plan.rationale.endswith(f"Total cost: {plan.metadata['cost']}")


@pytest.mark.parametrize(
    ("label", "expected_path"),
    [
        ("diamond", ["S>A", "A>G"]),
        ("expensive_shortcut", ["S>A", "A>B", "B>G"]),
        ("cycle", ["S>A", "A>G"]),
        ("dead_end_branch", ["S>A", "A>G"]),
        ("wide", ["S>A", "A>C", "C>G"]),
    ],
)
def test_unique_optimum_is_exact_path(label: str, expected_path: list[str]) -> None:
    edges, start, goal = GRAPHS[label]
    plan = AStarPlanner(_model(edges)).plan(_start(start), _goal_is(goal))
    assert plan is not None
    assert [s.action_type for s in plan.steps] == expected_path


def test_tied_optima_cost_is_exact_and_path_is_a_valid_optimal_walk() -> None:
    edges, start, goal = GRAPHS["tied_optima"]
    plan = AStarPlanner(_model(edges)).plan(_start(start), _goal_is(goal))
    assert plan is not None
    assert plan.metadata["cost"] == 2.0
    names = _assert_walk(plan, edges, start, goal, 2.0)
    assert names in (["S>A", "A>G"], ["S>B", "B>G"])


def test_equal_cost_optima_current_behaviour_earliest_inserted_path_returned() -> None:
    # CURRENT-BEHAVIOUR PIN (not a documented contract): two equal-cost optima.
    # The heap breaks equal-f ties by insertion counter, so the S>A branch (inserted
    # first) is expanded first and its G entry wins. Expansions: S, A, B, G = 4.
    edges = _edges(("S", "A", 1.0), ("S", "B", 1.0), ("A", "G", 1.0), ("B", "G", 1.0))
    plan = AStarPlanner(_model(edges)).plan(_start("S"), _goal_is("G"))
    assert plan is not None
    assert [s.action_type for s in plan.steps] == ["S>A", "A>G"]
    assert plan.metadata["cost"] == 2.0
    assert plan.metadata["expansions"] == 4


def test_exact_step_fields_match_contract() -> None:
    edges, start, goal = GRAPHS["diamond"]
    plan = AStarPlanner(_model(edges)).plan(_start(start), _goal_is(goal), goal_id="my_goal")
    assert plan is not None
    assert plan.goal_id == "my_goal"
    assert plan.plan_id.startswith("astar_plan_")
    first = plan.steps[0]
    assert first.step_id == "step_1"
    assert plan.steps[1].step_id == "step_2"
    assert first.action_type == "S>A"
    assert first.description == "Apply S>A"
    assert first.parameters == {"node": "A"}
    assert first.expected_outcome == "State attributes: {'node': 'A'}"
    assert first.status == "PENDING"
    assert plan.metadata["expansions"] >= 1
    assert plan.metadata["elapsed_ms"] >= 0.0


def test_exact_elapsed_plan_id_rationale_and_expansions_from_fake_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # First clock read (start) is 1000.0; every later read is 1000.5, so elapsed is exactly 0.5 s.
    ticks = iter([1000.0])
    monkeypatch.setattr(astar_mod.time, "time", lambda: next(ticks, 1000.5))
    edges = _edges(("S", "A", 1.0), ("A", "G", 1.0))
    plan = AStarPlanner(_model(edges)).plan(_start("S"), _goal_is("G"))
    assert plan is not None
    assert plan.plan_id == "astar_plan_1000500"
    assert plan.metadata["elapsed_ms"] == 500.0
    assert plan.metadata["expansions"] == 3  # pops S, A, G
    assert plan.metadata["cost"] == 2.0
    assert plan.rationale == "Optimal A* path found in 3 expansions (500.0ms). Total cost: 2.0"


def _named_model(rows: list[tuple[str, str, str, float]]) -> StateMachineTransitionModel:
    # rows: (action name, src node, dst node, cost); names may repeat per (src, dst).
    return StateMachineTransitionModel(
        [
            ActionDefinition(name=n, cost=c, preconditions={"node": s}, effects={"node": d})
            for n, s, d, c in rows
        ]
    )


def test_equal_cost_revisit_expansions_are_exact() -> None:
    # Two equal-cost routes into n0 (a0 and a4 self-loops). A non-strict '<=' check
    # re-queues the equal-cost n0 entry, which costs one extra expansion: base 3, mutant 4.
    model = _named_model(
        [
            ("a0", "n0", "n0", 1.0),
            ("a1", "n1", "n0", 3.0),
            ("a2", "n0", "n1", 3.0),
            ("a3", "n1", "n0", 1.0),
            ("a4", "n0", "n0", 1.0),
        ]
    )
    plan = AStarPlanner(model).plan(StateNode("start", {"node": "n0"}), _goal_is("n1"))
    assert plan is not None
    assert [s.action_type for s in plan.steps] == ["a2"]
    assert plan.metadata["cost"] == 3.0
    assert plan.metadata["expansions"] == 3


def test_self_loop_duplicate_is_not_requeued_expansions_are_exact() -> None:
    # Self-loop n0->n0 (cost 1) plus direct n0->n1 (cost 3). With the dedup check,
    # pops are n0, n0-after-loop is pruned, goal: 3. Without dedup (get(None)),
    # the g=2 duplicate pops before the goal at g=3: 4.
    model = _named_model([("loop", "n0", "n0", 1.0), ("direct", "n0", "n1", 3.0)])
    plan = AStarPlanner(model).plan(StateNode("start", {"node": "n0"}), _goal_is("n1"))
    assert plan is not None
    assert [s.action_type for s in plan.steps] == ["direct"]
    assert plan.metadata["expansions"] == 3


def test_unreachable_goal_returns_none() -> None:
    edges = _edges(("S", "A", 1.0), ("B", "G", 1.0))
    assert AStarPlanner(_model(edges)).plan(_start("S"), _goal_is("G")) is None


def test_goal_at_start_returns_empty_zero_cost_plan() -> None:
    edges, _, _ = GRAPHS["diamond"]
    plan = AStarPlanner(_model(edges)).plan(_start("S"), _goal_is("S"))
    assert plan is not None
    assert plan.steps == []
    assert plan.metadata["cost"] == 0.0
    assert plan.metadata["expansions"] == 1
    assert plan.total_score == 100.0


def test_total_score_is_clamped_at_zero_for_high_cost() -> None:
    edges = _edges(("S", "G", 150.0))
    plan = AStarPlanner(_model(edges)).plan(_start("S"), _goal_is("G"))
    assert plan is not None
    assert plan.metadata["cost"] == 150.0
    assert plan.total_score == 0.0


def test_total_score_is_100_minus_cost_within_range() -> None:
    edges = _edges(("S", "G", 40.0))
    plan = AStarPlanner(_model(edges)).plan(_start("S"), _goal_is("G"))
    assert plan is not None
    assert plan.total_score == 60.0


def test_chain_expansion_count_is_exact_and_bounds_are_strict() -> None:
    # Chain S>A>B>G: pops S, A, B, G -> goal found on the 4th expansion.
    edges = _edges(("S", "A", 1.0), ("A", "B", 1.0), ("B", "G", 1.0))
    model = _model(edges)
    plan = AStarPlanner(model).plan(_start("S"), _goal_is("G"))
    assert plan is not None
    assert plan.metadata["expansions"] == 4
    assert AStarPlanner(model, max_expansions=4).plan(_start("S"), _goal_is("G")) is not None
    assert AStarPlanner(model, max_expansions=3).plan(_start("S"), _goal_is("G")) is None


def test_zero_max_expansions_returns_none_even_at_goal() -> None:
    edges = _edges(("S", "G", 1.0))
    assert AStarPlanner(_model(edges), max_expansions=0).plan(_start("S"), _goal_is("S")) is None


def test_single_expansion_finds_goal_only_when_it_is_start() -> None:
    edges = _edges(("S", "G", 1.0))
    model = _model(edges)
    assert AStarPlanner(model, max_expansions=1).plan(_start("S"), _goal_is("S")) is not None
    assert AStarPlanner(model, max_expansions=1).plan(_start("S"), _goal_is("G")) is None


def test_default_max_expansions_is_2000() -> None:
    assert AStarPlanner(_model(_edges(("S", "G", 1.0)))).max_expansions == 2000


@pytest.mark.parametrize("label", sorted(GRAPHS))
@pytest.mark.parametrize("scale", [1.0, 0.5, 0.0])
def test_admissible_heuristic_keeps_optimal_cost(label: str, scale: float) -> None:
    # Exact remaining cost scaled by 1.0 / 0.5 / 0.0 is admissible (h <= h*).
    edges, start, goal = GRAPHS[label]
    table = _dist_to_goal(edges, goal)
    expected_cost, _ = _must_oracle(edges, start, goal)

    def h(state: StateNode) -> float:
        return table[state.get("node")] * scale

    plan = AStarPlanner(_model(edges), heuristic_fn=h).plan(_start(start), _goal_is(goal))
    assert plan is not None
    _assert_walk(plan, edges, start, goal, expected_cost)


def test_exact_heuristic_expands_only_the_optimal_chain() -> None:
    # S>A>G is optimal (cost 2). X/Y is a dead end; exact h gives it a huge estimate,
    # so the search never expands it: pops S, A, G.
    edges = _edges(("S", "A", 1.0), ("A", "G", 1.0), ("S", "X", 1.0), ("X", "Y", 1.0))
    table = _dist_to_goal(edges, "G")
    table["X"] = table["Y"] = 1e9
    plan = AStarPlanner(_model(edges), heuristic_fn=lambda s: table[s.get("node")]).plan(
        _start("S"), _goal_is("G")
    )
    assert plan is not None
    assert plan.metadata["expansions"] == 3
    assert [s.action_type for s in plan.steps] == ["S>A", "A>G"]


def test_cost_multiplier_reroutes_to_cheapest_scaled_path() -> None:
    edges = _edges(("S", "A", 1.0), ("A", "G", 1.0), ("S", "G", 3.0))
    model = _model(edges)
    plain = AStarPlanner(model).plan(_start("S"), _goal_is("G"))
    assert plain is not None
    assert [s.action_type for s in plain.steps] == ["S>A", "A>G"]

    mult = {"S>A": 10.0}
    boosted = AStarPlanner(model, cost_multipliers=mult).plan(_start("S"), _goal_is("G"))
    oracle = _must_oracle(edges, "S", "G", mult)
    assert boosted is not None
    assert [s.action_type for s in boosted.steps] == oracle[1] == ["S>G"]
    _assert_walk(boosted, edges, "S", "G", oracle[0], mult)


def test_empty_or_missing_multipliers_behave_like_none() -> None:
    edges = _edges(("S", "A", 1.0), ("A", "G", 1.0), ("S", "G", 3.0))
    model = _model(edges)
    base = AStarPlanner(model).plan(_start("S"), _goal_is("G"))
    empty = AStarPlanner(model, cost_multipliers={}).plan(_start("S"), _goal_is("G"))
    unrelated = AStarPlanner(model, cost_multipliers={"nope": 0.0}).plan(_start("S"), _goal_is("G"))
    assert base is not None and empty is not None and unrelated is not None
    assert [s.action_type for s in base.steps] == [s.action_type for s in empty.steps]
    assert [s.action_type for s in base.steps] == [s.action_type for s in unrelated.steps]
    assert base.metadata["cost"] == empty.metadata["cost"] == unrelated.metadata["cost"] == 2.0


def test_zero_multiplier_is_floored_to_0_01_per_step() -> None:
    edges = _edges(("S", "A", 1.0), ("A", "G", 1.0), ("S", "G", 0.025))
    mult = {"S>A": 0.0, "A>G": 0.0}
    plan = AStarPlanner(_model(edges), cost_multipliers=mult).plan(_start("S"), _goal_is("G"))
    assert plan is not None
    assert [s.action_type for s in plan.steps] == ["S>A", "A>G"]
    assert plan.metadata["cost"] == pytest.approx(0.02)


def test_zero_cost_action_is_floored_to_0_01_not_zero() -> None:
    # A single 0-cost action must report 0.01; a direct 0.015 edge then beats
    # the two-step 0.02 route.
    single = AStarPlanner(_model(_edges(("S", "G", 0.0)))).plan(_start("S"), _goal_is("G"))
    assert single is not None
    assert single.metadata["cost"] == pytest.approx(0.01)

    edges = _edges(("S", "A", 0.0), ("A", "G", 0.0), ("S", "G", 0.015))
    plan = AStarPlanner(_model(edges)).plan(_start("S"), _goal_is("G"))
    assert plan is not None
    assert [s.action_type for s in plan.steps] == ["S>G"]
    assert plan.metadata["cost"] == pytest.approx(0.015)


def test_stale_frontier_entry_is_skipped_and_search_continues() -> None:
    # A is first queued with g=5 via S>A, then improved to g=2 via S>B>A. The
    # stale g=5 entry pops after the improved one and must be skipped, not end
    # the search: the optimal route S>B>A>G (cost 12) must still be returned.
    edges = _edges(("S", "A", 5.0), ("S", "B", 1.0), ("B", "A", 1.0), ("A", "G", 10.0))
    plan = AStarPlanner(_model(edges)).plan(_start("S"), _goal_is("G"))
    assert plan is not None
    assert plan.goal_id == "goal"  # documented default
    assert [s.action_type for s in plan.steps] == ["S>B", "B>A", "A>G"]
    assert plan.metadata["cost"] == 12.0


def test_planner_is_deterministic_across_runs() -> None:
    edges, start, goal = GRAPHS["tied_optima"]
    model = _model(edges)
    runs: list[list[str]] = []
    for _ in range(3):
        plan = AStarPlanner(model).plan(_start(start), _goal_is(goal))
        assert plan is not None
        runs.append([s.action_type for s in plan.steps])
    assert runs[0] == runs[1] == runs[2]
