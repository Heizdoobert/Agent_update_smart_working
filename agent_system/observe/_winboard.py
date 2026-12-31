"""The one-window dashboard of agent-top: pure functions from the app's data to draw ops. No curses here.

`draw` reads the app and writes back only the scroll bookkeeping (`v.total`, `v.scroll`, `v.fresh`, `panel_scroll`),
the cursor position, the page size and, when nothing is selected, the automatic choice (`v.auto`).
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import json
import re
import shlex
import time
import unicodedata
from collections.abc import Callable, Sequence
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Protocol

from agent_system.observe import _wrole, chat, top
from agent_system.observe._wintui import BAD, BUSY, GOOD, NEEDS, OF_STATE, ROLE
from agent_system.observe._wrole import GROUPS, TIERS
from agent_system.observe.chat import Line, clean, clip, wid

if TYPE_CHECKING:
    from agent_system.observe.top import Op, View

DONE = "done:fold"  # pseudo id of the "done N" line: selectable, Enter toggles `show_done`
FINISHED = ("done", "failed", "stopped")
WIDE = 90  # below this there is one column
ROOM = 12  # cells that must be left on a line before it says more than the title
STALL = 60  # seconds without any activity after which a bar stands still
MAIN = "main conversation"
OLD = "old:"  # pseudo ids of the "N old" lines of the role view: this and the role
BLANK: list[Line] = [[]]


@dataclasses.dataclass
class Panel:
    """A permission request. `lines` is the full request: it is wrapped and scrolled, never shortened."""

    title: str
    lines: list[str]
    keys: str
    waiting: int = 1
    choices: tuple[str, ...] = ()  # one of them is answered with Enter
    row: int = 0

    def options(self) -> list[str]:
        return [f"{'❯' if i == self.row else ' '} {name}" for i, name in enumerate(self.choices)]


@dataclasses.dataclass
class Part:
    """One line of the PROGRESS block. `state`: done | running | quiet | failed | stopped | needs | todo."""

    state: str
    title: str
    role: str = ""
    detail: str = ""
    secs: float | None = None


@dataclasses.dataclass
class Picker:
    tab: str = "new"  # new | switch | tune (model and effort of one target) | add, rename (a Supervisor; `folder` is the text)
    field: int = 0  # 0 platform, 1 model, 2 folder
    platforms: list[tuple[str, str | None]] = dataclasses.field(default_factory=list)  # name, why it is unavailable
    platform: int = 0
    models: list[str] = dataclasses.field(default_factory=list)
    model: str = ""
    folder: str = ""
    open: list[str] = dataclasses.field(default_factory=list)  # labels of the open targets
    row: int = 0
    # of "tune": `models` and `row` are its list, `efforts` is empty where there is no such setting
    who: str = ""
    efforts: list[str] = dataclasses.field(default_factory=list)
    effort: int = 0
    apply: Callable[[int, int], None] = lambda row, effort: None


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
    header_width: int  # columns that `header` may take
    v: View
    page: int
    panel_scroll: int
    comp_row: int
    pane: Any  # `_wpane.Pane`: a CLI inside the window
    pane_job: str  # whose conversation it is in
    pane_hint: str
    focus: bool  # it gets the keys

    @property
    def steps_view(self) -> bool: ...
    @property
    def show_done(self) -> bool: ...
    @property
    def tree(self) -> bool: ...  # the parent/child view instead of the role view
    @property
    def opened(self) -> set[str]: ...  # roles whose old jobs are shown
    @property
    def picker(self) -> Picker | None: ...
    def jobs(self) -> Sequence[Job]: ...
    def everyone(self) -> Sequence[Job]: ...
    def older(self) -> str: ...  # what is said below the list about jobs that are not in it
    def items(self, job: Any) -> Sequence[chat.Item]: ...
    def note(self, job: Any) -> str: ...
    def meta(self, job: Any) -> Sequence[tuple[str, str]]: ...
    def timing(self, item: chat.Item) -> tuple[str, float | None]: ...
    def progress(self, job: Any) -> tuple[str, Sequence[Part]]: ...  # what it is the progress of, its parts
    def panel(self) -> Panel | None: ...
    def panel_drawn(self, first: int, stop: int, total: int, width: int) -> None: ...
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
        if foldable(j) and not (_own(j) or parent or j.id == sel):
            out.add(j.id)
        else:
            shown.append(j.depth)
    return out


def _own(j: Job) -> bool:
    """A conversation started here: it never folds. Its helpers do, like all others."""
    return j.conv is not None and not j.depth


def is_fold(sel: str | None) -> bool:
    return sel is not None and (sel == DONE or sel.startswith(OLD))


@dataclasses.dataclass
class Row:
    """One entry of the board: a job (one or two lines), or a line of its own; without an id it cannot be selected."""

    id: str = ""
    job: Job | None = None
    text: Line = dataclasses.field(default_factory=list)
    first: str = ""  # what stands before its first line, and before its second
    second: str = ""
    title: str | None = None  # instead of the job's own
    where: str = ""  # its session, if that has no line of its own
    spare: bool = False  # left out when the board is full
    opens: str = ""  # the job that a click on it opens, if it is not a job itself


def team(j: Any, short: bool = False) -> str:
    """The role of the team that a job counts for, the only names that are shown; "other" if none fits."""
    name = str(getattr(j, "group", "") or _wrole.group(j.role))
    return _wrole.short(name) if short else name


def rows(app: App, jobs: Sequence[Job], sel: str | None) -> list[Row]:
    return _tree_rows(app, jobs, sel) if app.tree else _role_rows(app, jobs, sel)


def _tree_rows(app: App, jobs: Sequence[Job], sel: str | None) -> list[Row]:
    hidden = folded(jobs, sel, app.show_done)
    out = []
    for j in jobs:
        if j.id not in hidden:
            pad = "  " * min(j.depth, 4)
            title = clean(j.description or team(j))
            title = f"{team(j, True)}: {title}" if j.role and j.description else title
            out.append(Row(j.id, j, first=" " + pad, second="   " + pad, title=title))
    away = [j for j in jobs if (foldable(j) if app.show_done else j.id in hidden)]
    if away:
        old = sum(j.state not in FINISHED for j in away)
        text = f" + done {len(away) - old}" + (f", idle {old}" if old else "")
        tail = ("  shown · Enter folds" if app.show_done else "  Enter shows") if app.v.sel == DONE else ""
        out.append(Row(DONE, text=[(text + tail, "comment")]))
    return out


def _urgency(j: Job) -> int:
    return 0 if j.needs_you else 1 if j.state == "running" else 2 if j.new else 3


def _role_rows(app: App, jobs: Sequence[Job], sel: str | None) -> list[Row]:
    """Role, then session, then its jobs; a sub-agent stands below its parent if that is in the same place.
    If that is too long for the screen, a session with one job has no line of its own, nor has "+ N old"."""
    tight = app.v.tight

    by_id = {j.id: j for j in jobs}

    def main(j: Job) -> Job:
        """Dr. Eggbot, who prepares a job, stands before it and goes with it."""
        return by_id.get(getattr(j, "prepares", ""), j)

    def key(j: Job) -> tuple[int, float, bool]:  # by start, not by activity: a list that moves all the time cannot be read
        return _urgency(main(j)), -getattr(main(j), "began", 0.0), main(j) is j

    parent: dict[str, Job] = {}
    path: list[Job] = []
    by_role: dict[str, list[Job]] = {}
    titles: dict[str, tuple[str, float]] = {}  # session -> (title, start)
    for j in jobs:
        while path and path[-1].depth >= j.depth:
            path.pop()
        if path:
            parent[j.id] = path[-1]
        path.append(j)
        by_role.setdefault(getattr(j, "under", "") or getattr(j, "group", "other"), []).append(j)
        s, began = getattr(j, "session", ""), getattr(j, "began", 0.0)
        titles[s] = getattr(j, "session_title", ""), min(began, titles.get(s, ("", began))[1])
    same = [t for t, _ in titles.values()]
    out: list[Row] = []
    tier = ""
    for role, mine in sorted(by_role.items(), key=lambda kv: (min(2, *map(_urgency, kv[1])), GROUPS.index(kv[0]))):
        counts: Line = []
        for n, word, style in (
            (sum(bool(j.needs_you) for j in mine), "needs you", NEEDS + "b"),
            (sum(j.state == "running" and not j.needs_you for j in mine), "running", BUSY),
            (sum(j.state in ("idle", "stale") and not j.needs_you for j in mine), "idle", "comment"),
            (sum(j.state in FINISHED and not j.needs_you for j in mine), "done", done_colour(mine)),
        ):
            if n and style == NEEDS + "b":
                counts += [("  ", ""), (f" {n} {word} ", NEEDS + "_chip")]
            elif n:
                counts.append((f"  {n} {word}", style))
        if TIERS.get(role, "") != tier:  # what is urgent goes first, so a tier can come twice
            tier = TIERS.get(role, "")
            if tier and not tight:
                out.append(Row(text=[(f"── {tier}", "comment")], spare=True))
        old = [j for j in mine if foldable(main(j)) and not _own(j)]
        shown = [j for j in mine if role in app.opened or j.id == sel or _own(j) or not foldable(main(j))]
        fold = f"+ {len(old)} old"
        if app.v.sel == OLD + role:
            fold += "  shown · Enter folds" if role in app.opened else "  Enter shows"
        if tight and old:
            counts = [c for c in counts if not c[0].endswith("done")] + [("  " + fold, "comment")]
        out.append(Row(OLD + role if tight and old else "", text=[(f" {role.upper()} ", ROLE.get(role, "comment") + "_chip"), *counts]))
        sessions: dict[str, list[Job]] = {}
        for j in sorted(shown, key=key):
            sessions.setdefault(getattr(j, "session", ""), []).append(j)
        # by the start of the session, not of its newest job: it keeps its place when a helper starts
        order = sorted(sessions.items(), key=lambda kv: (min(2, *(_urgency(j) for j in kv[1])), -titles[kv[0]][1]))
        for i, (s, own) in enumerate(order):
            last = i == len(order) - 1 and (tight or not old)
            title, began = titles[s]
            label = title or "chat"
            if same.count(title) > 1:
                label += time.strftime(" · %H:%M", time.localtime(began))
            if tight and len(own) == 1:
                row = _branch_row(own[0], "└─ " if last else "├─ ", "  " if last else "│ ", title)
                row.title, row.where = (label, "") if row.title == MAIN else (row.title, label)
                out.append(row)
                continue
            lead = next((j for j in own if j.id not in parent), own[0])
            out.append(Row(text=[(label, "comment")], first="└─ " if last else "├─ ", opens=lead.id))
            _branch(out, own, parent, "   " if last else "│  ", title)
        if old and not tight:
            out.append(Row(OLD + role, text=[(fold, "comment")], first="└─ "))
    return out


def _branch_row(j: Job, first: str, second: str, title: str) -> Row:
    said = clean(j.description or team(j))
    if getattr(j, "under", ""):  # it stands under the heading of that role
        said = f"{team(j, True)} {said}"
    if said and title.split(" · ")[0] == said:  # its session says it already
        said = MAIN
    return Row(j.id, j, first=first, second=second + "   ", title=said)


def _branch(out: list[Row], own: list[Job], parent: dict[str, Job], start: str, title: str) -> None:
    ids = {j.id for j in own}
    kids: dict[str, list[Job]] = {}
    for j in own:
        up = parent.get(j.id)
        while up and up.id not in ids:  # its parent has another role or is folded
            up = parent.get(up.id)
        kids.setdefault(up.id if up else "", []).append(j)

    todo = [(j, start, i == 0, 0) for i, j in enumerate(reversed(kids.get("", [])))]
    while todo:
        j, before, last, depth = todo.pop()
        after = before + ("   " if last else "│  ")
        out.append(_branch_row(j, before + ("└─ " if last else "├─ "), after[:-1], title))
        below = after if depth < 4 else before
        todo += [(k, below, i == 0, depth + 1) for i, k in enumerate(reversed(kids.get(j.id, [])))]


def selected(jobs: Sequence[Job], v: View) -> Job | None:
    """The job the right side shows. Without a selection, the first that needs you or runs, and it stays."""
    if is_fold(v.sel):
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


# the signs of the hub for those of `_sign`, and for the cells of a gauge
_ROUND = {"!": "◈ ", "*": "◐ ", "+": "✔ ", "-": "✖ ", "·": "○ "}
_CELLS = str.maketrans({"#": "▒", "=": "▒", "-": "░", "[": " ", "]": " "})


class _Canvas:
    round = False  # rounded corners and round signs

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
        corners = ("╭╮", "╰╯") if self.round else ("┌┐", "└┘")
        for k, (yy, ends, title) in enumerate(((y, corners[0], top), (y + h - 1, corners[1], bottom))):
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


def _cut(text: str, width: int) -> str:
    text = clean(text)
    return text if wid(text) <= width else clip(text, width - 1) + "…"


def _arg(args: Sequence[str], name: str) -> str:
    return args[args.index(name) + 1] if name in args[:-1] else ""


def model_of(conv: object) -> str:
    """What the CLI reports, else what was asked for, else "default"."""
    said = str(getattr(conv, "model", "") or "")
    if not said:
        if root := getattr(conv, "root", None):  # a sub-agent: its definition names its model
            with contextlib.suppress(ValueError, KeyError, TypeError):
                said = str(json.loads(_arg(root.extra, "--agents"))[getattr(conv, "role", "")]["model"])
        else:
            said = _arg(getattr(conv, "extra", []), "--model")
    return short_model(said)


def short_model(name: str) -> str:
    """Without "claude-" and the date: the version stays, and a narrow line has room for the folder."""
    return re.sub(r"^claude-|-20\d{6}$", "", clean(name)) or "default"


def setup_of(model: str, effort: str) -> str:
    return f"{'model default' if model == 'default' else model} · effort {clean(effort) or 'default'}"


def tail(path: str, width: int) -> str:
    """A folder cut from the left, so that its last parts stay."""
    path = clean(top._tilde(path)) if path else "default"
    if wid(path) <= width:
        return path
    while path and wid(path) >= width:
        path = path[1:]
    return "…" + path


def _width(segs: Line) -> int:
    return sum(wid(clean(t)) for t, _ in segs)


def _ago(sec: float) -> str:
    s = max(0, int(sec))
    if s >= 360_000:  # six cells are enough for 99 days
        return f"{s // 86400}d{s % 86400 // 3600:02d}h"
    return f"{s}s" if s < 60 else f"{s // 60}m" if s < 3600 else f"{s // 3600}h{s % 3600 // 60:02d}m"


def _secs(job: Job, now: dt.datetime) -> float | None:
    s = getattr(job, "secs", None)
    try:
        v = s(now) if callable(s) else s
    except (AssertionError, KeyError, TypeError):
        return None
    return v if isinstance(v, (int, float)) else None


def done_colour(jobs: Sequence[Job]) -> str:
    """Green says that it all ended well: with one that failed, was stopped or pushed back among them it does not."""
    bad = any(j.state in ("failed", "stopped") or getattr(j, "alert", "") for j in jobs)
    return "comment" if bad else GOOD


def _sign(j: Job) -> tuple[str, str, str]:
    """Sign, colour and word of a job's state; the sign always repeats the colour."""
    if j.needs_you:
        return "!", NEEDS, "needs you"
    if getattr(j, "alert", ""):  # before "done": a pushback is no good end. Not `needs_you`, which offers [Y] Merge
        return "!", BAD, "pushback"
    if j.state == "failed":
        return "-", BAD, "failed"
    if j.state == "stale" or (j.state == "running" and j.quiet is not None):
        return "?", "yel", "stale" if j.state == "stale" else "quiet"
    if j.state == "running":
        return "*", BUSY, "running"
    if j.state == "done":
        return "+", GOOD, "done"
    if j.state == "stopped":
        return "x", "comment", "stopped"
    if getattr(j, "turn", ""):
        return "+", "comment", "your turn"
    return "·", "comment", j.state


