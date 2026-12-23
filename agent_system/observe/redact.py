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

# The optional prefix is a line number as printed by cat -n, grep -n and file readers.
_ENV_LINE = re.compile(r"^(?:[ \t]{0,16}\d{1,9}[\t:|\u2192-][ \t]{0,8})?[A-Z_][A-Z0-9_]*=", re.M)
_PEM = re.compile(
    r"-----BEGIN [A-Z ]{0,32}PRIVATE KEY-----(?:[\s\S]{0,2048}?-----END [A-Z ]{0,32}PRIVATE KEY-----|[\s\S]*)"
)
_URL_CRED = re.compile(r"://[^/\s:@]{0,256}:[^/\s@]{1,256}@")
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
    r"Bearer\s{1,8}\S{1,4096}|sk-ant-\S{1,4096}|sk-[A-Za-z0-9_-]{8,4096}|(?:ghp|gho|ghs|ghu|ghr|github_pat)_[A-Za-z0-9_]{8,4096}"
    r"|glpat-\S{1,4096}|xox[abpr]-\S{1,4096}|AKIA[0-9A-Z]{16}"
)

_ARG = r"(?:'[^'\r\n]{0,4096}'|\"[^\"\r\n]{0,4096}\"|[^\s;&|\"']{1,4096})"
# (literal that must be present in the lowercased text, pattern, replacement). The literal check keeps the hook
# fast: the hook is a new process per event, so a pattern is compiled and run only on text that can match it.
_EXTRA = (
        ("aiza", r"AIza[0-9A-Za-z_-]{30,4096}", REDACTED),
        ("eyj", r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{4,4096}\.eyJ[A-Za-z0-9_-]{2,8192}\.[A-Za-z0-9_-]{0,4096}", REDACTED),
        ("xapp-", r"xapp-[A-Za-z0-9-]{8,4096}", REDACTED),
        ("npm_", r"npm_[A-Za-z0-9]{30,4096}", REDACTED),
        ("hf_", r"hf_[A-Za-z0-9]{30,4096}", REDACTED),
        ("_live_", r"(?:sk|rk)_live_[A-Za-z0-9]{8,4096}", REDACTED),
        (":aa", r"(?<!\d)\d{8,10}:AA[A-Za-z0-9_-]{30,64}", REDACTED),
        ("hooks.slack.com", r"(?i)(hooks\.slack(?:-gov)?\.com/(?:services|workflows|triggers)/)[A-Za-z0-9_/-]{8,4096}", rf"\1{REDACTED}"),
        ("/webhooks/", r"(?i)(discord(?:app)?\.com/api/(?:v\d{1,3}/)?webhooks/)[A-Za-z0-9_/-]{8,4096}", rf"\1{REDACTED}"),
        ("://", r"(?i)(https?://)[^/\s:@?#\"']{8,4096}@", rf"\1{REDACTED}@"),
        ("sig=", r"(?i)([?&]sig=)[^&#\s\"']{1,4096}", rf"\1{REDACTED}"),
        ("sshpass", r"(\bsshpass(?:\s{1,8}-[A-Za-oq-z]{1,8}){0,4}\s{1,8}-p\s{0,8})" + _ARG, rf"\1{REDACTED}"),
        ("setx", r"(?i)(\bsetx(?:\.exe)?(?:\s{1,8}/m)?\s{1,8}[\w.()-]{1,256}[ \t]{1,8})" + _ARG, rf"\1{REDACTED}"),
        (
            "user",
            r"(?i)(\bnet1?(?:\.exe)?[ \t]{1,8}user[ \t]{1,8}(?!/)" + _ARG + r"[ \t]{1,8})(?![/*>])" + _ARG,
            rf"\1{REDACTED}",
        ),
        (
            "password",
            r"((?<![\w-])(?:(?:machine|login)\s{1,8}\S{1,256}|default)\s{1,64}"
            r"(?:account\s{1,8}\S{1,256}\s{1,64})?password\s{1,8})\S{1,4096}",
            rf"\1{REDACTED}",
        ),
        (
            "putty-user-key-file",
            r"PuTTY-User-Key-File-\d:(?:[\s\S]{0,16384}?Private-(?:MAC|Hash):[^\r\n]{0,256}|[\s\S]*)",
            REDACTED,
        ),
)

# Files whose content is a secret as a whole.
_PATH_KEYS = ("file_path", "path", "notebook_path", "filename", "glob")
_PATH_SPLIT = re.compile(r"[^\s\"'`=<>;|&(),:@{}\[\]]+")
_PATCH_FILE = re.compile(r"^\*\*\* (?:(?:Add|Update|Delete) File|Move to): ([^\r\n]{1,4096})", re.M)


def sensitive_path(path: str) -> bool:
    name = re.split(r"[\\/]", path.rstrip("\\/ \t:"))[-1].lower()
    return name.startswith((".env", "credentials", "id_")) or name.endswith((".pem", ".key")) or name == ".netrc"


def sensitive_input(tool: Any, tool_input: Any) -> bool:
    """True when the tool call reads or writes a secrets file, by path argument, command word or patch header."""
    ti = tool_input if isinstance(tool_input, dict) else {"command": tool_input}
    keys = (*_PATH_KEYS, "pattern") if tool == "Glob" else _PATH_KEYS
    if any(isinstance(ti.get(k), str) and sensitive_path(ti[k]) for k in keys):
        return True
    for key in ("command", "cmd", "input", "patch"):
        v = ti.get(key)
        text = " ".join(x for x in v if isinstance(x, str)) if isinstance(v, list) else v
        if not isinstance(text, str):
            continue
        shell, marker, patch = text.partition("*** Begin Patch")
        if marker and any(sensitive_path(m.group(1)) for m in _PATCH_FILE.finditer(patch)):
            return True
        if key in ("command", "cmd") and any(sensitive_path(m.group(0)) for m in _PATH_SPLIT.finditer(shell)):
            return True
    return False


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
    s = _PASS_FLAG.sub(rf"\1{REDACTED}", s)
    low = s.lower()
    for needle, pattern, repl in _EXTRA:  # last: they take the word after a name, which may be "=" or "Bearer"
        if needle in low:
            s = re.sub(pattern, repl, s)  # re caches the compiled pattern
    return s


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
