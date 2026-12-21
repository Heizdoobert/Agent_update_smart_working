"""Tail local spools and flow_engine logs, derive the roster, POST batches to n8n.

systemd --user service. Standalone install: forwarder.py + redact.py + roster.py side by side.
At-least-once: offsets and roster state are saved (one atomic file) only after a 2xx POST.
"""

from __future__ import annotations

import argparse
import copy
import datetime as dt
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
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from agent_system.observe import redact, roster
else:
    if __package__:
        redact = importlib.import_module(f"{__package__}.redact")
        roster = importlib.import_module(f"{__package__}.roster")
    else:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        redact = importlib.import_module("redact")
        roster = importlib.import_module("roster")

VAR_EVENTS = "/var/lib/agent-bridge/events"
DEFAULT_FLOW_LOGS = {
    "flow_skill": "/mnt/second_drive/FLOW_SKILL/logs/flow_engine.log",
    "close_workflow": "/home/alexheiz/Pixi Projects/Close_workflow/logs/flow_engine.log",
}
MAX_EVENTS = 200
MAX_BYTES = 512 * 1024
MAX_SPOOL_LINE = 16 * 1024
SECRET_HEADER = "X-Agent-Events-Secret"
_TEXT_LINE = re.compile(r"\[([^\]]+)\] \[TASK:(\d+)\] (.*)", re.S)
_ID = re.compile(r"[\w.-]+")
_FLOW_META = ("task_id", "plan", "step", "status", "backend", "attempts", "duration_ms", "cost_usd", "level", "role")


def log(msg: str) -> None:
    print(f"forwarder: {msg}", file=sys.stderr, flush=True)


# ---- secret / state --------------------------------------------------------


class SecretError(Exception):
    """Message is safe to print: it never contains the secret."""


def read_secret(path: str) -> str:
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
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


# ---- tailing ---------------------------------------------------------------


def read_new(
    path: str, fstate: dict[str, int] | None, max_lines: int, max_bytes: int
) -> tuple[list[tuple[int, bytes]], dict[str, int] | None]:
    """Complete new lines as (start_offset, line); new {inode, offset} state or None if unreadable."""
    try:
        with open(path, "rb") as f:
            st = os.fstat(f.fileno())
            off = fstate["offset"] if fstate and fstate["inode"] == st.st_ino and st.st_size >= fstate["offset"] else 0
            f.seek(off)
            chunk = f.read(max_bytes)
    except OSError:
        return [], None
    lines: list[tuple[int, bytes]] = []
    pos = 0
    while len(lines) < max_lines:
        nl = chunk.find(b"\n", pos)
        if nl < 0:
            break
        lines.append((off + pos, chunk[pos:nl]))
        pos = nl + 1
    if not lines and len(chunk) == max_bytes:
        pos = len(chunk)  # one oversized unterminated line: skip it
    return lines, {"inode": st.st_ino, "offset": off + pos}


# ---- event construction ----------------------------------------------------


def _user() -> str:
    try:
        import pwd

        return pwd.getpwuid(os.getuid()).pw_name
    except Exception:
        return os.environ.get("USER") or str(os.getuid())


def ident() -> dict[str, Any]:
    return {"host": socket.gethostname(), "uid": os.getuid(), "user": _user()}


def iso(ts: Any) -> str:
    try:
        d = dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        d = d.astimezone(dt.UTC) if d.tzinfo else d.replace(tzinfo=dt.UTC)
    except ValueError:
        d = dt.datetime.now(dt.UTC)
    return d.strftime("%Y-%m-%dT%H:%M:%S.") + f"{d.microsecond // 1000:03d}Z"


def _flow_base(pool: str, eid: str, ts: str, name: str, who: dict[str, Any], **kw: Any) -> dict[str, Any]:
    ev: dict[str, Any] = {
        "v": 1, "event_id": eid, "ts": ts, **who, "pool": pool, "session_id": None, "agent_id": None, "agent_type": None,
        "event": name, "tool_name": None, "tool_use_id": None, "prompt_id": None, "model": None, "cwd": None,
        "transcript_path": None, "meta": {},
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
        if _ID.fullmatch(pid):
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
    pool: str, path: str, inode: int, offset: int, line: bytes, who: dict[str, Any], cache: dict[str, dict[str, Any]]
) -> dict[str, Any] | None:
    text = line.decode("utf-8", "replace").strip()
    eid = hashlib.sha256(f"{path}:{inode}:{offset}".encode()).hexdigest()[:32]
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


