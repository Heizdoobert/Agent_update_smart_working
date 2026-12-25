"""Cognitive tools dispatcher and JSON Schema declarations for MCP server.

Tool handlers live in ``agent_system.mcp.handlers`` as domain mixins; this module
composes them and owns name-based dispatch, egress budgeting and session accounting.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from typing import Any

from agent_system.core import events
from agent_system.core.truncator import ContextBudget, StructuralTruncator
from agent_system.mcp.handlers import (
    ContextHandlers,
    FlowHandlers,
    MemoryHandlers,
    ProjectHandlers,
    ReasoningHandlers,
    ReflectionHandlers,
)
from agent_system.mcp.handlers.context import clear_skill_cache

__all__ = ["TOOLS_SCHEMA", "CognitiveToolsDispatcher", "clear_skill_cache"]

# Optional ``session_id`` advertised on every tool (never required) so MCP clients
# send it and the dispatcher can drive Session Token Accounting.
_SESSION_ID_PROP = {
    "type": "string",
    "description": "Optional session ID for cumulative token accounting.",
}


def _with_session_id(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Add the optional ``session_id`` property to each tool schema, never as required."""
    for tool in tools:
        schema = tool["inputSchema"]
        schema["properties"]["session_id"] = _SESSION_ID_PROP
        if "session_id" in schema.get("required", []):
            schema["required"].remove("session_id")
    return tools


