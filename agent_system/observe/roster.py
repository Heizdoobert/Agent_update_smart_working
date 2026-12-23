"""Pure roster derivation: fold events into one row per agent (stdlib only).

`apply(roster, event, pending)` mutates `roster` (agent_id -> row) and `pending`
(Agent tool_use_id -> spawn info) and returns the set of changed row ids.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from typing import Any

Row = dict[str, Any]
TIERS = ("opus", "sonnet", "haiku", "fable")
TERMINAL = ("done", "failed", "partial", "skipped")
PRUNE_DAYS = 14
PENDING_HOURS = 24
STALE_MIN = 30  # a live agent is never silent this long: a foreground tool call is capped at 10 min
LATE_SEC = 5  # events of parallel hooks may arrive out of order by less than this
FLOW_OK = ("done", "failed")

RESERVED = ("flow:", "spawn:", "main:", "conv:", "done:", "old:")  # ids that agent-top gives itself


class _Foreign(Exception):
    """The row exists and belongs to another uid: the event is ignored."""


def tier(cands: list[str | None], raw: str | None = None) -> str:
    """First tier name (opus|sonnet|haiku|fable) found in the candidates, else `raw` (a model string) or "unknown"."""
    for c in cands:
        low = (c or "").lower()
        for t in TIERS:
            if t in low:
                return t
    return raw or "unknown"


def _head(v: Any, n: int) -> str:
    return v[:n] if isinstance(v, str) else ""


def _secs(a: str, b: str) -> float:
    return (dt.datetime.fromisoformat(b.replace("Z", "+00:00")) - dt.datetime.fromisoformat(a.replace("Z", "+00:00"))).total_seconds()


def _new(aid: str, ev: dict[str, Any], agent_type: str, parent: str | None) -> Row:
    return {
        "agent_id": aid, "parent_id": parent, "session_id": ev.get("session_id"), "pool": ev.get("pool", "claude"),
        "host": ev.get("host"), "user": ev.get("user"), "uid": ev.get("uid"),
        "source_tool": ev.get("source_tool"), "role": "", "agent_type": agent_type, "model_tier": "unknown",
        "status": "running", "started_at": ev["ts"], "ended_at": None, "last_action": "", "tool_calls": 0, "updated_at": ev["ts"],
    }  # fmt: skip


def _ensure(rows: dict[str, Row], aid: str, ev: dict[str, Any], agent_type: str, parent: str | None, changed: set[str]) -> tuple[Row, bool]:
    created = aid not in rows
    if created:
        rows[aid] = _new(aid, ev, agent_type, parent)
    elif rows[aid].get("uid") not in (None, ev.get("uid")):
        raise _Foreign(aid)
    changed.add(aid)
    return rows[aid], created


def _finish(r: Row, status: str, ev: dict[str, Any]) -> None:
    r["status"] = status
    r["ended_at"] = ev["ts"]


def _input_head(ev: dict[str, Any]) -> str:
    inp = ev.get("input") or ""
    try:
        d = json.loads(inp)
    except ValueError:
        return inp[:60]
    if isinstance(d, dict):
        for k in ("description", "command", "file_path", "pattern", "path", "url"):
            if isinstance(d.get(k), str):
                return str(d[k])[:60]
    return inp[:60]


def apply(rows: dict[str, Row], ev: dict[str, Any], pending: dict[str, Any] | None = None) -> set[str]:
    """Fold one event into rows; events touching a row owned by another uid (ev["uid"]) are ignored."""
    pending = {} if pending is None else pending
    changed: set[str] = set()
    try:
        if ev.get("pool", "claude") != "claude":
            _flow(rows, ev, changed)
        elif not str(ev.get("agent_id") or "").startswith(RESERVED):
            _claude(rows, ev, pending, changed)
    except _Foreign:
        pass
    return changed


def _owned(pd: dict[str, Any], ev: dict[str, Any]) -> bool:
    return pd.get("uid") in (None, ev.get("uid"))


def _claude(rows: dict[str, Row], ev: dict[str, Any], pending: dict[str, Any], changed: set[str]) -> None:
    name, tool, meta, ts = ev.get("event"), ev.get("tool_name"), ev.get("meta") or {}, ev["ts"]
    sid = ev.get("session_id") or ""
    main, aid = f"main:{sid}", ev.get("agent_id")
    me = aid or main
    for i in (main, aid):  # preflight: never mutate anything for a foreign event
        if i in rows and rows[i].get("uid") not in (None, ev.get("uid")):
            raise _Foreign(i)
    _ensure(rows, main, ev, "main", None, changed)
    if aid:
        mine, created = _ensure(rows, aid, ev, ev.get("agent_type") or "subagent", None, changed)
        if created:
            mine["model_tier"] = tier([ev.get("agent_type"), ev.get("model")], ev.get("model"))
            _provisional(mine, aid, ev, pending, sid)
    else:
        mine = rows[main]
        if ev.get("model"):
            mine["model_tier"] = tier([ev["model"]], ev["model"])
    mine["updated_at"] = ts
    if mine["status"] == "stale" and name not in ("Stop", "SubagentStop", "SessionEnd"):
        mine.update(status="running", ended_at=None)  # it was only quiet, or it was resumed
    elif name == "SubagentStart" and mine["status"] == "done" and _secs(mine["ended_at"], ts) > LATE_SEC:
        mine.update(status="running", ended_at=None)  # resumed after it finished; a merely late start event is ignored

    if name == "SessionStart" and meta.get("source") in ("startup", "resume"):  # a new process: it has no prompt yet
        rows[main].update(status="idle", ended_at=None)
        _orphan(rows, sid, ev, changed)
    elif name in ("SessionStart", "UserPromptSubmit"):
        rows[main].update(status="running", ended_at=None)
        if not rows[main]["role"]:
            rows[main]["role"] = _head(ev.get("input"), 200)
    elif name == "PreToolUse":
        mine["tool_calls"] += 1
        mine["last_action"] = f"{tool} {_input_head(ev)}".strip()
        if tool == "Agent" and ev.get("tool_use_id"):
            pending[ev["tool_use_id"]] = {
                "session": sid, "parent": me, "ts": ts, "child": None, "uid": ev.get("uid"),
                "role": meta.get("description") or meta.get("prompt_head") or "", "agent_type": meta.get("subagent_type"),
            }  # fmt: skip
    elif name == "PostToolUse" and tool == "Agent":
        pd = _pop(pending, ev)
        if isinstance(child := meta.get("child_agent_id"), str) and child and not child.startswith(RESERVED):
            _link(rows, meta, pd, me, ev, changed)
    elif name == "PostToolUseFailure" and tool == "Agent":
        pd = _pop(pending, ev)
        if pd.get("child") in rows and rows[pd["child"]].get("uid") in (None, ev.get("uid")):
            r = rows[pd["child"]]
            changed.add(pd["child"])
        else:
            atype = meta.get("subagent_type") or pd.get("agent_type") or "unknown"
            r, _ = _ensure(rows, f"spawn:{ev.get('tool_use_id')}", ev, atype, me, changed)
            r["role"] = meta.get("description") or pd.get("role") or meta.get("prompt_head") or ""
        _finish(r, "failed", ev)
        r["updated_at"] = ts
    elif name == "SubagentStop" and aid:
        if mine["status"] != "failed":
            _finish(mine, "done", ev)
    elif name == "Stop" and not aid:
        if mine["status"] in ("running", "stale"):
            mine.update(status="idle", ended_at=None)
    elif name == "SessionEnd":
        _finish(rows[main], "done", ev)
        _orphan(rows, sid, ev, changed)


def _orphan(rows: dict[str, Row], sid: str, ev: dict[str, Any], changed: set[str]) -> None:
    """The session's process is gone, so its running subagents died with it; a killed subagent sends no SubagentStop."""
    for i, r in rows.items():
        if r["session_id"] == sid and r["agent_type"] != "main" and r["status"] == "running" and r.get("uid") in (None, ev.get("uid")):
            r.update(status="stale", ended_at=r["updated_at"])
            changed.add(i)


