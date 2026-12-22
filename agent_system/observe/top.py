"""agent-top: live terminal dashboard of every agent (stdlib curses only, no network).

Reuses the forwarder's readers (spools, flow_engine logs, agent-bridge ledgers) and roster.apply.
Metadata only: prompt text, tool input/output bodies, task text and plan goals are never rendered.

    python3.11 -m agent_system.observe.top            # live TUI
    python3.11 -m agent_system.observe.top --once     # one plain-text frame to stdout
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import shutil
import sys
import time
from collections import defaultdict, deque
from typing import Any

from agent_system.observe import forwarder, roster

ALT_EVENTS = "/var/lib/agent-events"  # per-uid spools as installed on this host (e.g. agent/)
EV_CAP = 200  # log lines kept per agent
STATE = {"running": "RUN", "done": "DONE", "failed": "FAIL", "idle": "IDLE"}
LOG_META = ("subagent_type", "child_status", "resolved_model", "duration_ms", "source", "reason")  # never prompt_head
_G = {  # 3-row glyphs for the banner
    "A": ("┌─┐", "├─┤", "┴ ┴"), "G": ("┌─┐", "│ ┬", "└─┘"), "E": ("┌─┐", "├┤ ", "└─┘"), "N": ("┌┐┌", "│││", "┘└┘"),
    "T": ("┌┬┐", " │ ", " ┴ "), "S": ("┌─┐", "└─┐", "└─┘"), "Y": ("┬ ┬", "└┬┘", " ┴ "), "M": ("┌┬┐", "│││", "┴ ┴"), " ": ("  ",) * 3,
}  # fmt: skip
BANNER = ["".join(_G[c][i] for c in "AGENT SYSTEM") for i in range(3)]
PANELS = ("agents", "tasks", "log")
Op = tuple[int, int, str, str]  # y, x, text, style


def _ts(s: str | None) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None


def _dur(sec: float) -> str:
    sec = max(0, int(sec))
    h, rem = divmod(sec, 3600)
    return f"{h}h{rem // 60:02d}m" if h else f"{rem // 60}m{rem % 60:02d}s"


def event_line(ev: dict[str, Any]) -> str:
    """One log line from allowlisted metadata only (never input/output/prompt_head)."""
    meta = ev.get("meta") or {}
    t = _ts(ev.get("ts"))
    parts = [t.astimezone().strftime("%H:%M:%S") if t else "--:--:--", f"{ev.get('event') or '?':<18}", ev.get("tool_name") or ""]
    if ev.get("tool_name") == "Agent" and isinstance(meta.get("description"), str):
        parts.append(f'"{meta["description"][:60]}"')
    parts += [f"{k}={str(meta[k])[:40]}" for k in LOG_META if meta.get(k) not in (None, "")]
    if ev.get("model"):
        parts.append(f"model={str(ev['model'])[:40]}")
    return " ".join(p for p in parts if p)


class Model:
    def __init__(self, spools: list[str], flow_logs: dict[str, str], bridge: str) -> None:
        self.args = argparse.Namespace(spool=spools, flow_logs=flow_logs, bridge=bridge)
        self.state: dict[str, Any] = {"files": {}}
        self.rows: dict[str, dict[str, Any]] = {}
        self.pending: dict[str, Any] = {}
        self.log: dict[str, deque[str]] = {}
        self.descs: set[str] = set()  # Agent-tool descriptions: the only free text a row label may show
        self.skipped: dict[str, str] = {}
        forwarder.log = self._note  # forwarder warnings must not hit stderr under curses

    def _note(self, msg: str) -> None:
        self.skipped[msg[:120]] = msg

    def sources(self) -> list[tuple[str, bool]]:
        out = [
            (f"spool:{os.path.basename(d) if d.startswith('/var') else 'home'}", os.access(d, os.R_OK | os.X_OK)) for d in self.args.spool
        ]
        out += [(n, os.access(p, os.R_OK)) for n, p in self.args.flow_logs.items()]
        if self.args.bridge:
            out.append(("bridge", os.access(os.path.join(self.args.bridge, "reports"), os.R_OK | os.X_OK)))
        return out

    def poll(self, max_batches: int = 50) -> None:
        for _ in range(max_batches):
            evs, new = forwarder.collect(self.args, self.state)
            self.state["files"].update(new)
            for ev in evs:
                self.ingest(ev)
            if not evs:
                break
        roster.prune(self.rows, self.pending, forwarder.iso(dt.datetime.now(dt.UTC).isoformat()))
        for k in [k for k in self.log if k not in self.rows]:
            del self.log[k]
        for p in [p for p in self.state["files"] if not os.path.exists(p)]:  # day rollover: old spool files deleted
            del self.state["files"][p]
        if len(self.descs) > 5000:  # ponytail: crude cap; labels fall back to agent_type until re-seen
            self.descs.clear()

    def ingest(self, ev: dict[str, Any]) -> None:
        try:
            roster.apply(self.rows, ev, self.pending)
        except Exception:  # one odd event must never kill the dashboard
            return
        if ev.get("pool", "claude") != "claude":
            return
        meta = ev.get("meta") or {}
        if ev.get("tool_name") == "Agent" and isinstance(meta.get("description"), str) and meta["description"]:
            self.descs.add(meta["description"])
        key = ev.get("agent_id") or f"main:{ev.get('session_id') or ''}"
        self.log.setdefault(key, deque(maxlen=EV_CAP)).append(event_line(ev))

    def label(self, r: dict[str, Any]) -> str:
        if r["agent_id"].startswith("main:"):
            return f"session {r['agent_id'][5:13]}"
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
        return sorted((r for r in self.rows.values() if r["agent_id"].startswith("flow:")), key=lambda r: r["updated_at"], reverse=True)

    def counts(self) -> dict[str, int]:
        c = dict.fromkeys(STATE.values(), 0)
        for _, r in self.agents():
            s = STATE.get(r["status"])
            if s:
                c[s] += 1
        return c


def _elapsed(r: dict[str, Any], now: dt.datetime) -> str:
    a, b = _ts(r["started_at"]), _ts(r.get("ended_at")) or now
    return _dur((b - a).total_seconds()) if a else "?"


def _box(ops: list[Op], y: int, x: int, h: int, w: int, title: str, focus: bool) -> None:
    ops.append((y, x, "┌" + "─" * (w - 2) + "┐", "box"))
    for i in range(1, h - 1):
        ops += [(y + i, x, "│", "box"), (y + i, x + w - 1, "│", "box")]
    ops.append((y + h - 1, x, "└" + "─" * (w - 2) + "┘", "box"))
    ops.append((y, x + 2, f" {title} "[: w - 4], "hi" if focus else "title"))


def _style(status: str) -> str:
    return {"running": "hi", "failed": "fail", "idle": "dim"}.get(status, "")


def frame(m: Model, h: int, w: int, sel: int = 0, focus: str = "agents", only_run: bool = False, scroll: int = 0,
          now: dt.datetime | None = None) -> list[Op]:  # fmt: skip
    """Pure layout: a list of draw ops. Text comes only from metadata (ids, states, tiers, labels, log lines)."""
    now = now or dt.datetime.now(dt.UTC)
    if h < 12 or w < 60:
        return [(0, 0, f"terminal too small ({w}x{h}), need 60x12", "hi")]
    ops: list[Op] = [(i, 1, BANNER[i][: w - 2], "title") for i in range(3)]
    c, tasks = m.counts(), m.tasks()
    bx = len(BANNER[0]) + 4
    cur = next((t for t in tasks if t["status"] in ("queued", "running")), tasks[0] if tasks else None)
    cur_s = f"{cur['agent_id'].split(':', 2)[-1]} {cur['status'].upper()} ({cur['pool']})" if cur else "none"
    if bx + 20 < w:
        ops.append((0, bx, f"current task: {cur_s}"[: w - bx - 1], "hi"))
        ops.append((1, bx, "  ".join(f"{k} {v}" for k, v in c.items())[: w - bx - 1], ""))
        src = "  ".join(f"{n}:{'ok' if ok else 'unavailable'}" for n, ok in m.sources())
        ops.append((2, bx, f"src {src}"[: w - bx - 1], "dim"))
    top, bot = 4, h - 1
    lw = w * 11 // 20
    rw = w - lw
    th = (bot - top) // 2
    # agents panel
    agents = m.agents(only_run)
    sel = min(sel, len(agents) - 1) if agents else 0
    _box(ops, top, 0, bot - top, lw, f"AGENTS ({len(agents)}){' [running only]' if only_run else ''}", focus == "agents")
    inner = bot - top - 2
    first = max(0, sel - inner + 1)
    for i, (d, r) in enumerate(agents[first : first + inner]):
        n = first + i
        txt = f"[{n + 1}] {STATE.get(r['status'], r['status'][:4].upper()):<4} {r.get('uid') or '-':>4} {r['model_tier'][:7]:<7} "
        txt += f"{_elapsed(r, now):>7} {'  ' * d}{m.label(r)}"
        ops.append((top + 1 + i, 1, txt[: lw - 2].ljust(lw - 2), "sel" if n == sel else _style(r["status"])))
    if not agents:
        ops.append((top + 1, 2, "no agents yet", "dim"))
    # task queue panel
    _box(ops, top, lw, th, rw, f"TASK QUEUE ({len(tasks)})", focus == "tasks")
    t_off = scroll if focus == "tasks" else 0
    for i, r in enumerate(tasks[t_off : t_off + th - 2]):
        kind, ident = r["agent_type"] if r["agent_type"] in ("task", "plan", "plan_step") else "task", r["agent_id"].split(":", 3)[-1]
        txt = f"{r['status'].upper()[:7]:<7} {kind:<9} {r['pool'][:14]:<14} {ident}"
        ops.append((top + 1 + i, lw + 1, txt[: rw - 2], _style(r["status"])))
    # event log panel
    chosen = agents[sel][1] if agents else None
    lines = list(m.log.get(chosen["agent_id"], ())) if chosen else []
    lh = bot - top - th - 2
    end = len(lines) - (scroll if focus == "log" else 0)
    shown = lines[max(0, end - lh) : max(0, end)]
    _box(ops, top + th, lw, bot - top - th, rw, f"EVENTS {m.label(chosen) if chosen else '-'}"[: rw - 6], focus == "log")
    for i, line in enumerate(shown):
        ops.append((top + th + 1 + i, lw + 1, line[: rw - 2], ""))
    # status bar
    clock = now.astimezone().strftime("%H:%M:%S")
    bar = f" {clock} | RUN {c['RUN']} DONE {c['DONE']} FAIL {c['FAIL']} IDLE {c['IDLE']} | q quit  j/k select  Tab panel  f running-only"
    ops.append((h - 1, 0, bar[:w].ljust(w - 1), "sel"))
    return ops


def plain(ops: list[Op], h: int, w: int) -> str:
    grid = [[" "] * w for _ in range(h)]
    for y, x, text, _ in ops:
        for i, ch in enumerate(text[: max(0, w - x)]):
            if 0 <= y < h:
                grid[y][x + i] = ch
    return "\n".join("".join(r).rstrip() for r in grid).rstrip("\n") + "\n"


def run_tui(m: Model) -> None:
    import curses
    import locale

    locale.setlocale(locale.LC_ALL, "")

    def loop(scr: Any) -> None:
        curses.curs_set(0)
        st = {
            "": 0,
            "sel": curses.A_REVERSE,
            "dim": curses.A_DIM,
            "title": curses.A_BOLD,
            "hi": curses.A_BOLD,
            "box": 0,
            "fail": curses.A_BOLD,
        }
        if curses.has_colors():
            curses.start_color()
            for i, fg in enumerate((curses.COLOR_MAGENTA, curses.COLOR_YELLOW, curses.COLOR_RED, curses.COLOR_WHITE), 1):
                curses.init_pair(i, fg, curses.COLOR_BLACK)
            scr.bkgd(" ", curses.color_pair(4))
            st.update(title=curses.color_pair(1) | curses.A_BOLD, box=curses.color_pair(1), hi=curses.color_pair(2) | curses.A_BOLD,
                      fail=curses.color_pair(3) | curses.A_BOLD, sel=curses.color_pair(2) | curses.A_REVERSE)  # fmt: skip
        scr.timeout(1000)
        sel, focus, only_run, scroll, last = 0, "agents", False, 0, 0.0
        while True:
            if time.monotonic() - last >= 1:
                m.poll()
                last = time.monotonic()
            h, w = scr.getmaxyx()
            scr.erase()
            for y, x, text, s in frame(m, h, w, sel, focus, only_run, scroll):
                try:
                    scr.addnstr(y, x, text, max(0, w - x), st.get(s, 0))
                except curses.error:
                    pass  # bottom-right cell
            scr.refresh()
            k = scr.getch()
            n = len(m.agents(only_run))
            if k in (ord("q"), ord("Q")):
                return
            if k == 9:
                focus, scroll = PANELS[(PANELS.index(focus) + 1) % 3], 0
            elif k == ord("f"):
                only_run, sel = not only_run, 0
            elif k in (curses.KEY_DOWN, ord("j")):
                sel, scroll = (
                    (min(sel + 1, max(0, n - 1)), scroll)
                    if focus == "agents"
                    else (sel, max(0, scroll - 1 if focus == "log" else scroll + 1))
                )
            elif k in (curses.KEY_UP, ord("k")):
                sel, scroll = (
                    (max(0, sel - 1), scroll) if focus == "agents" else (sel, max(0, scroll + 1 if focus == "log" else scroll - 1))
                )

    curses.wrapper(loop)


def build_model(args: argparse.Namespace) -> Model:
    home = os.path.expanduser("~")
    spools = args.spool or list(dict.fromkeys(forwarder.default_spools(home) + forwarder.default_spools(home, ALT_EVENTS)))
    flow = {n: p for n, _, p in (s.partition("=") for s in args.flow_log)} if args.flow_log else dict(forwarder.DEFAULT_FLOW_LOGS)
    return Model(spools, flow, args.bridge)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="agent-top", description="Live terminal dashboard of every agent (metadata only).")
    ap.add_argument("--once", "--dump", action="store_true", help="print one plain-text frame to stdout and exit")
    ap.add_argument("--spool", action="append", help="spool dir (repeatable; replaces the defaults)")
    ap.add_argument("--flow-log", action="append", metavar="NAME=PATH", help="flow_engine.log (repeatable; replaces the defaults)")
    ap.add_argument("--bridge", default=os.environ.get("AGENT_BRIDGE_DIR", forwarder.VAR_BRIDGE), help="agent-bridge dir; '' disables")
    ap.add_argument("--running", action="store_true", help="start with the running-only filter")
    args = ap.parse_args(argv)
    m = build_model(args)
    if args.once:
        m.poll(max_batches=10**6)
        size = shutil.get_terminal_size((120, 40))
        sys.stdout.write(plain(frame(m, size.lines, size.columns, only_run=args.running), size.lines, size.columns))
        return 0
    run_tui(m)
    return 0


if __name__ == "__main__":
    sys.exit(main())
