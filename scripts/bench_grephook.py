#!/usr/bin/env python3
"""p50/p95 wall time of the grep symbol hook (subprocess, incl. interpreter start) on 50 real `rg -n` hits."""

from __future__ import annotations

import json
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNS = 30
FILES, PER_FILE, HITS = 10, 8, 50


def make_payload() -> tuple[str, int]:
    files = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "agent_system").rglob("*.py") if p.stat().st_size > 8000)[:FILES]
    lines: list[str] = []
    for f in files:
        out = subprocess.run(["rg", "-n", "--no-heading", r"^\s+def ", f], capture_output=True, text=True, cwd=ROOT).stdout
        lines += [f"{f}:{ln}" for ln in out.splitlines()[:PER_FILE]]
    lines = lines[:HITS]
    return json.dumps(
        {
            "hook_event_name": "PostToolUse",
            "cwd": str(ROOT),
            "tool_name": "Bash",
            "tool_input": {"command": "rg -n 'def ' agent_system"},
            "tool_response": {"stdout": "\n".join(lines) + "\n", "stderr": "", "interrupted": False, "isImage": False},
        }
    ), len(lines)


def bench(payload: str, env_extra: dict[str, str]) -> tuple[list[float], str]:
    env = {**os.environ, "PYTHONPATH": str(ROOT), **env_extra}
    times: list[float] = []
    out = ""
    for _ in range(RUNS + 1):  # first run warms the page cache, not counted
        t0 = time.perf_counter()
        cmd = [sys.executable, "-m", "agent_system.grephook.claude"]
        out = subprocess.run(cmd, input=payload, capture_output=True, text=True, env=env).stdout
        times.append((time.perf_counter() - t0) * 1000)
    return times[1:], out


def main() -> int:
    payload, hits = make_payload()
    print(f"hits: {hits}  files: {FILES}  runs: {RUNS}")
    worst = 0.0
    for label, extra in (("tree-sitter on", {}), ("tree-sitter off (ast)", {"GREPHOOK_NO_TREE_SITTER": "1"})):
        times, out = bench(payload, extra)
        p95 = sorted(times)[int(len(times) * 0.95) - 1]
        worst = max(worst, p95)
        ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""
        print(f"{label:24s} p50={statistics.median(times):6.1f} ms  p95={p95:6.1f} ms  max={max(times):6.1f} ms  context={len(ctx)} chars")
    print("PASS" if worst < 300 else "FAIL", "(p95 < 300 ms)")
    return 0 if worst < 300 else 1


if __name__ == "__main__":
    sys.exit(main())
