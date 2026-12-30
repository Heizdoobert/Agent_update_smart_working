"""The Supervisors of agent-top that come back after a restart: name, folder, model and effort, nothing that was said.

`supervisors.json` beside team.json is shared by every window. Each change reads it, replaces the entry of one folder and
writes it, all under a lock: no window loses what another one wrote, and of one folder the last change wins.
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
import sys
import tempfile
import time
from collections.abc import Iterator, Mapping
from typing import Any

from agent_system.observe import _wpool, _wteam

MAX_BYTES = 65536


def path() -> str:
    return os.path.join(os.path.dirname(_wteam.path()), "supervisors.json")


def _raw() -> dict[str, Any]:
    """The file as it stands, with its list of the entries. `OSError` or `ValueError`: not ours, and it stays as it is."""
    name = path()
    if os.path.islink(name):
        raise ValueError("it is a link")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(name, flags)
    except FileNotFoundError:
        return {"supervisors": []}
    with open(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise ValueError("it is no file")
        raw = f.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("it is too big")
    try:
        d = json.loads(raw)
    except (ValueError, RecursionError):
        raise ValueError("it is no JSON") from None
    if not isinstance(d, dict) or not isinstance(d.get("supervisors"), list):
        raise ValueError("it has no list of Supervisors")
    return d


def _folder(e: object) -> str:
    """The folder of an entry, "" if it has none that can be one."""
    folder = e.get("folder") if isinstance(e, dict) else None
    if not isinstance(folder, str) or "\0" in folder or not os.path.isabs(folder):
        return ""
    try:
        os.fsencode(folder)
    except ValueError:
        return ""
    return folder


def load() -> tuple[list[dict[str, Any]], list[str]]:
    """(the entries that can be used, what is to be said about the others and about the file)."""
    try:
        raw = _raw()["supervisors"]
    except (OSError, ValueError) as e:
        return [], [f"supervisors.json not used: {getattr(e, 'strerror', None) or e}"]
    out: list[dict[str, Any]] = []
    said: list[str] = []
    for n, entry in enumerate(raw, 1):
        folder = _folder(entry)
        if not folder or not isinstance(entry.get("name"), str):
            said.append(f"supervisors.json: entry {n} is broken and left out")
            continue
        choice = _wteam.valid(entry)
        if any(entry.get(k) and not v for k, v in choice.items()):
            said.append(f"supervisors.json: entry {n} names an unknown model or effort, the default is used")
        out.append({"name": entry["name"], "folder": folder, "renamed": entry.get("renamed") is True, **choice})
    return out, said


@contextlib.contextmanager
def _locked(name: str) -> Iterator[None]:
    fd = os.open(name + ".lock", os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        for left in range(50, -1, -1):  # half a second: this is the thread of the screen
            try:
                if sys.platform == "win32":
                    import msvcrt

                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if not left:
                    raise
                time.sleep(0.01)
        yield
    finally:
        os.close(fd)  # and with it the lock


def _change(entry: Mapping[str, Any] | None, *folders: str) -> str:
    """Put `entry` where the entries of these folders stand, else at the end; None takes them out. "" or why not."""
    name = path()
    try:
        os.makedirs(os.path.dirname(name), mode=0o700, exist_ok=True)
        with _locked(name):
            d = _raw()
            old = d["supervisors"]
            keys = {_wpool.where(f, True) for f in folders}
            hit = [i for i, e in enumerate(old) if (f := _folder(e)) and _wpool.where(f, True) in keys]
            new = [e for i, e in enumerate(old) if i not in hit]
            if entry:  # with what a newer agent-top wrote beside its own keys
                had = {k: v for i in hit for k, v in old[i].items()}
                new.insert(hit[0] if hit else len(new), {**had, **entry})
            raw = json.dumps({**d, "supervisors": new}, indent=1).encode()
            if len(raw) > MAX_BYTES:
                raise ValueError("it would be too big")
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(name), prefix=".supervisors-")  # mode 600
            try:
                with open(fd, "wb") as out:
                    out.write(raw)
                for left in range(10, -1, -1):  # Windows: not while another window reads the file
                    try:
                        os.replace(tmp, name)
                        break
                    except PermissionError:
                        if not left:
                            raise
                        time.sleep(0.02)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
                raise
    except (OSError, ValueError) as e:
        return f"supervisors.json not written: {getattr(e, 'strerror', None) or e}"
    return ""


def remember(sup: Any, was: str = "") -> str:
    """Write down that Supervisor; `was` is the folder it had before. "" or why not."""
    said = dict(zip(sup.extra, sup.extra[1:]))
    entry = {"name": sup.name, "folder": sup.project, "renamed": sup.renamed}
    entry.update({k: said.get(f"--{k}", "") for k in ("model", "effort")})
    return _change(entry, sup.project, was or sup.project)


def forget(folder: str) -> str:
    return _change(None, folder)
