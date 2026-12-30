"""What agent-top's one window does differently on Linux: process groups, transcripts, account names, theme, terminal."""

from __future__ import annotations

import ast
import json
import os
import select
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

if sys.platform != "linux":
    pytest.skip("Linux only", allow_module_level=True)

import pwd
import termios

from agent_system.observe import _wintop, _wintui, _wtrans, chat, top
from agent_system.observe._winlive import Driver, Live

REPO = Path(__file__).parents[2]
SID = "0f8b6c1e-1111-4222-8333-944455556666"
# starts a child in its own process group, names both, then does what argv[1] says
CLI = """
import json, signal, subprocess, sys, time
if sys.argv[1] == "deaf":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
kid = subprocess.Popen([sys.executable, "-c", "import signal, time; signal.signal(15, signal.SIG_IGN); print(1, flush=True); time.sleep(60)"],
                       stdout=subprocess.PIPE)
kid.stdout.readline()
print(json.dumps({"pid": kid.pid}), flush=True)
sys.stdin.read()
if sys.argv[1] == "deaf":
    time.sleep(60)
"""


class Cli(Driver):
    def __init__(self, mode: str) -> None:
        super().__init__("fake")
        self.mode, self.why, self.child = mode, None, 0

    def launch(self, sid: str) -> list[str]:
        return [sys.executable, "-c", CLI, self.mode]

    def prompt(self, conv: Live, text: str) -> None:
        pass

    def interrupt(self, conv: Live) -> None:
        pass

    def read(self, conv: Any, d: dict[str, Any]) -> None:
        self.child = d["pid"]


def gone(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] in "ZX"
    except FileNotFoundError:
        return True


def until(cond: Callable[[], Any], step: Callable[[], Any] = lambda: None, secs: float = 20) -> None:
    end = time.monotonic() + secs
    while not cond():
        assert time.monotonic() < end, "timed out"
        step()
        time.sleep(0.02)


