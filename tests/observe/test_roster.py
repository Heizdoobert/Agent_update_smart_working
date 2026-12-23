"""Roster derivation: claude pool tree from the nested capture, flow pools."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

from agent_system.observe import hook, roster

FIXTURE = Path(__file__).parent / "fixtures" / "nested_capture.jsonl"
CAPTURE = [json.loads(line) for line in FIXTURE.read_text(encoding="utf-8").splitlines()]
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
    assert rows["c2"]["parent_id"] is None and rows["c2"]["role"] == ""  # two candidates: unlinked until PostToolUse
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
    roster.apply(
        rows,
        flow_ev("exec", model="haiku", agent_type="claude:haiku", meta={"task_id": "111", "status": "done", "backend": "claude:haiku"}),
    )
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

    rows = {"a": row("done", old), "b": row("failed", old), "c": row("running", old), "d": row("done", new), "e": row("idle", old),
            "f": row("running", new)}  # fmt: skip
    pending = {"x": {"ts": "2026-12-19T00:00:00.000Z"}, "y": {"ts": "2026-12-20T23:00:00.000Z"}}
    roster.prune(rows, pending, now)
    assert set(rows) == {"d", "f"} and set(pending) == {"y"}  # F15: any status older than 14 days goes


# ---- review fixes ----------------------------------------------------------


def cev(event: str, uid: int = 1000, sid: str = "S", ts: str = "2026-12-21T10:00:00.000Z", **kw: Any) -> dict[str, Any]:
    e = hook.build_event({"hook_event_name": event, "session_id": sid, "model": "claude-opus-5-5", **kw}, T0)
    return {**e, "uid": uid, "ts": ts}


def agent_pre(tid: str, desc: str = "d", stype: str | None = "worker-sonnet", **kw: Any) -> dict[str, Any]:
    ti = {"description": desc, "prompt": "p", **({"subagent_type": stype} if stype else {})}
    return cev("PreToolUse", tool_name="Agent", tool_use_id=tid, tool_input=ti, **kw)


def agent_post(tid: str, child: str, desc: str = "d", **kw: Any) -> dict[str, Any]:
    ti = {"description": desc, "prompt": "p", "subagent_type": "worker-sonnet"}
    return cev("PostToolUse", tool_name="Agent", tool_use_id=tid, tool_input=ti,
               tool_response={"agentId": child, "status": "async_launched", "resolvedModel": "claude-sonnet-5-5"}, **kw)  # fmt: skip


def run(evs: list[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    pending: dict[str, Any] = {}
    for e in evs:
        roster.apply(rows, e, pending)
    return rows, pending


def test_rows_carry_source_tool() -> None:
    rows, _ = run([cev("SessionStart")])
    assert rows["main:S"]["source_tool"] == "claude-code"
    rows, _ = run([{**cev("SessionStart"), "source_tool": "codex"}])
    assert rows["main:S"]["source_tool"] == "codex"


def test_f4_rows_record_owner_uid_and_foreign_uid_cannot_modify() -> None:
    rows, pending = run([cev("SessionStart", uid=1000), agent_pre("t1", uid=1000)])
    assert rows["main:S"]["uid"] == 1000
    before = json.dumps(rows, sort_keys=True)
    forged = [
        cev("SessionEnd", uid=999),
        cev("PreToolUse", uid=999, tool_name="Bash", tool_use_id="x", tool_input={"command": "ls"}),
        cev("SubagentStart", uid=999, agent_id="a1", agent_type="worker-sonnet"),
        agent_post("t1", "c1", uid=999),
    ]
    for e in forged:
        assert roster.apply(rows, e, pending) == set()
    assert json.dumps(rows, sort_keys=True) == before and "t1" in pending and set(rows) == {"main:S"}
    # same uid may continue
    roster.apply(rows, cev("SessionEnd", uid=1000), pending)
    assert rows["main:S"]["status"] == "done"


def test_f4_foreign_uid_cannot_hijack_subagent_or_flow_ids() -> None:
    rows, pending = run([cev("SubagentStart", uid=1000, agent_id="a1", agent_type="worker-sonnet")])
    assert rows["a1"]["uid"] == 1000
    assert roster.apply(rows, cev("SubagentStop", uid=999, sid="Z", agent_id="a1", agent_type="x"), pending) == set()
    assert rows["a1"]["status"] == "running"
    # an agent uid cannot squat a flow row id
    assert roster.apply(rows, cev("PreToolUse", uid=999, agent_id="flow:flow_skill:task:1", tool_name="Bash"), pending) == set()
    assert "flow:flow_skill:task:1" not in rows
    roster.apply(rows, flow_ev("task_submitted", uid=1000, input="x", meta={"task_id": "1"}), pending)
    assert rows["flow:flow_skill:task:1"]["uid"] == 1000
    assert roster.apply(rows, flow_ev("exec", uid=999, meta={"task_id": "1", "status": "failed"}), pending) == set()
    assert rows["flow:flow_skill:task:1"]["status"] == "queued"


def test_f16_new_subagent_parent_none_until_linked() -> None:
    rows, _ = run([cev("SubagentStart", agent_id="a1", agent_type="worker-sonnet")])
    assert rows["a1"]["parent_id"] is None
    rows, _ = run([cev("PreToolUse", agent_id="a1", agent_type="worker-sonnet", tool_name="Bash", tool_input={"command": "x"})])
    assert rows["a1"]["parent_id"] is None


def test_f17_provisional_match_normalises_missing_subagent_type() -> None:
    rows, pending = run([agent_pre("t1", "desc", stype=None), cev("SubagentStart", agent_id="a1", agent_type="general-purpose")])
    assert rows["a1"]["parent_id"] == "main:S" and rows["a1"]["role"] == "desc" and pending["t1"]["child"] == "a1"
    rows, _ = run([agent_pre("t1", "desc", stype="general-purpose"), cev("SubagentStart", agent_id="a1")])
    assert rows["a1"]["parent_id"] == "main:S"


def test_f18_failure_marks_provisional_child_failed_no_spawn_row() -> None:
    evs = [agent_pre("t1", "doomed"), cev("SubagentStart", agent_id="a1", agent_type="worker-sonnet"),
           cev("PostToolUseFailure", tool_name="Agent", tool_use_id="t1", error="x",
               tool_input={"description": "doomed", "prompt": "p", "subagent_type": "worker-sonnet"})]  # fmt: skip
    rows, pending = run(evs)
    assert rows["a1"]["status"] == "failed" and "spawn:t1" not in rows and pending == {}


def test_f18_post_with_different_agent_id_unlinks_wrong_provisional_child() -> None:
    evs = [agent_pre("t1", "one"), cev("SubagentStart", agent_id="wrong", agent_type="worker-sonnet")]
    rows, pending = run(evs)
    assert rows["wrong"]["parent_id"] == "main:S" and rows["wrong"]["role"] == "one"
    roster.apply(rows, agent_post("t1", "right", "one"), pending)
    assert rows["wrong"]["parent_id"] is None and rows["wrong"]["role"] == ""
    assert rows["right"]["parent_id"] == "main:S" and rows["right"]["role"] == "one"


def test_f19_flow_exec_unknown_status_is_failed_raw_kept() -> None:
    for raw in ("error", "timeout", "cancelled"):
        rows: dict[str, dict[str, Any]] = {}
        roster.apply(rows, flow_ev("exec", meta={"task_id": "1", "status": raw, "backend": "claude:haiku"}))
        r = rows["flow:flow_skill:task:1"]
        assert r["status"] == "failed" and raw in r["last_action"], raw
    rows = {}
    roster.apply(rows, flow_ev("exec", meta={"task_id": "1", "status": "done"}))
    assert rows["flow:flow_skill:task:1"]["status"] == "done"


# ---- stale agents ----------------------------------------------------------


def at(minute: int) -> str:
    return f"2026-12-21T10:{minute:02d}:00.000Z"


def test_killed_subagents_go_stale_when_their_session_ends_or_restarts() -> None:
    def spawned() -> tuple[dict[str, Any], dict[str, Any]]:
        return run([cev("UserPromptSubmit", ts=at(0)), cev("SubagentStart", agent_id="a1", ts=at(1)),
                    cev("PreToolUse", agent_id="a1", tool_name="Bash", ts=at(2))])  # fmt: skip

    for last in (cev("SessionEnd", ts=at(5)), cev("SessionStart", source="resume", ts=at(5))):
        rows, pending = spawned()
        assert "a1" in roster.apply(rows, last, pending)
        assert (rows["a1"]["status"], rows["a1"]["ended_at"]) == ("stale", at(2))
        roster.apply(rows, cev("SubagentStart", agent_id="a1", ts=at(9)), pending)  # the CLI resumes it under the same id
        assert (rows["a1"]["status"], rows["a1"]["ended_at"]) == ("running", None)
    rows, pending = spawned()
    roster.apply(rows, cev("SessionStart", source="compact", ts=at(5)), pending)  # same process goes on
    assert rows["a1"]["status"] == rows["main:S"]["status"] == "running"
    roster.apply(rows, cev("SessionEnd", uid=999, ts=at(6)), pending)
    assert rows["a1"]["status"] == "running"


def test_started_session_without_prompt_is_idle_and_finished_agent_can_be_resumed() -> None:
    rows, pending = run([cev("SessionStart", source="startup", ts=at(0))])
    assert rows["main:S"]["status"] == "idle"
    for e in (cev("SubagentStart", agent_id="a1", ts=at(1)), cev("SubagentStop", agent_id="a1", ts=at(2))):
        roster.apply(rows, e, pending)
    assert rows["a1"]["status"] == "done"
    roster.apply(rows, cev("SubagentStart", agent_id="a1", ts=at(4)), pending)
    assert rows["a1"]["status"] == "running"


def test_sweep_marks_only_silent_rows_and_the_next_event_revives_them() -> None:
    rows, pending = run([cev("UserPromptSubmit", ts=at(0)), agent_pre("t1", ts=at(0)), cev("SubagentStart", agent_id="a1", ts=at(0)),
                         agent_post("t1", "a1", ts=at(0)), cev("UserPromptSubmit", sid="Q", ts=at(0))])  # fmt: skip
    roster.apply(rows, cev("PostToolUse", agent_id="a1", tool_name="Bash", ts=at(29)), pending)
    rows["a1"]["status"] = "running"
    assert roster.sweep(rows, at(20)) == set()  # quiet for 20 minutes is still running
    assert roster.sweep(rows, at(45)) == {"main:Q"}  # main:S waits for its live child a1
    assert roster.sweep(rows, "2026-12-21T11:30:00.000Z") == {"main:S", "a1"}
    roster.apply(rows, cev("PostToolUse", agent_id="a1", tool_name="Bash", ts="2026-12-21T11:31:00.000Z"), pending)
    assert (rows["a1"]["status"], rows["a1"]["ended_at"]) == ("running", None)
