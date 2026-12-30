"""Composite context bootstrap handler plus cached skill matching."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict

from agent_system.core.contracts import EmbedderProtocol
from agent_system.core.truncator import ContextBudget, _cut_json, _fit, _json_bytes, sandwich
from agent_system.mcp.handlers.base import HandlerBase
from agent_system.memory.semantic import SemanticMemory

if TYPE_CHECKING:
    from agent_system.skills.registry import SkillRegistry

class ContextPrepareError(TypedDict):
    error: str


class ContextPrepareResult(TypedDict):
    goal: str
    detail_level: str
    memories: list[dict[str, Any]]
    matched_skills: list[dict[str, str]]
    budget_info: dict[str, int]


# Module-level registry cache: root path -> SkillRegistry. Avoids re-scanning the
# skill tree on every _match_skills call within a session.
_SKILL_REGISTRY_CACHE: dict[str, SkillRegistry] = {}

# agent_context_prepare cuts only what is over the retrieval caps, and fits it under them, so the
# generic egress truncator never runs (its list rule keeps the front and would lose rank 2).
_GOAL_BYTES = 2048  # echoed goal of a payload that is over, as JSON


def clear_skill_cache() -> None:
    """Drop all cached skill registries (used by tests; also safe for hot reload)."""
    _SKILL_REGISTRY_CACHE.clear()


class ContextHandlers(HandlerBase):
    """Handlers for agent_context_prepare plus the skill-matching helpers it uses."""

    def _get_skill_registry(self, root: Path) -> SkillRegistry | None:
        """Return a cached SkillRegistry for ``root`` (avoids re-scanning disk per call)."""
        cached = _SKILL_REGISTRY_CACHE.get(str(root))
        if cached is not None:
            return cached
        try:
            from agent_system.skills.registry import SkillRegistry

            registry = SkillRegistry(allowed_roots=[root])
            registry.scan_directory(root)
        except (PermissionError, OSError, ValueError):
            return None
        _SKILL_REGISTRY_CACHE[str(root)] = registry
        return registry

    @staticmethod
    def _skill_embedder() -> EmbedderProtocol | None:
        """Shared optional embedder for vector skill search (None -> keyword-only)."""
        try:
            from agent_system.memory import embedder as _embedder_mod

            return _embedder_mod
        except Exception:
            return None

    def _match_skills(self, goal: str, root: Path, expanded: bool = False) -> list[dict[str, str]]:
        """Hybrid skill match (keyword + vector RRF) over a cached registry.

        Returns name/description/path plus an ``instructions`` excerpt — clamped
        to a 200-char snippet by default, full body when ``expanded``.
        """
        registry = self._get_skill_registry(root)
        if registry is None:
            return []
        try:
            matches = registry.search_skills(goal, top_k=5, embedder=self._skill_embedder())
        except Exception:
            matches = []
        results: list[dict[str, str]] = []
        for skill in matches:
            entry: dict[str, str] = {
                "name": skill.name,
                "description": skill.description,
                "path": skill.path,
            }
            instructions = skill.instructions if expanded else skill.instructions[:200]
            if instructions:
                entry["instructions"] = instructions
            results.append(entry)
        return results

    def _tool_agent_context_prepare(self, args: dict[str, Any]) -> ContextPrepareError | ContextPrepareResult:
        goal = str(args.get("goal", "")).strip()
        if not goal:
            return ContextPrepareError(error="empty goal")
        root = self._resolve_root(args.get("root"))
        detail_level = args.get("detail_level") or "expanded"
        if detail_level not in ("summary", "expanded"):
            detail_level = "expanded"
        expand_parents = detail_level == "expanded"

        # 1. Memories (semantic + parent expansion, budgeted inside SemanticMemory)
        memory = SemanticMemory(store=self.store)
        results = memory.search(
            goal,
            top_k=5,
            expand_parents=expand_parents,
            deep=args.get("deep") is True,
            max_bytes=sys.maxsize,  # no cut in search: it would lose low ranks; cut below instead
            **self._memory_scope(root, args),
        )
        items = [self._memory_item_payload(r) for r in results]

        # 2. Anti 'Lost in the Middle' ordering: best memory first, second-best last.
        items = sandwich(items)

        # 3. Skills matched against the goal (best-effort, never fatal);
        #    'expanded' also returns the full skill instructions.
        skills: list[dict[str, Any]] = self._match_skills(goal, root, expanded=detail_level == "expanded")

        # 4. Cut only what is over: the goal echo (both searches used the full goal), then the items.
        cap = ContextBudget.RETRIEVAL_PAYLOAD_BYTES
        info = {"budget_info": {"bytes_used": cap, "budget_bytes": cap}}  # widest form, to reserve its room
        frame: dict[str, Any] = {"goal": goal, "detail_level": detail_level, "memories": [], "matched_skills": []}
        if _json_bytes({**frame, "memories": items, "matched_skills": skills, **info}) > cap or any(
            _json_bytes(i) > ContextBudget.RETRIEVAL_ITEM_BYTES for i in [*items, *skills]
        ):
            frame["goal"] = goal = _cut_json(goal, _GOAL_BYTES)
            everything = [*items, *skills]
            fitted = _fit(everything, cap - _json_bytes({**frame, **info}) - 2 * len(everything))  # 2: ", "
            items, skills = fitted[: len(items)], fitted[len(items) :]

        # Size is measured over the four content keys, exactly as before the budget_info was attached.
        sized: dict[str, Any] = {
            "goal": goal,
            "detail_level": detail_level,
            "memories": items,
            "matched_skills": skills,
        }
        budget_info: dict[str, int] = {
            "bytes_used": _json_bytes(sized),
            "budget_bytes": cap,
        }
        return ContextPrepareResult(
            goal=goal,
            detail_level=detail_level,
            memories=items,
            matched_skills=skills,
            budget_info=budget_info,
        )
