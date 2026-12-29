"""Semantic and episodic memory tool handlers."""

from __future__ import annotations

import sys
import uuid
from typing import Any

from agent_system.core.truncator import ContextBudget, StructuralTruncator, _fit, sandwich
from agent_system.mcp.handlers.base import HandlerBase
from agent_system.memory.episodic import EpisodicMemory
from agent_system.memory.semantic import SemanticMemory, checkout_of, git_toplevel


class MemoryHandlers(HandlerBase):
    """Handlers for agent_memory_* tools."""

    def _tool_agent_memory_search(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        query = str(args.get("query", ""))
        category = args.get("category")
        top_k = max(1, min(int(args.get("top_k", 5)), 10))  # output tokens are the cost
        expand_parents = bool(args.get("expand_parents", False))
        if args.get("detail_level") == "expanded":
            expand_parents = True

        memory = SemanticMemory(store=self.store)
        results = memory.search(
            query,
            category=category,
            top_k=top_k,
            expand_parents=expand_parents,
            max_bytes=sys.maxsize,  # no cut in search: it would drop low ranks; cut below instead
            deep=args.get("deep") is True,
            **self._memory_scope(self.root_path, args),
        )
        items = sandwich([self._memory_item_payload(r) for r in results])
        return _fit(items, ContextBudget.RETRIEVAL_PAYLOAD_BYTES - 2 * len(items))  # 2: ", " and the brackets

    def _tool_agent_memory_index(self, args: dict[str, Any]) -> str:
        text = StructuralTruncator.truncate_text(str(args.get("text", "")), max_bytes=4096)
        if not text:
            return "error: empty text"
        task_id = str(args.get("task_id", "bridge"))
        issue_key = args.get("issue_key")
        metadata = {"task_id": task_id, "checkout": checkout_of(self.root_path)}
        if issue_key:
            metadata["issue_key"] = str(issue_key)
        SemanticMemory(store=self.store).index_document(
            item_id=f"ins-{uuid.uuid4().hex[:12]}",
            content=text,
            category="core_knowledge",
            metadata=metadata,
        )
        return "indexed 1"

    def _tool_agent_memory_recipe_record(self, args: dict[str, Any]) -> str:
        key = args.get("key", "")
        recipe = args.get("recipe", "")
        memory = EpisodicMemory(store=self.store, checkout=checkout_of(self.root_path))
        memory.record_recipe(key, recipe)
        return f"Successfully recorded recovery recipe for key '{key}'."

    def _tool_agent_memory_recipe_get(self, args: dict[str, Any]) -> str:
        key = args.get("key", "")
        memory = EpisodicMemory(
            store=self.store, checkout=checkout_of(self.root_path), any_checkout=git_toplevel(self.root_path) is None
        )
        found = memory.lookup_recipe(key)
        if not found:
            return f"No recipe found for key '{key}'."
        return StructuralTruncator.truncate_payload(found["recipe"], max_bytes=ContextBudget.RETRIEVAL_ITEM_BYTES)
