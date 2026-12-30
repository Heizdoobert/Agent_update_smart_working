"""The roles of a team that run on another CLI, as tools of the lead: an MCP server on stdio that claude starts.

One call is one run of that CLI without a terminal: a fixed argument list, no shell, the brief on stdin. What the role may do
comes from the binding (`_wteam._server`), never from the call. Claude asks for the call itself like for any other tool.
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
from typing import Any

from agent_system.observe import _wclaude, _wcodex, _whold, _wopencode, _wpool, _wtail, _wteam, _wtree, chat, redact
from agent_system.observe._winlive import Duty
from agent_system.observe._wrole import TEAM

if sys.platform == "win32":
    from agent_system.observe import _winproc

CLIS: dict[str, Any] = {"claude": _wclaude, "codex": _wcodex, "opencode": _wopencode}  # each with `work` and `worked`
BEAT = 20.0  # seconds between signs of life, so that claude does not take a long job for a dead one
LATE = 5.0  # seconds for the last output; one that could not be ended may keep the pipe open for ever
MOST = 1_000_000  # bytes of an answer: a job that writes more is ended
POOL = _wpool.RESULT * 3 // 2  # characters of the results of other roles that a job gets
LOG = 1 << 16  # bytes kept of the start and of the end of its log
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

    def __init__(self, cwd: str | None = None) -> None:
        self.cwd = cwd  # None = that of this process
        self.proc: subprocess.Popen[bytes] | None = None
        self.gone = self.big = False
        self.out, self.err = bytearray(), bytearray()
        self._lock = threading.Lock()

    def start(self, argv: list[str], env: dict[str, str]) -> subprocess.Popen[bytes] | None:
        pipe = subprocess.PIPE
        popen: Any = subprocess.Popen
        argv = chat.resolve(argv)
        if sys.platform == "win32":
            popen = _winproc.popen
        elif not shutil.which(argv[0]):
            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT))
        else:
            root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            argv = [sys.executable, "-I", "-c", _whold.BOOT, root, str(os.getpid()), *argv]
        with self._lock:
            if not self.gone:
                self.proc = popen(argv, cwd=self.cwd, env=env, start_new_session=True, stdin=pipe, stdout=pipe, stderr=pipe)
            return self.proc

    def talk(self, p: subprocess.Popen[bytes], given: bytes, beat: Any) -> None:
        """Until it has ended, and with it all that it started: only then its pipes are sure to close."""
        ends = [threading.Thread(target=f, args=(p,), daemon=True) for f in (self._read_out, self._read_err)]
        for t in (*ends, threading.Thread(target=_feed, args=(p, given), daemon=True)):
            t.start()
        while True:
            try:
                p.wait(BEAT)
                break
            except subprocess.TimeoutExpired:
                beat()
        if sys.platform == "win32":
            _winproc.close(p)
        for t in ends:
            t.join(LATE)

    def _read_out(self, p: subprocess.Popen[bytes]) -> None:
        assert p.stdout
        while got := os.read(p.stdout.fileno(), 1 << 16):
            if len(self.out) < MOST:
                self.out += got
            elif not self.big:
                self.big = True
                self._end()

    def _read_err(self, p: subprocess.Popen[bytes]) -> None:
        """The log of its work: its first lines and its last ones say all that is needed here."""
        assert p.stderr
        while got := os.read(p.stderr.fileno(), 1 << 16):
            self.err += got
            del self.err[LOG:-LOG]

    def stop(self) -> None:
        with self._lock:
            self.gone = True
        self._end()

    def _end(self) -> None:
        p = self.proc
        if not p or p.poll() is not None:
            return
        if sys.platform == "win32":
            with contextlib.suppress(OSError):  # it ended just now
                _winproc.stop(p, 1)
        else:
            p.terminate()  # `_whold` does the rest, also if this server is killed meanwhile


def _feed(p: subprocess.Popen[bytes], data: bytes) -> None:
    assert p.stdin
    with contextlib.suppress(OSError), p.stdin as f:  # it may end before it has read all
        f.write(data)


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
    if r.get("effort"):  # of a role on claude
        argv = [*argv, "--effort", r["effort"]]
    text = brief
    if r["platform"] != "opencode":  # it has no other place for them that a .cmd shim could take
        text = f"Your role in a team:\n{duty.text}\n\nYour job, from the lead of the team:\n{brief}"
    # what claude gives its own children stays here, like the socket and the token of the session; keys of providers go on
    env = {k: v for k, v in chat.private_env().items() if not k.startswith("CLAUDE")}
    try:
        p = job.start(argv, {**env, **more})
    except OSError as e:
        return f"{name} did not start: {e.strerror or e}", False
    if not p:
        return "stopped before it started", False
    job.talk(p, text.encode(), beat)
    err = job.err.decode("utf-8", "replace")
    said, model, note = cli.worked(job.out.decode("utf-8", "replace"), err, duty.writes)
    head = f"[{name} · {model or r['model']} · {'' if model else 'model as asked for, not confirmed · '}{note}]"
    if job.big:
        return f"{head}\n\n{name} was ended: it wrote more than {MOST // 1000} kB. Its answer began with:\n{said[:2000]}", False
    if p.returncode or not said:
        why = redact.mask_text(err.strip()[-1500:])
        end = "was stopped" if job.gone else f"failed (exit code {p.returncode})" if p.returncode else "gave no answer"
        return f"{head}\n\n{name} {end}.\n{said}\n{why}".strip(), False
    if r["platform"] == "codex" and (why := _wcodex.refused(err, duty.writes, len(job.err) < 2 * LOG)):
        return f"{head}\n\n{name} failed: {why}.\n{said}", False
    return f"{head}\n\n{said}", True


def main(raw: str, pool: str = '""') -> int:
    roles: dict[str, Any] = json.loads(raw)
    folder = str(json.loads(pool))  # with what the other roles reported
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
            r = roles[kind]
            try:
                why = ""
                if r.get("worktree"):
                    job.cwd, why = _wtree.make(os.getcwd(), str(kind))
                # nothing goes below the tail of Dr. Eggbot: he had the results, and wrote what of them this job needs
                tailed = f"\n{_wtail.TAIL_START}\n" in brief and brief.rstrip().endswith("</eggbot>")
                known = _wpool.digest(_wpool.read(folder), POOL)[0] if folder and not tailed else ""
                # the hook says in a field of its own that the pair is there: marker lines in the text may be quoted ones
                if not known:
                    given = brief
                elif p["arguments"].get("tailed") is True:
                    given = f"{brief}\n\n{_wtail.unmarked(known)}"
                else:
                    given = _wtail.below(brief, known)
                if why:  # never in the shared folder instead
                    text, ok = f"the job was not started, no git worktree for it: {why}", False
                else:
                    text, ok = run(str(kind), r, given, job, beat)
            except Exception as e:  # unanswered, the lead would wait for ever
                text, ok = f"the job could not be run: {type(e).__name__}", False
            text = f"{text}\n\n{_wtree.note(job.cwd or '')}".strip()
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
        for job in list(jobs.values()):
            job.stop()
    return 0
