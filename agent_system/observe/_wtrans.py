"""Read-only view of Claude sessions and sub-agents started elsewhere, from their transcripts.

A file is opened anew for every read, through folders that are real and ours, and read only through that descriptor.
Nothing is ever written, locked or deleted.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import errno
import json
import os
import re
import stat
import sys
import time
from collections.abc import Collection
from typing import Any

from agent_system.observe import chat

ROOT = os.path.join(os.path.expanduser("~"), ".claude", "projects")
JOBS = os.path.join(os.path.expanduser("~"), ".claude", "jobs")
SESSIONS = os.path.join(os.path.expanduser("~"), ".claude", "sessions")
TAIL = 2 << 20  # bytes of an existing transcript that the first read shows
STEP = 4 << 20  # bytes read by one later poll
MARK = 64  # bytes before the offset that must not change between polls
PEEK = 1 << 16  # bytes at the start and at the end that are searched for a title
SMALL = 1 << 20  # largest .meta.json or registry file
DEPTH = 4  # folders searched below subagents/
LIVE_SECS = 2.0

_JOB = re.compile(r"[0-9a-f]{8}")  # of a background session: goes into the arguments of `claude attach`
_SID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_AGENT = re.compile(r"[A-Za-z0-9_-]{1,64}")


class _No(Exception):
    """A file or folder is not acceptable; the message is the reason, never content."""


# ---- files and processes --------------------------------------------------------


if sys.platform == "win32":
    import ctypes
    import msvcrt
    from ctypes import wintypes as W

    from agent_system.observe import _win

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.OpenProcess.restype, _k32.OpenProcess.argtypes = W.HANDLE, [W.DWORD, W.BOOL, W.DWORD]
    _k32.CloseHandle.restype, _k32.CloseHandle.argtypes = W.BOOL, [W.HANDLE]
    _k32.WaitForSingleObject.restype, _k32.WaitForSingleObject.argtypes = W.DWORD, [W.HANDLE, W.DWORD]
    _k32.GetProcessTimes.restype = W.BOOL
    _k32.GetProcessTimes.argtypes = [W.HANDLE, *[ctypes.POINTER(W.FILETIME)] * 4]
    _k32.GetFinalPathNameByHandleW.restype = W.DWORD
    _k32.GetFinalPathNameByHandleW.argtypes = [W.HANDLE, W.LPWSTR, W.DWORD, W.DWORD]

    def _folder(path: str) -> None:
        """_No unless `path` is a real folder of ours. FileNotFoundError passes through."""
        try:
            owner = _win.dir_owner(path)
        except NotADirectoryError:
            raise _No("a folder on the way is a link, a junction or not a folder") from None
        if owner not in _win._my_owners():
            raise _No("a folder on the way belongs to another user")

    def _open(root: str, path: str) -> tuple[int, int, int, int]:
        """(descriptor, size, file id, mtime in ns) of a regular file of ours below `root`. The caller closes it."""
        root, path = os.path.abspath(root), os.path.abspath(path)
        if not os.path.normcase(path).startswith(os.path.normcase(root) + os.sep):
            raise _No("the path is outside the Claude folder")
        d = root
        for part in ["", *os.path.relpath(path, root).split(os.sep)[:-1]]:
            d = os.path.join(d, part) if part else d
            _folder(d)
        why = "the file belongs to another user"
        for owner in _win._my_owners():
            try:
                fd, st = _win.open_regular(path, owner)
            except _win.Refused as e:
                if "owner differs" in str(e):
                    continue
                why = {"symlink": "the file is a link", "hard-linked file": "the file has more than one name (hard link)"}.get(
                    str(e), f"the file was refused: {e}"
                )
                break
            # a folder swapped after the checks would show here: ask where the open file really is
            buf = ctypes.create_unicode_buffer(32768)
            n = _k32.GetFinalPathNameByHandleW(msvcrt.get_osfhandle(fd), buf, len(buf), 0)
            real = buf.value.removeprefix("\\\\?\\")
            if not 0 < n < len(buf) or not os.path.normcase(real).startswith(os.path.normcase(os.path.realpath(root)) + os.sep):
                os.close(fd)
                raise _No("the file is not where its path says")
            return fd, st.st_size, st.st_ino, int(st.st_mtime * 1e9)
        raise _No(why)

    def _pread(fd: int, n: int, off: int) -> bytes:
        return _win.pread(fd, n, off)

    def _running(pid: int, start: Any, domain: Any) -> float | None:
        """None if `pid` is dead or is not the process that registered; else its start (Unix time), 0 if that cannot be told.

        Everything that cannot be told counts as alive.
        """
        h = _k32.OpenProcess(0x100000 | 0x1000, False, pid)  # SYNCHRONIZE | QUERY_LIMITED_INFORMATION
        if not h:
            return None if ctypes.get_last_error() == 87 else 0.0  # ERROR_INVALID_PARAMETER: no such process
        try:
            if _k32.WaitForSingleObject(h, 0) == 0:  # exited; only a handle somewhere keeps it
                return None
            # procStart is the creation FILETIME (100 ns since 1601) as a decimal string
            if not (isinstance(domain, str) and domain.startswith("win32") and isinstance(start, str) and re.fullmatch(r"1\d{17}", start)):
                return 0.0
            t = [W.FILETIME() for _ in range(4)]
            if not _k32.GetProcessTimes(h, *map(ctypes.byref, t)):
                return 0.0
            made = (t[0].dwHighDateTime << 32) | t[0].dwLowDateTime
            return made / 1e7 - 11644473600 if int(start) == made else None
        finally:
            _k32.CloseHandle(h)
else:
    _DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC

    def _enter(name: str, at: int | None = None) -> int:
        """Descriptor of a real folder of ours, `name` taken inside the folder `at`. FileNotFoundError passes through."""
        try:
            fd = os.open(name, _DIR, dir_fd=at)
        except OSError as e:
            if e.errno in (errno.ENOTDIR, errno.ELOOP):
                raise _No("a folder on the way is a link or not a folder") from None
            raise
        if os.fstat(fd).st_uid != os.getuid():
            os.close(fd)
            raise _No("a folder on the way belongs to another user")
        return fd

    def _folder(path: str) -> None:
        """_No unless `path` is a real folder of ours. FileNotFoundError passes through."""
        os.close(_enter(path))

    def _open(root: str, path: str) -> tuple[int, int, int, int]:
        """(descriptor, size, file id, mtime in ns) of a regular file of ours below `root`. The caller closes it.

        Each step is opened inside the folder opened before it, so a folder swapped meanwhile changes nothing.
        """
        root, path = os.path.abspath(root), os.path.abspath(path)
        if not path.startswith(root + os.sep):
            raise _No("the path is outside the Claude folder")
        *parts, name = os.path.relpath(path, root).split(os.sep)
        at = _enter(root)
        try:
            for part in parts:
                below = _enter(part, at)
                os.close(at)
                at = below
            try:  # O_NONBLOCK: a pipe must not hold the screen
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=at)
            except OSError as e:
                if e.errno == errno.ELOOP:
                    raise _No("the file is a link") from None
                raise
        finally:
            os.close(at)
        st = os.fstat(fd)
        why = ""
        if not stat.S_ISREG(st.st_mode):
            why = "it is not a regular file"
        elif st.st_uid != os.getuid():
            why = "the file belongs to another user"
        elif st.st_nlink != 1:
            why = "the file has more than one name (hard link)"
        if why:
            os.close(fd)
            raise _No(why)
        return fd, st.st_size, st.st_ino, st.st_mtime_ns

    def _pread(fd: int, n: int, off: int) -> bytes:
        return os.pread(fd, n, off)

    def _running(pid: int, start: Any, domain: Any) -> float | None:
        """None if `pid` is dead or is not the process that registered; else its start (Unix time), 0 if that cannot be told.

        Everything that cannot be told counts as alive.
        """
        if domain is not None and domain != _domain():  # another machine or container: its pids say nothing here
            return 0.0
        try:
            os.kill(pid, 0)  # sends nothing
        except ProcessLookupError:
            return None
        except (OSError, OverflowError):
            pass  # it exists, but is not ours
        try:
            with open(f"/proc/{pid}/stat", "rb") as f:
                state, *rest = f.read().rpartition(b")")[2].split()  # the name before it may hold anything
            made = int(rest[18])  # starttime, in clock ticks since boot
            with open("/proc/stat", "rb") as f:
                boot = next(int(ln.split()[1]) for ln in f if ln.startswith(b"btime "))
        except (OSError, ValueError, IndexError, StopIteration):
            return 0.0
        if state in (b"Z", b"X"):  # exited, not collected yet
            return None
        # procStart is that starttime as a decimal string
        if domain is None or not isinstance(start, str) or not start.isdecimal():
            return 0.0
        return boot + made / os.sysconf("SC_CLK_TCK") if int(start) == made else None

    def _domain() -> str:
        """The pidDomain that a Claude process of this machine and pid namespace registers; "" if it cannot be told."""
        try:
            with open("/etc/machine-id", encoding="ascii") as f:
                return f"linux:{f.read().strip()}:{os.readlink('/proc/self/ns/pid')}"
        except (OSError, ValueError):
            return ""


def _small(root: str, path: str) -> bytes:
    fd, size, _, _ = _open(root, path)
    try:
        if size > SMALL:
            raise _No("the file is too large")
        return _pread(fd, size, 0)
    finally:
        os.close(fd)


def _subdirs(path: str) -> list[str]:
    try:
        with os.scandir(path) as it:
            return [e.path for e in it if e.is_dir(follow_symlinks=False)]
    except OSError:
        return []


def _real(path: str) -> bool:
    try:
        _folder(path)
    except (_No, OSError):
        return False
    return True


def find(sid: str, agent: str = "") -> str | None:
    """The transcript of a session, or of one of its sub-agents; the newest if several projects have one."""
    if not _SID.fullmatch(sid) or (agent and not _AGENT.fullmatch(agent)) or not _real(ROOT):
        return None
    found: list[tuple[float, str]] = []
    for project in _subdirs(ROOT):
        # look first, check after: most projects do not have the session, and the checks are not free
        if not os.path.lexists(os.path.join(project, sid if agent else f"{sid}.jsonl")) or not _real(project):
            continue
        if not agent:
            places = [os.path.join(project, f"{sid}.jsonl")]
        else:
            places, todo = [], [(os.path.join(project, sid, "subagents"), 0)]
            if not _real(os.path.join(project, sid)):
                continue
            while todo:
                d, depth = todo.pop()
                if not _real(d):
                    continue
                places.append(os.path.join(d, f"agent-{agent}.jsonl"))
                if depth < DEPTH:
                    todo += [(s, depth + 1) for s in _subdirs(d)]
        for p in places:
            try:
                found.append((os.lstat(p).st_mtime, p))
            except OSError:
                pass
    return max(found)[1] if found else None


def title(path: str) -> str:
    """The title of a session: the one the user or the CLI gave it, else the start of its first prompt; "" if it has none."""
    try:
        fd, size, _, _ = _open(ROOT, path)
        try:
            head, tail = _pread(fd, PEEK, 0), _pread(fd, PEEK, max(0, size - PEEK))
        finally:
            os.close(fd)
    except (_No, OSError):
        return ""
    got: dict[str, str] = {}
    for line in tail.split(b"\n"):  # the CLI writes them again and again, so the last ones are near the end
        if b'-title"' in line[:200]:
            try:
                d = json.loads(line)
                got[d["type"]] = _short(d.get("customTitle") or d.get("aiTitle"), 80).strip()
            except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
                pass  # cut off
    if found := got.get("custom-title") or got.get("ai-title"):
        return found
    t = Transcript(path)
    t._feed_bytes(head)
    return t.title.strip()


def effort(path: str, answer: str) -> str:
    """The reasoning effort that the CLI wrote beside the answer with this id, "" if it is not near the end."""
    try:
        fd, size, _, _ = _open(ROOT, path)
        try:
            tail = _pread(fd, 4 * PEEK, max(0, size - 4 * PEEK))
        finally:
            os.close(fd)
    except (_No, OSError):
        return ""
    for ln in reversed(tail.split(b"\n")):
        if answer.encode() in ln and b'"effort"' in ln:
            try:
                d = json.loads(ln)
                if d["type"] == "assistant" and d["message"]["id"] == answer:
                    return _short(d.get("effort"), 20)
            except (ValueError, TypeError, KeyError, RecursionError):
                pass  # cut off
    return ""


# ---- who runs a session -----------------------------------------------------


def _live(sid: str, own: Collection[int]) -> tuple[str, float | None]:
    """(reason to leave the session alone or "", start of the matching process that was seen or None; 0 = start unknown)"""
    if not _SID.fullmatch(sid):
        return "not a session id", None
    cannot = "cannot tell whether the session runs elsewhere: "
    try:
        _folder(SESSIONS)
        names = os.listdir(SESSIONS)
    except (_No, OSError):
        return cannot + "the list of running sessions cannot be read", None
    sid, unsure = sid.lower(), ""
    for name in names:
        if not name.lower().endswith(".json"):  # never the *.key files
            continue
        try:
            raw = _small(SESSIONS, os.path.join(SESSIONS, name))
        except FileNotFoundError:  # that process just ended
            continue
        except (_No, OSError):
            unsure = cannot + "an entry of the running sessions cannot be read"
            continue
        named = sid.encode() in raw.lower()
        try:
            d = json.loads(raw)
            other = d.get("sessionId")
        except (ValueError, AttributeError, RecursionError):
            stem = name[:-5]
            if named or (re.fullmatch(r"[1-9]\d{0,8}", stem) and _running(int(stem), None, None) is not None):
                unsure = cannot + "an entry of the running sessions is damaged"
            continue
        if not isinstance(other, str) or other.lower() != sid:
            if named and not isinstance(other, str):
                unsure = cannot + "an entry of the running sessions is damaged"
            continue
        pid = d.get("pid")
        if type(pid) is not int or not 0 < pid < 1 << 32:
            unsure = cannot + "an entry of the running sessions is damaged"
        elif pid not in own and (born := _running(pid, d.get("procStart"), d.get("pidDomain"))) is not None:
            what = ", ".join(_short(d[k], 20) for k in ("kind", "status") if isinstance(d.get(k), str))
            return f"the session is running in another process (pid {pid}{', ' if what else ''}{what})", born
    return unsure, None


def waiting() -> dict[str, dict[str, Any]]:
    """Session id -> what the registry says of each running session that waits for a person."""
    keys = ("for", "kind", "cwd", "started")
    return {sid: {k: s[k] for k in keys} for sid, s in alive().items() if s["status"] == "waiting"}


def alive() -> dict[str, dict[str, Any]]:
    """Session id -> what the registry says of each running session. Read only; what is unclear is left out."""
    out: dict[str, dict[str, Any]] = {}
    try:
        _folder(SESSIONS)
        names = os.listdir(SESSIONS)
    except (_No, OSError):
        return out
    for name in names:
        if not name.lower().endswith(".json"):  # never the *.key files
            continue
        try:
            d = json.loads(_small(SESSIONS, os.path.join(SESSIONS, name)))
        except (_No, OSError, ValueError, RecursionError):
            continue
        if not isinstance(d, dict):
            continue
        sid, pid = d.get("sessionId"), d.get("pid")
        if not isinstance(sid, str) or not _SID.fullmatch(sid) or type(pid) is not int or not 0 < pid < 1 << 32:
            continue
        began = d.get("startedAt")
        # A crashed one may have left the word behind; 0.0 ("cannot tell") is left out too, or it would stay for ever.
        if _running(pid, d.get("procStart"), d.get("pidDomain")):
            job, other = d.get("jobId"), out.get(sid.lower())
            if other and other["status"] == "waiting":  # two processes on one session: what waits goes first
                continue
            out[sid.lower()] = {
                "status": _short(d.get("status"), 20),
                "bg": d.get("kind") == "bg" and isinstance(job, str) and bool(_JOB.fullmatch(job)),  # one that `running` can open
                "for": _short(d.get("waitingFor"), 60),
                "kind": _short(d.get("kind"), 20),
                "cwd": _short(d.get("cwd"), 300),
                "started": began / 1000 if type(began) is int and 0 < began < 1 << 42 else 0.0,
            }
    return out


def running(sid: str) -> tuple[str, str] | None:
    """(id for `claude attach`, folder) of the live process of ours that runs that session; the id is "" if it runs in a terminal."""
    out = None
    try:
        _folder(SESSIONS)
        names = os.listdir(SESSIONS)
    except (_No, OSError):
        return None
    for name in names:
        if not name.lower().endswith(".json"):  # never the *.key files
            continue
        try:
            d = json.loads(_small(SESSIONS, os.path.join(SESSIONS, name)))
        except (_No, OSError, ValueError, RecursionError):
            continue
        if not isinstance(d, dict) or not isinstance(d.get("sessionId"), str) or d["sessionId"].lower() != sid.lower():
            continue
        pid, job, cwd = d.get("pid"), d.get("jobId"), d.get("cwd")
        if type(pid) is not int or not 0 < pid < 1 << 32 or not _running(pid, d.get("procStart"), d.get("pidDomain")):
            continue
        if d.get("kind") == "bg" and isinstance(job, str) and _JOB.fullmatch(job):
            return job, cwd if isinstance(cwd, str) else ""
        if d.get("kind") == "interactive" and d.get("entrypoint", "cli") == "cli":  # not one without a screen, as claude -p
            out = "", ""
    return out


def ended_job(sid: str) -> tuple[str, str] | None:
    """(id for `claude attach`, folder) of the background session that holds `sid` now, by the record claude keeps until `claude rm`."""
    for path in _subdirs(JOBS):
        try:
            d = json.loads(_small(JOBS, os.path.join(path, "state.json")))
        except (_No, OSError, ValueError, RecursionError):
            continue
        # resumeSessionId is what attach opens; sessionId stays the first one after a /clear
        if isinstance(d, dict) and str(d.get("resumeSessionId")).lower() == sid.lower() and _JOB.fullmatch(job := os.path.basename(path)):
            cwd = d.get("cwd")
            return job, cwd if isinstance(cwd, str) else ""
    return None


def live_elsewhere(sid: str, own: Collection[int] = ()) -> str:
    """A reason if some process (other than the pids in `own`) still runs that session, else ""."""
    return _live(sid, own)[0]


# ---- the conversation -------------------------------------------------------


def _tagged(s: str, tag: str) -> str:
    """What the first such tag holds. No pattern: text full of opening tags would take one hours."""
    _, _, rest = s.partition(f"<{tag}>")
    inner, end, _ = rest.partition(f"</{tag}>")
    return inner if end else ""


def _no_reminders(s: str) -> str:
    first, last = "<system-reminder>", "</system-reminder>"
    out, at = [], 0
    while (a := s.find(first, at)) >= 0 and (b := s.find(last, a)) >= 0:
        out.append(s[at:a])
        at = b + len(last)
    return "".join(out) + s[at:]


def _short(v: Any, n: int) -> str:
    """For what is drawn without passing through Item.lines."""
    return chat.clip(chat.clean(v[: 4 * n]), n) if isinstance(v, str) else ""


def hand_over(t: chat.Conv, conv: chat.Conv) -> None:
    """Show what was read of a transcript so far in another conversation."""
    conv.items[:] = [dataclasses.replace(i, cache=None) for i in t.items]
    for i in conv.items:
        i.__dict__["at"] = 0.0  # when it was said is not known here
    conv.todos = dict(t.todos) if t.todos else t.todos


class Transcript(chat.Conv):
    def __init__(self, path: str) -> None:
        super().__init__(0, chat.backends()["claude"], "", [], lambda conv, name, tool: None)
        self.path = path
        try:
            parts = os.path.relpath(os.path.abspath(path), os.path.abspath(ROOT)).split(os.sep)
        except ValueError:  # another drive: `poll` refuses it
            parts = [""]
        name = parts[-1].removesuffix(".jsonl")
        self.agent = name.removeprefix("agent-") if len(parts) > 3 and parts[2] == "subagents" else ""
        sid = parts[1] if self.agent else name
        self.sid = sid if _SID.fullmatch(sid) else ""
        self.role, self.desc, self.model = "", "", ""
        self.setting = ""  # claude --agent
        self.problem = ""
        self._meta_model, self._finished, self._meta_problem = "", False, ""
        self._born: float | None = None
        self._asked = -LIVE_SECS
        self._forget()

    def _forget(self) -> None:
        self.items.clear()
        self.out, self.skip = b"", False
        self.todos = {}
        self._off, self._ino, self._mark = 0, -1, b""
        self._uuids: set[str] = set()
        self._last, self._turn, self._at = "", 0.0, 0.0  # kind of the newest record; its turn began; it was written
        self._changed = False
        self._more = False  # a long backlog is read in steps
        self._stamp: tuple[tuple[int, int, int], ...] = ()

    @property
    def id(self) -> str:
        return f"read:{self.sid}/{self.agent}"

    @property
    def title(self) -> str:
        return _short(f"{self.role}: {self.desc}", 60) if self.role or self.desc else super().title

    def send(self, prompt: str) -> bool:
        return False

    def pump(self) -> bool:
        return False

    def stop(self) -> None:
        pass

    def poll(self) -> bool:
        """Read what is new. True if anything changed."""
        before = (self.state, self.model, self.role, self.desc, self.cwd, self.mode)
        self._changed, problem = False, ""
        stamp = self._look()
        if self.problem or stamp != self._stamp or self._more:  # else nothing to open: this runs on the screen's thread
            self._stamp = stamp
            try:
                if not self.sid:
                    raise _No("not a session transcript")
                fd, size, ino, _ = _open(ROOT, self.path)
                try:
                    self._take(fd, size, ino)
                    self._more = self._off < size
                finally:
                    os.close(fd)
            except FileNotFoundError:
                problem = "the transcript is not there"
            except _No as e:
                problem = str(e)
            except OSError as e:
                problem = f"the transcript cannot be read: {e.strerror}"
            if problem and problem != self.problem:
                self.add(chat.Item("note", f"not shown: {problem}", status="fail"))
                self._changed = True
            self.problem = problem
            if self.agent and not problem:
                self._meta()
        self._state()
        return self._changed or before != (self.state, self.model, self.role, self.desc, self.cwd, self.mode)

    def _look(self) -> tuple[tuple[int, int, int], ...]:
        """Size, time and id of the transcript and of its description: enough to see that nothing happened."""
        out = []
        for p in (self.path, self.path.removesuffix(".jsonl") + ".meta.json"):
            try:
                st = os.lstat(p)
                out.append((st.st_size, st.st_mtime_ns, st.st_ino))
            except OSError:
                out.append((-1, 0, 0))
        return tuple(out)

    def _result(self, tid: str, out: Any, bad: Any) -> None:
        self.tool(tid, out="" if out is None else out)
        for i in reversed(self.items):  # a result wins over an earlier guess that the call was dead
            if i.kind == "tool" and i.id == tid:
                i.status = "fail" if bad else "ok"
                break
        self._changed = True

    def _note(self, text: str, status: str = "") -> None:
        self.add(chat.Item("note", text, status=status))
        self._changed = True

    def _take(self, fd: int, size: int, ino: int) -> None:
        if self._ino != -1 and (
            ino != self._ino or size < self._off or _pread(fd, len(self._mark), self._off - len(self._mark)) != self._mark
        ):
            self._forget()
            self._note("the transcript was replaced or cut: read again", "hint")
        if self._ino == -1 and size > TAIL:
            self.todos = None
            data = _pread(fd, TAIL + 1, size - TAIL - 1)  # one byte more: the tail may begin exactly at a line
            self._off = size - TAIL - 1 + len(data)
            nl = data.find(b"\n")
            data, self.skip = (data[nl + 1 :], False) if nl >= 0 else (b"", True)
            self._note(f"older text is not shown: only the last {TAIL >> 20} MiB of the transcript", "hint")
        else:
            data = _pread(fd, min(size - self._off, STEP), self._off)
            self._off += len(data)
        self._ino = ino
        n = min(MARK, self._off)
        self._mark = _pread(fd, n, self._off - n)
        self._feed_bytes(data)

    def _feed_bytes(self, data: bytes) -> None:
        if self.skip:  # inside a line that is not wanted
            nl = data.find(b"\n")
            if nl < 0:
                return
            data, self.skip = data[nl + 1 :], False
        *lines, self.out = (self.out + data).split(b"\n")
        for line in lines:
            if len(line) > chat.LINE_CAP:
                self._note("a line too long to show was left out", "hint")
                continue
            try:
                d = json.loads(line)
                if isinstance(d, dict):
                    self._record(d)
            except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
                pass  # not JSON, or not a shape we know
        if len(self.out) > chat.LINE_CAP:
            self.out, self.skip = b"", True
            self._note("a line too long to show was left out", "hint")

    def _record(self, d: dict[str, Any]) -> None:
        typ = d.get("type")
        if typ in ("user", "permission-mode"):
            self.mode = _short(d.get("permissionMode"), 20) or self.mode
        if typ == "agent-setting":
            self.setting = _short(d.get("agentSetting"), 40)
        if typ not in ("user", "assistant", "attachment") or (d.get("isSidechain") and not self.agent):
            return
        uid = d.get("uuid")
        if isinstance(uid, str):
            if uid in self._uuids:
                return
            self._uuids.add(uid)
        try:
            at = dt.datetime.fromisoformat(d["timestamp"]).timestamp()
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            at = self._at
        if typ == "attachment":  # a prompt typed while a turn was running is stored only like this
            a = d["attachment"]
            origin = a.get("origin") or {}
            if a.get("type") == "queued_command" and a.get("commandMode") == "prompt" and not a.get("isMeta"):
                if origin.get("kind") in (None, "human"):
                    self._user(a["prompt"], at)
            return
        self.cwd = _short(d.get("cwd"), 1000) or self.cwd
        if typ == "assistant":
            self._assistant(d, at)
        elif d.get("isCompactSummary"):
            self._note("the conversation was compacted here")
            self.used = 0  # not known until the next answer
        elif not d.get("isMeta") and not d.get("isVisibleInTranscriptOnly"):
            content = d["message"]["content"]
            for b in content if isinstance(content, list) else ():
                if b.get("type") == "tool_result":
                    self._result(str(b["tool_use_id"]), b.get("content"), b.get("is_error"))
                    self._last, self._at = "result", at
            if (d.get("origin") or {}).get("kind") in (None, "human"):
                self._user(content, at)

    def _user(self, content: Any, at: float) -> None:
        if isinstance(content, list):
            content = "\n".join(
                str(b.get("text") or "") if b.get("type") == "text" else "[image]" for b in content if b.get("type") in ("text", "image")
            )
        if not isinstance(content, str):
            return
        s = _no_reminders(content).strip()
        if s.startswith(("<command-name>", "<command-message>")):
            name, args = _tagged(s, "command-name"), _tagged(s, "command-args")
            s = f"{name} {args}".strip() if name else ""
        if s.startswith("<local-command-stdout"):  # a local slash command: no answer of the model follows
            self._last, self._at = "end", at
        if not s or s.startswith(("<task-notification", "<local-command-")):
            return
        if s.startswith("[Request interrupted"):
            self._note("interrupted by the user")
            self._last, self._at = "end", at
            return
        self.add(chat.Item("user", s[: chat.CONV_CAP]))
        self._last, self._turn, self._at, self._changed = "prompt", at, at, True

    def _assistant(self, d: dict[str, Any], at: float) -> None:
        m = d["message"]
        model = m.get("model")
        if model != "<synthetic>":
            self.model = _short(model, 60) or self.model
            self.used = chat.tokens(m.get("usage")) or self.used
            self.effort = _short(d.get("effort"), 20)
        error = bool(d.get("isApiErrorMessage"))
        for b in m["content"]:
            kind = b.get("type")
            if kind == "text" and str(b.get("text") or "").strip():
                text = str(b["text"])[: chat.CONV_CAP]
                self.add(chat.Item("note", text, status="fail") if error else chat.Item("text", text))
            elif kind in ("tool_use", "server_tool_use"):
                self.tool(str(b["id"]), str(b["name"]), inp=b.get("input"))
            elif isinstance(kind, str) and kind.endswith("_tool_result"):
                out = b.get("content")
                bad = b.get("is_error") or (isinstance(out, dict) and str(out.get("type")).endswith("_error"))
                self._result(str(b["tool_use_id"]), out, bad)
            else:
                continue  # thinking
            self._changed = True
        self._last = "error" if error else "end" if m.get("stop_reason") in ("end_turn", "stop_sequence") else "call"
        self._at = at
        self._turn = self._turn or at

    def _meta(self) -> None:
        try:
            d = json.loads(_small(ROOT, self.path.removesuffix(".jsonl") + ".meta.json"))
            self.role = _short(d.get("agentType"), 60)
            self.desc = _short(d.get("description"), 200)
            self._meta_model = _short(d.get("model"), 60)
            self._finished = d.get("finished") is True
        except FileNotFoundError:
            pass
        except (_No, OSError) as e:
            why = str(e) if isinstance(e, _No) else str(e.strerror)
            if why != self._meta_problem:
                self._meta_problem = why
                self._note(f"the description of this sub-agent is not shown: {why}", "hint")
        except (ValueError, AttributeError, RecursionError):
            pass  # half written: the next poll reads it again
        self.model = self.model or self._meta_model

    def _state(self) -> None:
        if self.problem:
            state = "stopped"
        elif self._last == "error":
            state = "failed"
        elif self._last == "end" or (self._finished and self._last != "prompt"):
            state = "done"
        else:
            if time.monotonic() - self._asked >= LIVE_SECS:
                self._asked, self._born = time.monotonic(), _live(self.sid, ())[1]
            # work written before that process started was left behind by an earlier one
            alive = self._born is not None and (not self._at or self._born <= self._at + 5)
            state = "running" if alive else "stopped"
        if state != self.state or self._changed:
            self.state = state
            self.secs = max(0.0, self._at - self._turn) if self._turn else 0.0
            self.started = time.monotonic() - max(0.0, time.time() - self._turn) if self._turn else time.monotonic()
        for i in self.items:
            if i.kind == "tool" and i.status == "run" and state != "running" and not self.problem:
                i.status, self._changed = "fail", True
