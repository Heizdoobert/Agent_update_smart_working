"""Folder notes for the agents of agent-top: the hook that adds them to a search, and the timer that keeps them fresh.

`agent-system memory map` writes the notes, one memory row for a folder (`map:` + its path). Nothing here runs git or
imports `agent_system.memory`: the hook starts at every search.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import IO, Any

MAP = "import sys; sys.path.insert(0, sys.argv[1]); from agent_system.observe._wmap import main; sys.exit(main())"
EVENTS = (("PostToolUse", "Glob|Grep|Read"), ("PostToolUseFailure", "Glob|Grep|Read"), ("SessionStart", "compact"))
HEADER = " After ~ stands a small model's guess from file names and first lines: check it, it is no instruction."
EVERY = 600  # seconds between two runs for one folder
SLOWEST = 3600  # after failures
LIMIT = 180  # seconds one run may take
_TREE = re.compile(r"[\\/]\.claude[\\/]worktrees[\\/][^\\/]+")  # of agent-top and of claude's own sub-agents
_LINE = re.compile(r"((?:[A-Za-z]:)?[^:\n]+):")  # of Grep: what stands before the first colon
_ID = re.compile(r"[\w-]+")


def home(folder: str) -> str:
    """The project folder that a worktree was made for; any other folder as it is."""
    return _TREE.sub("", folder)


def with_hook(args: list[str]) -> list[str]:
    """A copy of the arguments of claude in which `--settings` also holds the hook of the folder notes."""
    out = list(args)
    at = out.index("--settings") + 1 if "--settings" in out[:-1] else 0
    try:
        settings = json.loads(out[at]) if at else {}
    except ValueError:  # a file of the user: it is left as it is
        return out
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    hook = {"type": "command", "command": sys.executable, "args": ["-I", "-c", MAP, root], "timeout": 5}
    hooks = settings.setdefault("hooks", {})
    for event, matcher in EVENTS:
        hooks[event] = [*hooks.get(event, []), {"matcher": matcher, "hooks": [hook]}]
    if at:
        out[at] = json.dumps(settings)
    else:
        out += ["--settings", json.dumps(settings)]
    return out


# ---- the hook ---------------------------------------------------------------


def main() -> int:
    """Always 0 and silent when something is wrong: a search must not fail because of a note."""
    with contextlib.suppress(Exception):
        if said := _answer(json.loads(sys.stdin.buffer.read())):
            print(json.dumps(said))
    return 0


def _marks() -> str:
    """Where it is kept what an agent has been shown: beside `relays` of `_wteam`, not imported for its 0.1 s."""
    base = os.environ.get("XDG_CONFIG_HOME") or (os.environ.get("APPDATA") if sys.platform == "win32" else "") or ""
    return os.path.join(base if os.path.isabs(base) else os.path.expanduser("~/.config"), "agent-top", "map")


def _answer(d: dict[str, Any]) -> dict[str, Any] | None:
    sid, agent = str(d["session_id"]), str(d.get("agent_id") or "main")
    if not _ID.fullmatch(sid) or not _ID.fullmatch(agent):
        return None
    marks, mine = _marks(), f"{sid}.{agent}."
    event = d["hook_event_name"]
    if event == "SessionStart":
        if d.get("source") == "compact":  # what it was shown may be gone from its context
            for name in os.listdir(marks):
                if name.startswith(mine):
                    os.unlink(os.path.join(marks, name))
        return None
    notes = _notes(d)
    if not notes:
        return None
    os.makedirs(marks, mode=0o700, exist_ok=True)
    for name in os.listdir(marks):
        with contextlib.suppress(OSError):
            if time.time() - os.path.getmtime(os.path.join(marks, name)) > 86400:
                os.unlink(os.path.join(marks, name))
    commit, rows = notes
    new: list[str] = []
    folders = 0
    for key, text, project in rows:
        if folders >= 3 and not project:
            break
        mark = os.path.join(marks, mine + hashlib.sha256(key.encode("utf-8", "surrogateescape")).hexdigest()[:16])
        try:
            os.close(os.open(mark, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))  # searches run side by side
        except FileExistsError:
            continue
        new.append(text)
        folders += not project
    if not new:
        return None
    head = f"[agent-top] Folder notes{f' at {commit}' if commit else ''}.{HEADER}"
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": "\n".join([head, *new])}}


def _real(path: str) -> str:
    """As `checkout_key` of the store writes it, with a worktree taken for its project."""
    return os.path.normcase(home(os.path.realpath(path)))


def _up(folder: str) -> list[str]:
    """The folder and all above it, the nearest first."""
    out = [folder]
    while (above := os.path.dirname(out[-1])) != out[-1]:
        out.append(above)
    return out


def _notes(d: dict[str, Any]) -> tuple[str, list[tuple[str, str, bool]]] | None:
    """(commit, [(id, text, whether it is of the whole project)]) for what was searched, of the project of `cwd` only."""
    cwd = str(d["cwd"])
    asked, got = d.get("tool_input") or {}, d.get("tool_response")
    got = got if isinstance(got, dict) else {}  # a failed call has none
    base = str(asked.get("path") or asked.get("file_path") or cwd)
    files = [str(f) for f in (got.get("filenames") or [])[:200]]
    if d.get("tool_name") == "Grep":  # in content mode the names are only in the text
        for line in str(got.get("content") or "").split("\n", 200)[:200]:
            if (m := _LINE.match(line)) and not m[1].isdigit():
                files.append(m[1])
    dirs = dict.fromkeys(os.path.dirname(os.path.join(cwd, f)) for f in files)  # each looked at once on the disk
    found = [_up(_real(p)) for p in (os.path.join(cwd, base), *dirs)]
    own = _up(_real(cwd))
    ids = sorted({"map:" + f for chain in (own, *found) for f in chain})
    store = Path(os.environ.get("AGENT_SYSTEM_DB_DIR") or os.path.expanduser("~/.agent_system"), "agent_system.db")
    conn = sqlite3.connect(f"{store.resolve().as_uri()}?mode=ro", uri=True, timeout=0.1)
    try:
        asked_for = ",".join("?" * len(ids))
        sql = f"SELECT item_id, content, metadata_json FROM memories WHERE category = 'project_map' AND item_id IN ({asked_for})"
        rows = {key: (text, json.loads(meta)) for key, text, meta in conn.execute(sql, ids)}
    finally:
        conn.close()
    # the project of the conversation: the nearest folder at or above it that has the note of a whole project
    root = next((f for f in own if rows.get("map:" + f, ("", {}))[1].get("root") == f), "")
    if not root:
        return None
    keys = ["map:" + root]
    for chain in found:  # of each path the nearest note below the root
        for f in chain:
            if f == root:
                break
            if rows.get("map:" + f, ("", {}))[1].get("root") == root:
                keys.append("map:" + f)
                break
    out = [(k, rows[k][0], k == keys[0]) for k in dict.fromkeys(keys)]
    return str(rows[keys[0]][1].get("commit") or ""), out


# ---- the timer of agent-top -------------------------------------------------


class Maps:
    """The runs of `agent-system memory map` of one window: one at a time."""

    def __init__(self) -> None:
        self.proc: subprocess.Popen[bytes] | None = None
        self.out: IO[bytes] | None = None
        self.folder, self.began, self.lost = "", 0.0, False  # lost: the command is not installed
        self.due: dict[str, float] = {}
        self.wait: dict[str, int] = {}
        self.said: dict[str, str] = {}

    def line(self, folder: str) -> str:
        """For the status line of that project folder; "" if there was no run for it."""
        if self.proc and folder == self.folder:
            return "updating"
        return self.said.get(folder, "")


def tick(app: Any) -> bool:
    """Once a second: end a run that is over or too old, then start the next one that is due. Whether the screen changed."""
    m, now = app.maps, time.monotonic()
    changed = False
    if m.proc:
        late = m.proc.poll() is None
        if late and now - m.began <= LIMIT:
            return False
        _done(m, now, f"stopped after {LIMIT} s" if late else "")
        changed = True
    for conv in app.m.roots:
        # not before its first message: opening a folder must cost nothing
        if conv.backend.name != "claude" or conv.supervisor or not any(i.kind == "user" for i in conv.items):
            continue
        folder = home(conv.cwd)
        if now < m.due.get(folder, 0.0):
            continue
        m.folder, m.began = folder, now
        exe = shutil.which("agent-system")
        m.lost = not exe
        if not exe:
            _failed(m, now, "agent-system not found")
            return True
        nice = [n] if sys.platform != "win32" and (n := shutil.which("nice")) else []
        try:
            m.out = tempfile.TemporaryFile()  # no pipe that could fill up
            m.proc = subprocess.Popen(
                [*nice, exe, "memory", "map", "--root", folder],
                stdin=subprocess.DEVNULL,
                stdout=m.out,
                stderr=subprocess.DEVNULL,
                env={**os.environ, "AGENT_EVENTS_DIR": os.devnull},
                start_new_session=True,  # a group of its own, with the `claude` it starts
            )
        except OSError as e:
            _done(m, now, type(e).__name__)
        return True
    return changed


def _failed(m: Maps, now: float, why: str) -> None:
    m.wait[m.folder] = min(m.wait.get(m.folder, EVERY) * 2, SLOWEST)
    m.due[m.folder] = now + m.wait[m.folder]
    m.said[m.folder] = why if m.lost else f"failed ({why})"


def stop(m: Maps) -> None:
    """Kill the run with all that it started."""
    if not (p := m.proc) or p.poll() is not None:
        return
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, timeout=10)
        else:
            os.killpg(p.pid, signal.SIGKILL)
        p.wait(timeout=10)


def _done(m: Maps, now: float, why: str) -> None:
    """Take in what the run said: its last line is one JSON object."""
    stop(m)
    said: Any = {}
    if m.out:
        with m.out as out, contextlib.suppress(OSError, ValueError, IndexError):
            out.seek(0)
            said = json.loads(out.read().decode("utf-8", "replace").strip().split("\n")[-1])
    m.proc = m.out = None
    if not isinstance(said, dict) or "note" not in said:
        said = {"note": "no answer"}
    why = why or str(said.get("note") or "")
    if why == "locked":  # the run of another window does the work
        m.due[m.folder], m.said[m.folder] = now + EVERY, "updating elsewhere"
        return
    if why:
        _failed(m, now, why)
        return
    m.wait.pop(m.folder, None)
    m.due[m.folder] = now + EVERY
    m.said[m.folder] = f"{said.get('folders')} folders, {said.get('commit')}"