# ---- the board -------------------------------------------------------


def _tier(model: str) -> str:
    """claude-haiku-4-5 is haiku in a narrow column."""
    m = re.search(r"opus|sonnet|haiku|fable", model)
    return m[0] if m else model


def frame_of(tick: int) -> int:
    """Four animation frames a second, from ten ticks."""
    return tick * 2 // 5


def moves(j: Job) -> bool:
    """It runs and did something just now (or a tool or helper of it is at work): only then its bar may move."""
    return j.state == "running" and not j.needs_you and j.quiet is None and getattr(j, "idle", 0.0) < STALL


def gauge(j: Job, frame: int, cells: int = 8) -> tuple[str, str, str]:
    """(bar, percent, word) of a job. A percent only from its own finished steps or tasks, and 100% only once it is done;
    without a total the bar slides while the job is active. Every state has its own fill, so none needs its colour."""
    progress: tuple[int, int | None] = getattr(j, "progress", None) or (0, None)
    done, total = progress[0], progress[1] or 0
    known = total > 0 and (done < total or j.state == "done")  # all ticked off but at work, failed or stopped: not 100%
    count = f"{done}/{total}" if total else f"{done} done" if done else ""
    live = moves(j)
    if j.needs_you:
        fill, word = "!", "needs"
    elif j.state == "failed":
        fill, word = "x", "failed"
    elif j.state == "stopped":
        fill, word = " ", "stopped"
    elif j.state == "done":
        fill, word = "-" if known else "#", "done"
    elif j.state == "stale" or j.quiet is not None:
        fill, word = ".", "stale" if j.state == "stale" else "quiet"
    elif j.state == "running":
        fill, word = "-" if live else ".", count if live else "silent"
    elif known:
        fill, word = "-", j.state
    else:
        return "", "", ""
    if known:
        n = cells * min(done, total) // total
        return f"[{'#' * n}{fill * (cells - n)}]", f"{100 * min(done, total) // total}%", word
    if not live:
        return f"[{fill * cells}]", "", word
    span = cells - 2
    at = span - abs(frame % (2 * span) - span)  # there and back
    return f"[{' ' * at}=={' ' * (span - at)}]", "", word


