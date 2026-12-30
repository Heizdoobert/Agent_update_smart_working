"""BINDING serves the marked Supervisor, and `/effort` in its chat changes its effort."""

from __future__ import annotations

from pathlib import Path
from typing import Any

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
