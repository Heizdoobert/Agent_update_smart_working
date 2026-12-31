"""agent-top, all in one window: the data and the keys behind `_winboard`.

Own conversations are `_winlive.Live` with their sub-agents; agents started elsewhere come from their events and, while one
is selected, from its transcript. A permission is only ever allowed by a lone Enter on "Allow once", chosen with an arrow, on a
request whose whole input was shown.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import datetime as dt
import functools
import importlib
import json
import os
import re
import sys
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Mapping
from typing import Any, cast

from agent_system.observe import (
    _wbar,
    _wegg,
    _wfiles,
    _whub,
    _winboard,
    _wmap,
    _wpool,
    _wrole,
    _wsuper,
    _wsupers,
    _wteam,
    _wtele,
    _wusage,
    chat,
    redact,
    roster,
    top,
)
from agent_system.observe._winlive import EXIT_SECS, WHERE, Ask, Driver, Kid, Live

Live.preparer = _wegg.Prep

# one line per backend: (module, class)
DRIVERS = (("_wclaude", "Claude"), ("_wcodex", "Codex"), ("_wopencode", "OpenCode"))
MODELS = {"claude": ["opus", "sonnet", "haiku"]}  # for drivers without models()
IN_TERMINAL = "it runs in another terminal: type /bg there, then you can write to it here"
JUST_NOW = 60  # an unended session that reported something so recently may still be starting, or run without being registered
FRESH = 600  # a result of a helper that nobody opened is folded away after this many seconds; a failed one stays
TOGETHER = 10  # parallel calls of one message start within so many seconds (at most 5.4 in 362 recorded ones)
THINKING, LONG = 10, 60  # seconds after its last tool until an agent "thinks"; a call open for longer shows its age
OLD = 3600  # an idle or stale agent without activity for this long is folded away
QUIET, QUIET_COMMAND = 300, 900  # seconds without activity; a command may be silent for longer
MIN_SHOWN = 0.5  # a request is this long on the screen before Enter counts
TRANSCRIPTS = 8
HELD = 1.0  # an Enter so soon after another one may be a held key: the first repeat comes after up to 0.7 s
PANEL_STEP = 4
PTY = sys.platform != "win32"  # there is none in the stdlib of Windows
NEEDS_YOU = "it waits for your answer: /open shows the question"
AWAY = "open in another terminal: type there, or end it there first"
LAST_WORDS = 12  # rows kept of the screen of a CLI that ended by itself
AGAIN = 2.0  # seconds in which a second Ctrl+C, Ctrl+D or Esc does what the first one announced
KEY_NAMES = {
    "\x01": "BOL",
    "\x03": "CANCEL",
    "\x04": "EOF",
    "\x05": "EOL",
    "\x0b": "KILL",
    "\x0c": "REDRAW",
    "\x0e": "DOWN",
    "\x0f": "EXPAND",
    "\x10": "UP",
    "\x12": "RENAME",
    "\x14": "TODOS",
    "\x15": "CLEAR",
    "\x17": "WORD",
    "\x18": "CLOSE",
    "\x19": "YANK",
    "\t": "TAB",
    "\r": "ENTER",
    "\n": "NEWLINE",
    "\x7f": "BACKSPACE",
    "\b": "BACKSPACE",
    "\x1b": "ESC",
}  # what they mean in Claude Code; every other control character does nothing. Ctrl+J, and Ctrl+Enter on Windows, is "\n"
_SHELL = ("bash", "shell", "powershell", "command", "exec_command", "mcp__agent-top-box__shell")
_SID = re.compile(r"S-1-[\d-]+")
_SESSION = re.compile(r"[0-9A-Za-z][0-9A-Za-z-]{35}")
_TELLING = ("command", "file_path", "pattern", "path", "url", "query", "description")
_FIELD = re.compile(r'"(\w+)"\s*:\s*"((?:[^"\\]|\\.)*)')
_SLASH = re.compile(r"/([\w:.-]+)(?:\s|\Z)")
# "@builder#1 text" at the start of a message is for that role; `_wrole` has the other names of the roles
_AT = re.compile(r"@([\w.-]+)(?:#(\d+))?(?=\s|\Z)")
_AT_SHORT = {"qa": "reviewer", "lead": "engineering-lead", "cos": "chief-of-staff", "research": "researcher"}
_WORDS = {"new": "idle", "queued": "idle", "permission": "done", "partial": "failed", "skipped": "stopped"}
# prompts nobody typed; the last one is <task-notification after the hook masked "sk-notification" as a key
_MACHINE = ("<agent-message", "<cross-session-message", "<system-reminder", "<task-notification", "<ta[REDACTED]")
_UNREAD = chat.Item("note", "no transcript of this agent can be read: only its events are known")


def drivers() -> dict[str, Driver]:
    out = []
    for module, cls in DRIVERS:
        try:
            out.append(getattr(importlib.import_module(f"agent_system.observe.{module}"), cls)())
        except ImportError:
            pass  # that platform is not offered
    return {d.name: d for d in out}


@functools.lru_cache(maxsize=256)
def account(uid: str) -> str:
    """The name shown for a uid; a Windows SID is never drawn."""
    if not uid.startswith("S-"):
        if sys.platform != "win32" and uid.isdecimal():
            import pwd

            try:
                return pwd.getpwuid(int(uid)).pw_name
            except (KeyError, OverflowError):
                pass  # an account that is gone, or of another host
        return uid
    name = uid
    if sys.platform == "win32":
        from agent_system.observe import _win

        name = _win.name_of_sid(uid)
    return name if name != uid else f"user-{uid.rsplit('-', 1)[-1]}"


def _unescape(text: str) -> str:
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m[1], m[1]), text)


def _detail(inp: str) -> str:
    try:
        d = json.loads(inp)
    except (ValueError, RecursionError):  # events carry only the start of a long input
        cut = dict(_FIELD.findall(inp)) if inp.lstrip().startswith("{") else {}
        return next((_unescape(cut[k])[:200] for k in _TELLING if k in cut), "") if cut else inp[:200]
    if isinstance(d, dict):
        for k in _TELLING:
            if isinstance(d.get(k), str):
                return str(d[k])[:200]
    return ""


def _own_words(tool: str, inp: str) -> str:
    """How an agent described its shell command, "" if it did not or if that part was cut off."""
    if tool.removeprefix("↳ ").lower() not in _SHELL:
        return ""
    try:
        d = json.loads(inp)
    except (ValueError, RecursionError):
        d = {k: _unescape(v) for k, v in _FIELD.findall(inp)}
    said = d.get("description") if isinstance(d, dict) else None
    return said.strip()[:100] if isinstance(said, str) else ""


def _in_words(tool: str, head: str, inp: str) -> str:
    return chat.clean(_wrole.now(tool, head, _own_words(tool, inp)))


def _aged(text: str, secs: float) -> str:
    return f"{text} {_winboard._ago(secs)}" if secs > LONG else text


@functools.lru_cache(maxsize=256)
def _first_line(text: str) -> str:
    return redact.mask_text(chat.clean(next((ln for ln in text[:2000].split("\n") if ln.strip()), "").strip()))[:200]


def _tally(todos: chat.Todos | None) -> tuple[int, int] | None:
    """(finished, all) of an agent's own task list."""
    return (sum(s == "completed" for s, _ in todos.values()), len(todos)) if todos else None


@functools.lru_cache(maxsize=4096)
def _epoch(ts: str | None) -> float:
    t = top._ts(ts)
    return t.timestamp() if t else 0.0


def _lead(desc: str, helpers: bool) -> str:
    """The role of a main conversation: never guessed from its tool calls."""
    if helpers:
        return "lead"
    word = _wrole.role("main", desc)
    return "chat" if word == "helper" else word


def _team(role: str, sub: bool) -> str:
    """The heading of a role. A sub-agent that none fits counts as a builder, running or finished."""
    name = _wrole.group(role)
    return _wrole.TEAM["builder"][0] if sub and name == "other" else name


@dataclasses.dataclass
class Job(top.Job):
    """One line of the board. `state`: running | done | failed | stopped | idle | stale."""

    depth: int = 0
    role: str = ""
    model: str = ""
    description: str = ""
    now: str = ""
    quiet: float | None = None  # set only when it is unusually silent
    idle: float = 0.0  # seconds since its last sign of life; 0 while a tool or a helper of it is at work
    result: str = ""
    new: bool = False  # finished and not looked at yet
    needs_you: str = ""
    alert: str = ""  # its PUSHBACK_ALERT, masked; with it `alert_id` and `brief`, as `_wpool.Run` has them
    alert_id: str = ""
    brief: str = ""
    used: int = 0  # tokens in its context; 0 = not known
    turn: str = ""  # a session from elsewhere whose turn ended: what it said last
    old: bool = False  # idle or stale for long
    platform: str = ""
    tools: int = 0
    step: str = ""  # of a playbook
    token: object = None  # changes each time it finishes
    progress: tuple[int, int | None] | None = None  # finished, all: the steps of a plan or playbook, or the agent's own tasks
    unit: str = "steps"  # "" for its own tasks
    group: str = "other"  # heading in the role view
    prepares: str = ""  # the job that this one, of Dr. Eggbot, is the first step of
    under: str = ""  # and the heading of that one
    session: str = ""  # jobs with the same one belong together
    session_title: str = ""
    active: float = 0.0  # when it last did something
    began: float = 0.0


@dataclasses.dataclass
class Picker(_winboard.Picker):
    playbooks: list[str] = dataclasses.field(default_factory=lambda: [""])  # "" = none
    playbook: int = 0  # field 3


@dataclasses.dataclass
class _Node:
    job: Job
    started: float
    active: float
    said: str = ""  # state by its own events, before its sub-agents count
    kids: list[_Node] = dataclasses.field(default_factory=list)


def _waits_for(wait: dict[str, Any]) -> str:
    """What a session elsewhere waits for: the word of its CLI, in plain words where it is known."""
    what = {"permission prompt": "a permission prompt", "input needed": "an answer", "dialog open": "an open dialog"}.get(wait["for"])
    return (what or wait["for"] or "it waits for you") + (", in its own terminal" if wait["kind"] == "interactive" else "")


def _rank(j: Job) -> int:
    if j.needs_you:
        return 0
    if j.state == "running":
        return 2 if j.quiet is None else 1
    if (j.state == "failed" or j.turn) and j.new:
        return 3
    return 4 if j.state in ("idle", "stale") else 5


def _ordered(trees: list[_Node]) -> list[Job]:
    def walk(top_: _Node) -> list[tuple[_Node, int]]:  # no recursion: events can claim any number of levels
        flat, todo = [], [(top_, 0)]
        while todo:
            n, depth = todo.pop()
            flat.append((n, depth))
            todo += [(k, depth + 1) for k in reversed(n.kids)]
        return flat

    keyed: list[tuple[tuple[int, float], list[tuple[_Node, int]]]] = []
    for t in trees:
        flat = walk(t)
        rank = min(_rank(n.job) for n, _ in flat)
        when = max(n.active for n, _ in flat) if rank >= 4 else t.started
        keyed.append(((rank, -when), flat))
    out: list[Job] = []
    for _, flat in sorted(keyed, key=lambda k: k[0]):
        for n, depth in flat:
            n.job.depth, n.job.active, n.job.began = depth, n.active, n.started
            out.append(n.job)
    return out


