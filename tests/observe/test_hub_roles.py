"""Strict role classification: other names of a role, a locked role, sub-agents."""

from __future__ import annotations

from typing import Any

import pytest

from agent_system.observe import _wintop, _wrole


@pytest.mark.parametrize(
    "name,kind,heading",
    [
        ("Engineering Lead", "engineering-lead", "Engineering Lead"),
        ("Eng Lead", "engineering-lead", "Engineering Lead"),
        ("Chief of Staff", "chief-of-staff", "Chief of Staff"),
        ("QA Reviewer", "reviewer", "Independent Reviewer"),
        ("QA Review", "reviewer", "Independent Reviewer"),
        ("Dr. Eggbot", "eggbot", "Dr. Eggbot"),
        ("Researcher", "researcher", "Researcher"),
        ("Builder", "builder", "Engineer / Builder"),
    ],
)
def test_other_names_of_a_role(name: str, kind: str, heading: str) -> None:
    for written in (name, name.upper()):
        assert _wrole.role(written, "") == kind
        assert _wrole.group(written) == heading


@pytest.mark.parametrize(
    "desc,heading",
    [
        ("validate the schema", "Independent Reviewer"),
        ("scope the work", "Engineering Lead"),
        ("analyse the logs", "Researcher"),
        ("remove the old flag", "Engineer / Builder"),
    ],
)
def test_verbs_of_the_description_come_before_the_tools(desc: str, heading: str) -> None:
    assert _wrole.group(_wrole.role("worker", desc, [("Agent", "x")])) == heading


@pytest.mark.parametrize(
    "tool,detail,want",
    [("Read", "a.py", "searcher"), ("Edit", "a.py", "coder"), ("Bash", "pytest -q", "tester")],
)
def test_a_role_guessed_from_tools_is_locked(tool: str, detail: str, want: str) -> None:
    m = _wintop.Model([], {}, "")
    assert m._role("k", "worker", "", []) == "helper"
    tools = [(tool, detail)]
    assert m._role("k", "worker", "", tools) == want
    assert m._role("k", "worker", "", [*tools, ("Agent", "x"), ("Write", "b.py"), ("Bash", "pytest")]) == want


@pytest.mark.parametrize("kind", ["general-purpose", "data-wrangler"])
def test_a_sub_agent_that_no_role_fits_is_a_builder(kind: str) -> None:
    def heading(key: str, status: str) -> str:
        row: dict[str, Any] = dict.fromkeys(("agent_id", "session_id", "role", "started_at", "updated_at", "ended_at"), "")
        row |= {"agent_id": key, "agent_type": kind, "status": status, "model_tier": "unknown", "tool_calls": 0}
        return str(_wintop.Model([], {}, "")._build_node(key, row, False).job.group)

    assert heading("sub:a", "running") == "Engineer / Builder"
    assert heading("sub:a", "done") == "Engineer / Builder"
    assert heading("main:a", "running") == "other"
    assert _wrole.group("helper") == "other"
