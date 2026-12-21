"""Secret redaction, UTF-8 safe truncation and event size fitting (stdlib only)."""

from __future__ import annotations

import hashlib
import json
import re
from itertools import islice
from typing import Any

SOURCE_TOOLS = ("claude-code", "codex", "opencode")


def source_tool(v: Any) -> str:
    """Allowlisted agent CLI name: missing -> claude-code, anything not in SOURCE_TOOLS -> unknown."""
    return "claude-code" if v is None else (v if isinstance(v, str) and v in SOURCE_TOOLS else "unknown")


REDACTED = "[REDACTED]"
MARKER = "…[truncated]"
TEXT_LIMIT = 2048
EVENT_LIMIT = 8192
PRE_MASK_LIMIT = 64 * 1024  # bytes of any field that ever reach the regexes
_MAX_DEPTH = 32

KEY_RE = re.compile(r"token|secret|passw|key|auth|cookie|credential|session_token", re.I)
SAFE_KEYS = frozenset(
    {
        "session_id", "agent_id", "tool_use_id", "prompt_id", "transcript_path", "agent_transcript_path",
        "hook_event_name", "agent_type", "subagent_type", "tool_name",
    }
)  # fmt: skip

_ENV_LINE = re.compile(r"^[A-Z_][A-Z0-9_]*=", re.M)
_PEM = re.compile(
    r"-----BEGIN [A-Z ]{0,32}PRIVATE KEY-----(?:[\s\S]{0,2048}?-----END [A-Z ]{0,32}PRIVATE KEY-----|[\s\S]*)"
)
_URL_CRED = re.compile(r"://[^/\s:@]{1,256}:[^/\s@]{1,256}@")
# Every quantifier below is bounded so no pattern can go quadratic on adversarial input.
_NAME_VALUE = re.compile(
    r"((?:token(?!s\b)|secret|(?<![a-z])pass(?!ed|ing)|pwd|api[_-]?key|private[_-]?key|[_-]key"
    r"|(?<![a-z])auth(?!ors?\b)\w{0,32}|(?<![a-z])cookie|credential)[\w.-]{0,64}+[\\\"']{0,2}\s{0,8}[:=]\s{0,8})"
    r"(?:(?:basic|digest|bearer)\s{1,8})?(?:\\?\"[^\"]{0,4096}\"|'[^']{0,4096}'|[^\s&,;}\"']{1,4096})",
    re.I,
)
_COOKIE_LINE = re.compile(r"((?<![a-z])(?:set-)?cookie\s{0,8}:\s{0,8})[^\r\n]{1,4096}", re.I)
# Command-line secrets: match one bounded command segment, then look for the flag inside it. Segments never
# overlap, so cost stays linear even for input made of nothing but "redis-cli redis-cli ...".
_SEG = r"[^\n|;&]{0,8192}"
_CMDS = (
    (re.compile(r"\b(?:redis-cli)\b" + _SEG), re.compile(r"(\s-a\s{1,8})\S{1,4096}")),
    (re.compile(r"\bmysql(?:dump|admin)?\b" + _SEG), re.compile(r"(\s-p)\S{1,4096}")),
    (
        re.compile(r"\bcurl\b" + _SEG),
        re.compile(r"(\s(?:-u\s{0,8}|--user[ =]))(?:'[^']{0,4096}'|\"[^\"]{0,4096}\"|\S{1,4096})"),
    ),
)
_PASS_FLAG = re.compile(r"(--pass(?:word)?[ =])(?:'[^']{0,4096}'|\"[^\"]{0,4096}\"|\S{1,4096})")
_TOKENS = re.compile(
    r"Bearer\s{1,8}\S{1,4096}|sk-ant-\S{1,4096}|sk-[A-Za-z0-9_-]{8,4096}|(?:ghp|gho|ghs|github_pat)_[A-Za-z0-9_]{8,4096}"
    r"|glpat-\S{1,4096}|xox[abpr]-\S{1,4096}|AKIA[0-9A-Z]{16}"
)


def _env_dump(s: str) -> bool:
    return sum(1 for _ in islice(_ENV_LINE.finditer(s), 5)) >= 5


def mask_text(s: str) -> str:
    if _env_dump(s):
        return f"[REDACTED env dump len={len(s)}]"
    s = _PEM.sub(REDACTED, s)
    s = _TOKENS.sub(REDACTED, s)
    s = _COOKIE_LINE.sub(rf"\1{REDACTED}", s)
    s = _NAME_VALUE.sub(rf"\1{REDACTED}", s)
    s = _URL_CRED.sub(f"://{REDACTED}@", s)
    for seg, flag in _CMDS:
        if seg.search(s):
            s = seg.sub(lambda m, flag=flag: flag.sub(rf"\1{REDACTED}", m.group(0)), s)  # type: ignore[misc]
    return _PASS_FLAG.sub(rf"\1{REDACTED}", s)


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
    return text.encode("utf-8", "replace")[:max_bytes].decode("utf-8", "ignore")


def _clip(obj: Any, budget: list[int], depth: int = 0) -> Any:
    """Copy of a JSON-like value whose strings together hold at most budget[0] chars (shared, decreasing)."""
    if depth > _MAX_DEPTH:
        return REDACTED
    if isinstance(obj, str):
        out = obj[: max(budget[0], 0)]
        budget[0] -= len(out) + 1
        return out
    if isinstance(obj, dict):
        clipped = {}
        for k, v in obj.items():
            if budget[0] <= 0:
                break
            budget[0] -= len(str(k)) + 1
            clipped[k] = _clip(v, budget, depth + 1)
        return clipped
    if isinstance(obj, (list, tuple)):
        items = []
        for v in obj:
            if budget[0] <= 0:
                break
            items.append(_clip(v, budget, depth + 1))
        return items
    budget[0] -= 1
    return obj


def pack_text(value: Any) -> tuple[str | None, dict[str, Any] | None]:
    """Cap to PRE_MASK_LIMIT, redact, then truncate; returns (text, {truncated, orig_len, sha256}) or (None, None).

    orig_len is the byte length of the full original text (JSON dump for objects). Masking only ever sees the
    first PRE_MASK_LIMIT bytes, so its cost is bounded. sha256 is taken over the *masked capped* text (never over
    raw input), so it cannot be used to brute-force a secret; it is None when nothing was truncated.
    """
    if value is None:
        return None, None
    if isinstance(value, str):
        orig_len = len(value.encode("utf-8", "replace"))
        text = mask_text(cut(value, PRE_MASK_LIMIT) if orig_len > PRE_MASK_LIMIT else value)
    else:
        orig_len = len(json.dumps(value, ensure_ascii=False).encode("utf-8", "replace"))
        text = json.dumps(mask(_clip(value, [PRE_MASK_LIMIT])), ensure_ascii=False)
        if len(text) > PRE_MASK_LIMIT:
            text = cut(text, PRE_MASK_LIMIT)
    raw = text.encode("utf-8", "replace")
    if len(raw) <= TEXT_LIMIT and orig_len <= PRE_MASK_LIMIT:
        return text, {"truncated": False, "orig_len": orig_len, "sha256": None}
    out = cut(text, TEXT_LIMIT - len(MARKER.encode("utf-8"))) + MARKER
    return out, {"truncated": True, "orig_len": orig_len, "sha256": hashlib.sha256(raw).hexdigest()}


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
