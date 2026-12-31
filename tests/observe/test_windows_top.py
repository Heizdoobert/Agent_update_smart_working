"""agent-top on Windows: --once through a cp1252 pipe, and the live TUI in a real (hidden) console."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

# one worker: it opens a real console window and waits for what is painted in it
pytestmark = [pytest.mark.skipif(sys.platform != "win32", reason="Windows only"), pytest.mark.xdist_group("windows_console")]

ROOT = Path(__file__).parents[2]
FIXTURE = Path(__file__).parent / "fixtures" / "nested_capture.jsonl"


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


def test_tui_draws_and_quits_on_ctrl_c_twice(tmp_path: Path) -> None:
    pytest.importorskip("curses")
    from wincon import Console

    cmd = [sys.executable, "-m", "agent_system.observe.top", *argv(tmp_path, spool(tmp_path))]
    with Console(cmd, cols=100, rows=30, env=environ(), pythonpath=ROOT) as con:
        end = time.monotonic() + 60  # for all of them: a frame can be read while it is half painted
        for what in ("older: /history", "AGENT HUB", "TEAM ROLES", "new claude conversation"):
            screen = con.wait_for(what, end - time.monotonic())
        assert "AGENT HUB" in screen and "TEAM ROLES" in screen and "new claude conversation" in screen, screen
        con.keys("^c", "^c")
        assert con.wait(60) == 0