def _count(n: int) -> str:
    return f"{n / 1e6:.3g}M" if n >= 999_500 else f"{n / 1000:.0f}k" if n >= 1000 else str(n)


def _job_lines(c: _Canvas, y: int, x: int, width: int, lines: int, row: Row, me: bool, tick: int) -> None:
    j = row.job
    assert j
    sign, colour, word = _sign(j)
    if sign == "*" and moves(j):
        sign = ("◐◓◑◒" if c.round else "*/|\\")[frame_of(tick) % 4]  # it moves while the agent runs
    bg = "_row" if me else ""
    if me:
        for k in range(lines):
            c.raw(y + k, x, " " * width, "base_row")
    end = x + width
    secs = _secs(j, dt.datetime.now(dt.UTC))
    tail: Line = []
    wide = width >= 60
    bar, percent, state = gauge(j, frame_of(tick), 8 if wide else 4)
    if c.round:
        bar = (bar.replace(" ", "-") if moves(j) else bar).translate(_CELLS)
    tools = getattr(j, "tools", None)
    count = f"{tools} tool{'s' if tools != 1 else ''}" if isinstance(tools, int) else ""
    used = getattr(j, "used", 0)  # tokens in its context at its last answer; 0 = not known
    ctx = f"{_count(used)} ctx" if used else ""
    # every column has one width, so the bars of all rows stand under each other
    tint = colour + bg
    word = f" {clip(state, 7):<7}" if width >= 80 else ""  # the sign says it too
    tail.append((f" {bar:<10} {percent:>4}{word}" if wide else f" {bar:<6} {percent:>4}", tint))
    if width >= 100:
        tail.append((f" {count:>10}", "comment" + bg))
        tail.append((f" {ctx or '-':>8}", "comment" + bg))
    size = 8 if wide else 6
    tail.append((f" {clip(_tier(clean(j.model or '')), size):<{size}}", "model" + bg))
    tail.append((f" {_ago(secs) if secs is not None else '':>6}", "comment" + bg))
    tx = end - _width(tail)
    c.put(y, tx, tail, end)
    sign = _ROUND.get(sign, sign + " ") if c.round else sign + " "
    bright = "hi" if colour == "yel" else colour + "b" if colour else "bold"
    mark = [(">" if me else " ", "pinkb" + bg), (row.first, "dark" + bg), (sign, bright + bg)]
    left = c.put(y, x, mark, tx)
    title = clean(j.description or team(j)) if row.title is None else row.title
    turn = getattr(j, "turn", "")
    new = " NEW" if j.new and (j.state in FINISHED or turn) else ""
    strong = me or j.state not in FINISHED or j.new
    style = ROLE.get(team(j), "" if strong else "comment") + ("b" if strong else "")  # the colour of its role
    left = c.put(
        y,
        left,
        [(_cut(title, tx - len(new) - left), style + bg)],
        tx - len(new),
    )
    left = c.put(y, left, [(new, "purpleb" + bg)], tx)
    if row.where and tx - left >= ROOM:
        left = c.put(y, left, [(f" · {row.where}", "comment" + bg)], tx)
    if j.needs_you:
        what: Line = [(f"needs you: {j.needs_you if isinstance(j.needs_you, str) else j.now}", NEEDS)]
    elif alert := getattr(j, "alert", ""):
        ids = " ".join(filter(None, (getattr(j, "alert_id", ""), getattr(j, "brief", ""))))
        reason = next((ln.strip() for ln in alert.split("\n") if ln.strip() and "PUSHBACK_ALERT" not in ln), "")
        what = [(f"PUSHBACK_ALERT {ids} ", BAD), (reason, BAD)]
    elif j.state in FINISHED:
        what = [("result: " if j.result else word, "comment"), (j.result, BAD if j.state == "failed" else "")]
    elif turn:
        what = [("your turn: ", "comment"), (turn, "")]
    elif j.quiet is not None:
        what = [(f"quiet {_ago(j.quiet)}: ", "yel"), (j.now, "comment")]
    elif j.state == "running" and not moves(j):
        what = [(f"no activity for {_ago(getattr(j, 'idle', 0.0))}: ", "yel"), (j.now, "comment")]
    else:
        what = [("now: " if j.now else word, "comment"), (j.now, "")]
    step = clean(str(getattr(j, "step", "") or ""))
    if step and j.state not in FINISHED:
        what = [(f"step {step} · ", "purple"), *what]
    if lines < 2:
        said = "".join(t for t, _ in what).split("\n")[0].removeprefix("now: ").removeprefix("result: ")
        if said and tx - left >= ROOM:
            tint = NEEDS if j.needs_you else BAD if getattr(j, "alert", "") else "comment"
            c.put(y, left, [(f" · {said}", tint + bg)], tx)
        return
    if ctx and width < 100:
        c.put(y + 1, end - len(ctx), [(ctx, "comment" + bg)], end)
        end -= len(ctx) + 1
    if count and width < 100 and (j.state not in FINISHED or not wide):
        c.put(y + 1, end - len(count), [(count, "comment" + bg)], end)
        end -= len(count) + 1
    c.put(y + 1, x + 1, [(row.second, "dark"), *((t.split("\n")[0], s) for t, s in what)], end, bg)


