"""The one-window dashboard of agent-top on Windows: pure functions from the app's data to draw ops. No curses here.

`draw` reads the app and writes back only the scroll bookkeeping (`v.total`, `v.scroll`, `v.fresh`, `panel_scroll`),
the cursor position, the page size and, when nothing is selected, the automatic choice (`v.auto`).
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import re
import sys
import time
import unicodedata
from collections.abc import Sequence
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Protocol

from agent_system.observe import chat
from agent_system.observe.chat import Line, clean, clip, wid

if TYPE_CHECKING:
    from agent_system.observe.top import Op, View

DONE = "done:fold"  # pseudo id of the "done N" line: selectable, Enter toggles `show_done`
FINISHED = ("done", "failed", "stopped")
WIDE = 90  # below this there is one column
BLANK: list[Line] = [[]]


@dataclasses.dataclass
class Panel:
    """A permission request. `lines` is the full request: it is wrapped and scrolled, never shortened."""

    title: str
    lines: list[str]
    keys: str
    waiting: int = 1


@dataclasses.dataclass
class Picker:
    tab: str = "new"  # new | switch
    field: int = 0  # 0 platform, 1 model, 2 folder
    platforms: list[tuple[str, str | None]] = dataclasses.field(default_factory=list)  # name, why it is unavailable
    platform: int = 0
    models: list[str] = dataclasses.field(default_factory=list)
    model: str = ""
    folder: str = ""
    open: list[str] = dataclasses.field(default_factory=list)  # labels of the open targets
    row: int = 0


class Job(Protocol):
    @property
    def id(self) -> str: ...
    @property
    def depth(self) -> int: ...
    @property
    def role(self) -> str: ...
    @property
    def model(self) -> str: ...
    @property
    def state(self) -> str: ...
    @property
    def description(self) -> str: ...
    @property
    def now(self) -> str: ...
    @property
    def quiet(self) -> float | None: ...
    @property
    def result(self) -> str: ...
    @property
    def new(self) -> bool: ...
    @property
    def needs_you(self) -> object: ...  # truthy; a text says what it needs
    @property
    def conv(self) -> chat.Conv | None: ...


class App(Protocol):
    v: View
    page: int
    panel_scroll: int
    comp_row: int

    @property
    def steps_view(self) -> bool: ...
    @property
    def show_done(self) -> bool: ...
    @property
    def picker(self) -> Picker | None: ...
    def jobs(self) -> Sequence[Job]: ...
    def items(self, job: Any) -> Sequence[chat.Item]: ...
    def note(self, job: Any) -> str: ...
    def meta(self, job: Any) -> Sequence[tuple[str, str]]: ...
    def timing(self, item: chat.Item) -> tuple[str, float | None]: ...
    def panel(self) -> Panel | None: ...
    def panel_drawn(self, at_end: bool) -> None: ...
    def completion(self) -> Sequence[tuple[str, str]]: ...
    def header(self) -> str: ...
    def queued(self) -> str: ...
    def cost(self) -> float | None: ...


def foldable(j: Job) -> bool:
    """Finished and looked at, or idle or stale for long; never one that runs or needs you."""
    return not (j.new or j.needs_you) and (j.state in FINISHED or bool(getattr(j, "old", False)))


def folded(jobs: Sequence[Job], sel: str | None, show_done: bool = False) -> set[str]:
    """Foldable jobs from elsewhere that have nothing visible below them; the selected one stays."""
    out: set[str] = set()
    if show_done:
        return out
    shown: list[int] = []  # depths of visible jobs below the current one
    for j in reversed(jobs):
        parent = False
        while shown and shown[-1] > j.depth:
            shown.pop()
            parent = True
        if foldable(j) and not (j.conv or parent or j.id == sel):
            out.add(j.id)
        else:
            shown.append(j.depth)
    return out


def selected(jobs: Sequence[Job], v: View) -> Job | None:
    """The job the right side shows. Without a selection, the first that needs you or runs, and it stays."""
    if v.sel == DONE:
        return None
    by_id = {j.id: j for j in jobs}
    for i in (v.sel, v.auto):
        if i is not None and i in by_id:
            return by_id[i]
    best = next((j for j in jobs if j.needs_you), None) or next((j for j in jobs if j.state == "running"), None)
    best = best or (jobs[0] if jobs else None)
    v.auto = best.id if best else None
    return best


# ---- small things -----------------------------------------------------------


class _Canvas:
    def __init__(self, h: int, w: int) -> None:
        self.h, self.w = h, w
        self.ops: list[Op] = []

    def raw(self, y: int, x: int, text: str, style: str) -> None:
        """Text of our own that is known to fit: borders and padding."""
        if text:
            self.ops.append((y, x, text, style))

    def put(self, y: int, x: int, segs: Line, end: int, bg: str = "") -> int:
        for text, style in segs:
            text = clip(clean(text), end - x)
            if text:
                self.ops.append((y, x, text, style + bg))
                x += wid(text)
        return x

    def box(self, y: int, x: int, h: int, w: int, style: str, top: Line, bottom: Line, corner: Line | None = None) -> None:
        for k, (yy, ends, title) in enumerate(((y, "┌┐", top), (y + h - 1, "└┘", bottom))):
            self.raw(yy, x, ends[0] + "─" * (w - 2) + ends[1], style)
            end = x + w - 2
            if k == 0 and corner and _width(corner) + 12 < w:
                end -= _width(corner) + 1
                self.put(yy, end + 1, corner, x + w - 2)
            if title:
                self.put(yy, x + 2, [(" ", ""), *title, (" ", "")], end)
        for yy in range(y + 1, y + h - 1):
            self.raw(yy, x, "│", style)
            self.raw(yy, x + w - 1, "│", style)


def _width(segs: Line) -> int:
    return sum(wid(clean(t)) for t, _ in segs)


def _ago(sec: float) -> str:
    s = max(0, int(sec))
    return f"{s}s" if s < 60 else f"{s // 60}m" if s < 3600 else f"{s // 3600}h{s % 3600 // 60:02d}m"


def _secs(job: Job, now: dt.datetime) -> float | None:
    s = getattr(job, "secs", None)
    try:
        v = s(now) if callable(s) else s
    except (AssertionError, KeyError, TypeError):
        return None
    return v if isinstance(v, (int, float)) else None


def _sign(j: Job) -> tuple[str, str, str]:
    """Sign, colour and word of a job's state; the sign always repeats the colour."""
    if j.needs_you:
        return "!", "orange", "needs you"
    if j.state == "failed":
        return "-", "red", "failed"
    if j.state == "stale" or (j.state == "running" and j.quiet is not None):
        return "?", "yel", "stale" if j.state == "stale" else "quiet"
    if j.state == "running":
        return "*", "green", "running"
    if j.state == "done":
        return "+", "comment", "done"
    if j.state == "stopped":
        return "x", "comment", "stopped"
    return "·", "comment", j.state


