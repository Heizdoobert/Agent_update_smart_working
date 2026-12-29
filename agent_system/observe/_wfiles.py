"""The data behind "@" completion in agent-top: the token at the cursor, the names below a folder, ranking, and the new input.

Only names are listed; no file is ever opened. Names that could not be shown and typed as they are (control characters,
escape sequences, invisible characters, double quotes) are left out. Display a name with `chat.clean`, insert it as it is.
"""

from __future__ import annotations

import contextlib
import heapq
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import unicodedata
from collections import OrderedDict, deque
from collections.abc import Iterable, Sequence

from agent_system.observe import chat

CAP = 100_000  # names kept per folder
GIT_BYTES = 16 << 20  # read from git at most
SECS = 4.0  # for git, and again for the walk
DIR_SCAN = 10_000  # entries of one folder that Tab reads
STALE = 5.0  # a list older than this is loaded again when asked for
FOLDERS = 8  # lists kept
SKIP = {".git", "node_modules", "__pycache__", ".venv"}
_JUNCTION = 0xA0000003  # IO_REPARSE_TAG_MOUNT_POINT; DirEntry.is_junction() needs 3.12
_AT = re.compile(r'(?<!\S)@(?:"[^"\n]*"(?!\S)|"[^"\n]*|[^\s"]\S*)?')
_BARE = re.compile(r"[A-Za-z0-9_./-]*[A-Za-z0-9_/]")


# ---- the input --------------------------------------------------------------


def token(buf: str, pos: int) -> tuple[int, int, str] | None:
    """(start, end, text typed before the cursor) of the "@" token the cursor is in or right behind, or None."""
    for m in _AT.finditer(buf):
        start, end = m.span()
        if start < pos <= end:
            quoted = buf.startswith('@"', start)
            if quoted and not (end > start + 2 and buf[end - 1] == '"'):
                end = pos  # not closed yet: what follows the cursor is other text
            return start, end, buf[start + 1 : pos].strip('"') if quoted else buf[start + 1 : pos]
    return None


def insert(buf: str, span: tuple[int, int], path: str) -> tuple[str, int]:
    """The input with the token replaced by path and a space, and the cursor behind them.

    Claude Code 2.1.356 cuts an unquoted name at a space and at a last character outside [A-Za-z0-9_/], so those are quoted.
    """
    start, end = span
    new = f"@{path} " if _BARE.fullmatch(path) else f'@"{path}" '
    return buf[:start] + new + buf[end:].removeprefix(" "), start + len(new)


# ---- a typed directory path -------------------------------------------------


def dirs(cwd: str, typed: str) -> tuple[str, str, list[str]]:
    """What Tab makes of a typed path, as a shell does: (the new path, its part before the last name, the folders to choose from)."""
    if typed == "~":
        return "~/", "~/", []
    cut = max(typed.rfind("/"), typed.rfind(os.sep)) + 1
    head, part = typed[:cut], typed[cut:]
    found: list[str] = []
    full = False
    with contextlib.suppress(OSError, ValueError), os.scandir(os.path.join(cwd, os.path.expanduser(head or "."))) as entries:
        for i, e in enumerate(entries):
            if i >= DIR_SCAN:
                full = True
                break
            if e.name.startswith(part) and (part.startswith(".") or not e.name.startswith(".")):
                with contextlib.suppress(OSError):
                    if e.is_dir():
                        found.append(e.name + "/")
    if not found or full:  # of a part of the folder no common start is known
        return typed, head, sorted(found)
    if len(found) == 1:
        return head + found[0], head, []
    return head + os.path.commonprefix(found), head, sorted(found)


# ---- ranking ----------------------------------------------------------------


def _fold(s: str) -> str:
    return s.lower() if s.isascii() else unicodedata.normalize("NFC", s).lower()


def match(names: Iterable[str], typed: str, limit: int) -> list[str]:
    """The best names for typed: its start begins the last part, then the path, then it is anywhere. Shallow names first."""
    want = _fold(typed.replace("\\", "/") if sys.platform == "win32" else typed)
    inner = "/" + want
    hits = []
    for name in names:
        low = _fold(name)
        if want in low:
            base = low.rfind("/", 0, -1) + 1  # a folder ends in "/"
            rank = 0 if low.startswith(want, base) else 1 if low.startswith(want) else 2 if inner in low else 3
            hits.append((rank, low.count("/", 0, -1), low, name))
    return [h[3] for h in heapq.nsmallest(limit, hits)]


