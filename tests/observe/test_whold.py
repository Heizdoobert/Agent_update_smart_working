"""`_whold` as on macOS: no prctl and no /proc, so the processes are found with `ps`."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from agent_system.observe import _whold

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX only: Windows uses _winproc")

MAC = """import os, sys
sys.path.insert(0, sys.argv[1])
from agent_system.observe import _whold
real = os.path.isdir
os.path.isdir = lambda path: path != "/proc" and real(path)
sys.platform = "darwin"
sys.exit(_whold.main(sys.argv[2:]))
"""
TREE = """import os, subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
with open("pid.tmp", "w") as f:
    f.write(f"{os.getpid()} {child.pid}")
os.replace("pid.tmp", "pid")
time.sleep(60)
"""


def _hold(tmp_path: Path, code: str, path: str | None = None) -> subprocess.Popen[str]:
    root = str(Path(_whold.__file__).parents[2])
    argv = [sys.executable, "-I", "-c", MAC, root, str(os.getpid()), sys.executable, "-c", code]
    env = None if path is None else {**os.environ, "PATH": path}
    return subprocess.Popen(argv, cwd=tmp_path, env=env, stderr=subprocess.PIPE, text=True)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _soon(true: Callable[[], bool]) -> None:
    end = time.monotonic() + 20
    while not true():
        assert time.monotonic() < end
        time.sleep(0.02)


def _stop_tree(tmp_path: Path, path: str | None, ended: int) -> str:
    """Stops a job with a child and a grandchild; the first `ended` of them must be gone then. Gives the log."""
    p, pids = _hold(tmp_path, TREE, path), []
    try:
        _soon((tmp_path / "pid").exists)
        pids = [int(x) for x in (tmp_path / "pid").read_text().split()]
        p.terminate()
        assert p.wait(30) == 143
        _soon(lambda: not any(map(_alive, pids[:ended])))
    finally:
        p.kill()
        for pid in pids:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
    return p.communicate(timeout=30)[1]  # one that was left behind holds the pipe until here


def test_stop_ends_child_and_grandchild_without_proc(tmp_path: Path) -> None:
    assert _stop_tree(tmp_path, None, 2) == ""


def test_stop_without_ps_ends_the_direct_child_and_says_so(tmp_path: Path) -> None:
    assert "_whold: ps failed" in _stop_tree(tmp_path, str(tmp_path), 1)


@pytest.mark.parametrize("ps", [True, False], ids=["ps", "no ps"])
def test_the_exit_code_of_the_job_is_kept_without_proc(tmp_path: Path, ps: bool) -> None:
    p = _hold(tmp_path, "raise SystemExit(3)", None if ps else str(tmp_path))
    err = p.communicate(timeout=30)[1]
    assert p.returncode == 3 and ("_whold: ps failed" in err) is not ps
