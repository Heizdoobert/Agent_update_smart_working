"""Alt+P: one picker for model and effort; it answers no request."""

from __future__ import annotations

from typing import Any

from test_hub_gate import app, press, screen  # noqa: F401  (app is a fixture)

from agent_system.observe import _wintop
from agent_system.observe._winlive import Ask

ALT_P = ["\x1b", "p"]


def sent(a: _wintop.App, monkeypatch: Any) -> list[str]:
    out: list[str] = []
    monkeypatch.setattr(a.m.pool, "send", lambda root, text: not out.append(text))
    return out


def conversation(a: _wintop.App) -> None:
    root = a.m.roots[0]
    root.state, root.backend.efforts = "done", ("low", "high")
    a.enter(root.id)


def test_alt_p_sets_model_and_effort_through_the_commands(app: _wintop.App, monkeypatch: Any) -> None:  # noqa: F811
    out = sent(app, monkeypatch)
    conversation(app)
    app.v.buf = "draft"
    app.feed(ALT_P)
    assert "←→ effort" in screen(app)
    press(app, "DOWN", "RIGHT", "ENTER")
    assert app.picker is None and app.v.buf == "draft"
    assert [t.split()[0] for t in out] == ["/model", "/effort"] and out[1] == "/effort low"


def test_esc_changes_nothing(app: _wintop.App, monkeypatch: Any) -> None:  # noqa: F811
    out = sent(app, monkeypatch)
    conversation(app)
    app.feed(ALT_P)
    press(app, "DOWN", "ESC")
    assert app.picker is None and not out


def test_no_picker_while_a_request_waits(app: _wintop.App) -> None:  # noqa: F811
    conversation(app)
    root, answered = app.m.roots[0], []
    root.asks.append(Ask("r1", root, "Bash", "ls", lambda *x: answered.append(x)))
    screen(app)
    app.feed(ALT_P)
    assert app.picker is None and root.asks and not answered


def test_a_new_conversation_has_a_model_only(app: _wintop.App) -> None:  # noqa: F811
    app.v.sel = None
    app.m.rows.clear()
    app.m.roots.clear()
    app.feed(ALT_P)
    assert app.picker and not app.picker.efforts
    press(app, "RIGHT", "DOWN", "ENTER")
    assert app.choice["claude"][0]


def test_a_role_without_a_conversation_saves_its_model(app: _wintop.App, monkeypatch: Any) -> None:  # noqa: F811
    saved: list[str] = []
    monkeypatch.setattr(app.hub, "change", lambda kind, model: saved.append(f"{kind} {model}"))
    app._tune_role("builder")
    press(app, "DOWN", "ENTER")
    assert saved and saved[0].startswith("builder ")
