#!/usr/bin/python3.11 -I
import json
import sys

TYPES = {"lookup-haiku", "lookup-sonnet"}
MODELS = {"haiku", "sonnet"}
MCP_OK = {"mcp__agent-bridge__plan_submit", "mcp__agent-memory__inbox_add", "mcp__agent-memory__approved_search"}
AGENT_NAMES = {"Agent", "Task"}   # S-1: the hook sees "Agent", permission_denials records "Task"
# G6 fail-closed (errata E-77): E-37 allow list minus Agent and MCP; every other tool name is denied
BUILTIN_OK = {"Read", "Grep", "Glob", "SendMessage", "AskUserQuestion", "ToolSearch"}
def decide(raw: str) -> str | None:
  try:
    d = json.loads(raw)
    name = d["tool_name"]
    if name.startswith("mcp__"):   # F-16: exact-name allowlist
      return None if name in MCP_OK else f"MCP tool not allowed: {name!r:.80}"
    if name not in AGENT_NAMES:
      return None if name in BUILTIN_OK else f"tool not allowed: {name!r:.80}"
    ti = d["tool_input"]
    st, model, bg, iso = ti.get("subagent_type"), ti.get("model"), ti.get("run_in_background"), ti.get("isolation")
  except Exception:
    return "malformed hook input"
  if not (isinstance(st, str) and st in TYPES):
    return f"subagent_type not allowed: {st!r:.60}"
  if not (isinstance(model, str) and model in MODELS):
    return f"model missing or not haiku/sonnet: {model!r:.60}"
  if iso is not None:   # "remote" leaves the bind and uid boundary; "worktree" is a write
    return f"isolation denied: {iso!r:.40}"
  return None if bg is None or bg is False else "run_in_background denied"
def main() -> int:
  try:
    reason = decide(sys.stdin.read())
  except BaseException:
    reason = "internal error"
  if reason:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": "agent_spawn_guard: " + reason}}))
  return 0
if __name__ == "__main__":
  sys.exit(main())