# ---- header and board -------------------------------------------------------


def _header(c: _Canvas, app: App, jobs: Sequence[Job]) -> None:
    counts = (
        (f"NEEDS YOU {(n := sum(bool(j.needs_you) for j in jobs))}", "orangeb" if n else "comment"),
        (f"running {(n := sum(_sign(j)[0] == '*' for j in jobs))}", "greenb" if n else "comment"),
        (f"quiet {(n := sum(_sign(j)[0] == '?' and not foldable(j) for j in jobs))}", "yel" if n else "comment"),
        (f"new results {(n := sum(j.new and j.state in FINISHED for j in jobs))}", "purpleb" if n else "comment"),
    )
    cost = app.cost()
    end = c.w - 1
    if cost is not None:
        text = f"this window ${cost:.2f}"
        end -= len(text)
        c.raw(0, end, text, "cyan")
        end -= 2
    x = 1
    for text, style in counts:
        if x + len(text) > end:
            break
        c.raw(0, x, text, style)
        x += len(text) + 3


def _tier(model: str) -> str:
    """claude-haiku-4-5 is haiku in a narrow column."""
    m = re.search(r"opus|sonnet|haiku|fable", model)
    return m[0] if m else model


def _job_lines(c: _Canvas, y: int, x: int, width: int, rows: int, j: Job, me: bool, now: dt.datetime) -> None:
    sign, colour, word = _sign(j)
    bg = "_row" if me else ""
    if me:
        for k in range(rows):
            c.raw(y + k, x, " " * width, "base_row")
    end = x + width
    indent = 2 * min(j.depth, 4)
    secs = _secs(j, now)
    tail: Line = []
    step = clean(str(getattr(j, "step", "") or ""))
    progress: tuple[int, int | None] | None = getattr(j, "progress", None)
    if progress and not step:  # a task-engine plan
        step = f"{progress[0]}/{progress[1]} steps" if progress[1] else f"{progress[0]} steps done"
    if step and width >= 60:
        tail.append((f" {clip(step, 16)}", "purple" + bg))
    if width >= 60:
        tail.append((f" {word:>9}", colour + bg))
    if width >= 80:
        tools = getattr(j, "tools", None)
        count = f" {tools:>4} tool{'s' if tools != 1 else ' '}" if isinstance(tools, int) else " " * 11
        tail.append((count, "comment" + bg))
    if j.model:
        tail.append((f"  {clip(_tier(clean(j.model)), 10)}", "cyan" + bg))
    tail.append((f" {_ago(secs) if secs is not None else '':>5}", "comment" + bg))
    tx = end - _width(tail)
    c.put(y, tx, tail, end)
    mark = [("> " if me else "  ", "pinkb" + bg), (" " * indent, bg), (f"{sign} ", ("hi" if colour == "yel" else colour + "b") + bg)]
    left = c.put(y, x, mark, tx)
    title = clean(j.description or j.role)
    if j.role:
        title = f"{clean(j.role)}: {title}" if j.description else title
    new = " NEW" if j.new and j.state in FINISHED else ""
    left = c.put(y, left, [(title, ("bold" if me or j.state not in FINISHED or j.new else "comment") + bg)], tx - len(new))
    c.put(y, left, [(new, "purpleb" + bg)], tx)
    if rows < 2:
        return
    if j.needs_you:
        what: Line = [(f"needs you: {j.needs_you if isinstance(j.needs_you, str) else j.now}", "orange")]
    elif j.state in FINISHED:
        what = [("result: " if j.result else word, "comment"), (j.result, "red" if j.state == "failed" else "")]
    elif j.quiet is not None:
        what = [(f"quiet {_ago(j.quiet)}: ", "yel"), (j.now, "comment")]
    else:
        what = [("now: " if j.now else word, "comment"), (j.now, "")]
    if step and width < 60:
        what = [(f"{step} · ", "purple"), *what]
    c.put(y + 1, x + 4 + indent, [(t.split("\n")[0], s) for t, s in what], end, bg)