TOOLS_SCHEMA: list[dict[str, Any]] = _with_session_id([
    {
        "name": "agent_plan",
        "description": "Synthesize optimal action plan using A* Search or MCTS rollout reasoning.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "initial": {
                    "type": "object",
                    "description": "Initial state dictionary of attributes.",
                },
                "goal_key": {
                    "type": "string",
                    "description": "State attribute key that marks goal completion.",
                },
                "all": {
                    "type": "boolean",
                    "description": "Fold memory from every checkout into priors, not only the current git checkout (default false).",
                },
                "goal_value": {
                    "description": "Expected value for goal_key (default: true).",
                },
                "method": {
                    "type": "string",
                    "enum": ["astar", "mcts"],
                    "description": "Planner algorithm ('astar' or 'mcts', default 'astar').",
                },
                "actions": {
                    "type": "array",
                    "description": "Optional list of action objects with name, cost, preconditions, effects.",
                    "items": {"type": "object"},
                },
                "use_memory_priors": {
                    "type": "boolean",
                    "description": "Fold Semantic/Episodic memory experience into planner priors (default: true).",
                },
            },
            "required": ["initial", "goal_key"],
        },
    },
    {
        "name": "agent_critic",
        "description": "Audit code or text artifact against strict static compliance and architectural rules.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {
                    "type": "string",
                    "description": "Source code or text artifact to audit.",
                },
                "language": {
                    "type": "string",
                    "enum": ["auto", "python", "json", "markdown", "manifest", "text"],
                    "description": "Target language/format (auto, python, json, markdown, manifest, text; default 'auto').",
                },
                "strict": {
                    "type": "boolean",
                    "description": "Require complete type annotations (Python).",
                },
            },
            "required": ["code"],
        },
    },
    {
        "name": "agent_reflect",
        "description": "In-memory self-reflection and auto-patching loop to resolve violations before output.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {
                    "type": "string",
                    "description": "Python code artifact to reflect and repair.",
                },
                "max_iterations": {
                    "type": "integer",
                    "description": "Maximum repair iterations (default 3, max 5).",
                },
                "task_id": {
                    "type": "string",
                    "description": "Optional task ID linked to the persisted reflection insight.",
                },
                "issue_key": {
                    "type": "string",
                    "description": "Optional issue key used to record the auto-recovery recipe in episodic memory.",
                },
            },
            "required": ["code"],
        },
    },
    {
        "name": "agent_memory_search",
        "description": "Search semantic memory using BM25 / FTS5 ranking.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search query terms.",
                },
                "category": {
                    "type": "string",
                    "description": "Optional category filter.",
                },
                "top_k": {
                    "type": "integer",
                    "description": "Maximum results to return (default 5, max 10).",
                },
                "expand_parents": {
                    "type": "boolean",
                    "description": "Expand top-3 results with parent trace/recipe context (default false).",
                },
                "deep": {
                    "type": "boolean",
                    "description": "Also return graph neighbours of the top 3 memories (slower; default false).",
                },
                "all": {
                    "type": "boolean",
                    "description": "Search every checkout, not only the current git checkout (default false).",
                },
                "detail_level": {
                    "type": "string",
                    "enum": ["summary", "expanded"],
                    "description": "'expanded' auto-enables expand_parents and returns full parent context (default 'summary').",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "agent_memory_index",
        "description": "Store an insight (up to 4096 bytes) in long-term semantic memory.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Insight text."},
                "task_id": {"type": "string", "description": "Optional task label — links the insight to parent traces."},
                "issue_key": {"type": "string", "description": "Optional issue/error key — links the insight to recovery_recipes."},
            },
            "required": ["text"],
        },
    },
    {
        "name": "agent_memory_recipe_record",
        "description": "Record recovery recipe or fix solution in episodic memory.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "key": {"type": "string", "description": "Error or issue key."},
                "recipe": {"type": "string", "description": "Solution recipe."},
            },
            "required": ["key", "recipe"],
        },
    },
    {
        "name": "agent_memory_recipe_get",
        "description": "Lookup recovery recipe from episodic memory.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "key": {"type": "string", "description": "Error or issue key."},
            },
            "required": ["key"],
        },
    },
    {
        "name": "flow_task_submit",
        "description": "Queue a task for the FLOW task engine listener (gated, logged to Grafana). HUMAN GATE: first ask the user which model to use and get their OK, THEN call this with confirmed=true (pass the user's model id). Without confirmed=true this tool refuses. Returns a task id.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "message": {"type": "string", "description": "Task description."},
                "model": {"type": "string", "description": "The model the user confirmed (e.g. qwen3.8:27B-256K, gemini-3.8-flash-high)."},
                "confirmed": {"type": "boolean", "description": "true only AFTER the user asked was answered and the user said OK. Never set it without that user OK."},
            },
            "required": ["message"],
        },
    },
    {
        "name": "flow_task_status",
        "description": "Status, cost and result of a queued FLOW task.",
        "inputSchema": {
            "type": "object",
            "properties": {"task_id": {"type": "string", "description": "Id from flow_task_submit."}},
            "required": ["task_id"],
        },
    },
    {
        "name": "flow_plan_create",
        "description": "Draft a step plan (DAG, files, acceptance commands) for a larger task. Nothing runs. Show the plan to the user and wait for their OK. Pass your own model id so sub-agents inherit it.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "goal": {"type": "string", "description": "What to build or fix."},
                "model": {"type": "string", "description": "Your current model id (e.g. gpt-oss-120b-medium, gemini-3.8-flash-high)."},
            },
            "required": ["goal"],
        },
    },
    {
        "name": "flow_plan_approve",
        "description": "Run an approved plan in the background: parallel sub-agents in isolated git worktrees, retries on 503, evidence report. HUMAN GATE: show the plan to the user, get their explicit OK, THEN call with confirmed=true. Without confirmed=true this tool refuses.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "plan_id": {"type": "string"},
                "confirmed": {"type": "boolean", "description": "true only AFTER the user saw the plan and said OK. Never set it without that user OK."},
            },
            "required": ["plan_id"],
        },
    },
    {
        "name": "flow_plan_status",
        "description": "Plan progress (per-step status, cost) and, when finished, the path of report.md with step / files / reason / evidence.",
        "inputSchema": {
            "type": "object",
            "properties": {"plan_id": {"type": "string"}},
            "required": ["plan_id"],
        },
    },
    {
        "name": "agent_context_prepare",
        "description": "Composite context bootstrap: fetches matched memories (with parent traces/recipes) and relevant skills in ONE call for a goal. Use before starting a new task on a local 256k model or sub-agent to cut 3-4 round-trips.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "goal": {"type": "string", "description": "Description of the task or issue to work on."},
                "root": {"type": "string", "description": "Project root directory (used to look up skills). Defaults to the server root; relative paths resolve under the server root; paths outside the server root are refused."},
                "detail_level": {
                    "type": "string",
                    "enum": ["summary", "expanded"],
                    "description": "'expanded' (default) returns full parent context; 'summary' returns clamped insights.",
                },
                "deep": {
                    "type": "boolean",
                    "description": "Also return graph neighbours of the top 3 memories (slower; default false).",
                },
                "all": {
                    "type": "boolean",
                    "description": "Use memories from every checkout, not only the current git checkout (default false).",
                },
            },
            "required": ["goal"],
        },
    },
    {
        "name": "agent_scan",
        "description": "Scan codebase manifests and extract tech stack, test runner, and coding rules.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "root": {
                    "type": "string",
                    "description": "Root path to scan. Defaults to the server root; relative paths resolve under the server root; paths outside the server root are refused.",
                },
            },
        },
    },
    {
        "name": "agent_init_auto",
        "description": "Auto-initialize brownfield project into agent_system: generate Tier 1 rules and index Tier 2 docs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "root": {
                    "type": "string",
                    "description": "Root directory of the project. Defaults to the server root; relative paths resolve under the server root; paths outside the server root are refused.",
                },
            },
        },
    },
])


# Same cap as server.py `_EVENT_FIELD_CAP` (runtime-truth Slice 2). Duplicated because server.py imports this module.
_EVENT_FIELD_CAP = 256


