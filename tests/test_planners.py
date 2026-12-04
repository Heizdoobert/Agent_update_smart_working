"""Tests for A* and MCTS Planners."""

import time

import pytest

from agent_system.reasoning.astar import AStarPlanner
from agent_system.reasoning.mcts import MCTSPlanner
from agent_system.reasoning.transition import (
    ActionDefinition,
    StateMachineTransitionModel,
    StateNode,
)


@pytest.fixture
def workflow_environment():
    initial_state = StateNode(
        state_id="init",
        attributes={"auth": False, "data_loaded": False, "report_generated": False},
    )

    actions = [
        ActionDefinition(
            name="login",
            cost=1.0,
            preconditions={"auth": False},
            effects={"auth": True},
        ),
        ActionDefinition(
            name="load_data",
            cost=2.0,
            preconditions={"auth": True, "data_loaded": False},
            effects={"data_loaded": True},
        ),
        ActionDefinition(
            name="generate_report_efficient",
            cost=1.0,
            preconditions={"data_loaded": True, "report_generated": False},
            effects={"report_generated": True},
        ),
        ActionDefinition(
            name="expensive_shortcut",
            cost=20.0,
            preconditions={"auth": True, "report_generated": False},
            effects={"report_generated": True},
        ),
    ]

    model = StateMachineTransitionModel(actions)
    is_goal = lambda s: s.get("report_generated") is True

    return initial_state, model, is_goal


def test_astar_finds_optimal_path(workflow_environment):
    initial_state, model, is_goal = workflow_environment

    planner = AStarPlanner(model)
    t0 = time.time()
    plan = planner.plan(initial_state, is_goal, goal_id="generate_report")
    elapsed_ms = (time.time() - t0) * 1000

    assert plan is not None
    assert len(plan.steps) == 3
    # Verifies it selected the optimal (cheapest) path: login -> load_data -> generate_report_efficient (cost 4)
    step_names = [s.action_type for s in plan.steps]
    assert step_names == ["login", "load_data", "generate_report_efficient"]
    assert "expensive_shortcut" not in step_names
    # Sub-second latency check (<100ms)
    assert elapsed_ms < 100.0


def test_mcts_planner(workflow_environment):
    initial_state, model, is_goal = workflow_environment

    planner = MCTSPlanner(model, max_rollout_depth=10)
    t0 = time.time()
    plan = planner.plan(initial_state, is_goal, simulations=50, goal_id="mcts_report")
    elapsed_ms = (time.time() - t0) * 1000

    assert plan is not None
    assert len(plan.steps) >= 2
    # Check that execution of the plan reaches the goal
    state = initial_state
    for step in plan.steps:
        # Find action
        act = next(a for a in model.actions if a.name == step.action_type)
        state, _, _, _ = model.step(state, act)

    assert is_goal(state) is True
    # Fast rollout check (<100ms)
    assert elapsed_ms < 100.0


def test_mcts_planner_already_at_goal(workflow_environment):
    initial_state, model, _ = workflow_environment
    goal_state = StateNode("goal_init", attributes={"report_generated": True})
    planner = MCTSPlanner(model)
    plan = planner.plan(goal_state, is_goal=lambda s: s.get("report_generated") is True)
    assert plan is not None
    assert len(plan.steps) == 0
    assert plan.total_score == 100.0


def test_mcts_planner_unreachable_goal(workflow_environment):
    initial_state, model, _ = workflow_environment
    planner = MCTSPlanner(model, max_rollout_depth=3)
    plan = planner.plan(initial_state, is_goal=lambda s: s.get("impossible_flag") is True, simulations=10)
    assert plan is None


def test_mcts_planner_score_from_trajectory(workflow_environment):
    initial_state, model, is_goal = workflow_environment
    planner = MCTSPlanner(model, max_rollout_depth=10)
    plan = planner.plan(initial_state, is_goal, simulations=50)
    assert plan is not None
    expected_cost = sum(
        next(a.cost for a in model.actions if a.name == step.action_type)
        for step in plan.steps
    )
    assert plan.total_score == round(max(0.0, 100.0 - expected_cost), 2)


