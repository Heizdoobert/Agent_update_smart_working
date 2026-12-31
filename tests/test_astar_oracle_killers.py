"""Killers for reasoning.astar on explicit edge tables; action name is "src>dst"."""

from __future__ import annotations

import pytest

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


def test_zero_max_expansions_returns_none_even_at_goal() -> None:
    edges = _edges(("S", "G", 1.0))
    assert AStarPlanner(_model(edges), max_expansions=0).plan(_start("S"), _goal_is("S")) is None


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