def _hidden(rows: Sequence[Row]) -> tuple[str, str]:
    """What stands above or below the visible part, the most urgent first."""
    jobs = [r.job for r in rows if r.job]
    needs = sum(bool(j.needs_you) for j in jobs)
    run = sum(j.state == "running" and not j.needs_you for j in jobs)
    rest = len(jobs) - needs - run
    text = ", ".join([f"{n} {word}" for n, word in ((needs, "needs you"), (run, "running")) if n] + ([f"{rest} more"] if rest else []))
    return text or "more", NEEDS + "b" if needs else "comment"


def _board(c: _Canvas, app: App, jobs: Sequence[Job], job: Job | None, y: int, x: int, width: int, height: int) -> None:
    v = app.v
    sel = job.id if job else v.sel
    v.tight = False
    entries = rows(app, jobs, sel)
    if not c.round:
        c.put(y, x + 1, [("AGENTS", "purpleb"), ("  by parent" if app.tree else "  by role", "comment")], x + width)
        y, height = y + 1, height - 1
    if (older := app.older()) and height > 4:
        height -= 1
    else:
        older = ""
    if not entries:
        c.put(y, x + 2, [("nothing runs now" if older else "no agents yet", "comment")], x + width)
        c.put(y + 1, x + 2, [("type below to start a conversation", "comment")], x + width)
        c.put(y + 3, x + 2, [(older, "comment")], x + width)
        return
    if sum(2 if r.job else 1 for r in entries) > height:
        entries = [r for r in entries if not r.spare]
    sizes = [2 if r.job else 1 for r in entries]
    if sum(sizes) > height:
        v.tight = True  # Up and Down go through the same list
        entries = rows(app, jobs, sel)
        sizes = [1] * len(entries)
        spare = height - len(entries)  # who needs it most gets a second line back
        order = [(0 if r.job.needs_you else 1 if r.id == sel else _urgency(r.job) + 1, i) for i, r in enumerate(entries) if r.job]
        for _, i in sorted(order)[: max(0, spare)]:
            sizes[i] = 2
    at = next((i for i, r in enumerate(entries) if r.id and r.id == sel), 0)
    if height < 4 and sum(sizes) > height:  # under a request panel: the selected job only
        if entries[at].job and height > 0:
            _job_lines(c, y, x, width, height, entries[at], job is not None, v.tick)
        return
    first = 0
    if sum(sizes) > height:
        while first < at and sum(sizes[first : at + 1]) > height - (first > 0) - (at + 1 < len(entries)):
            first += 1
    yy, stop = y, y + height
    if first:
        text, style = _hidden(entries[:first])
        c.put(yy, x + 2, [(f"▲ {text}", style)], x + width)
        yy += 1
    for i in range(first, len(entries)):
        r = entries[i]
        if yy + sizes[i] > stop - (i + 1 < len(entries)):
            text, style = _hidden(entries[i:])
            c.put(stop - 1, x + 2, [(f"▼ {text}", style)], x + width)
            break
        me = bool(r.id) and r.id == sel
        v.spots += [(yy + k, x, x + width, r.id or r.opens) for k in range(sizes[i]) if r.id or r.opens]
        if r.job:
            _job_lines(c, yy, x, width, sizes[i], r, me, v.tick)
        else:
            if me:
                c.raw(yy, x, " " * width, "base_row")
            c.put(yy, x, [(">" if me else " ", "pinkb"), (r.first, "dark"), *r.text], x + width, "_row" if me else "")
        yy += sizes[i]
    else:
        stop = yy
    c.put(stop, x + 2, [(older, "comment")], x + width)