@pytest.mark.parametrize("mode", ["leaves", "deaf"])
def test_quit_ends_the_whole_process_group(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    monkeypatch.setattr("agent_system.observe._winlive.EXIT_SECS", 0.5)
    be = Cli(mode)
    c = Live(1, be, str(tmp_path), [], lambda *a: None)
    assert c.send("x") and c.proc
    until(lambda: be.child, c.pump)
    pid = c.proc.pid
    assert os.getpgid(pid) == os.getsid(pid) == pid == os.getpgid(be.child) != os.getpgrp()
    c.quit()
    until(lambda: not c.proc, c.pump)
    until(lambda: gone(pid) and gone(be.child), secs=5)


def test_a_linked_file_and_a_pipe_are_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "projects"
    (root / "p").mkdir(parents=True)
    monkeypatch.setattr(_wtrans, "ROOT", str(root))
    path, target = root / "p" / f"{SID}.jsonl", tmp_path / "target"
    target.write_text(json.dumps({"type": "user", "message": {"role": "user", "content": "PRIVATE"}}) + "\n")
    for make, why in ((lambda: path.symlink_to(target), "the file is a link"), (lambda: os.mkfifo(path), "not a regular file")):
        make()
        t = _wtrans.Transcript(str(path))
        t.poll()
        assert [i.text for i in t.items] == [f"not shown: {'it is ' if 'regular' in why else ''}{why}"]
        path.unlink()


def test_accounts_have_names() -> None:
    assert _wintop.account(str(os.getuid())) == pwd.getpwuid(os.getuid()).pw_name
    assert _wintop.account("3999999999") == "3999999999"


def test_another_users_agent_shows_events_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def never(*a: Any) -> None:
        raise AssertionError("looked for its transcript")

    monkeypatch.setattr(_wtrans, "find", never)
    m = _wintop.Model([], {}, "")
    job = _wintop.Job(f"main:{SID}", "running", "x", row={"uid": os.getuid() + 1, "session_id": SID})
    assert m.transcript(job) is None


def test_theme_keeps_the_terminal_palette_and_has_bold() -> None:
    class Curses:
        error = Exception
        A_BOLD, COLORS = 1 << 30, 256

        def has_colors(self) -> bool:
            return True

        def can_change_color(self) -> bool:
            return True

        def init_pair(self, n: int, fg: int, bg: int) -> None:
            assert 0 < n < 64 and 16 <= fg < 256 and 16 <= bg < 256

        def color_pair(self, n: int) -> int:
            return n

    st = _wintui.theme(Curses())  # it has no init_color: calling it would fail
    assert st["bold"] & Curses.A_BOLD and not st[""] & Curses.A_BOLD


def test_modules_parse_on_python_311() -> None:
    for p in (REPO / "agent_system" / "observe").glob("*.py"):
        ast.parse(p.read_text(encoding="utf-8"), str(p), feature_version=(3, 11))


@pytest.mark.parametrize("end", ["Ctrl+C", "hangup"])
def test_the_real_app_draws_quits_and_restores_the_terminal(tmp_path: Path, end: str) -> None:
    master, slave = os.openpty()
    termios.tcsetwinsize(slave, (30, 100))
    before = termios.tcgetattr(slave)
    argv = [sys.executable, "-m", "agent_system.observe.top", "--spool", str(tmp_path), "--flow-log", f"x={tmp_path / 'none'}"]
    pid = os.fork()
    if not pid:
        try:
            os.login_tty(slave)
            os.chdir(tmp_path)
            os.execve(
                sys.executable,
                [*argv, "--bridge", ""],
                {**os.environ, "TERM": "xterm-256color", "PYTHONPATH": str(REPO), "XDG_CONFIG_HOME": str(tmp_path)},
            )
        finally:
            os._exit(99)
    out = b""

    def read() -> None:
        nonlocal out
        if select.select([master], [], [], 0.05)[0]:
            out += os.read(master, 1 << 16)

    try:
        until(lambda: b"AGENT HUB" in out and b"new claude conversation" in out, read)
        if end == "Ctrl+C":
            os.write(master, b"\x03")
            time.sleep(0.3)
            os.write(master, b"\x03")
        else:
            os.kill(pid, signal.SIGHUP)
        got: list[int] = []

        def reap() -> None:
            read()
            p, status = os.waitpid(pid, os.WNOHANG)
            if p:
                got.append(os.waitstatus_to_exitcode(status))

        until(lambda: got, reap)
        read()
        assert got == [0]
        assert out.rindex(b"\x1b[?2004l") > out.rindex(b"\x1b[?2004h") and b"\x1b[?1049l" in out
        assert termios.tcgetattr(slave) == before
        assert b"\x1b]4;" not in out  # no colour of the terminal was redefined
    finally:
        if not got:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
        os.close(master)
        os.close(slave)


def test_top_keeps_enter_and_ctrl_j_apart() -> None:
    assert (_wintop.KEY_NAMES["\r"], _wintop.KEY_NAMES["\n"]) == ("ENTER", "NEWLINE")
    assert top.NAMES["\n"] == "ENTER"


def test_a_group_that_cannot_be_signalled_ends_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """macOS answers EPERM when only the exited CLI is left in the group."""
    proc = subprocess.Popen([sys.executable, "-c", ""], start_new_session=True)
    os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOWAIT)
    asked: list[int] = []

    def refuse(pid: int, _sig: int) -> None:
        asked.append(pid)
        raise PermissionError

    monkeypatch.setattr(os, "killpg", refuse)
    chat._end_group(proc)
    assert asked == [proc.pid] and proc.wait() == 0


_TYPED = """
import sys
from pathlib import Path
from agent_system.observe import _wintop, top

class App(_wintop.App):
    def feed(self, keys):
        super().feed(keys)
        if self.v.buf.endswith("!"):
            Path(sys.argv[1]).write_text(self.v.buf, encoding="utf-8")
            self.quit = True

top.run_tui(App(_wintop.Model([], {"flow": "no-log"}, ""), "."))
"""


def test_a_letter_whose_bytes_come_apart_is_not_lost(tmp_path: Path) -> None:
    env = {**os.environ, "HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / "cfg"), "TERM": "xterm", "LANG": "C.UTF-8"}
    env["PYTHONPATH"] = str(REPO)
    master, slave = os.openpty()
    argv = [sys.executable, "-c", _TYPED, str(tmp_path / "typed")]
    child = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=slave, env=env, cwd=tmp_path, start_new_session=True)
    os.close(slave)
    said = b""

    def read(secs: float = 0.03) -> None:
        nonlocal said
        time.sleep(secs)
        while select.select([master], [], [], 0)[0]:
            try:
                said += os.read(master, 1 << 16)
            except OSError:  # it has closed its side
                return

    try:
        until(lambda: b"?2004h" in said, read)
        read(0.5)
        # Telex as fcitx5-lotus sends it: raw letters, U+202F, Backspaces, the new letters. \xff is a broken byte
        for byte in "ta d\u202f\x7f\x7fđuo\x7f\x7fườ".encode() + b"\xffng!":
            os.write(master, bytes([byte]))
            read()
        until(lambda: child.poll() is not None, read)
    finally:
        child.kill()
        child.wait()
        os.close(master)
    assert (tmp_path / "typed").read_text("utf-8") == "ta đường!", said[-2000:]
