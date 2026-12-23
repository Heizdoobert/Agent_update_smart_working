"""Linux: runs one job of `_wteamrun`, and ends whatever that CLI leaves behind.

A command that a CLI put into the background, or that made itself a daemon, belongs to nobody once the CLI is gone. This process
is a "child subreaper": the kernel makes it the parent of those. All below it is therefore of this one job and nothing else is,
also while other jobs run beside it. SIGTERM ends the job, and so does the end of the server that started it, however it ended.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import signal
import subprocess
import sys
import time

BOOT = "import sys; sys.path.insert(0, sys.argv[1]); from agent_system.observe._whold import main; sys.exit(main(sys.argv[2:]))"
GRACE = 3.0
HARD = 10.0  # one that cannot be killed, e.g. it hangs in the kernel, is left behind then
_PDEATHSIG, _SUBREAPER = 1, 36  # of prctl


def main(argv: list[str]) -> int:
    """`argv` is the pid of the server, and then the command. Gives its exit code."""
    signal.signal(signal.SIGTERM, _stop)
    prctl = ctypes.CDLL(None).prctl
    prctl(_SUBREAPER, 1, 0, 0, 0)
    prctl(_PDEATHSIG, signal.SIGTERM, 0, 0, 0)
    if os.getppid() != int(argv[0]):  # it ended before that
        return 143
    try:
        try:
            code = subprocess.Popen(argv[1:], start_new_session=True).wait()
            return code if code >= 0 else 128 - code
        finally:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
    finally:  # nothing breaks this off: one that came before that line got here, too, and it was the last
        _signal(signal.SIGTERM)
        end = time.monotonic() + GRACE
        while _left() and time.monotonic() < end + HARD:
            if time.monotonic() > end:
                _signal(signal.SIGKILL)  # again and again: one of them may just have started another
            time.sleep(0.02)


def _stop(*_: object) -> None:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)  # the end of the server sends one more, soon after the first
    sys.exit(143)


def _left() -> bool:
    """Whether anything of the job still runs. Everything below this process ends up as its child."""
    try:
        while os.waitpid(-1, os.WNOHANG)[0]:
            pass
    except ChildProcessError:
        return False
    return True


def _signal(sig: int) -> None:
    parents: dict[int, int] = {}
    for name in filter(str.isdigit, os.listdir("/proc")):
        with contextlib.suppress(OSError, ValueError), open(f"/proc/{name}/stat", "rb") as f:
            parents[int(name)] = int(f.read().rpartition(b")")[2].split()[1])
    mine, before = {os.getpid()}, 0
    while len(mine) > before:
        before = len(mine)
        mine |= {pid for pid, parent in parents.items() if parent in mine}
    for pid in mine - {os.getpid()}:
        with contextlib.suppress(ProcessLookupError, PermissionError):  # it ended just now, or runs as another user
            os.kill(pid, sig)
