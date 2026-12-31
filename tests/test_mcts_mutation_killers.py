"""Exact-output killer tests for agent_system.reasoning.mcts.

The transition model is precondition-driven, so every fixture below builds a
real DAG/path (actions only applicable at the right stage). Randomness is
seeded, and single-path fixtures have exactly one applicable action per state,
so plan output is fully deterministic and pinned exactly.
Survivors targeted: q_value; plan goal-at-root, selection/UCB, expansion,
rollout, backprop, trajectory extraction, step building, priors, eval fallback.
"""
from __future__ import annotations

import random

import pytest

from agent_system.reasoning.mcts import MCTSNode, MCTSPlanner
from agent_system.reasoning.transition import (
    ActionDefinition,
    StateMachineTransitionModel,
    StateNode,
)


@pytest.fixture(autouse=True)
def _restore_global_rng():
    # MCTS draws from the global random module; seeding per test must not leak to other tests.
    state = random.getstate()
    yield
    random.setstate(state)

def _action(name: str, cost: float = 1.0, pre: dict | None = None, **effects) -> ActionDefinition:
    return ActionDefinition(
        name=name,
        cost=cost,
        preconditions=pre or {},
        effects=effects,
    )


def goal_at(state: StateNode) -> bool:
    return bool(state.get("at_goal"))


def root_state(stage: int = 0) -> StateNode:
    return StateNode(state_id=f"root{stage}", attributes={"stage": stage})


# --------------------------------------------------------------------------
# MCTSNode: defaults and q_value
# --------------------------------------------------------------------------
def test_node_defaults():
    st = StateNode(state_id="s0")
    n = MCTSNode(state=st)
    assert n.state is st
    assert n.parent is None
    assert n.action is None
    assert n.children == []
    assert n.visits == 0
    assert n.total_value == 0.0
    assert n.untried_actions == []


def test_node_untried_actions_same_object_and_none_default():
    acts = [_action("a")]
    n = MCTSNode(state=StateNode(state_id="s"), untried_actions=acts)
    assert n.untried_actions is acts
    assert MCTSNode(state=StateNode(state_id="s"), untried_actions=None).untried_actions == []


def test_q_value_exact_ratios():
    n = MCTSNode(state=StateNode(state_id="s"))
    n.visits, n.total_value = 4, 7.0
    assert n.q_value == 1.75
    n.visits, n.total_value = 3, -6.0
    assert n.q_value == -2.0


# --------------------------------------------------------------------------
# plan(): goal at root -> early return, no simulation
# --------------------------------------------------------------------------
def test_plan_goal_at_root_exact():
    planner = MCTSPlanner(StateMachineTransitionModel([]))
    root = StateNode(state_id="root", attributes={"at_goal": True})
    plan = planner.plan(root, goal_at, simulations=50, goal_id="g1")
    assert plan is not None
    assert plan.steps == []
    assert plan.total_score == 100.0
    assert plan.goal_id == "g1"
    assert plan.metadata["simulations"] == 0
    assert isinstance(plan.metadata["elapsed_ms"], float)
    assert plan.rationale.startswith("Initial state already satisfies goal (")
    assert plan.rationale.endswith("). Steps: 0")
    assert plan.plan_id.startswith("mcts_plan_")


# --------------------------------------------------------------------------
# plan(): no applicable action -> None
# --------------------------------------------------------------------------
def test_plan_no_actions_returns_none():
    blocked = _action("blocked", pre={"need": 1}, stage=1)
    planner = MCTSPlanner(StateMachineTransitionModel([blocked]), evaluation_fn=lambda s: 0.0)
    assert planner.plan(root_state(0), goal_at, simulations=5) is None


# --------------------------------------------------------------------------
# plan(): deterministic single path (one applicable action per state)
# --------------------------------------------------------------------------
def _path(costs=(2.5, 7.5)):
    a1 = _action("a1", costs[0], pre={"stage": 0}, stage=1)
    a2 = _action("a2", costs[1], pre={"stage": 1}, at_goal=True)
    return [a1, a2]


def test_plan_single_path_exact_output():
    random.seed(1234)
    planner = MCTSPlanner(StateMachineTransitionModel(_path()))
    plan = planner.plan(root_state(0), goal_at, simulations=30, goal_id="g2")
    assert plan is not None
    assert [s.action_type for s in plan.steps] == ["a1", "a2"]
    assert [s.step_id for s in plan.steps] == ["mcts_step_1", "mcts_step_2"]
    assert [s.description for s in plan.steps] == ["Execute a1", "Execute a2"]
    assert [s.status for s in plan.steps] == ["PENDING", "PENDING"]
    assert [s.parameters for s in plan.steps] == [{"stage": 1}, {"at_goal": True}]
    assert [s.expected_outcome for s in plan.steps] == [
        "Effects: {'stage': 1}",
        "Effects: {'at_goal': True}",
    ]
    assert plan.goal_id == "g2"
    assert plan.metadata["simulations"] == 30
    assert plan.metadata["cost"] == 10.0
    assert plan.total_score == 90.0
    assert plan.rationale == (
        "MCTS synthesized path in 30 simulations "
        f"({plan.metadata['elapsed_ms']:.1f}ms). Steps: 2"
    )
    assert plan.plan_id.startswith("mcts_plan_")


def test_plan_score_rounded_to_two_decimals():
    random.seed(7)
    planner = MCTSPlanner(StateMachineTransitionModel(_path((1 / 3, 1 / 7))))
    plan = planner.plan(root_state(0), goal_at, simulations=10)
    assert plan is not None
    assert plan.total_score == round(100.0 - (1 / 3 + 1 / 7), 2)
    assert plan.metadata["cost"] == pytest.approx(1 / 3 + 1 / 7)


# --------------------------------------------------------------------------
# plan(): two-branch UCB prefers the higher-value branch
# --------------------------------------------------------------------------
def _two_branch():
    a_good = _action("a_good", 1.0, pre={"stage": 0}, stage=1, at_goal=True)
    a_bad = _action("a_bad", 9.0, pre={"stage": 0}, stage=2)
    a_fix = _action("a_fix", 1.0, pre={"stage": 2}, at_goal=True)
    return [a_good, a_bad, a_fix]


def test_plan_two_branch_prefers_higher_value_child():
    random.seed(42)
    planner = MCTSPlanner(StateMachineTransitionModel(_two_branch()), exploration_constant=1.414)
    plan = planner.plan(root_state(0), goal_at, simulations=40)
    assert plan is not None
    assert [s.action_type for s in plan.steps] == ["a_good"]
    assert plan.metadata["cost"] == 1.0
    assert plan.total_score == 99.0


# --------------------------------------------------------------------------
# plan(): action priors (rollout weighting + selection bonus)
# --------------------------------------------------------------------------
def _prior_branch():
    a1 = _action("a1", 1.0, pre={"stage": 0}, stage=1)
    a1b = _action("a1b", 1.0, pre={"stage": 1}, at_goal=True)
    a2 = _action("a2", 1.0, pre={"stage": 0}, at_goal=True)
    return [a1, a1b, a2]


def test_plan_prior_favours_heavily_weighted_action():
    random.seed(77)
    planner = MCTSPlanner(StateMachineTransitionModel(_prior_branch()), action_priors={"a1": 100.0})
    plan = planner.plan(root_state(0), goal_at, simulations=30)
    assert plan is not None
    assert [s.action_type for s in plan.steps] == ["a1", "a1b"]
    assert plan.metadata["cost"] == 2.0
    assert plan.total_score == 98.0
