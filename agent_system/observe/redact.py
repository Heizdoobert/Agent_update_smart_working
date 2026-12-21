"""Secret redaction, UTF-8 safe truncation and event size fitting (stdlib only)."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

REDACTED = "[REDACTED]"
MARKER = "…[truncated]"
TEXT_LIMIT = 2048
EVENT_LIMIT = 8192
_MAX_DEPTH = 32

KEY_RE = re.compile(r"token|secret|passw|key|auth|cookie|credential|session_token", re.I)
SAFE_KEYS = frozenset(
    {
        "session_id", "agent_id", "tool_use_id", "prompt_id", "transcript_path", "agent_transcript_path",
        "hook_event_name", "agent_type", "subagent_type", "tool_name",
    }
)  # fmt: skip

_ENV_LINE = re.compile(r"^[A-Z_][A-Z0-9_]*=", re.M)
_ENV_NAME = r"[A-Z0-9_]*(?:TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|AUTH|COOKIE)[A-Z0-9_]*"
_ENV_ASSIGN = re.compile(rf"\b({_ENV_NAME})=(?:\"[^\"]*\"|'[^']*'|\S+)")
_PEM = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:[\s\S]{0,2048}?-----END [A-Z ]*PRIVATE KEY-----|[\s\S]*)"
)
_URL_CRED = re.compile(r"://[^/\s:@]+:[^/\s@]+@")
_REDIS_A = re.compile(r"(redis-cli\b[^\n|;&]*?\s-a\s+)\S+")
_PASS_FLAG = re.compile(r"(--pass(?:word)?[ =])\S+")
_TOKENS = re.compile(
    r"Bearer\s+\S+|sk-ant-\S+|sk-[A-Za-z0-9_-]{8,}|(?:ghp|gho|ghs|github_pat)_[A-Za-z0-9_]{8,}"
    r"|glpat-\S+|xox[abpr]-\S+|AKIA[0-9A-Z]{16}"
)


def mask_text(s: str) -> str:
    if len(_ENV_LINE.findall(s)) >= 5:
        return f"[REDACTED env dump len={len(s)}]"
    s = _PEM.sub(REDACTED, s)
    s = _ENV_ASSIGN.sub(rf"\1={REDACTED}", s)
    s = _URL_CRED.sub(f"://{REDACTED}@", s)
    s = _REDIS_A.sub(rf"\1{REDACTED}", s)
    s = _PASS_FLAG.sub(rf"\1{REDACTED}", s)
    return _TOKENS.sub(REDACTED, s)


def mask(obj: Any, depth: int = 0) -> Any:
    """Return a redacted copy of a JSON-like value."""
    if depth > _MAX_DEPTH:
        return REDACTED
    if isinstance(obj, str):
        return mask_text(obj)
    if isinstance(obj, dict):
        return {
            str(k): v if str(k) in SAFE_KEYS else (REDACTED if KEY_RE.search(str(k)) else mask(v, depth + 1))
            for k, v in obj.items()
        }
    if isinstance(obj, (list, tuple)):
        return [mask(v, depth + 1) for v in obj]
    return obj


def cut(text: str, max_bytes: int) -> str:
    """Cut to at most max_bytes of UTF-8 on a character boundary."""
    return text.encode("utf-8")[:max_bytes].decode("utf-8", "ignore")


def pack_text(value: Any) -> tuple[str | None, dict[str, Any] | None]:
    """Redact then truncate; returns (text, {truncated, orig_len, sha256}) or (None, None)."""
    if value is None:
        return None, None
    text = mask_text(value) if isinstance(value, str) else json.dumps(mask(value), ensure_ascii=False)
    raw = text.encode("utf-8")
    if len(raw) <= TEXT_LIMIT:
        return text, {"truncated": False, "orig_len": len(raw), "sha256": None}
    out = cut(text, TEXT_LIMIT - len(MARKER.encode("utf-8"))) + MARKER
    return out, {"truncated": True, "orig_len": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def size(ev: dict[str, Any]) -> int:
    return len(json.dumps(ev, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def fit(ev: dict[str, Any]) -> dict[str, Any]:
    """Shrink output, then input, then meta until the event is <= EVENT_LIMIT bytes."""
    if size(ev) <= EVENT_LIMIT:
        return ev
    ev["truncated"] = True
    if size({**ev, "input": None, "output": None}) > EVENT_LIMIT:
        ev["meta"] = {}
    for key in ("output", "input"):
        while size(ev) > EVENT_LIMIT and ev.get(key):
            half = len(ev[key].encode("utf-8")) // 2
            ev[key] = cut(ev[key], half) + MARKER if half >= 16 else None
    if size(ev) > EVENT_LIMIT:
        ev["meta"] = {}
    if size(ev) > EVENT_LIMIT:
        ev["input"] = ev["output"] = None
    return ev
