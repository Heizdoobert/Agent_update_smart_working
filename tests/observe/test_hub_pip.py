"""[N], Dr. Eggbot's PIP: a centred question with Cancel chosen; a rule or a stronger model for the role, and no re-run."""

from __future__ import annotations

from typing import Any

import pytest
from test_hub_gate import app, gate, press, screen  # noqa: F401  (app and gate are fixtures)
from test_hub_keys import act, armed_screen, chat_of  # noqa: F401  (chat_of is a fixture)
from test_hub_lanes import card  # noqa: F401  (a fixture)
from test_hub_sizes import own_config  # noqa: F401  (a fixture)

from agent_system.observe import _whub, _wintop, _wteam
from agent_system.observe._winlive import Live


def answer(a: _wintop.App, monkeypatch: pytest.MonkeyPatch, row: int) -> None:
    monkeypatch.setattr(_whub, "CONFIRM", (0, 60))
    screen(a)
    press(a, *["DOWN"] * row)
    a.hub.alone, a._entered = True, 0.0
    press(a, "\r")


def model(a: _wintop.App, name: str) -> None:
    a.hub.cfg["builder"]["model"] = name


@pytest.mark.parametrize("key", ["\r", "ESC"])
def test_cancel_changes_nothing(chat_of: _wintop.App, monkeypatch: pytest.MonkeyPatch, key: str) -> None:  # noqa: F811
    a = chat_of
    model(a, "haiku")
    assert "[N] Flag PIP" in armed_screen(a)
    press(a, "n")
    out = screen(a)
    assert a.confirm and a.confirm.row == 0 and "❯ Cancel" in out and "Add a guardrail rule" in out
    before = {k: dict(v) for k, v in a.hub.cfg.items()}
    answer(a, monkeypatch, 0) if key == "\r" else press(a, key)
    assert a.confirm is None and a.team is None and not a.hub.pip and a.hub.cfg == before and not a.v.buf


@pytest.mark.parametrize(("old", "new"), [("haiku", "sonnet"), ("sonnet", "opus")])
def test_escalation_saves_the_next_model(chat_of: _wintop.App, monkeypatch: pytest.MonkeyPatch, old: str, new: str) -> None:  # noqa: F811
    a, convs = chat_of, len(chat_of.m.roots)
    model(a, old)
    act(a, "N")
    answer(a, monkeypatch, 2)
    assert a.confirm is None and _wteam.read()[0]["builder"]["model"] == new
    assert a.hub.pip == {"builder"} and " PIP" in screen(a) and len(a.m.roots) == convs


def test_the_top_model_offers_no_escalation(chat_of: _wintop.App) -> None:  # noqa: F811
    model(chat_of, "opus")
    act(chat_of, "N")
    assert chat_of.confirm and not chat_of.confirm.more and "Escalate" not in screen(chat_of)
    press(chat_of, "DOWN", "DOWN")
    assert chat_of.confirm.row == 1


