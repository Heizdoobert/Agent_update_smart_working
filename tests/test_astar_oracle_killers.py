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