def sweep(rows: dict[str, Row], now: str) -> set[str]:
    """Mark claude rows `stale` that say running but sent nothing for STALE_MIN and have no live child; the next event revives them."""
    old = (dt.datetime.fromisoformat(now.replace("Z", "+00:00")) - dt.timedelta(minutes=STALE_MIN)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    live = {i for i, r in rows.items() if r["status"] == "running" and r["updated_at"] >= old}
    for i in list(live):  # a parent that waits for a live child is quiet, not stale
        while (p := rows[i].get("parent_id")) in rows and p not in live:
            live.add(p)
            i = p
    out = {i for i, r in rows.items() if r["status"] == "running" and r.get("pool") == "claude" and i not in live}
    for i in out:
        rows[i].update(status="stale", ended_at=rows[i]["updated_at"])
    return out


def _pop(pending: dict[str, Any], ev: dict[str, Any]) -> dict[str, Any]:
    tid = str(ev.get("tool_use_id"))
    if tid in pending and _owned(pending[tid], ev):
        return pending.pop(tid)  # type: ignore[no-any-return]
    return {}


def _provisional(row: Row, aid: str, ev: dict[str, Any], pending: dict[str, Any], sid: str) -> None:
    """New subagent row: link to the single unlinked pending spawn of the same type in this session."""
    if ev.get("event") != "SubagentStart":
        return
    atype = ev.get("agent_type") or "general-purpose"
    cands = [
        pd for pd in pending.values() if _owned(pd, ev)
        and pd["session"] == sid and (pd["agent_type"] or "general-purpose") == atype and not pd["child"] and pd["parent"] != aid
    ]  # fmt: skip
    if len(cands) == 1:
        cands[0]["child"] = aid
        row["parent_id"], row["role"] = cands[0]["parent"], cands[0]["role"]


def _link(rows: dict[str, Row], meta: dict[str, Any], pd: dict[str, Any], me: str, ev: dict[str, Any], changed: set[str]) -> None:
    """PostToolUse(Agent): the only definitive parent/child link."""
    child = meta["child_agent_id"]
    wrong = pd.get("child")
    if wrong and wrong != child and wrong in rows and rows[wrong].get("uid") in (None, ev.get("uid")):
        w = rows[wrong]  # provisional guess was wrong: unlink it
        w["parent_id"], w["role"] = None, "" if w["role"] == pd.get("role") else w["role"]
        changed.add(wrong)
    atype = meta.get("subagent_type") or pd.get("agent_type") or "subagent"
    r, _ = _ensure(rows, child, ev, atype, me, changed)
    r["parent_id"] = me
    r["role"] = meta.get("description") or pd.get("role") or meta.get("prompt_head") or r["role"]
    if atype != "subagent":
        r["agent_type"] = atype
    resolved = meta.get("resolved_model")
    if resolved or r["model_tier"] == "unknown":
        r["model_tier"] = tier([resolved or atype], resolved)
    status = meta.get("child_status")
    if status == "completed" and r["status"] != "failed":
        _finish(r, "done", ev)
    elif status in ("failed", "error"):
        _finish(r, "failed", ev)
    r["updated_at"] = ev["ts"]


def _strip_task(msg: str) -> str:
    m = re.fullmatch(r"\s*task:\[(.*)\]\s*", msg, re.S)
    return (m.group(1) if m else msg)[:200]


def _flow(rows: dict[str, Row], ev: dict[str, Any], changed: set[str]) -> None:
    pool, name, meta = ev["pool"], ev.get("event"), ev.get("meta") or {}
    tid, pid, step, status = meta.get("task_id"), meta.get("plan"), meta.get("step"), meta.get("status")
    why = f" {_head(meta.get('reason'), 40)}" if meta.get("reason") else ""  # flowexec: FAILED_WORKER, QUOTA_CAP, ...
    if name in ("task_submitted", "exec") and tid:
        r, _ = _ensure(rows, f"flow:{pool}:task:{tid}", ev, "task", None, changed)
        if name == "task_submitted":
            r.update(status="queued", role=_strip_task(ev.get("input") or ""), last_action="task_submitted")
        else:
            backend = ev.get("agent_type") or meta.get("backend")
            r["agent_type"] = backend or r["agent_type"]
            r["model_tier"] = tier([ev.get("model")], ev.get("model"))
            _finish(r, status if status in FLOW_OK else ("done" if status is None else "failed"), ev)
            r["last_action"] = f"exec {backend or ''}".strip()
            if status not in (*FLOW_OK, None):
                r["last_action"] += f" status={str(status)[:40]}"
    elif name in ("plan", "plan_step") and pid:
        plan, _ = _ensure(rows, f"flow:{pool}:plan:{pid}", ev, "plan", None, changed)
        plan["role"] = plan["role"] or _head(meta.get("goal"), 200)
        if name == "plan":
            plan["last_action"] = f"plan {status or ''}{why}".strip()
            plan["status"] = status or plan["status"]
            r = plan
        else:
            r, _ = _ensure(rows, f"flow:{pool}:step:{pid}/{step}", ev, "plan_step", plan["agent_id"], changed)
            r["role"] = r["role"] or _head(meta.get("title"), 200)
            r["status"] = status or r["status"]
            r["last_action"] = f"step {r['status']}{why}"
        if r["status"] in TERMINAL:
            r["ended_at"] = ev["ts"]
    else:
        return
    for i in changed:
        rows[i]["updated_at"] = ev["ts"]


def prune(rows: dict[str, Row], pending: dict[str, Any], now: str) -> None:
    """Drop rows (any status) not updated for 14 days and spawn records older than 24 h (now: ISO-8601 Z)."""
    t = dt.datetime.fromisoformat(now.replace("Z", "+00:00"))
    old_row = (t - dt.timedelta(days=PRUNE_DAYS)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    old_pend = (t - dt.timedelta(hours=PENDING_HOURS)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    for k in [k for k, r in rows.items() if r["updated_at"] < old_row]:
        del rows[k]
    for k in [k for k, p in pending.items() if p["ts"] < old_pend]:
        del pending[k]
