"""Windows primitives for hook.py and forwarder.py (stdlib ctypes only). Imported on win32 only.

Identities are SID strings. Every check fails closed: a failed query refuses the file.
"""

from __future__ import annotations

import ctypes
import dataclasses
import datetime as dt
import functools
import msvcrt
import os
import stat
import sys
from ctypes import wintypes as W
from typing import Any

assert sys.platform == "win32"  # tells the type checker to skip this module elsewhere

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_adv = ctypes.WinDLL("advapi32", use_last_error=True)

_INVALID = W.HANDLE(-1).value
_GENERIC_READ, _READ_CONTROL, _SYNCHRONIZE, _APPEND_DATA = 0x80000000, 0x20000, 0x100000, 0x4
_SHARE_ALL = 0x1 | 0x2 | 0x4  # read | write | delete
_OPEN_EXISTING, _OPEN_ALWAYS = 3, 4
_OPEN_REPARSE, _BACKUP = 0x00200000, 0x02000000
_ATTR_DIR, _ATTR_REPARSE = 0x10, 0x400
_TOKEN_USER, _TOKEN_OWNER = 1, 4


class _Info(ctypes.Structure):
    _fields_ = [
        ("attrs", W.DWORD), ("ctime", W.FILETIME), ("atime", W.FILETIME), ("mtime", W.FILETIME), ("volume", W.DWORD),
        ("size_hi", W.DWORD), ("size_lo", W.DWORD), ("nlink", W.DWORD), ("index_hi", W.DWORD), ("index_lo", W.DWORD),
    ]  # fmt: skip


def _sig(dll: Any, name: str, res: Any, *args: Any) -> Any:
    f = getattr(dll, name)
    f.restype, f.argtypes = res, list(args)
    return f


_PV, _PPV = ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
_PDW = ctypes.POINTER(W.DWORD)
_CreateFileW = _sig(_k32, "CreateFileW", W.HANDLE, W.LPCWSTR, W.DWORD, W.DWORD, _PV, W.DWORD, W.DWORD, W.HANDLE)
_CloseHandle = _sig(_k32, "CloseHandle", W.BOOL, W.HANDLE)
_GetInfo = _sig(_k32, "GetFileInformationByHandle", W.BOOL, W.HANDLE, ctypes.POINTER(_Info))
_GetFileType = _sig(_k32, "GetFileType", W.DWORD, W.HANDLE)
_WriteFile = _sig(_k32, "WriteFile", W.BOOL, W.HANDLE, _PV, W.DWORD, _PDW, _PV)
_LocalFree = _sig(_k32, "LocalFree", _PV, _PV)
_CreateDirectoryW = _sig(_k32, "CreateDirectoryW", W.BOOL, W.LPCWSTR, _PV)
_SddlToSd = _sig(_adv, "ConvertStringSecurityDescriptorToSecurityDescriptorW", W.BOOL, W.LPCWSTR, W.DWORD, _PPV, _PDW)
_GetCurrentProcess = _sig(_k32, "GetCurrentProcess", W.HANDLE)
_OpenProcessToken = _sig(_adv, "OpenProcessToken", W.BOOL, W.HANDLE, W.DWORD, ctypes.POINTER(W.HANDLE))
_GetTokenInformation = _sig(_adv, "GetTokenInformation", W.BOOL, W.HANDLE, ctypes.c_int, _PV, W.DWORD, _PDW)
_GetSecurityInfo = _sig(_adv, "GetSecurityInfo", W.DWORD, W.HANDLE, ctypes.c_int, W.DWORD, _PPV, _PPV, _PPV, _PPV, _PPV)
_SidToString = _sig(_adv, "ConvertSidToStringSidW", W.BOOL, _PV, ctypes.POINTER(_PV))
_StringToSid = _sig(_adv, "ConvertStringSidToSidW", W.BOOL, W.LPCWSTR, _PPV)
_LookupAccountSidW = _sig(_adv, "LookupAccountSidW", W.BOOL, W.LPCWSTR, _PV, W.LPWSTR, _PDW, W.LPWSTR, _PDW, _PDW)


class Refused(Exception):
    """The path was opened but is not acceptable; the message is the reason (never content)."""


@dataclasses.dataclass
class Stat:
    st_size: int
    st_ino: int
    st_nlink: int
    st_mode: int
    st_mtime: float
    st_uid: str


def _err() -> OSError:
    return ctypes.WinError(ctypes.get_last_error())


# ---- identities ------------------------------------------------------------


