"""The status bar of the hub: context, effort, usage windows, permission mode and background tasks of one session.

Every value is what its CLI reported. "-" = not known; "~" = it may be out of date, or its window size is from our own table.
"""

from __future__ import annotations

import time
from typing import Any

from agent_system.observe import _whub, _winboard, _wpool, top
from agent_system.observe._winlive import Kid, Limit, Live, Task
from agent_system.observe._wintui import BUSY, OF_STATE
from agent_system.observe.chat import Line, clean, clip, wid

OLD = 600  # seconds after which a usage window may have moved on: other sessions use the same account
ASK = 2.0  # seconds between two looks at the output of a running task
# what goes first in a narrow window; ctx, 5h and mode never do
DROPS = ("tokens", "7d reset", "5h reset", "words", "7d", "effort", "tasks")


def _tint(percent: float) -> str:
    return "" if percent < 70 else "b" if percent < 90 else "goldb"


def ours(job: Any) -> bool:
    """An agent from elsewhere that runs under our account."""
    return bool(job and job.row and not job.id.startswith("flow:") and job.row.get("uid") in (None, top._uid()))


def _root(job: Any) -> Any:
    c = job.conv if job else None
    return c.root if isinstance(c, Kid) else c


def _window(name: str, limit: Limit | None, reset: bool) -> Line:
    now = time.time()
    # a new window has begun, and nobody said how much of it is used; one that had not begun can have done so since
    if not limit or (limit.resets <= now if limit.resets else now - limit.at > OLD):
        return [(f"{name} ", "comment"), ("-", "comment")]
    out: Line = [(f"{name} ", "comment"), (f"{'~' if now - limit.at > OLD else ''}{limit.used:.0f}%", _tint(limit.used))]
    if reset and limit.resets:
        far = time.localtime(limit.resets)[:3] != time.localtime(now)[:3]
        out.append((time.strftime(" resets %a %H:%M" if far else " resets %H:%M", time.localtime(limit.resets)), "comment"))
    return out


def line(app: Any, job: Any, width: int, focused: bool = False) -> Line:
    """The bar for a session, not wider than `width` as long as that is possible."""
    root = _root(job)
    conv = (job.conv or app.m.transcript(job)) if job else None
    name = job.conv.backend.name if root else job.platform if ours(job) else app.v.target if not job else ""
    if job and not root and name.startswith("claude"):  # its hook calls it claude-code
        name = "claude"
    be = app.m.backends.get(name)
    limits = getattr(be, "limits", {})
    if hasattr(be, "shown"):
        be.shown = True
    short = "24h" if "24h" in limits and "5h" not in limits else "5h"  # some plans of codex have that one instead
    # without a process of ours the CLI can have moved on without a word
    maybe = "" if root and root.proc else "~"
    used, context = conv.used if conv else 0, app.context(job)

    def build(gone: tuple[str, ...]) -> list[Line]:
        if conv and context:
            percent = 100 * context[0] / context[1]
            ctx: Line = [("ctx ", "comment"), (f"{'' if conv.window else '~'}{percent:.0f}%", _tint(percent))]
            if "tokens" not in gone:
                ctx.append((f" {_winboard._count(context[0])}/{_winboard._count(context[1])}", "comment"))
        else:
            ctx = [("ctx ", "comment"), (f"{_winboard._count(used)} tokens" if used else "-", "" if used else "comment")]
        parts: list[tuple[str, Line]] = [("ctx", ctx)]
        for label in ("effort", "mode"):
            value = clip(clean(getattr(conv, label, "")), 20)
            parts.append((label, [(f"{label} ", "comment"), (maybe + value if value else "-", "" if value else "comment")]))
        parts[2:2] = [(w, _window(n, limits.get(n), f"{w} reset" not in gone)) for w, n in (("5h", short), ("7d", "7d"))]
        bg = "_sel" if focused else ""
        if root is None or root.tasks is None:
            tasks: Line = [("tasks ", "comment"), ("-", "comment")]
        else:
            n = sum(t.state == "running" for t in root.tasks.values())
            tasks = [("tasks ", "comment" + bg), (f"{n}{'' if 'words' in gone else ' running'}", (BUSY if n else "") + bg)]
            if root.tasks:
                tasks.append((" · Enter to view" if focused else " ↓", "comment" + bg))
        parts.append(("tasks", tasks))
        return [segs for what, segs in parts if what not in gone]

    out: Line = []
    for n in range(len(DROPS) + 1):
        out = []
        for segs in build(DROPS[:n]):
            out += [(" │ ", "dark"), *segs] if out else segs
        if _winboard._width(out) <= width:
            break
    return out


