"""FLOW task-engine and plan tool handlers (delegate to the flow CLI bridge)."""

from __future__ import annotations

from typing import Any

from agent_system import flow
from agent_system.mcp.handlers.base import HandlerBase


class FlowHandlers(HandlerBase):
    """Handlers for flow_task_* and flow_plan_* tools."""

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