def _sid_str(sid: Any) -> str:
    out = ctypes.c_void_p()
    if not _SidToString(sid, ctypes.byref(out)) or not out.value:
        raise _err()
    try:
        return ctypes.wstring_at(out.value)
    finally:
        _LocalFree(out)


def _token_sid(cls: int) -> str:
    tok = W.HANDLE()
    if not _OpenProcessToken(_GetCurrentProcess(), 0x8, ctypes.byref(tok)):  # TOKEN_QUERY
        raise _err()
    try:
        buf, n = ctypes.create_string_buffer(512), W.DWORD()
        if not _GetTokenInformation(tok, cls, buf, len(buf), ctypes.byref(n)):
            raise _err()
        return _sid_str(ctypes.c_void_p.from_buffer(buf).value)  # both structs start with the PSID
    finally:
        _CloseHandle(tok)


@functools.cache
def user_sid() -> str:
    return _token_sid(_TOKEN_USER)


@functools.cache
def _my_owners() -> frozenset[str]:
    """Owners of objects this process creates: the user, or the token default owner (Administrators when elevated)."""
    return frozenset((user_sid(), _token_sid(_TOKEN_OWNER)))


def name_of_sid(sid: str) -> str:
    psid = ctypes.c_void_p()
    if not isinstance(sid, str) or not _StringToSid(sid, ctypes.byref(psid)):
        return str(sid)
    try:
        name, dom = ctypes.create_unicode_buffer(257), ctypes.create_unicode_buffer(257)
        n, d, use = W.DWORD(257), W.DWORD(257), W.DWORD()
        ok = _LookupAccountSidW(None, psid, name, ctypes.byref(n), dom, ctypes.byref(d), ctypes.byref(use))
        return name.value if ok and name.value else sid
    finally:
        _LocalFree(psid)


def user_name() -> str:
    return os.environ.get("USERNAME") or user_sid()


# ---- folders ---------------------------------------------------------------


def state_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    return os.path.join(base, "agent-system")


def events_dir() -> str:
    return os.path.join(state_dir(), "events")


def bridge_dir() -> str:
    return os.path.join(state_dir(), "bridge")


# ---- handles ---------------------------------------------------------------


def _create(path: str, access: int, disposition: int, flags: int) -> int:
    h = _CreateFileW(path, access, _SHARE_ALL, None, disposition, flags, None)
    if h is None or h == _INVALID:
        raise _err()
    return int(h)


def _info(h: int) -> _Info:
    info = _Info()
    if not _GetInfo(h, ctypes.byref(info)):
        raise _err()
    return info


def _handle_owner(h: int) -> str:
    owner, sd = ctypes.c_void_p(), ctypes.c_void_p()
    rc = _GetSecurityInfo(h, 1, 1, ctypes.byref(owner), None, None, None, ctypes.byref(sd))  # file object, owner
    if rc:
        raise ctypes.WinError(rc)
    try:
        return _sid_str(owner)
    finally:
        _LocalFree(sd)


def owner_sid(path: str) -> str:
    h = _create(path, _READ_CONTROL, _OPEN_EXISTING, _BACKUP)
    try:
        return _handle_owner(h)
    finally:
        _CloseHandle(h)


def is_reparse(path: str) -> bool:
    """Symlink, junction or any other reparse point. Raises OSError if the path cannot be queried."""
    return bool(os.lstat(path).st_file_attributes & _ATTR_REPARSE)


def dir_owner(path: str) -> str:
    """Owner SID of a real folder; OSError for a reparse point or a non-folder."""
    h = _create(path, _READ_CONTROL, _OPEN_EXISTING, _BACKUP | _OPEN_REPARSE)
    try:
        attrs = _info(h).attrs
        if attrs & _ATTR_REPARSE or not attrs & _ATTR_DIR:
            raise NotADirectoryError(f"not a real folder: {path}")
        return _handle_owner(h)
    finally:
        _CloseHandle(h)


def _checked(h: int, owner: str | None) -> Stat:
    if _GetFileType(h) != 1:  # FILE_TYPE_DISK
        raise Refused("not a regular file")
    i = _info(h)
    if i.attrs & _ATTR_REPARSE:
        raise Refused("symlink")
    if i.attrs & _ATTR_DIR:
        raise Refused("not a regular file")
    if owner is not None and i.nlink != 1:
        raise Refused("hard-linked file")
    uid = _handle_owner(h)
    if owner is not None and uid != owner:
        raise Refused("owner differs from spool dir owner")
    ticks = (i.mtime.dwHighDateTime << 32) | i.mtime.dwLowDateTime
    return Stat(
        (i.size_hi << 32) | i.size_lo, (i.index_hi << 32) | i.index_lo, i.nlink, stat.S_IFREG | 0o600,
        ticks / 1e7 - 11644473600, uid,
    )  # fmt: skip


