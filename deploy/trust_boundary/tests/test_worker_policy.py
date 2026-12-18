import json
import os
import pathlib
import subprocess

import pytest

P = pathlib.Path(__file__).resolve().parents[1] / "policy" / "worker"
HOOK_CMD = "/usr/bin/python3.11 -I /etc/claude-code/hooks/handover_only.py"
ENV = {"PYTHONDONTWRITEBYTECODE": "1"}
def run(raw: str, *args: str, env: dict[str, str] | None = None) -> str:
  r = subprocess.run(["/usr/bin/python3.11", "-I", "-B", str(P / "hooks/handover_only.py"), *args], input=raw, capture_output=True,
                     text=True, timeout=10, env={**ENV, **(env or {})})
  assert r.returncode == 0
  return str(json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"]) if r.stdout else "allow"
def call(tool: str, **ti: object) -> str:
  return json.dumps({"tool_name": tool, "tool_input": ti})
def test_flag_logic(tmp_path: pathlib.Path) -> None:
  f = tmp_path / "flag"
  assert run(call("Bash", command="ls"), "--flag", str(f)) == "allow"      # no flag: everything passes
  assert run("not json", "--flag", str(f)) == "allow"                       # no flag: even garbage is not the hook's business
  f.write_text("")
  assert run(call("Write", file_path="/ctl/handover.md"), "--flag", str(f)) == "allow"
  assert run(call("Read", file_path="/ctl/handover.md"), "--flag", str(f)) == "allow"   # W1: Write needs a prior Read to overwrite
  for raw in (call("Write", file_path="/ctl/checkpoint.json"), call("Write", file_path="/ctl/../ctl/handover.md"),
        call("Edit", file_path="/ctl/handover.md"), call("Bash", command="ls"), call("Read", file_path="/x"), "not json",
        # W1: Read is allowed for the exact handover path only
        call("Read", file_path="/ctl/checkpoint.json"), call("Read", file_path="/ctl/handover.md.bak"),
        call("Read", file_path="/ctl/handover.md/x"), call("Read", file_path="/ctl/../ctl/handover.md"),
        call("Read", file_path="/x/ctl/handover.md"), call("Read", file_path="/ctl/handover.md "), call("Read"),
        '{"tool_name": "Read", "tool_input": {"file_path": ["/ctl/handover.md"]}}',
        '{"tool_name": "Read", "tool_input": {"file_path": null}}', '{"tool_name": "Read"}',
        call("Grep", file_path="/ctl/handover.md"), call("Glob", file_path="/ctl/handover.md"),
        # fail closed on every malformed shape while the flag is set
        "", "[]", "null", '{"tool_name": "Write"}', '{"tool_input": {"file_path": "/ctl/handover.md"}}',
        '{"tool_name": ["Write"], "tool_input": {"file_path": "/ctl/handover.md"}}',
        '{"tool_name": "Write", "tool_input": {"file_path": ["/ctl/handover.md"]}}',
        '{"tool_name": "Write", "tool_input": "/ctl/handover.md"}',
        call("Write", file_path="/ctl/handover.md "), call("Write", file_path="ctl/handover.md"),
        call("write", file_path="/ctl/handover.md"), call("Task", file_path="/ctl/handover.md"),
        call("mcp__x__y", file_path="/ctl/handover.md"), call("NotebookEdit", file_path="/ctl/handover.md")):
    assert run(raw, "--flag", str(f)) == "deny"
def test_deny_output_shape(tmp_path: pathlib.Path) -> None:
  f = tmp_path / "flag"
  f.write_text("")
  r = subprocess.run(["/usr/bin/python3.11", "-I", "-B", str(P / "hooks/handover_only.py"), "--flag", str(f)], input=call("Bash"),
                     capture_output=True, text=True, timeout=10, env=ENV)
  o = json.loads(r.stdout)["hookSpecificOutput"]
  assert o["hookEventName"] == "PreToolUse" and o["permissionDecisionReason"].startswith("handover_only:")
def test_flag_directory_counts_as_present(tmp_path: pathlib.Path) -> None:
  assert run(call("Bash"), "--flag", str(tmp_path)) == "deny"
def test_unreadable_flag_path_fails_closed(tmp_path: pathlib.Path) -> None:
  (tmp_path / "plain").write_text("")
  assert run(call("Bash"), "--flag", str(tmp_path / "plain" / "flag")) == "deny"   # NotADirectoryError is not "absent"
  if os.geteuid() != 0:
    d = tmp_path / "locked"
    d.mkdir()
    d.chmod(0)
    try:
      assert run(call("Bash"), "--flag", str(d / "flag")) == "deny"   # PermissionError
    finally:
      d.chmod(0o700)
  (tmp_path / "dang").symlink_to(tmp_path / "nowhere")
  assert run(call("Bash"), "--flag", str(tmp_path / "dang")) == "deny"   # W2: dangling symlink counts as present (lstat)
  assert run(call("Bash"), "--flag", str(tmp_path / "no_such_dir" / "flag")) == "allow"   # plain absence
def test_env_cannot_move_flag(tmp_path: pathlib.Path) -> None:
  f = tmp_path / "flag"
  f.write_text("")
  assert run(call("Bash", command="ls"), env={"HANDOVER_FLAG": str(f), "FLOWEXEC_FLAG": str(f)}) == "allow"
@pytest.mark.parametrize("args", [("--flag",), ("--flag", "{f}", "extra"), ("--bogus", "{f}"), ("{f}",)])
def test_bad_argv_uses_default_flag(tmp_path: pathlib.Path, args: tuple[str, ...]) -> None:
  f = tmp_path / "flag"
  f.write_text("")
  assert not os.path.exists("/run/flowexec/handover_only")
  assert run(call("Bash"), *(a.format(f=f) for a in args)) == "allow"
def test_worker_settings() -> None:
  s = json.loads((P / "managed-settings.json").read_text())
  assert "Agent" in s["permissions"]["deny"] and {"Bash", "Edit", "Write"} <= set(s["permissions"]["allow"])
  assert not {"Bash", "Edit", "Write"} & set(s["permissions"]["deny"])
  assert set(s["permissions"]["allow"]) == {"Read", "Grep", "Glob", "Edit", "Write", "NotebookEdit", "Bash"}
  mcp = {"mcp__agent-system__*", "mcp__caveman__*", "mcp__airtest__*", "mcp__filesystem__*", "mcp__claude-in-chrome__*"}
  assert mcp <= set(s["permissions"]["deny"])
  assert s["permissions"]["disableBypassPermissionsMode"] == "disable"
  assert all(s[k] is True for k in ("allowManagedPermissionRulesOnly", "allowManagedHooksOnly",
                                    "allowManagedMcpServersOnly", "strictPluginOnlyCustomization"))
  assert len(s["hooks"]["PreToolUse"]) == 1 and len(s["hooks"]["PreToolUse"][0]["hooks"]) == 1
  h = s["hooks"]["PreToolUse"][0]
  assert h["matcher"] == "*" and h["hooks"][0]["command"] == HOOK_CMD and h["hooks"][0]["type"] == "command"
  assert s["env"] == {"ENABLE_CLAUDEAI_MCP_SERVERS": "false"}   # S-1 CLAUDEAI_KEY=yes; spec A.7 "No MCP servers"
  assert json.loads((P / "managed-mcp.json").read_text()) == {"mcpServers": {}}
def test_hook_file_and_tree_clean() -> None:
  assert (P / "hooks/handover_only.py").read_text().startswith("#!/usr/bin/python3.11 -I\n")
  assert not list(P.rglob("__pycache__")) and not list(P.rglob("*.pyc"))   # B1-T5a copies the whole tree
