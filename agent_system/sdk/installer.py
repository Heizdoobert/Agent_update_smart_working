"""Automated installer and configuration generator for AI Agent environments.

Installs Universal System Instructions and MCP Server configurations into
Claude Desktop, Cursor, Windsurf, Hermes Agent, OpenCode, and global agent rules.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import stat
import sys
import uuid
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import IO, Any

UNIVERSAL_SYSTEM_INSTRUCTION = """# Universal Agent Cognitive Operating Protocol

All AI Agents working in this environment MUST strictly follow this Operating Protocol:

---

## 0. First-Time Workspace Bootstrap
- Check if the current workspace contains `.agent/rules.md` or `agent_plugin.json`.
- If missing, run `agent-system init --auto --root .` (or invoke MCP tool `agent_init_auto`) to scaffold Level 1 rules and semantic memory before performing any other task.

## 1. Before Starting Any Work (Tra cứu trước khi làm)
- Retrieve domain knowledge: Run `agent-system memory search --query "<keywords>" --top-k 3` (or invoke MCP `agent_memory_search`).
- Lookup bug recovery recipes: Run `agent-system memory recipe-get --key "<error_key>"` (or invoke MCP `agent_memory_recipe_get`).
- Never guess APIs, dependencies, or conventions when context is already indexed.

## 2. Reasoning & Planning (Lập kế hoạch phi tuyến tính)
- For non-trivial or multi-step tasks, synthesize optimal paths via A* or MCTS: Run `agent-system plan --initial state.json --goal-key <key>` (or invoke MCP `agent_plan`).
- Maintain Directed Acyclic Graph (DAG) invariants; avoid rigid linear guesswork.

## 3. In-Memory Self-Reflection & Static Audit (Thẩm định trước khi commit)
- Before writing critical files or committing changes, audit artifacts through `agent-system critic --file <path>` (or invoke MCP `agent_critic`).
- Auto-repair violations in RAM with `agent-system reflect` (or MCP `agent_reflect`) until achieving 100/100 score before writing to disk.

