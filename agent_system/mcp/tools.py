"""Cognitive tools dispatcher and JSON Schema declarations for MCP server."""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path
from typing import Any

from agent_system import flow
from agent_system.core import events
from agent_system.core.contracts import CriticProtocol, MemoryItem
from agent_system.core.session import SessionManager
from agent_system.core.truncator import ContextBudget, StructuralTruncator
from agent_system.memory.episodic import EpisodicMemory
from agent_system.memory.semantic import SemanticMemory, checkout_key, checkout_of, git_toplevel
from agent_system.metrics import RuntimeTelemetryCollector, get_default_telemetry
from agent_system.reasoning.astar import AStarPlanner
from agent_system.reasoning.mcts import MCTSPlanner
from agent_system.reasoning.priors import MemoryPriorEstimator, PriorEstimationResult
from agent_system.reasoning.transition import (
    ActionDefinition,
    StateMachineTransitionModel,
    StateNode,
)
from agent_system.reflection.adapters.config_rules import (
    MarkdownRulesCritic,
    PluginManifestCritic,
)
from agent_system.reflection.adapters.python_ast import PythonAstCritic
from agent_system.reflection.critic import CriticEngine, SchemaCritic
from agent_system.reflection.llm_patcher import default_patcher
from agent_system.reflection.reflector import SelfReflector
from agent_system.sdk.ingestion import KnowledgeIngester
from agent_system.sdk.registry import PluginRegistry
from agent_system.sdk.scanner import CodebaseScanner
from agent_system.storage.sqlite_store import SQLiteStore

TOOLS_SCHEMA: list[dict[str, Any]] = [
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
                "root": {"type": "string", "description": "Project root directory (used to look up skills; default current directory)."},
                "detail_level": {
                    "type": "string",
                    "enum": ["summary", "expanded"],
                    "description": "'expanded' (default) returns full parent context; 'summary' returns clamped insights.",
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
                    "description": "Root path to scan (default current directory).",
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
                    "description": "Root directory of the project (default current directory).",
                },
            },
        },
    },
]

# ── P1-1: declare `session_id` on every tool (optional, never required) ──────
# The dispatcher already reads `arguments.get("session_id")` (line 345) to
# drive Session Token Accounting, but no tool advertised the field in its
# inputSchema — so MCP clients (Claude Desktop, Cursor, …) never sent it.
# Adding it to `properties` (NOT `required`) makes the field discoverable via
# tools/list while remaining fully backward-compatible.
_SESSION_ID_PROP = {
    "type": "string",
    "description": "Optional session ID for cumulative token accounting.",
}
for _tool in TOOLS_SCHEMA:
    _tool["inputSchema"]["properties"]["session_id"] = _SESSION_ID_PROP
    # Explicitly ensure `session_id` is NOT in required (defensive; the
    # normalization above only adds to properties, but a future edit might
    # accidentally add it — this guard keeps the contract intact).
    if "session_id" in _tool["inputSchema"].get("required", []):
        _tool["inputSchema"]["required"].remove("session_id")
del _tool, _SESSION_ID_PROP  # don't leak module-level names

# Module-level registry cache: root path -> (SkillRegistry, hits). Avoids
# re-scanning the skill tree on every _match_skills call within a session.
_SKILL_REGISTRY_CACHE: dict[str, tuple[Any, int]] = {}


def clear_skill_cache() -> None:
    """Drop all cached skill registries (used by tests; also safe for hot reload)."""
    _SKILL_REGISTRY_CACHE.clear()


# Same cap as server.py `_EVENT_FIELD_CAP` (runtime-truth Slice 2). Duplicated because server.py imports this module.
_EVENT_FIELD_CAP = 256


def _event_text(value: object) -> str:
    """Capped text for an event field. Never raises (a raising __str__ gives a placeholder)."""
    try:
        text = str(value)
    except Exception:
        text = f"<unformattable: {type(value).__name__}>"
    return text[:_EVENT_FIELD_CAP]


