"""Roster derivation: claude pool tree from the nested capture, flow pools."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

from agent_system.observe import hook, roster

FIXTURE = Path(__file__).parent / "fixtures" / "nested_capture.jsonl"
CAPTURE = [json.loads(line) for line in FIXTURE.read_text().splitlines()]
T0 = dt.datetime(2026, 12, 21, 10, 0, 0, tzinfo=dt.UTC)
SID = "29990628-e068-481a-9d88-69b6045e0e96"
MAIN, CHILD, GRAND = f"main:{SID}", "a0cd39de946df38f3", "a98db1a29e9960ea8"


def events(payloads: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [hook.build_event(p, T0 + dt.timedelta(milliseconds=100 * i)) for i, p in enumerate(payloads)]


def derive(evs: list[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    pending: dict[str, Any] = {}
    for e in evs:
        roster.apply(rows, e, pending)
    return rows, pending


def move_after(payloads: list[dict[str, Any]], start_agent: str, tool_use_id: str) -> list[dict[str, Any]]:
    """Move SubagentStart(start_agent) after PostToolUse(Agent, tool_use_id)."""
    start = next(p for p in payloads if p["hook_event_name"] == "SubagentStart" and p["agent_id"] == start_agent)
    rest = [p for p in payloads if p is not start]
    i = next(i for i, p in enumerate(rest) if p["hook_event_name"] == "PostToolUse" and p.get("tool_use_id") == tool_use_id)
    return [*rest[: i + 1], start, *rest[i + 1 :]]


def check_tree(rows: dict[str, dict[str, Any]]) -> None:
    assert set(rows) == {MAIN, CHILD, GRAND}
    assert rows[MAIN]["parent_id"] is None and rows[MAIN]["agent_type"] == "main"
    assert rows[CHILD]["parent_id"] == MAIN and rows[GRAND]["parent_id"] == CHILD
    assert rows[CHILD]["role"] == "Nested worker-haiku echo test"
    assert rows[GRAND]["role"] == "Run echo nested-ok"
    assert rows[MAIN]["role"].startswith("Use the Agent tool to spawn ONE subagent")
    for i in (MAIN, CHILD, GRAND):
        assert rows[i]["model_tier"] == "haiku" and rows[i]["status"] == "done", i
        assert rows[i]["session_id"] == SID and rows[i]["pool"] == "claude" and rows[i]["ended_at"]
    assert rows[CHILD]["agent_type"] == rows[GRAND]["agent_type"] == "worker-haiku"
    assert (rows[MAIN]["tool_calls"], rows[CHILD]["tool_calls"], rows[GRAND]["tool_calls"]) == (1, 2, 2)
    assert rows[GRAND]["last_action"].startswith("SubagentHandback")
    assert rows[MAIN]["started_at"] < rows[CHILD]["started_at"] < rows[GRAND]["started_at"]


def test_nested_capture_tree() -> None:
    rows, pending = derive(events(CAPTURE))
    check_tree(rows)
    assert pending == {}


def test_subagent_start_after_post_tool_use_agent() -> None:
    p = move_after(CAPTURE, CHILD, "toolu_01HmRDSC38PEpevnCNnth9BP")
    p = move_after(p, GRAND, "toolu_018rkpr9Zmr8EP87e5cnd2dB")  # even after SubagentStop(grand)
    rows, _ = derive(events(p))
    # a late SubagentStart must not regress status of an already finished agent
    assert rows[GRAND]["status"] == "done"
    assert rows[CHILD]["parent_id"] == MAIN and rows[GRAND]["parent_id"] == CHILD
    assert rows[CHILD]["role"] == "Nested worker-haiku echo test" and rows[GRAND]["role"] == "Run echo nested-ok"


def test_provisional_parent_from_pending_before_post() -> None:
    evs = events(CAPTURE)
    cut = next(i for i, e in enumerate(evs) if e["event"] == "SubagentStart" and e["agent_id"] == GRAND) + 1
    rows, pending = derive(evs[:cut])
    assert rows[GRAND]["parent_id"] == CHILD and rows[GRAND]["role"] == "Run echo nested-ok"
    assert rows[CHILD]["parent_id"] == MAIN
    assert list(pending) == ["toolu_018rkpr9Zmr8EP87e5cnd2dB"]


def test_ambiguous_candidates_no_provisional_then_definitive() -> None:
    sid = "S"

    def ev(event: str, **kw: Any) -> dict[str, Any]:
        return hook.build_event({"hook_event_name": event, "session_id": sid, "model": "claude-opus-5-5", **kw}, T0)

    def pre(tid: str, desc: str) -> dict[str, Any]:
        ti = {"description": desc, "prompt": "p " + desc, "subagent_type": "worker-sonnet"}
        return ev("PreToolUse", tool_name="Agent", tool_use_id=tid, tool_input=ti)

    def post(tid: str, desc: str, child: str) -> dict[str, Any]:
        ti = {"description": desc, "prompt": "p", "subagent_type": "worker-sonnet"}
        return ev("PostToolUse", tool_name="Agent", tool_use_id=tid, tool_input=ti,
                  tool_response={"agentId": child, "status": "async_launched", "resolvedModel": "claude-sonnet-5-5"})  # fmt: skip

    rows: dict[str, dict[str, Any]] = {}
    pending: dict[str, Any] = {}
    for e in (pre("t1", "one"), pre("t2", "two"), ev("SubagentStart", agent_id="c2", agent_type="worker-sonnet")):
        roster.apply(rows, e, pending)
    assert rows["c2"]["parent_id"] == "main:S" and rows["c2"]["role"] == ""  # default, two candidates
    roster.apply(rows, ev("SubagentStart", agent_id="c1", agent_type="worker-sonnet"), pending)
    roster.apply(rows, post("t2", "two", "c2"), pending)
    roster.apply(rows, post("t1", "one", "c1"), pending)
    assert rows["c2"]["role"] == "two" and rows["c1"]["role"] == "one"
    assert rows["c1"]["model_tier"] == rows["c2"]["model_tier"] == "sonnet"
    assert rows["c1"]["status"] == "running" and pending == {}  # async_launched stays running
    assert rows["main:S"]["model_tier"] == "opus"


def test_changed_ids_returned() -> None:
    rows: dict[str, dict[str, Any]] = {}
    pending: dict[str, Any] = {}
    evs = events(CAPTURE)
    assert roster.apply(rows, evs[0], pending) == {MAIN}
    changed: set[str] = set()
    for e in evs[1:]:
        changed |= roster.apply(rows, e, pending)
    assert changed == {MAIN, CHILD, GRAND}


def test_failed_spawn_row_and_failed_child_status() -> None:
    base = {"session_id": "S", "model": "claude-opus-5-5"}
    ti = {"description": "doomed", "prompt": "x", "subagent_type": "worker-opus"}
    rows: dict[str, dict[str, Any]] = {}
    pending: dict[str, Any] = {}
    seq = [
        {**base, "hook_event_name": "PreToolUse", "tool_name": "Agent", "tool_use_id": "tf", "tool_input": ti},
        {**base, "hook_event_name": "PostToolUseFailure", "tool_name": "Agent", "tool_use_id": "tf", "tool_input": ti, "error": "nope"},
        {**base, "hook_event_name": "PostToolUse", "tool_name": "Agent", "tool_use_id": "tg", "tool_input": ti,
         "tool_response": {"agentId": "cx", "status": "failed"}},
    ]  # fmt: skip
    for p in seq:
        roster.apply(rows, hook.build_event(p, T0), pending)
    assert rows["spawn:tf"]["status"] == "failed" and rows["spawn:tf"]["role"] == "doomed"
    assert rows["spawn:tf"]["parent_id"] == "main:S" and rows["spawn:tf"]["agent_type"] == "worker-opus"
    assert rows["cx"]["status"] == "failed" and rows["cx"]["parent_id"] == "main:S"


def test_main_idle_on_stop_running_on_prompt() -> None:
    evs = events(CAPTURE)
    rows, _ = derive([e for e in evs if e["event"] in ("SessionStart", "UserPromptSubmit", "Stop")][:3])
    assert rows[MAIN]["status"] == "idle"
    rows, _ = derive([e for e in evs if e["event"] in ("SessionStart", "UserPromptSubmit", "Stop")][:2])
    assert rows[MAIN]["status"] == "running"


def test_model_tier() -> None:
    t = roster.tier
    assert t(["claude-opus-5-5"]) == "opus" and t(["x", "claude-fable-1"]) == "fable"
    assert t(["worker-sonnet"]) == "sonnet" and t(["gpt-9"], "gpt-9") == "gpt-9" and t([None, ""]) == "unknown"
    assert t(["general-purpose"]) == "unknown"
    assert t(["worker-opus", "claude-haiku-5-5"]) == "opus"


def flow_ev(name: str, pool: str = "flow_skill", **kw: Any) -> dict[str, Any]:
    meta = kw.pop("meta", {})
    return {"v": 1, "ts": "2026-12-21T10:00:00.000Z", "host": "h", "user": "u", "pool": pool, "event": name, "meta": meta, **kw}


def test_flow_task_rows() -> None:
    rows: dict[str, dict[str, Any]] = {}
    ch = roster.apply(rows, flow_ev("task_submitted", input="task:[Fix the thing]", meta={"task_id": "111"}))
    tid = "flow:flow_skill:task:111"
    assert ch == {tid} and rows[tid]["status"] == "queued" and rows[tid]["role"] == "Fix the thing"
    assert rows[tid]["parent_id"] is None and rows[tid]["pool"] == "flow_skill"
    roster.apply(rows, flow_ev("exec", model="haiku", agent_type="claude:haiku", meta={"task_id": "111", "status": "done", "backend": "claude:haiku"}))
    r = rows[tid]
    assert r["status"] == "done" and r["model_tier"] == "haiku" and r["agent_type"] == "claude:haiku" and r["ended_at"]
    roster.apply(rows, flow_ev("exec", model="haiku", meta={"task_id": "222", "status": "failed"}))
    assert rows["flow:flow_skill:task:222"]["status"] == "failed"
    roster.apply(rows, flow_ev("api", meta={}))  # ignored
    roster.apply(rows, flow_ev("exec", meta={}))  # no task id: ignored
    assert len(rows) == 2


def test_flow_plan_and_steps() -> None:
    rows: dict[str, dict[str, Any]] = {}
    pid = "20261209-101230-139f"
    pool = "close_workflow"
    roster.apply(rows, flow_ev("plan_step", pool, meta={"plan": pid, "step": "s1", "status": "done", "title": "Do A", "goal": "Big goal"}))
    plan, step = f"flow:{pool}:plan:{pid}", f"flow:{pool}:step:{pid}/s1"
    assert rows[plan]["status"] == "running" and rows[plan]["role"] == "Big goal"
    assert rows[step]["parent_id"] == plan and rows[step]["role"] == "Do A" and rows[step]["status"] == "done"
    assert rows[step]["ended_at"]
    roster.apply(rows, flow_ev("plan", pool, meta={"plan": pid, "status": "partial"}))
    assert rows[plan]["status"] == "partial" and rows[plan]["ended_at"] and rows[plan]["role"] == "Big goal"


def test_prune_old_finished_rows_and_stale_pending() -> None:
    now = "2026-12-21T00:00:00.000Z"
    old, new = "2026-12-01T00:00:00.000Z", "2026-12-20T00:00:00.000Z"

    def row(status: str, upd: str) -> dict[str, Any]:
        return {"status": status, "updated_at": upd}

    rows = {"a": row("done", old), "b": row("failed", old), "c": row("running", old), "d": row("done", new), "e": row("idle", old)}
    pending = {"x": {"ts": "2026-12-19T00:00:00.000Z"}, "y": {"ts": "2026-12-20T23:00:00.000Z"}}
    roster.prune(rows, pending, now)
    assert set(rows) == {"c", "d", "e"} and set(pending) == {"y"}
