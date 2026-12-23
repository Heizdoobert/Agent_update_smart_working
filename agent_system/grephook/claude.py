"""Claude Code PostToolUse adapter: appends the enclosing defs of grep hits as ``additionalContext``.

stdin: PostToolUse JSON. stdout: ``hookSpecificOutput.additionalContext`` JSON, or nothing. Always exits 0; the original
tool output is never altered (no ``updatedToolOutput``).
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from agent_system.grephook.enclose import Symbol

HEADER = "enclosing defs (path:start-end symbol <- hit lines):"
MAX_SYMBOLS = 30
MAX_CHARS = 2000
MAX_FILES = 20
DEADLINE_S = 0.25
_MAX_HITS_SHOWN = 12
_MORE_RESERVE = 12  # room for the "+N more" line
# cheap superset of parse._TOOLS: lets most commands return without importing the parser
_MAYBE_GREP = re.compile(r"(?<![a-z])(?:[ef]?grep|rg|ag|ack)(?![a-z])", re.IGNORECASE)


def _may_grep(cmd: str) -> bool:
    bare = cmd.replace('"', "").replace("'", "")  # the shell joins `r""g` into rg
    return bool(_MAYBE_GREP.search(bare) or _MAYBE_GREP.search(bare.replace("\\", "")))


def _hits(hits: tuple[int, ...]) -> str:
    shown = ",".join(map(str, hits[:_MAX_HITS_SHOWN]))
    return shown + (f",+{len(hits) - _MAX_HITS_SHOWN}" if len(hits) > _MAX_HITS_SHOWN else "")


def render(symbols: list[Symbol]) -> str:
    if not symbols:
        return ""
    lines, size = [HEADER], len(HEADER)
    shown = 0
    for s in symbols[:MAX_SYMBOLS]:
        line = f"{s.path}:{s.start}-{s.end} {'.'.join(s.chain)} <- {_hits(s.hits)}"
        if size + 1 + len(line) > MAX_CHARS - _MORE_RESERVE:
            break
        lines.append(line)
        size += 1 + len(line)
        shown += 1
    if shown < len(symbols):
        lines.append(f"+{len(symbols) - shown} more")
    return "\n".join(lines)


def _grep_text(data: dict[str, Any], cwd: str) -> tuple[str, str | None, str] | None:
    """(grep output, default path for single-file output, folder the paths are relative to) for a grep call, else None."""
    tool, ti, resp = data.get("tool_name"), data.get("tool_input"), data.get("tool_response")
    if not isinstance(ti, dict):
        return None
    powershell = tool == "PowerShell" and sys.platform == "win32"
    if tool == "Bash" or powershell:
        cmd = ti.get("command")
        if not isinstance(cmd, str) or not _may_grep(cmd):
            return None
        from agent_system.grephook.parse import default_path_from_command, is_grep_command, search_dir  # lazy: keep the non-grep path cheap

        if not is_grep_command(cmd, powershell):
            return None
        where = search_dir(cmd, cwd, powershell)
        if where is None:  # no symbols are better than those of a same-named file elsewhere
            return None
        text = resp.get("stdout") if isinstance(resp, dict) else resp
        return (text, default_path_from_command(cmd, where, powershell), where) if isinstance(text, str) else None
    if tool == "Grep" and ti.get("output_mode") == "content":
        text = resp.get("content") if isinstance(resp, dict) else resp
        path = ti.get("path")
        single = path if isinstance(path, str) and ti.get("-n", True) and os.path.isfile(os.path.join(cwd, path)) else None
        return (text, single, cwd) if isinstance(text, str) else None
    return None


def build_context(data: dict[str, Any]) -> str:
    cwd = data.get("cwd")
    cwd = cwd if isinstance(cwd, str) and cwd else os.getcwd()
    got = _grep_text(data, cwd)
    if got is None:
        return ""
    text, default_path, cwd = got
    from agent_system.grephook.enclose import enclose, supported
    from agent_system.grephook.parse import parse_hits

    deadline = time.monotonic() + DEADLINE_S
    symbols: list[Symbol] = []
    for n, (path, lines) in enumerate(parse_hits(text, cwd, default_path, deadline, supported).items()):
        if n >= MAX_FILES or time.monotonic() > deadline:
            break
        symbols += enclose(path, lines, cwd)
    return render(symbols)


def main() -> int:
    try:
        if sys.platform == "win32":  # stdin defaults to the ANSI code page there; hook JSON is UTF-8
            data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
        else:
            data = json.load(sys.stdin)
        ctx = build_context(data) if isinstance(data, dict) else ""
        if ctx:
            out = {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": ctx}}
            sys.stdout.write(json.dumps(out))
    except BaseException:  # a hook must never fail the tool
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
