"""Plan command: A* / MCTS planner with memory priors."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from agent_system.cli.commands.common import _read_input
from agent_system.memory.episodic import EpisodicMemory
from agent_system.memory.semantic import SemanticMemory, checkout_of, resolve_db_path
from agent_system.reasoning.astar import AStarPlanner
from agent_system.reasoning.mcts import MCTSPlanner
from agent_system.reasoning.transition import (
    ActionDefinition,
    StateMachineTransitionModel,
    StateNode,
    goal_predicate,
)
from agent_system.sdk.registry import PluginRegistry
from agent_system.storage.sqlite_store import SQLiteStore


def cmd_plan(args: argparse.Namespace) -> int:
    # Lập kế hoạch bằng A* hoặc MCTS từ mô hình trạng thái + tập action
    """Execute A* or MCTS planning from state model."""
    initial_raw = _read_input(args.initial)
    if not initial_raw:
        sys.stderr.write("Error: Missing initial state JSON (--initial or stdin).\n")
        return 1

    # Parse trạng thái ban đầu thành StateNode
    init_dict = json.loads(initial_raw)
    initial_state = StateNode(state_id="init", attributes=init_dict)

    # Gom tập action: từ --actions hoặc từ plugin của project hiện tại
    action_defs: list[ActionDefinition] = []
    if args.actions:
        actions_raw = _read_input(args.actions)
        if not actions_raw:
            sys.stderr.write("Error: Missing actions JSON (--actions).\n")
            return 1

        actions_data = json.loads(actions_raw)
        action_defs = [
            ActionDefinition(
                name=a["name"],
                cost=a.get("cost", 1.0),
                preconditions=a.get("preconditions", {}),
                effects=a.get("effects", {}),
            )
            for a in actions_data
        ]
    else:
        # Fallback: lấy action từ plugin nếu project có đăng ký
        try:
            registry = PluginRegistry(allowed_roots=[Path.cwd()])
            plugin = registry.load_plugin(Path.cwd())
            if plugin:
                action_defs = registry.get_all_actions()
        except Exception as e:
            sys.stderr.write(f"Warning: Failed to load plugin actions: {e}\n")

    if not action_defs:
        sys.stderr.write("Error: No action definitions found via --actions or project plugin.\n")
        return 1

    # Xây mô hình chuyển trạng thái từ tập action
    model = StateMachineTransitionModel(action_defs)
    goal_key = args.goal_key
    goal_val: Any = True
    # goal-value có thể là JSON (số, bool, object) hoặc chuỗi thường
    if args.goal_value is not None:
        try:
            goal_val = json.loads(args.goal_value)
        except (json.JSONDecodeError, TypeError):
            goal_val = args.goal_value

    # Hàm kiểm tra trạng thái đã đạt goal chưa
    is_goal = goal_predicate(goal_key, goal_val)

    # Chọn thuật toán: MCTS (mô phỏng ngẫu nhiên) hoặc A* (tìm đường tối ưu)
    # Priors kinh nghiệm từ Semantic/Episodic memory (batch 1 lần trước vòng lặp search)
    from agent_system.reasoning.priors import MemoryPriorEstimator, PriorEstimationResult

    priors: PriorEstimationResult = PriorEstimationResult()
    if not args.no_memory_priors:
        try:
            store = SQLiteStore(resolve_db_path(Path.cwd()))
            estimator = MemoryPriorEstimator(
                semantic_memory=SemanticMemory(store=store),
                episodic_memory=EpisodicMemory(store=store, checkout=checkout_of(Path.cwd())),
            )
            priors = estimator.estimate(action_defs, goal_context=goal_key)
        except Exception:
            priors = PriorEstimationResult()  # storage lỗi -> planner thuần túy

    if priors.warnings:
        for w in priors.warnings:
            sys.stderr.write(f"Memory warning for action '{w['action']}': {w['recipe']}\n")

    planner: AStarPlanner | MCTSPlanner
    if args.method == "mcts":
        planner = MCTSPlanner(
            model,
            max_rollout_depth=args.max_depth,
            action_priors=priors.action_bonuses or None,
        )
        plan = planner.plan(initial_state, is_goal, simulations=args.simulations)
    else:
        planner = AStarPlanner(model, cost_multipliers=priors.cost_multipliers or None)
        plan = planner.plan(initial_state, is_goal)

    if not plan:
        sys.stderr.write("Planning failed: No valid path found to goal.\n")
        return 1

    # In kết quả dạng JSON: các bước cần thực hiện để đạt goal
    output: dict[str, Any] = {
        "plan_id": plan.plan_id,
        "goal_id": plan.goal_id,
        "score": plan.total_score,
        "rationale": plan.rationale,
        "steps": [{"step": s.step_id, "action": s.action_type, "params": s.parameters} for s in plan.steps],
    }
    if priors.warnings:
        output["memory_warnings"] = priors.warnings
    sys.stdout.write(json.dumps(output, indent=2, ensure_ascii=False) + "\n")
    return 0
