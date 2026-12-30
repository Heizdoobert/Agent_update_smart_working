"""The skills that ship in `skill_hub/`: their size, their routing metadata, and that each role can get one by name."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agent_system.observe import _wegg, _wtail, _wteamrun

NAMES = """airtest-case airtest-triage apk-reverse code-mutation deep-recon flow-engine frontend-ui git-flow ops-guard
pushback-protocol rag-graph-ops release-hotfix review-gate root-cause task-split tracking-check""".split()


def test_the_hub_has_these_skills_and_no_other() -> None:
    assert _wtail.skills(_wtail.HUB) == NAMES  # SOURCE_MAP.md and README.md are not offered


@pytest.mark.parametrize("name", NAMES)
def test_a_skill_loads_under_the_caps_with_its_metadata(name: str) -> None:
    text = (_wtail.HUB / f"{name}.md").read_text(encoding="utf-8")
    assert len(text.splitlines()) < 45 and len(text) <= 4000
    assert _wtail.assemble("x", read=[], gave={}, left=[], skill=name).count(text) == 1
    cells = text.split("\n")[0].removeprefix("# ").split(" | ")
    assert cells[0] == name and len(cells) == 4 and all(cells)
    assert _wtail.labels(_wtail.HUB)[NAMES.index(name)] == " | ".join(cells)


def test_a_default_skill_is_for_its_role() -> None:
    for role, name in _wegg.DEFAULT_SKILLS.items():
        assert role in (_wtail.HUB / f"{name}.md").read_text(encoding="utf-8").split("\n")[0].split(" | ")[1]


def test_a_file_without_metadata_or_unreadable_is_offered_by_name(tmp_path: Path) -> None:
    (tmp_path / "bad.md").write_bytes(b"\xff")
    (tmp_path / "plain.md").write_text("Do it.\n", encoding="utf-8")
    assert _wtail.labels(tmp_path) == ["bad", "plain"]


@pytest.mark.parametrize(
    ("role", "name"),
    [("builder", "airtest-case"), ("researcher", "apk-reverse"), ("reviewer", "review-gate"),
     ("engineering-lead", "task-split"), ("worker-haiku", "ops-guard")],
)  # fmt: skip
def test_eggbot_is_shown_the_metadata_and_his_pick_is_injected(monkeypatch: Any, tmp_path: Path, role: str, name: str) -> None:
    asked: list[str] = []

    def run(kind: str, r: dict[str, Any], brief: str, job: Any, beat: Any) -> tuple[str, bool]:
        asked.append(brief)
        return f"SKILL: {name}\n- NOTE", True

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setattr(_wteamrun, "run", run)
    text, ok = _wegg.prepare(role, "BRIEF", _wteamrun.Job(), cwd=str(tmp_path))
    assert ok and f"\nskill: {name}\n" in text and text.count("\nskill: ") == 1
    assert all(label in asked[0] for label in _wtail.labels(_wtail.HUB)) and f"Work folder: {tmp_path}" in asked[0]
