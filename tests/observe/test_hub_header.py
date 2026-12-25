"""The top line of the hub: its order, what it says without data, and what a narrow window keeps."""

from __future__ import annotations

from pathlib import Path

from test_hub_sizes import crowd, drawn, job, make, own_config  # noqa: F401  (own_config is a fixture)

from agent_system.observe import _whub

ORDER = ("⚡ AGENT HUB", "📁 proj (main)", "CoS ", "➔ Lead ", "➔ Build ", "➔ QA ", "need", "Tasks 3/7", "$0.84", "9:07:")


def test_the_parts_of_the_top_line_are_in_order(tmp_path: Path) -> None:
    a = make(tmp_path, [job(1, "running", progress=(3, 7))])
    a.hub.scan.repo, a.hub.scan.branch = "proj", "main"
    a.cost = lambda: 0.84  # type: ignore[method-assign]
    a.v.sel = "main:1"
    line = drawn(a, 45, 200).split("\n")[0]
    at = [line.find(x) for x in ORDER]
    assert -1 not in at and at == sorted(at), line


def test_what_is_not_known_is_a_dash(tmp_path: Path) -> None:
    line = drawn(make(tmp_path, []), 45, 200).split("\n")[0].rstrip()
    assert "📁 — (—)" in line and "Tasks —" in line and "$—" in line and line.endswith("│  —")


def test_a_narrow_window_keeps_the_team_and_who_needs_you(tmp_path: Path) -> None:
    a = make(tmp_path, crowd())
    a.hub.scan.repo, a.hub.scan.branch = "a-long-repository-name", "feat/a-long-branch-name"
    line = drawn(a, 24, 60).split("\n")[0]  # `drawn` fails on an overlap
    assert all(x in line for x in ("AGENT HUB", "CoS", "Lead", "Build", "QA", "1 NEED YOU")) and "📁" not in line


def test_the_readme_names_the_sign_for_done_that_is_drawn() -> None:
    assert f"`{_whub.SIGNS['done'][0]}` done" in (Path(__file__).parents[2] / "README.md").read_text(encoding="utf-8")