# ---- the names below a folder -----------------------------------------------


def _typable(name: str) -> bool:
    if '"' in name:
        return False
    return (name.isascii() and name.isprintable()) or chat.clean(name) == unicodedata.normalize("NFC", name)


def _git(folder: str) -> list[str]:
    """Tracked and untracked files that are not ignored; empty when git cannot say."""
    git = shutil.which("git")
    if not git or not os.path.isabs(git):  # Windows also looks in the current directory: never run a git from there
        return []
    # the repository may name programs in its config: for fsmonitor, and to fetch a missing object
    argv = [git, "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "core.sshCommand=false", "-c", "protocol.allow=never"]
    argv += ["ls-files", "-codt", "--exclude-standard", "-z"]
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | {"GIT_NO_LAZY_FETCH": "1"}
    null = subprocess.DEVNULL
    with subprocess.Popen(argv, cwd=folder, env=env, stdin=null, stdout=subprocess.PIPE, stderr=null, start_new_session=True) as p:

        def end() -> None:
            if sys.platform == "win32":
                p.kill()
            elif p.poll() is None:  # with what it started
                with contextlib.suppress(OSError):
                    os.killpg(p.pid, signal.SIGKILL)

        timer = threading.Timer(SECS, end)
        timer.daemon = True
        timer.start()
        try:
            data = p.stdout.read(GIT_BYTES) if p.stdout else b""
        finally:
            timer.cancel()
            end()
    found: dict[str, None] = {}
    for part in data.split(b"\0")[:-1]:  # the last one is empty, or cut
        tag, name = part[:1], part[2:].decode("utf-8", "surrogateescape")
        if tag in b"RS":  # deleted, or outside a sparse checkout
            found.pop(name, None)
        else:
            found[name] = None
    return list(found)


def _walk(folder: str) -> list[str]:
    """Breadth first, so that a cut list has the names nearest to the folder. No link is followed."""
    out: list[str] = []
    todo, end = deque([""]), time.monotonic() + SECS
    while todo:
        at = todo.popleft()
        with contextlib.suppress(OSError), os.scandir(os.path.join(folder, at)) as entries:
            for e in entries:
                if len(out) >= CAP or time.monotonic() > end:
                    return out
                if e.name in SKIP:
                    continue
                is_dir = e.is_dir(follow_symlinks=False)
                if is_dir and os.name == "nt":
                    is_dir = getattr(e.stat(follow_symlinks=False), "st_reparse_tag", 0) != _JUNCTION
                out.append(at + e.name + "/" * is_dir)
                if is_dir:
                    todo.append(out[-1])
    return out


def load(folder: str) -> list[str]:
    """Files and folders below folder, "/" between the parts and at the end of a folder. Slow: not for the UI thread."""
    names: list[str] = []
    with contextlib.suppress(OSError):
        names = _git(folder)
    seen: set[str] = set()
    for name in names or _walk(folder):
        if len(seen) >= CAP:
            break
        if not _typable(name):
            continue
        while name and name not in seen:
            seen.add(name)
            name = name[: name.rfind("/", 0, -1) + 1]
    return sorted(seen)


class Files:
    """The lists of the last folders asked for. `get` never waits and never raises; call it from one thread."""

    def __init__(self) -> None:
        self._lists: OrderedDict[str, _List] = OrderedDict()

    def get(self, folder: str) -> Sequence[str]:
        """What is known now, empty at first; a missing or old list is loaded in the background."""
        entry = self._lists.setdefault(folder, _List())
        self._lists.move_to_end(folder)
        while len(self._lists) > FOLDERS:
            self._lists.popitem(last=False)
        if not entry.busy and time.monotonic() >= entry.due:
            entry.busy = True
            try:
                threading.Thread(target=entry.load, args=(folder,), daemon=True, name="agent-top-files").start()
            except RuntimeError:  # no more threads
                entry.busy, entry.due = False, time.monotonic() + STALE
        return entry.names


class _List:
    def __init__(self) -> None:
        self.names: Sequence[str] = ()
        self.due = 0.0
        self.busy = False

    def load(self, folder: str) -> None:
        began = time.monotonic()
        try:
            self.names = load(folder)
        except Exception:  # a completion list is never worth a traceback on the screen: the old one stays
            pass
        now = time.monotonic()
        self.due = now + max(STALE, 5 * (now - began))  # a slow folder is loaded less often
        self.busy = False
