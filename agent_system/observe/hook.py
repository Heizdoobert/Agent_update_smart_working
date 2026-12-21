"""Claude Code hook: append one redacted JSON event line to a local spool.

Fail-open by contract: never writes stdout/stderr, always exits 0.
Standalone copy install: hook.py + redact.py side by side, run with `python -s -P`.
"""

from __future__ import annotations

import datetime as dt
import importlib
import json
import os
import socket
import sys
import uuid
from typing import TYPE_CHECKING, Any

try:
    if TYPE_CHECKING:
        from agent_system.observe import redact
    else:
        if __package__:
            redact = importlib.import_module(f"{__package__}.redact")
        else:
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            redact = importlib.import_module("redact")
except BaseException:  # a broken install must still never break Claude Code
    raise SystemExit(0) from None

VAR_BASE = "/var/lib/agent-bridge/events"
MAX_STDIN = 1 << 20
MAX_FILE_BYTES = 50 << 20
MAX_DIR_BYTES = 50 << 20
KEEP_DAYS = 3
_FAILURE_EVENTS = ("PostToolUseFailure",)
_LAST_MSG_EVENTS = ("Stop", "SubagentStop")


def _s(v: Any, n: int = 512) -> str | None:
    return v[:n] if isinstance(v, str) else None


def _meta(p: dict[str, Any]) -> dict[str, Any]:
    name, ti, tr = p.get("hook_event_name"), p.get("tool_input"), p.get("tool_response")
    meta: dict[str, Any] = {}
    if p.get("tool_name") == "Agent" and isinstance(ti, dict):
        meta["description"] = _s(ti.get("description"), 200)
        meta["subagent_type"] = _s(ti.get("subagent_type"), 100)
        meta["run_in_background"] = ti.get("run_in_background")
        meta["prompt_head"] = _s(ti.get("prompt"), 200)
        if name == "PostToolUse" and isinstance(tr, dict):
            meta["child_agent_id"] = _s(tr.get("agentId"), 100)
            meta["child_status"] = _s(tr.get("status"), 50)
            meta["resolved_model"] = _s(tr.get("resolvedModel"), 100)
    if name == "SessionStart":
        meta["source"] = _s(p.get("source"), 50)
    elif name == "SessionEnd":
        meta["reason"] = _s(p.get("reason"), 50)
    if name in ("PostToolUse", *_FAILURE_EVENTS) and isinstance(p.get("duration_ms"), (int, float)):
        meta["duration_ms"] = p["duration_ms"]
    return {k: v for k, v in meta.items() if v is not None}


def _user() -> str:
    try:
        import pwd

        return pwd.getpwuid(os.getuid()).pw_name
    except Exception:
        return os.environ.get("USER") or str(os.getuid())


def build_event(p: dict[str, Any], now: dt.datetime | None = None) -> dict[str, Any]:
    now = now or dt.datetime.now(dt.UTC)
    name = p.get("hook_event_name", "")
    if name == "UserPromptSubmit":
        inp, out = p.get("prompt"), None
    else:
        inp = p.get("tool_input") if p.get("tool_name") else None
        out = p.get("tool_response")
    if name in _FAILURE_EVENTS:
        out = p.get("error")
    elif name in _LAST_MSG_EVENTS:
        out = p.get("last_assistant_message")
    ev: dict[str, Any] = {
        "v": 1,
        "event_id": uuid.uuid4().hex,
        "ts": now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z",
        "host": socket.gethostname(),
        "uid": os.getuid(),
        "user": _user(),
        "pool": "claude",
        "session_id": _s(p.get("session_id")),
        "agent_id": _s(p.get("agent_id")),
        "agent_type": _s(p.get("agent_type")),
        "event": name,
        "tool_name": _s(p.get("tool_name")),
        "tool_use_id": _s(p.get("tool_use_id")),
        "prompt_id": _s(p.get("prompt_id")),
        "model": _s(p.get("model")),
        "cwd": _s(p.get("cwd")),
        "transcript_path": _s(p.get("transcript_path")),
        "meta": redact.mask(_meta(p)),
    }
    ev["input"], i_info = redact.pack_text(inp)
    ev["output"], o_info = redact.pack_text(out)
    ev["truncated"] = bool((i_info or {}).get("truncated") or (o_info or {}).get("truncated"))
    ev["orig_len"], ev["sha256"] = {}, {}
    for key, info in (("input", i_info), ("output", o_info)):
        if info:
            ev["orig_len"][key] = info["orig_len"]
            if info["sha256"]:
                ev["sha256"][key] = info["sha256"]
    return ev


def encode(ev: dict[str, Any]) -> bytes:
    return (json.dumps(redact.fit(ev), ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def parse(raw: bytes) -> dict[str, Any] | None:
    try:
        p = json.loads(raw)
    except ValueError:
        return None
    if isinstance(p, dict) and isinstance(p.get("hook_event_name"), str) and p["hook_event_name"]:
        return p
    return None


def spool_dir(env: Any, user: str, home: str) -> str:
    if env.get("AGENT_EVENTS_DIR"):
        return str(env["AGENT_EVENTS_DIR"])
    var = os.path.join(VAR_BASE, user)
    if os.path.isdir(var) and os.access(var, os.W_OK | os.X_OK):
        return var
    return os.path.join(home, ".local", "state", "agent-events")


def _rotate(d: str, today: dt.date) -> None:
    uid, files = os.getuid(), []
    for n in sorted(os.listdir(d)):
        if not (n.startswith("events-") and n.endswith(".jsonl")):
            continue
        path = os.path.join(d, n)
        try:
            st = os.stat(path)
            day = dt.datetime.strptime(n[7:15], "%Y%m%d").date()
        except (OSError, ValueError):
            continue
        if st.st_uid == uid and (today - day).days > KEEP_DAYS:
            os.unlink(path)
        else:
            files.append((path, st.st_size, st.st_uid))
    total = sum(f[1] for f in files)
    for path, sz, owner in files:  # sorted by name = oldest first
        if total <= MAX_DIR_BYTES:
            break
        if owner == uid:
            os.unlink(path)
            total -= sz


def append(d: str, line: bytes, now: dt.datetime) -> bool:
    os.makedirs(d, mode=0o700, exist_ok=True)
    path = os.path.join(d, f"events-{now:%Y%m%d}.jsonl")
    try:
        if os.stat(path).st_size > MAX_FILE_BYTES:
            return False
    except FileNotFoundError:
        _rotate(d, now.date())
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o640)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)
    return True


def main() -> int:
    try:
        p = parse(sys.stdin.buffer.read(MAX_STDIN))
        if p:
            now = dt.datetime.now(dt.UTC)
            append(spool_dir(os.environ, _user(), os.path.expanduser("~")), encode(build_event(p, now)), now)
    except BaseException:  # fail-open
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
