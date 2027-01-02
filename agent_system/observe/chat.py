"""Conversations started from agent-top: run an agent CLI headless, parse its JSON stream, lay the text out in cells.

Everything typed or received stays in memory. The CLI runs without a shell in its own process group. AGENT_EVENTS_DIR=/dev/null
keeps the observe hook from spooling these conversations; every other hook of the CLI, permission gates included, still runs.
"""

from __future__ import annotations

import contextlib
import dataclasses
import errno
import ipaddress
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.parse
from collections.abc import Callable
from functools import lru_cache
from typing import Any

from agent_system.observe._wintui import BUSY, GOOD

if sys.platform == "win32":
    from agent_system.observe import _winproc

CONV_CAP = 1_000_000  # characters kept per conversation; the oldest items go first
TOOL_CAP = 20_000  # characters kept of one tool input or output
LINE_CAP = 16 << 20  # one JSON line longer than this is dropped
Seg = tuple[str, str]  # text, style
Line = list[Seg]

# ---- text in terminal cells -------------------------------------------------

_ESC = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|[\]PX^_][^\x07\x1b]*(?:\x07|\x1b\\)?|[ -/]*[0-~])")


@lru_cache(maxsize=4096)
def clean(s: str) -> str:
    """One printable line: no escape sequences, control characters, bidi or other invisible format characters."""
    if s.isascii() and s.isprintable():
        return s
    s = unicodedata.normalize("NFC", _ESC.sub("", s).replace("\t", "    "))
    drop = ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp")
    return "".join(
        " " if c == "\n" else c for c in s if c == "\n" or (unicodedata.category(c) not in drop and not "\ufe00" <= c <= "\ufe0f")
    )


def wid(s: str) -> int:
    if s.isascii():
        return len(s)
    return sum(0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)


def clip(s: str, n: int) -> str:
    """The longest prefix of at most n cells."""
    if s.isascii():
        return s[: max(0, n)]
    for i, c in enumerate(s):
        n -= wid(c)
        if n < 0:
            return s[:i]
    return s


def wrap(segs: Line, width: int, indent: str = "") -> list[Line]:
    """Word-wrap styled text to `width` cells; continuation lines start with `indent`; over-long words are cut."""
    width = max(width, len(indent) + 2)
    out: list[Line] = [[]]
    n = 0
    for text, style in segs:
        for tok in re.findall(r"\s+|\S+", text):
            if n + wid(tok) > width and n > len(indent):
                out.append([(indent, "")] if indent else [])
                n = len(indent)
                if tok.isspace():
                    continue
            while wid(tok) > width - n:
                head = clip(tok, width - n)
                out[-1].append((head, style))
                out.append([(indent, "")] if indent else [])
                tok, n = tok[len(head) :], len(indent)
            out[-1].append((tok, style))
            n += wid(tok)
    return out


_INLINE = re.compile(r"\*\*(.+?)\*\*|`([^`]+)`")


def _inline(s: str, style: str = "") -> Line:
    out: Line = []
    pos = 0
    for m in _INLINE.finditer(s):
        out += [(s[pos : m.start()], style), (m.group(1) or m.group(2), "bold" if m.group(1) else "code")]
        pos = m.end()
    return [seg for seg in (*out, (s[pos:], style)) if seg[0]]


def fmt(text: str, width: int) -> list[Line]:
    """Light formatting: headings, bold, inline code, lists and code blocks. Everything else is plain wrapped text."""
    out: list[Line] = []
    code = False
    for raw in text.split("\n"):
        s = clean(raw)
        if s.lstrip().startswith("```"):
            code = not code
        elif code:
            out += [[("│ ", "dim"), *ln] for ln in wrap([(s, "code")], width - 2)]
        elif m := re.match(r"#{1,6}\s+(.*)", s):
            out += wrap([(m.group(1).replace("**", ""), "hi")], width)
        elif m := re.match(r"(\s*)([-*+]|\d+[.)])\s+(.*)", s):
            mark = f"{m.group(1)[:12]}{'•' if m.group(2) in '-*+' else m.group(2)} "
            out += wrap([(mark, "pink"), *_inline(m.group(3))], width, " " * len(mark))
        else:
            out += wrap(_inline(s), width)
    return out


