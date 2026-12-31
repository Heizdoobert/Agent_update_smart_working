"""agent-top: live terminal dashboard of every agent, with a prompt line to talk to agent CLIs (stdlib curses, no network).

Reuses the forwarder's readers (spools, flow_engine logs, agent-bridge ledgers) and roster.apply. Other agents are shown by
metadata only: prompt text, tool input/output bodies, task text and plan goals are never rendered. Only conversations started
here (chat.py) show their text, from memory.

    python3.11 -m agent_system.observe.top            # live TUI
    python3.11 -m agent_system.observe.top --once     # one plain-text frame to stdout
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import datetime as dt
import importlib
import json
import os
import queue
import re
import select
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
from collections import defaultdict, deque
from collections.abc import Callable, Mapping
from typing import Any

from agent_system.observe import _wintui, chat, forwarder, roster
from agent_system.observe.chat import Line, clean, clip, wid

ALT_EVENTS = "/var/lib/agent-events"  # per-uid spools as installed on this host (e.g. agent/)
STREAM_CAP = 3000  # shell lines kept, all agents together
STATE = {"running": "RUN", "done": "DONE", "failed": "FAIL", "idle": "WAIT", "stale": "STALE"}
CONV_STATE = {"running": "RUN", "done": "DONE", "failed": "FAIL", "permission": "PERM", "stopped": "STOP", "new": "WAIT"}
STEP = 0.08  # seconds that reading older sessions may keep the keys waiting
RANK = {"RUN": 0, "WAIT": 1, "STALE": 2}  # job list order; finished ones follow, newest first
FLOW_KINDS = ("task", "plan", "plan_step")
_BIG = {
    "A": (" █████╗ ", "██╔══██╗", "███████║", "██╔══██║", "██║  ██║", "╚═╝  ╚═╝"),
    "G": (" ██████╗ ", "██╔════╝ ", "██║  ███╗", "██║   ██║", "╚██████╔╝", " ╚═════╝ "),
    "E": ("███████╗", "██╔════╝", "█████╗  ", "██╔══╝  ", "███████╗", "╚══════╝"),
    "N": ("███╗   ██╗", "████╗  ██║", "██╔██╗ ██║", "██║╚██╗██║", "██║ ╚████║", "╚═╝  ╚═══╝"),
    "T": ("████████╗", "╚══██╔══╝", "   ██║   ", "   ██║   ", "   ██║   ", "   ╚═╝   "),
    "S": ("███████╗", "██╔════╝", "███████╗", "╚════██║", "███████║", "╚══════╝"),
    "Y": ("██╗   ██╗", "╚██╗ ██╔╝", " ╚████╔╝ ", "  ╚██╔╝  ", "   ██║   ", "   ╚═╝   "),
    "M": ("███╗   ███╗", "████╗ ████║", "██╔████╔██║", "██║╚██╔╝██║", "██║ ╚═╝ ██║", "╚═╝     ╚═╝"),
    " ": ("  ",) * 6,
}
_SMALL = {
    "A": ("▄▀█", "█▀█"), "G": ("█▀▀", "█▄█"), "E": ("█▀▀", "██▄"), "N": ("█▄ █", "█ ▀█"), "T": ("▀█▀", " █ "),
    "S": ("█▀", "▄█"), "Y": ("█▄█", " █ "), "M": ("█▀▄▀█", "█ ▀ █"), " ": (" ", " "),
}  # fmt: skip
Op = tuple[int, int, str, str]  # y, x, text, style


def banner(text: str, font: Mapping[str, tuple[str, ...]], sep: str = "") -> list[str]:
    return [sep.join(font[c][i] for c in text) for i in range(len(font["A"]))]


def _ts(s: str | None) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None


def _dur(sec: float) -> str:
    sec = max(0, int(sec))
    h, rem = divmod(sec, 3600)
    return f"{h}h{rem // 60:02d}m" if h else f"{rem // 60}m{rem % 60:02d}s"


def _ms(v: Any) -> str:
    return "" if not isinstance(v, (int, float)) else f" {v:.0f}ms" if v < 1000 else f" {v / 1000:.1f}s"


def _short(aid: str) -> str:
    return aid.removeprefix("main:")[:8]


def _tilde(p: str) -> str:
    home = os.path.expanduser("~")
    return "~" + p[len(home) :] if p == home or p.startswith(home + os.sep) else p


def event_segs(name: str, tool: str, meta: dict[str, Any], who: str, sid: str, label: str = "") -> Line:
    """One shell line from allowlisted metadata only (never input, output or prompt_head)."""
    tag = (f"  · {who}:{sid}", "dim")
    if name == "PreToolUse":
        return [(who, "pink"), (f":{sid}$ ", "yel"), (tool or "?", "bold")]
    if name == "PostToolUse":
        return [("+ done", "yel"), (_ms(meta.get("duration_ms")), ""), (f"  {tool}", "dim"), tag]
    if name == "PostToolUseFailure":
        return [("- failed", "fail"), (_ms(meta.get("duration_ms")), ""), (f"  {tool}", "dim"), tag]
    if name in ("SubagentStart", "SessionStart", "Start"):
        src = str(meta.get("source") or "")
        return [(f"> {'session' if name == 'SessionStart' else label or 'conversation'}  /  start {src}".rstrip(), "yel"), tag]
    text = {
        "UserPromptSubmit": "prompt received", "Stop": "turn finished", "SubagentStop": "agent finished", "SessionEnd": "session ended",
    }.get(name, name)  # fmt: skip
    return [(text, "fail" if name.endswith("Failure") else "pink"), tag]


@dataclasses.dataclass
class Entry:
    ts: str  # ISO-8601 Z
    key: str
    segs: Line

    def __len__(self) -> int:
        return sum(len(t) for t, _ in self.segs)


class Model:
    def __init__(self, spools: list[str], flow_logs: dict[str, str], bridge: str) -> None:
        self.args = argparse.Namespace(spool=spools, flow_logs=flow_logs, bridge=bridge)
        self.state: dict[str, Any] = {"files": {}}
        self.rows: dict[str, dict[str, Any]] = {}
        self.pending: dict[str, Any] = {}
        self.stream: deque[Entry] = deque(maxlen=STREAM_CAP)
        self.new: list[Entry] = []  # read but not in `stream` yet: sources are merged by time once all are read
        self.info: dict[str, dict[str, str]] = {}  # row id -> cwd, last (event or tool name)
        self.steps: dict[str, int] = {}  # plan row id -> known number of steps
        self.descs: set[str] = set()  # Agent-tool descriptions: the only free text a row label may show
        self.convs: list[chat.Conv] = []
        self.backends: dict[str, chat.Backend] = {}
        self.src: list[tuple[str, bool]] = []
        self.loaded = False
        self.live_only = False  # sessions that are over are only counted, not read
        self.alive: dict[str, dict[str, Any]] = {}  # session id -> what the registry of claude says of its running process
        self.held: dict[str, list[tuple[str, int, int, int | None]]] = {}  # session id -> its unread lines: file, offset, length, owner
        self.held_jobs: dict[str, set[str]] = {}  # session id -> the rows those lines would make
        self._wanted: set[str] = set()  # held ones that turned out to be at work
        self._direct: set[str] = set()  # sessions that are read as their lines come
        self._recent = ""  # what sent an event since then is at work, or was a moment ago
        self.untyped = 0  # characters appended live; the TUI takes them over into its typing effect
        self._aside: queue.Queue[tuple[list[dict[str, Any]], bool, dict[str, bool]]] | None = None  # from `read_aside`
        self._flow_ok: dict[str, bool] = {}  # which flow logs that thread could read
        self._history = False  # history is still on its way from there: nothing is pruned until it is in
        self.threads: list[threading.Thread] = []  # those of `read_aside`; one that ends is said on the screen

    def sources(self) -> list[tuple[str, bool]]:
        out = [
            (f"spool:{os.path.basename(d) if d.startswith('/var') else 'home'}", os.access(d, os.R_OK | os.X_OK)) for d in self.args.spool
        ]
        if self._aside is None:
            out += [(n, os.access(p, os.R_OK)) for n, p in self.args.flow_logs.items()]
        else:
            out += list(self._flow_ok.items())
        if self.args.bridge:
            out.append(("bridge", os.access(os.path.join(self.args.bridge, "reports"), os.R_OK | os.X_OK)))
        return out

    def read_aside(self) -> None:
        """From now on a thread of its own reads the flow logs: a slow disk must not keep the screen and the keys waiting."""
        if self._aside is None:
            self._aside = queue.Queue(4)  # a full one stops the reading until the screen has taken some
            self._history = True
            for name, run in (("agent-top-flow", self._read_flows), ("agent-top-look", self._look_aside)):
                self.threads.append(threading.Thread(target=run, daemon=True, name=name))
                self.threads[-1].start()

    def _read_flows(self) -> None:
        assert self._aside is not None
        args = argparse.Namespace(spool=[], flow_logs=self.args.flow_logs, bridge="")
        files: dict[str, Any] = {}  # of the flow logs only, and of this thread only
        ok: dict[str, bool] = {}
        history = True
        while True:
            evs: list[dict[str, Any]] = []
            moved, now, was = False, ok, history
            try:
                evs, new = forwarder.collect(args, {"files": files})
                moved = any(files.get(p) != st for p, st in new.items())
                files = {p: s for p, s in {**files, **new}.items() if os.path.exists(p)}
                now = {n: os.access(p, os.R_OK) for n, p in args.flow_logs.items()}
                history = history and (bool(evs) or moved)  # the first quiet round: all of it is in
            except (OSError, ValueError):  # the next round tries again
                pass
            if evs or now != ok or history != was:
                ok = now
                self._aside.put((evs, history, ok))
            if not evs and not moved:
                time.sleep(0.5)

    def _look_aside(self) -> None:
        while True:
            with contextlib.suppress(OSError):  # the next round tries again
                self.aside()
            time.sleep(0.5)

    def aside(self) -> None:
        """What else is looked up beside the screen, in a thread of its own: a folder that hangs must not stop the flow logs."""

    def _take_aside(self) -> None:
        for _ in range(self._aside.qsize() if self._aside else 0):
            assert self._aside is not None
            evs, self._history, self._flow_ok = self._aside.get_nowait()
            for ev in evs:
                self.ingest(ev)

    def poll(self, max_batches: int = 50) -> bool:
        """Read new events. False if the batch limit was hit: call again soon, there may be more."""
        if self.live_only and not self.loaded and not self.state["files"]:
            self.look_up_alive()
        since = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=roster.STALE_MIN)
        self._recent, batches = forwarder.iso(since.isoformat()), 0.0
        self._take_aside()
        args = self.args if self._aside is None else argparse.Namespace(**{**vars(self.args), "flow_logs": {}})
        while batches < max_batches:
            evs, new = forwarder.collect(args, self.state, self._take)
            moved = any(self.state["files"].get(p) != st for p, st in new.items())
            self.state["files"].update(new)
            for ev in evs:
                self.ingest(ev)
            if not evs and not moved:
                break
            batches += 1 if evs else 0.1  # lines that are only counted cost little
        else:
            return False
        read = self._read_held()
        if not read and not self.loaded:
            return False
        self.stream.extend(sorted(self.new, key=lambda e: e.ts))
        self.untyped += sum(map(len, self.new)) if self.loaded else 0
        self.new.clear()
        now = forwarder.iso(dt.datetime.now(dt.UTC).isoformat())
        if not self._history:  # a later part of it may go on with a row that looks old
            roster.prune(self.rows, self.pending, now)
        roster.sweep(self.rows, now)
        both: tuple[dict[str, Any], ...] = (self.info, self.steps)
        for d in both:
            for k in [k for k in d if k not in self.rows]:
                del d[k]
        for p in [p for p in self.state["files"] if not os.path.exists(p)]:  # day rollover: old spool files deleted
            del self.state["files"][p]
        if len(self.descs) > 5000:  # ponytail: crude cap; labels fall back to agent_type until re-seen
            self.descs.clear()
        self.src, self.loaded = self.sources(), True
        return read

    def look_up_alive(self) -> bool:
        """Which claude sessions of this account have a process now. True if that changed."""
        from agent_system.observe import _wtrans

        old, self.alive = self.alive, _wtrans.alive()
        return old != self.alive

    def _take(self, line: bytes, uid: int, path: str, off: int, owner: int | None) -> dict[str, Any] | None:
        """The event of a spool line, or None: redacting is what takes long, so the lines of sessions that are over wait for `/history`."""
        if len(line) > forwarder.MAX_SPOOL_LINE:
            return None
        try:
            raw = json.loads(line)
        except ValueError:
            return None
        if not isinstance(raw, dict):
            return None
        sid = str(raw.get("session_id") or "")
        if sid not in self._direct:
            if sid not in self.held and (not self.live_only or sid.lower() in self.alive):
                self._direct.add(sid)
            else:  # in the order they came, so nothing overtakes a line that is still held
                self.held.setdefault(sid, []).append((path, off, len(line), owner))
                name, agent = raw.get("event"), raw.get("agent_id")
                if name == "PreToolUse" or name == ("SubagentStart" if agent else "UserPromptSubmit"):
                    self.held_jobs.setdefault(sid, set()).add(str(agent or f"main:{sid}"))
                if forwarder.iso(raw.get("ts")) >= self._recent:
                    self._wanted.add(sid)
                return None
        return self._event(raw, uid)

    @staticmethod
    def _event(raw: Any, uid: int) -> dict[str, Any] | None:
        if isinstance(raw, dict) and raw.get("event") in ("PostToolUse", "PostToolUseFailure"):
            if str(raw.get("tool_name")).lower() not in chat.TODO_TOOLS:
                raw["input"] = raw["output"] = None  # never shown, and most of all text there is to redact
        return forwarder.rebuild(raw, uid)

    def _read_held(self) -> bool:
        """Read held lines of sessions that are to be shown, for a moment only. False if there are more."""
        end = time.monotonic() + STEP
        while sid := next((s for s in reversed(self.held) if not self.live_only or s in self._wanted or s.lower() in self.alive), None):
            lines = self.held[sid]
            while lines:
                if time.monotonic() > end:
                    return False
                path, _, _, owner = lines[0]
                n = next((i for i, x in enumerate(lines[:50]) if x[0] != path), len(lines[:50]))
                uid, got = forwarder.read_at(path, owner, [(off, size) for _, off, size, _ in lines[:n]]) or (0, [])
                del lines[:n]
                for line in got:
                    try:
                        ev = self._event(json.loads(line), uid)
                    except (ValueError, RecursionError):  # that file is another one by now, or an odd line
                        continue
                    if ev:
                        self.ingest(ev)
            del self.held[sid]
            self.held_jobs.pop(sid, None)
            self._wanted.discard(sid)
            self._direct.add(sid)
        return True

    def older(self) -> int:
        """How many rows the sessions have that were not read."""
        return sum(map(len, self.held_jobs.values()))

    def ingest(self, ev: dict[str, Any]) -> None:
        try:
            changed = roster.apply(self.rows, ev, self.pending)
        except Exception:  # one odd event must never kill the dashboard
            return
        meta, name, tool = ev.get("meta") or {}, str(ev.get("event") or "?")[:40], str(ev.get("tool_name") or "")[:60]
        if ev.get("pool", "claude") != "claude":
            pid = f"flow:{ev['pool']}:plan:{meta.get('plan')}"
            if type(meta.get("step_count")) is int:
                self.steps[pid] = meta["step_count"]
            for i in sorted(changed)[-1:]:  # a step event changes its plan row too: "step" sorts after "plan"
                r = self.rows[i]
                what = [(f"> {r['agent_type'] if r['agent_type'] in FLOW_KINDS else 'task'} ", "yel"), (i.split(":", 3)[-1], "bold")]
                self._add(ev["ts"], i, [*what, (f"  {r['status']}", "pink"), (f"  · {ev['pool']}", "dim")])
            return
        if tool == "Agent" and isinstance(meta.get("description"), str) and meta["description"]:
            self.descs.add(meta["description"])
        key = ev.get("agent_id") or f"main:{ev.get('session_id') or ''}"
        row = self.rows.get(key)
        if not row or key not in changed:
            return
        info = self.info.setdefault(key, {})
        info["last"] = tool or name
        if ev.get("cwd"):
            info["cwd"] = str(ev["cwd"])
        self._add(ev["ts"], key, event_segs(name, tool, meta, f"{row['model_tier'][:12]}@{row.get('uid')}", _short(key), self.label(row)))

    def _add(self, ts: str, key: str, segs: Line) -> None:
        self.new.append(Entry(ts, key, [(clean(t)[:120], s) for t, s in segs]))

    def conv_event(self, conv: chat.Conv, name: str, tool: str) -> None:
        """A conversation started here in the shell stream: metadata only, like every other agent."""
        ts = forwarder.iso(dt.datetime.now(dt.UTC).isoformat())
        self._add(
            ts,
            conv.id,
            event_segs(name, tool[:60], {}, f"{conv.backend.name}@{_uid()}", f"#{conv.n}", f"{conv.backend.name} #{conv.n}"),
        )

    def label(self, r: dict[str, Any]) -> str:
        if r["agent_id"].startswith("main:"):
            return f"session {_short(r['agent_id'])}"
        role = r.get("role") or ""
        return f"{r['agent_type']}: {role}" if role in self.descs else f"{r['agent_type']} {r['agent_id'][:10]}"

    def agents(self, only_run: bool = False) -> list[tuple[int, dict[str, Any]]]:
        rows = [r for r in self.rows.values() if not r["agent_id"].startswith("flow:")]
        kids: dict[str | None, list[dict[str, Any]]] = defaultdict(list)
        for r in rows:
            kids[r["parent_id"] if r["parent_id"] in self.rows else None].append(r)
        out: list[tuple[int, dict[str, Any]]] = []
        seen: set[str] = set()

        def walk(r: dict[str, Any], d: int) -> None:
            if r["agent_id"] in seen:
                return
            seen.add(r["agent_id"])
            out.append((d, r))
            for c in sorted(kids[r["agent_id"]], key=lambda c: c["started_at"]):
                walk(c, d + 1)

        for r in sorted(kids[None], key=lambda r: r["updated_at"], reverse=True):
            walk(r, 0)
        return [(d, r) for d, r in out if r["status"] == "running"] if only_run else out

    def tasks(self) -> list[dict[str, Any]]:
        """Tasks and plans, newest first (plan steps are counted in their plan)."""
        rows = [r for r in self.rows.values() if r["agent_id"].startswith("flow:") and r["agent_type"] != "plan_step"]
        return sorted(rows, key=lambda r: r["updated_at"], reverse=True)

    def progress(self, plan: str) -> tuple[int, int | None]:
        """(finished steps, all steps); the total is None while the plan is open and never told its size."""
        steps = [r for r in self.rows.values() if r["parent_id"] == plan]
        done = sum(r["status"] in roster.TERMINAL for r in steps)
        total = self.steps.get(plan) or (len(steps) if self.rows[plan]["status"] in roster.TERMINAL else None)
        return done, max(total, len(steps)) if total else None

    def counts(self) -> dict[str, int]:
        c = dict.fromkeys(STATE.values(), 0)
        for j in self.jobs():
            c[j.state] = c.get(j.state, 0) + 1
        return c

    def jobs(self, only_run: bool = False) -> list[Job]:
        """Own conversations, then agents and running plan steps: running first, finished last."""
        convs = [Job(c.id, CONV_STATE[c.state], f"{c.backend.name} #{c.n}: {c.title}", conv=c) for c in reversed(self.convs)]
        rows = [
            r
            for r in self.rows.values()
            if not r["agent_id"].startswith("flow:") or (r["agent_type"], r["status"]) == ("plan_step", "running")
        ]
        rows.sort(key=lambda r: r["started_at"] if r["status"] == "running" else r["updated_at"], reverse=True)
        jobs = [Job(r["agent_id"], STATE.get(r["status"], r["status"][:5].upper()), self._job_label(r), row=r) for r in rows]
        jobs.sort(key=lambda j: RANK.get(j.state, 3))
        return [j for j in convs + jobs if not only_run or j.state == "RUN" or self.background(j.row)]

    def background(self, row: dict[str, Any] | None) -> bool:
        """Is this the main row of a background session of ours whose process is alive?"""
        if not row or not row["agent_id"].startswith("main:") or row.get("uid") != _uid():
            return False
        return bool(self.alive.get(str(row["session_id"]).lower(), {}).get("bg"))

    def _job_label(self, r: dict[str, Any]) -> str:
        if r["agent_id"].startswith("flow:"):
            return f"step {r['agent_id'].split(':', 3)[-1]}"
        role = r.get("role") or ""
        return role if role in self.descs and not r["agent_id"].startswith("main:") else self.label(r)


@dataclasses.dataclass
class Job:
    id: str
    state: str
    label: str
    row: dict[str, Any] | None = None
    conv: chat.Conv | None = None

    def secs(self, now: dt.datetime) -> float:
        if self.conv:
            return time.monotonic() - self.conv.started if self.conv.busy else self.conv.secs
        assert self.row
        a, b = _ts(self.row["started_at"]), _ts(self.row.get("ended_at")) or now
        return (b - a).total_seconds() if a else 0


@dataclasses.dataclass
class View:
    sel: str | None = None  # selected job id; None follows the most active one
    auto: str | None = None
    target: str = "claude"  # backend name (new conversation) or the id of a conversation started here
    chat: bool = False  # main area: conversation view instead of the shell stream; in the one-window app: inside the session `target`
    only_run: bool = False
    expand: bool = False
    todos: bool = True  # the PROGRESS block is shown
    scroll: int = 0  # lines above the newest one
    fresh: int = 0  # lines that arrived below while scrolled up
    total: tuple[Any, int] = (None, 0)
    tick: int = 0  # 10 per second
    caret: bool = True  # the cursor is shown
    moving: bool = False  # something on the board of the one-window app is animated
    tight: bool = False  # its list did not fit when it was last drawn
    hide: int = 0  # characters at the end of the stream not typed yet
    buf: str = ""
    pos: int = 0
    msg: str = ""
    cwd: str = ""
    cursor: tuple[int, int] = (0, 0)
    spots: list[tuple[int, int, int, str]] = dataclasses.field(default_factory=list)  # (y, from x, to x, the row of the board there)


def pick(jobs: list[Job], v: View) -> Job | None:
    """The selected job, else the most active one."""
    by_id = {j.id: j for j in jobs}
    if v.sel in by_id:
        return by_id[v.sel]
    if v.auto in by_id and by_id[v.auto].state == "RUN" and v.tick % 40:  # keep the automatic choice for 4 s
        return by_id[v.auto]
    run = [j for j in jobs if j.state == "RUN"]
    best = max(run, key=lambda j: j.row["updated_at"] if j.row else "~") if run else jobs[0] if jobs else None
    v.auto = best.id if best else None
    return best


def strip(n: int, tick: int, live: bool) -> Line:
    """Indeterminate activity: three lit cells run through n cells while something runs, nothing is lit otherwise."""
    if not live or n < 4:
        return [("▯" * n, "dark")]
    a = tick % (n - 2)
    return [("▯" * a, "dark"), ("▮▮▮", "pink"), ("▯" * (n - 3 - a), "dark")]


def _style(state: str) -> str:
    return {"RUN": "pink", "FAIL": "fail", "PERM": "fail", "STALE": "yel"}.get(state, "dim")


def _agent_view(m: Model, job: Job | None) -> list[Line]:
    if not job or not job.row:
        return [[("No conversation yet. Type a message below and press Enter.", "dim")]]
    r, info = job.row, m.info.get(job.id, {})
    out: list[Line] = [[(m.label(r), "hi")], []]
    pairs = {
        "state": job.state, "model": r["model_tier"], "uid": f"{r.get('uid')} {r.get('user') or ''}", "session": r.get("session_id"),
        "parent": r.get("parent_id"), "cwd": _tilde(info.get("cwd", "")), "tools": f"{r['tool_calls']} calls", "last": info.get("last"),
        "started": r["started_at"], "updated": r["updated_at"], "ended": r.get("ended_at"),
    }  # fmt: skip
    out += [[(f"{k:<9}", "pink"), (clean(str(x)), "")] for k, x in pairs.items() if x]
    out += [[], [("This agent was not started here: only its metadata is shown, never its text.", "yel")]]
    out += [[], [("events", "hi")]]
    return out + [[(f"{_hhmm(e.ts, 8)}  ", "dim"), *e.segs] for e in m.stream if e.key == job.id]


def _hhmm(ts: str, n: int = 5) -> str:
    t = _ts(ts)
    return t.astimezone().strftime("%H:%M:%S")[:n] if t else "--:--:--"[:n]


def _shell(m: Model, v: View, n: int) -> list[Line]:
    """The last n + v.scroll stream lines (oldest first) with a time gutter; the newest ones still being typed are cut."""
    out: list[Line] = []
    hide = v.hide
    for e in reversed(m.stream):
        if hide >= len(e):
            hide -= len(e)
            continue
        segs = e.segs
        if hide:
            left, segs = len(e) - hide, []
            for t, s in e.segs:
                segs.append((t[: max(0, left)], s))
                left -= len(t)
            segs.append(("█", "pink"))
            hide = 0
        out.append([(_hhmm(e.ts), "dim"), (" │ ", "dark"), *segs])
        if len(out) >= n + v.scroll:
            break
    out.reverse()
    last = ""
    for ln in out:  # show a time only where it changes
        t, ln[0] = ln[0][0], ln[0] if ln[0][0] != last else ("     ", "")
        last = t
    return out


def frame(m: Model, h: int, w: int, v: View | None = None, now: dt.datetime | None = None) -> list[Op]:
    """Layout: a list of draw ops. Updates only the scroll bookkeeping and the cursor position in `v`."""
    v, now = v or View(), now or dt.datetime.now(dt.UTC)
    if h < 14 or w < 60:
        return [(0, 0, clip(f"terminal too small ({w}x{h}), need 60x14", w), "hi")]
    ops: list[Op] = []

    def put(y: int, x: int, segs: Line, end: int = w) -> int:
        for text, style in segs:
            text = clip(clean(text), end - x)
            if text:
                ops.append((y, x, text, style))
                x += wid(text)
        return x

    def right(y: int, segs: Line, end: int = w - 1) -> int:
        x = end - sum(wid(clean(t)) for t, _ in segs)
        put(y, x, segs)
        return x

    all_jobs = m.jobs()
    jobs = m.jobs(True) if v.only_run else all_jobs
    job = pick(jobs, v)
    conv = job.conv if job else None
    states = [j.state for j in all_jobs]
    n_run = states.count("RUN")
    live = n_run > 0
    agent_live = bool(job and job.state == "RUN")

    # 1. prompt line and banner
    put(0, 1, [("agent@system", "pink"), (":~$ ", "yel"), ("agent-top", "bold")], w - 30)
    y = 1
    src = "  ".join(f"{n}:{'ok' if ok else 'unavailable'}" for n, ok in m.src)
    sub: list[Line] = [
        [(f"@agent-top  /  {n_run} of {len(all_jobs) + m.older()} running", "yel")],
        [("prompt → tool → result → review", "")],
        [(f"src {src}" if m.loaded else "reading event history…", "dim")],
    ]
    if h >= 34 and w >= 101 and not (v.chat and h < 44):
        for i, row in enumerate(banner("AGENT SYSTEM", _BIG)):
            put(y + i, 1, [(row, "bold")])
        put(7, 1, [*sub[0], ("     ", ""), *sub[1]], w - 1)
        right(7, sub[2]) if w >= 150 else put(8, 1, sub[2], w - 1)
        y = 8 if w >= 150 else 9
    elif h >= 44 and w < 101 and not v.chat:
        for k, word in enumerate(("AGENT", "SYSTEM")):
            for i, row in enumerate(banner(word, _BIG)):
                put(y + 6 * k + i, 1, [(row, "bold")])
        for i, ln in enumerate(sub):
            put(13 + i, 1, ln, w - 1)
        y = 16
    elif h >= 22 and not (v.chat and h < 30):
        for i, row in enumerate(banner("AGENT SYSTEM", _SMALL, " ")):
            put(y + i, 1, [(row, "bold")])
        x = 3 + len(banner("AGENT SYSTEM", _SMALL, " ")[0])
        put(1, x, sub[0], w - 1)
        put(2, x, sub[1], w - 1)
        put(3, 1, sub[2], w - 1)
        y = 4

    # 2. badge of the selected agent
    idx = next((i for i, j in enumerate(jobs) if j is job), -1) + 1
    if job and job.conv:
        name, text = f"{job.conv.backend.name} #{job.conv.n}", job.conv.title
        under = f"{_tilde(job.conv.cwd)}  ·  {job.conv.state}  ·  session {job.conv.sid[:12] or 'not known yet'}"
    elif job and job.row:
        name, text = ("session" if job.id.startswith("main:") else job.row["agent_type"]), job.label
        info, ago = m.info.get(job.id, {}), _ts(job.row["updated_at"])
        par = f"parent {_short(job.row['parent_id'])}" if job.row.get("parent_id") else f"session {_short(job.id)}"
        under = f"{par}  ·  {job.state}  ·  last {info.get('last', '-')} {_dur((now - ago).total_seconds()) if ago else '?'} ago"
    else:
        name, text, under = "no agents", "nothing has been recorded yet", "waiting for events"
    cnt = f"{idx:02d}/{len(jobs):02d}"
    x = put(y, 1, [(f"  {clip(clean(name), 24).upper()}  ", "badge")])
    put(y, x + 2, [(text, "bold")], w - len(cnt) - 3)
    right(y, [(cnt, "pinkb")])
    put(y + 1, 1, [("└─ ", "pink"), (under, "")], w - 1)
    y += 2

    # 3. queue and jobs
    ph = 5 if h < 32 else min(12, h // 5 + 1)
    lw = w // 2
    put(y, 0, [("─" * lw + "┬" + "─" * (w - lw - 1), "dark")])
    y += 1
    for i in range(ph):
        put(y + i, lw, [("│", "dark")])
    tasks = m.tasks()
    put(y, 1, [("@@ ", "yel"), ("queue/inbox.log", "bold")], lw)
    right(y, [(f"{len(tasks)} ITEMS", "pinkb")], lw - 1)
    for i, r in enumerate(tasks[: ph - 1]):
        ident, st = r["agent_id"].split(":", 3)[-1], r["status"].upper()
        kind = "plan" if r["agent_type"] == "plan" else "task"
        segs: Line = [(st, "pink" if st in ("RUNNING", "GRANTED", "QUEUED") else _style(STATE.get(r["status"], "")))]
        if kind == "plan":
            done, total = m.progress(r["agent_id"])
            if total:
                lit = 8 * done // total
                segs = [("▮" * lit, "pink"), ("▯" * (8 - lit), "dark"), (f" {done}/{total}  ", "")] + segs
            elif done:
                segs = [(f"{done} steps done  ", ""), *segs]
        end = right(y + 1 + i, segs, lw - 1)
        put(
            y + 1 + i,
            1,
            [(f"{i + 1:02d}  ", "dim"), ("#", "bold"), (ident if kind == "plan" else ident[-6:], "yel"), (f"  {kind} {r['pool']}", "")],
            end - 1,
        )
    if not tasks:
        put(y + 1, 1, [("empty", "dim")])
    rx = lw + 2
    put(y, rx, [("$ jobs -l", "hi")])
    right(y, [("RUNNING" if v.only_run else "STATE", "dim")])
    kv = 3 if ph >= 9 else 0
    room = ph - 1 - kv
    first = max(0, min(idx - 1 - room // 2, len(jobs) - room))
    for i, j in enumerate(jobs[first : first + room]):
        yy, run, me = y + 1 + i, j.state == "RUN", j is job
        bg = "_row" if run or me else ""
        if bg:
            put(yy, rx - 1, [(" " * (w - rx), "base_row")])
        tail: Line = [(f" {_dur(j.secs(now)):>7}", "dim" + bg), (f" {j.state:>5}", _style(j.state) + bg)]
        if run and w >= 76:
            tail = [(t, s + "_row") for t, s in strip(8 if w < 110 else 12, v.tick + 3 * i, True)] + tail
        end = right(yy, tail)
        put(yy, rx, [("▶ " if me else "· ", ("pink" if me else "dim") + bg), (j.label, ("bold" if run or me else "dim") + bg)], end - 1)
    if kv and job:
        if job.row:
            facts = {"uid": str(job.row.get("uid")), "model": job.row["model_tier"], "tools": f"{job.row['tool_calls']} calls"}
        else:
            facts = {"backend": conv.backend.name, "session": conv.sid[:12], "items": str(len(conv.items))} if conv else {}
        for i, (fact, val) in enumerate(facts.items()):
            put(y + ph - 3 + i, rx, [(fact, "dim")])
            right(y + ph - 3 + i, [(val, "hi" if i == 0 else "bold")])
    y += ph
    if h >= 32:
        put(y, 0, [("─" * lw + "┴" + "─" * (w - lw - 1), "dark")])
        y += 1

    # 4. section bar
    cwd = conv.cwd if conv else m.info.get(job.id, {}).get("cwd", "") if job else ""
    x = put(y, 1, [("[02] chat" if v.chat else "[01] shell", "hi"), ("   ", ""), (clip(clean(_tilde(cwd)), w // 3), "")])
    mode = "live" if live else "idle"
    if v.scroll:
        mode = f"{v.fresh} new below · End" if v.fresh else f"scrolled {v.scroll} · End"
    end = right(y, [(f"agents / {mode}", "pinkb")])
    put(y, x + 3, strip(max(0, min(46, end - x - 6)), v.tick, agent_live if v.chat else live))
    y += 1
    if h >= 32:
        put(y, 0, [("─" * w, "dark")])
        y += 1

    # 5. main area
    mh = h - 2 - y
    if v.chat:
        lines = conv.lines(w - 3, v.expand) if conv else _agent_view(m, job)
        if conv and conv.state == "running":
            lines = [*lines, [(f"{'◐◓◑◒'[v.tick // 2 % 4]} running {_dur(time.monotonic() - conv.started)}  (Ctrl-C stops)", "pink")]]
        total, body = len(lines), mh
    else:
        lines, total, body = [], len(m.stream), mh - 1
    key = (v.chat, job.id if v.chat and job else "", w, v.expand)
    if v.total[0] == key and v.scroll and total > v.total[1]:
        v.scroll, v.fresh = v.scroll + total - v.total[1], v.fresh + total - v.total[1]
    v.total = (key, total)
    v.scroll = max(0, min(v.scroll, total - body))
    v.fresh = v.fresh if v.scroll else 0
    if v.chat:
        shown = lines[max(0, total - v.scroll - mh) : total - v.scroll]
    else:
        shown = _shell(m, v, mh if v.scroll else body)
        shown = shown[: len(shown) - v.scroll]
        if not v.scroll:
            blink: Line = [("█" if v.tick // 5 % 2 == 0 else " ", "pink")]
            who: Line = [("agent-top", "pink"), (":idle$ ", "yel")]
            if job and job.row and agent_live:
                who = [(f"{job.row['model_tier'][:12]}@{job.row.get('uid')}", "pink"), (f":{_short(job.id)}$ ", "yel")]
            shown.append([(now.astimezone().strftime("%H:%M"), "dim"), (" │ ", "dark"), *who, *(blink if v.hide == 0 else [])])
    for i, ln in enumerate(shown):
        put(y + i, 1, ln, w - 1)
    if v.msg:
        right(y + mh - 1, [(f" {clip(clean(v.msg), w - 6)} ", "tab")])
    elif v.fresh:
        right(y + mh - 1, [(f" ▼ {v.fresh} new lines below (End) ", "badge")])

    # 6. input line
    tgt = next((c for c in m.convs if c.id == v.target), None)
    be = tgt.backend if tgt else m.backends.get(v.target)
    head = f"{tgt.backend.name} #{tgt.n}" if tgt else f"new {v.target}"
    x = put(h - 2, 0, [(f" {head} ", "badge"), (" ❯ ", "pinkb")])
    before = v.buf[: v.pos].replace("\n", "⏎")
    while wid(clean(before)) > w - x - 4:  # keep the cursor in view
        before = before[8:]
    cx = put(h - 2, x, [(before, "bold")])
    v.cursor = (h - 2, min(cx, w - 1))
    put(h - 2, cx, [(v.buf[v.pos :].replace("\n", "⏎"), "bold")])
    if not v.buf:
        bad = be.why if be and be.why != "checking" else None
        hint = f"message for {head} in {_tilde(tgt.cwd if tgt else v.cwd)}"
        put(h - 2, x + 1, [(f"unavailable: {bad}", "fail") if bad else (hint, "dim")])

    # 7. status bar
    put(h - 1, 0, [(" " * w, "base_bar")])
    x = put(h - 1, 0, [(f" [{clip(clean(name), 16)}] ", "tab")])
    wins: Line = [
        (f"  0:shell{'' if v.chat else '*'}", ("dim" if v.chat else "bold") + "_bar"),
        (f"  1:chat{'*' if v.chat else ''}  ", ("bold" if v.chat else "dim") + "_bar"),
    ]
    x = put(h - 1, x, wins)
    tail = []
    for st in [s for s in ("RUN", "WAIT", "STALE", "FAIL", "DONE")[: 5 if w >= 90 else 3] if s == "RUN" or s in states]:
        tail += [(f"{st} ", "dim_bar"), (f"{states.count(st)}  ", "hi_bar" if st == "RUN" else "bold_bar")]
    tail.append((now.astimezone().strftime("%H:%M:%S"), "bold_bar"))
    end = right(h - 1, tail)
    put(h - 1, x, [(t, s + "_bar") for t, s in strip(max(0, min(30, end - x - 2)), v.tick, live)])
    return ops


def plain(ops: list[Op], h: int, w: int) -> str:
    grid = [[" "] * w for _ in range(h)]
    for y, x, text, _ in ops:
        for ch in text:
            n = wid(ch)
            if 0 <= y < h and x + n <= w:
                if n == 0:
                    grid[y][max(0, x - 1)] += ch
                else:
                    grid[y][x : x + n] = [ch, *[""] * (n - 1)]
            x += n
    return "\n".join("".join(r).rstrip() for r in grid).rstrip("\n") + "\n"


NAMES = {"\x03": "STOP", "\x05": "EXPAND", "\x06": "RUNNING", "\x0c": "REDRAW", "\x0e": "NEXT", "\x0f": "OPEN", "\x10": "PREV",
         "\x11": "QUIT", "\x14": "VIEW", "\x15": "CLEAR", "\x17": "WORD", "\t": "TAB", "\r": "ENTER", "\n": "ENTER", "\x7f": "BACKSPACE",
         "\b": "BACKSPACE", "\x1b": "ESC"}  # fmt: skip


_SEQ = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|O[@-~])")


def _uid() -> int | str:
    """The id events carry: the numeric uid, or on Windows the user's SID string."""
    if sys.platform == "win32":
        from agent_system.observe import _win

        return _win.user_sid()
    return os.getuid()