class Bar:
    """The keys of the tasks item and of its list, those of the footer of Claude Code: Down goes to it, Enter opens it, Esc and
    Up leave it. `state`: "" (others have the keys) | "item" | "list"."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self.state = ""
        self.root: Live | None = None  # whose tasks
        self.at = ""  # the task that is marked
        self._asked = 0.0

    def line(self, job: Any, width: int) -> Line:
        return line(self.app, job, width, self.state == "item")

    def look(self, job: Any) -> None:
        """Before each frame: a request for permission goes first, and the item is that of the session in the bar."""
        if self.app.panel() or (self.state == "item" and _root(job) is not self.root):
            self.state = ""

    def place(self, k: str) -> Any:
        """What Down could change; None if it cannot lead to the item."""
        app, hub = self.app, self.app.hub
        flow = hub.area in ("input", "gate")
        if k != "DOWN" or self.state or not flow or not self.shown or app.picker or app.team or app.current_ask():
            return None
        job, v = app.selected(), app.v
        if not getattr(_root(job), "tasks", None):
            return None
        return job.id, v.sel, v.buf, v.pos, v.scroll, app.hidx, app.comp_row, hub.scroll, hub.area, hub.gate_row

    shown = False  # the bar had a row in the last frame

    def reached(self, before: Any) -> None:
        """After Down: where it had nothing left to do, the item gets the keys."""
        if before and before == self.place("DOWN"):
            self.state, self.root, self.at = "item", _root(self.app.selected()), ""

    def key(self, k: str) -> bool:
        """False if the key means what it always does; then it also takes the keys away from here."""
        app = self.app
        if not self.state or app.picker or app.team or k in ("REDRAW", "NONE"):
            return False
        if app.current_ask():  # it came after the last frame: the key was not meant for it
            self.state, app.v.msg = "", "a request came up: look at it first"
        elif k == "ENTER":
            if not app.hub.alone:
                app.v.msg = _whub.TOGETHER
            elif self.state == "item":
                self.state, self._asked = "list", 0.0
        elif k == "ESC":
            self.state = "item" if self.state == "list" else ""
        elif k in ("UP", "DOWN"):
            if self.state == "list":
                keys = [t.key for t in self.tasks()]
                at = keys.index(self.at) if self.at in keys else 0
                self.at = keys[max(0, min(len(keys) - 1, at + (1 if k == "DOWN" else -1)))]
            elif k == "UP":
                self.state = ""
        elif k not in ("LEFT", "RIGHT"):  # to the item beside it: there is none
            self.state = ""
            return False
        return True

    def tasks(self) -> list[Task]:
        """What runs first, then the newest."""
        got = (self.root.tasks if self.root else None) or {}
        return sorted(got.values(), key=lambda t: (t.state != "running", -t.began))

    def poll(self) -> None:
        root, now = self.root, time.monotonic()
        if self.state == "list" and root and root.proc and now - self._asked >= ASK:
            self._asked = now
            for t in self.tasks():
                if t.state == "running":
                    root.backend.peek(root, t)

    def draw(self, c: Any, r: tuple[int, int, int, int]) -> None:
        """The list, and below it the end of the output of the marked task."""
        y, x, height, width = r
        root, tasks, end = self.root, self.tasks(), x + width
        if not root or not tasks:
            return
        at = next((i for i, t in enumerate(tasks) if t.key == self.at), 0)
        self.at = tasks[at].key
        head: Line = [("Background tasks", "cyanb"), (f"  {root.backend.name} #{root.n}", "comment")]
        c.put(y, x, head, end)
        hint = "↑/↓ to select · Esc to close"
        if _winboard._width(head) + wid(hint) + 2 <= width:
            c.put(y, end - wid(hint), [(hint, "comment")], end)
        room = min(len(tasks), height - 1, max(1, (height - 2) // 2))
        first = _whub._first(at, len(tasks), room)
        for i, t in enumerate(tasks[first : first + room], first):
            y += 1
            bg = "_sel" if i == at else ""
            if bg:
                c.raw(y, x, " " * width, "base_sel")
            sign, style = _whub.SIGNS.get(t.state, ("○", "comment"))
            secs = _whub._clock((t.ended or time.time()) - t.began) if t.began else "-"
            word, tail = f"  {t.state:<7}", f" {secs:>7}"
            what = " ".join(_whub._masked(t.what).split())
            c.put(y, x, [(f"{sign} ", style + bg), (f"{clean(t.kind):<6} ", "purple" + bg), (what, "bold" + bg)], end - wid(word + tail))
            said = [(word, OF_STATE.get(t.state, "comment") + bg), (tail, "comment" + bg)]
            c.put(y, end - wid(word + tail), said, end)
        y, stop = y + 1, r[0] + height
        if stop - y < 2:
            return
        more = f"  {len(tasks) - room} more tasks above or below" if len(tasks) > room else ""
        c.put(y, x, [("Output", "purpleb"), (more, "comment")], end)
        rows = [ln for ln in _whub._masked(self._output(root, tasks[at])).split("\n") if ln.strip()][-(stop - y - 1) :]
        for i, ln in enumerate(rows or ["No output yet"], y + 1):
            c.put(i, x, [(ln, "" if rows else "comment")], end)

    @staticmethod
    def _output(root: Live, t: Task) -> str:
        kid = root.kids.get(t.key)
        return next((s for i in reversed(kid.items) if (s := _wpool._said(i))), "") if kid else t.out
