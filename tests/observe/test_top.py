"""agent-top: tree building, state, redaction and a --once smoke run on the nested fixture."""

from __future__ import annotations

import copy
import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from agent_system.observe import hook, top

FIXTURE = Path(__file__).parent / "fixtures" / "nested_capture.jsonl"
T0 = dt.datetime(2026, 12, 21, 10, 0, 0, tzinfo=dt.UTC)
CANARY = "CANARYxSECRETx42"


def spool(tmp_path: Path, mutate: Any = None, start: dt.datetime = T0) -> Path:
    payloads = [json.loads(line) for line in FIXTURE.read_text(encoding="utf-8").splitlines()]
    if mutate:
        payloads = [mutate(copy.deepcopy(p)) for p in payloads]
    d = tmp_path / "spool"
    d.mkdir()
    lines = [hook.encode(hook.build_event(p, start + dt.timedelta(seconds=i))) for i, p in enumerate(payloads)]
    (d / "events-20261221.jsonl").write_bytes(b"".join(lines))
    return d


def model(d: Path) -> top.Model:
    m = top.Model([str(d)], {}, "")
    m.poll(max_batches=10**6)
    return m


def text(m: top.Model, v: top.View | None = None, h: int = 40, w: int = 160) -> str:
    return top.plain(top.frame(m, h, w, v, now=T0 + dt.timedelta(minutes=5)), h, w)


def test_tree_follows_child_agent_id_spawns(tmp_path: Path) -> None:
    tree = model(spool(tmp_path)).agents()
    depths = [(d, r["agent_type"]) for d, r in tree]
    assert depths[0] == (0, "main")
    assert [d for d, _ in depths] == [0, 1, 2]  # session -> worker-haiku -> nested worker-haiku
    assert [r["parent_id"] for _, r in tree[1:]] == [r["agent_id"] for _, r in tree[:-1]]


def test_states_and_counts(tmp_path: Path) -> None:
    m = model(spool(tmp_path))
    states = [top.STATE[r["status"]] for _, r in m.agents()]
    assert states[1:] == ["DONE", "DONE"]
    assert sum(m.counts().values()) == 3
    assert m.agents(only_run=True) == [(d, r) for d, r in m.agents() if r["status"] == "running"]


def _plant(p: dict[str, Any]) -> dict[str, Any]:
    if "prompt" in p:
        p["prompt"] = f"{CANARY} {p['prompt']}"
    if isinstance(p.get("tool_input"), dict):
        p["tool_input"]["prompt"] = f"{CANARY} prompt"
        p["tool_input"]["command"] = f"echo {CANARY}"
    if "tool_response" in p:
        p["tool_response"] = {"content": f"{CANARY} output"}
    return p


def test_redaction_prompt_input_output_never_render(tmp_path: Path) -> None:
    m = model(spool(tmp_path, _plant))
    assert any(CANARY in str(r.get("role")) + str(r.get("last_action")) for r in m.rows.values())  # the canary did reach the model
    screens = [text(m, top.View(sel=j.id, chat=chat)) for j in m.jobs() for chat in (False, True)]
    for s in screens:
        assert CANARY not in s
    assert "Nested worker-haiku echo test" in "".join(screens)  # meta.description is allowed
    assert "only its metadata is shown" in screens[1]


def test_frame_layout_at_every_size(tmp_path: Path) -> None:
    m = model(spool(tmp_path))
    for w, h in ((80, 24), (100, 50), (120, 50), (160, 60), (60, 14)):
        for chat in (False, True):
            rows = text(m, top.View(chat=chat), h, w).splitlines()
            assert len(rows) == h and max(map(len, rows)) <= w
            out = "\n".join(rows)
            assert all(s in out for s in ("queue/inbox.log", "$ jobs -l", "/03", "[02] chat" if chat else "[01] shell", "❯"))
            assert "0:shell" in rows[-1] and "DONE 3" in rows[-1] or w < 90
    assert "too small" in text(m, None, 10, 40)
    assert "haiku@" in text(m) and "$ Bash" in text(m) and "+ done" in text(m)


def test_animation_only_while_something_runs() -> None:
    assert top.strip(10, 1, True) != top.strip(10, 2, True)
    assert top.strip(10, 1, False) == top.strip(10, 2, False)
    m = top.Model([], {}, "")
    m.poll()
    a, b = (text(m, top.View(tick=t)) for t in (0, 10))
    assert a == b and "idle$" in a  # same blink phase: nothing else moves
    assert a != text(m, top.View(tick=5))  # the cursor blinks