def typed(k: str) -> bool:
    """A character that goes into a text. Also every space: fcitx5-lotus types U+202F and takes it back with a Backspace,
    which would else delete the letter before it."""
    return k.isprintable() or unicodedata.category(k) == "Zs"


class App:
    """Keys and conversations; no curses in here. Keys are single characters or the names used in `feed`."""

    def __init__(self, m: Model, cwd: str, extra: dict[str, list[str]] | None = None, only_run: bool = False) -> None:
        self.m, self.extra = m, extra or {}
        self.v = View(cwd=cwd, only_run=only_run)
        self.hist: list[str] = []
        self.hidx = 0
        self.paste = False
        self.quit = self.redraw = False
        self.page = 10
        self.why = ""  # said before it opens
        self.pane: Any = None  # a CLI inside this window (`_wpane.Pane`), and whether it gets the keys
        self.focus = False
        self.ascii = False  # no signs that this terminal may not have
        self.open: tuple[list[str], str, dict[str, str]] | None = None  # argv, cwd, env of the real CLI to run now

    def feed(self, keys: list[str]) -> None:
        i = 0
        while i < len(keys):
            k = keys[i]
            seq = _SEQ.match("".join(x if len(x) == 1 else "\0" for x in keys[i : i + 16])) if k == "\x1b" else None
            if seq:  # a key sequence curses does not know, or a bracketed paste: its newlines are text, not Enter
                i += seq.end()
                self.paste = {"[200~": True, "[201~": False}.get(seq.group()[1:], self.paste)
                self._key({"H": "HOME", "F": "END"}.get(seq.group()[-1], "NONE"))
                continue
            i += 1
            if self.paste:
                self._insert({"\r": "\n"}.get(k, k) if len(k) == 1 else "")
            elif k in NAMES or len(k) > 1:
                self.v.msg = ""
                self._key(NAMES.get(k, k))
            else:
                self.v.msg = ""
                self._insert(k)

    def _insert(self, k: str) -> None:
        v = self.v
        if k and (typed(k) or k in "\n\t") and len(v.buf) < 100_000:
            v.buf, v.pos = v.buf[: v.pos] + k + v.buf[v.pos :], v.pos + 1

    def _key(self, k: str) -> None:
        v = self.v
        if k == "QUIT":
            self.quit = True
        elif k == "REDRAW":
            self.redraw = True
        elif k == "ENTER":
            self.send()
        elif k == "BACKSPACE" and v.pos:
            v.buf, v.pos = v.buf[: v.pos - 1] + v.buf[v.pos :], v.pos - 1
        elif k == "DELETE":
            v.buf = v.buf[: v.pos] + v.buf[v.pos + 1 :]
        elif k == "WORD":
            left = v.buf[: v.pos].rstrip()
            left = left[: max(left.rfind(" "), left.rfind("\n")) + 1]
            v.buf, v.pos = left + v.buf[v.pos :], len(left)
        elif k == "LEFT":
            v.pos = max(0, v.pos - 1)
        elif k == "RIGHT":
            v.pos = min(len(v.buf), v.pos + 1)
        elif k in ("UP", "DOWN"):
            self.hidx = max(0, min(len(self.hist), self.hidx + (1 if k == "DOWN" else -1)))
            v.buf = self.hist[self.hidx] if self.hidx < len(self.hist) else ""
            v.pos = len(v.buf)
        elif k in ("ESC", "CLEAR"):
            if not v.buf and k == "ESC":
                v.sel, v.scroll = None, 0
            v.buf, v.pos, self.hidx = "", 0, len(self.hist)
        elif k == "TAB":
            ring = [*self.m.backends, *(c.id for c in self.m.convs)]
            v.target = ring[(ring.index(v.target) + 1) % len(ring)] if v.target in ring else ring[0]
            if v.target.startswith("conv:"):
                v.sel = v.target
        elif k in ("NEXT", "PREV"):
            jobs = self.m.jobs(v.only_run)
            cur = pick(jobs, v)
            if cur:
                j = jobs[max(0, min(len(jobs) - 1, jobs.index(cur) + (1 if k == "NEXT" else -1)))]
                v.sel, v.scroll = j.id, 0
                v.target = j.id if j.conv else v.target
        elif k == "VIEW":
            v.chat, v.scroll = not v.chat, 0
            cur = pick(self.m.jobs(v.only_run), v)
            v.sel = cur.id if v.chat and cur else v.sel
        elif k == "EXPAND":
            v.expand = not v.expand
        elif k == "RUNNING":
            v.only_run = not v.only_run
        elif k in ("PGUP", "PGDN", "WHEELUP", "WHEELDOWN"):
            v.scroll = max(0, v.scroll + (self.page if k.startswith("PG") else 3) * (1 if k.endswith("UP") else -1))
        elif k == "HOME":
            v.scroll = 1 << 30
        elif k == "END":
            v.scroll = 0
        elif k == "STOP":
            conv = self._conv()
            if conv and conv.proc:
                conv.stop()
                v.msg = f"stopping {conv.backend.name} #{conv.n}…"
            else:
                v.msg = "nothing to stop: select a running conversation started here (Ctrl+Q quits)"
        elif k == "OPEN":
            self.open_cli()

    def _conv(self) -> chat.Conv | None:
        job = pick(self.m.jobs(self.v.only_run), self.v)
        return job.conv if job else None

    def send(self) -> None:
        v, text = self.v, self.v.buf.strip()
        if not text:
            return
        if text == "/cd" or text.startswith("/cd "):
            path = os.path.abspath(os.path.join(v.cwd, os.path.expanduser(text[3:].strip() or "~")))
            if not os.path.isdir(path):
                v.msg = f"no such directory: {path}"
                return
            v.cwd, v.msg = path, f"new conversations start in {path}"
        else:
            conv = next((c for c in self.m.convs if c.id == v.target), None)
            be = conv.backend if conv else self.m.backends[v.target]
            if be.why:
                v.msg = f"{be.name} is unavailable: {be.why}"
                return
            if conv and (conv.state == "running" or conv.queued):
                v.msg = "still running: wait for it, or stop it with Ctrl+C"
                return
            if not conv:
                conv = chat.Conv(len(self.m.convs) + 1, be, v.cwd, self.extra.get(be.name, []), self.m.conv_event)
                self.m.convs.append(conv)
            conv.send(text)
            v.target = v.sel = conv.id
            v.chat, v.scroll, v.only_run = True, 0, False
        self.hist.append(v.buf)
        self.hidx = len(self.hist)
        v.buf, v.pos = "", 0

    def open_cli(self) -> None:
        v, job = self.v, pick(self.m.jobs(self.v.only_run), self.v)
        if job and job.conv:
            c = job.conv
            if c.state == "running":
                v.msg = "still running: stop it with Ctrl+C before opening it in the real CLI"
            elif c.proc:  # never two processes on one session
                v.msg = "its last run is still shutting down: try again in a moment"
            elif not c.sid:
                v.msg = "this conversation has no session id yet"
            else:
                self.open = (c.backend.open(c.sid), c.cwd, chat.private_env())
        elif job and job.row and job.id.startswith("main:") and job.state == "DONE" and job.row.get("uid") == _uid():
            sid, cwd = job.id[5:], self.m.info.get(job.id, {}).get("cwd", "")
            if len(sid) == 36 and sid.replace("-", "").isalnum() and sid[0] != "-" and os.path.isdir(cwd):
                self.open = (self.m.backends["claude"].open(sid), cwd, chat.child_env())
            else:
                v.msg = "its session id or directory is not known"
        else:
            v.msg = "only your own finished sessions can be opened (a running one belongs to its own terminal)"

    def returned(self, argv: list[str]) -> None:
        conv = self._conv()
        if conv:
            conv.state = "done"
            conv.add(
                chat.Item(
                    "note", f"── back from `{' '.join(argv)}`: what was said there is not shown here, but the next message continues it"
                )
            )

    def pump(self) -> bool:
        return any([c.pump() for c in self.m.convs])

    def close(self) -> None:
        """Stop every process started here; nothing else."""
        for c in self.m.convs:
            c.stop()
        end = time.monotonic() + 8  # SIGINT, SIGTERM and SIGKILL come 3 s apart
        while any(c.proc for c in self.m.convs) and time.monotonic() < end:
            self.pump()
            time.sleep(0.05)