def _board(c: _Canvas, app: App, jobs: Sequence[Job], job: Job | None, y: int, x: int, width: int, height: int) -> None:
    v = app.v
    hidden = folded(jobs, job.id if job else v.sel, app.show_done)
    away = [j for j in jobs if (foldable(j) if app.show_done else j.id in hidden)]
    n_done, n_old = len(away), sum(j.state not in FINISHED for j in away)
    rows: list[Job | None] = [j for j in jobs if j.id not in hidden]  # None is the "done N" line
    if n_done:
        rows.append(None)
    c.put(y, x + 1, [("AGENTS", "purpleb")], x + width)
    y, height = y + 1, height - 1
    if not rows:
        c.put(y, x + 2, [("no agents yet", "comment")], x + width)
        c.put(y + 1, x + 2, [("^K starts a conversation", "comment")], x + width)
        return
    sizes = [2 if r else 1 for r in rows]
    at = next((i for i, r in enumerate(rows) if (r.id == job.id if r and job else r is None and v.sel == DONE)), 0)
    if height < 4:  # under a request panel: the selected job only
        r = rows[at]
        if r and height > 0:
            _job_lines(c, y, x, width, height, r, bool(job and r.id == job.id), dt.datetime.now(dt.UTC))
        return
    first = 0
    if sum(sizes) > height:
        while first < at and sum(sizes[first : at + 1]) > height - (first > 0) - (at + 1 < len(rows)):
            first += 1
    yy, stop = y, y + height
    if first:
        c.put(yy, x + 2, [(f"▲ {first} more", "comment")], x + width)
        yy += 1
    now = dt.datetime.now(dt.UTC)
    for i in range(first, len(rows)):
        if yy + sizes[i] > stop - (i + 1 < len(rows)):
            c.put(stop - 1, x + 2, [(f"▼ {len(rows) - i} more", "comment")], x + width)
            break
        r = rows[i]
        if r:
            _job_lines(c, yy, x, width, 2, r, bool(job and r.id == job.id), now)
        else:
            me = v.sel == DONE
            bg = "_row" if me else ""
            if me:
                c.raw(yy, x, " " * width, "base_row")
            label = f"+ done {n_done - n_old}" + (f", idle {n_old}" if n_old else "")
            tail = ("shown · Enter folds" if app.show_done else "Enter shows") if me else ""
            c.put(yy, x, [("> " if me else "  ", "pinkb"), (label, "comment"), (f"  {tail}", "comment")], x + width, bg)
        yy += sizes[i]


