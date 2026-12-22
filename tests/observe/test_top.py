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


def spool(tmp_path: Path, mutate: Any = None) -> Path:
    payloads = [json.loads(line) for line in FIXTURE.read_text().splitlines()]
    if mutate:
        payloads = [mutate(copy.deepcopy(p)) for p in payloads]
    d = tmp_path / "spool"
    d.mkdir()
    lines = [hook.encode(hook.build_event(p, T0 + dt.timedelta(seconds=i))) for i, p in enumerate(payloads)]
    (d / "events-20261221.jsonl").write_bytes(b"".join(lines))
    return d


def model(d: Path) -> top.Model:
    m = top.Model([str(d)], {}, "")
    m.poll(max_batches=10**6)
    return m


def render(m: top.Model) -> str:
    return top.plain(top.frame(m, 40, 160, now=T0 + dt.timedelta(minutes=5)), 40, 160)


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
    screens = [top.plain(top.frame(m, 40, 160, sel=i, focus="log"), 40, 160) for i in range(len(m.agents()))]
    for s in screens:
        assert CANARY not in s
    assert "Nested worker-haiku echo test" in screens[0]  # meta.description is allowed


def test_once_smoke(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COLUMNS", "120")
    monkeypatch.setenv("LINES", "30")
    assert top.main(["--once", "--spool", str(spool(tmp_path, _plant)), "--flow-log", "x=/nonexistent", "--bridge", ""]) == 0
    out = capsys.readouterr().out
    assert "AGENTS (3)" in out and "TASK QUEUE" in out and "x:unavailable" in out
    assert "\x1b" not in out and CANARY not in out
    assert len(out.splitlines()) <= 30