# ---- a conversation ---------------------------------------------------------


@dataclasses.dataclass
class Item:
    kind: str  # user | text | tool | note
    text: str = ""  # tool: its output
    id: str = ""
    name: str = ""
    inp: str = ""
    status: str = ""  # tool: run | ok | fail | denied
    cache: tuple[Any, list[Line]] | None = None

    def lines(self, width: int, expand: bool) -> list[Line]:
        key = (len(self.text), len(self.inp), self.status, width, expand)
        if not self.cache or self.cache[0] != key:
            self.cache = (key, self._lines(width, expand))
        return self.cache[1]

    def _lines(self, width: int, expand: bool) -> list[Line]:
        if self.kind == "user":
            body = [ln for raw in self.text.split("\n") for ln in wrap([(clean(raw), "bold")], width - 2)]
            return [[], *([("❯ " if i == 0 else "  ", "pink"), *ln] for i, ln in enumerate(body)), []]
        if self.kind == "note":
            return wrap([(clean(self.text), {"fail": "fail", "hint": "hi", "busy": BUSY}.get(self.status, "dim"))], width)
        if self.kind == "text":
            return fmt(self.text.strip("\n"), width)
        mark, style = {"ok": ("+", GOOD), "fail": ("-", "fail"), "denied": ("!", "fail")}.get(self.status, ("…", BUSY))
        tail = {"ok": "done", "fail": "failed", "denied": "permission needed"}.get(self.status, "running")
        room = width - wid(clean(self.name)) - len(tail) - 6
        head: Line = [
            (f"{mark} ", style),
            (clean(self.name), "bold"),
            (f"  {clip(clean(_brief(self.inp)), room)}", "dim"),
            (f"  {tail}", style),
        ]
        out = [head]
        if expand:
            for title, body_ in (("input", self.inp), ("output", self.text)):
                out.append([(f"  {title}", "dim")])
                out += [[("  │ ", "dim"), *ln] for raw in body_.split("\n") for ln in wrap([(clean(raw), "code")], width - 4)]
        return out


def _brief(inp: str) -> str:
    try:
        d = json.loads(inp)
        vals = [v for v in d.values() if isinstance(v, str)]
        return next(
            (d[k] for k in ("command", "file_path", "path", "pattern", "url", "description") if isinstance(d.get(k), str)),
            "".join(vals[:1]),
        )
    except (ValueError, AttributeError, RecursionError):
        return inp


Todos = dict[str, tuple[str, str]]  # an agent's own task list: id -> (status, text)


TODO_TOOLS = ("todowrite", "taskcreate", "taskupdate")


def todo(state: Todos | None, name: str, inp: str, out: str) -> None:
    """Follow a task list from one finished tool call. Anything unclear changes nothing."""
    kind = name.removeprefix("↳ ").lower()
    if state is None or kind not in TODO_TOOLS:
        return
    try:
        d = json.loads(inp)
        if kind == "todowrite":
            new = {str(i): (str(t["status"]), str(t.get("content") or "")[:200]) for i, t in enumerate(d["todos"])}
            state.clear()
            state.update(new)
        elif kind == "taskcreate":
            if m := re.search(r'Task #(\d+)|"id"\s*:\s*"?(\d+)', out):
                state.setdefault(m[1] or m[2], ("pending", str(d.get("subject") or "")[:200]))
        elif (tid := str(d["taskId"])) in state:
            if d.get("status") == "deleted":
                del state[tid]
            else:
                was = state[tid]
                state[tid] = str(d.get("status") or was[0]), str(d.get("subject") or was[1])[:200]
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        pass


