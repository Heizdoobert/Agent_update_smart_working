"""The MCP server of `_wteamrun` with a fake codex on PATH: what the lead gets, and that nothing outlives it."""

from __future__ import annotations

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
print("model: gpt-real\nsandbox: " + sys.argv[sys.argv.index("-s") + 1] + "\nuser\n" + text, file=sys.stderr, flush=True)
job = text.rsplit("\n", 1)[1]
if job == "hang":  # with a command in a session of its own, as the sandbox of the real one starts it
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    with open("pid.tmp", "w") as f:
        f.write(f"{os.getpid()} {child.pid}")
    os.replace("pid.tmp", "pid")
    time.sleep(60)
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
        args = _wteam.launch_args(cfg)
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
    (tmp_path / "fake.py").write_text(FAKE)
    if sys.platform == "win32":  # as npm installs it
        (tmp_path / "codex.cmd").write_text(f'@"{sys.executable}" "%~dp0fake.py" %*\n')
    else:
        (tmp_path / "codex").write_text(f"#!/bin/sh\nexec '{sys.executable}' '{tmp_path}/fake.py' \"$@\"\n")
        (tmp_path / "codex").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    one = Lead(tmp_path)
    yield one
    one.p.kill()
    one.p.wait()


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


def test_the_first_line_says_who_did_it(lead: Lead) -> None:
    assert lead.job("look") == ("[Codex · gpt-real · sandbox read-only]\n\ndid: look with the role", False)
    text, bad = lead.job("fail")
    assert bad and text.startswith("[Codex · gpt-real · ") and "failed (exit code 3)" in text and "no such model" in text
    text, bad = lead.job("silent")
    assert bad and "gave no answer" in text


def test_what_is_no_job_is_refused(lead: Lead) -> None:
    assert lead.job("look", "builder") == ("unknown role", True)  # it runs on claude
    for brief in ("", " ", None, 5):
        assert lead.job(brief) == ("the brief is empty", True)


def test_a_cli_that_is_missing_is_said(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    role = {"platform": "codex", "model": "gpt-x", "text": "t", "writes": False, "shell": True}
    text, ok = _wteamrun.run("reviewer", role, "look", _wteamrun.Job(), lambda: None)
    assert text.startswith("Codex did not start: ") and not ok


@pytest.mark.parametrize("how", ["cancelled", "end of stdin", "SIGINT", "SIGTERM"])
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