class Model(top.Model):
    def __init__(self, spools: list[str], flow_logs: dict[str, str], bridge: str) -> None:
        self.gone = 0  # conversations taken out of `roots`
        self.roots: list[Live] = []
        self.looked: dict[str, object] = {}
        self.recent: dict[str, deque[tuple[str, str]]] = {}  # row id -> (tool, detail) of its last calls
        # row id -> call id -> (tool, words, start) of its open calls; the words are made when somebody looks at them
        self.calls: dict[str, dict[str, tuple[str, Callable[[], str], float]]] = {}
        self.ended: dict[str, tuple[Callable[[], str] | str, float]] = {}  # row id -> (words, end) of its last call
        self.turns: dict[str, str] = {}  # main row -> how its last turn ended, own account only
        self.waits: dict[str, dict[str, Any]] = {}  # session id -> what it waits for, from the CLI's own registry
        self.busy: set[str] = set()  # rows inside a shell command
        self.active: dict[str, tuple[object, float]] = {}  # conversation id -> (what it looked like, when it changed)
        self.transcripts: OrderedDict[str, Any] = OrderedDict()
        self._missing: dict[str, float] = {}
        self._roles: dict[str, tuple[object, str, bool]] = {}
        self.asked: dict[str, float] = {}  # row id -> when a person last wrote to it
        self.todos: dict[str, chat.Todos] = {}  # row id -> its task list, from the events of our own agents
        self.titles: dict[str, tuple[float, str]] = {}  # session id -> (when it was looked up, title)
        self._nodes: dict[str, tuple[object, _Node]] = {}  # rows as last built: most are unchanged between frames
        self.uids: set[str] = {str(top._uid())}
        self.born = time.time()
        self.pool = _wpool.Pool()
        super().__init__(spools, flow_logs, bridge)

    def aside(self) -> None:
        for root in list(self.roots):
            root.look()
        _wpool.refresh()

    def number(self) -> int:
        """That of the next conversation of this window; none is given twice, also after one was taken out."""
        return len(self.roots) + self.gone + 1

    @property
    def convs(self) -> list[chat.Conv]:
        """Every conversation started here, each root followed by its sub-agents, depth first."""
        out: list[chat.Conv] = []
        for root in self.roots:
            under: dict[int, list[Kid]] = {}
            for k in root.kids.values():
                under.setdefault(id(k.parent), []).append(k)
            todo: list[chat.Conv] = [root]
            while todo:
                c = todo.pop()
                out.append(c)
                todo += reversed(under.get(id(c), []))
        return out

    @convs.setter
    def convs(self, value: list[chat.Conv]) -> None:
        pass  # `top.Model.__init__` assigns a list; here it follows from `roots`

    # -- events --

    def conv_event(self, conv: chat.Conv, name: str, tool: str) -> None:
        super().conv_event(conv, name, tool)
        self.pool.event(conv, name)

    def ingest(self, ev: dict[str, Any]) -> None:
        try:
            self._note(ev)
        except (TypeError, ValueError, AttributeError, KeyError):  # one odd line must not end the program
            pass
        super().ingest(ev)

    def _note(self, ev: dict[str, Any]) -> None:
        uid = ev.get("uid")
        if isinstance(uid, str) and uid.startswith("S-"):
            self.uids.add(uid)
        key = str(ev.get("agent_id") or f"main:{ev.get('session_id') or ''}")
        if ev.get("event") == "UserPromptSubmit" and not str(ev.get("input") or "").lstrip().startswith(_MACHINE):
            self.asked[key] = _epoch(ev.get("ts"))
            self.turns.pop(key, None)
        if ev.get("event") == "Stop" and uid == top._uid():
            self.turns[key] = _first_line(str(ev.get("output") or "")) or "its turn ended"
        if ev.get("pool", "claude") == "claude":  # before the line of this event is written: it names the role
            name, tool = ev.get("event"), str(ev.get("tool_name") or "")[:60]
            if name == "PreToolUse":
                head = _detail(ev["input"]) if isinstance(ev.get("input"), str) else ""
                self.recent.setdefault(key, deque(maxlen=20)).append((tool, head))
                full = ev["input"] if uid == top._uid() and isinstance(ev.get("input"), str) else ""
                words = functools.partial(_in_words, tool, head, full)
                at = _epoch(ev.get("ts"))
                # some calls never report their end: a much later one of the same agent tells that they are over
                before = self.calls.get(key, {}).items()
                calls = {i: c for i, c in before if at - c[2] <= TOGETHER or c[0].lower() in ("agent", "task")}
                self.calls[key] = calls
                calls[str(ev.get("tool_use_id"))] = (tool, words, at)
                if len(calls) > 50:
                    del calls[next(iter(calls))]
                if tool.lower() in _SHELL:
                    self.busy.add(key)
            else:
                self.busy.discard(key)
                call = self.calls.get(key, {}).pop(str(ev.get("tool_use_id")), None)
                if call:
                    self.ended[key] = (call[1], _epoch(ev.get("ts")))
                if name in ("UserPromptSubmit", "Stop", "SubagentStop", "SessionEnd"):  # a refused call has no end of its own
                    self.calls.pop(key, None)
                    self.ended.pop(key, None)
                if name in ("UserPromptSubmit", "SubagentStart"):
                    self.ended[key] = ("thinking", _epoch(ev.get("ts")))
                if name == "PostToolUse" and uid == top._uid() and isinstance(ev.get("input"), str):
                    chat.todo(self.todos.setdefault(key, {}), tool, ev["input"], str(ev.get("output") or ""))

    def scrub(self, text: str) -> str:
        """Known SIDs (also cut off ones) replaced by account names."""
        if "S-1-" not in text:
            return text
        return _SID.sub(lambda m: next((account(u) for u in self.uids if u.startswith(m[0])), m[0]), text)

    def _add(self, ts: str, key: str, segs: chat.Line) -> None:
        if self.live_only and not self.loaded:  # nothing of this window shows these lines, and there are thousands
            return
        segs = [(self.scrub(t), s) for t, s in segs]
        who = self._who(key)
        if who and len(segs) == 3 and segs[1][0].endswith("$ "):  # a shell line: the role says more than the ids
            role, model, desc = who
            short = f' "{chat.clip(desc, 30)}"' if desc else ""
            segs = [(f"{role}·{model}" if model else role, "pink"), (f"{short}$ ", "yel"), segs[2]]
        super()._add(ts, key, segs)

    def _who(self, key: str) -> tuple[str, str, str] | None:
        r = self.rows.get(key)
        if r:
            desc = self._described(r)
            tier = str(r["model_tier"])
            if key.startswith("main:"):
                subs = any(x["session_id"] == r["session_id"] and x["agent_type"] != "main" for x in self.rows.values())
                role = _lead("", subs)
            else:
                role = self._role(key, str(r["agent_type"]), desc, list(self.recent.get(key, ())))
            return role, "" if tier == "unknown" else tier, desc
        c = next((c for c in self.convs if c.id == key), None)
        if c:
            job = self._conv_job(c, time.monotonic())
            return job.role, job.platform, job.description
        return None

    def _described(self, r: dict[str, Any]) -> str:
        role = str(r.get("role") or "")
        return role if role in self.descs and not r["agent_id"].startswith("main:") else ""

    def _role(self, key: str, kind: str, desc: str, tools: list[tuple[str, str]]) -> str:
        sig = (kind, desc, len(tools), tools[-1] if tools else None)
        got = self._roles.get(key)
        if not got or (got[0] != sig and not got[2]):
            word = _wrole.role(kind, desc)
            sure = word != "helper"  # said by its type or description: it stays
            if not sure:  # guessed from its tools: the first guess that names a job stays
                word = got[1] if got and got[1] != "helper" else _wrole.role(kind, desc, tools)
            got = self._roles[key] = (sig, word, sure)
        return got[1]

    # -- jobs --

    def jobs(self, only_run: bool = False) -> list[top.Job]:
        """Trees with depth: what needs you, then running (quiet ones first), failed, idle or stale, done (newest first).
        With `only_run` those of `live`."""
        clock, wall = time.monotonic(), time.time()
        nodes: dict[int, _Node] = {}
        trees: list[_Node] = []
        for c in self.convs:
            job = self._conv_job(c, clock)
            seen = self.active.get(c.id)
            node = nodes[id(c)] = _Node(job, c.started, wall - (clock - seen[1]) if seen else wall)
            (nodes[id(c.parent)].kids if isinstance(c, Kid) and id(c.parent) in nodes else trees).append(node)
        for n in reversed(list(nodes.values())):  # a parent that waits for an active child is not quiet
            n.job.idle = min([n.job.idle, *(k.job.idle for k in n.kids if k.job.state == "running")])
            if n.job.quiet is not None and any(k.job.state == "running" and k.job.quiet is None for k in n.kids):
                n.job.quiet = None
        trees += self._row_trees(wall)
        out: list[top.Job] = [*_ordered(trees)]
        return self.live(out) if only_run else out

    def live(self, jobs: list[top.Job], keep: str | None = None) -> list[top.Job]:
        """What runs or needs you, conversations of this window, background sessions with a process, and `keep`; each with its leads."""
        out: list[top.Job] = []
        depth = 0  # of the job last taken: what stands above it with a smaller one is its lead
        for j in cast("list[Job]", reversed(jobs)):
            own = j.conv is not None and not isinstance(j.conv, Kid)
            alerted = bool(j.alert) and j.new  # a pushback that nobody has seen
            if j.depth < depth or own or j.state == "running" or j.needs_you or alerted or j.id == keep or self.background(j.row):
                out.append(j)
                depth = j.depth
        return out[::-1]

    def _conv_job(self, c: chat.Conv, clock: float) -> Job:
        root = c.root if isinstance(c, Kid) else cast(Live, c)
        state = _WORDS.get(c.state, c.state)
        if state == "done" and c.busy:  # the turn of a lead has ended, not its work
            state = "running"
        tools = [i for i in c.items if i.kind == "tool"]
        last = [(i.name, _detail(i.inp[:2000])) for i in tools[-20:]]
        desc = c.desc if isinstance(c, Kid) else c.title
        step, progress = "", _tally(c.todos)
        if root.playbook:
            if not isinstance(c, Kid):
                step, at = self._step(root)
                if at:  # the last step is finished when the run is
                    progress = at if state != "done" or at[0] + 1 < at[1] else (at[1], at[1])
            elif m := re.match(r"\[([^\]]{1,30})\]\s*", desc):
                step, desc = m[1], desc[m.end() :]
        prepares = under = ""
        if isinstance(c, Kid) and c.prepares:
            under = _wrole.group(_wrole.role(c.prepares, ""))
            prepares = c.next.id if c.next else root.id if root.duty else ""
        if isinstance(c, Kid) and c.prepares:
            step = "1/2 prepare"
        elif any(k.next is c for k in root.kids.values()):
            step = "2/2 work"
        if isinstance(c, Kid):
            role = self._role(c.id, c.role, desc or c.title, last)
        else:
            role = root.duty.kind if root.duty else root.playbook or _lead(desc, root.team or bool(root.kids))
        asks = [a for a in root.asks if a.who is c]
        running = [i for i in tools[-10:] if i.status == "run"]
        seen = self.active.get(c.id)
        limit = QUIET_COMMAND if running and running[-1].name.removeprefix("↳ ").lower() in _SHELL else QUIET
        silent = clock - seen[1] if seen and state == "running" else 0.0
        done = state in ("done", "failed", "stopped")
        result = ""
        if done:
            said = next((i.text for i in reversed(c.items) if i.kind == "text" and i.text.strip()), "")
            result = _first_line(c.error or said)
        # a pushback is unread also while a helper keeps its lead busy
        token = (c.secs, len(c.items)) if done else c.alert_id or c.alert or None
        fresh = not isinstance(c, Kid) or state == "failed" or not seen or clock - seen[1] < FRESH
        needs = (f"allow {asks[0].tool}?" if not asks[0].question else "answer a question") if asks else ""
        if asks and asks[0].held:
            needs = f"WAITING_HUMAN_APPROVAL {_wsuper.brief_id(asks[0].body)}"
        if not needs and c is root and root.sid and (wait := self.waits.get(root.sid.lower())):
            needs = _waits_for(wait)  # its own CLI has it now
        return Job(
            c.id,
            state,
            chat.clean(f"{c.backend.name} #{c.n}: {desc}"),
            conv=c,
            used=c.used,
            role=role,
            model=chat.clean(str(getattr(c, "model", "") or "")),
            description=chat.clean(desc),
            now=self._now(c, root, asks, running, silent) if state == "running" or asks else "",
            quiet=silent if silent > limit and not asks else None,
            idle=0.0 if running else silent,
            result=result,
            new=(done and fresh or bool(c.alert)) and self.looked.get(c.id) != token,
            alert=c.alert,
            alert_id=c.alert_id,
            brief=c.brief,
            needs_you=chat.clean(needs),
            platform=c.backend.name,
            tools=len(tools),
            step=step,
            token=token,
            progress=progress,
            unit="",
            group=_wrole.SUPERVISOR if root.supervisor else _team("lead" if root.playbook and c is root else role, isinstance(c, Kid)),
            prepares=prepares,
            under=under,
            session=root.id,
            session_title=root.name + (" · closed" if root.closing else "")
            if root.supervisor
            else " · ".join(filter(None, (root.title, _wrole._base(root.cwd)))),
        )

    def _now(self, c: chat.Conv, root: Live, asks: list[Ask], running: list[chat.Item], silent: float) -> str:
        if asks:
            return "waiting for your answer"
        if any(k.next is c and k.state == "running" for k in root.kids.values()):
            return "waiting for Dr. Eggbot"
        if c is root and c.state != "running":  # it may have asked the user something: that must show while helpers go on
            n = root.helpers
            said = next((i.text for i in reversed(c.items) if i.kind == "text" and i.text.strip()), "")
            last = chat.clean(said.strip().rsplit("\n", 1)[-1])
            also = f", {n} helper{'s' if n > 1 else ''} still running" if n else ""  # none: its report is about to be read
            return f"turn ended{also}" + (f": {last}" if last else "")
        helpers = sum(k.state == "running" and k.parent is c for k in root.kids.values())
        if helpers and (not running or running[-1].name.lower() in ("agent", "task")):
            return f"waiting for {helpers} helper{'s' if helpers > 1 else ''}"
        if running:
            it = running[-1]
            words = _wrole.now(it.name, _detail(it.inp[:2000]), _own_words(it.name, it.inp[:2000]))
            return _aged(chat.clean(words), time.time() - it.__dict__.get("at", time.time()))
        if c.items and c.items[-1].kind == "text":
            return "writing the answer"
        return f"thinking {_winboard._ago(silent)}" if silent > THINKING else "thinking"

    def _step(self, root: Live) -> tuple[str, tuple[int, int] | None]:
        """(what is shown, (finished steps, all steps)) of a playbook lead."""
        try:
            book = importlib.import_module("agent_system.observe._wplaybook")
            got = book.step(root.playbook, [k.desc for k in root.kids.values()])
            if not got:
                return "", None
            total = len(book.PLAYBOOKS[root.playbook].steps)
            return f"{got[0] + 1}/{total} {got[1]}", (got[0], total)
        except (ImportError, KeyError, IndexError, TypeError):
            return "", None

    def _row_trees(self, wall: float) -> list[_Node]:
        own = {r.sid for r in self.roots if r.sid}  # a session resumed here is shown once, as its conversation
        nodes: dict[str, _Node] = {}
        # until all is read a row may still say what was true hours ago: the registry alone tells what runs
        reading = self.live_only and not self.loaded
        rows = self._unheard() if reading else {**self._unheard(), **self.rows}
        for key, r in rows.items():
            flow = key.startswith("flow:")
            listed = r["agent_type"] in ("plan", "plan_step") and r["status"] == "running"
            if (flow and not listed) or (not flow and r.get("session_id") in own):
                continue
            waits = key.startswith("main:") and r.get("uid") == top._uid() and self.waits.get(str(r.get("session_id")).lower())
            if not flow and not waits and not self.background(r) and not r["tool_calls"] and r["status"] != "running":
                if r["started_at"] == r["ended_at"] or (key.startswith("main:") and not r["role"]):
                    continue  # one stray end event, or a session without a prompt: no job
            nodes[key] = self._row_node(key, r, flow, wall)
            if waits:
                nodes[key].job.needs_you = _waits_for(waits)
            if reading:
                job = nodes[key].job
                job.now, job.quiet, job.idle = "", None, 0.0
        trees: list[_Node] = []
        for key, n in sorted(nodes.items(), key=lambda kv: kv[1].started):
            parent = rows[key].get("parent_id") or (f"main:{rows[key].get('session_id')}" if key[:5] != "main:" else None)
            up = nodes.get(str(parent))
            (up.kids if up and up is not n else trees).append(n)
        for key, n in nodes.items():
            if key.startswith("main:"):
                said = n.job.description
                n.job.role = chat.clean(_lead("" if said in (self._folder(key), "chat") else said, bool(n.kids)))
                n.job.group = _wrole.group(n.job.role)
        reach: dict[str, _Node] = {}  # parents first
        todo = list(trees)
        while todo:
            x = todo.pop()
            reach[x.job.id] = x
            todo += x.kids
        for n in reversed(reach.values()):  # its turn may have ended: it goes on when its sub-agents are done
            active = [k for k in n.kids if k.job.state == "running"]
            calls = self.calls.get(n.job.id, {})
            if active and (n.job.state in ("idle", "stale") or (calls and list(calls.values())[-1][0].lower() in ("agent", "task"))):
                n.job.state, n.job.old = "running", False
                n.job.now = f"waiting for {len(active)} helper{'s' if len(active) > 1 else ''}"
            n.job.idle = min([n.job.idle, *(k.job.idle for k in active)])
            if any(k.job.quiet is None for k in active):
                n.job.quiet = None
            if n.job.state == "idle" and not n.job.old and not n.job.needs_you:
                n.job.turn = self.turns.get(n.job.id, "")
                n.job.token = (rows[n.job.id]["updated_at"], n.job.turn)
                n.job.new = bool(n.job.turn) and self.looked.get(n.job.id) != n.job.token
            n.job.old = n.job.old and not self.background(n.job.row)  # its process is there: it does not fold
        trees += [dataclasses.replace(n, kids=[]) for k, n in nodes.items() if k not in reach]  # a cycle of parents
        kept: tuple[dict[str, Any], ...] = (self._nodes, self.asked, self.todos, self.calls, self.ended, self.turns)
        for d in kept:
            for k in [k for k in d if k not in rows and k not in self.rows]:
                del d[k]
        return trees

    def _row_node(self, key: str, r: dict[str, Any], flow: bool, wall: float) -> _Node:
        """The row's node, built again only when it changed; what moves with the clock is set on every call."""
        t = self.transcripts.get(key)
        sig = (
            id(r), r["updated_at"], r["status"], r["tool_calls"], r["agent_type"], r["role"], r["model_tier"], len(self.descs),
            self._session(r),
            t and (t.title, len(t.items), t.items[-1].text[-1:] if t.items else ""),
        )  # fmt: skip
        got = self._nodes.get(key)
        if not got or got[0] != sig:
            got = self._nodes[key] = (sig, self._build_node(key, r, flow))
        n = got[1]
        n.kids = []
        j = n.job
        j.state, j.now = n.said, self._doing(key, wall) if n.said == "running" and not flow else ""
        t = self.transcripts.get(key)
        j.used = t.used if t else 0
        j.needs_you, j.turn, j.token = "", "", r.get("ended_at") if n.said in _winboard.FINISHED else None
        if flow and r["agent_type"] == "plan":
            j.progress = self.progress(key)
        elif not flow:
            j.progress = _tally(self.tasks_of(key))
        silent = wall - n.active if j.state == "running" else 0.0
        j.quiet = silent if silent > (QUIET_COMMAND if key in self.busy else QUIET) else None
        j.idle = 0.0 if key in self.busy else max(0.0, silent)
        j.old = j.state in ("idle", "stale") and wall - n.active > OLD
        ended = _epoch(r.get("ended_at"))
        fresh = ended >= self.born and (j.state == "failed" or wall - ended < FRESH) and not key.startswith("main:")
        run = self.pool.alerts.get(key) if n.said in _winboard.FINISHED else None
        j.alert, j.alert_id, j.brief = (run.alert, run.alert_id, run.brief) if run else ("", "", "")
        j.new = j.token is not None and (fresh or bool(run)) and self.looked.get(key) != j.token
        return n

    def _doing(self, key: str, wall: float) -> str:
        calls = self.calls.get(key)
        if calls:
            _, words, at = list(calls.values())[-1]
            return _aged(words(), wall - at)
        last, at = self.ended.get(key, ("thinking", 0.0))
        if at and wall - at > THINKING:
            return f"thinking {_winboard._ago(wall - at)}"
        return last if isinstance(last, str) else last()

    def look_up_waits(self) -> bool:
        """Which Claude sessions of this account run, and which wait for a person. True if that changed."""
        from agent_system.observe import _wtrans

        old, self.waits = self.waits, _wtrans.waiting()
        return self.look_up_alive() | (old != self.waits)

    def listed(self, sid: str) -> bool:
        """Is that session in the list even without an event of it?"""
        return sid.lower() in self.waits or bool(self.alive.get(sid.lower(), {}).get("bg"))

    def _unheard(self) -> dict[str, dict[str, Any]]:
        """Rows for sessions that wait for a person, or run in the background, but never sent an event."""
        there = {**{s: a for s, a in self.alive.items() if a["bg"]}, **self.waits}
        read = self.loaded or not self.live_only
        known = {k[5:].lower() for k in self.rows if k.startswith("main:")} if there and read else set()
        out = {}
        for sid, w in there.items():
            if sid not in known:
                ts = dt.datetime.fromtimestamp(w["started"] or time.time(), dt.UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
                ev = {"session_id": sid, "uid": top._uid(), "ts": ts, "source_tool": "claude-code"}
                out[f"main:{sid}"] = r = roster._new(f"main:{sid}", ev, "main", None)
                if sid not in self.waits and self.alive[sid]["status"] != "busy":
                    r["status"] = "idle"
                self.info.setdefault(f"main:{sid}", {"cwd": w["cwd"]})
        return out

    def _build_node(self, key: str, r: dict[str, Any], flow: bool) -> _Node:
        state = _WORDS.get(r["status"], r["status"])
        recent = self.recent.get(key)
        t = self.transcripts.get(key)
        updated = _epoch(r["updated_at"])
        main = key.startswith("main:")
        desc = f"{'plan' if r['agent_type'] == 'plan' else 'step'} {key.split(':', 3)[-1]}" if flow else self._described(r)
        if not desc:
            known = self.titles.get(str(r.get("session_id")), (0, ""))[1] or (str(t.title) if t else "")
            desc = (known or self._folder(key) or "chat") if main else str(r["agent_type"])
        done = state in ("done", "failed", "stopped")
        token = r.get("ended_at") if done else None
        result = ""
        if done and t:
            result = _first_line(next((i.text for i in reversed(t.items) if i.kind == "text" and i.text.strip()), ""))
        tier = "" if r["model_tier"] == "unknown" else str(r["model_tier"])
        role = ""  # of a main: row it follows from its sub-agents, in `_row_trees`
        if flow:
            role = r["agent_type"].removeprefix("plan_")
        elif not main:
            role = chat.clean(self._role(key, str(r["agent_type"]), self._described(r), list(recent or ())))
        job = Job(
            key,
            state,
            chat.clean(desc),
            row=r,
            role=role,
            model=chat.clean(tier),
            description=chat.clean(desc),
            result=result,
            platform=str(r.get("source_tool") or r.get("pool") or "claude"),
            tools=int(r.get("tool_calls") or 0),
            token=token,
            unit="steps" if flow else "",
            group="other" if flow else _team(role, not main),
            session="flow" if flow else str(r.get("session_id") or key),
            session_title="task engine" if flow else self._session(r),
        )
        return _Node(job, _epoch(r["started_at"]), updated, job.state)

    def tasks_of(self, key: str) -> chat.Todos | None:
        """The task list of one of our own agents from elsewhere."""
        r = self.rows.get(key)
        if not r or r.get("uid") != top._uid():
            return None
        t = self.transcripts.get(key)
        return (t.todos if t else None) or self.todos.get(key)

    def _folder(self, key: str) -> str:
        return chat.clean(_wrole._base(str(self.info.get(key, {}).get("cwd") or "")))

    def _session(self, r: dict[str, Any]) -> str:
        """The mini title of a session: its title if we may read it, and its folder; of another account only the folder."""
        sid = str(r.get("session_id") or "")
        folder = self._folder(f"main:{sid}") or self._folder(str(r["agent_id"]))
        if r.get("uid") not in (None, top._uid()):
            return " · ".join(filter(None, (account(str(r["uid"])), folder)))
        return " · ".join(filter(None, (self.titles.get(sid, (0, ""))[1], folder))) or "chat"

    def look_up_titles(self, most: int = 3) -> bool:
        """Read the titles of our own sessions, a few per call and each again after a minute. True if one changed."""
        from agent_system.observe import _wtrans

        now, changed = time.monotonic(), False
        own = {str(r.get("session_id")) for r in self.rows.values() if r.get("uid") == top._uid() and r.get("session_id")}
        own |= {s for s in self.alive if self.listed(s)}
        due = sorted(
            (s for s in own if s not in self.titles or now - self.titles[s][0] > 60), key=lambda s: self.titles.get(s, (0.0, ""))[0]
        )
        for sid in due[:most]:
            path = _wtrans.find(sid)
            old, new = self.titles.get(sid, (0.0, ""))[1], _wtrans.title(path) if path else ""
            self.titles[sid] = (now, new or old)
            changed |= bool(new) and new != old
        for sid in [s for s in self.titles if s not in own]:
            del self.titles[sid]
        return changed

    # -- transcripts --

    def transcript(self, job: top.Job | None) -> Any:
        """The `_wtrans.Transcript` of an agent from elsewhere, or None. At most TRANSCRIPTS are kept."""
        if not job or not job.row or not _wbar.ours(job):
            return None
        t = self.transcripts.get(job.id)
        if t:
            self.transcripts.move_to_end(job.id)
            return t
        if time.monotonic() < self._missing.get(job.id, 0):
            return None
        from agent_system.observe import _wtrans

        main = job.id.startswith("main:")
        path = _wtrans.find(job.id[5:] if main else str(job.row.get("session_id") or ""), "" if main else job.id)
        if not path:
            self._missing[job.id] = time.monotonic() + 5
            return None
        t = self.transcripts[job.id] = _wtrans.Transcript(path)
        t.poll()
        while len(self.transcripts) > TRANSCRIPTS:
            self.transcripts.popitem(last=False)
        return t


class App(top.App):
    m: Model

    def __init__(self, m: Model, cwd: str, extra: dict[str, list[str]] | None = None, only_run: bool = False) -> None:
        super().__init__(m, cwd, extra, only_run)
        self.steps_view = self.show_done = self.tree = False
        self.hidden = 0  # rows that were read but are not in the list of Flow
        self.opened: set[str] = set()  # roles whose old agents are shown
        self.picker: Picker | None = None
        self.team: _wteam.Editor | None = None
        self.hub = _whub.Hub(self)
        self.maps = _wmap.Maps()
        self.bar = _wbar.Bar(self)
        self.usage = _wusage.Usage(m)
        self.tele: _wtele.Bridge | None = None  # `run` starts it
        self.tele_why = ""
        self.armed: tuple[Any, float] | None = None  # what a second press does: (key, screen), and when it was announced
        self.begun = ""  # the row that was marked when the text in Flow was begun
        self.killed = ""  # what Ctrl+K, U or W took last
        self.cleared = False  # the last key cleared the text
        self.help = False  # the shortcuts are on the screen
        self.last_sup = ""  # `tag` of the Supervisor that was on the screen last
        self.confirm: _whub.Confirm | None = None
        self.wait_seen: tuple[Any, float] = (None, 0.0)  # the waiting brief that was drawn, and since when
        self._entered = 0.0  # the last Enter of any kind, and whether it came alone and not from a held key
        self._single = False
        self._stopping: list[Any] | None = None  # job, id, title, end of the wait, output of `claude stop`
        self.ask_row = 0  # of a request for permission: 0 = Deny
        self._ask_moved = self._ask_shown = False  # an arrow chose it after the request came; it was drawn like that
        self.panel_scroll = 0
        self.comp_row = 0
        self._comp_name = ("", "")  # the text in the box, and the entry of its list that was marked in the last frame
        self.known: dict[str, dict[str, str]] = {}  # backend -> the last commands one of its CLIs reported
        self.header_width = 200  # set by who draws the header
        self.choice: dict[str, tuple[str, str]] = {}  # backend -> (model, playbook) picked for new conversations
        self.efforts: dict[str, str] = {}  # backend -> the effort picked for them
        self.beep: Any = lambda: None
        self.told: dict[str, tuple[str, bool]] = {}  # job id -> (how it stood, it needed the user), at the last look
        self._heard = False  # what was there at the start has been taken note of, without a word
        self._alert = ""  # the last alert that was put on the status line
        self.fresh = self.v.target  # the platform of a new conversation, while a session is on the screen
        self.drafts: dict[str, tuple[str, int]] = {}  # text not sent yet: of each session, "" = of Flow
        self._draft = ""  # what was in the box before Up went through the history
        self._closed = ""  # the input for which Esc closed the completion list
        self._ask: Ask | None = None
        self._ask_at: float | None = None  # first time this request was drawn
        self._ask_end = self._ask_visible = False
        self._ask_seen = self._ask_width = 0  # rows drawn from the first one on without a gap, at that width
        self._pending: Live | None = None  # to be opened in its CLI once its process is gone
        self._early: tuple[chat.Backend, str, str] | None = None  # (CLI, target, text) of an Enter while that CLI was still being checked
        self._command = ""  # on this command
        self._seen: Job | None = None  # whose conversation is on the screen
        self._files = _wfiles.Files()
        self._dirs: tuple[Picker | None, str, str, list[str]] | None = None  # form or None, its text, what stays of it, folders
        self._found: tuple[Any, str, list[str]] = (None, "", [])  # names, typed, the best of them
        # typed, agents, files on the screen: a key means these, whatever came since
        self._drawn: tuple[str | None, list[tuple[str, str]], list[str]] = (None, [], [])
        self._opened: Live | None = None
        self._aside = False  # it was asked for from one of its sub-agents
        self.pane_job = self.pane_sid = self.pane_hint = ""  # the job it was opened from, its session, what is said about it
        self.attached = False  # the pane shows a session that runs on without it
        self._next: Callable[[], Any] | None = None  # what to open once an attached session is left
        self._open_ids: list[str] = []
        self.posts: dict[str, Any] = {}  # session -> `_wpost.Post`, on its way to a background session
        self._polled = self._waited = 0.0
        self._resume: dict[str, tuple[float, tuple[str, str, str]]] = {}

    # -- selection --

    def jobs(self) -> list[top.Job]:
        v, jobs = self.v, self.m.jobs()
        if v.only_run and (self.hub.kanban or self.hub.tab != 2):  # QA Trace is about finished reviews
            shown = self.m.live(jobs, v.sel or v.auto)  # the marked one stays: a key must not mean another one all at once
            if self.hub.chatting:  # the chat of a role keeps what its sub-agents here said, when they are done too
                alive = {j.id for j in shown}
                shown = [j for j in jobs if j.id in alive or cast(Job, j).conv]
            self.hidden, jobs = len(jobs) - len(shown), shown
        name = _wrole.TEAM[self.hub.kind][0]
        return [j for j in jobs if cast(Job, j).group == name] if self.hub.only else jobs

    def selected(self) -> Job | None:
        if self.v.chat:  # never another one in its place
            return cast("Job | None", next((j for j in self.m.jobs() if j.id == self.v.target), None))
        v, jobs = self.v, cast("list[Any]", self.jobs())
        mark = v.sel or v.auto
        if mark and not _winboard.is_fold(mark) and all(j.id != mark for j in jobs) and all(j.id != mark for j in self.m.jobs()):
            return None  # it is gone altogether: the next one is for the arrows to choose, not for a key that comes now
        return cast("Job | None", _winboard.selected(jobs, v))

    def older(self) -> str:
        """What stands below the list of Flow."""
        if not self.m.loaded:
            return "reading what they did…"
        if not self.v.only_run:
            return "reading older sessions…" if self.m.held else ""
        n = self.hidden + self.m.older()
        return f"{n} older: /history" if n else ""

    def _select(self, job_id: str) -> None:
        v = self.v
        v.sel, v.scroll = job_id, 0

    def enter(self, job_id: str) -> None:
        """Go into that session: what was said there, and a text box that writes to it only; never the screen of its CLI.
        "" = back to Flow, where it writes to a new one. For a sub-agent it is the session of its lead, if that takes text."""
        v, hub = self.v, self.hub
        own = any(c.id == job_id for c in self.m.convs)
        lead = job_id if own else self._lead(job_id)
        if lead != job_id and (self._background(job_id) or not self._check(job_id)[0]):
            job_id, v.msg = lead, "this is the lead of that sub-agent: a message goes to it"
        if v.buf:
            self.drafts[v.target if v.chat else ""] = v.buf, v.pos
        if not v.chat:
            self.fresh = v.target
        v.chat, v.target, v.scroll = bool(job_id), job_id or self.fresh, 0
        v.sel = job_id or v.sel
        if sup := next((r for r in self.m.roots if r.id == job_id and r.supervisor), None):
            self.last_sup = hub.sup_at = sup.tag
        (v.buf, v.pos), self.hidx = self.drafts.pop(job_id, ("", 0)), len(self.hist)
        hub.area, hub.tab, hub.kanban = "input", 0, False
        self.focus = False

    def refusal(self, job_id: str) -> str:
        """Why no text can go to it now, and what helps, in a few words; "" = it can."""
        c = next((c for c in self.m.convs if c.id == job_id), None)
        if c:
            if why := self.one_brief(c):
                return why
            root = c.root if isinstance(c, Kid) else cast(Live, c)
            be = root.backend
            return f"{be.name} is unavailable: {be.why}" if be.why and be.why != "checking" else self._pane_has(root)
        if self._background(job_id):
            if not PTY:
                return "on Windows only its own screen takes text: /open opens it"
            return NEEDS_YOU if self._session(job_id).lower() in self.m.waits else ""
        why, r = self.resumable(job_id)[0], self.m.rows.get(job_id)
        if why == IN_TERMINAL:
            return why
        if not why:
            return "its CLI is still closing" if self.pane and self.pane_job == job_id else ""
        if not r and not self.m.listed(job_id[5:]):
            return "no longer listed: ← goes back to Flow"
        if r and r.get("uid") != top._uid():
            return "it belongs to another user and takes no input here"
        if job_id.startswith("flow:"):
            return "a step of the task engine takes no messages"
        if not job_id.startswith("main:") and why.startswith("not resumed"):
            return "only its own session, in another terminal, can write to it"
        if why.startswith("not resumed: cannot tell"):
            return "it may still run in another terminal: end it there first"
        return AWAY if r is None or why.startswith("not resumed") else why

    @staticmethod
    def one_brief(c: chat.Conv | None) -> str:
        """Why nothing can be written to a job of a role that another CLI than its lead's does; "" = it is none."""
        away = isinstance(c, Kid) and c.backend is not c.root.backend
        return f"{c.backend.name} does this job, and it takes one brief only" if c and away else ""

    def _pane_has(self, root: Live) -> str:
        """Why nothing is sent to a conversation that is open in the pane: never two processes on one session."""
        if not self.pane or not (self.pane_job == root.id or root.sid and self.pane_sid == root.sid):
            return ""
        name = root.backend.name
        if self.pane.stop_at:
            return f"{name} in the pane is still closing: press Enter again in a moment"
        # it may be at work without a sign of it: only the user ends it
        return f"not sent: {name} is open in the pane. /stop ends it first, /open goes back to it"

    def _target(self) -> chat.Conv | None:
        return next((c for c in self.m.convs if c.id == self.v.target), None)

    def _elsewhere(self) -> bool:
        """The target is no conversation of this window and no platform, so nothing may start for it; its row may be gone."""
        t = self.v.target
        return self._target() is None and (t in self.m.rows or (t not in self.m.backends and t != "claude"))

    def _conv(self) -> Live | None:
        job = self.selected()
        c = job.conv if job else None
        return c.root if isinstance(c, Kid) else cast("Live | None", c)

    def _move(self, step: int) -> None:
        job = self.selected()
        rows = _winboard.rows(cast(Any, self), cast("list[Any]", self.jobs()), job.id if job else self.v.sel)
        ids = [r.id for r in rows if r.id]
        if not ids:
            return
        cur = self.v.sel if _winboard.is_fold(self.v.sel) else job.id if job else None
        at = ids.index(cur) + step if cur in ids else 0
        self._select(ids[max(0, min(len(ids) - 1, at))])

    # -- resuming a session from elsewhere --

    def resumable(self, job_id: str) -> tuple[str, str, str]:
        """(why not or "", session id, folder) for a row from elsewhere."""
        got = self._resume.get(job_id)
        if not got or time.monotonic() - got[0] > 1:
            got = self._resume[job_id] = (time.monotonic(), self._check(job_id))
        return got[1]

    def _session(self, job_id: str) -> str:
        """The session of a row; for a sub-agent that of its lead."""
        return str((self.m.rows.get(job_id) or {}).get("session_id") or job_id.removeprefix("main:"))

    def _lead(self, job_id: str) -> str:
        """The row of the lead of a sub-agent, if it is listed; else the same row."""
        main = f"main:{self._session(job_id)}"
        return main if job_id in self.m.rows and any(j.id == main for j in self.m.jobs()) else job_id

    def running(self, job_id: str) -> tuple[str, str, str]:
        """(why it cannot be opened or "", id for `claude attach`, folder) if a process elsewhere runs that row's session, else all ""."""
        got = self._resume.get(f"running {job_id}")
        if not got or time.monotonic() - got[0] > 1:
            got = self._resume[f"running {job_id}"] = (time.monotonic(), self._look_running(job_id))
        return got[1]

    def ended(self, job_id: str) -> tuple[str, str, str]:
        """("", id for `claude attach`, folder) if that row's session is a background one without a process, else all ""."""
        got = self._resume.get(f"ended {job_id}")
        if not got or time.monotonic() - got[0] > 1:
            got = self._resume[f"ended {job_id}"] = (time.monotonic(), self._look_ended(job_id))
        return got[1]

    def _background(self, job_id: str) -> bool:
        """Is it, or its lead, a background session of claude, running or stopped?"""
        return bool(self.running(job_id)[1] or self.ended(job_id)[1])

    def _look_ended(self, job_id: str) -> tuple[str, str, str]:
        from agent_system.observe import _wtrans

        why, sid, cwd = self._check(job_id)  # never while a process may have it
        found = None if why or self._own(sid) else _wtrans.ended_job(sid)
        return ("", found[0], found[1] if os.path.isdir(found[1]) else cwd) if found else ("", "", "")

    def _own(self, sid: str) -> Live | None:
        """The conversation of this window on that session."""
        return next((r for r in self.m.roots if r.sid and r.sid.lower() == sid.lower()), None)

    def _look_running(self, job_id: str) -> tuple[str, str, str]:
        from agent_system.observe import _wtrans

        r, sid = self.m.rows.get(job_id), self._session(job_id)
        ours = r.get("uid") == top._uid() if r else self.m.listed(sid)
        found = _wtrans.running(sid) if ours and not self._own(sid) else None
        if not found:
            return "", "", ""
        if not found[0]:
            return IN_TERMINAL, "", ""
        return "", found[0], found[1] if os.path.isdir(found[1]) else os.path.expanduser("~")

    def attach(self, job_id: str) -> bool:
        """Open the background session of that row in the pane; False if it is none. Whatever ends the pane only detaches from it."""
        v, sid = self.v, self._session(job_id)
        main = f"main:{sid}"
        if self.pane and not self.pane.stop_at and self.pane_job in (job_id, main):
            return self._in_pane(self.pane_job)
        if own := self._own(sid):
            self.enter(own.id)
            return True
        why, job, cwd = self._look_running(job_id)  # not the cached answer
        word = "running" if job else "reopened"
        if not job and not why:
            why, job, cwd = self._look_ended(job_id)
        if not job:
            v.msg = why or v.msg
            return bool(why)
        if self.pane and self.attached:
            self._next = lambda: self.attach(job_id)
            self._end_pane()
            return True
        if self._in_pane(main):
            return True
        if self._pending or self.open:
            v.msg = "another CLI is just being opened: try again in a moment"
            return True
        if (post := self.posts.get(sid.lower())) and post.pane:
            v.msg = "a message is just being typed there: try again in a moment"
            return True
        self.why = f"claude in the {word} session{' of this sub-agent' if main != job_id else ''}; Ctrl+C there interrupts its turn"
        if main in self.m.rows:
            self._select(main)
            job_id = main
        self.open = (["claude", "attach", job], cwd, dict(os.environ))
        self.pane_job, self.pane_sid, self.attached = job_id, sid, True
        self._opened = None  # it is no conversation of this window
        return True

    def _check(self, job_id: str) -> tuple[str, str, str]:
        r, sid = self.m.rows.get(job_id), self._session(job_id)
        if why := self._look_running(job_id)[0]:
            return why, "", ""
        if not r and not self.m.listed(sid):  # one that waits is listed without a row
            return "this agent is no longer listed", "", ""
        if not r:
            return "it belongs to its own terminal and takes no input here", "", ""
        if r.get("uid") != top._uid():
            return "it belongs to another user and takes no input here", "", ""
        if r.get("pool", "claude") != "claude" or not str(r.get("source_tool") or "claude").startswith("claude"):
            return "only sessions of claude can be continued here", "", ""
        main = f"main:{sid}"
        t = self.m.transcripts.get(main)
        cwd = self.m.info.get(main, {}).get("cwd") or (t.cwd if t else "")
        if cwd and not os.path.isdir(cwd):
            return f"its folder is gone: make {top._tilde(cwd)} again, then press Enter here", "", ""
        if not _SESSION.fullmatch(sid) or not cwd:
            return "its session id or folder is not known", "", ""
        if self._own(sid):
            return "", sid, cwd
        from agent_system.observe import _wtrans

        why = _wtrans.live_elsewhere(sid, ())
        if why:
            return f"not resumed: {why}", sid, cwd
        lead = self.m.rows.get(main, r)
        if lead["status"] != "done" and not _wtrans.ended_job(sid):  # it never said that it ended: killed, or retired
            if not _wtrans.find(sid):  # of another claude folder, whose list of running sessions is not read here
                return "it may still run in another terminal: its transcript is not here", sid, cwd
            now = dt.datetime.now(dt.UTC).timestamp()
            if now - dt.datetime.fromisoformat(lead["updated_at"].replace("Z", "+00:00")).timestamp() < JUST_NOW:
                return "it was at work a moment ago: try again in a minute", sid, cwd
        return "", sid, cwd

    # -- keys --

    def feed(self, keys: list[str]) -> None:
        self.hub.hear(keys)
        if self.hub.small:  # nobody sees what a key would do
            self.redraw |= "REDRAW" in keys
            text = "".join(k if len(k) == 1 else "\0" for k in keys)
            began, ended = text.rfind("\x1b[200~"), text.rfind("\x1b[201~")
            if began != ended:  # a paste may start or end while nothing is shown
                self.paste = began > ended
            elif not self.paste and "\x03" in keys:
                self.quit |= keys.count("\x03") > 1 or self._again("small")
            return
        if self.focus and self.pane:
            if "REDRAW" in keys:
                self.redraw = True
            rest = self.pane.keys("".join(k for k in keys if len(k) == 1))
            if rest is None:
                return
            if self.attached:  # only this view of it ends
                self._to_list()
                self._end_pane()
            else:
                self.enter("")  # the CLI goes on
            keys = list(rest)
        if keys and self._seen and self._seen.new:  # somebody is there and saw the result
            self.m.looked[self._seen.id] = self._seen.token
        i = 0
        while i < len(keys):
            k = keys[i]
            if k == "\x1b" and keys[i + 1 : i + 2] == ["p"] and not self.paste:  # Alt+P, as a terminal sends it
                i += 2
                self.v.msg = ""
                self._key("TUNE")
                continue
            seq = top._SEQ.match("".join(x if len(x) == 1 else "\0" for x in keys[i : i + 16])) if k == "\x1b" else None
            if seq:
                i += seq.end()
                self.paste = {"[200~": True, "[201~": False}.get(seq.group()[1:], self.paste)
                arrows = {"A": "UP", "B": "DOWN", "C": "RIGHT", "D": "LEFT"}  # as typed while a CLI had the keys, also ESC O
                name = arrows.get(seq.group()[2:]) if seq.group()[1] in "[O" else None
                self._key(name or {"H": "HOME", "F": "END"}.get(seq.group()[-1], "NONE"))
                continue
            i += 1
            if self.paste:
                self._insert({"\r": "\n"}.get(k, k) if len(k) == 1 else "")
                continue
            if k != "NONE":
                self.v.msg = ""
            if k in KEY_NAMES or len(k) > 1:
                self._key(KEY_NAMES.get(k, k))
            elif top.typed(k):
                self._insert(k)

    def _searching(self) -> bool:
        """A typed character may be for the search of BINDING: typed by itself, or the search has or just had a text."""
        return bool(self.hub.alone or self.hub.find or self.hub.erased)

    def _insert(self, k: str) -> None:
        p, self.armed, self.cleared = self.picker, None, False
        listed, self.bar.state = self.bar.state, ""
        acting, self.hub.acting = self.hub.acting, False  # one key, and nothing of it is left
        if self.confirm:
            self._refuse()
            return
        shown, self.help = self.help, False
        self.ask_row, self._ask_moved, self._ask_shown = 0, False, False  # who types does not mean the request
        if self.team:
            self.team.insert(k)
        elif not p and not self.paste and not self.current_ask() and self._searching() and self.hub.search(k):
            pass
        elif acting and not p and not listed and not self.paste and self.hub.alone and self.hub.press(k):
            pass
        elif not p:
            if k == "?" and not self.v.buf and not self.paste and not self.current_ask():
                self.help = not shown
                return
            if not self.v.chat and not self.v.buf:
                job = self.selected()
                self.begun = job.id if job else ""
            self.hub.area = "input"  # typed text is text, whoever has the keys
            super()._insert(k)
            self.comp_row, self._comp_name = 0, ("", "")
        elif p.tab in ("new", "add", "rename") and top.typed(k):
            if p.field == 1:
                p.model = (p.model + k)[:100]
            elif p.field == 2:
                p.folder = (p.folder + k)[:1000]

    def _key(self, k: str) -> None:
        v = self.v
        if k not in ("CANCEL", "EOF", "ESC", "REDRAW", "NONE", "CLOSE"):
            self.armed = None
        if k == "ENTER":
            now = time.monotonic()
            self._single, self._entered = self.hub.alone and now - self._entered >= HELD, now
        elif k in ("UP", "DOWN"):  # whoever holds Enter presses no arrow
            self._entered = 0.0
        if k in ("REDRAW", "NONE", "BACKTAB"):
            super()._key("NONE" if k == "BACKTAB" else k)
            return
        acting, self.hub.acting = self.hub.acting, False
        cleared, self.cleared = self.cleared, False
        if self.confirm:
            self._confirm_key(k)
            return
        if k == "CANCEL" or (k == "EOF" and (self.picker or not v.buf)):
            self._cancel(k)
            return
        k = "DELETE" if k == "EOF" else k
        shown, self.help = self.help, False
        if shown and k == "ESC":
            return
        if self.bar.key(k):
            return
        place = self.bar.place(k)
        ask = self.current_ask()
        if k.startswith("CLICK "):
            self._click(*map(int, k.split()[1:]))
        elif self.team:
            self.team.key(k)
        elif self.picker:
            self._pick_key(k)
        elif k == "TUNE":
            self._tune()
        elif ask and not ask.question and k == "CLEAR" and v.buf.strip():  # as a whole: it has to go before the request is answered
            self._drop_text()
            v.msg = "the text is kept: Up brings it back after the request"
        elif ask and not ask.question and k in ("UP", "DOWN") and not v.buf.strip():  # else they are for the text
            if self.hub.alone and self._ask_at is not None and time.monotonic() - self._ask_at >= MIN_SHOWN:  # not one meant for the text
                self.ask_row, self._ask_moved, self._ask_shown = int(k == "DOWN"), True, False
        elif self.hub.area == "input" and self._dir_key(k):
            pass
        elif self.hub.area == "input" and self.completion() and self._complete_key(k):
            pass
        elif k == "UP" and cleared:  # in Flow too, where an arrow on an empty line moves in the list
            self._recall(k)
        elif self.hub.search_key(k):
            pass
        elif k == "ESC" and not v.buf and not acting and self.hub.arm():  # the second Esc does what one did before
            pass
        elif self._edit(k):
            self.hub.area, self.ask_row, self._ask_moved, self._ask_shown = "input", 0, False, False
        elif not (k in ("PGUP", "PGDN") and ask) and self.hub.key(k):
            pass
        elif k == "ENTER":
            self._enter()
        elif k == "NEWLINE":
            super()._insert("\n")
        elif k in ("PGUP", "PGDN") and self.current_ask():
            step = PANEL_STEP if k == "PGDN" else -PANEL_STEP
            self.panel_scroll = max(0, min(self.panel_scroll + step, self._ask_seen))  # no row is jumped over between two frames
        elif k in ("UP", "DOWN") and not v.buf and self.refusal(v.target):  # nothing to write there: it is read
            super()._key("WHEEL" + k)
        elif k in ("UP", "DOWN"):
            if not self._line_move(-1 if k == "UP" else 1):
                self._recall(k)
        elif k == "TAB":
            pass
        elif k == "TODOS":
            v.todos = not v.todos
        elif k == "LEFT" and v.chat and not v.buf:  # as `claude attach` does; what runs there goes on
            sup = self._in_supervisor()
            self.enter("")
            if sup and len(_whub.open_sups(self)) > 1:  # back on its row: the next one is an arrow away
                self.hub.area, self.hub.sup_at = "supervisor", sup.tag
        elif k == "ESC" and v.chat and (self._asks_here() or getattr(self._target(), "busy", False)):
            self._stop()
        elif k == "ESC" and not v.buf and (post := self._post_here()) and not post.pane:
            del self.posts[post.sid.lower()]
            self._give_back(post)
        elif k == "ESC" and v.buf:
            if self._again(k):
                self._drop_text()
                self.cleared = True
            else:
                v.msg = "Press Esc again to clear the text"
        elif k == "ESC":  # nothing to close: the marked row stays
            v.scroll = 0
        else:
            super()._key(k)
        self.bar.reached(place)

    def _again(self, k: str) -> bool:
        """True for the second press of that key on the same screen; the first one only makes it possible."""
        here, now, was = (k, self.v.chat, self.v.target, bool(self.team)), time.monotonic(), self.armed
        self.armed = None if was and was[0] == here and now - was[1] <= AGAIN else (here, now)
        return self.armed is None

    def _drop_text(self) -> None:
        """Out of the box; Up brings it back."""
        v = self.v
        self.hist.append(v.buf)
        v.buf, v.pos, self.hidx = "", 0, len(self.hist)

    def _cancel(self, k: str) -> None:
        """Ctrl+C, or Ctrl+D without a text: close, interrupt or clear one thing. A second press leaves the screen."""
        v, name = self.v, "Ctrl+C" if k == "CANCEL" else "Ctrl+D"
        if self._again(k):
            if self.team:
                (v.buf, v.pos), self.team = self.team.kept, None
                v.msg = "closed without saving"
            elif v.chat:
                self.enter("")
            else:
                self.quit = True
            return
        n = sum(not r.unstarted for r in self.m.roots)
        ends = f"quit; this ends the {n} started here" if n else "quit"
        ends += "; a message not sent yet is lost" if self.posts else ""
        ends += "; an approved brief that waits is not sent" if self.m.pool.waits else ""
        then = "close this without saving" if self.team else "go back to Flow" if v.chat else ends
        did = ""
        if self.help or self.picker or self.bar.state:
            self.help, self.picker, self.bar.state = False, None, ""
        elif k == "CANCEL" and not self.team:
            if v.chat and (self._asks_here() or getattr(self._target(), "busy", False)):
                self._stop()
                did = f"{v.msg} "
            elif v.buf:
                self._drop_text()
                self.cleared = True
        v.msg = f"{did}Press {name} again to {then}"

    def _edit(self, k: str) -> bool:
        """The keys for a line of text, as in Claude Code; False if it is none of them."""
        v = self.v
        a, b = v.buf.rfind("\n", 0, v.pos) + 1, v.buf.find("\n", v.pos)
        b = len(v.buf) if b < 0 else b
        if k == "BOL":
            v.pos = a
        elif k == "EOL":
            v.pos = b
        elif k == "YANK":
            if self.team:
                for ch in self.killed:
                    self.team.insert(ch)
            else:
                v.buf, v.pos = v.buf[: v.pos] + self.killed + v.buf[v.pos :], v.pos + len(self.killed)
        elif k in ("KILL", "CLEAR", "WORD"):
            if k == "KILL":  # at the end of a line: its line break
                a, b = v.pos, b if b > v.pos else min(len(v.buf), v.pos + 1)
            elif k == "CLEAR":
                a, b = a if a < v.pos else max(0, v.pos - 1), v.pos
            else:
                left = v.buf[: v.pos].rstrip()
                a, b = max(left.rfind(" "), left.rfind("\n")) + 1, v.pos
            self.killed = v.buf[a:b] or self.killed
            v.buf, v.pos = v.buf[:a] + v.buf[b:], a
        else:
            return False
        return True

    # -- a question before something final --

    def _refuse(self) -> None:
        if self.confirm:
            self.v.msg, self.confirm = self.confirm.no, None

    def _confirm_key(self, k: str) -> None:
        c, now = self.confirm, time.monotonic()
        assert c
        if k in ("UP", "DOWN"):
            if self.hub.alone:
                c.row, c.drawn = max(0, min(c.row + (1 if k == "DOWN" else -1), 1 + len(c.more))), False
        elif k.startswith("WHEEL"):
            pass
        elif k != "ENTER":
            self._refuse()
        elif not self._single or not c.drawn or c.since is None or now - c.since < _whub.CONFIRM[0]:
            self.v.msg = "not yet: this has only just appeared. Press Enter again"
        elif c.row and now - c.since <= _whub.CONFIRM[1] and c.holds():
            self.confirm = None
            (c.run, *(run for _, run in c.more))[c.row - 1]()
        else:
            self._refuse()

    def _enter(self) -> None:
        v, ask = self.v, self.current_ask()
        if ask and not ask.question:
            # a model or effort for a Supervisor answers nothing: not held up by its brief that waits
            if ask.held and self._in_supervisor() and re.fullmatch(r"/(effort|model)[ \t]+\S+", v.buf.strip()):
                self.send()
            elif v.buf.strip():
                v.msg = "a request waits: Ctrl+U takes your text away first, it is kept"
            elif not self._single or not self._ask_shown:
                v.msg = "not answered: the choice has only just appeared. Press Enter again"
            elif self.ask_row:
                self._allow()
            else:
                self._deny()
            return
        if v.buf[: v.pos].endswith("\\"):
            v.buf = v.buf[: v.pos - 1] + "\n" + v.buf[v.pos :]
        elif not v.buf.strip():
            if ask:
                v.msg = "this is a question: type the answer. Esc interrupts the turn"
            elif not v.chat:
                self.hub.open_row()
            elif v.chat and (waits := self.m.pool.waits_of(self._in_supervisor())):
                self._ask_wait(waits[0])
            elif v.chat:
                v.msg = "another CLI is just being opened: try again in a moment" if self._pending or self.open else self.refusal(v.target)
        elif ask and ask.question:
            if not self._ask_visible or self._ask_at is None or time.monotonic() - self._ask_at < MIN_SHOWN:
                v.msg = "the question was not on the screen long enough: press Enter again"
                return
            self._root_of(ask).answer(ask, True, v.buf.strip())
            v.buf, v.pos = "", 0
        else:
            self.send()

    def _ask_wait(self, wait: _wpool.Wait) -> None:
        """What to do with an approved brief that waits."""
        pool = self.m.pool
        self.confirm = _whub.Confirm(
            [f"Brief {wait.brief} is approved and not sent.", pool.waits_for(self, wait)],
            "Send now",
            "nothing changed",
            lambda: wait in pool.waits,
            lambda: pool.send_now(self, wait),
            self._asks(),
            more=(("Take back: send nothing", lambda: pool.take_back(self, wait)),),
            keep="Keep it waiting",
        )

    def _click(self, y: int, x: int) -> None:
        """On a row of the board: as if it was chosen with the arrows and Enter."""
        hit = next((i for row, a, b, i in self.v.spots if row == y and a <= x < b), "")
        if hit.startswith("wait:"):
            waits, (seen, at) = self.m.pool.waits_of(self._in_supervisor()), self.wait_seen
            if not waits or waits[0] is not seen or time.monotonic() - at < MIN_SHOWN:  # not the one that was aimed at
                self.v.msg = "not done: that brief has only just appeared, or is gone. Click again"
                return
            self.wait_seen = (None, 0.0)  # the second click of a double click is for no brief
            (self.m.pool.send_now if hit == "wait:send" else self.m.pool.take_back)(self, seen)
        elif hit.startswith("face:"):  # the tabs of the chat of a role
            self.hub.show_face(int(hit[5:]))
        elif hit == "flow":  # the last row of the roles
            self.hub.flow()
        elif hit.startswith("bind:"):
            kind, _, text = hit[5:].partition(":")
            self.hub.click_binding(kind, text)
        elif hit.startswith("supset:"):
            if sup := next((s for s in _whub.open_sups(self) if s.tag == hit[7:]), None):
                self.hub.bind_sup(sup)
        elif hit == "sup:*":
            self.hub.open_supervisor()
        elif hit == f"sup:{_whub.ADD}":
            self.add_form()
        elif hit.startswith("sup:"):
            if sup := next((s for s in _whub.open_sups(self) if s.tag == hit[4:]), None):
                self.hub.show_sup(sup)
            else:
                self.hub.open_supervisor()
        elif _winboard.is_fold(hit):
            self._select(hit)
            self.toggle_fold()
        elif hit:
            self.enter(hit)

    def toggle_fold(self) -> None:
        if self.v.sel == _winboard.DONE:
            self.show_done = not self.show_done
        elif self.v.sel:
            self.opened ^= {self.v.sel.removeprefix(_winboard.OLD)}

    def _line_move(self, step: int) -> bool:
        """Up/Down inside a text of several lines; False at its first or last line, where the history takes over."""
        v = self.v
        lines = v.buf.split("\n")
        row = v.buf[: v.pos].count("\n")
        if not 0 <= row + step < len(lines):
            return False
        col = v.pos - (v.buf.rfind("\n", 0, v.pos) + 1)
        v.pos = sum(len(x) + 1 for x in lines[: row + step]) + min(col, len(lines[row + step]))
        return True

    def _recall(self, k: str) -> None:
        """Up/Down through what was sent; the text that was in the box comes back below the newest."""
        v = self.v
        if self.hidx >= len(self.hist):
            self._draft = v.buf
        super()._key(k)
        if self.hidx >= len(self.hist):
            v.buf, v.pos = self._draft, len(self._draft)

    # -- the commands of the hub --

    def _mine(self) -> dict[str, tuple[str, Callable[[], None]]]:
        """What is not a key: name -> (what it does, how). `/cd` alone takes something after its name."""

        def flow(tab: int) -> Callable[[], None]:
            def go() -> None:
                if self.v.chat:
                    self.enter("")
                self.hub.view(tab)

            return go

        def team() -> None:
            flow(0)()
            self.hub.show_team()

        def platforms() -> None:
            flow(0)()
            self.hub.look_again()

        def pool() -> None:
            flow(0)()
            self.hub.pool = True

        def leave() -> None:
            if self.v.chat:
                self.enter("")
            else:
                self.quit = True

        def parents() -> None:
            self.tree = not self.tree
            if _winboard.is_fold(self.v.sel):  # that line is only in the other view
                self.v.sel = None

        def history() -> None:
            flow(0)()
            self.v.only_run = not self.v.only_run
            self.m.live_only &= self.v.only_run  # what was read stays read
            self.v.msg = "" if self.v.only_run else "all sessions are listed: /history again hides those that are over"

        def steps() -> None:
            if self.v.chat:
                self.v.scroll, self.steps_view = 0, not self.steps_view
            else:
                self.v.msg = "/steps works in a session: Enter on a row opens one"

        return {
            "cd": ("folder of new conversations", lambda: None),
            "changes": ("Flow: the changes in the folder of the marked row", flow(1)),
            "exit": ("back to Flow" if self.v.chat else "quit agent-top", leave),
            "flow": ("the list of all agents", flow(0)),
            "history": ("Flow: older sessions too, or only what is live", history),
            "kanban": ("Flow: the jobs in columns", flow(3)),
            "open": (f"the CLI itself on the main conversation, {WHERE}", self.open_cli),
            "parents": ("Flow: sort by parent or by role", parents),
            "pool": ("Flow: the results of all roles, and whether the Chief of Staff has them", pool),
            "platforms": ("look for platforms again and choose one", platforms),
            "start": ("new conversation: platform, model, folder, playbook", self._pick_open),
            "steps": ("the steps of this session, or its text", steps),
            "stop": ("stop this session or the marked row", self.stop_row),
            "supervisor": ("a Supervisor (no tools, you Approve): new [name], name, close, help", self.hub.open_supervisor),
            "team": ("the roles of the team, their models and prompts", team),
            "trace": ("Flow: what the reviewer checked", flow(2)),
        }

    def _run_own(self, text: str) -> bool:
        """Do a command of the hub; False if the text is none."""
        m, v = _SLASH.match(text), self.v
        if not m:
            return False
        theirs, name = self._theirs(), m[1]
        if name in ("rename", "cd", "hub-cd") and (sup := self._in_supervisor()) and sup.closing:
            v.msg = f"not changed: {sup.name} is closed. /supervisor new opens another"
            return True
        if name == "rename" and (sup := self._in_supervisor()):
            if self.rename_sup(sup, text[m.end() :]):
                self._drop_text()
            return True
        if name in theirs:
            return False
        if name.startswith("hub-") and (name[4:] in theirs or name == "hub-cd"):
            name = name[4:]
        name = "exit" if name == "quit" else name  # as in Claude Code
        if name not in (own := self._mine()):
            return False
        if name == "cd":
            self._cd("/cd " + text[m.end() :])
        elif name == "supervisor" and (arg := text[m.end() :].strip()):
            self._drop_text()
            self._supervisor_command(arg)
        elif text[m.end() :].strip():
            v.msg = f"/{m[1]} takes nothing after its name"
        else:
            self._drop_text()
            own[name][1]()
        return True

    def _in_supervisor(self) -> Live | None:
        """The Supervisor, if its own conversation is on the screen."""
        conv = self._target() if self.v.chat else None
        return conv if isinstance(conv, Live) and conv.supervisor else None

    def _cd(self, text: str) -> None:
        """`/cd`; typed in the conversation of the Supervisor it also binds that one to the folder."""
        v, sup, was = self.v, self._in_supervisor(), self.v.cwd
        if sup:
            held = any(a.held for a in sup.asks) or self.m.pool.unnamed(sup)
            queued = self.m.pool.waits_of(sup)
            if held or queued or sup.busy or sup.waiting:
                why = "a brief waits: answer it first" if held else "wait for its turn to end"
                if queued and not held:
                    why = "a brief waits for the CoS: send it or take it back"
                v.msg = f"not changed, the Supervisor keeps {sup.project}: {why}"
                return
            v.cwd = sup.project  # a relative path counts from the folder that its header shows
        v.buf = text
        super().send()
        if sup and v.buf:  # refused: the message says why
            v.cwd = was
        elif sup and (other := self.sup_of(v.cwd)) and other is not sup:
            v.cwd, v.msg = was, f"not changed: {other.name} has the folder {v.cwd}"
        elif sup:
            old, sup.project, sup.gone = sup.project, v.cwd, False
            v.msg = f"the Supervisor's briefs and new conversations go to {v.cwd}"
            if not sup.renamed:
                sup.name = self._free_name(os.path.basename(v.cwd) or v.cwd, sup)
            v.msg = _wsupers.remember(sup, old) or v.msg

    def telegram_help(self) -> None:
        """`/supervisor help`: whether Telegram is on and how to set it up, as a note in the Supervisor conversation."""
        said = _wtele.help_text(self.tele, self.tele_why)
        if sup := self.supervisor():
            sup.add(chat.Item("note", said))
            self.hub.show_sup(sup)
        self.v.msg = said.split("\n")[0]

    def stop_row(self) -> None:
        """`/stop`: the turn of a conversation started here; a background session as a whole, after a question."""
        v, job = self.v, self.selected()
        if not job:
            v.msg = "nothing to stop: no row is marked"
        elif not v.chat and job.id != (v.sel or self.begun):  # `selected` takes another row when that one leaves the list
            v.msg = "not stopped: the marked row is no longer in the list. Mark one first"
        elif job.conv or (self.pane and job.id == self.pane_job and not self.attached):
            self._stop()
        elif job.id.startswith("flow:"):
            v.msg = "a step of the task engine cannot be stopped from here"
        elif not job.id.startswith("main:"):
            v.msg = "not stopped: a sub-agent of a session elsewhere can only be stopped in that session"
        elif self._stopping:
            v.msg = f"still stopping {self._stopping[2]}"
        else:
            why, sid, cwd = self._look_running(job.id)  # not the cached answer
            if why:
                v.msg = "it runs in another terminal: stop it there"
            elif not sid:
                v.msg = "nothing to stop: no process runs this session"
            else:
                self._ask_stop(job, sid, cwd)

    def _ask_stop(self, job: Job, sid: str, cwd: str) -> None:
        key, title = job.id, chat.clip(chat.clean(self.m.scrub(job.description or job.id)), 60)
        mine = self._session(key)
        kids = sum(j.id != key and j.state == "running" and not j.conv and self._session(j.id) == mine for j in self.m.jobs())
        said = str(job.now or (job.turn and f"its turn is over, it said: {job.turn}") or job.state)
        now = chat.clip(chat.clean(self.m.scrub(said)), 90)
        folder = top._tilde(cwd)
        folder = folder if len(folder) <= 26 else "…" + folder[-25:]  # its end, on one line with the id at 60 columns

        def run() -> None:
            wait: list[Any] = [key, sid, title, time.monotonic() + 40, None]
            self._stopping, self.v.msg = wait, f"stopping {title}…"

            def call() -> None:
                wait[4] = _whub._call(["claude", "stop", sid], secs=30)

            threading.Thread(target=call, daemon=True).start()

        self.confirm = _whub.Confirm(
            [
                f'Stop the background session "{title}"?',
                f"claude session {sid} · {folder}",
                f"now: {now}",
                f"{kids or 'no'} sub-agent{'' if kids == 1 else 's'} at work in it; background jobs end too",
            ],
            "Yes, stop it and what runs in it",
            "not stopped",
            lambda: self._look_running(key)[1] == sid,
            run,
            self._asks(),
            f"now: {now}",
        )

    def _stopped(self) -> bool:
        """Say how `claude stop` ended, from what runs now and not from what it printed."""
        if not self._stopping or self._stopping[4] is None:
            return False
        key, sid, title, end, (code, out) = self._stopping
        self._resume.pop(f"running {key}", None)
        self._resume.pop(key, None)
        if self._look_running(key)[1] != sid:
            self.v.msg = f"stopped: {title}"
        elif code == 0 and time.monotonic() < end:
            return False
        else:
            self.v.msg = f"it still runs: {title}. claude said: {_whub._line(out) or code}"
        self._stopping = None
        return True

    def _stop(self) -> None:
        job = self.selected()
        if self.pane and job and job.id == self.pane_job:
            self._end_pane()
            self.v.msg = f"closing {self.pane_hint.split(' ')[0]} in the pane…"
            if self.attached:
                self.v.msg = "leaving the session: it keeps running"
            return
        c = job.conv if job else None
        if isinstance(c, Kid) and c.state == "running":
            starts = any(a.who is c for a in c.root.asks)
            c.stop()
            be, n = c.root.backend.name, c.root.n
            self.v.msg = f"stopping {c.title}…"
            if be == "codex":
                self.v.msg = f"stopping {c.title}; if codex #{n} stays running, stop it with /stop too"
            elif be == "opencode":
                self.v.msg = f"opencode cannot stop one sub-agent: /stop on the row of #{n} stops all of it"
            elif self.one_brief(c) and not starts:
                self.v.msg = f"it ends only with the turn of its lead: /stop on the row of #{n}"
        elif isinstance(c, Live) and (c.proc or c.asks or c.prep):
            c.stop()
            self.v.msg = f"stopping {c.backend.name} #{c.n}…"
        else:
            self.v.msg = "nothing to stop: no turn runs here"

    # -- permissions --

    def _root_of(self, ask: Ask) -> Live:
        return ask.who.root if isinstance(ask.who, Kid) else cast(Live, ask.who)

    def _asks(self) -> list[Ask]:
        return sorted((a for r in self.m.roots for a in r.asks), key=lambda a: a.since)

    def _asks_here(self) -> list[Ask]:
        """Those of the session on the screen, with its sub-agents."""
        c = self._target() if self.v.chat else None
        return [a for a in self._asks() if c and (a.who is c or self._root_of(a) is c)]

    def current_ask(self) -> Ask | None:
        """The request on show: the oldest one of this session, and it stays until it is answered or withdrawn.
        Whoever leaves the session has to see it anew."""
        asks = self._asks_here()
        if not any(a is self._ask for a in asks):
            self._ask = asks[0] if asks else None
            self._ask_at, self._ask_end, self._ask_visible, self.panel_scroll = None, False, False, 0
            self._ask_seen = self._ask_width = 0
            self.ask_row, self._ask_moved, self._ask_shown = 0, False, False
        return self._ask

    def panel(self) -> _winboard.Panel | None:
        ask = self.current_ask()
        if not ask:
            return None
        root, job = self._root_of(ask), self.m._conv_job(ask.who, time.monotonic())
        title = chat.clean(f"{root.backend.name} #{root.n} · {job.group} asks: {ask.tool}")
        about = [*([f"reason: {ask.why}"] if ask.why else []), *(ask.detail() if ask.detail else [])]
        text = [*about, *([""] if about else []), *ask.body.split("\n")]
        choices = () if ask.question else ("Deny", "Approve" if ask.held else "Allow once")
        keys = "type the answer, Enter sends it   Esc interrupts" if ask.question else "↑/↓ to choose, then Enter"
        return _winboard.Panel(title, [_winboard._visible(x) for x in text], keys, len(self._asks_here()), choices, self.ask_row)

    def panel_drawn(self, first: int, stop: int, total: int, width: int) -> None:
        """The board drew these rows of `panel()`. The request counts as shown once every row was drawn, wrapped at one width."""
        self._ask_visible = self._ask_shown = True
        if self._ask_at is None:
            self._ask_at = time.monotonic()
        if width != self._ask_width:
            self._ask_seen, self._ask_width = 0, width
        if first <= self._ask_seen:
            self._ask_seen = max(self._ask_seen, stop)
        self._ask_end = self._ask_seen >= total

    def _allow(self) -> None:
        ask = self.current_ask()
        if not ask:
            return
        if ask.question:
            self.v.msg = "this is a question: type the answer and press Enter"
        elif not self._ask_visible or self._ask_at is None or time.monotonic() - self._ask_at < MIN_SHOWN:
            self.v.msg = "not allowed yet: the request has only just appeared, press Enter again"
        elif not self._ask_end:
            self.v.msg = "not allowed: scroll to the end of the request first (PgDn)"
        else:
            self._root_of(ask).answer(ask, True)

    def _deny(self) -> None:
        ask = self.current_ask()
        if ask and not self._ask_visible:  # in a narrow window another panel can have its place
            self.picker, self.hub.area = None, "input"
            self.v.msg = "not denied: the request was not on the screen, here it is"
        elif ask and (self._ask_at is None or time.monotonic() - self._ask_at < MIN_SHOWN):
            self.v.msg = "not denied yet: the request has only just appeared, press Enter again"
        elif ask:
            self._root_of(ask).answer(ask, False)

    # -- picker --

    def _pick_open(self) -> None:
        v, names = self.v, list(self.m.backends)
        convs = self.m.convs
        self._open_ids = [c.id for c in convs]
        cur = self._target()
        want = cur.backend.name if cur else v.target
        usable = [n for n in names if not self.m.backends[n].why]
        at = names.index(want if want in usable else usable[0] if usable else names[0])
        self.picker = Picker(
            platforms=[(n, self.m.backends[n].why) for n in names],
            platform=at,
            folder=v.cwd,
            open=[chat.clean(f"{'  ' if isinstance(c, Kid) else ''}{c.backend.name} #{c.n}: {c.title}") for c in convs],
        )
        self._pick_platform(at)

    def _tune(self) -> None:
        """Alt+P: model and effort of the conversation or role on the screen. It answers no request."""
        v = self.v
        if self.current_ask():
            v.msg = "a request waits: answer it first"
            return
        if self.hub.bound is not None and not v.chat:  # its row, or BINDING for it
            if self.hub.bound == _whub.ADD:
                v.msg = "Enter adds a Supervisor: Alt+P on its row then"
            elif sup := self.hub.bound_sup() or (None if self.hub.bound else self.supervisor()):
                self._tune_conv(sup)
            return
        if self.hub.chatting and not v.chat:
            job = self.selected()
            if job and job.conv:
                self._tune_conv(job.conv)
            elif job:
                v.msg = "its model cannot be set from here"
            else:
                self._tune_role(self.hub.kind)
            return
        job = None if v.chat else self.selected()
        if conv := self._target() if v.chat else job.conv if job else None:
            self._tune_conv(conv)
        elif v.chat or (job and v.sel):
            v.msg = "its model cannot be set from here"
        else:
            self._tune_new()

    def _tune_conv(self, conv: chat.Conv) -> None:
        v, root = self.v, conv.root if isinstance(conv, Kid) else cast(Live, conv)
        efforts = list(getattr(root.backend, "efforts", ()))
        if isinstance(conv, Kid) or not efforts:  # only where /model and /effort are commands
            v.msg = "not here: the model of a sub-agent is set by its lead" if isinstance(conv, Kid) else ""
            v.msg = v.msg or f"a {root.backend.name} conversation cannot change its model"
            return
        now, effort = _winboard.model_of(conv), conv.effort
        models = list(MODELS.get(root.backend.name, []))
        row = next((i for i, m in enumerate(models) if m in now), -1)
        if row < 0:
            models, row = [now, *models], 0
        efforts = ["default", *efforts]
        if effort and effort not in efforts:
            efforts.append(effort)
        at = efforts.index(effort or "default")

        def apply(new: int, level: int) -> None:
            sends = [f"/model {models[new]}"] if new != row else []  # it leaves the effort as it is
            if level != at:
                sends.append(f"/effort {efforts[level]}")
            self._set(root, sends)

        who = f"{root.backend.name} #{root.n}"
        self.picker = Picker(tab="tune", who=who, models=models, row=row, efforts=efforts, effort=at, apply=apply)

    def _set(self, root: Live, sends: list[str], quiet: bool = False) -> None:
        """`/model X` and `/effort Y` for that conversation, chosen outside its chat."""
        v = self.v
        if not sends or self._unusable(root.backend):
            return
        if why := self.refusal(root.id) or self._pane_has(root):
            v.msg = why
            return
        # no turn yet: set for its start, no process now. A kept one stays not started; so does one BINDING changes
        if root.supervisor and root.state == "new" and (quiet or root.kept):
            for text in sends:
                name, value = text[1:].split()
                cast(Any, root.backend).choose(root, name, "" if value == "default" else value)
            v.msg = f"{root.name}: set for its first message"
            return
        busy = root.state == "running"
        for text in sends:
            if not self.m.pool.send(root, text):
                v.msg = f"{root.backend.name} cannot take a message for it now"
                return
        v.msg = "queued: it is set when the running turn ends" if busy else ""

    def set_sup(self, sup: Live, name: str, value: str) -> None:
        """`model` or `effort` of a Supervisor, as BINDING chose it."""
        self._set(sup, [f"/{name} {value}"], quiet=True)

    def _tune_role(self, kind: str) -> None:
        """No conversation yet: model and effort of the role, saved as /team saves them."""
        own = self.hub.cfg[kind]
        models = _wteam.models(_wteam.platform(own), self.m.backends) or [str(own["model"])]
        row = models.index(own["model"]) if own["model"] in models else 0
        efforts = ["default", *_wteam.EFFORTS] if _wteam.platform(own) == "claude" else []
        at = efforts.index(own.get("effort", "default")) if efforts else 0

        def apply(new: int, level: int) -> None:
            more = {"effort": "" if level == 0 else efforts[level]} if level != at else {}
            if models[new] != self.hub.cfg[kind]["model"] or more:
                self.hub.change(kind, model=models[new], **more)

        who = f"new {_wrole.SHORT[kind]}"
        self.picker = Picker(tab="tune", who=who, models=models, row=row, efforts=efforts, effort=at, apply=apply)

    def _tune_new(self) -> None:
        """The next new conversation: what /start would set, and its effort where the platform has one."""
        v = self.v
        name = v.target if v.target in self.m.backends else next(iter(self.m.backends), "")
        be = self.m.backends.get(name)
        if not be:
            v.msg = "no platform to set a model for"
            return
        model, playbook = self.choice.get(name, ("", ""))
        if playbook == _wteam.NAME:
            self._tune_role(_wteam.CHIEF)
            return
        fn = getattr(be, "models", None)
        models = ["default", *(fn() if fn else MODELS.get(name, []))]
        model = model or (self.extra.get(name) or [""])[-1]
        if model and model not in models:
            models.append(model)

        efforts = ["default", *getattr(be, "efforts", ())] if getattr(be, "efforts", ()) else []
        row, at = models.index(model or "default"), efforts.index(self.efforts.get(name) or "default") if efforts else 0

        def apply(new: int, level: int) -> None:
            self.choice[name] = ("" if models[new] == "default" else models[new], playbook)
            self.efforts[name] = efforts[level] if level else ""

        who = f"new {name}"
        self.picker = Picker(tab="tune", who=who, models=models, row=row, efforts=efforts, effort=at, apply=apply)

    def _pick_platform(self, at: int) -> None:
        p = self.picker
        assert p
        p.platform = at
        name = p.platforms[at][0]
        be = self.m.backends[name]
        fn = getattr(be, "models", None)
        p.models = list(fn()) if fn else MODELS.get(name, [])
        p.model = self.choice.get(name, ("", ""))[0]
        p.playbooks, p.playbook = [""], 0
        if name != "claude":  # the other CLIs cannot follow one yet; the one entry says why
            p.playbooks = ["none (claude only)"]
        else:
            try:
                p.playbooks += [*importlib.import_module("agent_system.observe._wplaybook").PLAYBOOKS, _wteam.NAME]
            except ImportError:
                pass

    def _pick_key(self, k: str) -> None:
        p = self.picker
        assert p
        if self._dir_key(k):
            return
        if k == "ESC":
            self.picker = None
        elif p.tab == "tune":
            if k in ("UP", "DOWN"):
                p.row = max(0, min(len(p.models) - 1, p.row + (1 if k == "DOWN" else -1)))
            elif k in ("LEFT", "RIGHT") and p.efforts:
                p.effort = max(0, min(len(p.efforts) - 1, p.effort + (1 if k == "RIGHT" else -1)))
            elif k == "ENTER":
                self.picker = None
                p.apply(p.row, p.effort)
        elif p.tab in ("add", "rename"):
            if k in ("BACKSPACE", "CLEAR", "WORD"):
                p.folder = p.folder[:-1] if k == "BACKSPACE" else ""
            elif k == "ENTER":
                self._sup_form_enter()
        elif p.field < 0:  # its two tabs
            if k in ("LEFT", "RIGHT"):
                p.tab = "switch" if p.tab == "new" else "new"
            elif k in ("DOWN", "ENTER"):
                p.field = 0
        elif k in ("UP", "DOWN"):
            step = -1 if k == "UP" else 1
            if k == "UP" and not (p.row if p.tab == "switch" else p.field):
                p.field = -1
            elif p.tab == "switch":
                p.row = max(0, min(len(p.open) - 1, p.row + step))
            else:
                p.field = min(3, p.field + step)
        elif k in ("LEFT", "RIGHT") and p.tab == "new":
            step = -1 if k == "LEFT" else 1
            if p.field == 0:
                usable = [i for i, (_, why) in enumerate(p.platforms) if not why]
                if usable:
                    self._pick_platform(usable[(usable.index(p.platform) + step) % len(usable) if p.platform in usable else 0])
            elif p.field == 1:
                ring = ["", *p.models]
                p.model = ring[(ring.index(p.model) + step) % len(ring)] if p.model in ring else ""
            elif p.field == 3:
                p.playbook = (p.playbook + step) % len(p.playbooks)
        elif k in ("BACKSPACE", "CLEAR", "WORD") and p.tab == "new" and p.field in (1, 2):
            name = "model" if p.field == 1 else "folder"
            setattr(p, name, getattr(p, name)[:-1] if k == "BACKSPACE" else "")
        elif k == "ENTER":
            self._pick_enter()

    def _pick_enter(self) -> None:
        p, v = self.picker, self.v
        assert p
        if p.tab == "switch":
            if p.open:
                self.picker = None
                self.enter(self._open_ids[p.row])
            return
        name, why = p.platforms[p.platform]
        folder = os.path.abspath(os.path.join(v.cwd, os.path.expanduser(p.folder.strip() or "~")))
        if why:
            v.msg = f"{name} is unavailable: {why}"
        elif not os.path.isdir(folder):
            v.msg = f"no such directory: {folder}"
        else:
            self.choice[name] = (p.model.strip(), p.playbooks[p.playbook] if name == "claude" else "")
            self.enter("")
            v.cwd, v.target, v.sel, v.scroll = folder, name, None, 0
            self.picker, self.hub.area = None, "input"
            v.msg = f"type the first message for the new {name} conversation"

    # -- "/" and "@" completion --

    def _commands(self) -> dict[str, str]:
        """What "/" offers: the commands of the CLI, and those of the hub, which give way when a name is taken."""
        theirs = self._theirs()
        return {**theirs, **{f"hub-{n}" if n in theirs else n: f"hub: {what}" for n, (what, _) in self._mine().items()}}

    def _theirs(self) -> dict[str, str]:
        """Those of the target: what its CLI reported, and what only the CLI's own window has."""
        c = self._target()
        root = c.root if isinstance(c, Kid) else cast("Live | None", c)
        name = root.backend.name if root else "claude" if self._elsewhere() else self.v.target
        known = (root.commands if root and root.commands else None) or self.known.get(name, {})
        be = self.m.backends.get(name) or next(iter(self.m.backends.values()), None)
        where = "takes this terminal" if sys.platform == "win32" else "opens here"  # no pty in the stdlib of Windows
        opens = {n: f"{be.name} {where}: {h}" for n, h in getattr(be, "opens", {}).items()} if be else {}
        own = getattr(be, "own", {})  # /model is ours: it is there before the CLI has reported anything
        out = {**opens, **{n: own[n] for n in ("model", "effort") if n in own}, **known}
        if self._in_supervisor():
            out.pop("cd", None)  # there it binds the Supervisor, so it is always ours
        return out

    def _agents(self, typed: str) -> list[tuple[str, str]]:
        """(`role: title`, id) of the sub-agents of this session, to name one in a message; in Flow a new one of each platform."""
        clock, out, c = time.monotonic(), [], self._target() if self.v.chat else None
        root = c.root if isinstance(c, Kid) else cast("Live | None", c)
        for c in reversed(root.kids.values() if root else ()):
            job = self.m._conv_job(c, clock)
            name = chat.clip(self.m.scrub(f"{_winboard.team(job, True)}: {job.description or job.platform}"), 60)
            if typed.lower() in name.lower():
                out.append((name, c.id))
        new = [(f"{n}: new conversation", n) for n, be in self.m.backends.items() if not be.why and n.startswith(typed.lower())]
        return new if not self.v.chat else out[:5]

    def _names(self, typed: str) -> list[str]:
        c = self._target()
        folder = c.cwd if c else self.m.info.get(self.v.target, {}).get("cwd") or self.v.cwd
        names = self._files.get(folder)
        if self._found[0] is not names or self._found[1] != typed:
            self._found = (names, typed, _wfiles.match(names, typed, 30))
        return self._found[2]

    def _complete_at(self, at: tuple[int, int, str]) -> None:
        """Put the chosen name in."""
        v, (typed, agents, names) = self.v, self._drawn
        if typed != at[2]:  # nothing was drawn for this text yet
            agents, names = self._agents(at[2]), self._names(at[2])
        row = min(self.comp_row, len(agents) + len(names) - 1)
        if row >= len(agents):
            path = names[row - len(agents)]
            v.buf, v.pos = _wfiles.insert(v.buf, at[:2], path)
            c = self._target()
            be = self.m.backends.get(c.backend.name if c else v.target)
            if be and not getattr(be, "expands", True):  # plain text to this CLI: the agent opens the file itself
                v.buf, v.pos = v.buf[: at[0]] + v.buf[at[0] + 1 :], v.pos - 1
        else:
            name, to = agents[row]
            if to in self.m.backends and not v.chat:
                v.buf, v.pos, v.target = v.buf[: at[0]] + v.buf[at[1] :].removeprefix(" "), at[0], to
                v.sel = None
            else:
                v.buf, v.pos = _wfiles.insert(v.buf, at[:2], name)

    def completion(self) -> list[tuple[str, str]]:
        """The rows of the list: commands without their "/", agents and files with their "@"."""
        buf = self.v.buf
        if folders := self._dir_list():
            return [(chat.clean(n), "") for n in folders]
        if buf == self._closed or self.picker:
            return []
        at = _wfiles.token(buf, self.v.pos)
        if at:
            typed, agents, names = self._drawn
            if typed != at[2]:
                agents, names = self._agents(at[2]), self._names(at[2])
            return [(f"@{name}", "name it in the message" if self.v.chat else "the next message starts it") for name, _ in agents] + [
                (f"@{chat.clean(n)}", "") for n in names
            ]
        if not buf.startswith("/") or any(c.isspace() for c in buf):
            return []
        cmds = self._commands()
        typed = buf[1:].lower()
        # without a letter those of the hub come first: nothing else on the screen names them
        hits = sorted(
            (n for n in cmds if typed in n.lower()),
            key=lambda n: (not n.lower().startswith(typed), not typed and not cmds[n].startswith("hub: "), n),
        )
        return [(chat.clean(n), chat.clean(cmds[n][:200])) for n in hits]

    def _dir_list(self) -> list[str]:
        """The folders Tab offers, as long as the text is the one they were looked up for."""
        p, d = self.picker, self._dirs
        return d[3] if d and d[0] is p and d[1] == (p.folder if p else self.v.buf) else []

    def _set_path(self, text: str) -> None:
        if self.picker:
            self.picker.folder = text
        else:
            self.v.buf, self.v.pos = text, len(text)

    def _dir_key(self, k: str) -> bool:
        """Tab on the folder of `/cd` or of the form, and the keys of the list it shows. False: the key is not for this."""
        p, v = self.picker, self.v
        if folders := self._dir_list():
            assert self._dirs
            row = max(0, min(self.comp_row, len(folders) - 1))
            if k in ("UP", "DOWN"):
                self.comp_row = max(0, min(len(folders) - 1, row + (1 if k == "DOWN" else -1)))
            elif k in ("TAB", "RIGHT") or (k == "ENTER" and (p or not self.current_ask())):
                self._set_path(self._dirs[2] + folders[row])
                self._dirs, self.comp_row = None, 0
            elif k == "ESC":
                self._dirs = None
            else:
                return False
            return True
        if k != "TAB":
            return False
        if p:
            if p.tab not in ("new", "add") or p.field != 2:
                return False
            text, at = p.folder, 0
        else:
            m = re.match(r"/(hub-)?cd\s+", v.buf)
            if not m or (not m[1] and "cd" in self._theirs()):
                return False
            text, at = v.buf, m.end()
        sup = None if p else self._in_supervisor()
        new, head, folders = _wfiles.dirs(sup.project if sup else v.cwd, text[at:])
        if not folders and new == text[at:]:
            v.msg = "no folder starts like that"
        self._set_path(text[:at] + new)
        self._dirs, self.comp_row = (p, text[:at] + new, text[:at] + head, folders), 0
        return True

    def mark_hit(self, hits: list[tuple[str, str]]) -> bool:
        """Keep the mark on its entry when others come into the list; False if that entry is gone."""
        names, (buf, name) = [n for n, _ in hits], self._comp_name
        row = min(self.comp_row, len(names) - 1)
        same = buf != self.v.buf or names[row] == name
        self.comp_row = row if same or name not in names else names.index(name)
        self._comp_name = self.v.buf, names[self.comp_row]
        return same or name in names

    def _complete_key(self, k: str) -> bool:
        v, hits = self.v, self.completion()
        if not self.mark_hit(hits) and k in ("ENTER", "TAB", "RIGHT"):
            v.msg = "the list has just changed: choose again"
            return True
        if k in ("UP", "DOWN"):
            self.comp_row = max(0, min(len(hits) - 1, self.comp_row + (1 if k == "DOWN" else -1)))
            self._comp_name = v.buf, hits[self.comp_row][0]
        elif k == "TAB" or (k == "RIGHT" and v.pos == len(v.buf)):
            at = _wfiles.token(v.buf, v.pos)
            if at:
                self._complete_at(at)
            else:
                v.buf = f"/{hits[min(self.comp_row, len(hits) - 1)][0]} "
                v.pos = len(v.buf)
            self.comp_row = 0
        elif k == "ENTER" and not self.current_ask():
            at = _wfiles.token(v.buf, v.pos)
            name = hits[min(self.comp_row, len(hits) - 1)][0]
            if at:
                self._complete_at(at)
            else:  # the marked command is run, as claude does; one that only has the typed letters inside is just put in
                runs = name.lower().startswith(v.buf[1:].lower()) and (name.removeprefix("hub-") != "cd" or name in self._theirs())
                v.buf = f"/{name}" + ("" if runs else " ")
                v.pos = len(v.buf)
                if not v.buf.endswith(" "):
                    self.send()
            self.comp_row = 0
        elif k == "ESC":
            self._closed = v.buf
        else:
            return False
        return True

    # -- sending --

    def send(self) -> None:
        v, text = self.v, self.v.buf.strip()
        if not text:
            return
        if text in ("/model", "/effort"):  # as in Claude Code: the picker of Alt+P
            job = self.selected() if self.in_role_view() else None
            conv = job.conv if job else self._target()
            has = text == "/model" or not conv or bool(getattr(conv.backend, "efforts", ()))  # no conversation: no process
            if has and not self.one_brief(conv):  # else `_say` says why, and the text stays
                self._drop_text()
                self._tune()
                return
        if self._run_own(text):
            return
        if self.open:  # the loop starts that CLI right after these keys: a second process now would share its session
            v.msg = "a CLI is just being opened: press Enter again when it has ended"
            return
        if m := _AT.match(text):
            name = m[1].lower()
            kind = _AT_SHORT.get(name) or _wrole._alias(name) or (name if name in _wrole.TEAM else "")
            if kind:
                self._route(kind, m[2], text[m.end() :].strip())
                return
        if self.in_role_view():  # the view of one role: it is for what is on the screen
            if job := self.selected():
                self._to_shown(job, text)
            else:
                self._fresh(self.hub.kind, text)
            return
        conv = self._target() or self._open_conversation()
        if conv:
            self._say(conv, text)

    def _route(self, kind: str, n: str | None, text: str) -> None:
        """Send the text to the newest conversation of that role, or #n of it; with none and no number, start one.
        What is refused stays in the input."""
        v, hub, clock = self.v, self.hub, time.monotonic()
        heading = _wrole.TEAM[kind][0]  # the number is compared as text: no int() of what was typed
        word = f"@{_wrole.SHORT[kind]}" + (f"#{n}" if n else "")
        if not text:
            v.msg = f"nothing sent: type the message after {word}"
            return
        found = [
            c
            for c in self.m.convs
            if self.m._conv_job(c, clock).group == heading and (not n or n.lstrip("0") == str(cast(Live, getattr(c, "root", c)).n))
        ]
        if found:
            open_ = [c for c in found if not self.refusal(c.id)]
            if not open_:
                v.msg = f"not sent to {word}: {self.refusal(found[-1].id)}"
                return
            self._say(open_[-1], text)
        elif n:
            v.msg = f"not sent: there is no {word}"
            return
        else:
            self._fresh(kind, text)
        if not v.buf:
            hub.role = _whub.KINDS.index(kind)  # else a view of one role may hide the conversation

    def in_role_view(self) -> bool:
        """The chat of one role is on the screen, not a session: the box writes to what it shows."""
        return self.hub.chatting and not self.v.chat

    def _to_shown(self, job: Job, text: str) -> None:
        """Send the text to the conversation that the view of a role shows. What is refused stays in the input."""
        v = self.v
        if conv := next((c for c in self.m.convs if c.id == job.id), None):
            self._say(conv, text)
            return
        why = self.hub._no_resend(job) or ("its own box holds a draft: Enter opens it" if job.id in self.drafts else "")
        if why:
            v.msg = f"not sent: {why}"
            return
        typed = v.buf, v.pos
        v.buf, v.pos = "", 0
        self.enter(job.id)  # a session from elsewhere that takes text: it is resumed
        v.buf, v.pos = typed
        self.send()

    def _fresh(self, kind: str, text: str) -> None:
        """Start a new conversation of that role and send it the text. If none starts, the input stays as it is."""
        v, hub = self.v, self.hub
        typed, role = (v.buf, v.pos), hub.role
        v.buf, v.pos, hub.role = "", 0, _whub.KINDS.index(kind)  # starting it must not take the text along as a draft
        started = hub.start_role()
        v.buf, v.pos = typed
        if not started:
            hub.role = role
            return
        if kind == _wteam.CHIEF:  # the team starts with its first message, from no chat
            v.chat = False
        conv = self._target() or self._open_conversation()
        if conv:
            self._say(conv, text)

    def start_cos(self, cwd: str) -> Live | None:
        """A Chief of Staff in that folder with nothing said to it, for an approved brief; the screen and the folder of new
        conversations stay as they are. None = none started, and the status line says why."""
        v = self.v
        be = cast(Driver, self.m.backends.get("claude"))
        if not be or be.why:
            v.msg = f"claude is not available: {be.why if be else 'not installed'}"
            return None
        chat_, target, was = v.chat, v.target, v.cwd
        if chat_:
            self.enter("")
        v.cwd = cwd  # what starts a conversation reads it
        try:
            conv = self._open_conversation() if self.hub.start_team() else None
        finally:
            v.cwd = was
        if conv:
            self.m.roots.append(conv)
        if chat_:
            self.enter(target)
        return conv

    def _say(self, conv: chat.Conv, text: str) -> None:
        """Send the text to that conversation; the input, which may hold more than the text, is emptied if it went."""
        v = self.v
        if why := self.one_brief(conv):  # also a command: it would open the CLI of its lead
            v.msg = f"not sent: {why}"
            return
        root = conv.root if isinstance(conv, Kid) else cast(Live, conv)
        if root.supervisor and root.closing:
            v.msg = f"not sent: {root.name} is closed. /supervisor new opens another"
            return
        if root.look():
            v.msg = f"not sent: folder not found: {chat.clean(root.project)}"
            return
        m = _SLASH.match(text)
        if m and isinstance(conv, Kid) and m[1] in root.backend.own:  # relayed, it would be plain text to the lead
            v.msg = f"nothing sent: /{m[1]} is for the main conversation, {root.backend.name} #{root.n}, not for a sub-agent"
            return
        if root is self._pending:
            v.msg = "it is being opened in its own CLI"
            return
        if self._unusable(root.backend):
            return
        if m and m[1] not in (root.commands or self.known.get(root.backend.name, {})) and m[1] in root.backend.opens:
            self._open_window(root, m[1])
            return
        if why := self._pane_has(root):
            v.msg = why
            return
        busy = root.state == "running"
        sent = root.tell(conv, text) if isinstance(conv, Kid) else self.m.pool.send(root, text)
        if not sent:
            v.msg = f"{root.backend.name} cannot take a message for it now"
            return
        if root not in self.m.roots:
            self.m.roots.append(root)
        if busy and root.waiting:
            v.msg = "queued: it is sent when the running turn ends"
        self.hist.append(v.buf)
        self.hidx = len(self.hist)
        v.buf, v.pos, v.scroll = "", 0, 0
        if not v.chat or v.target != conv.id:
            self.enter(conv.id)

    def _unusable(self, be: chat.Backend) -> bool:
        """Say why nothing can be sent. While the CLI is still being checked, right after the start, Enter is only put off."""
        if be.why == "checking":
            self._early = be, self.v.target, self.v.buf
            self.v.msg = f"checking {be.name}: this is sent as soon as it answers"
        elif be.why:
            self.v.msg = f"{be.name} is unavailable: {be.why}"
        return bool(be.why)

    def _send_early(self) -> bool:
        """Do an Enter that came before the check of the CLI was over. What comes up meanwhile ends the wait."""
        if not self._early:
            return False
        be, *then = self._early
        busy = (
            self.picker
            or self.team
            or self.focus
            or self.hub.small
            or self.hub.area != "input"
            or self.hub.gate
            or self.confirm
            or self._asks()
        )
        if busy or then != [self.v.target, self.v.buf]:
            self._early = None
            left = self.v.buf or self.drafts.get("")
            self.v.msg = "not sent: something changed since. Press Enter again" if left else ""
        elif be.why == "checking":
            return False
        else:
            self._early, self.v.msg = None, ""
            self.send()
        return True

    def _new_args(self, name: str, model: str) -> list[str]:
        """Arguments for a new conversation of that backend, by what was picked for it."""
        extra = ["--model", model] if model else list(self.extra.get(name, []))
        return extra + (["--effort", self.efforts[name]] if self.efforts.get(name) else [])

    def _open_conversation(self) -> Live | None:
        """A new conversation of the target backend, or one that resumes the selected session; None = not possible."""
        v = self.v
        if self._elsewhere():
            own = self._own(self._session(v.target))
            if own:
                return own
            if self._post(v.target, v.buf.strip()):
                return None
            why, sid, cwd = got = self._check(v.target)  # not the cached answer: a second process must never start
            self._resume[v.target] = (time.monotonic(), got)
            if why:
                v.msg = f"not sent: {self.refusal(v.target)}"
                return None
            old = self._own(sid)
            if old:
                return old
            main = next((j for j in self.m.jobs() if j.id == f"main:{sid}"), None)
            t, (role, team) = self.m.transcript(main), self._role(main)
            be = cast(Driver, self.m.backends["claude"])
            extra = _wteam.solo_args(team, role) if team else list(self.extra.get(be.name, []))
            extra += [] if role else _wteam.sleepers(sid)
            conv = Live(self.m.number(), be, cwd, extra, self.m.conv_event, sid=sid)
            conv.duty = _wteam.duty(team, role) if team else None
            if t:
                from agent_system.observe import _wtrans

                _wtrans.hand_over(t, conv)
            return conv
        name = v.target if v.target in self.m.backends else next(iter(self.m.backends))
        be = cast(Driver, self.m.backends[name])
        if self._unusable(be):
            return None
        model, playbook = self.choice.get(name, ("", ""))
        extra = self._new_args(name, model)
        bad = ""
        if playbook == _wteam.NAME:
            cfg, bad, seen = _wteam.read()
            if bad or seen != self.hub.seen:  # another team than the one BINDING shows
                v.msg = f"nothing sent: {bad or 'team.json changed on disk'}; /team opens the team"
                return None
            cfg, bad = _wteam.apart(cfg, v.cwd)
            args = _wteam.launch_args(cfg, self.m.pool.file(v.cwd))
            if not args:
                v.msg = "every role of the team is off: /team opens it"
                return None
            extra = args if "--model" in args else extra + args
            self.choice[name] = (model, "")
        elif playbook:
            try:
                extra += importlib.import_module("agent_system.observe._wplaybook").launch_args(playbook)
            except (ImportError, KeyError, OSError) as e:
                v.msg = f"the playbook cannot be used: {e}"
                return None
            self.choice[name] = (model, "")
        conv = Live(self.m.number(), be, v.cwd, extra, self.m.conv_event)
        conv.team = playbook == _wteam.NAME
        conv.away = _wteam.away(cfg) if conv.team else {}
        conv.trees = conv.team and any(own.get("worktree") for own in cfg.values())
        conv.egg = _wteam.egg(cfg) if conv.team else None
        conv.playbook = "" if conv.team else playbook
        v.msg = ". ".join(x for x in (_wteam.no_shell(cfg) if conv.team else "", bad) if x)
        return conv

    def sup_of(self, folder: str) -> Live | None:
        """The open Supervisor of that project folder."""
        here = _wpool.where(folder, True)
        return next((s for s in _whub.open_sups(self) if _wpool.where(s.project, True) == here), None)

    def supervisor(self, folder: str = "") -> Live | None:
        """The one of that project folder, else the last used, else the first; one that is kept and not started is never taken
        for another folder. Else that of the folder of the window, made if there is none. No process starts before its first
        message. None = it cannot be, and the status line says why."""
        if folder and (own := self.sup_of(folder)):
            return own
        if sups := [s for s in _whub.open_sups(self) if not s.unstarted]:
            return cast(Live, next((s for s in sups if s.tag == self.last_sup), sups[0]))
        return self.sup_of(self.v.cwd) or self.add_supervisor(self.v.cwd)

    def restore_sups(self) -> None:
        """The Supervisors of the last time, none of them started. The one of the folder of the window is the marked one."""
        entries, said = _wsupers.load()
        was = self.v.msg
        for e in entries:  # no look at their folders: one on a hung mount must not hold up the start
            if any(os.path.normcase(s.project) == os.path.normcase(e["folder"]) for s in _whub.open_sups(self)):
                said.append(f"{chat.clean(e['folder'])} has two Supervisors in supervisors.json: the first one is taken")
            elif sup := self.add_supervisor(e["folder"], e["name"], e):
                sup.renamed = e["renamed"] and bool(chat.clean(e["name"]).strip())
                _wpool.take_as_said(e["folder"])
            else:
                said.append(self.v.msg)
                break
        here = _wpool.where(self.v.cwd)
        if sup := next((s for s in _whub.open_sups(self) if _wpool.where(s.project) == here), None):
            self.last_sup = sup.tag
        self.v.msg = "; ".join(said) or was

    def add_supervisor(self, folder: str, name: str = "", kept: Mapping[str, str] | None = None) -> Live | None:
        """A new Supervisor for that project folder; if the folder has one, that one. The status line says which it was.
        `kept` is its entry of the last time: its model and effort, and nothing is written."""
        if kept is None and (old := self.sup_of(folder)):
            self.v.msg = f"{old.name} has the folder {folder} already: that one is opened"
            return old
        if kept is None and (why := self.hub.no_claude):  # at the start it is still being checked
            self.v.msg = f"claude is not available: {why}"
            return None
        cwd = os.path.join(os.path.dirname(_wteam.path()), "supervisor")
        try:
            os.makedirs(cwd, mode=0o700, exist_ok=True)
            if os.path.islink(cwd):
                self.v.msg = f"no Supervisor: {cwd} has to be an empty folder, not a link"
                return None
            if found := sorted(os.listdir(cwd)):
                self.v.msg = f"no Supervisor: remove {chat.clean(found[0])} from {cwd}, it has to be an empty folder"
                return None
        except OSError as e:
            self.v.msg = f"no Supervisor, {cwd}: {e.strerror}"
            return None
        choice = _wteam.chosen() if kept is None else {k: kept[k] for k in ("model", "effort")}
        args = [*_wsuper.ARGS, *_wteam.flags(choice)]  # shown, and passed at each start of this window
        def inside(a: str, b: str) -> bool:
            return a.startswith(b.rstrip(os.sep) + os.sep)

        near = None
        if kept is None:
            new = _whub._place(folder)
            sups = [(s, _whub._place(s.project)) for s in _whub.open_sups(self)]
            near = next((s for s, old in sups if inside(new, old) or inside(old, new)), None)
        name = name if chat.clean(name).strip() else ""
        sup = Live(self.m.number(), cast(Driver, self.m.backends["claude"]), cwd, args, self.m.conv_event)
        sup.supervisor, sup.project, sup.renamed, sup.kept = True, folder, bool(name), kept is not None
        sup.name = self._free_name(name or os.path.basename(folder) or folder)
        self.m.roots.append(sup)
        if near:
            self.v.msg = f"added {sup.name}. Its folder and that of {near.name} lie one inside the other"
        if kept is None and (why := _wsupers.remember(sup)):
            self.v.msg = why
        return sup

    def _free_name(self, name: str, mine: Live | None = None) -> str:
        """At most 24 columns, no name of a command, and unlike that of another: else with a number after it."""
        name = _winboard._cut(chat.clean(name).strip(), 24)
        taken = {"help", "new", "close"} | {s.name.casefold() for s in _whub.open_sups(self) if s is not mine}
        out, n = name, 1
        while out.casefold() in taken:
            n += 1
            out = f"{_winboard._cut(name, 23 - len(str(n)))} {n}"
        return out

    def rename_sup(self, sup: Live, name: str) -> bool:
        name, was = chat.clean(name).strip(), f"Supervisor {sup.name} · "
        if not name:
            self.v.msg = f"usage: /rename NAME. It is {sup.name} now"
        elif name.casefold() in ("help", "new", "close"):
            self.v.msg = "help, new and close are commands: choose another name"
        else:
            sup.name, sup.renamed = self._free_name(name, sup), True
            for ask in sup.asks:  # a box that waits must not name it as another one may be named now
                ask.why = ask.why.replace(was, f"Supervisor {sup.name} · ", 1)
            self.v.msg = _wsupers.remember(sup) or f"renamed: {sup.name}"
            return True
        return False

    def add_form(self) -> None:
        self.picker = Picker(tab="add", field=2, folder=self.v.cwd)

    def rename_form(self, sup: Live) -> None:
        self.picker = Picker(tab="rename", field=2, folder=sup.name, who=sup.tag)

    def _sup_form_enter(self) -> None:
        p, v = self.picker, self.v
        assert p
        if p.tab == "rename":
            sup = next((s for s in _whub.open_sups(self) if s.tag == p.who), None)
            if not sup or self.rename_sup(sup, p.folder):
                self.picker = None
            return
        folder = os.path.abspath(os.path.join(v.cwd, os.path.expanduser(p.folder.strip() or "~")))
        if not os.path.isdir(folder):
            v.msg = f"no such directory: {folder}"
            return
        self.picker = None
        if sup := self.add_supervisor(folder):
            said = v.msg
            self.hub.show_sup(sup)
            v.msg = said or v.msg

    def _supervisor_command(self, arg: str) -> None:
        """`/supervisor new [NAME]`, `close`, `help` or the name of one."""
        v, word, rest = self.v, arg.split()[0], chat.clean(arg.partition(" ")[2]).strip()
        if arg == "help":
            self.telegram_help()
        elif word == "new":
            if rest.casefold() in ("help", "new", "close"):
                v.msg = "help, new and close are commands: choose another name"
            elif sup := self.add_supervisor(v.cwd, rest):
                said = v.msg
                self.hub.show_sup(sup)
                v.msg = said or v.msg
        elif arg == "close":
            if sup := self._in_supervisor() or self.hub.sup_marked():
                self.close_sup(sup)
            else:
                v.msg = "no Supervisor is marked or open"
        elif sup := next((s for s in _whub.open_sups(self) if s.name.casefold() == arg.casefold()), None):
            self.hub.show_sup(sup)
        else:
            v.msg = f"no Supervisor {arg}. /supervisor new {arg} adds one"

    def close_sup(self, sup: Live) -> None:
        """End that Supervisor and no other. With a brief that waits, asked or not yet, the user is asked first."""
        if not (any(a.held for a in sup.asks) or self.m.pool.unnamed(sup) or self.m.pool.waits_of(sup)):
            self._end_sup(sup)
            return

        def run() -> None:
            for ask in [a for a in sup.asks if a.held]:
                sup.answer(ask, False)  # as Deny: nothing is sent
            for w in self.m.pool.waits_of(sup):
                self.m.pool.take_back(self, w)
            self.m.pool._offers = [o for o in self.m.pool._offers if o[0] is not sup]
            self._end_sup(sup)

        self.confirm = _whub.Confirm(
            [f"Close {sup.name}? A brief of it waits for your answer.", "Closing denies that brief: nothing is sent."],
            "Close",
            "kept open",
            lambda: not sup.closing,
            run,
            self._asks(),
            keep="Keep it open",
        )

    def _end_sup(self, sup: Live) -> None:
        v = self.v
        if v.chat and v.target == sup.id:
            self.enter("")
        if draft := self.drafts.pop(sup.id, None):  # unsent text of its chat: Up brings it back
            self.hist.append(draft[0])
            self.hidx = len(self.hist)
        sup.quit()  # its process ends; `closing`: none is started again
        if not (sup.proc or sup.sid) and _whub.blank(sup):  # nothing to read later
            self.m.roots.remove(sup)
            self.m.gone += 1
            if v.sel == sup.id:
                v.sel = None
        self.hub.sup_at = _whub.ADD  # not the next one: a key that is held would close that too
        v.msg = _wsupers.forget(sup.project) or f"closed: {sup.name}"

    # -- messages to background sessions --

    def _post(self, row: str, text: str) -> bool:
        """Put a message for that row's background session on its way; False if it is none. What is refused stays in the input."""
        v, sid = self.v, self._session(row)
        why, job, cwd = self._look_running(row)  # not the cached answer
        if not job and not why:
            why, job, cwd = self._look_ended(row)
        if not job:
            return False
        from agent_system.observe import _wtrans

        self.m.waits = _wtrans.waiting()
        text = "".join(c for c in text if top.typed(c) or c in "\n\t")  # nothing in it may end the paste
        old = self.posts.get(sid.lower())
        if why := self.refusal(row):
            v.msg = f"not sent: {why}"
        elif text[:1] in ("/", "!", "&"):
            v.msg = f"not sent: at the start of a message {text[0]} is a command of claude. /open takes you to its screen for that"
        elif old and old.pane:
            v.msg = "not sent: the message before it is just being typed there. Press Enter again in a moment"
        elif text:
            from agent_system.observe import _wpost

            if old:
                old.text += f"\n\n{text}"
            else:
                self.posts[sid.lower()] = _wpost.Post(row, sid, job, cwd, text)
            self._drop_text()
            v.scroll = 0
        return True

    def _post_here(self) -> Any:
        """The message on its way to the session on the screen, or None."""
        return self.posts.get(self._session(self.v.target).lower()) if self.v.chat else None

    def _posts(self) -> bool:
        """Bring the messages forward. What was not delivered comes back into the input."""
        v, changed = self.v, False
        for sid, post in list(self.posts.items()):
            if self.pane and self.pane_sid.lower() == sid:  # the user is in it
                continue
            why = post.pump()
            if why is None:
                continue
            del self.posts[sid]
            changed = True
            self._resume.clear()
            if why:
                self._give_back(post)
                v.msg = f"not sent: {why}. /open shows it" if not post.entered else f"perhaps not sent: {why}. /open shows it"
        return changed

    def _give_back(self, post: Any) -> None:
        v = self.v
        if post.entered:  # Up has it: in the input it would soon be sent twice
            return
        if v.chat and v.target == post.row:
            if not v.buf:
                v.buf, v.pos = post.text, len(post.text)
        else:
            self.drafts.setdefault(post.row, (post.text, len(post.text)))

    # -- the real CLI --

    def start_pane(self, h: int, w: int) -> None:
        """Run what `open` names inside the right pane."""
        from agent_system.observe import _wpane

        assert self.open and not self.pane
        (argv, cwd, env), self.open = self.open, None
        self.pane_hint = self.why or argv[0]
        try:
            self.pane = _wpane.Pane(argv, cwd, env, *_winboard.pane_box(h, w)[2:])
        except OSError as e:
            self._opened, self.attached, self.why, self.v.msg = None, False, "", f"cannot start {argv[0]}: {e.strerror}"
            return
        self.focus, self.v.msg = True, ""

    def _end_pane(self) -> None:
        self.pane.stop(EXIT_SECS)
        self.focus = False

    def _pane_gone(self) -> None:
        pane, self.pane, conv = self.pane, None, self._opened
        name, failed = self.pane_hint.split(" ")[0], bool(pane.proc.returncode and not pane.stop_at)
        if self.focus and self.attached:
            self._to_list()
        elif self.focus:  # tab 2 showed it; what is left of it is in the conversation
            self.focus, self.hub.tab, self.v.chat = False, 0, True
        self.returned([])
        self.v.msg = f"{name} in the pane has ended"
        if failed:
            self.v.msg = f"{name} ended with an error: {_whub._line(pane.screen.said())}"
        if conv and not pane.stop_at and (failed or _whub.blank(conv)):  # its last words were on a screen that is gone now
            rows = ("".join(t for t, _ in pane.screen.runs(y)).rstrip() for y in range(pane.screen.rows))
            for ln in _whub.mask_lines("\n".join(filter(None, rows)))[-LAST_WORDS:]:
                conv.add(chat.Item("note", ln, status="fail" if failed else ""))
        if conv and failed:
            conv.state, conv.error = "failed", self.v.msg
        if self.attached and not failed:
            runs = self._look_running(self.pane_job)[1]
            self.v.msg = "you left the session: it keeps running, /open opens it again" if runs else "the session has ended"
        then, self._next, self.attached = self._next, None, False
        if then:
            then()

    def _to_list(self) -> None:
        """From an attached session back to its row in Flow."""
        self.enter("")
        self._select(self.pane_job)

    def _in_pane(self, job_id: str) -> bool:
        """A CLI is open in the pane: go to it if it is this one's, else say so."""
        if self.pane and self.pane_job == job_id and not self.pane.stop_at:
            self.focus = True
        elif self.pane:
            self.v.msg = f"{self.pane_hint.split(' ')[0]} is still open in another conversation: end it there with /stop first"
        return bool(self.pane)

    def open_cli(self) -> None:
        v, job = self.v, self.selected()
        if job and not (self.attached and self.pane_job != job.id) and self._in_pane(job.id):
            return
        if self._pending or self.open:
            v.msg = "another CLI is just being opened: try again in a moment"
            return
        root = self._conv()
        if self.aimed():
            self.hub.open(self.aimed())
        elif root:
            if why := self.one_brief(job.conv if job else None):
                v.msg = f"view only: {why}"
            elif root.busy:
                v.msg = "still running: stop it with Esc before opening it in the real CLI"
            elif not root.sid and not _whub.blank(root):
                v.msg = "this conversation has no session id: Enter in PLATFORMS opens a new one"
            else:
                self._open_window(root, "")
        elif not job:
            v.msg = "nothing is selected. Enter in PLATFORMS opens a platform"
        elif not self.attach(job.id) and not self._in_pane(job.id):
            why, sid, cwd = self._check(job.id)  # not the cached answer
            if why:
                v.msg = why
            else:
                role, team = self._role(next((j for j in self.m.jobs() if j.id == f"main:{sid}"), None))
                argv = cast(Driver, self.m.backends["claude"]).interactive(sid)
                more = _wteam.solo_args(team, role) if team else [] if role else _wteam.sleepers(sid)
                self.open = (argv + more, cwd, chat.child_env())
                self.why = f"claude without the limits of its role from BINDING ({role})" if role and not team else ""
                self.pane_job, self.pane_sid = self._lead(job.id), sid
                if not v.chat:
                    self.enter(self.pane_job)

    def aimed(self) -> str:
        """The platform that /open opens: the marked one, or without a selection that of the text box. "" = it is for the agent on show."""
        if self.hub.area == "platforms":
            return self.hub.scan.rows[self.hub.platform].name
        t, job = self.v.target, self.selected()
        if self.v.sel is not None or t not in self.m.backends:
            return ""
        # claude is the target when nobody chose one: then the agent on show goes first, if it can be opened
        return "" if t == "claude" and job and (job.conv or self.running(job.id)[1] or not self.resumable(job.id)[0]) else t

    def open_new(self, be: Driver) -> None:
        """The screen of a CLI on a new conversation, in the folder of the hub. One in which nothing was said is used again."""
        v = self.v
        if self.pane and self.attached:  # leaving it stops nothing
            self._next = lambda: self.open_new(be)
            self._end_pane()
            return
        if self.pane:
            there = next((r for r in self.m.roots if r.id == self.pane_job), None)
            self._select(self.pane_job)  # so that /stop means it
            if self.pane.stop_at:
                v.msg = f"{self.pane_hint.split(' ')[0]} in the pane is still closing: try again in a moment"
            elif there and there.backend.name == be.name:
                self.enter(self.pane_job)
                self.focus = True
            else:
                v.msg = f"{self.pane_hint.split(' ')[0]} is still open: end it first. /open on its row goes back to it"
            return
        if self._pending or self.open:
            v.msg = "another CLI is just being opened: try again in a moment"
            return
        old = (r for r in self.m.roots if r.backend.name == be.name and r.cwd == v.cwd and _whub.blank(r))
        old = (r for r in old if not (r.sid or r.proc or r.duty or r.supervisor))
        root = next(old, None)
        if not root:
            model = self.choice.get(be.name, ("", ""))[0]
            extra = self._new_args(be.name, model)
            root = Live(self.m.number(), be, v.cwd, extra, self.m.conv_event)
        root.backend = be  # of ollama it may be another model now
        self._open_window(root, "")

    def _open_window(self, root: Live, command: str) -> None:
        """The CLI itself on that conversation, in the pane (Windows: in this terminal). Its process must be gone: never two at once."""
        v, name = self.v, root.backend.name
        if self._in_pane(root.id):
            return
        if why := root.backend.no_window(root):
            v.msg = why
            return
        if root.busy:
            v.msg = f"/{command} opens {name} itself: wait for the turn to end or stop it with Esc, then press Enter again"
            return
        if root not in self.m.roots:
            self.m.roots.append(root)
        self.hub.only = False  # else its row, and with it the way back, may be hidden
        job = self.selected()
        self._aside = isinstance(self._target() if v.chat else job.conv if job else None, Kid)
        if command:
            v.buf, v.pos = "", 0
        if not v.chat or v.target != root.id:
            self.enter(root.id)
        root.release()
        self._pending, self._command = root, command
        what = f"the main conversation, {name} #{root.n}," if self._aside else name
        v.msg = f"opening {what} when its process has exited (up to {EXIT_SECS} s)…"
        self._open_pending()

    def _open_pending(self) -> bool:
        c = self._pending
        if not c or c.proc or self.pane:
            return False
        be, command = c.backend, self._command
        self._pending, self.v.msg = None, be.refuse(c)
        if self.v.msg:
            return True
        self._opened = c
        argv = be.own_window(c, command)
        self.open = (argv, c.cwd, {**chat.private_env(), _wteam.HUB: "1"})
        self.pane_job, self.pane_sid = c.id, c.sid
        say = f" on /{command}" if f"/{command}" in argv else f": type /{command} there" if command else ""
        name = f"the main conversation, {be.name} #{c.n}," if self._aside else be.name  # it was asked for from a sub-agent
        self.why = f"agent-top: opening {name}{say}. {be.leave} brings you back here."
        if sys.platform != "win32":
            self.why = f"{name}{say} · {be.leave} there ends it"
        return True

    def returned(self, argv: list[str]) -> None:
        c, self._opened = self._opened, None
        if c:
            self.told.pop(c.id, None)  # back from its CLI is not an end to ring for
            name = c.backend.name
            read = c.backend.reread(c)
            if not read and _whub.blank(c):  # nothing was said there
                c.sid = ""
            c.state = "new" if _whub.blank(c) else "done"
            c.add(chat.Item("note", f"── back from {name}" + ("" if read else ": what was said there is not shown here")))
        self.why = ""

    # -- loop --

    def pump(self) -> bool:
        changed = any([r.pump() for r in self.m.roots]) | self.hub.pump()
        for root in self.m.roots:  # beside a brief that waits, the chat may not show why a command was refused
            if root.relay_news:  # said where it was typed
                self.v.msg, root.relay_news, changed = chat.clean(" ".join(root.relay_news.split())), "", True
            if (why := root.mem.pop("refused", "")) and any(a.held for a in root.asks):
                self.v.msg, changed = chat.clean(" ".join(why.split())), True
        changed |= self.usage.dirty
        self.usage.dirty = False
        changed |= self.m.pool.pump(self)
        if self.tele:
            changed |= self.tele.pump(self)
        self._stamp()
        for r in self.m.roots:
            if r.commands:
                self.known[r.backend.name] = r.commands
        news: list[str] = []
        now = time.monotonic()
        if now - self._polled >= 0.5:
            self._polled = now
            self.m.transcript(self.selected())  # loads it
            for t in list(self.m.transcripts.values()):  # all that are loaded: their rows show tokens
                changed |= bool(t.poll())
            changed |= self.m.look_up_titles()
            self.bar.poll()
        if now - self._waited >= 1:
            self._waited = now
            changed |= self.m.look_up_waits()
            news += self._news()
            changed |= _wmap.tick(self)
        for a in self._asks():
            if "beeped" not in a.__dict__:
                a.__dict__["beeped"] = True
                news.append(f"{a.who.backend.name} #{a.who.n} needs you")
        if news:  # one bell for all that came at once
            news.sort(key=lambda n: not n.endswith("needs you"))  # the one shown is the one to act on
            changed = True
            self.beep()
            if self.v.msg in ("", self._alert):  # what answers a key stays
                self.v.msg = self._alert = news[0] + (f" (+{len(news) - 1} more)" if len(news) > 1 else "")
        if self.pane:
            changed |= self.pane.pump() and self.pane.shown
            if self.pane.ended():
                self._pane_gone()
                changed = True
        changed |= self._stopped() | self._posts()
        return self._send_early() or self._open_pending() or changed

    def _news(self) -> list[str]:
        """What began to need the user, finished or failed since the last look; nothing of what was there at the start."""
        news: list[str] = []
        told: dict[str, tuple[str, bool]] = {}  # only what is there now: a wait that is gone and back is new
        for j in cast("list[Job]", self.m.jobs()):
            was, needed = self.told.get(j.id, ("", False))
            if j.needs_you:  # a request of a conversation of this window is told by itself, in `pump`
                root: Any = getattr(j.conv, "root", j.conv)
                if not needed and not (root and any(a.who is j.conv for a in root.asks)):
                    news.append(f"{j.description[:40]}: needs you")
                told[j.id] = was, True
                continue
            end = j.state if j.state in ("running", "done", "failed") else ""
            if not j.conv and end != "running":
                if cast(dict[str, Any], j.row).get("uid") != top._uid():
                    end = ""
                elif j.id.startswith("main:") and end != "failed":
                    end = "done" if j.id in self.m.turns else ""  # its turn ended; closing it later says nothing new
            if end in ("done", "failed") and end != was:
                if j.conv:
                    fresh = end == "failed" or was == "running"
                else:  # by the time of its event: history that is read now stays silent
                    row = cast(dict[str, Any], j.row)
                    fresh = _epoch(row.get("ended_at") or row.get("updated_at")) >= self.m.born
                if fresh:
                    how = "pushback" if j.alert else "finished" if end == "done" else "failed"
                    news.append(f"{j.description[:40]}: {how}")
            told[j.id] = end, False
        self.told = told
        quiet, self._heard = not self._heard, self.m.loaded
        return [] if quiet else news

    def _stamp(self) -> None:
        """When each conversation last changed, and when its items appeared and ended (the CLIs send no times)."""
        now, wall = time.monotonic(), time.time()
        for c in self.m.convs:
            tail = c.items[-1] if c.items else None
            sig = (c.state, len(c.items), tail and (len(tail.text), len(tail.inp), tail.status))
            seen = self.m.active.get(c.id)
            if seen and seen[0] == sig:
                continue
            self.m.active[c.id] = (sig, now)
            for item in c.items:
                d = item.__dict__
                if "at" not in d:
                    d["at"], d["open"] = wall, item.kind == "tool" and item.status == "run"
                elif d.get("open") and item.status != "run":
                    d["open"], d["end"] = False, wall

    def close(self) -> None:
        """End every process started here; curses has ended by now, so this may print. A second Ctrl+C ends them at once."""
        self.usage.close()
        _wmap.stop(self.maps)
        for r in sorted(self.m.roots, key=lambda r: r.supervisor):  # they last: a brief that was queued goes back to them
            r.quit()
        for w in self.m.pool.waits:  # after that: what was queued is among them
            later = "its file stays in the inbox and is asked for again" if w.folder else "ask the Supervisor again"
            with contextlib.suppress(OSError):
                print(f"Brief {w.brief} was approved and not sent: {later}")
        self.m.pool.save()
        panes = [p for p in (self.pane, *(post.pane for post in self.posts.values())) if p]
        for p in panes:
            p.stop(EXIT_SECS)

        def pane_left() -> bool:
            for p in panes:
                p.pump()  # it may wait until somebody reads
            panes[:] = [p for p in panes if not p.ended()]
            self.pane = self.pane if self.pane in panes else None
            return bool(panes)

        left = sum(r.proc is not None for r in self.m.roots) + pane_left()
        if not left:
            return
        with contextlib.suppress(OSError):  # the terminal may be gone
            print(f"closing {left} conversation{'s' if left > 1 else ''}… (Ctrl+C ends them now)", flush=True)
        end = time.monotonic() + EXIT_SECS + 4
        while any([pane_left(), *(r.proc for r in self.m.roots)]) and time.monotonic() < end:
            try:
                any([r.pump() for r in self.m.roots])
                time.sleep(0.05)
            except KeyboardInterrupt:
                for p in panes:
                    p.stop(0)
                for r in self.m.roots:
                    r.kills = max(r.kills, 2)
                    r._signal()

    # -- for the board --

    def draw(self, h: int, w: int) -> list[top.Op]:
        self._ask_visible = False
        if self.confirm:
            c, was = self.confirm, self.confirm.drawn
            c.drawn = False
            new = any(all(a is not b for b in c.asks) for a in self._asks())
            if new or self.focus or (was and c.since is not None and time.monotonic() - c.since > _whub.CONFIRM[1]):
                self._refuse()
        self.help = self.help and not self.current_ask()
        at = _wfiles.token(self.v.buf, self.v.pos)
        self._drawn = (at[2], self._agents(at[2]), self._names(at[2])) if at else (None, [], [])
        if hits := self.completion():
            self.mark_hit(hits)
        ops = _whub.draw(self, h, w)
        flow = self.v.chat and not (self.picker or self.team or self.focus or self.hub.small or self.bar.state == "list")
        self._seen = self.selected() if flow else None
        return ops

    def everyone(self) -> list[top.Job]:
        return self.m.jobs()

    def folder(self, job: Any) -> str:
        """Where an agent works, "" if that is not known or not ours to look into."""
        if job.conv:
            return str(job.conv.cwd)
        r = job.row or {}
        if r.get("uid") != top._uid():
            return ""
        own = self.m.info.get(job.id) or self.m.info.get(f"main:{r.get('session_id')}") or {}
        return str(own.get("cwd") or "")

    def context(self, job: Any) -> tuple[int, int] | None:
        return _whub.context(job, job.conv or self.m.transcript(job)) if job else None

    def short_target(self) -> str:
        """Who gets the text, as it stands before it."""
        c, t = self._target(), self.v.target
        if self.in_role_view():
            job, name = self.selected(), f"@{_wrole.SHORT[self.hub.kind]}"
            if not job:
                return name
            if conv := job.conv:
                return "view only" if self.one_brief(conv) else f"{name}#{getattr(conv, 'root', conv).n}"
            return "view only" if self.hub._no_resend(job) else f"{name} (resume)"
        if self.one_brief(c):
            return "view only"
        if isinstance(c, Kid):
            return f"@{_winboard.team(self.m._conv_job(c, time.monotonic()), True)}#{c.root.n}"
        if c:
            return f"@{c.backend.name}#{c.n}"
        if self._elsewhere():
            main = t.startswith("main:")
            if self._background(t):
                runs = self.running(t)[1]
                return f"@claude ({'running' if runs else 'stopped'})" if main else f"@claude (its lead {'runs' if runs else 'stopped'})"
            return "view only" if self.resumable(t)[0] else "@claude (resume)" if main else "@claude (resume its lead)"
        return f"new {t if t in self.m.backends else next(iter(self.m.backends), 'nobody')} conversation"

    def items(self, job: top.Job) -> list[chat.Item]:
        if job.conv:
            return job.conv.items
        t = self.m.transcript(job)
        return cast("list[chat.Item]", t.items) if t else [_UNREAD]

    def progress(self, job: Any) -> tuple[str, list[_winboard.Part]]:
        """The steps of a playbook, else the agent's own tasks, else its direct sub-agents: a lead's of its current request."""
        c = job.conv
        root = c.root if isinstance(c, Kid) else c
        now = dt.datetime.now(dt.UTC)
        if c and c is root and root.playbook and job.progress:
            return root.playbook, self._steps(root, now)
        todos = c.todos if c else self.m.tasks_of(job.id)
        if todos:
            states = {"completed": "done", "in_progress": "running", "inProgress": "running"}
            return "tasks", [_winboard.Part(states.get(s, "todo"), chat.clean(self.m.scrub(t))) for s, t in todos.values()]
        jobs = cast("list[Job]", self.everyone())
        at = next((i for i, j in enumerate(jobs) if j.id == job.id), len(jobs))
        kids = []
        since = getattr(c, "asked", 0.0) if c else self.m.asked.get(job.id, 0.0)
        for j in jobs[at + 1 :]:
            if j.depth <= job.depth:
                break
            if j.depth == job.depth + 1 and (j.began >= since or j.state == "running"):
                kids.append(j)
        kids.sort(key=lambda j: _winboard._urgency(cast(Any, j)))
        return "this request" if since else "sub-agents", [self._part(j, j.description or j.group, now) for j in kids]

    @staticmethod
    def _part(j: Job, title: str, now: dt.datetime) -> _winboard.Part:
        ended = j.state in _winboard.FINISHED
        state = "needs" if j.needs_you else j.state if ended else "running" if j.state == "running" and j.quiet is None else "quiet"
        detail = j.result if ended else j.now or j.state
        return _winboard.Part(state, title, _winboard.team(j, True), detail, _winboard._secs(cast(Any, j), now))

    def _steps(self, root: Live, now: dt.datetime) -> list[_winboard.Part]:
        """Each step with its newest sub-agent. After a failed check the later steps are open again."""
        steps = importlib.import_module("agent_system.observe._wplaybook").PLAYBOOKS[root.playbook].steps
        names = [s.name for s in steps]
        newest: dict[str, Kid] = {}
        at = -1
        for k in root.kids.values():
            m = re.match(r"\s*\[\s*([\w-]+)\s*\]", k.desc)
            if m and (name := m[1].lower()) in names:
                newest[name], at = k, names.index(name)
        clock, out = time.monotonic(), []
        for i, s in enumerate(steps):
            k2 = newest.get(s.name) if i <= at else None
            part = self._part(self.m._conv_job(k2, clock), s.name, now) if k2 else _winboard.Part("todo", s.name)
            part.role = _wrole.short(_wrole.group(s.role))
            out.append(part)
        return out

    def note(self, job: top.Job) -> str:
        if why := self.one_brief(job.conv):
            return f"view only: {why}"
        if isinstance(job.conv, Kid):
            c, root = job.conv, job.conv.root
            if root.backend.relays and not root.mem.get("direct", {}).get(c.key):
                return f"messages go through its parent, {root.backend.name} #{root.n}, which is asked to pass them on"
        if job.conv:
            return ""
        lead = "" if job.id.startswith("main:") else " of its lead"
        if self._background(job.id):
            word = "running" if self.running(job.id)[1] else "stopped"
            return self.refusal(job.id) or f"a message goes to the {word} session{lead}"
        why = self.resumable(job.id)[0]
        if why or lead:
            return f"view only: {why}" if why else f"sending resumes the session{lead}"
        role, cfg = self._role(job)
        if cfg:
            return f"sending resumes it, with the tools of its role from BINDING ({role})"
        return "sending resumes it" + (f", but not the limits of a role from BINDING ({role})" if role else "")

    def _role(self, job: top.Job | None) -> tuple[str, _wteam.Config | None]:
        """The role of BINDING that a claude session from elsewhere was started with, and the team that limits it now, if one does.

        Claude drops an agent that no file defines, and with it its tools: they have to be given again."""
        role = getattr(self.m.transcript(job), "setting", "")
        return (role, _wteam.again(role)) if role in _wteam.ROLES else ("", None)

    def meta(self, job: top.Job) -> list[tuple[str, str]]:
        c, r = job.conv, job.row
        if c:
            parent = c.parent.title if isinstance(c, Kid) else ""
            root = c.root if isinstance(c, Kid) else cast(Live, c)
            book = _wteam.NAME if root.team else root.playbook
            pairs = [("parent", parent), ("playbook", book), ("folder", top._tilde(c.cwd)), ("session", root.sid)]
            pairs.append(("account", account(str(top._uid()))))
        else:
            r = r or {}
            pairs = [("parent", str(r.get("parent_id") or "")), ("folder", top._tilde(self.m.info.get(job.id, {}).get("cwd", "")))]
            pairs += [("session", str(r.get("session_id") or "")), ("account", account(str(r.get("uid") or "")))]
        return [(k, chat.clean(self.m.scrub(x))) for k, x in pairs if x]

    def timing(self, item: chat.Item) -> tuple[str, float | None]:
        at = item.__dict__.get("at")
        if not at:
            return "", None
        end = item.__dict__.get("end")
        secs = end - at if end else time.time() - at if item.__dict__.get("open") else None
        return time.strftime("%H:%M:%S", time.localtime(at)), secs

    def header(self) -> str:
        v, c, width = self.v, self._target(), self.header_width

        def fit(name: str, setup: str, folder: str) -> str:
            """Model, effort and 12 columns of the folder stay: the name gives way, and the folder is cut from the left."""
            for drop in (r"^\w+ (?=#)", r"^#\d+ · "):
                if chat.wid(name) + chat.wid(setup) + 18 > width:
                    name, setup = re.sub(drop, "", name), re.sub(r"^model (?=default)", "", setup)
            text = " · ".join(filter(None, (chat.clip(name, max(0, width - 18 - chat.wid(setup))), setup)))
            return chat.clean(self.m.scrub(f"{text} · {_winboard.tail(folder, width - chat.wid(text) - 3)}"))

        if self.in_role_view():
            shown = self.selected()
            c = shown.conv if shown else None
            if not c:
                why = self.hub._no_resend(shown) if shown else ""
                if not shown:
                    model, effort, folder = self.hub.role_setup(self.hub.kind)
                    return fit(f"new {_wrole.SHORT[self.hub.kind]}", _winboard.setup_of(model, effort), folder)
                text = f"view only: {why}" if why else f"sends to {shown.description or shown.id}"
                return chat.clean(self.m.scrub(text))
        if isinstance(c, Kid):
            root = c.root
            relay = root.backend.relays and not (root.mem.get("direct", {}).get(c.key) or self.one_brief(c))
            role = self.m._conv_job(c, time.monotonic()).group
            text = f"{role} {'via' if relay else 'of'} {root.backend.name} #{root.n}{' (relay)' if relay else ''}"
            apart = root.trees and c.role in _wteam.ROLES and _wteam.can_apart(c.role)  # claude may have made it a worktree
            return fit(text, _winboard.setup_of(_winboard.model_of(c), c.effort), "" if apart else c.cwd)
        elif c:
            live = cast(Live, c)
            kind = live.duty.kind if live.duty else _wteam.CHIEF if live.team else ""
            role = f"Supervisor {live.name}" if live.supervisor else _wrole.SHORT.get(kind, kind)
            folder = _wpool.bound(self, live) if live.supervisor else c.cwd
            name = " · ".join(filter(None, (f"{c.backend.name} #{c.n}", role)))
            return fit(name, _winboard.setup_of(_winboard.model_of(c), c.effort), folder)
        elif self._elsewhere():
            word = "running" if self.running(v.target)[1] else "stopped"
            job, folder = (self.running if word == "running" else self.ended)(v.target)[1:]
            why, sid, cwd = self.resumable(v.target)
            text = "" if why else f"sending resumes claude session {sid[:8]} · {top._tilde(cwd)}"
            if job:
                text = f"{word} claude session {job} · {top._tilde(folder)}"
        else:
            name = v.target if v.target in self.m.backends else next(iter(self.m.backends), "")
            be = self.m.backends.get(name)
            (model, playbook), effort = self.choice.get(name, ("", "")), self.efforts.get(name, "")
            if playbook == _wteam.NAME:  # that of the Chief of Staff
                own = self.hub.cfg[_wteam.CHIEF]
                model, effort = (own["model"], own.get("effort", "")) if own["active"] else (model, effort)
            elif not model:
                model = (self.extra.get(name) or [""])[-1]
            off = f"unavailable: {be.why}" if be and be.why and be.why != "checking" else ""
            setup = _winboard.setup_of(_winboard.short_model(model), effort)
            return fit(" · ".join(filter(None, (f"new {name}", playbook, off))), setup, v.cwd)
        return chat.clean(self.m.scrub(text))

    def queued(self) -> str:
        c = self._target()
        root = c.root if isinstance(c, Kid) else cast("Live | None", c)
        if not root:
            post = self._post_here()
            return "" if not post else "sending…" if post.pane else "queued: it is sent when the running turn ends. Esc takes it back"
        n, said = len(root.waiting), []
        if sent := len(root.unread):
            many, it = (f"{sent} ", "them") if sent > 1 else ("", "it")
            said.append(f"{many}sent: {root.backend.name} reads {it} after the current step")
        if n:
            said.append(f"queued: {n} message{'s' if n > 1 else ''}")
        return " · ".join(said)

    def cost(self) -> float | None:
        """Of the conversations of this window in the folder of the top line."""
        mine = (r for r in self.m.roots if _whub.here(self, top.Job(r.id, "", "", conv=r)))
        costs = [r.cost for r in mine if r.cost is not None]
        return sum(costs) if costs else None


def run(args: argparse.Namespace) -> int:
    base = top.build_model(args)
    m = Model(base.args.spool, base.args.flow_logs, base.args.bridge)
    m.live_only = True
    m.backends = dict(drivers())
    for b in m.backends.values():
        threading.Thread(target=b.probe, daemon=True).start()
    extra = {n: ["--model", x] for n, _, x in (s.partition("=") for s in args.model)}
    app = App(m, os.path.abspath(args.cwd), extra, True)
    import curses

    if not args.no_bell:
        app.beep = curses.beep
    app.hub.start()
    app.usage.start()
    app.tele, app.tele_why = _wtele.start()
    app.v.msg = app.tele_why or app.v.msg
    app.restore_sups()
    top.run_tui(app)
    return 0