def test_typing_effect_scroll_and_new_lines_hint() -> None:
    m = top.Model([], {}, "")
    m.stream.extend(top.Entry("2026-12-21T10:00:00.000Z", "k", [(f"line-{i:03d}", "")]) for i in range(100))
    assert "line-099" in text(m) and "line-09█" in text(m, top.View(hide=1)) and "line-099" not in text(m, top.View(hide=8))
    v = top.View(scroll=20)
    before = text(m, v)
    assert "line-079" in before and "line-080" not in before
    m.stream.append(top.Entry("2026-12-21T10:00:01.000Z", "k", [("newest", "")]))
    after = text(m, v)
    assert "line-079" in after and "newest" not in after and "1 new lines below" in after
    v.scroll = 10**9
    assert "line-000" in text(m, v)


def test_event_text_is_sanitised(tmp_path: Path) -> None:
    def evil(p: dict[str, Any]) -> dict[str, Any]:
        for k in ("tool_name", "agent_type", "cwd"):
            if isinstance(p.get(k), str) and p[k] != "Agent":
                p[k] = f"\x1b]0;pwn\x07\x1b[31m{p[k]}\r\n\u202eevil\u200b\x9b2J"
        return p

    m = model(spool(tmp_path, evil))
    for chat in (False, True):
        for _, _, t, _ in top.frame(m, 40, 160, top.View(chat=chat)):
            assert t.isprintable(), repr(t)
        assert "pwn" not in text(m, top.View(chat=chat))


def test_plan_progress_never_invents_a_total() -> None:
    m = top.Model([], {}, "")

    def ev(name: str, **meta: Any) -> dict[str, Any]:
        return {"ts": "2026-12-21T10:00:00.000Z", "pool": "flowexec", "event": name, "meta": {"plan": "p", **meta}}

    m.ingest(ev("plan", status="running"))
    m.ingest(ev("plan_step", step="a", status="done"))
    plan = "flow:flowexec:plan:p"
    assert m.progress(plan) == (1, None) and "1 steps done" in text(m)
    m.ingest(ev("plan", status="running", step_count=4))
    assert m.progress(plan) == (1, 4) and "1/4" in text(m)


def test_once_smoke(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COLUMNS", "120")
    monkeypatch.setenv("LINES", "30")
    assert (
        top.main(
            ["--once", "--spool", str(spool(tmp_path, _plant, dt.datetime.now(dt.UTC))), "--flow-log", "x=/nonexistent", "--bridge", ""]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "of 3 running" in out and "queue/inbox.log" in out and "x:unavailable" in out
    assert "\x1b" not in out and CANARY not in out
    assert len(out.splitlines()) <= 30


def test_sessions_that_are_over_are_counted_and_read_when_asked_for(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    d = spool(tmp_path)
    old = (d / "events-20261221.jsonl").read_bytes()
    now = dt.datetime.now(dt.UTC)
    text_ = {"input": "x", "output": "y" * 50}
    lines = [
        {"event": "PostToolUse", "tool_name": "Bash", "session_id": "later", "ts": T0, **text_},
        {"event": "UserPromptSubmit", "session_id": "idle", "ts": T0, "input": "hi"},
        {"event": "PreToolUse", "tool_name": "Bash", "session_id": "later", "ts": now, "input": "{}"},
    ]
    more = [json.dumps({**x, "event_id": str(i), "ts": x["ts"].isoformat()}).encode() + b"\n" for i, x in enumerate(lines)]
    (d / "events-20261222.jsonl").write_bytes(b"".join(more))
    monkeypatch.setattr("agent_system.observe._wtrans.alive", lambda: {"idle": {"bg": True}})
    m = top.Model([str(d)], {}, "")
    m.live_only = True
    got: list[tuple[str, str, Any]] = []
    ingest = m.ingest
    monkeypatch.setattr(m, "ingest", lambda ev: (got.append((ev["session_id"], ev["event"], ev["output"])), ingest(ev)))
    while not m.poll():
        pass
    # one by the registry, one by its newest event: that one from its first line on, without the text nobody is shown
    assert sorted(got) == [("idle", "UserPromptSubmit", None), ("later", "PostToolUse", None), ("later", "PreToolUse", None)]
    assert got.index(("later", "PostToolUse", None)) < got.index(("later", "PreToolUse", None))
    assert set(m.rows) == {"main:idle", "main:later"} and m.older() == 3
    with (d / "events-20261222.jsonl").open("ab") as f:
        f.write(old)  # an old line of a session that is still held changes nothing
    m.poll()
    assert len(m.rows) == 2 and m.older() == 3
    m.live_only = False
    while not m.poll():
        pass
    assert len(m.rows) == 5 and not m.older() and not m.held
    assert {i: r["status"] for i, r in m.rows.items()}.items() >= {i: r["status"] for i, r in model(d).rows.items()}.items()