# ---- conversation and steps -------------------------------------------------

_KEYS = ("command", "file_path", "pattern", "query", "url", "path", "description")
_FIELD = re.compile(r'"(' + "|".join(_KEYS) + r')"\s*:\s*"((?:[^"\\]|\\.){0,300})')


def plain(value: Any) -> str:
    """A value of a tool's input as text; a command can also be a list of words."""
    if isinstance(value, list) and value and all(isinstance(x, str) for x in value):
        return str(value[2]) if len(value) == 3 and re.fullmatch("-l?c", value[1]) else shlex.join(value)  # bash -lc "…"
    return value if isinstance(value, str) else ""


@lru_cache(maxsize=8192)
def _target(inp: str) -> str:
    """What a tool call acts on. The input may be cut off, so it is not always JSON."""
    try:
        d = json.loads(inp)
        found = {k: text for k in _KEYS if (text := plain(d.get(k)))}
    except (ValueError, AttributeError, TypeError, RecursionError):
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
    if n in ("bash", "shell", "powershell", "mcp__agent-top-box__shell"):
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


def _ran(inp: str, status: str) -> str:
    """What a shell call did, in the words of the board: "ran tests". Only what ended well is known to have run."""
    try:
        command = plain(json.loads(inp)["command"])
    except (ValueError, KeyError, TypeError, RecursionError):  # cut off, or still being written
        command = _target(inp)
    words = _wrole.now("bash", command[:200])
    if status not in ("ok", "run"):
        return words.removeprefix("running ")
    return words if status == "run" else "waited" if words == "waiting" else re.sub("^running", "ran", words)


