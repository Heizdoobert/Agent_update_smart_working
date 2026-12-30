"""The cards of the Kanban view: framed, amber where the user is needed, and [Y] only where a merge can really be asked."""

from __future__ import annotations

from typing import Any

import pytest
from test_hub_gate import PASTE, SHA, app, check, press, pull, screen, show  # noqa: F401  (app is a fixture)
from test_hub_keys import armed_screen, monkeypatch_merge, yes
from test_hub_sizes import crowd, drawn, make, own_config  # noqa: F401  (own_config is a fixture)

from agent_system.observe import _whub, _wintop
from agent_system.observe._winlive import Ask


def test_the_four_lanes_and_what_needs_the_user(tmp_path: Any) -> None:
    jobs = crowd()
    assert [name for name, _ in _whub.LANES] == ["WAITING", "RUNNING", "NEEDS YOU", "DONE"]
    assert [j.id for j in _whub.lanes(jobs)[2]] == ["main:3"]  # before all else it is
    assert not any(j.needs_you for k in (0, 1, 3) for j in _whub.lanes(jobs)[k])
    a = make(tmp_path, jobs)
    a.hub.kanban, a.v.sel = True, "main:3"
    out = drawn(a, 45, 160)
    for label in ("COS", "BUILDER", "QA REVIEW", "RESEARCH", "[Enter] Chat"):
        assert label in out, label
    assert "[Y]" not in out and "PIP" not in out.split("NEEDS YOU")[1]
    ops = a.draw(45, 160)
    gold = [(y, x, text) for y, x, text, style in ops if style == "gold" and text.startswith("╭")]
    assert len(gold) == 1
    y, x, top = gold[0]
    fill = [text for _, col, text, style in ops if style == "base_row" and col == x + 1]
    assert fill and {len(text) for text in fill} == {len(top) - 2}
    a.ascii = True
    ops = a.draw(45, 160)
    assert any(text.startswith("+-") for _, _, text, _ in ops) and not any(set("╭╮╰╯│─") & set(text) for _, _, text, _ in ops)


def test_the_colours_of_states_on_the_screen(tmp_path: Any) -> None:
    jobs = crowd()
    a = make(tmp_path, jobs)

    def styles(text: str) -> set[str]:
        return {style for _, _, said, style in a.draw(45, 160) if text in said}

    assert styles("1 NEED YOU") == {"gold_chip"}
    a.hub.view(3)
    assert styles("DONE") == {"comment_chip"}  # one job there failed
    jobs[:] = [j for j in jobs if j.state != "failed"]
    assert styles("DONE") == {"green_chip"}
    sup = a.supervisor()
    assert sup
    sup.state, a.hub.area = "failed", "supervisor"
    ops = a.draw(45, 160)
    assert "red_chip" in {style for _, _, said, style in ops if said.strip() == "failed"}


@pytest.mark.parametrize(("h", "w"), [(14, 60), (16, 60), (19, 89), (24, 80), (30, 100), (45, 160), (60, 200)])
def test_every_size(tmp_path: Any, h: int, w: int) -> None:
    jobs = crowd()
    a = make(tmp_path, jobs)
    a.hub.kanban = True
    for j in (j for column in _whub.lanes(jobs) for j in column):
        a.v.sel = j.id
        out = drawn(a, h, w)
        assert j.id == "main:2" or f"task {j.id[5:]}" in out, (j.id, out)


@pytest.fixture
def card(app: _wintop.App, monkeypatch: pytest.MonkeyPatch) -> _wintop.App:  # noqa: F811
    """The Kanban view on a card that needs the user, whose pull request is ready."""
    app.m.roots[0].state = "done"
    own = app.m.jobs

    def jobs(only_run: bool = False) -> list[Any]:
        got = list(own())
        for j in got:
            j.needs_you = "your call"
        return got

    monkeypatch.setattr(app.m, "jobs", jobs)
    app.hub.view(3)
    screen(app)
    show(app, pull())
    screen(app)
    assert app.hub.kanban and app.hub.gate
    return app


def test_y_on_a_card_takes_both_answers(card: _wintop.App, monkeypatch: pytest.MonkeyPatch) -> None:
    merged = monkeypatch_merge(card, monkeypatch)
    assert "[Y]" not in screen(card) and "[Esc] Actions" in screen(card)
    assert "[Y] Merge" in armed_screen(card)
    press(card, "Y")
    assert card.confirm and card.confirm.row == 0 and not card.v.buf
    yes(card, monkeypatch)
    assert card.confirm and card.confirm.row == 0 and not merged
    yes(card, monkeypatch)
    assert [(p.number, p.sha) for p in merged] == [(12, SHA)]


def test_enter_opens_the_chat(card: _wintop.App) -> None:
    press(card, "\r")
    assert card.v.chat and not card.hub.kanban and card.confirm is None


def test_y_is_text_after_text_and_in_a_paste(card: _wintop.App) -> None:
    press(card, "a", "y")
    assert card.v.buf == "ay" and card.confirm is None and "[Y] Merge" not in screen(card)
    for keys in ([*PASTE[0], "y", *PASTE[1]], ["y", "z"]):
        card.v.buf, card.v.pos = "", 0
        card.feed(keys)
        assert card.v.buf.startswith("y") and card.confirm is None, keys


def test_y_answers_no_request(card: _wintop.App) -> None:
    root, said = card.m.roots[0], list[Any]()
    root.ask(Ask(root, "Bash", "ls", "", lambda *got: said.append(got)))
    screen(card)
    press(card, "y")
    assert not said and root.asks and card.confirm is None and "[Y] Merge" not in screen(card)


def test_no_merge_without_a_ready_pull_request(card: _wintop.App) -> None:
    for held, why in (pull(check("a", "FAILURE")), "checks: 1 failed"), (None, "no pull request"):
        show(card, held)
        assert "[Y]" not in armed_screen(card)
        press(card, "y")
        assert card.confirm is None and why in card.v.msg and not card.v.buf


def test_a_card_that_does_not_need_the_user_has_no_y(card: _wintop.App, monkeypatch: pytest.MonkeyPatch) -> None:
    jobs = card.m.jobs

    def calm(only_run: bool = False) -> list[Any]:
        got = jobs()
        for j in got:
            j.needs_you = ""
        return got

    monkeypatch.setattr(card.m, "jobs", calm)
    screen(card)
    assert "[Y]" not in screen(card)
    press(card, "y")
    assert card.v.buf == "y" and card.confirm is None