## 4. Strict Context Budget (<3KB) & Episodic Memory
- Bound all active prompt context under 3072 bytes (<3KB) via Structural Truncation.
- After resolving an issue, record the solution into Episodic Memory: Run `agent-system memory recipe-record --key "<key>" --recipe "<solution>"` (or invoke MCP `agent_memory_recipe_record`).
- User message `task:[...]` (or a large task): memory search + `agent_scan`, then `flow_plan_create` (pass your own model id) -> show the plan and give the user the command `flow-task approve <id>` to run themself in their own terminal (out of band); never run it or call `flow_plan_approve` yourself -> poll `flow_plan_status` and continue only once it shows the plan approved -> give the user report.md (việc làm / file / lý do / bằng chứng).
- Communicate with concise, professional technical Vietnamese, and include clickable links (`file:///...`).
"""


def get_claude_desktop_config_path() -> Path | None:
    """Resolve OS-specific path for Claude Desktop configuration file."""
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        return Path(appdata) / "Claude" / "claude_desktop_config.json" if appdata else None
    elif sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    else:
        return Path.home() / ".config" / "Claude" / "claude_desktop_config.json"


def get_cursor_config_path() -> Path:
    """Resolve default path for Cursor MCP configuration file."""
    return Path.home() / ".cursor" / "mcp.json"


def get_antigravity_config_path() -> Path:
    """Resolve default path for Antigravity (AGY CLI / Gemini) MCP configuration file."""
    return Path.home() / ".gemini" / "config" / "mcp_config.json"


def get_windsurf_config_path() -> Path:
    """Resolve default path for Windsurf MCP configuration file."""
    return Path.home() / ".codeium" / "windsurf" / "mcp_config.json"


def get_hermes_config_path() -> Path:
    """Hermes Agent config: ``$HERMES_HOME/config.yaml`` (or ``~/.hermes/config.yaml``)."""
    home = os.environ.get("HERMES_HOME")
    base = Path(home) if home else Path.home() / ".hermes"
    return base / "config.yaml"


def get_opencode_config_path() -> Path:
    """OpenCode global config: ``~/.config/opencode/opencode.json``."""
    return Path.home() / ".config" / "opencode" / "opencode.json"


def _write_temp(fh: IO[str], text: str) -> None:
    """Write step of ``_atomic_write_text``; split out so tests can simulate a partial write."""
    fh.write(text)


def _atomic_write_text(path: Path, text: str) -> None:
    """Replace a user config atomically: temp file beside the target, fsync, ``os.replace``.

    A symlink is resolved first, so the link stays and its target is replaced. The target's
    permission bits are kept. On any failure the temp file is removed and the original is untouched.
    """
    target = path.resolve()
    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    newline = "\n"  # text mode would write CRLF on Windows; only a file that already uses CRLF keeps it
    if sys.platform == "win32":
        with contextlib.suppress(FileNotFoundError):
            if b"\r\n" in target.read_bytes():
                newline = "\r\n"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)  # umask applies to new files
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline=newline) as fh:
            _write_temp(fh, text)
            fh.flush()
            os.fsync(fh.fileno())
        with contextlib.suppress(FileNotFoundError):
            os.chmod(tmp, stat.S_IMODE(target.stat().st_mode))
        os.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


_HERMES_BLOCK = re.compile(
    r"(?m)^  agent-system:\n(?:^    .*(?:\n|\Z))*",
)


def write_hermes_mcp_yaml(path: Path, command: str, args: list[str]) -> None:
    """Insert or replace the ``agent-system`` entry under ``mcp_servers:``.

    Surgical text patch (keeps comments/other keys). Zero-dependency: no PyYAML.
    """
    entry = f"  agent-system:\n    command: {command}\n    args: {json.dumps(args)}\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    old = _read_config_text(path) if path.is_file() else ""
    if _HERMES_BLOCK.search(old):
        new = _HERMES_BLOCK.sub(lambda _m: entry, old, count=1)
    elif re.search(r"(?m)^mcp_servers:", old):
        new = old.rstrip("\n") + "\n" + entry
    else:
        new = (old.rstrip("\n") + "\n\n" if old.strip() else "") + "mcp_servers:\n" + entry
    _atomic_write_text(path, new)


class ConfigParseError(ValueError):
    """An existing client config cannot be merged (not JSON object, not UTF-8); it is refused and left byte-identical."""


def _read_config_text(path: Path) -> str:
    """Read an existing text config as UTF-8; a non-UTF-8 file is refused, never overwritten."""
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ConfigParseError(f"refusing to overwrite {path}: not valid UTF-8 ({exc})") from exc


def _load_json_object(path: Path) -> dict[str, Any]:
    """Return the parsed config; ``{}`` when missing or blank. Refuses (never overwrites) unparseable content."""
    if not path.is_file():
        return {}
    try:
        raw = path.read_text(encoding="utf-8-sig").strip()  # BOM-tolerant; rewritten as plain UTF-8
        data = json.loads(raw) if raw else {}
    except ValueError as exc:
        raise ConfigParseError(f"refusing to overwrite {path}: cannot parse JSON ({exc})") from exc
    if not isinstance(data, dict):
        raise ConfigParseError(f"refusing to overwrite {path}: top-level JSON value is not an object")
    return data


def _run_config_write(item: dict[str, Any], write: Callable[[], object]) -> None:
    """Run one client-config write; a refused or unreadable config marks only this target FAILED, the others still run."""
    try:
        write()
    except ConfigParseError as exc:
        item["status"] = f"FAILED: {exc}"
    except OSError as exc:
        item["status"] = f"FAILED: cannot access {item['path']}: {exc}"


def inject_opencode_mcp_json(path: Path, command: str, args: list[str]) -> None:
    """Insert or update the ``agent-system`` MCP server in OpenCode config.

    Writes the V2 schema (``mcp.servers``). Preserves every other key in the file. Raises ConfigParseError on unparseable content.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    data = _load_json_object(path)
    if not isinstance(data.get("mcp"), dict):
        data["mcp"] = {}
    if not isinstance(data["mcp"].get("servers"), dict):
        data["mcp"]["servers"] = {}  # V1 entries (``mcp.<name>``) stay: OpenCode reads both
    entry: dict[str, Any] = {"type": "local", "command": [command, *args]}
    data["mcp"]["servers"]["agent-system"] = entry
    _atomic_write_text(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def resolve_command() -> str:
    """Absolute path of the agent-system launcher (GUI clients do not inherit the shell PATH)."""
    exe = "agent-system.exe" if sys.platform == "win32" else "agent-system"
    for cand in (Path(sys.executable).parent / exe, shutil.which("agent-system")):
        if cand and Path(cand).is_file():
            return str(cand)
    return "agent-system"


def get_mcp_server_entry(command: str | None = None) -> dict[str, Any]:
    """Return standard MCP server configuration dictionary."""
    return {
        "command": command or resolve_command(),
        "args": ["mcp"],
    }


RULES_BEGIN = "<!-- agent-system:begin -->"
RULES_END = "<!-- agent-system:end -->"


def write_managed_block(path: Path, text: str) -> None:
    """Insert or replace our marked block; never touch the rest of the user's file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    old = _read_config_text(path) if path.is_file() else ""
    block = f"{RULES_BEGIN}\n{text.strip()}\n{RULES_END}\n"
    i, j = old.find(RULES_BEGIN), old.find(RULES_END)
    if i != -1 and j > i:
        new = old[:i] + block + old[j + len(RULES_END):].lstrip("\n")
    else:
        new = (old.rstrip("\n") + "\n\n" if old.strip() else "") + block
    _atomic_write_text(path, new)


def inject_mcp_config(config_path: Path, server_name: str = "agent-system") -> bool:
    """Safely inject or update MCP server entry in a client JSON config file.

    Raises ConfigParseError (file untouched) when the existing file is not a JSON object.
    """
    config_path.parent.mkdir(parents=True, exist_ok=True)
    data = _load_json_object(config_path)

    if "mcpServers" not in data or not isinstance(data["mcpServers"], dict):
        data["mcpServers"] = {}

    data["mcpServers"][server_name] = get_mcp_server_entry()
    _atomic_write_text(config_path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    return True


_HOOK_EVENTS = (
    "SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PostToolUseFailure", "SubagentStart", "SubagentStop", "Stop", "SessionEnd",
)


def install_claude_hooks(path: Path | None = None) -> bool:
    """Add the observe and grep-symbol hooks to Claude Code's settings.json; True when the file changed.

    A hook that is already there in any form (another path, another interpreter) is left as it is.
    """
    path = path or Path.home() / ".claude" / "settings.json"
    data = _load_json_object(path)
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ConfigParseError(f"refusing to change {path}: \"hooks\" is not an object")
    observe = Path(__file__).resolve().parents[1] / "observe" / "hook.py"
    events: dict[str, Any] = {"type": "command", "command": f'"{sys.executable}" -s -P "{observe.as_posix()}"', "async": True, "timeout": 10}
    grep: dict[str, Any] = {"type": "command", "command": f'"{sys.executable}" -I -m agent_system.grephook.claude', "timeout": 5}
    wanted: list[tuple[str, str, dict[str, Any]]] = [(e, r"(observe|agent-events)/hook\.py", {"hooks": [events]}) for e in _HOOK_EVENTS]
    wanted.append(("PostToolUse", "grephook", {"matcher": "Bash|Grep", "hooks": [grep]}))
    changed = False
    for event, known, group in wanted:
        groups = hooks.setdefault(event, [])
        if not isinstance(groups, list):
            raise ConfigParseError(f"refusing to change {path}: hooks.{event} is not a list")
        if not re.search(known, json.dumps(groups)):
            groups.append(group)
            changed = True
    if changed:
        path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    return changed


def install_agent_environment(
    target: str = "all",
    dry_run: bool = False,
    override_instruction: str | None = None,
) -> dict[str, Any]:
    """Install System Instructions and MCP configurations for agent clients."""
    instruction = (override_instruction or UNIVERSAL_SYSTEM_INSTRUCTION).strip() + "\n"
    results: dict[str, Any] = {
        "mcp_installed": [],
        "rules_installed": [],
        "dry_run": dry_run,
    }

    # 0. MCP Configuration for Antigravity (AGY CLI)
    if target in ("all", "agy", "antigravity", "mcp"):
        agy_path = get_antigravity_config_path()
        item: dict[str, Any] = {"client": "Antigravity (AGY CLI)", "path": str(agy_path), "status": "PENDING" if dry_run else "SUCCESS"}
        results["mcp_installed"].append(item)
        if not dry_run:
            _run_config_write(item, lambda: inject_mcp_config(agy_path))

    # 1. MCP Configuration for Claude Desktop
    if target in ("all", "claude", "mcp"):
        claude_path = get_claude_desktop_config_path()
        if claude_path:
            item = {"client": "Claude Desktop", "path": str(claude_path), "status": "PENDING" if dry_run else "SUCCESS"}
            results["mcp_installed"].append(item)
            if not dry_run:
                _run_config_write(item, lambda: inject_mcp_config(claude_path))

    # 2. MCP Configuration for Cursor
    if target in ("all", "cursor", "mcp"):
        cursor_path = get_cursor_config_path()
        item = {"client": "Cursor", "path": str(cursor_path), "status": "PENDING" if dry_run else "SUCCESS"}
        results["mcp_installed"].append(item)
        if not dry_run:
            _run_config_write(item, lambda: inject_mcp_config(cursor_path))

    # 3. MCP Configuration for Windsurf
    if target in ("all", "windsurf", "mcp"):
        windsurf_path = get_windsurf_config_path()
        item = {"client": "Windsurf", "path": str(windsurf_path), "status": "PENDING" if dry_run else "SUCCESS"}
        results["mcp_installed"].append(item)
        if not dry_run:
            _run_config_write(item, lambda: inject_mcp_config(windsurf_path))

    # 4. MCP Configuration for Hermes Agent (config.yaml -> mcp_servers:)
    if target in ("all", "hermes", "mcp"):
        hermes_path = get_hermes_config_path()
        item = {"client": "Hermes Agent", "path": str(hermes_path), "status": "PENDING" if dry_run else "SUCCESS"}
        results["mcp_installed"].append(item)
        if not dry_run:
            _run_config_write(item, lambda: write_hermes_mcp_yaml(hermes_path, resolve_command(), ["mcp"]))

    # 5. MCP Configuration for OpenCode (~/.config/opencode/opencode.json)
    if target in ("all", "opencode", "mcp"):
        opencode_path = get_opencode_config_path()
        item = {"client": "OpenCode", "path": str(opencode_path), "status": "PENDING" if dry_run else "SUCCESS"}
        results["mcp_installed"].append(item)
        if not dry_run:
            _run_config_write(item, lambda: inject_opencode_mcp_json(opencode_path, resolve_command(), ["mcp"]))

    # 6. Global System Instructions / Rules
    if target in ("all", "rules", "agy", "antigravity"):
        rules_targets = [
            Path.home() / ".gemini" / "config" / "rules" / "AGENTS.md",
            Path.home() / ".claude" / "CLAUDE.md",
            Path.home() / ".cursorrules",
            Path.home() / ".agent" / "rules.md",
            Path.home() / ".config" / "opencode" / "AGENTS.md",
        ]
        for rp in rules_targets:
            item = {"path": str(rp), "bytes": len(instruction.encode("utf-8")), "status": "PENDING" if dry_run else "SUCCESS"}
            results["rules_installed"].append(item)
            if not dry_run:
                _run_config_write(item, partial(write_managed_block, rp, instruction))

    return results