@lru_cache(maxsize=8192)
def _summary(tools: tuple[tuple[str, str, str], ...], width: int) -> Line:
    """One line for a run of tool calls, each given as (name, input, status)."""
    groups: dict[str, list[tuple[str, str, str]]] = {}
    for name, inp, status in tools:
        kind = _kind(name)
        if kind == "run" and _ran(inp, "ok").startswith("ran tests"):
            kind = "test"
        groups.setdefault(kind, []).append((name, inp, status))
    parts = []
    for kind, got in groups.items():
        n = len(got)
        s = "s" if n > 1 else ""
        if kind in ("read", "edit"):
            names = [_target(inp) for _, inp, _ in got]  # "" while the input is still streaming
            count = len(set(filter(None, names))) + names.count("")
            one = re.split(r"[\\/]", names[0])[-1] or "a file"
            parts.append(f"{'read' if kind == 'read' else 'edited'} {one if count == 1 else f'{count} files'}")
        elif kind == "test":
            parts.append(_ran(*got[0][1:]) if n == 1 else "ran tests")
        elif kind == "run" and n == 1:
            parts.append(_ran(*got[0][1:]))
        elif kind == "use":
            parts.append("used " + ", ".join(dict.fromkeys(name.removeprefix("↳ ") for name, *_ in got[:3])))
        else:
            one_of = {"run": "ran {n} command", "search": "searched {n} time", "agent": "started {n} helper", "web": "looked up {n} page"}
            parts.append(one_of[kind].format(n=n) + s)
    bad = [(sum(status == st for *_, status in tools), word, style) for st, word, style in _STATUS]
    mark, style = next(((_MARK[w], s) for n, w, s in bad if n), ("+", GOOD))
    flags: Line = [seg for n, w, s in bad if n for seg in (("  ", ""), (f" {n} {w} ", BAD + "_chip" if s == BAD else s))]
    head = f"{mark} {len(tools)} step{'s' if len(tools) > 1 else ''}: "
    hint = "   (Ctrl+O opens)"
    room = width - 2 - len(head) - _width(flags) - len(hint)
    body = ", ".join(parts)
    if wid(clean(body)) > room:
        body = clip(clean(body), max(0, room - 1)) + "…"
    return [("  ", ""), (head, style), (body, "comment"), *flags, (hint, "dim")]


_STATUS = (("denied", "denied", "orange"), ("fail", "failed", BAD), ("run", "running", BUSY))
_MARK = {"denied": "!", "failed": "-", "running": "*"}


@lru_cache(maxsize=8192)
def _prompt(text: str, width: int, who: str) -> list[Line]:
    body = [ln for raw in text.strip("\n").split("\n") for ln in chat.wrap([(clean(raw), "bold")], width - len(who) - 3)]
    rows: list[Line] = [[(f"{who} > " if i == 0 else " " * (len(who) + 3), ""), *ln] for i, ln in enumerate(body)]
    return [[], *([*((t, "bold_row") for t, _ in ln), (" " * (width - _width(ln)), "base_row")] for ln in rows), []]


def _chat_blocks(items: Sequence[chat.Item], width: int, expand: bool, who: str, role: str = "") -> list[list[Line]]:
    """Line lists in order, mostly the cached ones: only what is visible gets copied.

    With a `role`, what was said at a known time has `[HH:MM] sender ➔ receiver:` above it."""
    out: list[list[Line]] = []
    run: list[chat.Item] = []
    said = ""  # the last of those headers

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
            block = _prompt(it.text, width, who) if it.kind == "user" else it.lines(width, False)
            if role and it.kind in ("user", "text") and (at := it.__dict__.get("at")):
                asks = "lead" if who == "task" else who
                sender, to = (asks, role) if it.kind == "user" else (role, asks)
                head = f"[{time.strftime('%H:%M', time.localtime(at))}] {sender} ➔ {to}:"
                if head != said:
                    said, cut = head, int(it.kind == "user")  # below the empty row of a prompt
                    block = [*block[:cut], [(head, "cyanb")], *block[cut:]]
            out.append(block)
    flush()
    return out


def _step(app: App, it: chat.Item, width: int) -> Line:
    clock, secs = app.timing(it)
    mark, word, style = {"ok": ("+", "done", GOOD), "fail": ("-", "failed", BAD), "denied": ("!", "denied", "orange")}.get(
        it.status, ("*", "running", BUSY)
    )
    took = "" if secs is None else f" {secs:.1f}s" if secs < 60 else f" {_ago(secs)}"
    tail = f" {word}{took}"
    left: Line = [(f"{clock} " if clock else "", "dim"), (f"{mark} ", style + "b")]
    room = width - _width(left) - len(tail)
    words = clean(_words(it))
    if wid(words) > room:
        words = clip(words, max(0, room - 1)) + "…"
    return [*left, (words + " " * max(0, room - wid(words)), ""), (tail, style)]


_MARKS = {
    "done": ("+", GOOD),
    "quiet": ("?", "yel"),
    "running": ("*", BUSY + "b"),
    "failed": ("-", BAD + "b"),
    "needs": ("!", NEEDS + "b"),
    "stopped": ("x", "comment"),
}