def _event_text(value: object) -> str:
    """Capped text for an event field. Never raises (a raising __str__ gives a placeholder)."""
    try:
        text = str(value)
    except Exception:
        text = f"<unformattable: {type(value).__name__}>"
    return text[:_EVENT_FIELD_CAP]


class CognitiveToolsDispatcher(
    MemoryHandlers,
    ReasoningHandlers,
    ReflectionHandlers,
    FlowHandlers,
    ProjectHandlers,
    ContextHandlers,
):
    """Dispatches MCP tool invocations to the in-memory agent_system cognitive modules."""

    def get_tool_definitions(self) -> list[dict[str, Any]]:
        """Return MCP compliant tools specification list."""
        return TOOLS_SCHEMA

    def dispatch(self, tool_name: str, arguments: dict[str, Any]) -> str:
        """Execute tool and return a string result bounded by the MCP context budget."""
        handler: Callable[[dict[str, Any]], object] | None = getattr(self, f"_tool_{tool_name}", None)
        if not handler:
            raise ValueError(f"Unknown tool: '{tool_name}'")
        raw_output = handler(arguments)
        budget = self._budget_for(tool_name, arguments)
        if events.enabled():
            self._report_budget(tool_name, raw_output, budget)
        shaped = self._shape_output(raw_output, budget)
        out_bytes = len(shaped.encode("utf-8"))

        # Runtime telemetry: account this dispatch's output against its budget.
        try:
            self._telemetry.record_mcp_dispatch(tool_name, out_bytes, budget)
        except Exception:
            pass  # telemetry is best-effort

        # Session token accounting (stateless-safe: only when wired + a session id present).
        if self.session_manager is not None:
            sid = arguments.get("session_id")
            if isinstance(sid, str) and sid.strip():
                try:
                    self.session_manager.record_token_usage(
                        sid,
                        out_bytes,
                        tool_name=tool_name,
                        budget_bytes=budget,
                    )
                except Exception as exc:  # never break the dispatch path
                    # Surface it on stderr: silently swallowing an accounting
                    # failure (e.g. SQLite locked) would under-count spend with
                    # no trace.
                    # Emit before the WARN print: the print formats `exc`, and a raising
                    # __str__ makes it raise, which would skip any later emit.
                    if events.enabled():
                        events.emit(
                            "session_accounting_failed",
                            _event_text(tool_name),
                            error=_event_text(exc),
                            error_type=_event_text(type(exc).__name__),
                        )
                    print(f"[agent_system] WARN: session token accounting failed: {exc}", file=sys.stderr)

        return shaped

    def _report_budget(self, tool_name: str, raw_output: Any, budget: int) -> None:
        """Emit budget_violation when raw output exceeds the egress budget. Only called with the flag on; never raises.

        Measures the same text the shaping guard measures (`truncate_payload` / `truncate_text`).
        """
        try:
            if isinstance(raw_output, str):
                text = raw_output
            elif isinstance(raw_output, dict | list):
                try:
                    text = json.dumps(raw_output, ensure_ascii=False)
                except (TypeError, ValueError):
                    text = str(raw_output)
            else:
                text = str(raw_output)
            raw_bytes = len(text.encode("utf-8"))
            if raw_bytes > budget:
                events.emit(
                    "budget_violation",
                    "output over budget",
                    tool=_event_text(tool_name),
                    raw_bytes=raw_bytes,
                    budget=budget,
                )
        except Exception:
            pass  # best-effort diagnostic; the response is unchanged

    @staticmethod
    def _budget_for(tool_name: str, arguments: dict[str, Any]) -> int:
        """Per-tool egress budget: expanded for context-heavy calls, default otherwise."""
        if tool_name == "agent_context_prepare":
            return ContextBudget.MCP_EXPANDED_BYTES
        if tool_name == "agent_memory_search" and (
            arguments.get("expand_parents") is True or arguments.get("detail_level") == "expanded"
        ):
            return ContextBudget.MCP_EXPANDED_BYTES
        return ContextBudget.MCP_DEFAULT_BYTES

    @staticmethod
    def _shape_output(raw_output: Any, max_bytes: int) -> str:
        """JSON-safe truncation: structured data always serializes back to valid JSON."""
        if isinstance(raw_output, dict | list):
            return StructuralTruncator.truncate_payload(raw_output, max_bytes=max_bytes)
        text = raw_output if isinstance(raw_output, str) else str(raw_output)
        try:
            json.loads(text)
            return StructuralTruncator.truncate_payload(text, max_bytes=max_bytes)
        except (json.JSONDecodeError, TypeError, ValueError):
            return StructuralTruncator.truncate_text(text, max_bytes=max_bytes)
