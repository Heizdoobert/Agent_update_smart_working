"""The roles of a team that run on another CLI, as tools of the lead: an MCP server on stdio that claude starts.

One call is one run of that CLI without a terminal: a fixed argument list, no shell, the brief on stdin. What the role may do
comes from the binding (`_wteam._server`), never from the call. Claude asks for the call itself like for any other tool.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import threading
from typing import Any

from agent_system.observe import _wcodex, _wopencode, _wteam, chat, redact
from agent_system.observe._winlive import Duty
from agent_system.observe._wrole import TEAM

if sys.platform == "win32":
    from agent_system.observe import _winproc

CLIS: dict[str, Any] = {"codex": _wcodex, "opencode": _wopencode}  # each with `work` and `worked`
BEAT = 20.0  # seconds between signs of life, so that claude does not take a long job for a dead one
GRACE = 3.0
LAST = 0.2  # the same when the lead goes: claude ends its servers with SIGKILL soon after SIGINT
SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string", "description": "the job in 3 to 7 words"},
        "brief": {"type": "string", "description": "all it needs to know: the goal, the paths, the results so far, what counts as done"},
    },
    "required": ["title", "brief"],
}


class Job:
    """One run of a CLI, which can be ended from another thread, also before it has started."""

    def __init__(self) -> None:
        self.proc: subprocess.Popen[bytes] | None = None
        self.gone = False
        self._lock = threading.Lock()

    def start(self, argv: list[str], env: dict[str, str]) -> subprocess.Popen[bytes] | None:
        pipe = subprocess.PIPE
        popen: Any = subprocess.Popen
        if sys.platform == "win32":
            popen = _winproc.popen
        with self._lock:
            if not self.gone:
                self.proc = popen(chat.resolve(argv), env=env, start_new_session=True, stdin=pipe, stdout=pipe, stderr=pipe)
            return self.proc

    def stop(self, grace: float = GRACE) -> None:
        with self._lock:
            self.gone, p = True, self.proc
        if not p or p.poll() is not None:
            return
        if sys.platform == "win32":
            _winproc.stop(p, 1)
            return
        groups = _groups(p.pid)  # before it ends: then nobody knows any more whose they were
        _kill(groups, signal.SIGTERM)
        with contextlib.suppress(subprocess.TimeoutExpired):
            p.wait(grace)
        _kill(groups, signal.SIGKILL)


def _groups(pid: int) -> set[int]:
    """The process groups of that process and of all it started: codex runs each command in a session of its own and leaves it."""
    try:
        said = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,pgid="], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=2).stdout
        rows = [tuple(map(int, ln.split())) for ln in said.splitlines()]
    except (OSError, ValueError, subprocess.TimeoutExpired):
        rows = []
    mine, before = {pid}, 0
    while len(mine) > before:
        before = len(mine)
        mine |= {p for p, parent, _ in rows if parent in mine}
    return {pid, *(group for p, _, group in rows if p in mine)}


def _kill(groups: set[int], sig: int) -> None:
    for group in groups:
        with contextlib.suppress(ProcessLookupError, PermissionError):  # it ended just now
            os.killpg(group, sig)


def tools(roles: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for kind, r in roles.items():
        name = _wteam.PLATFORMS[r["platform"]]
        about = f"Hand a job to the {TEAM[kind][0]} and wait for the answer. {r['about']} {name} with {r['model']} does it. On {name} it "
        out.append({"name": kind, "description": about + _wteam.limits(kind, r["platform"]), "inputSchema": SCHEMA})
    return out


def run(kind: str, r: dict[str, Any], brief: str, job: Job, beat: Any) -> tuple[str, bool]:
    """(what the lead gets, whether it worked). The first line says who really did it."""
    cli, name = CLIS[r["platform"]], _wteam.PLATFORMS[r["platform"]]
    duty = Duty(kind, r["text"], r["writes"], r["shell"])
    argv, more = cli.work(duty, r["model"])
    text = brief
    if r["platform"] == "codex":  # it has no other place for them that a .cmd shim could take
        text = f"Your role in a team:\n{duty.text}\n\nYour job, from the lead of the team:\n{brief}"
    try:
        p = job.start(argv, {**chat.private_env(), **more})
        if not p:
            return "stopped before it started", False
        given: bytes | None = text.encode()
        while True:
            try:
                out, err = p.communicate(given, BEAT)
                break
            except subprocess.TimeoutExpired:
                given = None
                beat()
    except OSError as e:
        return f"{name} did not start: {e.strerror or e}", False
    said, model, note = cli.worked(out.decode("utf-8", "replace"), err.decode("utf-8", "replace"))
    head = f"[{name} · {model or r['model']} · {'' if model else 'model as asked for, not confirmed · '}{note}]"
    if p.returncode or not said:
        why = redact.mask_text(err.decode("utf-8", "replace").strip()[-1500:])
        end = "was stopped" if job.gone else f"failed (exit code {p.returncode})" if p.returncode else "gave no answer"
        return f"{head}\n\n{name} {end}.\n{said}\n{why}".strip(), False
    return f"{head}\n\n{said}", True


def main(raw: str) -> int:
    roles: dict[str, Any] = json.loads(raw)
    lock, jobs = threading.Lock(), dict[Any, Job]()

    def say(d: dict[str, Any]) -> None:
        with lock:
            sys.stdout.buffer.write(json.dumps({"jsonrpc": "2.0", **d}).encode() + b"\n")
            sys.stdout.buffer.flush()

    def call(rid: Any, p: dict[str, Any], job: Job) -> None:
        token, beats = (p.get("_meta") or {}).get("progressToken"), [0]

        def beat() -> None:
            beats[0] += 1
            if token is not None:
                say({"method": "notifications/progress", "params": {"progressToken": token, "progress": beats[0]}})

        kind, brief = p.get("name"), (p.get("arguments") or {}).get("brief")
        if kind not in roles or not isinstance(brief, str) or not brief.strip():
            text, ok = "unknown role" if kind not in roles else "the brief is empty", False
        else:
            try:
                text, ok = run(str(kind), roles[kind], brief, job, beat)
            except Exception as e:  # unanswered, the lead would wait for ever
                text, ok = f"the job could not be run: {type(e).__name__}", False
        jobs.pop(rid, None)
        if not job.gone:
            say({"id": rid, "result": {"content": [{"type": "text", "text": text}], "isError": not ok}})

    ends = (signal.SIGINT, signal.SIGTERM)
    for s in ends:
        signal.signal(s, lambda *_: sys.exit(0))  # through `finally`: no CLI outlives the lead
    try:
        for line in sys.stdin.buffer:
            try:
                d = json.loads(line)
                method, rid, p = d.get("method"), d.get("id"), d.get("params") or {}
            except (ValueError, AttributeError):
                continue
            if method == "tools/call":
                job = jobs[rid] = Job()
                threading.Thread(target=call, args=(rid, p, job), daemon=True).start()
            elif method == "notifications/cancelled":
                if old := jobs.get(p.get("requestId")):
                    threading.Thread(target=old.stop, daemon=True).start()
            elif method == "initialize":
                info = {"name": _wteam.SERVER, "version": "1"}
                version = p.get("protocolVersion") or "2025-06-18"
                say({"id": rid, "result": {"protocolVersion": version, "capabilities": {"tools": {}}, "serverInfo": info}})
            elif method == "tools/list":
                say({"id": rid, "result": {"tools": tools(roles)}})
            elif rid is not None:
                say({"id": rid, "result": {}} if method == "ping" else {"id": rid, "error": {"code": -32601, "message": "not here"}})
    finally:
        for s in ends:  # the next one must not break this off
            signal.signal(s, signal.SIG_IGN)
        last = [threading.Thread(target=job.stop, args=(LAST,)) for job in list(jobs.values())]
        for t in last:
            t.start()
        for t in last:
            t.join()
    return 0