# ---- conversation and steps -------------------------------------------------

_KEYS = ("command", "file_path", "pattern", "query", "url", "path", "description")
_FIELD = re.compile(r'"(' + "|".join(_KEYS) + r')"\s*:\s*"((?:[^"\\]|\\.){0,300})')


@lru_cache(maxsize=8192)
def _target(inp: str) -> str:
    """What a tool call acts on. The input may be cut off, so it is not always JSON."""
    try:
        d = json.loads(inp)
        found = {k: d[k] for k in _KEYS if isinstance(d.get(k), str)}
    except (ValueError, AttributeError, TypeError):
        found = {}
        for k, raw in _FIELD.findall(inp[:2000]):
            found.setdefault(k, raw.replace("\\\\", "\\").replace('\\"', '"'))
    return next((str(found[k]).strip().split("\n")[0][:300] for k in _KEYS if k in found), "")


def _kind(name: str) -> str:
    n = name.removeprefix("↳ ").lower()
    if n in ("read", "notebookread", "view"):
        return "read"
    if n in ("edit", "write", "multiedit", "notebookedit", "apply_patch", "patch"):
        return "edit"
    if n in ("bash", "shell", "powershell"):
        return "run"
    if n in ("grep", "glob", "search", "list", "ls"):
        return "search"
    if n in ("agent", "task", "spawn_agent", "spawnagent"):
        return "agent"
    if n in ("webfetch", "websearch", "web_search", "web_fetch"):
        return "web"
    return "use"


def _words(it: chat.Item) -> str:
    """A tool call in plain words."""
    kind, what = _kind(it.name), _target(it.inp)
    if kind in ("read", "edit"):
        what = what if ", " in what else re.split(r"[\\/]", what)[-1]
    verb = {"read": "Read", "edit": "Edit", "run": "Run", "search": "Search for", "agent": "Start a helper:", "web": "Look up"}.get(kind)
    sub = "helper · " if it.name.startswith("↳ ") else ""
    return sub + (f"{verb} {what}".rstrip() if verb else f"Use {it.name.removeprefix('↳ ')} {what}".rstrip())


@lru_cache(maxsize=8192)
def _summary(tools: tuple[tuple[str, str, str], ...], width: int) -> Line:
    """One line for a run of tool calls, each given as (name, input, status)."""
    groups: dict[str, list[tuple[str, str]]] = {}
    for name, inp, _ in tools:
        kind = _kind(name)
        if kind == "run" and re.search(r"\b(pytest|test|tests)\b", _target(inp)):
            kind = "test"
        groups.setdefault(kind, []).append((name, inp))
    parts = []
    for kind, got in groups.items():
        n = len(got)
        s = "s" if n > 1 else ""
        if kind in ("read", "edit"):
            names = [_target(inp) for _, inp in got]  # "" while the input is still streaming
            count = len(set(filter(None, names))) + names.count("")
            one = re.split(r"[\\/]", names[0])[-1] or "a file"
            parts.append(f"{'read' if kind == 'read' else 'edited'} {one if count == 1 else f'{count} files'}")
        elif kind == "test":
            parts.append("ran tests")
        elif kind == "use":
            parts.append("used " + ", ".join(dict.fromkeys(name.removeprefix("↳ ") for name, _ in got[:3])))
        else:
            one_of = {"run": "ran {n} command", "search": "searched {n} time", "agent": "started {n} helper", "web": "looked up {n} page"}
            parts.append(one_of[kind].format(n=n) + s)
    bad = [(sum(status == st for *_, status in tools), word, style) for st, word, style in _STATUS]
    mark, style = next(((_MARK[w], s) for n, w, s in bad if n), ("+", "comment"))
    flags: Line = [(f"  {n} {w}", s) for n, w, s in bad if n]
    head = f"{mark} {len(tools)} step{'s' if len(tools) > 1 else ''}: "
    hint = "   (^E open)"
    room = width - 2 - len(head) - _width(flags) - len(hint)
    body = ", ".join(parts)
    if wid(clean(body)) > room:
        body = clip(clean(body), max(0, room - 1)) + "…"
    return [("  ", ""), (head, style), (body, "comment"), *flags, (hint, "dim")]


