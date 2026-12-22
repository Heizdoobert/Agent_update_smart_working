"""agent-top on Windows: --once through a cp1252 pipe, and the live TUI in a real (hidden) console."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")

ROOT = Path(__file__).parents[2]
FIXTURE = Path(__file__).parent / "fixtures" / "nested_capture.jsonl"

# Run in its own process: attaching to another console replaces this process's one.
PROBE = r"""
import ctypes as C, sys, time
from ctypes import wintypes as W
k = C.WinDLL("kernel32", use_last_error=True)
k.CreateFileW.restype = W.HANDLE
k.FreeConsole()
assert k.AttachConsole(int(sys.argv[1])), C.get_last_error()
def con(name):
    return W.HANDLE(k.CreateFileW(name, 0xC0000000, 3, None, 3, 0, None))
class COORD(C.Structure):
    _fields_ = [("X", W.SHORT), ("Y", W.SHORT)]
class INFO(C.Structure):
    _fields_ = [("size", COORD), ("cur", COORD), ("attr", W.WORD), ("win", W.SHORT * 4), ("max", COORD)]
class KEY(C.Structure):
    _fields_ = [("down", W.BOOL), ("repeat", W.WORD), ("vk", W.WORD), ("scan", W.WORD), ("ch", W.WCHAR), ("state", W.DWORD)]
class REC(C.Structure):
    _fields_ = [("type", W.WORD), ("key", KEY)]
out, inp = con("CONOUT$"), con("CONIN$")
info = INFO()
assert k.GetConsoleScreenBufferInfo(out, C.byref(info))
buf, n, rows = C.create_unicode_buffer(info.size.X), W.DWORD(), []
for y in range(info.win[1], info.win[3] + 1):
    k.ReadConsoleOutputCharacterW(out, buf, info.size.X, COORD(0, y), C.byref(n))
    rows.append(buf[: n.value].rstrip())
sys.stdout.buffer.write("\n".join(rows).encode("utf-8"))
recs = (REC * 2)(REC(1, KEY(1, 1, 0x51, 0x10, "\x11", 8)), REC(1, KEY(0, 1, 0x51, 0x10, "\x11", 8)))
assert k.WriteConsoleInputW(inp, recs, 2, C.byref(n))
"""


def spool(tmp_path: Path) -> Path:
    from agent_system.observe import hook

    d = tmp_path / "spool"
    d.mkdir()
    lines = [hook.encode(hook.build_event(json.loads(x))) for x in FIXTURE.read_text(encoding="utf-8").splitlines()]
    (d / "events-20261221.jsonl").write_bytes(b"".join(lines))
    return d


def argv(tmp_path: Path, spool_dir: Path) -> list[str]:
    return ["--spool", str(spool_dir), "--flow-log", f"x={tmp_path / 'none'}", "--bridge", ""]


def environ(**extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONUTF8", "PYTHONIOENCODING")}
    return {**env, "PYTHONPATH": str(ROOT), **extra}


def test_once_is_utf8_lf_through_a_cp1252_pipe(tmp_path: Path) -> None:
    cmd = [sys.executable, "-m", "agent_system.observe.top", "--once", *argv(tmp_path, spool(tmp_path))]
    p = subprocess.run(cmd, env=environ(PYTHONIOENCODING="cp1252"), capture_output=True, timeout=60)
    assert p.returncode == 0, p.stderr.decode(errors="replace")
    assert b"\r" not in p.stdout
    assert not p.stdout.decode("utf-8").isascii()


def test_tui_draws_and_quits_on_ctrl_q(tmp_path: Path) -> None:
    pytest.importorskip("curses")
    err = tmp_path / "stderr.txt"
    # stderr goes to a file from inside: handing Popen a handle would also redirect the console handles
    boot = "import sys; sys.stderr = open(sys.argv.pop(1), 'w'); from agent_system.observe import top; sys.exit(top.main())"
    hidden = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=0)
    p = subprocess.Popen(
        [sys.executable, "-c", boot, str(err), *argv(tmp_path, spool(tmp_path))],
        env=environ(), creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=hidden,
    )  # fmt: skip
    try:
        time.sleep(3)
        assert p.poll() is None, err.read_text()
        probe = subprocess.run(
            [sys.executable, "-c", PROBE, str(p.pid)],
            env=environ(PYTHONUTF8="1"),
            capture_output=True,
            timeout=30,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        assert probe.returncode == 0, probe.stderr.decode(errors="replace")
        screen = probe.stdout.decode("utf-8")
        print(screen)
        assert "@agent-top" in screen and "session 29990628" in screen, screen
        assert p.wait(timeout=15) == 0, err.read_text()
    finally:
        if p.poll() is None:
            p.kill()
