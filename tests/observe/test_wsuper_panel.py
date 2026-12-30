"""BINDING serves the marked Supervisor, and `/effort` in its chat changes its effort."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from test_hub_gate import press, screen
from test_wpool import app, config, hub  # noqa: F401  (fixtures)

from agent_system.observe import _wclaude, _wintop, _wsupers
from agent_system.observe._winlive import Ask


def added(hub: _wintop.App, tmp_path: Path) -> Any:  # noqa: F811
    claude = hub.m.backends["claude"] = _wclaude.Claude()  # type: ignore[assignment]
    claude.why = ""
    (tmp_path / "game").mkdir()
    sup = hub.add_supervisor(str(tmp_path / "game"))
    assert sup
    hub.hub.area, hub.hub.sup_at = "supervisor", sup.tag
    return sup


def choose(hub: _wintop.App, kind: str, text: str) -> None:  # noqa: F811
    hub.hub.bind = next(i for i, e in enumerate(hub.hub.entries()) if e[:2] == (kind, text))
    press(hub, "ENTER")


def test_binding_shows_and_changes_the_marked_supervisor(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    sup = added(hub, tmp_path)
    press(hub, "RIGHT")
    assert hub.hub.area == "binding" and "Supervisor game" in screen(hub)
    assert [e[3] != "" for e in hub.hub.entries() if e[0] in ("platform", "constraints", "prompt")] == [True] * 3
    choose(hub, "effort", "max")
    choose(hub, "model", "haiku")
    assert sup.effort == "max" and sup.proc is None and sup.state == "new"  # nothing is started for it
    assert [(e["model"], e["effort"]) for e in _wsupers.load()[0]] == [("haiku", "max")]
    press(hub, "ESC")
    assert hub.hub.area == "supervisor"


def test_effort_in_its_chat_goes_while_a_brief_waits(hub: _wintop.App, tmp_path: Path, monkeypatch: Any) -> None:  # noqa: F811
    sup, sent, answered = added(hub, tmp_path), [], []
    monkeypatch.setattr(hub.m.pool, "send", lambda root, text: not sent.append(text))
    hub.enter(sup.id)
    sup.asks.append(Ask("k", sup, "START_BRIEF B-1", "text", lambda *x: answered.append(x), held=True))
    screen(hub)
    hub.v.buf, hub.v.pos = "/effort high", 12
    press(hub, "ENTER")
    assert sent == ["/effort high"] and sup.asks and not answered


def test_a_bare_effort_opens_the_picker(hub: _wintop.App, tmp_path: Path, monkeypatch: Any) -> None:  # noqa: F811
    sup, sent = added(hub, tmp_path), []
    monkeypatch.setattr(hub.m.pool, "send", lambda root, text: not sent.append(text))
    hub.enter(sup.id)
    hub.v.buf, hub.v.pos = "/effort", 7
    hub.send()
    assert hub.picker and hub.picker.efforts[0] == "default"
    press(hub, "RIGHT", "ENTER")
    assert sent == ["/effort low"]


def click(hub: _wintop.App, kind: str, text: str, h: int = 90) -> None:  # noqa: F811
    screen(hub, h)
    y, x = next((row, a) for row, a, _, hit in hub.v.spots if hit == f"bind:{kind}:{text}")
    hub._click(y, x)


def waiting(hub: _wintop.App, sup: Any) -> list[Any]:  # noqa: F811
    """Its chat on the screen, with a brief that waits; returns what was answered to it."""
    answered: list[Any] = []
    hub.enter(sup.id)
    sup.asks.append(Ask("k", sup, "START_BRIEF B-1", "text", lambda *x: answered.append(x), held=True))
    screen(hub)
    return answered


def test_a_click_acts_only_while_binding_has_the_keys(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    sup = added(hub, tmp_path)
    click(hub, "effort", "max")
    assert hub.hub.area == "binding" and hub.hub.entries()[hub.hub.bind][:2] == ("effort", "max") and not sup.effort
    click(hub, "effort", "max")
    assert sup.effort == "max"
    for heading in ("MODEL", "EFFORT"):  # a heading is no entry
        rows = screen(hub, 90).splitlines()
        assert not any(rows[row][a:b].strip("│ ") == heading for row, a, b, hit in hub.v.spots if hit.startswith("bind:"))


def test_a_click_on_a_role_takes_the_keys_first_and_goes_by_what_it_says(hub: _wintop.App) -> None:  # noqa: F811
    kind, before = hub.hub.kind, dict(hub.hub.cfg[hub.hub.kind])
    click(hub, "team", "on or off")
    assert hub.hub.area == "binding" and hub.hub.cfg[kind] == before
    click(hub, "team", "on or off")
    assert hub.hub.cfg[kind]["active"] is not before["active"]
    screen(hub, 90)
    y, x = next((row, a) for row, a, _, hit in hub.v.spots if hit == "bind:team:on or off")
    hub.v.spots = [(y, x, x + 1, "bind:model:gone since it was drawn")]
    now = dict(hub.hub.cfg[kind])
    hub._click(y, x)
    assert hub.hub.cfg[kind] == now


def test_a_closed_supervisor_has_no_entries(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    added(hub, tmp_path)
    press(hub, "RIGHT")
    hub.hub.of_sup, before = "gone", {k: dict(v) for k, v in hub.hub.cfg.items()}
    assert hub.hub.entries() == []
    press(hub, "DOWN", "ENTER")
    assert hub.hub.cfg == before and not hub.team


@pytest.mark.parametrize("command", ["/effort bogus", "/model bogus"])
def test_a_refused_one_is_said_in_a_low_window(hub: _wintop.App, tmp_path: Path, monkeypatch: Any, command: str) -> None:  # noqa: F811
    sup = added(hub, tmp_path)
    claude: Any = sup.backend

    def send(root: Any, text: str) -> bool:  # as the driver does it, without a CLI
        name, arg = text[1:].split()
        if name == "model":  # the CLI refuses it
            claude._answered(root, name, arg, {"subtype": "error", "error": "no such model"})
        else:
            claude._command(root, name, arg)
        return True

    monkeypatch.setattr(hub.m.pool, "send", send)
    answered = waiting(hub, sup)
    hub.v.buf, hub.v.pos = command, len(command)
    press(hub, "ENTER")
    hub.pump()
    assert command.split()[0] in screen(hub, 14, 60).splitlines()[-1] and sup.asks and not answered


def test_a_bare_effort_with_no_conversation_starts_nothing(hub: _wintop.App, monkeypatch: Any) -> None:  # noqa: F811
    hub.m.backends["claude"] = claude = _wclaude.Claude()  # type: ignore[assignment]
    claude.why = ""
    monkeypatch.setattr(hub, "_open_conversation", lambda: pytest.fail("a conversation was opened"))
    hub.v.buf, hub.v.pos = "/effort", 7
    hub.send()
    assert hub.picker and not hub.m.roots


def test_other_text_is_refused_beside_a_brief_that_waits(hub: _wintop.App, tmp_path: Path, monkeypatch: Any) -> None:  # noqa: F811
    sup, sent = added(hub, tmp_path), []
    monkeypatch.setattr(hub.m.pool, "send", lambda root, text: not sent.append(text))
    answered = waiting(hub, sup)
    for text in ("yes", "/effort", "/effort high now", "/stop"):
        hub.v.buf, hub.v.pos = text, len(text)
        press(hub, "ENTER")
        assert "a request waits" in hub.v.msg and hub.v.buf == text
        press(hub, "ESC", "ESC")
        hub.v.buf, hub.v.pos = "", 0
    assert not sent and not answered and sup.asks


def test_a_change_reaches_only_the_marked_supervisor(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    first = added(hub, tmp_path)
    (tmp_path / "other").mkdir()
    second = hub.add_supervisor(str(tmp_path / "other"))
    assert second
    hub.hub.area, hub.hub.sup_at = "supervisor", second.tag
    press(hub, "RIGHT")
    choose(hub, "effort", "max")
    choose(hub, "model", "haiku")
    assert second.effort == "max" and not first.effort
    saved = {e["folder"]: (e.get("model", ""), e.get("effort", "")) for e in _wsupers.load()[0]}
    assert saved[second.project] == ("haiku", "max") and saved[first.project] == ("", "")


def twice(hub: _wintop.App, kind: str, text: str) -> None:  # noqa: F811
    """A double click: the same place again, after the next frame."""
    screen(hub, 44, 160)
    y, x = next((row, a) for row, a, _, hit in hub.v.spots if hit == f"bind:{kind}:{text}")
    for _ in range(2):
        hub._click(y, x)
        screen(hub, 44, 160)


def test_a_double_click_stays_on_its_entry(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    sup = added(hub, tmp_path)
    twice(hub, "effort", "default")  # the first one gives the keys: the list must not move
    assert not sup.effort and hub.hub.entries()[hub.hub.bind][:2] == ("effort", "default")
    hub.hub._look_for("hai")
    twice(hub, "model", "haiku")  # taking a found one brings the whole list back
    assert [(e["model"], e.get("effort", "")) for e in _wsupers.load()[0]] == [("haiku", "")] and hub.hub.entries()[hub.hub.bind][:2] == ("model", "haiku")
    assert hub.hub.area == "binding"


def test_alt_p_for_a_closed_supervisor_opens_no_other(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    added(hub, tmp_path)
    press(hub, "RIGHT")
    hub.hub.of_sup = "gone"
    hub._tune()
    assert not hub.picker


def test_alt_p_with_no_supervisor_yet_makes_one(hub: _wintop.App) -> None:  # noqa: F811
    claude = hub.m.backends["claude"] = _wclaude.Claude()  # type: ignore[assignment]
    claude.why = ""
    hub.hub.area, hub.hub.sup_at = "supervisor", ""
    hub._tune()
    assert hub.picker and len(_wsupers.load()[0]) == 1


def test_clicks_on_the_model_heading_choose_nothing(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    sup = added(hub, tmp_path)
    press(hub, "RIGHT")
    hub.hub._look_for("h")
    screen(hub, 44, 160)
    y, x = next((row, a) for row, a, _, hit in hub.v.spots if hit == "bind:find:")
    for _ in range(3):
        hub._click(y, x)
        screen(hub, 44, 160)
    assert [e.get("model", "") for e in _wsupers.load()[0]] == [""] and sup.proc is None
