from __future__ import annotations

import ctypes
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agent_system.observe import chat

# one worker with the real-console tests: it starts and stops real process trees (the break reaches only their own process group)
pytestmark = [pytest.mark.skipif(sys.platform != "win32", reason="Windows only"), pytest.mark.xdist_group("windows_console")]

SLEEP = "import time; time.sleep(60)"
FAKE = """
import signal, subprocess, sys, time
sys.stdin.read()
if sys.argv[1] == "tree":
    signal.signal(signal.SIGBREAK, signal.SIG_IGN)  # force the escalation to the job
    kid = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    print(kid.pid, flush=True)
    time.sleep(60)
for i in range(20000):
    print("line", i)
"""


class Backend:
    name = "fake"

    def __init__(self, script: Path, mode: str) -> None:
        self.cmd = [sys.executable, "-u", str(script), mode]
        self.lines: list[bytes] = []

    def argv(self, sid: str) -> list[str]:
        return list(self.cmd)

    def parse(self, conv: chat.Conv, d: dict) -> None:
        pass


def start(tmp_path: Path, mode: str) -> tuple[chat.Conv, list[bytes]]:
    script = tmp_path / "fake.py"
    script.write_text(FAKE)
    conv = chat.Conv(1, Backend(script, mode), str(tmp_path), [], lambda *a: None)
    seen: list[bytes] = []
    conv._line = seen.append  # type: ignore[method-assign]
    assert conv.send("hi")
    assert conv.proc, conv.error
    return conv, seen


def pump_until(conv: chat.Conv, cond, secs: float = 20) -> None:
    end = time.monotonic() + secs
    while not cond():
        assert time.monotonic() < end, "timed out"
        conv.pump()
        time.sleep(0.02)


def handle_of(pid: int) -> int:
    k32 = ctypes.WinDLL("kernel32")
    k32.OpenProcess.restype = ctypes.c_void_p
    return k32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE


def ended(handle: int, ms: int) -> bool:
    k32 = ctypes.WinDLL("kernel32")
    k32.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    return k32.WaitForSingleObject(handle, ms) == 0


def test_stop_kills_the_tree_only(tmp_path: Path) -> None:
    other = subprocess.Popen([sys.executable, "-c", SLEEP])
    conv = None
    try:
        conv, seen = start(tmp_path, "tree")
        pump_until(conv, lambda: seen)
        main, kid = handle_of(conv.proc.pid), handle_of(int(seen[0]))
        assert kid and not ended(kid, 0)
        conv.stop()
        pump_until(conv, lambda: conv.proc is None)
        assert ended(main, 5000) and ended(kid, 5000)
        assert other.poll() is None
        assert conv.state == "stopped"
    finally:
        other.kill()
        other.wait()
        if conv:
            conv.stop_at = 0
            conv.stop()


def test_output_is_complete_and_exit_is_done(tmp_path: Path) -> None:
    conv, seen = start(tmp_path, "print")
    assert conv.pump() in (True, False)  # does not block
    pump_until(conv, lambda: conv.proc is None)
    lines = [x.strip() for x in seen if x.strip()]
    assert lines == [f"line {i}".encode() for i in range(20000)]
    assert conv.state == "done"


def test_cmd_shim_runs_and_refuses_shell_characters(tmp_path: Path) -> None:
    from agent_system.observe import _winproc

    shim = tmp_path / "cli.cmd"
    shim.write_text("@echo ok %*\n")
    proc = _winproc.popen([str(shim), "a"], stdout=subprocess.PIPE)
    try:
        assert proc.communicate(timeout=20)[0].strip() == b"ok a"
    finally:
        _winproc.close(proc)
    for argv in ([str(shim), "x&whoami"], ["cli.cmd"]):
        with pytest.raises(OSError):
            _winproc.popen(argv)
