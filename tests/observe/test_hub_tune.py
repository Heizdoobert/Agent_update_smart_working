"""Alt+P: one picker for model and effort; it answers no request."""

from __future__ import annotations

from typing import Any

from test_hub_gate import app, press, screen  # noqa: F401  (app is a fixture)

from agent_system.observe import _wclaude, _wintop, _wteam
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


def test_a_new_conversation_takes_model_and_effort(app: _wintop.App) -> None:  # noqa: F811
    app.v.sel = None
    app.m.rows.clear()
    app.m.roots.clear()
    app.m.backends["claude"].efforts = ("low", "high")
    app.feed(ALT_P)
    press(app, "DOWN")
    app.feed(["\x1b", "O", "C"])  # an arrow as a terminal in application mode sends it
    press(app, "ENTER")
    assert app.choice["claude"][0] and app._new_args("claude", "")[-2:] == ["--effort", "low"]


def test_a_role_without_a_conversation_saves_its_model(app: _wintop.App, monkeypatch: Any) -> None:  # noqa: F811
    saved: list[str] = []
    monkeypatch.setattr(app.hub, "change", lambda kind, model: saved.append(f"{kind} {model}"))
    app._tune_role("builder")
    press(app, "DOWN", "ENTER")
    assert saved and saved[0].startswith("builder ")


def test_a_role_saves_its_effort_and_claude_gets_it(app: _wintop.App) -> None:  # noqa: F811
    app.m.rows.clear()
    app.m.roots.clear()
    app._tune_role("builder")
    press(app, "RIGHT", "ENTER")
    cfg = _wteam.read()[0]
    assert cfg["builder"]["effort"] == "low" and app.hub.role_setup("builder")[1] == "low"
    args = _wteam.solo_args(cfg, "builder")
    assert args[args.index("--effort") + 1] == "low" and '"effort": "low"' in args[args.index("--agents") + 1]
    app._tune_role("builder")
    press(app, "LEFT", "ENTER")
    assert "effort" not in _wteam.read()[0]["builder"]


def test_slash_model_alone_opens_the_picker_of_alt_p(app: _wintop.App, monkeypatch: Any) -> None:  # noqa: F811
    out = sent(app, monkeypatch)
    conversation(app)
    app.feed([*"/model", "\r"])
    assert app.picker and app.picker.tab == "tune" and app.v.buf == "" and not out


def test_slash_model_is_listed_first_and_with_a_name_costs_no_turn(app: _wintop.App, monkeypatch: Any) -> None:  # noqa: F811
    claude = app.m.backends["claude"] = _wclaude.Claude()  # type: ignore[assignment]
    claude.why = ""
    sup, wrote = app.supervisor(), []
    assert sup
    monkeypatch.setattr(sup, "write", wrote.append)
    app.enter(sup.id)
    assert "model" in app._commands() and not sup.commands
    app.feed([*"/model sonnet", "\r"])
    assert app.picker is None and [w["type"] for w in wrote][-1] == "control_request"
    assert wrote[-1]["request"] == {"subtype": "set_model", "model": "sonnet"} and not any(w["type"] == "user" for w in wrote)