def test_a_rule_is_typed_into_the_constraints(chat_of: _wintop.App, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    a = chat_of
    act(a, "N")
    answer(a, monkeypatch, 1)
    assert a.team and a.team.kind == "builder" and a.team.field == "constraints" and a.hub.pip == {"builder"}
    press(a, *"no TODO", "ESC")
    assert a.team is None and _wteam.read()[0]["builder"]["constraints"].endswith("no TODO")


@pytest.mark.parametrize(("h", "w"), [(14, 60), (24, 80), (45, 160)])
def test_resize_with_the_question_open(chat_of: _wintop.App, h: int, w: int) -> None:  # noqa: F811
    a = chat_of
    model(a, "haiku")
    act(a, "N")
    out = screen(a, h, w)
    assert a.confirm and "Cancel" in out and "Escalate the model to sonnet" in out
    screen(a, 5, 20)
    screen(a, h, w)


def test_on_a_card(card: _wintop.App, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    jobs = card.m.jobs

    def built(only_run: bool = False) -> list[Any]:
        got = jobs()
        for j in got:
            j.group = _whub.TEAM["builder"][0]
        return got

    monkeypatch.setattr(card.m, "jobs", built)
    assert "[N] PIP" in armed_screen(card)
    press(card, "N")
    assert card.confirm and card.confirm.row == 0 and not card.v.buf


def test_n_is_text_after_text(chat_of: _wintop.App) -> None:  # noqa: F811
    press(chat_of, "a", "n")
    assert chat_of.v.buf == "an" and chat_of.confirm is None and "[N]" not in screen(chat_of)


def started(a: _wintop.App, monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, str]]:
    """The session of the chat has the builder's role, as BINDING is now; what is sent to any session is kept."""
    root = a.m.roots[0]
    root.duty, root.extra = _wteam.duty(a.hub.cfg, "builder"), _wteam.solo_args(a.hub.cfg, "builder")
    sent: list[tuple[Any, str]] = []
    monkeypatch.setattr(Live, "send", lambda self, text, shown="": sent.append((self, text)) or True)
    return sent


def rerun(a: _wintop.App, monkeypatch: pytest.MonkeyPatch) -> str:
    act(a, "R")
    asked = screen(a)
    assert a.confirm and a.confirm.row == 0
    answer(a, monkeypatch, 1)
    return asked


@pytest.mark.parametrize("change", ["model", "constraints"])
def test_r_after_a_pip_goes_to_a_fresh_session(chat_of: _wintop.App, monkeypatch: pytest.MonkeyPatch, change: str) -> None:  # noqa: F811
    a = chat_of
    sent, old = started(a, monkeypatch), a.m.roots[0]
    said = list(old.items)
    a.hub.pip.add("builder")
    a.hub.cfg["builder"][change] = "opus" if change == "model" else "no TODO"
    assert "fresh Builder session" in rerun(a, monkeypatch)
    new = a.m.roots[-1]
    assert len(a.m.roots) == 2 and sent == [(new, "fix it")] and old.items == said and not a.v.buf
    assert new.duty == _wteam.duty(a.hub.cfg, "builder") and new.extra == _wteam.solo_args(a.hub.cfg, "builder")


@pytest.mark.parametrize("flagged", [True, False])
def test_r_stays_in_the_session_without_a_pip_or_a_change(
    chat_of: _wintop.App,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    flagged: bool,
) -> None:
    a = chat_of
    sent, old = started(a, monkeypatch), a.m.roots[0]
    if flagged:
        a.hub.pip.add("builder")
    else:
        a.hub.cfg["builder"]["model"] = "opus"
    assert "fresh" not in rerun(a, monkeypatch)
    assert len(a.m.roots) == 1 and sent == [(old, "fix it")]


def test_the_message_stays_if_no_fresh_session_starts(chat_of: _wintop.App, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    a = chat_of
    sent = started(a, monkeypatch)
    a.hub.pip.add("builder")
    a.hub.cfg["builder"]["model"] = "opus"
    monkeypatch.setattr(a.hub, "start_role", lambda: False)
    rerun(a, monkeypatch)
    assert not sent and len(a.m.roots) == 1 and a.v.buf == "fix it"


@pytest.mark.parametrize("kind", ["builder", _wteam.CHIEF])
def test_a_team_session_started_with_the_old_rules(chat_of: _wintop.App, kind: str) -> None:  # noqa: F811
    a, root = chat_of, chat_of.m.roots[0]
    root.team, root.extra = True, _wteam.launch_args(a.hub.cfg)
    a.hub.role = _whub.KINDS.index(kind)
    a.hub.pip.add(kind)
    assert not a.hub._outdated(root)
    a.hub.cfg[kind]["constraints"] = "no TODO"
    assert a.hub._outdated(root)


@pytest.mark.parametrize("kind", ["builder", "reviewer", "eggbot", _wteam.CHIEF])
def test_a_team_session_with_a_pool_file(chat_of: _wintop.App, kind: str) -> None:  # noqa: F811
    a, root = chat_of, chat_of.m.roots[0]
    a.hub.cfg[kind]["constraints"] = "no TODO"
    root.team, root.extra = True, _wteam.launch_args(a.hub.cfg, a.m.pool.file(root.cwd))
    a.hub.role = _whub.KINDS.index(kind)
    a.hub.pip.add(kind)
    assert not a.hub._outdated(root)
    for rules in ("no TODO\nno print", "", "no"):  # added, removed, cut short
        a.hub.cfg[kind]["constraints"] = rules
        assert a.hub._outdated(root), rules


def test_the_editor_left_without_a_rule_flags_nothing(chat_of: _wintop.App, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    a = chat_of
    act(a, "N")
    answer(a, monkeypatch, 1)
    press(a, "ESC")
    assert a.team is None and not a.hub.pip


def test_a_model_that_is_not_saved_flags_nothing(chat_of: _wintop.App, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    a = chat_of
    model(a, "haiku")
    monkeypatch.setattr(a.hub, "save", lambda cfg: False)
    act(a, "N")
    answer(a, monkeypatch, 2)
    assert a.confirm is None and not a.hub.pip
