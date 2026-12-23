"""AGENT HUB, the window of agent-top: platforms and roles, the work in the middle, the binding of a role, the text box.

`draw` turns the app's data into draw ops, with the parts of `_winboard`; `Hub` holds which panel has the keys and what
the background threads found on this PC. No curses here, and nothing is run on the screen's thread.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import os
import shutil
import subprocess
import threading
import urllib.request
from collections.abc import Sequence
from typing import Any

from agent_system.observe import _winboard as wb
from agent_system.observe import _wteam, chat
from agent_system.observe._wrole import TEAM
from agent_system.observe.chat import Line, clean, clip, wid

# short names, as in the bar on top and in the list
SHORT = {
    "eggbot": "Eggbot",
    _wteam.CHIEF: "CoS",
    "engineering-lead": "Eng Lead",
    "researcher": "Researcher",
    "builder": "Builder",
    "reviewer": "QA Reviewer",
}
PIPELINE = (
    (_wteam.CHIEF, "CoS", "cyan"),
    ("engineering-lead", "Lead", "cyan"),
    ("builder", "Build", "purple"),
    ("reviewer", "QA", "purple"),
)
KINDS = tuple(SHORT)
AREAS = ("input", "platforms", "roles", "centre", "binding")
TABS = ("Flow", "Diff/Term", "QA Trace")
# (sign, style) of a role's state, in the list; on top a finished one is a full dot
SIGNS = {
    "idle": ("○", "dim"),
    "running": ("◐", ""),
    "done": ("✔", "green"),
    "needs": ("◈", "gold"),
    "failed": ("✖", "red"),
}
# tokens that fit in the context of a model, as claude 2.1.356 itself says (/context and modelUsage, 2026-12-23).
# What a CLI reports for a conversation goes before this; a model that is not here has no bar.
WINDOWS = {"claude-opus-5-6": 1_000_000, "claude-sonnet-5-6": 1_000_000, "claude-haiku-5-5": 1_000_000}
# the same width each, for a terminal that may not have the signs
ASCII = str.maketrans(
    {"●": "*", "○": "o", "◐": "%", "◓": "%", "◑": "%", "◒": "%", "◈": "#", "✔": "+", "✖": "x", "▶": ">", "❯": ">", "•": "-", "·": "-"}
    | {"▒": "#", "░": ".", "⚙": "*", "─": "-", "│": "|", "├": "|", "└": "`", "┌": "+", "┐": "+", "┘": "+", "╭": "+", "╮": "+"}
    | {"╰": "+", "╯": "+", "▲": "^", "▼": "v", "…": ".", "⇧": "^", "↑": "^", "↓": "v", "←": "<", "→": ">", "⚡": "# "}
)


# ---- what is on this PC ------------------------------------------------------


@dataclasses.dataclass
class Platform:
    name: str  # of the command
    label: str
    tag: str
    ok: bool | None = None  # None = still looking
    about: str = "checking"  # its version, or why it cannot be used


def _call(argv: list[str], cwd: str | None = None, secs: float = 20) -> tuple[int, str]:
    """(exit code, output) of a short command without input; -1 if it did not run."""
    path = shutil.which(argv[0])
    if not path:
        return -1, "not installed"
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GH_PROMPT_DISABLED": "1", "GIT_TERMINAL_PROMPT": "0", "NO_COLOR": "1"}
    try:
        p = subprocess.run([path, *argv[1:]], stdin=subprocess.DEVNULL, capture_output=True, timeout=secs, cwd=cwd, env=env)
    except (OSError, subprocess.TimeoutExpired) as e:
        return -1, type(e).__name__
    return p.returncode, (p.stdout or p.stderr).decode("utf-8", "replace")


def _version(name: str) -> str:
    """Its version, "" if it is not installed or does not start."""
    code, said = _call([name, "--version"])
    words = said.split("\n")[0].split() if code == 0 else []
    return next((clean(w.strip("(),v"))[:20] for w in words if w[:1].isdigit() or w[1:2].isdigit()), "installed" if code == 0 else "")


def _mcp_servers(cwd: str) -> int:
    names: set[str] = set()
    for path in (os.path.expanduser("~/.claude.json"), os.path.join(cwd, ".mcp.json")):
        try:
            with open(path, encoding="utf-8") as f:
                names |= set(json.load(f).get("mcpServers") or {})
        except (OSError, ValueError, AttributeError, TypeError):
            pass
    return len(names)


class Scan:
    """Looks in the background; the screen only reads the attributes."""

    def __init__(self, cwd: str) -> None:
        self.cwd = cwd
        self.claude = Platform("claude", "Claude Code", "CLI")
        self.codex = Platform("codex", "Codex CLI", "CLI")
        self.opencode = Platform("opencode", "OpenCode", "CLI")
        self.ollama = Platform("ollama", "Ollama", "GPU")
        self.agy = Platform("agy", "Antigravity", "CLI")
        self.cursor = Platform("cursor-agent", "Cursor Agent", "CLI")
        self.github = Platform("gh", "GitHub / MCP", "SYS")
        self.rows = [self.claude, self.ollama, self.codex, self.opencode, self.agy, self.cursor, self.github]
        self.models: list[str] = []  # of ollama
        self.gpu: int | None = None  # percent
        self.dirty = False
        self._again = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True).start()

    def again(self) -> None:
        self._again.set()

    def _loop(self) -> None:
        for look in (self._clis, self._system):
            threading.Thread(target=look, daemon=True).start()
        while True:
            before = self.gpu, self.ollama.ok
            self._gpu()
            self._ollama()
            self.dirty |= before != (self.gpu, self.ollama.ok)
            if self._again.wait(5):
                self._again.clear()
                self._clis()
                self._system()

    def _clis(self) -> None:
        for p in (self.claude, self.codex, self.opencode, self.agy, self.cursor):
            version = _version(p.name)
            p.ok, p.about = bool(version), version or "not installed"
            if p is self.agy and version:
                p.ok, p.about = False, f"{version} is installed, but agent-top has no driver for it yet"
            self.dirty = True

    def _system(self) -> None:
        version, servers = _version("gh"), _mcp_servers(self.cwd)
        mcp = f"{servers} MCP server{'s' if servers != 1 else ''} set up"
        logged_in = bool(version) and _call(["gh", "auth", "status"])[0] == 0
        self.github.ok = logged_in
        self.github.about = f"gh {version}, {mcp}" if logged_in else f"gh is {'not logged in' if version else 'not installed'}; {mcp}"
        self.dirty = True

    def _gpu(self) -> None:
        code, said = _call(["nvidia-smi", "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"], secs=5)
        first = said.strip().split("\n")[0].strip()
        self.gpu = int(first) if code == 0 and first.isdecimal() else None
        self.ollama.tag = "GPU" if self.gpu is not None else "CPU"

    def _ollama(self) -> None:
        p = self.ollama
        if not shutil.which("ollama"):
            p.ok, p.about = False, "not installed"
            return
        try:
            with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=1) as r:
                self.models = [clean(str(m["name"]))[:40] for m in json.loads(r.read(1 << 20))["models"]]
            p.ok, p.about = True, f"{len(self.models)} models"
        except (OSError, ValueError, KeyError, TypeError):
            p.ok, p.about = False, "installed, but its server on 127.0.0.1:11434 does not answer (ollama serve)"


# ---- the state of the window -------------------------------------------------


class Hub:
    def __init__(self, app: Any) -> None:
        self.app = app
        self.area = "input"  # which panel has the keys
        self.tab = 0
        self.kanban = False
        self.platform = 0
        self.role = KINDS.index("builder")  # whose binding is shown
        self.only = False  # the middle shows that role alone
        self.bind = 0
        self.scan = Scan(app.v.cwd)
        self.cfg, self.bad = _wteam.load()

    @property
    def kind(self) -> str:
        return KINDS[self.role]


def state_of(kind: str, jobs: Sequence[Any]) -> str:
    """What a role is doing: what needs you goes before what runs, and that before what is done."""
    mine = [j for j in jobs if getattr(j, "group", "") == TEAM[kind][0]]
    if any(j.needs_you for j in mine):
        return "needs"
    if any(j.state == "running" for j in mine):
        return "running"
    if any(j.state == "failed" and j.new for j in mine):
        return "failed"
    return "done" if any(j.state in wb.FINISHED for j in mine) else "idle"


# ---- the frame ---------------------------------------------------------------

Rect = tuple[int, int, int, int]  # row, column, rows, columns


def _clock(secs: float | None) -> str:
    if secs is None:
        return ""
    s = max(0, int(secs))
    return f"{s // 60:02d}:{s % 60:02d}" if s < 3600 else f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def _top(c: wb._Canvas, app: Any, jobs: Sequence[Any], job: Any) -> None:
    roomy = c.w >= 120
    bar: Line = [("  │  " if roomy else " │ ", "dark")]
    left: Line = [("⚡", "gold"), (" AGENT HUB", "cyanb"), *bar]
    for i, (kind, name, style) in enumerate(PIPELINE):
        state = state_of(kind, jobs)
        sign, colour = ("●", "green") if state == "done" else SIGNS[state]
        if i:
            left.append(("  ──▶  " if roomy else " ▶ ", "purple" if i == 3 else "cyan"))
        left += [(name + " ", style), (sign, colour if state != "running" else style)]
    right: Line = []
    ctx = app.context(job)
    if ctx:
        cells, part = 16 if roomy else 6, min(1.0, ctx[0] / ctx[1])
        full = max(1, round(cells * part))
        tint = "green" if part < 0.7 else "gold" if part < 0.9 else "red"
        right += [*bar, ("CTX ", "comment"), ("▒" * full, tint), ("░" * (cells - full), "dark"), (f" {100 * part:.0f}%", tint)]
    cost = app.cost()
    if cost is not None:
        right += [*bar, (f"${cost:.2f}", "green")]
    took = _clock(wb._secs(job, dt.datetime.now(dt.UTC))) if job else ""
    if took:
        right += [*bar, (took, "")]
    x = c.put(0, 1, left, c.w - 1)
    while right and x + wb._width(right) > c.w - 1:  # the context goes first
        right = right[5:] if ctx and right[1][0] == "CTX " else right[2:]
    c.put(0, max(x, c.w - 1 - wb._width(right)), right, c.w)
    c.raw(1, 1, "─" * (c.w - 2), "dark")


def _title(text: str, style: str, mine: bool) -> Line:
    return [("▶ " if mine else "◈ ", style + "b"), (text, style + "b")]


def _platforms(c: wb._Canvas, hub: Hub, r: Rect, gap: int) -> int:
    """The list from row r[0] on; the rows used."""
    y, x, height, width = r
    mine, end, at = hub.area == "platforms", x + width, y
    c.put(y, x + 1, _title("PLATFORMS (LOCAL/API)", "cyan", mine), end)
    y += 1 + gap
    for i, p in enumerate(hub.scan.rows[: height - 1]):
        me = mine and i == hub.platform
        bg = "_sel" if me else ""
        if me:
            c.raw(y, x, " " * width, "base_sel")
        c.put(
            y,
            x + 1,
            [("● " if p.ok else "○ ", ("green" if p.ok else "comment") + bg), (p.label, ("" if p.ok else "comment") + bg)],
            end,
            "",
        )
        c.put(y, end - len(p.tag) - 3, [(f"[{p.tag}]", "comment" + bg)], end)
        y += 1
    p = hub.scan.rows[hub.platform]
    if mine and gap:
        for a, b in wb._layout(p.about, width - 4)[:2]:
            c.put(y, x + 3, [(p.about[a:b], "green" if p.ok else "gold")], end)
            y += 1
    return y - at


def _roles(c: wb._Canvas, hub: Hub, r: Rect, gap: int, jobs: Sequence[Any]) -> None:
    y, x, _, width = r
    mine, end = hub.area == "roles", x + width
    c.put(y, x + 1, _title("TEAM ROLES (PLAYBOOK)", "purple", mine), end)
    y += 1 + gap
    for i, kind in enumerate(KINDS):
        me, on = i == hub.role, hub.cfg[kind]["active"]
        bg = "_sel" if me else ""
        if me:
            c.raw(y, x, " " * width, "base" + bg)
        state = state_of(kind, jobs)
        sign, style = SIGNS[state]
        text = "gold" if state == "needs" else "" if on else "comment"
        tag = "[Claude]" if on else "[off]"
        c.put(y, x + 1, [(sign + " ", (style if bg != "_sel" or style != "dim" else "comment") + bg), (SHORT[kind], text + bg)], end)
        c.put(y, end - len(tag) - 1, [(tag, ("gold" if state == "needs" else "comment") + bg)], end)
        y += 1


def _left(c: wb._Canvas, hub: Hub, r: Rect, jobs: Sequence[Any], one: bool) -> None:
    y, x, height, width = r
    c.box(y, x, height, width, "cyan" if hub.area in ("platforms", "roles") else "border", [], [])
    y, x, height, width = y + 1, x + 1, height - 2, width - 2
    if one:
        if hub.area == "platforms":
            _platforms(c, hub, (y, x, height, width), 1)
        else:
            _roles(c, hub, (y, x, height, width), 1, jobs)
        return
    gap = int(height >= 24)
    used = _platforms(c, hub, (y, x, height - len(KINDS) - 2, width), gap)
    y += used + gap
    c.raw(y, x + 1, "─" * (width - 2), "dark")
    _roles(c, hub, (y + 1 + gap, x, height, width), gap, jobs)


def _binding(c: wb._Canvas, hub: Hub, r: Rect) -> None:
    y, x, height, width = r
    mine, own = hub.area == "binding", hub.cfg[hub.kind]
    c.box(y, x, height, width, "cyan" if mine else "border", [], [])
    y, x, width, stop = y + 1, x + 1, width - 2, y + height - 1
    end, gap = x + width, int(height >= 24)
    c.put(y, x + 1, [("▶ " if mine else "⚙ ", "orangeb"), ("BINDING", "orangeb")], end)
    c.put(y + 1, x + 1, [(TEAM[hub.kind][0], "orange")], end)
    y += 2 + gap
    row = 0

    def entry(text: str, chosen: bool, usable: bool) -> None:
        nonlocal y, row
        if y < stop:
            bg = "_sel" if mine and row == hub.bind else "_row" if chosen else ""
            if bg:
                c.raw(y, x, " " * width, "base" + bg)
            c.put(y, x + 1, [("▶ " if chosen else "  ", bg), (text, ("" if usable else "comment") + bg)], end)
        y, row = y + 1, row + 1

    c.put(y, x + 1, [("PLATFORM", "comment")], end)
    y += 1
    for p in hub.scan.rows[:-1]:
        entry(f"{p.label} ({p.tag})", p is hub.scan.claude, p is hub.scan.claude and p.ok is not False)
    y += gap
    c.put(y, x + 1, [("MODEL", "comment")], end)
    y += 1
    for m in _wteam.MODELS:
        entry(m + ("  recommended" if m == _wteam.ROLES[hub.kind].model else ""), m == own["model"], True)
    y += gap
    if y < stop:
        c.put(y, x + 1, [("RULES", "comment")], end)
    y += 1
    if mine and row == hub.bind and y < stop:
        c.put(y - 1, x + 7, [("Enter edits", "cyan")], end)
    for rule in own["constraints"].split("\n"):
        text = clean(rule.strip().removeprefix("-").strip())
        for i, (a, b) in enumerate(wb._layout(text, width - 4) if text else ()):
            if y < stop:
                c.put(y, x + 1, [("• " if i == 0 else "  ", "comment"), (text[a:b], "")], end)
            y += 1


def _tabs(c: wb._Canvas, hub: Hub, r: Rect, jobs: Sequence[Any]) -> None:
    y, x, _, width = r
    at = x
    for i, name in enumerate(TABS):
        me = i == hub.tab
        at = c.put(y, at, [(f" [{i + 1}] {name} ", "bold_row" if me else "comment")], x + width)
    counts = (
        (sum(bool(j.needs_you) for j in jobs), "needs you", "gold"),
        (sum(j.state == "running" and not j.needs_you for j in jobs), "running", "green"),
        (sum(j.new and j.state in wb.FINISHED for j in jobs), "new", "purple"),
    )
    right: Line = [(f"  {n} {word}", style) for n, word, style in counts if n]
    if hub.only:
        right.insert(0, (f"  only {SHORT[hub.kind]}", "cyan"))
    if at + wb._width(right) <= x + width:
        c.put(y, x + width - wb._width(right), right, x + width)
    c.raw(y + 1, x, "─" * width, "dark")


def low(h: int, w: int) -> bool:
    """The list and the conversation do not fit above each other."""
    return h < 34 or w < wb.WIDE


def _flow(c: wb._Canvas, app: Any, jobs: Sequence[Any], job: Any, r: Rect) -> None:
    y, x, height, width = r
    if height < 3:
        return
    if low(c.h, c.w):
        if app.v.chat:
            wb._conversation(c, app, job, y, x, width, height, True)
        else:
            wb._board(c, app, jobs, job, y, x, width, height)
        return
    need = sum(2 if e.job else 1 for e in wb.rows(app, jobs, job.id if job else app.v.sel)) or 2
    top = min(need, max(8, height // 2))
    wb._board(c, app, jobs, job, y, x, width, top)
    c.raw(y + top, x, "─" * width, "dark")
    wb._conversation(c, app, job, y + top + 1, x, width, height - top - 1, True)


def _input(c: wb._Canvas, app: Any, y: int, height: int, text: tuple[list[str], int, int], who: str) -> None:
    hub, v, w = app.hub, app.v, c.w
    rows, row, col = text
    mine = hub.area == "input"
    c.box(y, 0, height, w, "cyan" if mine else "border", [], [("^K new or change  ^Q quit", "dim")])
    info: Line = [(clip(clean(app.header()), w - 30), "dim")]
    c.put(y, w - 4 - wb._width(info), [(" ", ""), *info, (" ", "")], w - 1)
    x = 5 + wid(who)
    body = height - 2
    first = max(0, min(row - body + 1, len(rows) - body))
    if not first:
        c.put(y + 1, 2, [("❯ ", "green"), (who, "cyan")], w - 2)
    for i, ln in enumerate(rows[first : first + body]):
        c.put(y + 1 + i, x, [(ln, "")], w - 1)
    if not v.buf:
        c.put(y + 1, x + 1, [("type a message" if mine else "Esc: type a message", "dim")], w - 2)
    v.caret = mine
    if mine:
        v.cursor = (y + 1 + row - first, min(x + col, w - 2))


def _status(c: wb._Canvas, app: Any) -> None:
    hub, scan, y = app.hub, app.hub.scan, c.h - 1
    queued = app.queued()
    if app.v.msg or queued:
        c.put(y, 1, [(app.v.msg.replace("\n", " "), "yel"), ("   " if app.v.msg and queued else "", ""), (queued, "cyan")], c.w - 1)
        return
    bar = ("  │  ", "dark")
    why = getattr(app.m.backends.get("claude"), "why", "not installed")
    ready = "checking" if why == "checking" else "off" if why else "Ready"
    left: Line = [("● " if not why else "○ ", "green" if not why else "comment"), (f"Claude: {ready}", ""), bar]
    if scan.ollama.about != "not installed":
        left.append((f"Ollama: {'Ready' if scan.ollama.ok else 'checking' if scan.ollama.ok is None else 'off'}", ""))
        left.append(("  " if scan.gpu is not None else "", ""))
    if scan.gpu is not None:
        left.append((f"GPU {scan.gpu}%", ""))
    panel = hub.area != "input"
    keys = [("[⇧Tab] Panels", True), ("[1-3] View", panel), ("[P] Auto-Bind", panel), ("[A] +Platform", panel), ("[Tab] Kanban", panel)]
    if panel:
        keys.append(("[Esc] Type", True))
    hints: Line = [bar, *((k + "   ", "" if on else "dim") for k, on in keys)]
    if wb._width(left) + wb._width(hints) > c.w - 2:
        hints = [bar, *((k + "  ", "") for k, on in keys if on)]
    c.put(y, 1, [*left, *hints], c.w - 1)


def draw(app: Any, h: int, w: int) -> list[Any]:
    v, hub = app.v, app.hub
    v.cursor, v.caret = (0, 0), False
    if h < 14 or w < 60:
        small = clip(f"terminal too small ({w}x{h}), need 60x14", w)
        return [(0, 0, small, "hi")] if h > 0 and small else []
    c = wb._Canvas(h, w)
    c.round = True
    if not app.m.loaded:  # what is chosen while the history still loads would stay
        v.auto = None
    everyone = app.everyone()
    jobs = app.jobs()
    job = wb.selected(jobs, v)
    v.moving = any(wb.moves(j) for j in everyone)
    _top(c, app, everyone, job)

    who = app.short_target()
    text = wb._input_rows(v.buf, v.pos, w - 7 - wid(who))
    high = max(1, min(6 if h >= 24 else 3, len(text[0]))) + 2
    air = int(h >= 36)
    y, stop = 2 + air, h - 1 - high - air  # the panels are between
    _input(c, app, h - 1 - high, high, text, who)
    _status(c, app)
    if app.picker:
        wb._picker(c, app, app.picker, y, stop - y)
        return _finish(app, c)
    hits = app.completion()
    if hits:
        n = max(0, min(len(hits), 6, stop - y - 8))
        stop -= n
        if n:
            wb._completion(c, app, hits, stop, n)
    height = stop - y
    one, three = w < wb.WIDE, w >= 120
    lw, rw = (36, 32) if w >= 150 else (31, 28)
    if one:
        lw = rw = w
    if hub.area in ("platforms", "roles") or (not one and (three or hub.area != "binding")):
        _left(c, hub, (y, 0, height, lw), everyone, one)
    if hub.area == "binding" or three:
        _binding(c, hub, (y, w - rw if three else 0, height, rw if three else lw))
    if not one or hub.area in ("input", "centre"):
        x = 0 if one else lw + 1
        width = w - x - (rw + 1 if three else 0)
        c.box(y, x, height, width, "cyan" if hub.area == "centre" else "border", [], [])
        inner = (y + 1, x + 2, height - 2, width - 4)
        _tabs(c, hub, inner, everyone)
        _flow(c, app, jobs, job, (inner[0] + 2 + air, inner[1], inner[2] - 2 - air, inner[3]))
    return _finish(app, c)


def _finish(app: Any, c: wb._Canvas) -> list[Any]:
    return [(y, x, text.translate(ASCII), style) for y, x, text, style in c.ops] if app.ascii else c.ops


def context(job: Any, conv: chat.Conv | None) -> tuple[int, int] | None:
    """(tokens in the context of a conversation, how many fit), or None if one of them is not known."""
    if not conv or not conv.used:
        return None
    window = conv.window or WINDOWS.get(str(getattr(conv, "model", "")), 0)
    return (conv.used, window) if window else None