def run_tui(app: App) -> None:
    import codecs
    import curses
    import locale
    import signal

    locale.setlocale(locale.LC_ALL, "")
    if sys.platform != "win32":
        app.ascii = locale.nl_langinfo(locale.CODESET).upper() != "UTF-8" or os.environ.get("TERM") == "linux"
    if sys.platform == "win32":  # no nl_langinfo there
        locale.setlocale(locale.LC_CTYPE, ".UTF-8")
    elif locale.nl_langinfo(locale.CODESET).upper() != "UTF-8":
        locale.setlocale(locale.LC_CTYPE, "C.UTF-8")
    m, v = app.m, app.v
    forwarder.log = lambda msg: None  # its warnings must not hit stderr under curses

    def hang_up(*_: Any) -> None:
        for sig in {signal.SIGTERM, getattr(signal, "SIGHUP", signal.SIGTERM)}:  # a second one must not cut the clean-up short
            signal.signal(sig, signal.SIG_IGN)
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, hang_up)
    signal.signal(getattr(signal, "SIGHUP", signal.SIGTERM), hang_up)  # Windows has no SIGHUP
    keymap = {
        curses.KEY_UP: "UP", curses.KEY_DOWN: "DOWN", curses.KEY_LEFT: "LEFT", curses.KEY_RIGHT: "RIGHT", curses.KEY_PPAGE: "PGUP",
        curses.KEY_NPAGE: "PGDN", curses.KEY_HOME: "HOME", curses.KEY_END: "END", curses.KEY_DC: "DELETE",
        curses.KEY_BACKSPACE: "BACKSPACE", curses.KEY_BTAB: "BACKTAB", curses.KEY_ENTER: "ENTER",
    }  # fmt: skip
    wheel_down = getattr(curses, "BUTTON5_PRESSED", 0x200000)
    click = curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED
    if sys.platform == "win32":
        keymap.update(_wintui.keypad(curses))

    def palette() -> dict[str, int]:
        bold, dim, rev = curses.A_BOLD, curses.A_DIM, curses.A_REVERSE
        fg = {"": 0, "dim": dim, "dark": dim, "bold": bold, "pink": 0, "pinkb": bold, "yel": 0, "hi": bold, "fail": bold, "code": 0}
        if not curses.has_colors():
            return {
                **{k + b: a for k, a in fg.items() for b in ("", "_row", "_bar")},
                "badge": rev,
                "tab": rev,
                "base_row": 0,
                "base_bar": 0,
            }
        curses.start_color()
        many = curses.COLORS >= 256
        white, pink, yel, red, grey, dark = (231, 205, 221, 203, 246, 239) if many else (7, 5, 3, 1, 7, 7)
        black, row, bar = (16, 52, 235) if many else (0, 0, 0)
        col = {"dim": grey, "dark": dark, "pink": pink, "pinkb": pink, "yel": yel, "hi": yel, "fail": red, "code": 252 if many else 7}
        pairs: dict[tuple[int, int], int] = {}

        def pair(f: int, b: int) -> int:
            if (f, b) not in pairs:
                pairs[f, b] = len(pairs) + 1
                curses.init_pair(pairs[f, b], f, b)
            return curses.color_pair(pairs[f, b])

        st = {}
        for k, a in fg.items():
            for suffix, b in (("", black), ("_row", row), ("_bar", bar)):
                st[k + suffix] = pair(col.get(k, white), b) | (a if a == bold or not many else 0)
        return {
            **st,
            "badge": pair(black, pink) | bold,
            "tab": pair(black, yel) | bold,
            "base_row": pair(white, row),
            "base_bar": pair(white, bar),
        }

    def cursor(on: int) -> None:
        try:
            curses.curs_set(on)
        except curses.error:
            pass  # e.g. vt100: always visible

    def setup() -> None:
        curses.raw()  # Ctrl+C, Ctrl+Q, Ctrl+S, Ctrl+Z are keys
        curses.mousemask(curses.BUTTON4_PRESSED | wheel_down | click)  # Shift-drag still selects text
        curses.mouseinterval(0)
        if sys.platform != "win32":  # PDCurses reads no escape sequences: see _wintui.mark_paste
            curses.nonl()  # Enter is "\r", so that Ctrl+J ("\n") can be a new line
            sys.stdout.write("\x1b[?2004h")
            sys.stdout.flush()

    # ncurses' get_wch drops a letter whose bytes do not all lie ready, as an input method sends them: read bytes here
    utf8 = codecs.getincrementaldecoder("utf-8")("ignore")

    def keys(scr: Any, wait: int) -> list[str]:
        out: list[str] = []
        if app.pane and app.pane.fd >= 0 and not app.pane.closed:  # what it draws is shown at once
            select.select([sys.stdin, app.pane.fd], [], [], wait / 1000)
            wait = 0
        scr.timeout(wait)
        while len(out) < 20_000:
            try:  # PDCurses reads whole letters itself
                k = scr.get_wch() if sys.platform == "win32" else scr.getch()
            except curses.error:
                break
            except KeyboardInterrupt:
                k = "\x03"
            if k == -1:  # getch has nothing more; get_wch raises instead
                break
            scr.timeout(0)
            if isinstance(k, int) and k < 256 and sys.platform != "win32":
                k = utf8.decode(bytes((k,)))  # "" until the letter is whole
            if isinstance(k, str):
                out.extend(k)
            elif k == curses.KEY_MOUSE:
                try:
                    _, x, y, _, b = curses.getmouse()
                except curses.error:
                    continue
                at = f"CLICK {y} {x}" if b & click else ""
                out.append("WHEELUP" if b & curses.BUTTON4_PRESSED else "WHEELDOWN" if b & wheel_down else at)
            else:
                if sys.platform == "win32" and k == curses.KEY_RESIZE:
                    curses.resize_term(0, 0)  # PDCurses keeps the old size until told
                out.append(keymap.get(k, "REDRAW" if k == curses.KEY_RESIZE else "NONE"))
        if sys.platform == "win32":
            return _wintui.mark_paste([k for k in out if k])
        return [k for k in out if k]

    def real_cli(scr: Any, st: dict[str, int]) -> None:
        assert app.open
        argv, cwd, env = app.open
        app.open = None
        if sys.platform != "win32":
            sys.stdout.write("\x1b[?2004l")
            sys.stdout.flush()
        curses.endwin()
        if app.why:  # before the CLI takes the screen
            print(app.why, flush=True)
            time.sleep(1)
        old = signal.signal(signal.SIGINT, lambda *_: None)  # Ctrl+C belongs to the CLI; a handler, unlike SIG_IGN, is not inherited
        try:
            p = subprocess.Popen(chat.resolve(argv), cwd=cwd, env=env)
            while p.poll() is None:  # other conversations go on meanwhile
                app.pump()
                time.sleep(0.1)
            app.returned(argv)
        except OSError as e:
            v.msg = f"cannot start {argv[0]}: {e.strerror}"
        finally:
            signal.signal(signal.SIGINT, old)
            if sys.platform == "win32":
                _wintui.forget_colours(scr, st["base_row"], st[""])
            scr.clear()
            setup()

    def loop(scr: Any) -> None:
        if hasattr(curses, "set_escdelay"):  # windows-curses has none
            curses.set_escdelay(25)
        m.read_aside()
        st = palette()
        other: Callable[[str], int] = lambda _: st[""]  # noqa: E731
        draw = getattr(app, "draw", None)  # the all-in-one-window app
        if draw:
            st = _wintui.theme(curses)  # Dracula
            other = _wintui.child_colours(curses)
        raw = False
        scr.bkgd(" ", st[""])
        setup()
        start, polled, dirty = time.monotonic(), 0.0, True
        while not app.quit:
            now = time.monotonic()
            old, v.tick = v.tick, int((now - start) * 10)
            if now - polled >= 0.5 or not m.loaded:  # small batches: the history loads without blocking the keys
                if m.poll(2):
                    polled = now
                v.hide, m.untyped = v.hide + m.untyped, 0
                for t in [t for t in m.threads if not t.is_alive()]:
                    m.threads.remove(t)  # said once; `redraw` wipes its traceback off the screen
                    v.msg, app.redraw, dirty = f"{t.name} stopped: what it reads is out of date, restart agent-top", True, True
            v.hide = 0 if v.scroll or v.chat else max(0, v.hide - max(24, v.hide // 4))
            dirty |= app.pump()
            if sys.platform == "win32" and _wintui.resized(curses, scr):  # KEY_RESIZE can be missed
                scr.clear()
                dirty = True
            if draw:  # four frames a second while an agent is at work, else one for the clocks
                due = not m.loaded or v.tick // 10 != old // 10 or (v.moving and v.tick * 2 // 5 != old * 2 // 5)
            else:
                due = v.hide > 0 or not m.loaded or any(j.state == "RUN" for j in m.jobs(True))
                due = (due and v.tick != old) or v.tick // 5 != old // 5
            if dirty or due:
                h, w = scr.getmaxyx()
                app.page = max(3, h // 3)
                scr.erase()
                for y, x, text, s in draw(h, w) if draw else frame(m, h, w, v):
                    try:
                        scr.addstr(y, x, text, st[s] if s in st else other(s))
                    except curses.error:
                        pass  # bottom-right cell
                if h > 2:
                    scr.move(*v.cursor)
                cursor(0)  # else it is seen jumping over the screen while the frame is written
                scr.refresh()
                if v.caret:
                    cursor(1)
            if raw != app.focus:  # the CLI in the pane gets the keys as they come, not curses' names for them
                raw = app.focus
                scr.keypad(not raw)
            got = keys(scr, max(1, 100 - int((time.monotonic() - now) * 1000)) if m.loaded else 1)
            dirty = bool(got)
            app.feed(got)
            if app.redraw:
                scr.clear()
                app.redraw = False
            if app.open and draw and sys.platform != "win32":
                getattr(app, "start_pane")(*scr.getmaxyx())  # noqa: B009
                dirty = True
            elif app.open:
                real_cli(scr, st)
                dirty = True

    restore = _wintui.true_colour() if hasattr(app, "draw") else lambda: None

    def begin(scr: Any) -> None:
        restore()
        loop(scr)

    try:
        curses.wrapper(begin)
    finally:
        restore()
        if sys.platform != "win32":
            for sig in (signal.SIGTERM, signal.SIGHUP):  # a second one must not cut `close` short: it is bounded
                signal.signal(sig, signal.SIG_IGN)
            try:
                sys.stdout.write("\x1b[?2004l")
                sys.stdout.flush()
            except OSError:
                pass  # the terminal is gone
        app.close()


def build_model(args: argparse.Namespace) -> Model:
    home = os.path.expanduser("~")
    spools = args.spool or list(dict.fromkeys(forwarder.default_spools(home) + forwarder.default_spools(home, ALT_EVENTS)))
    flow = {n: p for n, _, p in (s.partition("=") for s in args.flow_log)} if args.flow_log else dict(forwarder.DEFAULT_FLOW_LOGS)
    return Model(spools, flow, args.bridge)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="agent-top", description="Live terminal dashboard of every agent, with a prompt line for claude and opencode."
    )
    ap.add_argument("--once", "--dump", action="store_true", help="print one plain-text frame to stdout and exit")
    ap.add_argument("--spool", action="append", help="spool dir (repeatable; replaces the defaults)")
    ap.add_argument("--flow-log", action="append", metavar="NAME=PATH", help="flow_engine.log (repeatable; replaces the defaults)")
    ap.add_argument("--bridge", default=os.environ.get("AGENT_BRIDGE_DIR", forwarder.VAR_BRIDGE), help="agent-bridge dir; '' disables")
    ap.add_argument("--cwd", default=os.getcwd(), help="working directory of new conversations (default: here; change it live with /cd)")
    ap.add_argument(
        "--model", action="append", default=[], metavar="CLI=MODEL", help="model for new conversations, e.g. claude=haiku (repeatable)"
    )
    ap.add_argument("--no-bell", action="store_true", help="no terminal bell when an agent needs you, finishes or fails")
    args = ap.parse_args(argv)
    if not args.once:
        # everything in one window; imported by name: _wintop imports this module, and a plain import is a cycle
        return int(importlib.import_module("agent_system.observe._wintop").run(args))
    m = build_model(args)
    m.live_only = True
    while not m.poll(max_batches=10**6):
        pass
    size = shutil.get_terminal_size((120, 40))
    if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):  # a pipe there is cp1252 with CRLF
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", newline="\n")
    sys.stdout.write(plain(frame(m, size.lines, size.columns, View(only_run=True, cwd=args.cwd)), size.lines, size.columns))
    return 0


if __name__ == "__main__":
    sys.exit(main())
