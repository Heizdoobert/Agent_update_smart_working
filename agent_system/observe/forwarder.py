"""Tail local spools, flow_engine logs and the agent-bridge ledgers, derive the roster, POST batches to n8n.

systemd --user service. Standalone install: forwarder.py + redact.py + roster.py side by side.
At-least-once: offsets and roster state are saved (one atomic file) only after a 2xx POST.
On Windows _win.py must sit beside them too.
"""

from __future__ import annotations

import argparse
import copy
import dataclasses
import datetime as dt
import errno
import functools
import glob
import hashlib
import importlib
import json
import os
import re
import socket
import stat
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from agent_system.observe import redact, roster
else:
    if __package__:
        redact = importlib.import_module(f"{__package__}.redact")
        roster = importlib.import_module(f"{__package__}.roster")
    else:
        sys.path.append(os.path.dirname(os.path.abspath(__file__)))
        redact = importlib.import_module("redact")
        roster = importlib.import_module("roster")

if sys.platform == "win32":
    if TYPE_CHECKING:
        from agent_system.observe import _win
    else:
        _win = importlib.import_module(f"{__package__}._win" if __package__ else "_win")
    _pread = _win.pread
else:
    _pread = os.pread

VAR_EVENTS = "/var/lib/agent-bridge/events"
DEFAULT_FLOW_LOGS = {
    "flow_skill": "/mnt/second_drive/FLOW_SKILL/logs/flow_engine.log",
    "close_workflow": "/home/alexheiz/Pixi Projects/Close_workflow/logs/flow_engine.log",
}
VAR_BRIDGE = "/var/lib/agent-bridge"  # reports/<plan_id>/ledger.jsonl (flowexec), plans/<sha256>, grants/<sha256> (names only)
if sys.platform == "win32":
    DEFAULT_FLOW_LOGS = {}
    VAR_BRIDGE = _win.bridge_dir()
LEDGER_POOL = "flowexec"
MAX_EVENTS = 200
MAX_BYTES = 512 * 1024
READ_CAP = MAX_BYTES  # fixed per-file read, independent of the remaining batch budget (no line is that long)
MAX_SPOOL_LINE = 16 * 1024
FP_LEN = 256
HOST_CAP, STR_CAP, PATH_CAP = 128, 256, 1024
SECRET_HEADER = "X-Agent-Events-Secret"
_TEXT_LINE = re.compile(r"\[([^\]]+)\] \[TASK:(\d+)\] (.*)", re.S)
_ID = re.compile(r"[\w-][\w.-]*")
_SHA = re.compile(r"[0-9a-f]{64}")
_REASON = re.compile(r"[A-Z][A-Z_]+")
_HANDOVER = re.compile(r"(.+)\.h\d+")
_LEDGER_STATUS = {"job_start": "running", "job_done": "done", "job_failed": "failed", "quota": "quota_wait", "handover": "running"}
_FLOW_META = ("task_id", "plan", "step", "status", "backend", "attempts", "duration_ms", "cost_usd", "level", "role")


def log(msg: str) -> None:
    print(f"forwarder: {msg}", file=sys.stderr, flush=True)


# ---- secret / state --------------------------------------------------------


class SecretError(Exception):
    """Message is safe to print: it never contains the secret."""


def read_secret(path: str) -> str:
    if sys.platform == "win32":
        raise SecretError("reading the webhook secret is unsupported on Windows: POSTing is off, use --dry-run")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as e:
        raise SecretError(f"cannot open secret file {path}: {e.strerror}") from None
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or stat.S_IMODE(st.st_mode) != 0o600 or st.st_uid != os.getuid():
            raise SecretError(f"secret file {path} must be a regular file with mode 0600 owned by uid {os.getuid()}")
        secret = f.read(4096).decode("utf-8", "replace").strip()
    if not secret:
        raise SecretError(f"secret file {path} is empty")
    return secret


