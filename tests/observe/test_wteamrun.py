"""The MCP server of `_wteamrun` with a fake codex on PATH: what the lead gets, and that nothing outlives it."""

from __future__ import annotations

import contextlib
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

if sys.platform not in ("win32", "linux"):
    pytest.skip("Windows and Linux only", allow_module_level=True)

from agent_system.observe import _wteam, _wteamrun  # noqa: E402

FAKE = r"""
import os, subprocess, sys, time
text = sys.stdin.read()
box = "read-only" if text.endswith("narrow") else sys.argv[sys.argv.index("-s") + 1]
print("model: gpt-real\nsandbox: " + box + "\nuser\n" + text, file=sys.stderr, flush=True)
job = text.rsplit("\n", 1)[1]
if job == "hang":  # with a command in a session of its own, as the sandbox of the real one starts it
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    with open("pid.tmp", "w") as f:
        f.write(f"{os.getpid()} {child.pid}")
    os.replace("pid.tmp", "pid")
    time.sleep(60)
if job.startswith("leave"):  # a command in the background that made itself a daemon, and still has the pipes
    code = "import os, signal, time; os.fork() and os._exit(0); os.setsid(); signal.signal(signal.SIGTERM, signal.SIG_IGN)"
    code += f"; f = open('{job}.tmp', 'w'); f.write(str(os.getpid())); f.close(); os.rename('{job}.tmp', '{job}'); time.sleep(60)"
    if sys.platform == "win32":
        code = f"import os, time; f = open('{job}', 'w'); f.write(str(os.getpid())); f.close(); time.sleep(60)"
    subprocess.Popen([sys.executable, "-c", code])
    while not (os.path.exists(job) and os.path.getsize(job)):
        time.sleep(0.02)
    end = time.monotonic() + 60
    while job == "leave2" and not os.path.exists("go") and time.monotonic() < end:
        time.sleep(0.02)
if job == "flood":
    while True:
        print("x" * 10000)
if job == "env":
    print(sorted(k for k in os.environ if k.startswith("CLAUDE") or k in ("PROVIDER_API_KEY", "AGENT_EVENTS_DIR", "HOME", "PATH")), os.environ["AGENT_EVENTS_DIR"])
    sys.exit()
LOG = {  # as codex 0.175.0 writes them
    "rejected": "exec\ncmd in /x\n2026-01-01T00:00:00.1Z ERROR codex_core::tools::router: error=exec_command failed: "
    'CreateProcess { message: "Rejected(\\"approval request failed\\")" }\n exited 1:\n',
    "ran": "exec\ncmd in /x\n exited 1 in 52ms:\n",
}
if job in ("rejected", "mixed"):
    print("codex\n" + LOG["rejected"] + (LOG["ran"] if job == "mixed" else ""), file=sys.stderr)
if job == "fail":
    print("no such model", file=sys.stderr)
    sys.exit(3)
if job != "silent":
    print("did: " + job + (" with the role" if "Only look." in text else ""))
"""


class Lead:
    def __init__(self, folder: Path) -> None:
        cfg = _wteam.defaults()
        cfg["reviewer"] = {**_wteam.bound(cfg["reviewer"], "codex", "gpt-x"), "prompt": "Only look."}
        args = _wteam.launch_args(cfg, str(folder / "pool" / "me.json"))
        entry = json.loads(args[args.index("--mcp-config") + 1])["mcpServers"][_wteam.SERVER]
        pipe = subprocess.PIPE
        self.p = subprocess.Popen([entry["command"], *entry["args"]], cwd=folder, stdin=pipe, stdout=pipe)
        self.got: queue.Queue[dict[str, Any]] = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self.p.stdout
        for line in self.p.stdout:
            self.got.put(json.loads(line))

    def say(self, **d: Any) -> None:
        assert self.p.stdin
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", **d}).encode() + b"\n")
        self.p.stdin.flush()

    def ask(self, method: str, **params: Any) -> dict[str, Any]:
        self.say(id=1, method=method, params=params)
        return self.got.get(timeout=30)

    def job(self, brief: Any, name: str = "reviewer") -> tuple[str, bool]:
        r = self.ask("tools/call", name=name, arguments={"title": "t", "brief": brief})["result"]
        return r["content"][0]["text"], r["isError"]