def _end_group(proc: subprocess.Popen[bytes]) -> None:
    """Once the CLI has exited: kill what it left running in its process group, as closing the job does on Windows.

    Asked before the exit is collected: until then no other group can get this id.
    """
    if sys.platform != "win32" and proc.returncode is None and os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT):
        with contextlib.suppress(PermissionError, ProcessLookupError):  # macOS: only the exited CLI is left in it
            os.killpg(proc.pid, signal.SIGKILL)


def tokens(usage: Any) -> int:
    """What one request of claude had in its context, by the usage that came with the answer."""
    if not isinstance(usage, dict):
        return 0
    parts = (usage.get(k) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens"))
    return sum(n for n in parts if isinstance(n, int))


class Conv:
    def __init__(self, n: int, backend: Backend, cwd: str, extra: list[str], emit: Callable[[Conv, str, str], None]) -> None:
        self.n, self.backend, self.cwd, self.extra, self.emit = n, backend, cwd, extra, emit
        self.items: list[Item] = []
        self.sid = ""
        self.state = "new"  # new | running | done | failed | permission | stopped
        self.error, self.secs = "", 0.0
        self.cost: float | None = None
        self.used = self.window = 0  # tokens in its context, and how many fit in; 0 = not known
        self.effort = self.mode = ""  # reasoning effort and permission mode, as the CLI names them; "" = not known
        self.proc: subprocess.Popen[bytes] | None = None
        self.started, self.stop_at, self.kills = 0.0, 0.0, 0
        self.out, self.err, self.skip = b"", b"", False
        self.seen: set[str] = set()  # message ids whose text already arrived as deltas
        self.denied = False
        self.queued = ""
        self.todos: Todos | None = {}  # None = only partly known
        # of the Supervisor link (`_wpool`): the PUSHBACK_ALERT of this turn and its id, and the id of the brief it works for
        self.alert = self.alert_id = self.brief = ""
        # of that brief: the `tag` of the Supervisor that wrote it, its title, and whether it came from outside agent-top
        self.brief_by = self.brief_title = ""
        self.brief_external = False

    @property
    def id(self) -> str:
        return f"conv:{self.n}"

    @property
    def title(self) -> str:
        return clip(clean(next((i.text for i in self.items if i.kind == "user"), "")[:200]), 60)

    # -- process --

    @property
    def busy(self) -> bool:
        """Work goes on; of a lead also while only its sub-agents run (`_winlive.Live`)."""
        return self.state == "running"

    def send(self, prompt: str) -> bool:
        if self.state == "running":
            return False
        if self.proc:  # it gave its result but is still shutting down (session-end hooks): resume it only when it is gone
            self.queued = prompt
            return True
        self.add(Item("user", prompt))
        self.state, self.error, self.started, self.stop_at, self.kills, self.denied = "running", "", time.monotonic(), 0.0, 0, False
        self.out, self.err = b"", b""
        try:
            pipe, argv = subprocess.PIPE, [*resolve(self.backend.argv(self.sid)), *self.extra]
            popen: Any = subprocess.Popen
            if sys.platform == "win32":
                popen = _winproc.popen
            self.proc = popen(argv, cwd=self.cwd, env=private_env(), start_new_session=True, stdin=pipe, stdout=pipe, stderr=pipe)
        except OSError as e:
            self.finish("failed", f"cannot start {self.backend.name}: {e.strerror}")
            return True
        for f in (self.proc.stdout, self.proc.stderr):
            assert f
            os.set_blocking(f.fileno(), False)
        threading.Thread(target=self._feed, args=(self.proc, prompt.encode("utf-8", "replace")), daemon=True).start()
        self.emit(self, "Start", "")
        return True

    @staticmethod
    def _feed(proc: subprocess.Popen[bytes], data: bytes) -> None:
        try:
            assert proc.stdin
            with proc.stdin as f:
                f.write(data)
        except (OSError, ValueError):
            pass  # the CLI exited before it read the prompt; its exit status tells the rest

    def pump(self) -> bool:
        """Read what the CLI printed, without blocking. True if anything changed."""
        if not self.proc:
            return False
        assert self.proc.stdout and self.proc.stderr
        if sys.platform != "win32":
            _end_group(self.proc)
        dead = self.proc.poll() is not None  # before the read, so that nothing printed last is lost
        new = self._read(self.proc.stdout, 1 << 20)
        self.err = (self.err + self._read(self.proc.stderr, 1 << 16))[-4000:]
        self.out += new
        *lines, self.out = self.out.split(b"\n")
        if dead and len(new) < 1 << 20:
            lines.append(self.out)
        for line in lines:
            if not self.skip:
                self._line(line)
            self.skip = False
        if len(self.out) > LINE_CAP:
            self.out, self.skip = b"", True
        if self.stop_at and not dead and time.monotonic() > self.stop_at:
            self._signal()
        if dead and len(new) < 1 << 20:
            rc = self.proc.returncode
            for f in (self.proc.stdout, self.proc.stderr):
                f.close()
            if sys.platform == "win32":
                _winproc.close(self.proc)
            self.proc = None
            if self.state != "running":
                pass  # the CLI reported its own result before it exited
            else:
                err = clean(self.err.decode("utf-8", "replace").strip())
                self.finish("failed" if rc else "permission" if self.denied else "done", (err or f"exit code {rc}") if rc else "")
            if self.queued:
                prompt, self.queued = self.queued, ""
                self.send(prompt)
            return True
        return bool(new)

    @staticmethod
    def _read(f: Any, cap: int) -> bytes:
        got = b""
        while len(got) < cap:
            try:
                b = os.read(f.fileno(), 1 << 16)
            except BlockingIOError:
                break
            if not b:
                break
            got += b
        return got

    def _line(self, line: bytes) -> None:
        try:
            d = json.loads(line)
            if isinstance(d, dict):
                self.backend.parse(self, d)
        except (ValueError, TypeError, AttributeError, KeyError, RecursionError):
            pass  # not JSON, or not a shape we know: the exit status still tells how the run ended

    def stop(self) -> None:
        if self.proc and not self.stop_at:
            self._signal()

    def _signal(self) -> None:
        """SIGINT, then SIGTERM, then SIGKILL, 3 s apart, only to the process group this conversation started."""
        if sys.platform == "win32":
            if self.proc and self.proc.poll() is None:
                _winproc.stop(self.proc, self.kills)
                self.kills, self.stop_at = self.kills + 1, time.monotonic() + 3
            return
        if self.proc and self.proc.poll() is None:
            with contextlib.suppress(PermissionError, ProcessLookupError):  # it exited just now
                os.killpg(self.proc.pid, (signal.SIGINT, signal.SIGTERM, signal.SIGKILL)[min(self.kills, 2)])
            self.kills, self.stop_at = self.kills + 1, time.monotonic() + 3

    # -- content --

    def add(self, item: Item) -> Item:
        self.items.append(item)
        size = sum(len(i.text) + len(i.inp) for i in self.items)
        while size > CONV_CAP and len(self.items) > 1:
            old = self.items.pop(0)
            size -= len(old.text) + len(old.inp)
        return item

    def text(self, s: Any) -> None:
        if isinstance(s, str) and self.items and self.items[-1].kind == "text":
            self.items[-1].text = (self.items[-1].text + s)[-CONV_CAP:]
        elif isinstance(s, str):
            self.add(Item("text", s))

    def tool(self, tid: str, name: str = "", inp: Any = None, out: Any = None, status: str = "") -> None:
        it = next((i for i in reversed(self.items) if i.kind == "tool" and i.id == tid), None)
        if not it:
            it = self.add(Item("tool", id=tid, name=name or "?", status="run"))
            self.emit(self, "PreToolUse", it.name)
        if inp:
            it.inp = json.dumps(inp, ensure_ascii=False, indent=1)[:TOOL_CAP]
        if out is not None:
            it.text = _text(out)[:TOOL_CAP]
            if status not in ("fail", "denied"):
                todo(self.todos, it.name, it.inp, it.text)
        if status and it.status == "run":
            it.status = status
            self.denied |= status == "denied"
            self.emit(self, "PostToolUse" if status == "ok" else "PostToolUseFailure", it.name)

    def finish(self, state: str, error: str = "") -> None:
        if self.stop_at:  # the CLI reports an interrupt as an error of its own
            state, error = "stopped", ""
        self.state, self.error, self.secs = state, error[:2000], time.monotonic() - self.started
        for i in self.items:
            if i.kind == "tool" and i.status == "run":
                i.status = "fail"
        cost = f" · ${self.cost:.4f} session cost" if self.cost is not None else ""
        self.add(Item("note", f"── {state.upper()} · {self.secs:.1f}s{cost}", status="fail" if state in ("failed", "permission") else ""))
        if error:
            self.add(Item("note", self.error, status="fail"))
        if state == "permission":
            self.add(
                Item(
                    "note",
                    "A permission was denied: a headless run cannot ask. /open goes on in the real CLI: answer there.",
                    status="hint",
                )
            )
        self.emit(self, "Stop" if state != "failed" else "StopFailure", "")

    def lines(self, width: int, expand: bool) -> list[Line]:
        return [ln for i in self.items for ln in i.lines(width, expand)]


def _text(v: Any) -> str:
    if isinstance(v, list):
        return "\n".join(str(b.get("text") or f"[{b.get('type')}]") if isinstance(b, dict) else str(b) for b in v)
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)