def _progress(c: _Canvas, app: App, job: Job, y: int, x: int, width: int, height: int) -> int:
    """The parts of the selected job, above its conversation; in a low window only the first line. The rows used."""
    name, parts = app.progress(job)
    if not parts:
        return 0
    end = x + width
    now = next((i for i, p in enumerate(parts) if p.state in ("needs", "quiet", "running", "failed")), None)
    head: Line = [("PROGRESS", "purpleb"), (f"  {clean(name)}", "bold")]
    bar = " ".join(filter(None, gauge(job, frame_of(app.v.tick)))) if getattr(job, "progress", None) else ""
    step = clean(str(getattr(job, "step", "") or ""))
    if bar:
        tint = _sign(job)[1]
        tint = tint if tint in (BUSY, GOOD, BAD, NEEDS) else "purple"  # quiet, stale, stopped: the colour of a bar
        head.append((f"  {bar}{f' · step {step}' if step and job.state == 'running' else ''}", tint))
    else:
        counts = ((s, sum(p.state == s for p in parts)) for s in _MARKS)
        said = [(f"{n} {'needs you' if s == 'needs' else s}", OF_STATE.get(s, "comment")) for s, n in counts if n]
        head += [("  " + text, style) for text, style in said]
    if height < 24:
        if now is not None and parts[now].title not in step:
            head.append((f"  {parts[now].title}", "comment"))
        c.put(y, x, head, end)
        return 1
    c.put(y, x, head, end)
    room = 7 if len(parts) <= 7 else 6
    at = now if now is not None else sum(p.state == "done" for p in parts)
    first = max(0, min(at - 2, len(parts) - room))
    tw = min(max(wid(clean(p.title)) for p in parts), width // 2 if any(p.detail for p in parts) else width)
    rw = min(max(wid(clean(p.role)) for p in parts), 11)
    for p in parts[first : first + room]:
        y += 1
        sign, style = _MARKS.get(p.state, (".", "comment"))
        ago = f" {_ago(p.secs):>5}" if p.secs is not None else ""
        title, role = clip(clean(p.title), tw), clip(clean(p.role), rw)
        line: Line = [(f" {sign} ", style), (title + " " * (tw - wid(title)), "bold" if p.state in ("running", "needs") else "comment")]
        if rw:
            line.append(("  " + role + " " * (rw - wid(role)), ROLE.get(clean(p.role), "comment")))
        line.append((f"  {p.detail}", BAD if p.state == "failed" else ""))
        c.put(y, x, line, end - len(ago))
        c.put(y, end - len(ago), [(ago, "comment")], end)
    if len(parts) > room:
        y += 1
        c.put(y, x, [(f"   + {len(parts) - room} more", "comment")], end)
    c.raw(y + 1, x, "─" * width, "dark")
    return min(len(parts), 7) + 2


def _conversation(
    c: _Canvas, app: App, job: Job | None, y: int, x: int, width: int, height: int, role: str = "", extra: Sequence[Line] = ()
) -> None:
    """The screen of one session: a line that names it, what was said, and at the end what is said now.

    With a `role` it is its chat in the hub: the lines `extra` stand at the end, and Esc is not for the session."""
    v = app.v
    end = x + width
    if not job:
        c.put(y, x, [("This agent is no longer listed. ← goes back to Flow.", "comment")], end)
        return
    conv = job.conv
    platform = conv.backend.name if conv else str(getattr(job, "platform", "") or "agent")
    name = platform.upper() + (f" #{conv.n}" if conv and conv.id == f"conv:{conv.n}" else "")
    sign, colour, word = _sign(job)
    secs = _secs(job, dt.datetime.now(dt.UTC))
    head: Line = [(" · ", "comment"), (name, "bold")]
    chips = (f" {team(job)} ", ROLE.get(team(job), "comment") + "_chip"), (f" {word} ", (colour.replace("yel", "") or "comment") + "_chip")
    for text, style in (chips[0], (job.model, "model"), chips[1], (_ago(secs) if secs is not None else "", "")):
        if text:
            head += [(" ", ""), (text, style)]  # a label sets itself apart: no dot, the row is short
    others = sum(bool(j.needs_you) and j.id != job.id for j in app.everyone())
    right: Line = [(f"  {others} other{'s need' if others > 1 else ' needs'} you", NEEDS + "b")] if others else []
    c.put(y, end - _width(right), right, end)
    title = clean(job.description or team(job)).split("\n")[0]
    room = width - _width(right)
    c.put(y, x, [(_cut(title, max(12, room - _width(head))), "cyanb"), *head], x + room)
    y, height = y + 1, height - 1
    note = app.note(job)
    if note:
        c.put(y, x, [(note, "yel")], end)
    else:
        c.raw(y, x, "─" * width, "dark")
    y, height = y + 1, height - 1
    used = _progress(c, app, job, y, x, width, height) if height >= 8 and app.v.todos else 0
    y, height = y + used, height - used
    body = height - 1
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
        who = "task" if job.depth else "you"  # a helper's prompt is its parent's
        blocks = _chat_blocks(items, width, v.expand, who, role)
        if not items:
            blocks.append([[("Nothing said yet." + ("" if role else " Type below and press Enter."), "comment")]])
        if extra:
            blocks.append(list(extra))
        if conv and conv.busy and conv.started:
            spin = "|/-\\"[frame_of(v.tick) % 4]  # the console fonts lack the round ones
            esc = "" if role else "  (Esc interrupts)"
            blocks.append([[(f"{spin} working {_ago(time.monotonic() - conv.started)}{esc}", BUSY)]])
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
    yy = y + body
    chat_on = not app.steps_view
    right = [
        ("[chat]" if chat_on else " chat ", "pinkb" if chat_on else "comment"),
        (" ", ""),
        (" steps " if chat_on else "[steps]", "comment" if chat_on else "pinkb"),
        ("  (/steps)", "dim"),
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


def _visible(line: str) -> str:
    """A request is shown as it will run: what `chat.clean` would swallow whole (escape sequences) stays readable."""
    return line.removesuffix("\r").replace("\x1b", "␛").replace("\r", "␍")


# default-ignorable or blank, yet "printable" for Python: variation selectors, fillers, the empty Braille pattern
_UNSEEN = re.compile(r"[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0f\uffa0\U000e0100-\U000e01ef]")


def _reveal(line: str) -> str:
    """A permission request hides nothing: what `clean` would drop is named instead."""
    return "".join(
        "    " if ch == "\t"
        else ch if (ch.isprintable() or unicodedata.category(ch) == "Zs") and not _UNSEEN.match(ch) else f"<U+{ord(ch):04X}>"
        for ch in line
    )


def _panel(c: _Canvas, app: App, p: Panel, y: int, x: int, width: int, height: int, rows: list[str]) -> None:
    body = height - 2
    app.panel_scroll = max(0, min(app.panel_scroll, len(rows) - body))
    top = app.panel_scroll
    title: Line = [(f"(1 of {p.waiting}) " if p.waiting > 1 else "", NEEDS), (p.title, NEEDS + "b")]
    more: Line = []
    if len(rows) > body:
        more = [(f"lines {top + 1}-{top + body} of {len(rows)} · PgUp/PgDn", NEEDS + "b")]
    c.box(y, x, height, width, NEEDS, title, [("   ".join([*p.options(), p.keys]), "bold")], more or None)
    for i, text in enumerate(rows[top : top + body]):
        c.put(y + 1 + i, x + 2, [(text, "")], x + width - 2)
    app.panel_drawn(top, min(len(rows), top + body), len(rows), width)


def _panel_rows(p: Panel, width: int) -> list[str]:
    paras = [_reveal(para) for line in p.lines for para in line.split("\n")]
    return [_row_text(para, a, b) for para in paras for a, b in _layout(para, width)]


def _picker(c: _Canvas, app: App, p: Picker, y: int, height: int) -> None:
    w = c.w
    if p.tab == "tune":
        hint = "   ".join(["Esc close", "Enter apply", "↑↓ model", *(["←→ effort"] if p.efforts else [])])
        c.box(y, 0, height, w, "purple", [(_cut(f"model of {p.who}", w - 8), "pinkb")], [(hint, "comment")])
        body = height - 3  # the last line is for the effort, or says that there is none
        first = max(0, min(p.row - body // 2, len(p.models) - body))
        for i, name in enumerate(p.models[first : first + body], first):
            arrow = ("> " if i == p.row else "  ", "pinkb")
            c.put(y + 1 + i - first, 2, [arrow, (clean(name), "cyanb" if i == p.row else "")], w - 2)
        if p.efforts:
            c.put(y + height - 2, 2, [("effort   ", "purple"), (f"< {p.efforts[p.effort]} >", "cyanb")], w - 2)
        else:
            c.put(y + height - 2, 2, [("effort   ", "purple"), ("this platform has none: model only", "comment")], w - 2)
        return
    if p.tab in ("add", "rename"):
        adds = p.tab == "add"
        hint = f"Esc close   Enter {'add' if adds else 'rename'}" + ("   Tab completes" if adds else "")
        c.box(y, 0, height, w, "purple", [("add a Supervisor" if adds else "rename the Supervisor", "pinkb")], [(hint, "comment")])
        text = clean(p.folder)
        while wid(text) > w - 16:  # keep its end in view
            text = text[max(1, (wid(text) - w + 16) // 2) :]
        cx = c.put(y + 1, 2, [(f"> {'folder' if adds else 'name':<9}", "purple"), (text, "bold")], w - 2)
        app.v.cursor = (y + 1, min(cx, w - 2))
        about = "its briefs go to the Chief of Staff of this folder. Another folder: Ctrl+U, then type it"
        for i, (a, b) in enumerate(_layout(about if adds else "at most 24 columns are shown", w - 6)[: max(0, height - 3)]):
            c.put(y + 2 + i, 4, [((about if adds else "at most 24 columns are shown")[a:b], "comment")], w - 2)
        return
    keys = ["↑↓ field", "←→ change", "type to edit", "↑ to the tabs"] if p.tab == "new" else ["↑↓ select", "↑ to the tabs"]
    entries = ["Esc close", "Enter choose", *keys, "/team: the roles"]
    while len("   ".join(entries)) > w - 8:
        entries.pop()
    hint = "   ".join(entries)
    tabs: Line = [
        ("▶ " if p.field < 0 else "", "pinkb"),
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
            me = i == p.row and p.field >= 0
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
    book += "  (its models and roles: /team)" if book == "team" else ""
    style = "comment" if len(books) < 2 else "cyanb"
    c.put(yy, 2, [(f"{'>' if p.field == 3 else ' '} {'playbook':<9}", "purple"), (book, style)], end)


def _completion(c: _Canvas, app: App, hits: Sequence[tuple[str, str]], y: int, height: int) -> None:
    at = max(0, min(app.comp_row, len(hits) - 1))
    first = max(0, min(at - height // 2, len(hits) - height))
    for i, (name, about) in enumerate(hits[first : first + height], first):
        me = i == at
        if me:
            c.raw(y + i - first, 0, " " * c.w, "base_row")
        segs: Line = [
            ("> " if me else "  ", "pinkb"),
            (name if name.startswith("@") or name.endswith("/") else f"/{name}", "cyanb" if me else "cyan"),
            (f"  {about}", "comment"),
        ]
        c.put(y + i - first, 1, segs, c.w - 1, "_row" if me else "")


# ---- text and the CLI in the window -----------------------------------------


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


def columns(w: int, low: bool = False) -> tuple[int, int, int]:
    """(first column of the middle panel, its width, width of the right one) in the hub.
    BINDING does not fit beside the rest in a low window."""
    if w < WIDE:
        return 0, w, 0
    left = max(26, w * 20 // 100)  # 20% and 22%, but never less than their rows need
    right = max(28, w * 22 // 100) if w >= 120 and not low else 0
    return left + 1, w - left - 1 - (right + 1 if right else 0), right


BAR = 20  # rows of a window from which on the status bar has one


def pane_box(h: int, w: int) -> tuple[int, int, int, int]:
    """Where a CLI with the keys is drawn: row, column, rows, columns; all but the line that names it and the status bars."""
    return 1, 0, max(2, h - 2 - int(h >= BAR)), max(2, w)


def _window(c: _Canvas, app: App, y: int, x: int, width: int, height: int) -> None:
    """The screen of the CLI in the pane; the lower part of it if there is less room."""
    pane, screen = app.pane, app.pane.screen
    keys = "it has the keys" if app.focus else "/open goes back to it, /stop ends it"
    name = app.pane_hint.split(" ")[0]
    c.put(y, x, [(name.upper(), "bold"), (" · open here · ", "comment"), (keys, "greenb" if app.focus else "yel")], x + width)
    y, height = y + 1, height - 1
    first = max(0, min(screen.last() + 1, screen.rows) - height)
    pane.at = (y - first, x)
    for i in range(min(height, screen.rows - first)):
        at = x
        for text, style in screen.runs(first + i):
            text = clip(text, x + width - at)  # only printable characters get into a cell: see _wpane
            c.raw(y + i, at, text, style)
            at += wid(text)
    if app.focus:
        row = y + screen.y - first
        app.v.caret = 25 in screen.modes and y <= row < y + height and screen.x < width
        app.v.cursor = (row, x + screen.x) if app.v.caret else (0, 0)
