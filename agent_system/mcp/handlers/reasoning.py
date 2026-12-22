"""Planner tool handler (A* / MCTS with memory priors)."""

from __future__ import annotations

import json
from typing import Any

from agent_system.mcp.handlers.base import HandlerBase
from agent_system.memory.episodic import EpisodicMemory
from agent_system.memory.semantic import SemanticMemory, checkout_of
from agent_system.reasoning.astar import AStarPlanner
from agent_system.reasoning.mcts import MCTSPlanner
from agent_system.reasoning.priors import MemoryPriorEstimator, PriorEstimationResult
from agent_system.reasoning.transition import (
    ActionDefinition,
    StateMachineTransitionModel,
    StateNode,
    goal_predicate,
)
from agent_system.sdk.registry import PluginRegistry


class ReasoningHandlers(HandlerBase):
    """Handlers for the agent_plan tool."""

    def _tool_agent_plan(self, args: dict[str, Any]) -> str:
        initial_dict = args.get("initial", {})
        goal_key = args.get("goal_key", "")
        goal_val = args.get("goal_value", True)
        method = args.get("method", "astar")

        initial_state = StateNode("init", initial_dict)
        actions_raw = args.get("actions")
        action_defs: list[ActionDefinition] = []

        if actions_raw:
            action_defs = [
                ActionDefinition(
                    name=a["name"],
                    cost=a.get("cost", 1.0),
                    preconditions=a.get("preconditions", {}),
                    effects=a.get("effects", {}),
                )
                for a in actions_raw
            ]
        else:
            try:
                registry = PluginRegistry(allowed_roots=[self.root_path])
                plugin = registry.load_plugin(self.root_path)
                if plugin:
                    action_defs = registry.get_all_actions()
            except Exception:
                pass

        if not action_defs:
            return "Error: No actions provided via arguments or project plugin."

        model = StateMachineTransitionModel(action_defs)

        is_goal = goal_predicate(goal_key, goal_val)

        # Experience priors (batched once, before the search loop — zero LLM).
        priors: PriorEstimationResult = PriorEstimationResult()
        if args.get("use_memory_priors", True):
            try:
                priors = MemoryPriorEstimator(
                    semantic_memory=SemanticMemory(store=self.store),
                    episodic_memory=EpisodicMemory(
                        store=self.store, checkout=checkout_of(self.root_path), any_checkout=args.get("all") is True
                    ),
                    checkout=self._memory_scope(self.root_path, args).get("checkout"),
                ).estimate(action_defs, goal_context=goal_key)
            except Exception:
                priors = PriorEstimationResult()  # storage unavailable -> plain planner

        planner: AStarPlanner | MCTSPlanner
        if method == "mcts":
            planner = MCTSPlanner(model, max_rollout_depth=15, action_priors=priors.action_bonuses or None)
            plan = planner.plan(initial_state, is_goal, simulations=50)
        else:
            planner = AStarPlanner(model, cost_multipliers=priors.cost_multipliers or None)
            plan = planner.plan(initial_state, is_goal)

        if plan is None:
            # Unreachable goal: clean JSON instead of AttributeError on plan.steps
            return json.dumps(
                {
                    "plan_id": None,
                    "status": "unreachable",
                    "score": 0.0,
                    "step_count": 0,
                    "steps": [],
                    "warnings": priors.warnings,
                },
                indent=2,
            )

        steps = [
            {"step_id": s.step_id, "action": s.action_type, "params": s.parameters}
            for s in plan.steps
        ]
        payload: dict[str, Any] = {
            "plan_id": plan.plan_id,
            "score": plan.total_score,
            "step_count": len(steps),
            "steps": steps,
        }
        if priors.warnings:
            payload["memory_warnings"] = priors.warnings
        return json.dumps(payload, indent=2)
