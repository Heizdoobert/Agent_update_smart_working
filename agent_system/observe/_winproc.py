"""Windows process control for chat.py: each CLI runs in a Job Object, so stop reaches only the tree it started."""

from __future__ import annotations

import ctypes
import os
import signal
import subprocess
import sys
from ctypes import wintypes
from typing import Any

__all__ = ["close", "popen", "stop"]

if sys.platform == "win32":
    _CREATE_SUSPENDED = 0x4
    _KILL_ON_JOB_CLOSE = 0x2000
    _EXTENDED_LIMIT_INFORMATION = 9

    class _Basic(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _Extended(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _Basic),
            ("IoInfo", ctypes.c_uint64 * 6),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _ntdll = ctypes.WinDLL("ntdll")
    _k32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    _k32.CreateJobObjectW.restype = wintypes.HANDLE
    _k32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    _k32.SetInformationJobObject.restype = wintypes.BOOL
    _k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    _k32.AssignProcessToJobObject.restype = wintypes.BOOL
    _k32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    _k32.TerminateJobObject.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _k32.CloseHandle.restype = wintypes.BOOL
    _ntdll.NtResumeProcess.argtypes = (wintypes.HANDLE,)
    _ntdll.NtResumeProcess.restype = ctypes.c_long

    def _check(ok: Any) -> Any:
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())
        return ok

    def _refuse_unsafe(argv: list[str]) -> None:
        # A name that is not absolute would be searched for in the current directory too.
        if not os.path.isabs(argv[0]):
            raise OSError(0, f"{argv[0]} not found on PATH")
        # Batch files (npm shims) go through cmd.exe, which reinterprets these even inside an argument.
        if argv[0].lower().endswith((".cmd", ".bat")) and any(c in a for a in argv for c in '&|<>^%!"\r\n'):
            raise OSError(0, "argument is not safe to pass to a batch file")

    def popen(argv: list[str], **kw: Any) -> subprocess.Popen[bytes]:
        """Popen into a fresh kill-on-close job; the process runs only once it is inside. OSError on any failure."""
        _refuse_unsafe(argv)
        kw.pop("start_new_session", None)
        job = _check(_k32.CreateJobObjectW(None, None))
        proc = None
        try:
            info = _Extended()
            info.BasicLimitInformation.LimitFlags = _KILL_ON_JOB_CLOSE
            _check(_k32.SetInformationJobObject(job, _EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)))
            proc = subprocess.Popen(argv, creationflags=_CREATE_SUSPENDED | subprocess.CREATE_NEW_PROCESS_GROUP, **kw)
            handle = int(proc._handle)  # type: ignore[attr-defined]
            _check(_k32.AssignProcessToJobObject(job, handle))
            if _ntdll.NtResumeProcess(handle) < 0:
                raise OSError(0, "cannot resume the process")
        except BaseException:
            if proc:
                proc.kill()  # still suspended: it has run nothing and has no children
                proc.wait()
                for f in (proc.stdin, proc.stdout, proc.stderr):
                    if f:
                        f.close()
            _k32.CloseHandle(job)
            raise
        proc._job = job  # type: ignore[attr-defined]
        return proc

    def stop(proc: subprocess.Popen[bytes], step: int) -> None:
        """Step 0 asks the process group to break; later steps, or a failed break, end the whole job."""
        if step == 0:
            try:
                os.kill(proc.pid, signal.CTRL_BREAK_EVENT)
                return
            except OSError:
                pass  # no shared console
        _check(_k32.TerminateJobObject(proc._job, 1))  # type: ignore[attr-defined]

    def close(proc: subprocess.Popen[bytes]) -> None:
        """Close the job handle, once. Anything the CLI left running in the job ends with it."""
        job, proc._job = getattr(proc, "_job", None), None  # type: ignore[attr-defined]
        if job:
            _k32.CloseHandle(job)