class CognitiveToolsDispatcher:
    """Dispatches MCP tool invocations to the in-memory agent_system cognitive modules."""

    def __init__(
        self,
        root_path: str | Path = ".",
        session_manager: SessionManager | None = None,
        telemetry: RuntimeTelemetryCollector | None = None,
    ) -> None:
        self.root_path = Path(root_path).resolve()
        self._store: SQLiteStore | None = None
        self.session_manager = session_manager
        self._telemetry = telemetry if telemetry is not None else get_default_telemetry()

    @property
    def store(self) -> SQLiteStore:
        """Lazily initialize shared concurrency-safe SQLite store."""
        if self._store is None:
            self._store = SQLiteStore()
        return self._store

    def get_tool_definitions(self) -> list[dict[str, Any]]:
        """Return MCP compliant tools specification list."""
        return TOOLS_SCHEMA

    def dispatch(self, tool_name: str, arguments: dict[str, Any]) -> str:
        """Execute tool and return a string result bounded by the MCP context budget."""
        handler = getattr(self, f"_tool_{tool_name}", None)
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

    @staticmethod
    def _memory_scope(root: Path, args: dict[str, Any]) -> dict[str, Any]:
        """search() kwargs for the git checkout of ``root``; ``all: true`` or a non-git root = unscoped."""
        top = None if args.get("all") is True else git_toplevel(root)
        if top is None:
            return {}
        return {"checkout": checkout_key(top), "include_untagged": True}  # pre-checkout rows have no owner

    @staticmethod
    def _memory_item_payload(r: MemoryItem) -> dict[str, Any]:
        """Serialize one MemoryItem for MCP egress (full content when expanded)."""
        return {
            "item_id": r.item_id,
            "score": r.score,
            "category": r.category,
            "content": r.content,
            "source_task_id": r.source_task_id,
            "source_issue_key": r.source_issue_key,
            "reinforcement_count": r.reinforcement_count,
        }

    def _get_skill_registry(self, root: Path) -> Any:
        """Return a cached SkillRegistry for ``root`` (avoids re-scanning disk per call)."""
        entry = _SKILL_REGISTRY_CACHE.get(str(root))
        if entry is not None:
            return entry[0]
        try:
            from agent_system.skills.registry import SkillRegistry

            registry = SkillRegistry(allowed_roots=[root])
            registry.scan_directory(root)
        except (PermissionError, OSError, ValueError):
            return None
        _SKILL_REGISTRY_CACHE[str(root)] = (registry, 1)
        return registry

    @staticmethod
    def _skill_embedder() -> Any:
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

        def is_goal(state: StateNode) -> bool:
            val = state.get(goal_key)
            return bool(val == goal_val)

        # Experience priors (batched once, before the search loop — zero LLM).
        priors: PriorEstimationResult = PriorEstimationResult()
        if args.get("use_memory_priors", True):
            try:
                priors = MemoryPriorEstimator(
                    semantic_memory=SemanticMemory(store=self.store),
                    episodic_memory=EpisodicMemory(store=self.store),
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
            episodic=EpisodicMemory(store=self.store),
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
        }
        return json.dumps(payload, indent=2)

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
            max_bytes=ContextBudget.MCP_EXPANDED_BYTES,
            **self._memory_scope(self.root_path, args),
        )
        return [self._memory_item_payload(r) for r in results]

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
        memory = EpisodicMemory(store=self.store)
        memory.record_recipe(key, recipe)
        return f"Successfully recorded recovery recipe for key '{key}'."

    def _tool_agent_memory_recipe_get(self, args: dict[str, Any]) -> str:
        key = args.get("key", "")
        memory = EpisodicMemory(store=self.store)
        found = memory.lookup_recipe(key)
        return found["recipe"] if found else f"No recipe found for key '{key}'."

    def _tool_flow_task_submit(self, args: dict[str, Any]) -> str:
        message = str(args.get("message", "")).strip()
        if not message:
            return "error: empty message"
        if args.get("confirmed") is not True:
            return ("awaiting your OK: ask the user which model to use and get their explicit confirmation, "
                    "then call flow_task_submit again with confirmed=true (and the user's model id)")
        model = str(args.get("model", "")).strip()
        return flow.run("enqueue", message, *(["--model", model] if model else []), "--confirm")

    def _tool_flow_task_status(self, args: dict[str, Any]) -> str:
        return flow.run("status", str(args.get("task_id", "")))

    def _tool_flow_plan_create(self, args: dict[str, Any]) -> str:
        goal = str(args.get("goal", "")).strip()
        if not goal:
            return "error: empty goal"
        model = str(args.get("model", "")).strip()
        return flow.run("plan", goal, *(["--model", model] if model else []), timeout=400)

    def _tool_flow_plan_approve(self, args: dict[str, Any]) -> str:
        if args.get("confirmed") is not True:
            return ("awaiting your OK: show the plan to the user, get their explicit approval, "
                    "then call flow_plan_approve again with confirmed=true")
        return flow.run("approve", str(args.get("plan_id", "")), "--confirm")

    def _tool_flow_plan_status(self, args: dict[str, Any]) -> str:
        return flow.run("status", str(args.get("plan_id", "")))

    def _tool_agent_scan(self, args: dict[str, Any]) -> str:
        root = args.get("root") or str(self.root_path)
        scanner = CodebaseScanner(root_path=root)
        manifest = scanner.scan()
        return json.dumps(manifest.to_dict(), indent=2)

    def _tool_agent_init_auto(self, args: dict[str, Any]) -> str:
        root = args.get("root") or str(self.root_path)
        scanner = CodebaseScanner(root_path=root)
        manifest = scanner.scan()
        ingester = KnowledgeIngester(root_path=root)
        res = ingester.ingest(manifest)
        return json.dumps(
            {
                "status": "SUCCESS",
                "rules_path": str(res.rules_path),
                "rules_bytes": res.rules_bytes,
                "chunks_indexed": res.chunks_indexed,
                "manifest": manifest.to_dict(),
            },
            indent=2,
        )

    def _tool_agent_context_prepare(self, args: dict[str, Any]) -> dict[str, Any]:
        goal = str(args.get("goal", "")).strip()
        if not goal:
            return {"error": "empty goal"}
        root = Path(args.get("root") or str(self.root_path)).resolve()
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
            max_bytes=ContextBudget.MCP_EXPANDED_BYTES,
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
        skills = self._match_skills(goal, root, expanded=detail_level == "expanded")

        payload = {
            "goal": goal,
            "detail_level": detail_level,
            "memories": items,
            "matched_skills": skills,
        }
        payload["budget_info"] = {
            "bytes_used": len(json.dumps(payload, ensure_ascii=False).encode("utf-8")),
            "budget_bytes": ContextBudget.MCP_EXPANDED_BYTES,
        }
        return payload
