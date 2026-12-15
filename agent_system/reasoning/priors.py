"""Memory-guided experience priors for the A* / MCTS planners.

Batches one SemanticMemory + EpisodicMemory lookup pass per action BEFORE
planning (zero LLM, zero DB queries inside the search loop) and produces
safe, bounded numeric priors:

- ``cost_multipliers``: edge-cost multipliers for :class:`AStarPlanner`,
  clamped to ``[0.6, 2.5]`` (never negative or infinite).
- ``action_bonuses``: selection/rollout bonuses for :class:`MCTSPlanner`,
  clamped to ``[-20.0, +20.0]``.
- ``warnings``: recovery recipes for actions that previously failed.

If both memories are ``None``/empty (or any lookup fails) the estimator
returns empty maps, and planners behave exactly as before.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from agent_system.core.contracts import MemoryItem
from agent_system.memory.episodic import EpisodicMemory
from agent_system.memory.semantic import SemanticMemory
from agent_system.metrics import RuntimeTelemetryCollector, get_default_telemetry
from agent_system.reasoning.transition import ActionDefinition

COST_MULT_RANGE: tuple[float, float] = (0.6, 2.5)
BONUS_RANGE: tuple[float, float] = (-20.0, 20.0)

RECIPE_COST_MULTIPLIER = 1.5
RECIPE_ACTION_BONUS = -10.0
SEMANTIC_ACTION_BONUS_CAP = 15.0
SEMANTIC_TOP_K = 2


@dataclass
class PriorEstimationResult:
    """Bounded, planner-ready experience priors plus remediation warnings."""

    cost_multipliers: dict[str, float] = field(default_factory=dict)
    action_bonuses: dict[str, float] = field(default_factory=dict)
    warnings: list[dict[str, str]] = field(default_factory=list)


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


class MemoryPriorEstimator:
    """One-shot, deterministic prior estimation from Semantic + Episodic memory."""

    def __init__(
        self,
        semantic_memory: SemanticMemory | None = None,
        episodic_memory: EpisodicMemory | None = None,
        telemetry: RuntimeTelemetryCollector | None = None,
        checkout: str | None = None,
    ) -> None:
        self.semantic_memory = semantic_memory
        self.episodic_memory = episodic_memory
        self.checkout = checkout  # checkout tag of the caller; None = unscoped (no git checkout known)
        self._telemetry = telemetry if telemetry is not None else get_default_telemetry()

    def estimate(
        self,
        actions: list[ActionDefinition],
        goal_context: str = "",
    ) -> PriorEstimationResult:
        """Estimate priors for ``actions`` in a single batched pass.

        Precedence per action:
        1. ``recovery_recipe`` keyed by the action name (episodic) — the action
           previously failed: penalize mildly (prefer a safer route) and attach
           the recipe as a warning.
        2. A non-error semantic ``MemoryItem`` mentioning the action with
           ``reinforcement_count >= 1`` — the action previously succeeded:
           reward it proportionally.

        All lookups are best-effort: any storage error degrades that action to
        the neutral prior (multiplier 1.0 / bonus 0.0).
        """
        result = PriorEstimationResult()
        if not actions:
            return result

        for action in actions:
            name = action.name

            # 1) Episodic: recovery recipe attached directly to this action.
            recipe = self._safe_lookup_recipe(name)
            if recipe:
                result.cost_multipliers[name] = _clamp(
                    RECIPE_COST_MULTIPLIER, *COST_MULT_RANGE
                )
                result.action_bonuses[name] = _clamp(
                    RECIPE_ACTION_BONUS, *BONUS_RANGE
                )
                result.warnings.append({"action": name, "recipe": recipe})
                continue

            # 2) Semantic: reinforced (successful) experience about this action.
            item = self._best_semantic_match(name, goal_context)
            if item is not None and item.reinforcement_count >= 1:
                rc = min(int(item.reinforcement_count), 6)
                result.cost_multipliers[name] = _clamp(
                    1.0 - 0.05 * rc, *COST_MULT_RANGE
                )
                result.action_bonuses[name] = min(
                    SEMANTIC_ACTION_BONUS_CAP, 2.5 * float(item.reinforcement_count)
                )

        # Runtime telemetry: count actions that received a non-neutral prior.
        hits = sum(
            1
            for a in actions
            if result.cost_multipliers.get(a.name, 1.0) != 1.0
            or result.action_bonuses.get(a.name, 0.0) != 0.0
        )
        try:
            self._telemetry.record_prior_estimation(hits, len(actions))
        except Exception:
            pass  # telemetry is best-effort

        return result

    # ── Safe lookups (never raise into the planner) ──────────────────────────

    def _safe_lookup_recipe(self, action_name: str) -> str | None:
        if self.episodic_memory is None:
            return None
        try:
            row = self.episodic_memory.lookup_recipe(action_name)
        except Exception:
            return None
        if not row:
            return None
        recipe = row.get("recipe")
        return str(recipe) if recipe else None

    def _best_semantic_match(
        self, action_name: str, goal_context: str
    ) -> MemoryItem | None:
        """Top semantic hit mentioning the action, or ``None``.

        ``expand_parents=False`` keeps the lookup to the insight text (fast,
        no parent-trace fetches). The action name must appear in the content —
        a semantic hit about an unrelated topic must never bias this action.
        """
        if self.semantic_memory is None:
            return None
        query = f"{action_name} {goal_context}".strip()
        if not query:
            return None
        try:
            hits = self.semantic_memory.search(
                query, top_k=SEMANTIC_TOP_K, expand_parents=False, checkout=self.checkout, include_untagged=True
            )
        except Exception:
            return None
        for item in hits:
            if item is None:
                continue
            # Non-error experience only: items linked to a failure (issue key)
            # are remediation notes, not reinforcement for the action.
            if item.source_issue_key:
                continue
            if action_name and action_name in (item.content or ""):
                return item
        return None
