import fnmatch
import json
import os
import pathlib
import subprocess

import pytest

P = pathlib.Path(__file__).resolve().parents[1] / "policy" / "agent"
# constants from S-1.md "Resolution (2026-12-18)" and ASK USER-S1 (`i=A f=A`; S1-e PASS, so no fallback)
DEPTH, AGENTS_DIR, CLAUDEAI, S1E_FALLBACK = "1", ".claude/agents", True, False
MCP_OK = ["mcp__agent-bridge__plan_submit", "mcp__agent-memory__inbox_add", "mcp__agent-memory__approved_search"]
OK = {"subagent_type": "lookup-haiku", "model": "haiku"}
# E-37 allow list minus Agent and MCP: the only other tool names the hook lets through (errata E-77)
BUILTIN_OK = ["Read", "Grep", "Glob", "SendMessage", "AskUserQuestion", "ToolSearch"]
HOOK_CMD = "/usr/bin/python3.11 -I /etc/claude-code/hooks/agent_spawn_guard.py"
def decision(raw: str) -> str:
  r = subprocess.run(["/usr/bin/python3.11", "-I", "-B", str(P / "hooks/agent_spawn_guard.py")], input=raw, capture_output=True,
                     text=True, timeout=10, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
  assert r.returncode == 0
  return str(json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"]) if r.stdout else "allow"
def call(tool_name: str = "Agent", /, **kw: object) -> str:
  return json.dumps({"tool_name": tool_name, "tool_input": {k: v for k, v in {**OK, **kw}.items() if v != "<absent>"}})
def tool(name: str) -> str:
  return json.dumps({"tool_name": name, "tool_input": {}})
W = "deny" if S1E_FALLBACK else "allow"   # S1-e fallback: every Agent call is denied
BAD: tuple[dict[str, object], ...] = ({"subagent_type": "Explore"}, {"subagent_type": "worker-opus"},
  {"model": "<absent>"}, {"model": "opus"},
  {"isolation": "remote"}, {"isolation": "worktree"}, {"isolation": ""},   # A2: any isolation value is denied
  {"subagent_type": "lookup-haiku "}, {"model": "Haiku"})
CASES = ([(call(), W), (call(subagent_type="lookup-sonnet", model="sonnet"), W), (call(isolation=None), W),
  (call(run_in_background=True), W), (call(run_in_background=False), W), (call("Task", run_in_background=True), W)]   # DEC-4
  + [(tool(n), "allow") for n in BUILTIN_OK]
  # A3 fail-closed: every other tool name is denied (Monitor runs a shell; WebFetch/WebSearch are egress)
  + [(tool(n), "deny") for n in ("Monitor", "WebFetch", "WebSearch", "PowerShell", "SomeFutureTool", "", "agent", "read",
                                  "Read ", "Skill", "Write", "Bash")]
  + [(call(**k), "deny") for k in BAD]
  # S-1 notes: the hook sees "Agent", permission_denials records "Task"; the guard treats both alike
  + [(call("Task"), W)] + [(call("Task", **k), "deny") for k in BAD]
  + [(r, "deny") for r in ("not json", "", "[]", '{"tool_input": 5}', '{"tool_name": null, "tool_input": {}}', '{"tool_name": "Agent"}',
                            '{"tool_name": "Agent", "tool_input": []}', '{"tool_name": "Agent", "tool_input": "x"}',
                            '{"tool_name": "Task", "tool_input": []}', '{"tool_name": "Task", "tool_input": "x"}',
                            '{"tool_name": 5, "tool_input": {}}', '{"tool_name": ["Read"], "tool_input": {}}',
                            json.dumps({"tool_input": OK}))]   # missing tool_name is denied even with a valid spawn input
  + [(tool(m), "allow") for m in MCP_OK]
  + [(tool(n), "deny") for n in ("mcp__caveman__caveman_compress", "mcp__claude_ai_Gmail__x",
                                  "mcp__agent-bridge__other", "mcp__agent-memory__drop",
                                  "mcp__agent-bridge__plan_submit ", "MCP__agent-bridge__plan_submit")])
@pytest.mark.parametrize("raw,want", CASES)
def test_hook(raw: str, want: str) -> None:
  assert decision(raw) == want
def test_settings() -> None:
  s = json.loads((P / "managed-settings.json").read_text())
  need = {"Write", "Edit", "NotebookEdit", "Bash", "Agent(model:opus)", "Agent(model:fable)"} | {f"Agent({n})" for n in
      "Explore Plan claude-code-guide general-purpose claude statusline-setup web-fetch worker-opus worker-sonnet worker-haiku".split()}
  need |= {"Monitor", "WebFetch", "WebSearch"}   # A3: explicit deny kept as a second layer to the hook allowlist
  need |= {"mcp__claude-in-chrome__*", "mcp__airtest__*", "mcp__filesystem__*"}   # E-38 (keep Chrome deny), E-30 / spec 6.1
  deny = s["permissions"]["deny"]
  assert need <= set(deny) and "mcp__*" not in deny
  assert not [d for d in deny for m in MCP_OK if fnmatch.fnmatchcase(m, d)]
  assert set(s["permissions"]["allow"]) == {"Read", "Grep", "Glob", "Agent", "SendMessage", "AskUserQuestion", "ToolSearch", *MCP_OK}
  assert s["permissions"]["disableBypassPermissionsMode"] == "disable"
  assert all(s[k] is True for k in ("allowManagedPermissionRulesOnly", "allowManagedHooksOnly",
                                    "allowManagedMcpServersOnly", "strictPluginOnlyCustomization"))
  h = s["hooks"]["PreToolUse"][0]
  assert h["matcher"] == "*" and h["hooks"][0]["command"] == HOOK_CMD
  env = {"CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS": "3"}
  if DEPTH != "NONE":
    env["CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH"] = DEPTH
  if CLAUDEAI:
    env["ENABLE_CLAUDEAI_MCP_SERVERS"] = "false"
  assert s["env"] == env
  assert json.loads((P / "managed-mcp.json").read_text()) == {"mcpServers": {}}
  for m in ("haiku", "sonnet") if AGENTS_DIR != "NONE" and not S1E_FALLBACK else ():
    t = (P / AGENTS_DIR / f"lookup-{m}.md").read_text()
    assert t.startswith("---\n") and f"\nname: lookup-{m}\n" in t and "\ntools: Read, Grep, Glob\n" in t and f"\nmodel: {m}\n" in t
  assert (P / "hooks/agent_spawn_guard.py").read_text().startswith("#!/usr/bin/python3.11 -I\n")
  assert not list(P.rglob("__pycache__")) and not list(P.rglob("*.pyc"))   # A5: B1-T5a copies the whole tree
  assert not (P / "agents").exists()   # S-1 (S1-i alt B): an `agents/` dir under the managed dir is not loaded