def open_regular(path: str, owner: str | None) -> tuple[int, Stat]:
    h = _create(path, _GENERIC_READ | _READ_CONTROL, _OPEN_EXISTING, _BACKUP | _OPEN_REPARSE)
    try:
        try:
            st = _checked(h, owner)
        except OSError as e:
            raise Refused(f"query failed: {e.strerror}") from None
        fd = msvcrt.open_osfhandle(h, os.O_RDONLY | os.O_BINARY)  # the descriptor now owns the handle
    except BaseException:
        _CloseHandle(h)
        raise
    return fd, st


def pread(fd: int, n: int, off: int) -> bytes:
    """os.pread for a descriptor private to the caller (moves the file position)."""
    os.lseek(fd, off, os.SEEK_SET)
    parts = []
    while n > 0:
        chunk = os.read(fd, n)
        if not chunk:
            break
        parts.append(chunk)
        n -= len(chunk)
    return b"".join(parts)


# ---- spool writing ---------------------------------------------------------


def is_devnull(d: str) -> bool:
    return d.lower() in (os.devnull, "\\\\.\\nul")


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [("length", W.DWORD), ("descriptor", ctypes.c_void_p), ("inherit", W.BOOL)]


def _make_private(d: str) -> None:
    """makedirs where each new folder has a protected DACL: this user and SYSTEM only, inherited by its content."""
    d = os.path.abspath(d)
    if os.path.lexists(d):
        return
    if os.path.dirname(d) != d:
        _make_private(os.path.dirname(d))
    sd = ctypes.c_void_p()
    sddl = f"D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;{user_sid()})"
    if not _SddlToSd(sddl, 1, ctypes.byref(sd), None):
        raise _err()
    try:
        sa = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), sd, False)
        if not _CreateDirectoryW(d, ctypes.byref(sa)) and ctypes.get_last_error() != 183:  # ERROR_ALREADY_EXISTS
            raise _err()
    finally:
        _LocalFree(sd)


def check_dir(d: str) -> None:
    """Create the spool folder if missing; OSError unless it is a real folder owned by us."""
    _make_private(d)
    if dir_owner(d) not in _my_owners():
        raise PermissionError(f"spool folder owned by someone else: {d}")


def append(d: str, line: bytes, now: dt.datetime) -> bool:
    if is_devnull(d):
        return False
    check_dir(d)
    path = os.path.join(d, f"events-{now:%Y%m%d}.jsonl")
    # FILE_APPEND_DATA without FILE_WRITE_DATA: the kernel appends each write atomically.
    h = _create(path, _APPEND_DATA | _SYNCHRONIZE | _READ_CONTROL, _OPEN_ALWAYS, _OPEN_REPARSE)
    try:
        i = _info(h)
        if _GetFileType(h) != 1 or i.attrs & (_ATTR_REPARSE | _ATTR_DIR) or i.nlink != 1:
            return False
        n = W.DWORD()
        return bool(_WriteFile(h, line, len(line), ctypes.byref(n), None)) and n.value == len(line)
    finally:
        _CloseHandle(h)


def rotate(d: str, today: dt.date, keep_days: int, max_dir_bytes: int) -> None:
    """Delete our own expired or over-budget spool files; a file that cannot be queried or removed is left."""
    mine, files = _my_owners(), []
    for n in sorted(os.listdir(d)):
        if not (n.startswith("events-") and n.endswith(".jsonl")):
            continue
        path = os.path.join(d, n)
        try:
            size = os.lstat(path).st_size
            day = dt.datetime.strptime(n[7:15], "%Y%m%d").date()
            owner = owner_sid(path)
        except (OSError, ValueError):
            continue
        if owner in mine and (today - day).days > keep_days:
            try:
                os.unlink(path)
                continue
            except OSError:
                pass
        files.append((path, size, owner))
    total = sum(f[1] for f in files)
    for path, size, owner in files:  # sorted by name = oldest first
        if total <= max_dir_bytes:
            break
        if owner in mine:
            try:
                os.unlink(path)
                total -= size
            except OSError:
                pass
