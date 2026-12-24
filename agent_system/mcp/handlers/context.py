"""Composite context bootstrap handler plus cached skill matching."""

from __future__ import annotations

import json
import sys
from bisect import bisect_right
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict

from agent_system.core.contracts import EmbedderProtocol
from agent_system.core.truncator import ContextBudget, StructuralTruncator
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

# agent_context_prepare cuts only a payload over MCP_EXPANDED_BYTES, and fits it under that, so the
# generic egress truncator never runs (its list rule keeps the front and would lose rank 2).
_GOAL_BYTES = 2048  # echoed goal of a payload that is over, as JSON


def _size(obj: Any) -> int:
    return len(json.dumps(obj, ensure_ascii=False).encode("utf-8"))


def _cut_json(text: str, budget: int) -> str:
    """Cut ``text`` until its JSON form, quotes included, fits in ``budget`` bytes."""
    if _size(text) <= budget:
        return text

    def size_at(limit: int) -> int:
        return _size(StructuralTruncator.truncate_text(text, max_bytes=limit))

    # Bisect for the longest cut that fits: JSON escapes inflate parts of a text up to six times.
    limit = bisect_right(range(budget + 1), budget, key=size_at) - 1
    return StructuralTruncator.truncate_text(text, max_bytes=max(limit, 0))


def _shares(sizes: list[int], budget: int) -> list[int]:
    """Split ``budget``, smallest first: what fits an equal share of the rest stays whole."""
    shares = [0] * len(sizes)
    for left, i in zip(range(len(sizes), 0, -1), sorted(range(len(sizes)), key=sizes.__getitem__), strict=True):
        shares[i] = min(sizes[i], budget // left)
        budget -= shares[i]
    return shares


def _fit(items: list[dict[str, Any]], budget: int) -> list[dict[str, Any]]:
    """Fit memories and skills into ``budget`` bytes of JSON without dropping one; every cut is marked."""
    fitted: list[dict[str, Any]] = []
    for item, share in zip(items, _shares([_size(i) for i in items], budget), strict=True):
        keys = [k for k, v in item.items() if isinstance(v, str)]
        room = share - _size({**item, **dict.fromkeys(keys, "")}) + 2 * len(keys)  # 2: quotes of a text
        # Half the share at least: odd fields that are not text must not empty the texts. truncate_json drops those.
        cuts = _shares([_size(item[k]) for k in keys], max(room, share // 2))
        cut = {**item, **{k: _cut_json(item[k], n) for k, n in zip(keys, cuts, strict=True)}}
        fitted.append(StructuralTruncator.truncate_json(cut, max_bytes=share))  # type: ignore[arg-type]
    return fitted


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
            max_bytes=sys.maxsize,  # no cut in search: it would lose low ranks; cut below instead
            **self._memory_scope(root, args),
        )
        items = [self._memory_item_payload(r) for r in results]

        # 2. Anti 'Lost in the Middle' ordering: best memory first, second-best last.
        if len(items) > 2:
            items = [items[0], *items[2:], items[1]]
        elif len(items) == 2:
            items = [items[0], items[1]]

        # 3. Skills matched against the goal (best-effort, never fatal);
        #    'expanded' also returns the full skill instructions.
        skills: list[dict[str, Any]] = self._match_skills(goal, root, expanded=detail_level == "expanded")

        # 4. Cut only what is over: the goal echo (both searches used the full goal), then the items.
        cap = ContextBudget.MCP_EXPANDED_BYTES
        info = {"budget_info": {"bytes_used": cap, "budget_bytes": cap}}  # widest form, to reserve its room
        frame: dict[str, Any] = {"goal": goal, "detail_level": detail_level, "memories": [], "matched_skills": []}
        if _size({**frame, "memories": items, "matched_skills": skills, **info}) > cap:
            frame["goal"] = goal = _cut_json(goal, _GOAL_BYTES)
            everything = [*items, *skills]
            fitted = _fit(everything, cap - _size({**frame, **info}) - 2 * len(everything))  # 2: ", "
            items, skills = fitted[: len(items)], fitted[len(items) :]

        # Size is measured over the four content keys, exactly as before the budget_info was attached.
        sized: dict[str, Any] = {
            "goal": goal,
            "detail_level": detail_level,
            "memories": items,
            "matched_skills": skills,
        }
        budget_info: dict[str, int] = {
            "bytes_used": _size(sized),
            "budget_bytes": ContextBudget.MCP_EXPANDED_BYTES,
        }
        return ContextPrepareResult(
            goal=goal,
            detail_level=detail_level,
            memories=items,
            matched_skills=skills,
            budget_info=budget_info,
        )
