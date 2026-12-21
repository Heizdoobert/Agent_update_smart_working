#!/usr/bin/python3.11 -I
import json
import os
import sys

FLAG = "/run/flowexec/handover_only"
TARGET = "/ctl/handover.md"
def flag_present(path: str) -> bool:
  try:
    os.lstat(path)
    return True
  except FileNotFoundError:
    return False
  except OSError:
    return True  # fail closed
def decide(raw: str, flag: str) -> str | None:
  if not flag_present(flag):
    return None
  try:
    d = json.loads(raw)
    if d["tool_name"] in ("Write", "Read") and d["tool_input"]["file_path"] == TARGET:
      return None
  except Exception:
    pass
  return "handover_only: only Read/Write of /ctl/handover.md is allowed now"
def main(argv: list[str]) -> int:
  flag = argv[2] if len(argv) == 3 and argv[1] == "--flag" else FLAG
  try:
    reason = decide(sys.stdin.read(), flag)
  except BaseException:
    reason = "handover_only: internal error"
  if reason:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": reason}}))
  return 0
if __name__ == "__main__":
  sys.exit(main(sys.argv))
