"""Claude Code hook: append one redacted JSON event line to a local spool.

Fail-open by contract: never writes stdout/stderr, always exits 0.
Standalone copy install: hook.py + redact.py side by side, run with `python -s -P`.
On Windows _win.py must sit beside them too.
"""

from __future__ import annotations

import datetime as dt
import importlib
import json
import os
import re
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
            sys.path.append(os.path.dirname(os.path.abspath(__file__)))  # append: never shadow stdlib
            redact = importlib.import_module("redact")
    if sys.platform == "win32":
        if TYPE_CHECKING:
            from agent_system.observe import _win
        else:
            _win = importlib.import_module(f"{__package__}._win" if __package__ else "_win")
except BaseException:  # a broken install must still never break Claude Code
    raise SystemExit(0) from None

VAR_BASE = "/var/lib/agent-bridge/events"
MAX_STDIN = 16 << 20
MAX_DRAIN = 64 << 20
HEAD_BYTES = 64 << 10
_HEAD_KEYS = ("hook_event_name", "session_id", "agent_id", "tool_name", "tool_use_id")
_HEAD_RE = {k: re.compile(rb'"' + k.encode() + rb'"\s{0,8}:\s{0,8}"([^"\\]{1,256})"') for k in _HEAD_KEYS}
MAX_FILE_BYTES = 50 << 20
MAX_DIR_BYTES = 50 << 20
KEEP_DAYS = 3
_FAILURE_EVENTS = ("PostToolUseFailure",)
_LAST_MSG_EVENTS = ("Stop", "SubagentStop")


def _s(v: Any, n: int = 512) -> str | None:
    return v[:n] if isinstance(v, str) else None


def _m(v: Any, n: int) -> str | None:
    """Mask a free-text field in full (bounded), then truncate, so a secret cannot straddle the cut."""
    return redact.mask_text(v[: redact.PRE_MASK_LIMIT])[:n] if isinstance(v, str) else None


def _meta(p: dict[str, Any]) -> dict[str, Any]:
    name, ti, tr = p.get("hook_event_name"), p.get("tool_input"), p.get("tool_response")
    meta: dict[str, Any] = {}
    if p.get("tool_name") == "Agent" and isinstance(ti, dict):
        meta["description"] = _m(ti.get("description"), 200)
        meta["subagent_type"] = _m(ti.get("subagent_type"), 100)
        meta["run_in_background"] = ti.get("run_in_background")
        meta["prompt_head"] = _m(ti.get("prompt"), 200)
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
    if sys.platform == "win32":
        return _win.user_name()
    try:
        import pwd

        return pwd.getpwuid(os.getuid()).pw_name
    except Exception:
        return os.environ.get("USER") or str(os.getuid())


def _uid() -> int | str:
    if sys.platform == "win32":
        return _win.user_sid()
    return os.getuid()


def build_event(p: dict[str, Any], now: dt.datetime | None = None, source_tool: str | None = None) -> dict[str, Any]:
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
    if p.get("tool_name") and redact.sensitive_input(p.get("tool_name"), p.get("tool_input")):
        inp = out = None  # secrets file: keep the event, never its content
    ev: dict[str, Any] = {
        "v": 1,
        "event_id": uuid.uuid4().hex,
        "ts": now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z",
        "host": socket.gethostname(),
        "uid": _uid(),
        "user": _user(),
        "pool": "claude",
        "source_tool": redact.source_tool(source_tool),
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
    if sys.platform == "win32":
        return _win.events_dir()
    var = os.path.join(VAR_BASE, user)
    if os.path.isdir(var) and os.access(var, os.W_OK | os.X_OK):
        return var
    return os.path.join(home, ".local", "state", "agent-events")


def _rotate(d: str, today: dt.date) -> None:
    if sys.platform == "win32":
        return _win.rotate(d, today, KEEP_DAYS, MAX_DIR_BYTES)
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
    if sys.platform == "win32":
        if _win.is_devnull(d):
            return False
        _win.check_dir(d)  # before rotation: never delete through a junction
    os.makedirs(d, mode=0o700, exist_ok=True)
    path = os.path.join(d, f"events-{now:%Y%m%d}.jsonl")
    try:
        if os.stat(path).st_size > MAX_FILE_BYTES:
            return False
    except FileNotFoundError:
        _rotate(d, now.date())
    if sys.platform == "win32":
        return _win.append(d, line, now)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o640)
    try:
        try:
            os.fchmod(fd, 0o640)  # umask may have stripped group read; the forwarder needs it
        except OSError:
            pass
        os.write(fd, line)
    finally:
        os.close(fd)
    return True


def read_payload(stream: Any, cap: int | None = None) -> tuple[bytes, bool]:
    """Read at most cap bytes; if the cap was hit, drain (bounded) the rest so the writer is not blocked."""
    cap = MAX_STDIN if cap is None else cap
    data = stream.read(cap)
    if len(data) < cap:
        return data, False
    drained = 0
    while drained < MAX_DRAIN:
        chunk = stream.read(1 << 20)
        if not chunk:
            return data, drained > 0
        drained += len(chunk)
    return data, True


def head_payload(head: bytes) -> dict[str, Any] | None:
    """Metadata-only payload from the head of an oversize document (bounded regexes, no JSON parse)."""
    head = head[:HEAD_BYTES]
    p: dict[str, Any] = {}
    for key, rx in _HEAD_RE.items():
        m = rx.search(head)
        if m:
            p[key] = m.group(1).decode("utf-8", "replace")
    return p if p.get("hook_event_name") else None


def _source_tool_arg(argv: list[str]) -> str | None:
    for i, a in enumerate(argv):
        if a.startswith("--source-tool="):
            return a[14:]
        if a == "--source-tool":
            return argv[i + 1] if i + 1 < len(argv) else None
    return None


def main(argv: list[str] | None = None) -> int:
    try:
        tool = _source_tool_arg(sys.argv[1:] if argv is None else argv)
        raw, over = read_payload(sys.stdin.buffer)
        p = head_payload(raw) if over else parse(raw)
        if p:
            now = dt.datetime.now(dt.UTC)
            ev = build_event(p, now, tool)
            if over:
                ev["truncated"] = True
            append(spool_dir(os.environ, _user(), os.path.expanduser("~")), encode(ev), now)
    except BaseException:  # fail-open
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