@pytest.fixture
def lead(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Lead]:
    path = tmp_path / "bin"  # not where the job works: Windows would find it there first, and `_winproc` refuses that
    path.mkdir()
    (path / "fake.py").write_text(FAKE)
    if sys.platform == "win32":  # as npm installs it
        (path / "codex.cmd").write_text(f'@"{sys.executable}" "%~dp0fake.py" %*\n')
    else:
        (path / "codex").write_text(f"#!/bin/sh\nexec '{sys.executable}' '{path}/fake.py' \"$@\"\n")
        (path / "codex").chmod(0o755)
    monkeypatch.setenv("PATH", f"{path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))  # not the config of this computer
    one = Lead(tmp_path)
    try:
        yield one
    finally:
        one.p.kill()
        one.p.wait()
        left = _inside(tmp_path)
        end = time.monotonic() + 20
        while left and time.monotonic() < end:
            time.sleep(0.02)
            left = _inside(tmp_path)
        for pid in left:  # of this test only: nothing else works in its folder
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
    assert not left, "the job outlived its server"


def _inside(folder: Path) -> list[int]:
    """What works in that folder: each process of a job here. Windows ends them with the job object of the server."""
    out = []
    for p in Path("/proc").glob("[0-9]*") if sys.platform != "win32" else ():
        with contextlib.suppress(OSError):
            if os.readlink(p / "cwd") == str(folder):
                out.append(int(p.name))
    return out


def soon(cond: Callable[[], object], secs: float = 20) -> None:
    end = time.monotonic() + secs
    while not cond():
        assert time.monotonic() < end
        time.sleep(0.02)


def test_it_names_its_tools_and_what_they_may_do(lead: Lead) -> None:
    assert lead.ask("initialize", protocolVersion="2025-11-25")["result"]["protocolVersion"] == "2025-11-25"
    (tool,) = lead.ask("tools/list")["result"]["tools"]
    assert tool["name"] == "reviewer" and "Codex with gpt-x" in tool["description"]
    assert _wteam.limits("reviewer", "codex") in tool["description"]
    assert lead.ask("server/discover")["error"]["code"] == -32601


def test_a_job_gets_its_brief_and_nothing_of_the_other_roles(lead: Lead, tmp_path: Path) -> None:
    run = {"key": "k", "conv": "conv:1", "lead": "", "role": "researcher", "folder": "f", "began": 1.0, "state": "done"}
    run |= {"ended": time.time(), "result": ["the port is 4711"]}
    (tmp_path / "pool").mkdir()
    (tmp_path / "pool" / "me.json").write_text(json.dumps({"runs": [run]}))
    text, bad = lead.job("which port?")
    assert not bad and "did: which port?" in text and "4711" not in text


def test_the_first_line_says_who_did_it(lead: Lead) -> None:
    assert lead.job("look") == ("[Codex · gpt-real · sandbox read-only]\n\ndid: look with the role", False)
    text, bad = lead.job("fail")
    assert bad and text.startswith("[Codex · gpt-real · ") and "failed (exit code 3)" in text and "no such model" in text
    text, bad = lead.job("silent")
    assert bad and "gave no answer" in text


def test_a_job_that_could_not_work_is_a_failure(lead: Lead) -> None:
    text, bad = lead.job("rejected")
    assert bad and "every command it tried was rejected" in text and "did: rejected" in text
    assert lead.job("mixed")[1] is False  # rejecting what the sandbox does not allow is normal


@pytest.mark.parametrize(("writes", "bad"), [(True, True), (False, False)])
def test_a_narrower_sandbox_than_asked_for_is_a_failure(lead: Lead, tmp_path: Path, writes: bool, bad: bool) -> None:
    role = {"platform": "codex", "model": "gpt-x", "text": "t", "writes": writes, "shell": True}
    text, ok = _wteamrun.run("builder", role, "narrow", _wteamrun.Job(), lambda: None)
    assert ok is not bad and ("read-only although workspace-write was asked for" in text) is bad


def test_what_is_no_job_is_refused(lead: Lead) -> None:
    assert lead.job("look", "builder") == ("unknown role", True)  # it runs on claude
    for brief in ("", " ", None, 5):
        assert lead.job(brief) == ("the brief is empty", True)


def test_a_cli_that_is_missing_is_said(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    role = {"platform": "codex", "model": "gpt-x", "text": "t", "writes": False, "shell": True}
    text, ok = _wteamrun.run("reviewer", role, "look", _wteamrun.Job(), lambda: None)
    assert text.startswith("Codex did not start: ") and not ok


def test_what_a_job_leaves_behind_ends_with_it_and_only_that(lead: Lead, tmp_path: Path) -> None:
    lead.say(id=7, method="tools/call", params={"name": "reviewer", "arguments": {"brief": "leave2"}})
    soon((tmp_path / "leave2").exists)
    other = int((tmp_path / "leave2").read_text())
    assert lead.job("leave1") == ("[Codex · gpt-real · sandbox read-only]\n\ndid: leave1 with the role", False)
    assert not _alive(int((tmp_path / "leave1").read_text())) and _alive(other)  # of the job beside it
    (tmp_path / "go").touch()
    assert lead.got.get(timeout=30)["id"] == 7 and not _alive(other)


def test_a_job_that_writes_without_end_is_ended(lead: Lead) -> None:
    text, bad = lead.job("flood")
    assert bad and "was ended: it wrote more than 1000 kB" in text and len(text) < 5000


def test_the_log_is_kept_from_both_ends() -> None:
    job, (r, w) = _wteamrun.Job(), os.pipe()

    class P:
        stderr = open(r, "rb")

    with P.stderr:
        t = threading.Thread(target=job._read_err, args=(P,))
        t.start()
        with open(w, "wb") as f:
            f.write(b"first" + b"x" * 5_000_000 + b"last")
        t.join()
    assert len(job.err) == 2 * _wteamrun.LOG and job.err.startswith(b"first") and job.err.endswith(b"last")


def test_the_session_of_the_lead_stays_with_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    for name in ("CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDECODE", "PROVIDER_API_KEY", "HOME"):
        monkeypatch.setenv(name, "x")
    text, _ = request.getfixturevalue("lead").job("env")
    assert text.endswith(f"['AGENT_EVENTS_DIR', 'HOME', 'PATH', 'PROVIDER_API_KEY'] {os.devnull}")


@pytest.mark.parametrize("how", ["cancelled", "end of stdin", "SIGINT", "SIGTERM", "SIGKILL"])
def test_nothing_goes_on_without_the_lead(lead: Lead, tmp_path: Path, how: str) -> None:
    if how.startswith("SIG") and sys.platform == "win32":
        pytest.skip("no signals there")
    lead.say(id=7, method="tools/call", params={"name": "reviewer", "arguments": {"brief": "hang"}})
    pid = tmp_path / "pid"
    soon(pid.exists)
    assert all(_alive(int(p)) for p in pid.read_text().split())
    if how == "cancelled":
        lead.say(method="notifications/cancelled", params={"requestId": 7})
    elif how == "end of stdin":
        assert lead.p.stdin
        lead.p.stdin.close()
    else:
        lead.p.send_signal(getattr(signal, how))
    soon(lambda: not any(_alive(int(p)) for p in pid.read_text().split()))
    if how == "cancelled":  # it is not answered, and the server goes on
        assert lead.job("look")[1] is False
    else:
        lead.p.wait(5)


def _alive(pid: int) -> bool:
    if sys.platform == "win32":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
        return str(pid) in out
    return Path(f"/proc/{pid}").exists()


def test_an_agent_top_from_before_an_update_still_starts_the_server() -> None:
    done = subprocess.run([sys.executable, "-c", _wteam.BOOT, str(Path(__file__).parents[2]), "{}", "pool-folder"], input=b"", capture_output=True)
    assert (done.returncode, done.stderr) == (0, b"")
