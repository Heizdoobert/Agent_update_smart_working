"""Playbooks: the tables fit together, and the arguments for claude say what the tables say."""

from __future__ import annotations

import json
import subprocess

import pytest

from agent_system.observe import _wplaybook as wp


@pytest.mark.parametrize("name", wp.PLAYBOOKS)
def test_steps_are_unique_and_have_a_known_role(name: str) -> None:
    book = wp.PLAYBOOKS[name]
    names = [s.name for s in book.steps]
    assert names and len(set(names)) == len(names)
    assert {s.role for s in book.steps} <= wp.ROLES.keys()
    assert all(wp.step(name, [f"[{n}] x"]) == (i, n) for i, n in enumerate(names))


def test_models_follow_the_routing_rule() -> None:
    models = {name: role.model for name, role in wp.ROLES.items()}
    assert models == {
        "searcher": "haiku",
        "docs": "haiku",
        "coder": "sonnet",
        "tester": "sonnet",
        "planner": "opus",
        "debugger": "opus",
        "reviewer": "opus",
    }


def test_read_only_roles_cannot_edit_and_no_role_starts_agents() -> None:
    editors = {name for name, role in wp.ROLES.items() if {"Edit", "Write", "NotebookEdit"} & set(role.tools)}
    assert editors == {"coder", "tester", "docs"}
    assert not any({"Agent", "Task"} & set(role.tools) for role in wp.ROLES.values())


def test_agents_json_has_only_the_four_fields() -> None:
    agents = json.loads(wp.agents_json())
    assert agents.keys() == wp.ROLES.keys()
    assert all(a.keys() == {"description", "prompt", "tools", "model"} for a in agents.values())


def test_no_playbook_adds_nothing() -> None:
    assert wp.launch_args("") == []


def test_sub_agents_run_in_the_background() -> None:
    assert all("run_in_background to true" in wp.brief(name) for name in wp.PLAYBOOKS)


def test_a_pushback_stops_the_playbook() -> None:
    rule = "On PUSHBACK_ALERT start no further step: check its evidence, then correct the brief or refute it with evidence"
    for name in wp.PLAYBOOKS:
        assert rule in wp.brief(name) and "if you still disagree, ask the user" in wp.brief(name)
    assert "no pushback is open" in wp.GO_ON


@pytest.mark.parametrize("name", wp.PLAYBOOKS)
def test_launch_args(name: str) -> None:
    flag, agents, flag2, text = args = wp.launch_args(name)
    assert (flag, agents, flag2) == ("--agents", wp.agents_json(), "--append-system-prompt")
    at = [text.index(f"{i}. [{s.name}] {s.role} ") for i, s in enumerate(wp.PLAYBOOKS[name].steps, 1)]
    assert at == sorted(at)
    assert text.isascii()
    assert len(subprocess.list2cmdline(args)) < 16_000  # Windows takes 32767 characters for the whole command
    assert "permission" not in " ".join(args).lower() and "bypass" not in " ".join(args).lower()


@pytest.mark.parametrize(
    ("seen", "want"),
    [
        ([], None),
        (["list files", "[nonsense] x", "say [fix]"], None),
        (["[reproduce] crash"], (0, "reproduce")),
        (["[reproduce] a", "[cause] b", "no prefix"], (1, "cause")),
        (["[fix] a", "[verify] still fails", "[Fix] again"], (2, "fix")),
        ([" [ verify ]x"], (3, "verify")),
    ],
)
def test_step_is_that_of_the_newest_known_prefix(seen: list[str], want: tuple[int, str] | None) -> None:
    assert wp.step("bug-fix", seen) == want


def test_step_without_a_known_playbook() -> None:
    assert wp.step("", ["[fix] a"]) is None
    assert wp.step("gone", ["[fix] a"]) is None