def load_state(path: str) -> dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as f:
            st = json.load(f)
        if isinstance(st, dict):
            return {"files": st.get("files") or {}, "roster": st.get("roster") or {}, "pending": st.get("pending") or {}}
    except (OSError, ValueError):
        pass
    return {"files": {}, "roster": {}, "pending": {}}


def save_state(path: str, state: dict[str, Any]) -> None:
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".state-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:  # mkstemp creates 0600
            json.dump(state, f, separators=(",", ":"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        if sys.platform == "win32":
            return  # no directory fsync on Windows
        dfd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


# ---- tailing ---------------------------------------------------------------


_warned: set[tuple[str, str]] = set()


def _skip(path: str, why: str) -> None:
    if (path, why) not in _warned:  # once per path: paths only, never content
        _warned.add((path, why))
        log(f"skipping {path}: {why}")


def _open_regular(path: str, owner: int | None) -> tuple[int, os.stat_result] | None:
    """Open without following symlinks or blocking. With `owner` (spool files written by less-trusted uids):
    only a regular, unlinked-elsewhere file owned by that uid is accepted."""
    if sys.platform == "win32":
        try:
            return _win.open_regular(path, owner)  # type: ignore[return-value,arg-type]
        except _win.Refused as e:
            _skip(path, str(e))
        except (FileNotFoundError, NotADirectoryError):
            pass
        except OSError as e:
            _skip(path, str(e.strerror))
        return None
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | (os.O_NOFOLLOW if owner is not None else 0)
    try:
        fd = os.open(path, flags)
    except OSError as e:
        if e.errno not in (errno.ENOENT, errno.ENOTDIR):
            _skip(path, "symlink" if e.errno == errno.ELOOP else str(e.strerror))
        return None
    st = os.fstat(fd)
    why = None
    if not stat.S_ISREG(st.st_mode):
        why = "not a regular file"
    elif owner is not None and st.st_nlink != 1:
        why = "hard-linked file"
    elif owner is not None and st.st_uid != owner:
        why = "owner differs from spool dir owner"
    if why:
        os.close(fd)
        _skip(path, why)
        return None
    return fd, st


def _fp(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclasses.dataclass
class Tail:
    lines: list[tuple[int, bytes]]
    st: dict[str, Any]  # persisted: inode, offset, fp (sha256 of the first fpn bytes), fpn
    more: bool  # complete data is left unread (batch limits): later files must wait
    head: bytes  # first FP_LEN bytes of the file
    uid: int  # owner of the file


def tail(path: str, fstate: dict[str, Any] | None, max_lines: int, max_bytes: int, owner: int | None = None) -> Tail | None:
    """Complete new lines of at most `max_lines` / `max_bytes` bytes; None if the file is missing or not acceptable."""
    opened = _open_regular(path, owner)
    if opened is None:
        return None
    fd, st = opened
    try:
        off = 0
        if fstate and fstate.get("inode") == st.st_ino and st.st_size >= fstate["offset"]:
            n = int(fstate.get("fpn") or 0)
            if "fp" not in fstate or _fp(_pread(fd, n, 0)) == fstate["fp"]:
                off = fstate["offset"]
        head = _pread(fd, FP_LEN, 0)
        chunk = _pread(fd, READ_CAP, off)
    except OSError:
        return None
    finally:
        os.close(fd)
    lines: list[tuple[int, bytes]] = []
    pos, used, more = 0, 0, False
    while (nl := chunk.find(b"\n", pos)) >= 0:
        if len(lines) >= max_lines or used + nl - pos + 1 > max_bytes:
            more = True  # leave the offset at this line; it goes in the next batch
            break
        lines.append((off + pos, chunk[pos:nl]))
        used += nl - pos + 1
        pos = nl + 1
    if not more and len(chunk) == READ_CAP:
        more = True
        if pos == 0:
            pos = len(chunk)  # a full-size read without any newline: one oversized line, skip it
    n = min(FP_LEN, off + pos)
    fstate_new = {"inode": st.st_ino, "offset": off + pos, "fp": _fp(head[:n]), "fpn": n}
    return Tail(lines, fstate_new, more, head, st.st_uid)


def read_at(path: str, owner: int | None, spans: Sequence[tuple[int, int]]) -> tuple[int, list[bytes]] | None:
    """(owner of the file, those (offset, length) of it), or None as for `tail`."""
    opened = _open_regular(path, owner)
    if opened is None:
        return None
    fd, st = opened
    try:
        return st.st_uid, [_pread(fd, n, off) for off, n in spans]
    except OSError:
        return None
    finally:
        os.close(fd)


def read_new(
    path: str, fstate: dict[str, Any] | None, max_lines: int, max_bytes: int, owner: int | None = None
) -> tuple[list[tuple[int, bytes]], dict[str, Any] | None]:
    """Complete new lines as (start_offset, line); new file state or None if unreadable."""
    t = tail(path, fstate, max_lines, max_bytes, owner)
    return ([], None) if t is None else (t.lines, t.st)


# ---- event construction ----------------------------------------------------


def _user() -> str:
    if sys.platform == "win32":
        return _win.user_name()
    try:
        import pwd

        return pwd.getpwuid(os.getuid()).pw_name
    except Exception:
        return os.environ.get("USER") or str(os.getuid())


def ident() -> dict[str, Any]:
    if sys.platform == "win32":
        return {"host": socket.gethostname(), "uid": _win.user_sid(), "user": _user()}
    return {"host": socket.gethostname(), "uid": os.getuid(), "user": _user()}


def iso(ts: Any) -> str:
    try:
        d = dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        d = d.astimezone(dt.UTC) if d.tzinfo else d.replace(tzinfo=dt.UTC)
    except (ValueError, OverflowError):  # the year 10000 in UTC
        d = dt.datetime.now(dt.UTC)
    return d.strftime("%Y-%m-%dT%H:%M:%S.") + f"{d.microsecond // 1000:03d}Z"


def _flow_base(pool: str, eid: str, ts: str, name: str, who: dict[str, Any], **kw: Any) -> dict[str, Any]:
    ev: dict[str, Any] = {
        "v": 1, "event_id": eid, "ts": ts, **who, "pool": pool, "session_id": None, "agent_id": None, "agent_type": None,
        "event": name, "tool_name": None, "tool_use_id": None, "prompt_id": None, "model": None, "cwd": None,
        "transcript_path": None, "meta": {}, "source_tool": None,
    }  # fmt: skip
    inp, out = kw.pop("input", None), kw.pop("output", None)
    ev.update({k: v for k, v in kw.items() if isinstance(v, (str, dict))})
    ev["meta"] = redact.mask(ev["meta"])
    ev["input"], i_info = redact.pack_text(inp)
    ev["output"], o_info = redact.pack_text(out)
    ev["truncated"] = bool((i_info or {}).get("truncated") or (o_info or {}).get("truncated"))
    ev["orig_len"] = {k: i["orig_len"] for k, i in (("input", i_info), ("output", o_info)) if i}
    ev["sha256"] = {k: i["sha256"] for k, i in (("input", i_info), ("output", o_info)) if i and i["sha256"]}
    return dict(redact.fit(ev))


def plan_info(log_path: str, pid: str, cache: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Best-effort read of <log_dir>/../plans/<pid>/plan.json: goal and step titles."""
    if pid not in cache:
        info: dict[str, Any] = {}
        if _ID.fullmatch(pid) and ".." not in pid:
            p = os.path.join(os.path.dirname(os.path.abspath(log_path)), "..", "plans", pid, "plan.json")
            try:
                with open(p, "rb") as f:
                    d = json.loads(f.read(1 << 20))
                info = {
                    "goal": str(d.get("goal") or "")[:200],
                    "steps": {str(s.get("id")): str(s.get("title") or "")[:200] for s in d.get("steps") or [] if isinstance(s, dict)},
                }
            except (OSError, ValueError, AttributeError):
                info = {}
        cache[pid] = info
    return cache[pid]


def flow_event(
    pool: str, path: str, inode: int, offset: int, line: bytes, who: dict[str, Any], cache: dict[str, dict[str, Any]], fp: str = ""
) -> dict[str, Any] | None:
    text = line.decode("utf-8", "replace").strip()
    eid = hashlib.sha256(f"{path}:{inode}:{fp}:{offset}".encode()).hexdigest()[:32]
    if text.startswith("{"):
        try:
            obj = json.loads(text)
        except ValueError:
            return None
        if not isinstance(obj, dict) or not isinstance(obj.get("event"), str) or not obj["event"]:
            return None
        meta = {k: obj[k] for k in _FLOW_META if isinstance(obj.get(k), (str, int, float, bool))}
        if isinstance(obj.get("plan"), str) and obj["event"] in ("plan", "plan_step"):
            info = plan_info(path, obj["plan"], cache)
            if info.get("goal"):
                meta["goal"] = info["goal"]
            if obj.get("step") is not None and info.get("steps", {}).get(str(obj["step"])):
                meta["title"] = info["steps"][str(obj["step"])]
        out = obj.get("error") or obj.get("message")
        return _flow_base(pool, eid, iso(obj.get("ts")), obj["event"], who, agent_type=obj.get("backend"), model=obj.get("model"),
                          cwd=obj.get("workdir"), meta=meta, output=out if isinstance(out, str) else None)  # fmt: skip
    m = _TEXT_LINE.fullmatch(text)
    if not m:
        return None
    msg = m.group(3).rpartition(" -> ")[0] or m.group(3)
    return _flow_base(pool, eid, iso(m.group(1)), "task_submitted", who, meta={"task_id": m.group(2)}, input=msg)


# ---- agent-bridge: plans, grants, flowexec ledgers -------------------------


def _owner(d: str) -> int:
    if sys.platform == "win32":
        return _win.dir_owner(d)  # type: ignore[return-value]  # SID; rejects junctions
    return os.stat(d).st_uid


def _read_plan(path: str, owner: int | None) -> dict[str, Any] | None:
    """plan_id, title and step briefs of a submitted plan (the file is written by a less-trusted uid)."""
    opened = _open_regular(path, owner)
    if opened is None:
        return None
    fd, _ = opened
    try:
        d = json.loads(os.read(fd, 1 << 18))
    except (OSError, ValueError):
        return None
    finally:
        os.close(fd)
    pid = d.get("plan_id") if isinstance(d, dict) else None
    if not isinstance(pid, str) or not _ID.fullmatch(pid):
        return None
    steps = d.get("steps") if isinstance(d.get("steps"), list) else []
    return {
        "plan": pid, "goal": (_cap(d.get("title"), 200) or ""), "n": len(steps),
        "steps": {
            str(s.get("id"))[:64]: f"{_cap(s.get('model'), 16) or ''}: {_cap(s.get('brief'), 120) or ''}"
            for s in steps if isinstance(s, dict)
        },
    }  # fmt: skip


def _plan_of_ledger(bridge: str, path: str, cache: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Plan of a ledger: line 1 carries prev_sha256 = the plan's sha256 = its file name under plans/."""
    if path not in cache:
        info: dict[str, Any] = {}
        opened = _open_regular(path, None)
        if opened is not None:
            fd, _ = opened
            try:
                sha = json.loads(_pread(fd, 4096, 0).split(b"\n")[0]).get("prev_sha256")
                plans = os.path.join(bridge, "plans")
                if isinstance(sha, str) and _SHA.fullmatch(sha):
                    info = _read_plan(os.path.join(plans, sha), _owner(plans)) or {}
            except (OSError, ValueError, AttributeError):
                info = {}
            finally:
                os.close(fd)
        cache[path] = info
    return cache[path]


def _plan_ev(who: dict[str, Any], eid: str, ts: Any, name: str, meta: dict[str, Any], text: str | None = None) -> dict[str, Any]:
    return _flow_base(LEDGER_POOL, eid, iso(ts), name, who, source_tool="flowexec", meta=meta, output=text)


def bridge_events(
    bridge: str, seen: dict[str, Any], new: dict[str, dict[str, Any]], who: dict[str, Any], limit: int
) -> list[dict[str, Any]]:
    """`submitted` for each new file in plans/ and `granted` for each new grant, by file name and mtime only.
    Grant contents are never opened. Names already in `seen` (persisted state) are skipped."""
    out: list[dict[str, Any]] = []
    plans = os.path.join(bridge, "plans")
    try:
        owner = _owner(plans)
    except OSError:
        return out
    for kind, status in (("plans", "submitted"), ("grants", "granted")):
        d = os.path.join(bridge, kind)
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for n in names:
            p = os.path.join(d, n)
            if len(out) >= limit:
                return out
            if p in seen or not _SHA.fullmatch(n):
                continue
            try:
                st = os.lstat(p)
            except OSError:
                continue
            info = _read_plan(os.path.join(plans, n), owner)
            new[p] = {"seen": 1}
            if info:
                meta = {"plan": info["plan"], "status": status, "goal": info["goal"], "step_count": info["n"]}
                eid = hashlib.sha256(f"{p}:{st.st_ino}".encode()).hexdigest()[:32]
                out.append(_plan_ev(who, eid, dt.datetime.fromtimestamp(st.st_mtime, dt.UTC).isoformat(), "plan", meta))
    return out


def ledger_events(
    bridge: str, path: str, eid: str, line: bytes, who: dict[str, Any], cache: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """One ledger line -> a `plan` event (no job_id) or a `plan_step` event; `close` also marks never-run steps skipped."""
    try:
        obj = json.loads(line)
    except ValueError:
        return []
    pid = os.path.basename(os.path.dirname(path))
    typ, text = (obj.get("type"), obj.get("text")) if isinstance(obj, dict) else (None, None)
    if not isinstance(typ, str) or not isinstance(text, str) or not _ID.fullmatch(pid):
        return []
    info = _plan_of_ledger(bridge, path, cache)
    ts = obj["ts"] if isinstance(obj.get("ts"), (int, float)) and not isinstance(obj.get("ts"), bool) else None
    ts = dt.datetime.fromtimestamp(ts, dt.UTC).isoformat() if ts is not None else None
    meta: dict[str, Any] = {"plan": pid, "ledger_type": typ[:32]}
    if type(obj.get("seq")) is int:
        meta["seq"] = obj["seq"]
    job = obj.get("job_id")
    if isinstance(job, str) and _ID.fullmatch(job) and len(job) <= 64:
        step = m.group(1) if (m := _HANDOVER.fullmatch(job)) else job
        meta["step"] = step
        title = info.get("steps", {}).get(step) or (f"child of {step.split('.')[0]}" if "." in step else "")
        if title:
            meta["title"] = title
        status = _LEDGER_STATUS.get(typ)
        if status:
            meta["status"] = status
        if status == "failed" and (r := _REASON.match(text)):
            meta["reason"] = r.group()
        elif typ in ("handover", "quota"):
            meta["reason"] = typ
        return [_plan_ev(who, eid, ts, "plan_step", meta, text)]
    meta["goal"] = info.get("goal", "")
    out = []
    if typ == "decision":
        meta["status"] = "running"  # the grant was consumed: flowexec started the plan
    elif typ == "close":
        res = dict(kv.split("=", 1) for kv in text.split() if "=" in kv)
        meta["status"] = "done" if res and all(v == "DONE" for v in res.values()) else "failed"
        for sid, v in res.items():
            if v == "NOT_RUN" and _ID.fullmatch(sid):
                sub_id = hashlib.sha256(f"{eid}:{sid}".encode()).hexdigest()[:32]
                skipped = {"plan": pid, "step": sid[:64], "status": "skipped", "reason": "NOT_RUN", "ledger_type": "close"}
                out.append(_plan_ev(who, sub_id, ts, "plan_step", skipped))
    return [_plan_ev(who, eid, ts, "plan", meta, text), *out]


_SPOOL_STR = ("event_id", "session_id", "agent_id", "agent_type", "event", "tool_name", "tool_use_id", "prompt_id", "model")


@functools.lru_cache(maxsize=64)
def _user_of(uid: int) -> str:
    if sys.platform == "win32":
        return _win.name_of_sid(uid)  # type: ignore[arg-type]
    try:
        import pwd

        return pwd.getpwuid(uid).pw_name
    except Exception:
        return str(uid)


def _cap(v: Any, n: int) -> str | None:
    return v[:n] if isinstance(v, str) else None


def spool_event(line: bytes, uid: int | None = None) -> dict[str, Any] | None:
    """Rebuild a hook spool line from the SPEC allowlist. The file is writable by a less-trusted uid, so
    uid/user come from the file owner, pool is fixed, free text is re-redacted and the event re-fitted."""
    if len(line) > MAX_SPOOL_LINE:
        return None
    try:
        raw = json.loads(line)
    except ValueError:
        return None
    return rebuild(raw, uid)


def rebuild(raw: Any, uid: int | None = None) -> dict[str, Any] | None:
    """`spool_event` for a line that is parsed already."""
    if not isinstance(raw, dict) or not all(isinstance(raw.get(k), str) for k in ("event_id", "ts", "event")):
        return None
    if sys.platform == "win32" and uid is None:
        uid = _win.user_sid()  # type: ignore[assignment]
    owner = os.getuid() if uid is None else uid
    ev: dict[str, Any] = {
        "v": 1, "event_id": raw["event_id"][:64], "ts": iso(raw["ts"]), "host": _cap(raw.get("host"), HOST_CAP), "uid": owner,
        "user": _user_of(owner), "pool": "claude", "source_tool": redact.source_tool(raw.get("source_tool")),
        **{k: _cap(raw.get(k), STR_CAP) for k in _SPOOL_STR if k not in ("event_id", "event")}, "event": raw["event"][:STR_CAP],
        "cwd": _cap(raw.get("cwd"), PATH_CAP), "transcript_path": _cap(raw.get("transcript_path"), PATH_CAP),
        "meta": redact.mask(raw["meta"]) if isinstance(raw.get("meta"), dict) else {},
    }  # fmt: skip
    trunc = raw.get("truncated") is True
    orig: dict[str, Any] = raw["orig_len"] if isinstance(raw.get("orig_len"), dict) else {}
    sha: dict[str, Any] = raw["sha256"] if isinstance(raw.get("sha256"), dict) else {}
    ev["orig_len"] = {k: orig[k] for k in ("input", "output") if type(orig.get(k)) is int}
    ev["sha256"] = {k: sha[k][:64] for k in ("input", "output") if isinstance(sha.get(k), str)}
    for k in ("input", "output"):
        ev[k], info = redact.pack_text(raw.get(k))
        if info and info["truncated"]:
            trunc = True
            ev["orig_len"][k] = max(info["orig_len"], ev["orig_len"].get(k, 0))
            ev["sha256"][k] = info["sha256"]
    ev["truncated"] = trunc
    return dict(redact.fit(ev))


# ---- one cycle -------------------------------------------------------------


def default_spools(home: str, var_events: str = VAR_EVENTS) -> list[str]:
    if sys.platform == "win32":
        return [_win.events_dir()]
    dirs = [os.path.join(home, ".local", "state", "agent-events")]
    dirs += [d for d in sorted(glob.glob(os.path.join(var_events, "*"))) if os.path.isdir(d) and os.access(d, os.R_OK | os.X_OK)]
    return dirs


Take = Callable[[bytes, int, str, int, int | None], dict[str, Any] | None]  # line, uid, path, offset, owner of the folder


def collect(
    args: argparse.Namespace, state: dict[str, Any], take: Take = lambda line, uid, *_: spool_event(line, uid)
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """New events (<= MAX_EVENTS, <= MAX_BYTES raw) and the file states they would advance to.

    Files are read in order and the cycle stops at the first one not fully read, so events keep their order.
    `take` makes an event of a spool line; None leaves the line out.
    """
    who, cache = ident(), dict[str, dict[str, Any]]()
    sources: list[tuple[str, str | None, int | None]] = []
    for d in args.spool:
        try:
            dir_uid = _owner(d)
        except OSError:
            continue
        for p in sorted(glob.glob(os.path.join(d, "events-*.jsonl"))):
            try:
                if not (stat.S_ISLNK(os.lstat(p).st_mode) or (sys.platform == "win32" and _win.is_reparse(p))):
                    sources.append((p, None, dir_uid))
                else:
                    _skip(p, "symlink")
            except OSError:
                continue
    sources += [(path, pool, None) for pool, path in args.flow_logs.items()]
    events: list[dict[str, Any]] = []
    new: dict[str, dict[str, Any]] = {}
    reports = os.path.join(args.bridge, "reports") if args.bridge else ""
    if args.bridge:  # each part is skipped silently when its dir is missing or unreadable
        events += bridge_events(args.bridge, state["files"], new, who, MAX_EVENTS)
    if reports and os.access(reports, os.R_OK | os.X_OK):
        try:
            led_uid = _owner(reports)
        except OSError:
            led_uid = None
        if led_uid is not None:
            sources += [(p, LEDGER_POOL, led_uid) for p in sorted(glob.glob(os.path.join(reports, "*", "ledger.jsonl")))]
    budget = MAX_BYTES
    for path, pool, owner in sources:
        if len(events) >= MAX_EVENTS or budget <= 0:
            break
        t = tail(path, state["files"].get(path), MAX_EVENTS - len(events), budget, owner)
        if t is None:
            continue
        new[path] = t.st
        budget -= sum(len(line) + 1 for _, line in t.lines)
        for off, line in t.lines:
            fp = _fp(t.head[: min(FP_LEN, off + len(line) + 1)])[:16]
            evs: Sequence[dict[str, Any] | None] = []
            try:
                if pool is None:
                    evs = [take(line, t.uid, path, off, owner)]
                elif pool == LEDGER_POOL:
                    eid = hashlib.sha256(f"{path}:{t.st['inode']}:{fp}:{off}".encode()).hexdigest()[:32]
                    evs = ledger_events(args.bridge, path, eid, line, who, cache)
                else:
                    evs = [flow_event(pool, path, t.st["inode"], off, line, who, cache, fp)]
            except (ValueError, RecursionError) as e:  # nesting without end, a lone surrogate: left out, the rest goes on
                _skip(path, f"a bad line ({type(e).__name__})")
            events += [ev for ev in evs if ev]
        if t.more:
            break
    return events, new


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: Any, msg: Any, headers: Any, newurl: Any) -> None:
        return None  # never forward the secret header to another location


def post(url: str, secret: str, body: dict[str, Any]) -> bool:
    req = urllib.request.Request(  # local n8n URL from config
        url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", SECRET_HEADER: secret},
    )  # fmt: skip
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    try:
        with opener.open(req, timeout=10) as r:
            return bool(200 <= r.status < 300)
    except urllib.error.HTTPError as e:
        log(f"POST failed: HTTP {e.code}")
    except (urllib.error.URLError, OSError, ValueError) as e:
        log(f"POST failed: {type(e).__name__}")
    return False


def cycle(args: argparse.Namespace, state: dict[str, Any], secret: str | None) -> tuple[bool, int]:
    """One collect/derive/POST/commit round. Returns (ok, number of events)."""
    events, new_files = collect(args, state)
    rows, pend = copy.deepcopy(state["roster"]), copy.deepcopy(state["pending"])
    changed: set[str] = set()
    for ev in events:
        try:
            changed |= roster.apply(rows, ev, pend)
        except Exception as e:
            log(f"roster skipped one event: {type(e).__name__}")
    changed |= roster.sweep(rows, iso(dt.datetime.now(dt.UTC).isoformat()))
    body = {"events": events, "roster": [rows[i] for i in sorted(changed) if i in rows]}
    if args.dry_run:
        print(json.dumps(body, ensure_ascii=False))
        return True, len(events)
    if (events or body["roster"]) and not (secret and post(args.url, secret, body)):
        return False, len(events)
    roster.prune(rows, pend, iso(dt.datetime.now(dt.UTC).isoformat()))
    files = {p: s for p, s in {**state["files"], **new_files}.items() if os.path.exists(p)}
    if (files, rows, pend) != (state["files"], state["roster"], state["pending"]):
        state["files"], state["roster"], state["pending"] = files, rows, pend
        save_state(args.state, state)
    if events:
        log(f"sent {len(events)} events, {len(body['roster'])} roster rows")
    return True, len(events)


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    home = os.path.expanduser("~")
    e = os.environ.get
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--spool", action="append", help="spool dir (repeatable; replaces the defaults)")
    ap.add_argument("--flow-log", action="append", metavar="NAME=PATH", help="flow_engine.log (repeatable; replaces the defaults)")
    ap.add_argument("--bridge", default=e("AGENT_BRIDGE_DIR", VAR_BRIDGE), help="agent-bridge dir (ledgers, plan/grant names); '' disables")
    ap.add_argument("--url", default=e("AGENT_EVENTS_URL", "http://127.0.0.1:5678/webhook/agent-events"))
    ap.add_argument("--secret-file", default=e("AGENT_EVENTS_SECRET_FILE", os.path.join(home, ".config/agent-events/webhook_secret")))
    ap.add_argument("--state", default=e("AGENT_EVENTS_STATE", os.path.join(home, ".local/state/agent-events-forwarder/state.json")))
    ap.add_argument("--interval", type=float, default=2.0)
    ap.add_argument("--once", action="store_true", help="one cycle, then exit (non-zero if the POST failed)")
    ap.add_argument("--dry-run", action="store_true", help="print the batch JSON, no POST, no state save (implies --once)")
    if sys.platform == "win32":
        ap.set_defaults(
            secret_file=e("AGENT_EVENTS_SECRET_FILE", os.path.join(_win.state_dir(), "webhook_secret")),
            state=e("AGENT_EVENTS_STATE", os.path.join(_win.state_dir(), "forwarder-state.json")),
        )
    args = ap.parse_args(argv)
    args.spool = args.spool or default_spools(home)
    args.flow_logs = {n: p for n, _, p in (s.partition("=") for s in args.flow_log)} if args.flow_log else dict(DEFAULT_FLOW_LOGS)
    return args


def main(argv: list[str] | None = None) -> int:
    if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):  # inline: this file is also deployed on its own
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    args = parse_args(argv)
    secret = None
    if not args.dry_run:
        try:
            secret = read_secret(args.secret_file)
        except SecretError as e:
            log(str(e))
            return 2
    state = load_state(args.state)
    delay = 2.0
    while True:
        ok, n = cycle(args, state, secret)
        if args.once or args.dry_run:
            return 0 if ok else 1
        if ok:
            delay = 2.0
            time.sleep(0 if n >= MAX_EVENTS else args.interval)
        else:
            time.sleep(delay)
            delay = min(delay * 2, 60.0)


if __name__ == "__main__":
    sys.exit(main())