_STATUS = (("denied", "denied", "orange"), ("fail", "failed", "red"), ("run", "running", "green"))
_MARK = {"denied": "!", "failed": "-", "running": "*"}


@lru_cache(maxsize=8192)
def _prompt(text: str, width: int, who: str) -> list[Line]:
    body = [ln for raw in text.strip("\n").split("\n") for ln in chat.wrap([(clean(raw), "bold")], width - len(who) - 3)]
    return [[], *([(f"{who} > " if i == 0 else " " * (len(who) + 3), "pinkb"), *ln] for i, ln in enumerate(body)), []]


def _chat_blocks(items: Sequence[chat.Item], width: int, expand: bool, who: str) -> list[list[Line]]:
    """Line lists in order, mostly the cached ones: only what is visible gets copied."""
    out: list[list[Line]] = []
    run: list[chat.Item] = []

    def flush() -> None:
        if run:
            if expand:
                out.extend(i.lines(width, True) for i in run)
            else:
                out.append([_summary(tuple((i.name, i.inp, i.status) for i in run), width)])
            out.append(BLANK)
            run.clear()

    for it in items:
        if it.kind == "tool":
            run.append(it)
        elif it.kind == "text" and (not it.text or it.text.isspace()):
            continue  # a block that has not streamed yet
        else:
            flush()
            out.append(_prompt(it.text, width, who) if it.kind == "user" else it.lines(width, False))
    flush()
    return out


def _step(app: App, it: chat.Item, width: int) -> Line:
    clock, secs = app.timing(it)
    mark, word, style = {"ok": ("+", "done", "comment"), "fail": ("-", "failed", "red"), "denied": ("!", "denied", "orange")}.get(
        it.status, ("*", "running", "green")
    )
    took = "" if secs is None else f" {secs:.1f}s" if secs < 60 else f" {_ago(secs)}"
    tail = f" {word}{took}"
    left: Line = [(f"{clock} " if clock else "", "dim"), (f"{mark} ", style + "b")]
    room = width - _width(left) - len(tail)
    words = clean(_words(it))
    if wid(words) > room:
        words = clip(words, max(0, room - 1)) + "…"
    return [*left, (words + " " * max(0, room - wid(words)), ""), (tail, style)]