# ── Chặng 3: memory-guided experience priors ─────────────────────────────────


@pytest.fixture
def memory_env(tmp_path, monkeypatch):
    """Real SQLite store + Semantic/Episodic memories with the embedder OFF
    (keyword-only search, fully deterministic, no ONNX latency)."""
    from agent_system.memory import embedder
    from agent_system.memory.episodic import EpisodicMemory
    from agent_system.memory.semantic import SemanticMemory
    from agent_system.storage.sqlite_store import SQLiteStore

    monkeypatch.setattr(embedder, "embed", lambda t, query=False: None)
    store = SQLiteStore(tmp_path / "priors.db")
    return {
        "store": store,
        "semantic": SemanticMemory(store=store),
        "episodic": EpisodicMemory(store=store),
    }


def test_prior_estimator_empty_when_no_memories():
    from agent_system.reasoning.priors import MemoryPriorEstimator

    est = MemoryPriorEstimator(semantic_memory=None, episodic_memory=None)
    actions = [ActionDefinition(name="noop", cost=1.0)]
    result = est.estimate(actions, goal_context="goal")
    assert result.cost_multipliers == {}
    assert result.action_bonuses == {}
    assert result.warnings == []


def test_prior_estimator_recipe_penalizes_action(memory_env):
    from agent_system.reasoning.priors import MemoryPriorEstimator

    memory_env["episodic"].record_recipe("flaky_deploy", "re-run with --retry-limit 2 and clear the cache")
    est = MemoryPriorEstimator(
        semantic_memory=memory_env["semantic"], episodic_memory=memory_env["episodic"]
    )
    actions = [
        ActionDefinition(name="flaky_deploy", cost=1.0),
        ActionDefinition(name="solid_deploy", cost=1.0),
    ]
    result = est.estimate(actions, goal_context="deploy")
    assert result.cost_multipliers["flaky_deploy"] == 1.5
    assert result.action_bonuses["flaky_deploy"] == -10.0
    assert {"action": "flaky_deploy", "recipe": "re-run with --retry-limit 2 and clear the cache"} in result.warnings
    # Unknown action stays neutral (no spurious prior)
    assert "solid_deploy" not in result.cost_multipliers
    assert "solid_deploy" not in result.action_bonuses


def test_prior_estimator_reinforced_action_discounts_cost(memory_env):
    from agent_system.reasoning.priors import MemoryPriorEstimator

    mem = memory_env["semantic"]
    # Two identical documents: with the embedder ON they dedupe-merge into
    # rc=2; with it OFF they stay rc=1. Expected values are computed from the
    # row actually stored, so the assertion holds in both environments.
    mem.index_document("rein-1", "fast_deploy finished the release pipeline in 3 minutes, zero retries")
    mem.index_document("rein-2", "fast_deploy finished the release pipeline in 3 minutes, zero retries")
    row = memory_env["store"].execute_with_retry(
        lambda cur: cur.execute("SELECT reinforcement_count FROM semantic_memories WHERE item_id = 'rein-1'").fetchone()
    )
    rc = int(row["reinforcement_count"])
    assert rc >= 1

    est = MemoryPriorEstimator(semantic_memory=mem, episodic_memory=memory_env["episodic"])
    actions = [ActionDefinition(name="fast_deploy", cost=1.0)]
    result = est.estimate(actions, goal_context="release pipeline")
    assert result.cost_multipliers["fast_deploy"] == max(0.6, 1.0 - 0.05 * min(rc, 6))
    assert result.action_bonuses["fast_deploy"] == min(15.0, 2.5 * rc)
    assert result.warnings == []
    assert 0.6 <= result.cost_multipliers["fast_deploy"] < 1.0  # discount, safe bound