# ---- backends ---------------------------------------------------------------


def parse_claude(c: Conv, d: dict[str, Any]) -> None:
    """`claude -p --output-format stream-json --verbose --include-partial-messages`"""
    if isinstance(d.get("session_id"), str) and d.get("type") in ("system", "result"):
        c.sid = d["session_id"]
    typ, sub = d.get("type"), bool(d.get("parent_tool_use_id"))
    if typ == "stream_event" and not sub:
        ev = d["event"]
        if ev["type"] == "message_start":
            c.seen.add(ev["message"]["id"])
        elif ev["type"] == "content_block_start" and ev["content_block"]["type"] == "text":
            c.add(Item("text", ev["content_block"].get("text") or ""))
        elif ev["type"] == "content_block_start" and ev["content_block"]["type"] == "tool_use":
            c.tool(ev["content_block"]["id"], ev["content_block"]["name"])
        elif ev["type"] == "content_block_delta" and ev["delta"]["type"] == "text_delta":
            c.text(ev["delta"]["text"])
    elif typ == "assistant":
        for b in d["message"]["content"]:
            if b["type"] == "tool_use":
                c.tool(b["id"], ("↳ " if sub else "") + b["name"], inp=b["input"])
            elif b["type"] == "text" and not sub and d["message"].get("id") not in c.seen:  # e.g. an API error: never streamed
                c.add(Item("text", b["text"]))
    elif typ == "user" and isinstance(d["message"]["content"], list):
        for b in d["message"]["content"]:
            if b["type"] == "tool_result":
                c.tool(b["tool_use_id"], out=b.get("content") or "", status="fail" if b.get("is_error") else "ok")
    elif typ == "system" and d.get("subtype") == "permission_denied":
        c.tool(d["tool_use_id"], d.get("tool_name") or "", status="denied")
    elif typ == "result" and c.state == "running":
        c.cost = d["total_cost_usd"] if isinstance(d.get("total_cost_usd"), (int, float)) else None
        err = "; ".join(map(str, d.get("errors") or [])) or str(d.get("result") or d.get("subtype")) if d.get("is_error") else ""
        c.finish("failed" if d.get("is_error") else "permission" if c.denied or d.get("permission_denials") else "done", err)