def _conversation(c: _Canvas, app: App, job: Job | None, y: int, x: int, width: int, height: int, tabs: bool) -> None:
    v = app.v
    end = x + width
    if not job:
        text = "Enter shows or folds the finished jobs." if v.sel == DONE else "Nothing selected. ^K starts a conversation."
        c.put(y, x, [(text, "comment")], end)
        return
    conv = job.conv
    platform = conv.backend.name if conv else str(getattr(job, "platform", "") or "agent")
    name = platform.upper() + (f" #{conv.n}" if conv and conv.id == f"conv:{conv.n}" else "")
    sign, colour, word = _sign(job)
    secs = _secs(job, dt.datetime.now(dt.UTC))
    head: Line = [(name, "bold")]
    for text, style in ((job.role, "purple"), (job.model, "cyan"), (f"{word} {_ago(secs) if secs is not None else ''}".rstrip(), colour)):
        if text:
            head += [(" · ", "comment"), (text, style)]
    c.put(y, x, head, end)
    y, height = y + 1, height - 1
    note = app.note(job)
    if note:
        c.put(y, x, [(note, "yel")], end)
    else:
        c.raw(y, x, "─" * width, "dark")
    y, height = y + 1, height - 1
    body = height - 1 if tabs else height
    items = app.items(job)
    blocks: list[list[Line]] = []
    tools: list[chat.Item] = []
    if app.steps_view:
        rows = ([(f"{clean(k):<9}", "purple"), (" ", ""), (clean(val), "")] for k, val in app.meta(job))
        meta = [ln for row in rows for ln in chat.wrap(row, width, " " * 10)]
        blocks = [meta, BLANK] if meta else []
        tools = [i for i in items if i.kind == "tool"]
        if not tools:
            blocks.append([[("no tool calls yet", "comment")]])
    else:
        blocks = _chat_blocks(items, width, v.expand, "task" if job.depth else "you")  # a helper's prompt is its parent's
        if not items:
            blocks.append([[("Nothing said yet. Type below and press Enter.", "comment")]])
        if conv and conv.state == "running" and conv.started:
            spin = "|/-\\"[v.tick // 2 % 4]  # the console fonts lack the round ones
            blocks.append([[(f"{spin} working {_ago(time.monotonic() - conv.started)}  (^C stops)", "green")]])
    fixed = sum(map(len, blocks))
    total = fixed + len(tools)
    key = (job.id, app.steps_view, width, v.expand)
    if v.total[0] == key and v.scroll and total > v.total[1]:
        v.scroll, v.fresh = v.scroll + total - v.total[1], v.fresh + total - v.total[1]
    v.total = (key, total)
    v.scroll = max(0, min(v.scroll, total - body))
    v.fresh = v.fresh if v.scroll else 0
    app.page = max(1, body - 1)
    stop = total - v.scroll
    start = max(0, stop - body)
    shown: list[Line] = []
    pos = 0
    for block in blocks:
        if pos + len(block) > start and pos < stop:
            shown += block[max(0, start - pos) : stop - pos]
        pos += len(block)
    shown += [_step(app, it, width) for it in tools[max(0, start - fixed) : max(0, stop - fixed)]]
    for i, ln in enumerate(shown):
        c.put(y + i, x, ln, end)
    if tabs:
        yy = y + body
        chat_on = not app.steps_view
        right: Line = [
            ("[chat]" if chat_on else " chat ", "pinkb" if chat_on else "comment"),
            (" ", ""),
            (" steps " if chat_on else "[steps]", "comment" if chat_on else "pinkb"),
            ("  (^T)", "dim"),
        ]
        rx = end - _width(right)
        c.put(yy, rx, right, end)
        if v.scroll:
            status = f"▼ {v.fresh} new below · End" if v.fresh else f"scrolled {v.scroll} · End"
            c.put(yy, x, [(status, "orange" if v.fresh else "comment")], rx - 1)


# ---- permission panel and picker --------------------------------------------


@lru_cache(maxsize=1024)
def _layout(para: str, width: int) -> tuple[tuple[int, int], ...]:
    """(start, end) of each row of one paragraph. Every character belongs to a row, so a cursor can be placed."""
    rows: list[tuple[int, int]] = []
    start = used = space = 0
    for i, ch in enumerate(para):
        n = 1 if ch == "\t" or " " <= ch <= "~" else wid(clean(ch))
        if used + n > width:
            cut = space if space > start else i
            rows.append((start, cut))
            start, used = cut, wid(clean(para[cut:i].replace("\t", " ")))
            if used + n > width:
                rows.append((start, i))
                start, used = i, 0
        used += n
        if ch in " \t":
            space = i + 1
    rows.append((start, len(para)))
    if used >= width:  # the cursor behind a full row goes to the next one
        rows.append((len(para), len(para)))
    return tuple(rows)


def _row_text(para: str, a: int, b: int) -> str:
    return clean(para[a:b].replace("\t", " "))


def _reveal(line: str) -> str:
    """A permission request hides nothing: what `clean` would drop is named instead."""
    return "".join(
        "    " if ch == "\t" else ch if ch.isprintable() or unicodedata.category(ch) == "Zs" else f"<U+{ord(ch):04X}>" for ch in line
    )


def _panel(c: _Canvas, app: App, p: Panel, y: int, x: int, width: int, height: int, rows: list[str]) -> None:
    body = height - 2
    app.panel_scroll = max(0, min(app.panel_scroll, len(rows) - body))
    top = app.panel_scroll
    title: Line = [(f"(1 of {p.waiting}) " if p.waiting > 1 else "", "orange"), (p.title, "orangeb")]
    more: Line = []
    if len(rows) > body:
        more = [(f"lines {top + 1}-{top + body} of {len(rows)} · PgUp/PgDn", "orangeb")]
    c.box(y, x, height, width, "orange", title, [(p.keys, "bold")], more or None)
    for i, text in enumerate(rows[top : top + body]):
        c.put(y + 1 + i, x + 2, [(text, "")], x + width - 2)
    app.panel_drawn(top + body >= len(rows))


def _panel_rows(p: Panel, width: int) -> list[str]:
    paras = [_reveal(para) for line in p.lines for para in line.split("\n")]
    return [_row_text(para, a, b) for para in paras for a, b in _layout(para, width)]


def _picker(c: _Canvas, app: App, p: Picker, y: int, height: int) -> None:
    w = c.w
    keys = ["↑↓ field", "←→ change", "type to edit"] if p.tab == "new" else ["↑↓ select"]
    entries = ["Esc close", "Enter choose", "Tab new/switch", *keys]
    while len("   ".join(entries)) > w - 8:
        entries.pop()
    hint = "   ".join(entries)
    tabs: Line = [
        ("[new conversation]" if p.tab == "new" else " new conversation ", "pinkb" if p.tab == "new" else "comment"),
        ("  ", ""),
        ("[switch to]" if p.tab == "switch" else " switch to ", "pinkb" if p.tab == "switch" else "comment"),
    ]
    c.box(y, 0, height, w, "purple", tabs, [(hint, "comment")])
    yy, stop, end = y + 1, y + height - 1, w - 2
    if p.tab == "switch":
        if not p.open:
            c.put(yy, 2, [("nothing is open", "comment")], end)
        body = stop - yy
        first = max(0, min(p.row - body // 2, len(p.open) - body))
        for i, label in enumerate(p.open[first : first + body], first):
            me = i == p.row
            if me:
                c.raw(yy, 1, " " * (w - 2), "base_row")
            c.put(yy, 2, [("> " if me else "  ", "pinkb"), (label, "bold" if me else "")], end, "_row" if me else "")
            yy += 1
        return
    room = max(1, stop - yy - 3)
    first = max(0, min(p.platform - room // 2, len(p.platforms) - room))
    for i, (name, why) in enumerate(p.platforms[first : first + room], first):
        me = i == p.platform
        label = "platform" if i == first else ""
        mark = ">" if me and p.field == 0 else " "
        style = "comment" if why else "pinkb" if me else ""
        segs: Line = [(f"{mark} {label:<9}", "purple"), ("● " if me else "○ ", style), (name, style)]
        if why:
            segs.append(("  checking" if why == "checking" else f"  unavailable: {why}", "comment"))
        c.put(yy, 2, segs, end)
        yy += 1
    models: Line = [(f"{'>' if p.field == 1 else ' '} {'model':<9}", "purple"), (p.model or "default", "cyanb")]
    if p.field == 1:
        cx = c.put(yy, 2, models, end)
        app.v.cursor = (yy, min(cx, end))
        others: Line = [("   ", ""), *[(f"{m}  ", "pink" if m == p.model else "comment") for m in p.models]]
        c.put(yy, cx, others, end)
    else:
        c.put(yy, 2, models, end)
    yy += 1
    folder = clean(p.folder)
    while wid(folder) > end - 14:  # keep its end in view
        folder = folder[max(1, (wid(folder) - end + 14) // 2) :]
    cx = c.put(yy, 2, [(f"{'>' if p.field == 2 else ' '} {'folder':<9}", "purple"), (folder, "bold" if p.field == 2 else "")], end)
    if p.field == 2:
        app.v.cursor = (yy, min(cx, end))
    yy += 1
    books: list[str] = getattr(p, "playbooks", [""])
    book = books[getattr(p, "playbook", 0) % len(books)] or "none"
    style = "comment" if len(books) < 2 else "cyanb"
    c.put(yy, 2, [(f"{'>' if p.field == 3 else ' '} {'playbook':<9}", "purple"), (book, style)], end)


def _completion(c: _Canvas, app: App, hits: Sequence[tuple[str, str]], y: int, height: int) -> None:
    at = max(0, min(app.comp_row, len(hits) - 1))
    first = max(0, min(at - height // 2, len(hits) - height))
    for i, (name, about) in enumerate(hits[first : first + height], first):
        me = i == at
        if me:
            c.raw(y + i - first, 0, " " * c.w, "base_row")
        segs: Line = [("> " if me else "  ", "pinkb"), (f"/{name}", "cyanb" if me else "cyan"), (f"  {about}", "comment")]
        c.put(y + i - first, 1, segs, c.w - 1, "_row" if me else "")


# ---- input box and the whole window -----------------------------------------


def _input_rows(buf: str, pos: int, width: int) -> tuple[list[str], int, int]:
    """Visual rows of the typed text and the cursor's (row, column)."""
    out: list[str] = []
    row = col = base = 0
    for para in buf.split("\n"):
        spans = _layout(para, width)
        if base <= pos <= base + len(para):
            at = pos - base
            k = max(i for i, (a, _) in enumerate(spans) if a <= at)
            row, col = len(out) + k, min(width, wid(clean(para[spans[k][0] : at].replace("\t", " "))))
        out += [_row_text(para, a, b) for a, b in spans]
        base += len(para) + 1
    return out, row, col


def _input(c: _Canvas, app: App, y: int, height: int, rows: list[str], row: int, col: int, one: bool) -> None:
    v, w = app.v, c.w
    newline = "Ctrl-Enter new line" if sys.platform == "win32" else "^J new line"
    entries = ["Enter send", newline, "Tab next target", "^N/^P select", "^C stop", "^Q quit"]
    if one:
        entries.insert(0, "^T conversation" if not v.chat else "^T board" if app.steps_view else "^T steps")
    for drop in ("^N/^P select", "Tab next target", "^C stop", newline, "Enter send"):
        if len("   ".join(entries)) <= w - 8:
            break
        entries.remove(drop)
    corner: Line = [(" ^K change ", "pink")]
    c.box(y, 0, height, w, "purple", [("To: ", "purpleb"), (app.header(), "bold")], [("   ".join(entries), "comment")], corner)
    body = height - 2
    first = max(0, min(row - body + 1, len(rows) - body))
    for i, text in enumerate(rows[first : first + body]):
        c.put(y + 1 + i, 2, [(text, "")], w - 1)
    if not v.buf:
        c.put(y + 1, 3, [("type a message", "dim")], w - 2)
    v.cursor = (y + 1 + row - first, min(2 + col, w - 2))


def draw(app: App, h: int, w: int) -> list[Op]:
    v = app.v
    v.cursor = (0, 0)
    if h < 14 or w < 60:
        text = clip(f"terminal too small ({w}x{h}), need 60x14", w)
        return [(0, 0, text, "hi")] if h > 0 and text else []
    c = _Canvas(h, w)
    jobs = app.jobs()
    job = selected(jobs, v)
    _header(c, app, jobs)

    # the input box and the notice line above it
    rows, row, col = _input_rows(v.buf, v.pos, w - 4)
    low, high = (1, 3) if h < 20 else (2, 3) if h < 24 else (2, 6)
    bh = max(low, min(high, len(rows))) + 2
    notice: Line = [(v.msg.replace("\n", " "), "yel")] if v.msg else []
    queued = app.queued()
    if queued:
        notice += [("   " if notice else "", ""), (queued, "cyan")]
    by = h - bh
    mh = by - 1 - bool(notice)  # main rows are 1 .. mh
    if notice:
        c.put(by - 1, 1, notice, w - 1)
    picker = app.picker
    one = w < WIDE
    _input(c, app, by, bh, rows, row, col, one)
    hits = [] if picker else app.completion()
    if hits:  # below the panel and the panes, which keep at least six rows
        n = max(0, min(len(hits), 6, mh - 6))
        mh -= n
        if n:
            _completion(c, app, hits, 1 + mh, n)

    if picker:
        _picker(c, app, picker, 1, mh)
        return c.ops
    lw = 0 if one else min(90, w * 45 // 100) if w >= 140 else max(36, w // 3)
    cx, cw = (1, w - 2) if one else (lw + 2, w - lw - 3)
    p = app.panel()
    ph, prows = 0, []
    if p:
        prows = _panel_rows(p, (w if one else w - lw - 1) - 4)
        ph = min(mh, max(min(mh, 6), min(len(prows) + 2, mh * 2 // 3)))
    conv_h = mh - ph
    if not one:
        _board(c, app, jobs, job, 1, 0, lw, mh)
        for yy in range(1, mh + 1):
            c.raw(yy, lw, "│", "dark")
    elif not v.chat:
        conv_h = 0
        _board(c, app, jobs, job, 1, 0, w, mh - ph)
    if conv_h >= 4:
        _conversation(c, app, job, 1, cx, cw, conv_h, True)
    elif conv_h:
        c.put(1, cx, [("(conversation hidden behind the request)", "comment")], cx + cw)
    if p:
        _panel(c, app, p, 1 + mh - ph, 0 if one else lw + 1, w if one else w - lw - 1, ph, prows)
    return c.ops