def test_prior_estimator_semantic_bonus_capped_at_15_for_high_reinforcement(memory_env):
    """Spec lock: bonus = min(15, 2.5*rc) — caps at 15.0 once rc >= 7 (not 20)."""
    from agent_system.reasoning.priors import MemoryPriorEstimator

    mem = memory_env["semantic"]
    mem.index_document("rein-cap", "turbo_cache cut warmup time by half on the game build farm")
    # Force a high reinforcement count (rc >= 7): the cap branch the old
    # clamp(-20..20) implementation got wrong (17.5/20 instead of 15).
    rc = 8
    memory_env["store"].execute_with_retry(
        lambda cur: cur.execute(
            "UPDATE semantic_memories SET reinforcement_count = ? WHERE item_id = 'rein-cap'", (rc,)
        )
    )
    est = MemoryPriorEstimator(semantic_memory=mem, episodic_memory=None)
    actions = [ActionDefinition(name="turbo_cache", cost=1.0)]
    result = est.estimate(actions, goal_context="game build farm")
    assert result.action_bonuses["turbo_cache"] == min(15.0, 2.5 * rc) == 15.0
    # cost multiplier still uses min(rc, 6) per spec
    assert result.cost_multipliers["turbo_cache"] == max(0.6, 1.0 - 0.05 * min(rc, 6))


def test_astar_prefers_reinforced_action_and_avoids_recipe(memory_env):
    from agent_system.reasoning.priors import MemoryPriorEstimator

    # Same two paths, identical action cost = 1.0; experience must break the tie.
    actions = [
        ActionDefinition(name="login", cost=1.0, preconditions={}, effects={"auth": True}),
        ActionDefinition(name="build_safe", cost=1.0, preconditions={"auth": True}, effects={"done": True}),
        ActionDefinition(name="build_risky", cost=1.0, preconditions={"auth": True}, effects={"done": True}),
    ]
    memory_env["episodic"].record_recipe("build_risky", "use build_safe instead: build_risky corrupted the artifact index")
    mem = memory_env["semantic"]
    mem.index_document("rein-a", "build_safe produced a green artifact for the nightly build")
    mem.index_document("rein-b", "build_safe produced a green artifact for the nightly build")

    est = MemoryPriorEstimator(semantic_memory=mem, episodic_memory=memory_env["episodic"])
    priors = est.estimate(actions, goal_context="nightly build")
    assert priors.cost_multipliers["build_safe"] < 1.0
    assert priors.cost_multipliers["build_risky"] == 1.5
    assert any(w["action"] == "build_risky" for w in priors.warnings)

    model = StateMachineTransitionModel(actions)
    initial = StateNode(state_id="init", attributes={"auth": False, "done": False})
    planner = AStarPlanner(model, cost_multipliers=priors.cost_multipliers)
    plan = planner.plan(initial, is_goal=lambda s: s.get("done") is True)
    assert plan is not None
    step_names = [s.action_type for s in plan.steps]
    assert "build_safe" in step_names
    assert "build_risky" not in step_names
    # And the baseline (no priors) never crashes and stays optimal-cost
    baseline = AStarPlanner(model).plan(initial, is_goal=lambda s: s.get("done") is True)
    assert baseline is not None


def test_mcts_priors_converge_to_preferred_branch_in_few_simulations():
    # Two root branches, equal cost; prior must steer selection to path_b.
    actions = [
        ActionDefinition(name="path_a", cost=1.0, preconditions={}, effects={"stage": "a"}),
        ActionDefinition(name="path_b", cost=1.0, preconditions={}, effects={"stage": "b"}),
    ]
    model = StateMachineTransitionModel(actions)
    initial = StateNode(state_id="init", attributes={})
    is_goal = lambda s: s.get("stage") == "b"

    planner = MCTSPlanner(model, max_rollout_depth=8, action_priors={"path_b": 15.0})
    plan = planner.plan(initial, is_goal, simulations=10)  # few sims, prior-driven
    assert plan is not None
    assert len(plan.steps) == 1
    assert plan.steps[0].action_type == "path_b"

    # No priors: same budget, no crash (behavior stays the original random policy)
    plain = MCTSPlanner(model, max_rollout_depth=8)
    assert plain.plan(initial, is_goal, simulations=10) is not None