def parse_opencode(c: Conv, d: dict[str, Any]) -> None:
    """`opencode run --format json`: whole parts, no deltas."""
    if isinstance(d.get("sessionID"), str):
        c.sid = d["sessionID"]
    typ, part = d.get("type"), d.get("part") or {}
    if typ == "text":
        c.add(Item("text", str(part["text"])))
    elif typ == "tool_use":
        st = part["state"]
        bad = st["status"] == "error"
        denied = bad and "permission" in str(st.get("error"))
        c.tool(
            part["id"], part["tool"], st.get("input"), st.get("error" if bad else "output"), "denied" if denied else "fail" if bad else "ok"
        )
    elif typ == "step_finish" and isinstance(part.get("cost"), (int, float)):
        c.cost = (c.cost or 0) + part["cost"]
    elif typ == "error":
        e = d.get("error")
        c.finish("failed", str((e.get("message") or e.get("data") or e.get("type")) if isinstance(e, dict) else e))


@dataclasses.dataclass
class Backend:
    name: str
    argv: Callable[[str], list[str]]  # session id ("" = new) -> headless command; the prompt goes to stdin
    parse: Callable[[Conv, dict[str, Any]], None]
    open: Callable[[str], list[str]]  # session id -> interactive command
    why: str | None = "checking"  # reason it is unavailable; None = usable

    def probe(self) -> None:
        path = shutil.which(self.name)
        if not path:
            self.why = "not on PATH"
            return
        try:
            try:
                p = subprocess.run([path, "--version"], stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
            except OSError as e:
                if e.errno != errno.ENOEXEC:
                    raise
                # no shebang: ask as a shell would, for the reason it prints
                p = subprocess.run(["/bin/sh", path, "--version"], stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
                p.returncode = p.returncode or 1  # headless runs start it without a shell, so it stays unusable
            msg = (p.stderr or p.stdout).decode("utf-8", "replace").strip().split("\n")[0]
            self.why = clean(msg)[:200] or f"exit code {p.returncode}" if p.returncode else None
        except (OSError, subprocess.TimeoutExpired) as e:
            self.why = type(e).__name__


def backends() -> dict[str, Backend]:
    claude = ["claude", "-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages"]
    # --standalone: a private server that dies with the run, instead of a background service that outlives it
    oc = ["opencode", "run", "--standalone", "--format", "json"]
    table = (
        Backend("claude", lambda s: [*claude, *(["--resume", s] if s else [])], parse_claude, lambda s: ["claude", "--resume", s]),
        Backend(
            "opencode",
            lambda s: [*oc, *(["--session", s] if s else [])],
            parse_opencode,
            lambda s: ["opencode", "--standalone", "--session", s],
        ),
    )
    return {b.name: b for b in table}


def resolve(argv: list[str]) -> list[str]:
    """argv with the first match on PATH: Popen alone would skip a broken one and quietly run another version further down."""
    return [shutil.which(argv[0]) or argv[0], *argv[1:]]


def child_env() -> dict[str, str]:
    """For a CLI that agent-top starts: Glob of Claude Code leaves out what git ignores, unless the user has set otherwise."""
    return {"CLAUDE_CODE_GLOB_NO_IGNORE": "false", **os.environ}


API = "https://api.anthropic.com"
# with one of these the login is not for the API itself: a gateway on this machine may be all that takes it
# (its key can also be in the custom headers, and claude would send them to the API)
_NOT_DIRECT = ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_CUSTOM_HEADERS", "CLAUDE_CODE_USE_BEDROCK",
               "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_USE_MANTLE", "CLAUDE_CODE_USE_ANTHROPIC_AWS",
               "CLAUDE_CODE_USE_ANTHROPIC_GOOGLE_CLOUD", "CLAUDE_CODE_USE_GATEWAY")


def _settings(path: str) -> dict[str, Any]:
    """A settings file of claude; {} if it is not there or broken."""
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8-sig") as f:
            d = json.load(f)
    except (OSError, ValueError, RecursionError):
        return {}
    return d if isinstance(d, dict) else {}


def _local_root(cwd: str) -> str:
    """Where claude also looks for settings.local.json: the root of the repository, of a worktree that of its main checkout."""
    d = os.path.abspath(cwd)
    while not os.path.exists(git := os.path.join(d, ".git")):
        if os.path.dirname(d) == d:
            return cwd
        d = os.path.dirname(d)
    if os.path.isfile(git):
        with contextlib.suppress(OSError, ValueError), open(git, encoding="utf-8") as f:
            main, found, _ = f.read(4096).partition("gitdir:")[2].strip().replace("\\", "/").rpartition("/.git/worktrees/")
            if found:
                return main
    return d


def _loopback(url: str) -> bool:
    try:
        host = urllib.parse.urlsplit(url).hostname or ""
        return host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def direct(args: list[str], cwd: str) -> list[str]:
    """The arguments of a claude run in `cwd`; without hooks (`--safe-mode`) it does not go to a proxy on this machine.

    Such a proxy is started by a hook, so nothing starts it for this run. To call at each start: the settings may change.
    """
    # ponytail: a .cmd shim of Windows cannot take JSON (`_winproc`), so it stays as it was; a settings file if someone needs it
    if "--safe-mode" not in args or (shutil.which("claude") or "").lower().endswith((".cmd", ".bat")):
        return args
    out = list(args)
    at = out.index("--settings") + 1 if "--settings" in out[:-1] else 0
    try:
        flag = json.loads(out[at]) if at else {}
        given = {**flag.get("env", {})}
    except (ValueError, TypeError, AttributeError):  # a file, or not as claude takes it
        return args
    home = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    if sys.platform == "win32":
        system = os.path.join(os.environ.get("ProgramFiles") or r"C:\Program Files", "ClaudeCode")
    else:
        system = "/Library/Application Support/ClaudeCode" if sys.platform == "darwin" else "/etc/claude-code"
    parts = os.path.join(system, "managed-settings.d")
    extra = []
    with contextlib.suppress(OSError):
        extra = [os.path.join(parts, n) for n in sorted(os.listdir(parts)) if n.endswith(".json") and not n.startswith(".")]
    own = [os.path.join(home, "settings.json"), os.path.join(cwd, ".claude", "settings.json")]
    own += [os.path.join(d, ".claude", "settings.local.json") for d in (cwd, _local_root(cwd))]
    managed = [os.path.join(system, "managed-settings.json"), *extra, os.path.join(home, "remote-settings.json")]
    # lowest first, as claude applies them: the process, user, project, local, --settings, managed
    forced = [_settings(p) for p in managed]
    levels = [*(_settings(p) for p in own), flag, *forced]
    env = dict(os.environ)
    for d in levels:
        if isinstance(e := d.get("env"), dict):
            env.update(e)
    if any(isinstance(d.get("env"), dict) and "ANTHROPIC_BASE_URL" in d["env"] for d in forced):
        return args  # no argument wins over it
    if not _loopback(str(env.get("ANTHROPIC_BASE_URL") or "")):
        return args
    if any(env.get(k) for k in _NOT_DIRECT) or any(d.get("apiKeyHelper") for d in levels):
        return args
    flag["env"] = {**given, "ANTHROPIC_BASE_URL": API}
    if at:
        out[at] = json.dumps(flag)
    else:
        out += ["--settings", json.dumps(flag)]
    return out


def private_env() -> dict[str, str]:
    return {**child_env(), "AGENT_EVENTS_DIR": os.devnull}
