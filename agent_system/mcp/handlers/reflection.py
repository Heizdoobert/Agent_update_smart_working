"""Critic and self-reflection tool handlers."""

from __future__ import annotations

import json
from typing import Any

from agent_system.core.contracts import CriticProtocol
from agent_system.core.truncator import ContextBudget
from agent_system.mcp.handlers.base import HandlerBase
from agent_system.memory.episodic import EpisodicMemory
from agent_system.memory.semantic import SemanticMemory, checkout_of
from agent_system.reflection.adapters.config_rules import (
    MarkdownRulesCritic,
    PluginManifestCritic,
)
from agent_system.reflection.adapters.python_ast import PythonAstCritic
from agent_system.reflection.critic import CriticEngine, SchemaCritic
from agent_system.reflection.llm_patcher import default_patcher
from agent_system.reflection.reflector import SelfReflector


class ReflectionHandlers(HandlerBase):
    """Handlers for agent_critic and agent_reflect tools."""

    def _tool_agent_critic(self, args: dict[str, Any]) -> str:
        code = args.get("code", "")
        language = args.get("language", "auto")
        strict = args.get("strict", False)

        if language == "auto":
            clean = code.strip()
            if clean.startswith("# "):
                language = "markdown"
            elif clean.startswith("{") and ("rules_path" in clean or "entrypoint" in clean):
                language = "manifest"
            elif clean.startswith("{") or clean.startswith("["):
                language = "json"
            else:
                language = "python"

        critics: list[CriticProtocol] = []
        if language == "python":
            critics.append(PythonAstCritic(require_type_annotations=strict))
        elif language == "markdown":
            critics.append(MarkdownRulesCritic())
        elif language == "manifest":
            critics.append(PluginManifestCritic())
        elif language == "json":
            critics.append(SchemaCritic())
        else:
            critics.append(PythonAstCritic())

        engine = CriticEngine(critics)
        report = engine.evaluate(code)
        diagnostics = [
            {"code": d.code, "message": d.message, "severity": d.severity, "line": d.line}
            for d in report.diagnostics
        ]
        return json.dumps(
            {
                "status": report.verdict.status.value,
                "score": report.verdict.score,
                "summary": report.verdict.summary,
                "diagnostics": diagnostics,
                "suggestions": report.suggestions,
            },
            indent=2,
        )

    def _tool_agent_reflect(self, args: dict[str, Any]) -> str:
        code = args.get("code", "")
        max_iter = min(args.get("max_iterations", 3), 5)
        task_id = args.get("task_id")
        issue_key = args.get("issue_key")

        engine = CriticEngine([PythonAstCritic()])
        reflector = SelfReflector(
            engine,
            custom_patcher=default_patcher(),
            max_iterations=max_iter,
            semantic=SemanticMemory(store=self.store),
            episodic=EpisodicMemory(store=self.store, checkout=checkout_of(self.root_path)),
            task_id=str(task_id) if task_id else None,
            issue_key=str(issue_key) if issue_key else None,
            checkout=checkout_of(self.root_path),
        )
        result = reflector.reflect_and_patch(code)
        # Return a structured JSON payload, consistent with _tool_agent_critic and
        # _tool_agent_plan (both emit json.dumps(...)), instead of the bare
        # repaired artifact string. Consumers can read success/score/recipe_recorded
        # directly without scraping the artifact.
        final_report = result.history[-1] if result.history else None
        payload = {
            "success": result.success,
            "status": final_report.verdict.status.value if final_report else "UNKNOWN",
            "score": final_report.verdict.score if final_report else None,
            "artifact": result.final_artifact,
            "message": result.message,
            "recipe_recorded": result.recipe_recorded,
            "llm_patched": result.llm_patched,
            "requires_review": result.requires_review,
        }
        # The egress truncator would drop the artifact and not say that it was the repaired code.
        whole = json.dumps(payload, ensure_ascii=False).encode("utf-8", "surrogatepass")
        if len(whole) > ContextBudget.MCP_DEFAULT_BYTES:
            size = len(result.final_artifact.encode("utf-8", "surrogatepass"))
            changed = "differs from" if result.final_artifact != code else "is the same as"
            payload["artifact"] = (
                f"[ARTIFACT LEFT OUT: its {size} bytes do not fit in the result. It {changed} the input. "
                "Send the code in smaller parts.]"
            )
        return json.dumps(payload, indent=2)