def spool_event(line: bytes) -> dict[str, Any] | None:
    """Parse a hook spool line; defence in depth: re-mask free text and meta."""
    if len(line) > MAX_SPOOL_LINE:
        return None
    try:
        ev = json.loads(line)
    except ValueError:
        return None
    if not isinstance(ev, dict) or not all(isinstance(ev.get(k), str) for k in ("event_id", "ts", "event")):
        return None
    for k in ("input", "output"):
        if isinstance(ev.get(k), str):
            ev[k] = redact.mask_text(ev[k])
    ev["meta"] = redact.mask(ev["meta"]) if isinstance(ev.get("meta"), dict) else {}
    return ev


# ---- one cycle -------------------------------------------------------------


def default_spools(home: str, var_events: str = VAR_EVENTS) -> list[str]:
    dirs = [os.path.join(home, ".local", "state", "agent-events")]
    dirs += [d for d in sorted(glob.glob(os.path.join(var_events, "*"))) if os.path.isdir(d) and os.access(d, os.R_OK | os.X_OK)]
    return dirs


def collect(args: argparse.Namespace, state: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, dict[str, int]]]:
    """New events (<= MAX_EVENTS, <= MAX_BYTES raw) and the file offsets they would advance to."""
    who, cache = ident(), dict[str, dict[str, Any]]()
    sources: list[tuple[str, str | None]] = [(p, None) for d in args.spool for p in sorted(glob.glob(os.path.join(d, "events-*.jsonl")))]
    sources += [(path, pool) for pool, path in args.flow_logs.items()]
    events: list[dict[str, Any]] = []
    new: dict[str, dict[str, int]] = {}
    budget = MAX_BYTES
    for path, pool in sources:
        if len(events) >= MAX_EVENTS or budget <= 0:
            break
        lines, fst = read_new(path, state["files"].get(path), MAX_EVENTS - len(events), budget)
        if fst is None:
            continue
        new[path] = fst
        budget -= sum(len(line) + 1 for _, line in lines)
        for off, line in lines:
            ev = spool_event(line) if pool is None else flow_event(pool, path, fst["inode"], off, line, who, cache)
            if ev:
                events.append(ev)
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
    body = {"events": events, "roster": [rows[i] for i in sorted(changed) if i in rows]}
    if args.dry_run:
        print(json.dumps(body, ensure_ascii=False))
        return True, len(events)
    if (events or body["roster"]) and not (secret and post(args.url, secret, body)):
        return False, len(events)
    roster.prune(rows, pend, iso(dt.datetime.now(dt.UTC).isoformat()))
    state["files"] = {p: s for p, s in {**state["files"], **new_files}.items() if os.path.exists(p)}
    state["roster"], state["pending"] = rows, pend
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
    ap.add_argument("--url", default=e("AGENT_EVENTS_URL", "http://127.0.0.1:5678/webhook/agent-events"))
    ap.add_argument("--secret-file", default=e("AGENT_EVENTS_SECRET_FILE", os.path.join(home, ".config/agent-events/webhook_secret")))
    ap.add_argument("--state", default=e("AGENT_EVENTS_STATE", os.path.join(home, ".local/state/agent-events-forwarder/state.json")))
    ap.add_argument("--interval", type=float, default=2.0)
    ap.add_argument("--once", action="store_true", help="one cycle, then exit (non-zero if the POST failed)")
    ap.add_argument("--dry-run", action="store_true", help="print the batch JSON, no POST, no state save (implies --once)")
    args = ap.parse_args(argv)
    args.spool = args.spool or default_spools(home)
    args.flow_logs = {n: p for n, _, p in (s.partition("=") for s in args.flow_log)} if args.flow_log else dict(DEFAULT_FLOW_LOGS)
    return args


def main(argv: list[str] | None = None) -> int:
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
