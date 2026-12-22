"""Static + node-executed tests for the roster page and ledger pipeline workflows (no live n8n)."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

N8N = Path(__file__).resolve().parents[2] / "deploy" / "observe" / "n8n"
FIXED_NOW = "2026-12-22T10:00:30.000Z"
HARNESS = """
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
Date.now = () => Date.parse(input.now);
const wrap = (rows) => rows.map((json) => ({ json }));
const $ = (name) => ({ all: () => wrap(input.upstream[name] || []) });
const $input = { all: () => wrap(input.items) };
const fn = new Function('$', '$input', input.code);
process.stdout.write(JSON.stringify(fn($, $input)));
"""
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def load(name: str) -> dict[str, Any]:
    wf = json.loads((N8N / name).read_text())
    assert isinstance(wf, dict)
    return wf


def code_of(wf: dict[str, Any], node: str) -> str:
    return str(next(n for n in wf["nodes"] if n["name"] == node)["parameters"]["jsCode"])


def run_js(code: str, items: list[dict[str, Any]], upstream: dict[str, list[dict[str, Any]]] | None = None) -> list[dict[str, Any]]:
    payload = json.dumps({"code": code, "items": items, "upstream": upstream or {}, "now": FIXED_NOW})
    out = subprocess.run(["node", "-e", HARNESS], input=payload, capture_output=True, text=True, check=True, timeout=30)
    res = json.loads(out.stdout)
    assert isinstance(res, list)
    return [r["json"] for r in res]


def conns(wf: dict[str, Any]) -> set[tuple[str, str]]:
    return {(src, link["node"]) for src, o in wf["connections"].items() for br in o["main"] for link in br}


# ---- roster page: static ----------------------------------------------------


def test_roster_page_shape() -> None:
    wf = load("agent_roster_page.workflow.json")
    nodes = {n["name"]: n for n in wf["nodes"]}
    hook = nodes["Webhook"]
    assert hook["parameters"]["httpMethod"] == "GET" and hook["parameters"]["path"] == "agents"
    assert hook["parameters"]["responseMode"] == "responseNode"
    assert nodes["Respond HTML"]["type"] == "n8n-nodes-base.respondToWebhook"
    headers = {h["name"]: h["value"] for h in nodes["Respond HTML"]["parameters"]["options"]["responseHeaders"]["entries"]}
    assert headers["Content-Type"].startswith("text/html")
    assert conns(wf) == {("Webhook", "Get agent_roster"), ("Get agent_roster", "Get agent_events"),
                         ("Get agent_events", "Render HTML"), ("Render HTML", "Respond HTML")}
    assert nodes["Get agent_roster"]["parameters"]["dataTableId"]["value"] == "__ROSTER_TABLE_ID__"
    assert nodes["Get agent_roster"]["parameters"]["returnAll"] is True  # ended agents are never dropped from the page
    ev = nodes["Get agent_events"]
    assert ev["parameters"]["dataTableId"]["value"] == "__EVENTS_TABLE_ID__"
    assert ev["parameters"]["limit"] == 50 and ev["parameters"]["orderByColumn"] == "ts" and ev.get("executeOnce") is True
    assert all(n.get("alwaysOutputData") for n in (nodes["Get agent_roster"], ev))  # an empty table must still render a page
    assert wf["settings"]["saveDataSuccessExecution"] == "none"  # refreshes every 3 s


def test_roster_page_uses_basic_auth_credential_and_no_inline_secret() -> None:
    wf = load("agent_roster_page.workflow.json")
    hook = next(n for n in wf["nodes"] if n["type"] == "n8n-nodes-base.webhook")
    # n8n's built-in Basic auth enforces this (a request without it gets 401); that cannot be exercised offline.
    assert hook["parameters"]["authentication"] == "basicAuth"
    assert hook["credentials"] == {"httpBasicAuth": {"id": "__PAGE_CRED_ID__", "name": "agent-roster-page"}}
    text = json.dumps(wf)
    assert "password" not in text.lower() and "__CRED_ID__" not in text and "agent-events-webhook" not in text
    assert text.count("credentials") == 1  # only the webhook references a credential


# ---- roster page: executed with node -----------------------------------------


def _row(i: str, parent: str | None, status: str = "running", **kw: Any) -> dict[str, Any]:
    return {"agent_id": i, "parent_id": parent, "role": f"job {i}", "agent_type": "worker-opus", "source_tool": "claude-code",
            "model_tier": "opus", "status": status, "started_at": "2026-12-22T09:00:00.000Z", "ended_at": None,
            "updated_at": "2026-12-22T10:00:00.000Z", "tool_calls": 3, "last_action": "Bash ls", "pool": "claude", **kw}


@needs_node
def test_page_tree_badges_and_refresh() -> None:
    code = code_of(load("agent_roster_page.workflow.json"), "Render HTML")
    roster = [
        _row("main:s1", None, "idle"),
        _row("sub1", "main:s1"),
        _row("sub2", "sub1", "done", ended_at="2026-12-22T09:05:30.000Z"),
        _row("flow:flowexec:plan:p1", None, "failed", source_tool=None, pool="flowexec", model_tier=None),
        _row("flow:flowexec:step:p1/a", "flow:flowexec:plan:p1", "queued", source_tool=None, pool="flowexec"),
        _row("orphan", "missing-parent"),
        _row("c1", "c2"),
        _row("c2", "c1"),  # cycle: must still render, once each
    ]
    events = [{"event_id": f"e{i}", "ts": f"2026-12-22T10:00:{i:02d}.000Z", "event": "PreToolUse", "tool_name": "Bash", "pool": "claude"} for i in range(60)]
    html = run_js(code, events, {"Get agent_roster": roster})[0]["html"]
    assert '<meta http-equiv="refresh" content="3">' in html
    assert "<script" not in html and "http://" not in html.replace("http-equiv", "") and "https://" not in html
    for cls in ("b-run", "b-idl", "b-ok", "b-bad", "b-que"):
        assert f'class="b {cls}"' in html
    for name in ("job main:s1", "job sub1", "job sub2", "job orphan", "job c1", "job c2", "job flow:flowexec:step:p1/a"):
        assert html.count(f"<b>{name}</b>") == 1
    # nesting: a child is indented deeper than its parent
    pad = {m.group(2): int(m.group(1)) for m in re.finditer(r'padding-left:(\d+)px">(?:\u2514 )?<b>([^<]+)</b>', html)}
    assert pad["job main:s1"] < pad["job sub1"] < pad["job sub2"]
    assert pad["job flow:flowexec:plan:p1"] < pad["job flow:flowexec:step:p1/a"]
    assert "took 5m 30s" in html and "seen 30s ago" in html  # duration for finished rows, last-seen otherwise
    assert html.count("<td>PreToolUse</td>") == 50  # last 50 events only
    assert html.index("2026-12-22 10:00:59") < html.index("2026-12-22 10:00:10")  # newest first
    assert "<td>flowexec</td>" in html and "<td>claude-code</td>" in html  # tool column: source_tool, else pool


@needs_node
def test_page_escapes_untrusted_values_and_masks_secrets() -> None:
    code = code_of(load("agent_roster_page.workflow.json"), "Render HTML")
    evil = '<img src=x onerror=alert(1)>"\'&'
    roster = [_row("a", None, "<b>pwn</b>", role=evil, agent_type=evil, source_tool=evil, model_tier=evil, last_action=evil)]
    events = [{"event_id": "e1", "ts": "2026-12-22T10:00:00.000Z", "event": evil, "tool_name": evil, "model": evil, "agent_id": evil,
               "input": "curl -H 'Authorization: Bearer abcdef123456' " + evil, "output": "key sk-abcdefgh12345678"}]
    html = run_js(code, events, {"Get agent_roster": roster})[0]["html"]
    assert "<img" not in html and "<b>pwn</b>" not in html and "onerror=alert(1)>" not in html
    assert "&lt;img src=x onerror=alert(1)&gt;&quot;&#39;&amp;" in html
    assert "abcdef123456" not in html and "sk-abcdefgh12345678" not in html and "[REDACTED]" in html
    assert 'class="b b-unk"' in html  # an unknown status never becomes a CSS class from data


@needs_node
def test_page_renders_with_empty_tables() -> None:
    code = code_of(load("agent_roster_page.workflow.json"), "Render HTML")
    html = run_js(code, [{}], {"Get agent_roster": [{}]})[0]["html"]  # alwaysOutputData emits one empty item
    assert "No agents yet." in html and "No events yet." in html and 'content="3"' in html


# ---- pipeline ---------------------------------------------------------------

STAGE_OUTPUTS = ["Plan submitted", "Grant", "Step started", "Step done", "Step failed", "Pushed", "Plan closed"]


def test_pipeline_canvas_and_routing() -> None:
    wf = load("agent_ledger_pipeline.workflow.json")
    nodes = {n["name"]: n for n in wf["nodes"]}
    assert nodes["Ledger event in"]["type"] == "n8n-nodes-base.executeWorkflowTrigger"
    sw = nodes["Route by stage"]
    assert sw["type"] == "n8n-nodes-base.switch"
    assert [r["outputKey"] for r in sw["parameters"]["rules"]["values"]] == STAGE_OUTPUTS
    stages = [r["conditions"]["conditions"][0]["rightValue"] for r in sw["parameters"]["rules"]["values"]]
    assert stages == ["plan_submitted", "grant", "step_started", "step_done", "step_failed", "pushed", "plan_closed"]
    outs = wf["connections"]["Route by stage"]["main"]
    assert len(outs) == 8  # 7 stages + unmatched fallback, each wired to its own node
    targets = [o[0]["node"] for o in outs]
    assert len(set(targets)) == 8 and all(t in nodes for t in targets)
    assert [t.split(". ", 1)[1] for t in targets[:7]] == STAGE_OUTPUTS
    assert wf["settings"]["saveDataSuccessExecution"] == "all"


@needs_node
@pytest.mark.parametrize(
    ("event", "meta", "output", "stage"),
    [
        ("plan", {"plan": "p1", "status": "submitted", "goal": "g", "step_count": 2}, None, "plan_submitted"),
        ("plan", {"plan": "p1", "status": "granted", "step_count": 2}, None, "grant"),
        ("plan", {"plan": "p1", "status": "running", "ledger_type": "decision"}, "granted by uid 1001 until x", "grant"),
        ("plan_step", {"plan": "p1", "step": "a", "status": "running", "ledger_type": "job_start"}, "start", "step_started"),
        ("plan_step", {"plan": "p1", "step": "a", "status": "running", "ledger_type": "handover"}, "context cut", "step_started"),
        ("plan_step", {"plan": "p1", "step": "a", "status": "done"}, "exit 0", "step_done"),
        ("plan_step", {"plan": "p1", "step": "a", "status": "done"}, "pushed plan/p1/a", "pushed"),
        ("plan_step", {"plan": "p1", "step": "a", "status": "failed", "reason": "FAILED_WORKER"}, "FAILED_WORKER: x", "step_failed"),
        ("plan", {"plan": "p1", "status": "done", "ledger_type": "close"}, "a=DONE", "plan_closed"),
        ("plan", {"plan": "p1", "status": "failed", "ledger_type": "close"}, "a=FAILED_WORKER", "plan_closed"),
        ("plan_step", {"plan": "p1", "step": "a", "status": "quota_wait"}, "wait 5s", "unmatched"),
        ("plan_step", {"plan": "p1", "step": "b", "status": "skipped", "reason": "NOT_RUN"}, None, "unmatched"),
        ("plan", {"plan": "p1", "ledger_type": "checkpoint"}, None, "unmatched"),
        ("PreToolUse", {}, None, "unmatched"),
    ],
)
def test_classifier_stages(event: str, meta: dict[str, Any], output: str | None, stage: str) -> None:
    code = code_of(load("agent_ledger_pipeline.workflow.json"), "Classify ledger event")
    item = {"event_id": "e1", "pool": "flowexec", "event": event, "meta": json.dumps(meta), "output": output}  # ingest stringifies meta
    out = run_js(code, [item])
    assert out[0]["stage"] == stage and out[0]["event_id"] == "e1" and out[0]["plan"] == meta.get("plan")


@needs_node
def test_classifier_survives_garbage_meta() -> None:
    code = code_of(load("agent_ledger_pipeline.workflow.json"), "Classify ledger event")
    items = [{"event": "plan", "meta": "{not json"}, {"event": "plan_step", "meta": None}, {}, {"event": "plan", "meta": "[1]"}]
    assert [o["stage"] for o in run_js(code, items)] == ["unmatched"] * 4


# ---- ingest feed -------------------------------------------------------------


def test_ingest_saves_success_and_feeds_pipeline_failsafe() -> None:
    wf = load("agent_events.workflow.json")
    assert wf["settings"]["saveDataSuccessExecution"] == "all" and wf["settings"]["saveDataErrorExecution"] == "all"
    nodes = {n["name"]: n for n in wf["nodes"]}
    feed = nodes["Feed pipeline"]
    assert feed["type"] == "n8n-nodes-base.executeWorkflow" and feed["onError"] == "continueRegularOutput"
    assert feed["parameters"]["options"]["waitForSubWorkflow"] is False  # ingest never waits on the pipeline
    assert feed["parameters"]["workflowId"]["value"] == "__PIPELINE_WF_ID__"
    assert nodes["Is ledger event"]["onError"] == "continueRegularOutput"
    assert "'flowexec'" in nodes["Is ledger event"]["parameters"]["conditions"]["conditions"][0]["leftValue"]
    c = conns(wf)
    assert ("Is event", "Upsert agent_events") in c and ("Is event", "Is ledger event") in c and ("Is ledger event", "Feed pipeline") in c
    assert not any(src == "Feed pipeline" for src, _ in c)  # nothing downstream: the feed cannot reach the webhook response
    hook = nodes["Webhook"]  # unchanged contract
    assert hook["parameters"]["path"] == "agent-events" and hook["credentials"]["httpHeaderAuth"]["id"] == "__CRED_ID__"
