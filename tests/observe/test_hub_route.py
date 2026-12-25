"""`@role text` in the input box goes to the conversation of that role."""

from __future__ import annotations

import pytest
from test_hub_gate import app, screen  # noqa: F401  (app is a fixture)
from test_hub_sizes import own_config  # noqa: F401  (a fixture)

from agent_system.observe import _whub, _wintop, _wteam, chat
from agent_system.observe._winlive import Driver, Kid, Live


def say(a: _wintop.App, text: str) -> None:
    a.v.buf, a.v.pos = text, len(text)
    a.send()
    screen(a)


def said(c: chat.Conv) -> list[str]:
    queued = [shown for shown, _ in getattr(c, "waiting", [])]
    return [i.text for i in c.items if i.kind == "user"] + queued


def builder(a: _wintop.App) -> Live:
    """#1: "fix it", a builder whose turn is running."""
    root = a.m.roots[0]
    assert a.m._conv_job(root, 0).group == _whub.TEAM["builder"][0] and root.state == "running"
    return root


@pytest.mark.parametrize("to", ["@builder#1", "@Builder#1", "@builder"])
def test_an_existing_busy_role_gets_the_rest(app: _wintop.App, to: str) -> None:  # noqa: F811
    root = builder(app)
    say(app, f"{to} and the tests")
    assert said(root)[-1] == "and the tests" and len(app.m.roots) == 1
    assert not app.v.buf and app.v.target == root.id and app.hist[-1] == f"{to} and the tests"


def test_a_missing_number_is_refused(app: _wintop.App) -> None:  # noqa: F811
    before = said(builder(app))
    for text in ("@builder#9 go", "@qa#1 go"):
        say(app, text)
        assert app.v.buf == text and "there is no @" in app.v.msg
    say(app, "@qa")
    assert app.v.buf == "@qa" and "type the message" in app.v.msg
    assert len(app.m.roots) == 1 and said(app.m.roots[0]) == before


@pytest.mark.parametrize(
    ("to", "kind"),
    [("@qa", "reviewer"), ("@lead", "engineering-lead"), ("@research", "researcher"), ("@eggbot", "eggbot")],
)
def test_a_role_that_has_none_is_started(app: _wintop.App, to: str, kind: str) -> None:  # noqa: F811
    say(app, f"{to} look at it")
    new = app.m.roots[-1]
    assert len(app.m.roots) == 2 and new.duty and new.duty.kind == kind
    assert said(new) == ["look at it"] and app.v.target == new.id and not app.v.buf
    assert app.hub.role == _whub.KINDS.index(kind)


def test_cos_starts_the_team(app: _wintop.App) -> None:  # noqa: F811
    app.enter(builder(app).id)
    say(app, "@cos ship it")
    new = app.m.roots[-1]
    assert len(app.m.roots) == 2 and new.team and said(new) == ["ship it"] and app.v.target == new.id


def test_what_cannot_start_stays_in_the_box(app: _wintop.App) -> None:  # noqa: F811
    app.m.backends["claude"].why = "not on PATH"
    app.enter(builder(app).id)
    role = app.hub.role
    say(app, "@qa look")
    assert app.v.buf == "@qa look" and "cannot run this role" in app.v.msg
    assert len(app.m.roots) == 1 and app.hub.role == role and app.v.target == app.m.roots[0].id


def test_a_view_only_target_gets_nothing(app: _wintop.App) -> None:  # noqa: F811
    root = builder(app)
    kid = root.kids["k"] = Kid(root, "k", root, "reviewer", "check it")
    kid.backend = Driver("codex")
    say(app, "@qa again")
    assert app.v.buf == "@qa again" and "one brief only" in app.v.msg
    assert not said(kid) and len(app.m.roots) == 1


@pytest.mark.parametrize("text", ["@docs/x.md explain", "@nobody hi", "@qa: hi", "see @qa"])
def test_other_words_are_ordinary_text(app: _wintop.App, text: str) -> None:  # noqa: F811
    root = builder(app)
    app.enter(root.id)
    say(app, text)
    assert said(root)[-1] == text and not app.v.buf and len(app.m.roots) == 1


def test_a_number_of_any_length_is_refused(app: _wintop.App) -> None:  # noqa: F811
    text = f"@builder#{'9' * 5000} go"
    say(app, text)
    assert app.v.buf == text and "there is no @" in app.v.msg and len(app.m.roots) == 1


def role_view(a: _wintop.App, kind: str) -> None:
    a.hub.role, a.hub.only, a.hub.area = _whub.KINDS.index(kind), True, "input"
    screen(a)
    assert a.hub.chatting and not a.v.chat


def test_plain_text_in_a_role_view_goes_to_that_role(app: _wintop.App) -> None:  # noqa: F811
    root = builder(app)
    role_view(app, "builder")
    assert app.short_target() == "@Builder#1"
    say(app, "and the tests")
    assert said(root)[-1] == "and the tests" and len(app.m.roots) == 1 and app.v.target == root.id


def test_plain_text_in_a_role_view_starts_that_role(app: _wintop.App) -> None:  # noqa: F811
    role_view(app, "reviewer")
    assert app.short_target() == "@QA Reviewer"
    say(app, "look at it")
    new = app.m.roots[-1]
    assert len(app.m.roots) == 2 and new.duty and new.duty.kind == "reviewer" and said(new) == ["look at it"]


def test_plain_text_for_a_view_only_role_stays(app: _wintop.App) -> None:  # noqa: F811
    root = builder(app)
    kid = root.kids["k"] = Kid(root, "k", root, "reviewer", "check it")
    kid.backend = Driver("codex")
    role_view(app, "reviewer")
    say(app, "again")
    assert app.v.buf == "again" and "one brief only" in app.v.msg and not said(kid) and len(app.m.roots) == 1


def test_a_session_of_another_terminal_is_refused_and_the_text_stays(app: _wintop.App, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    theirs = _wintop.Job("sub:x", "running", "x", group=_whub.TEAM["builder"][0], role="builder", row={"session_id": "s9"}, session="s9")
    monkeypatch.setattr(app.m, "jobs", lambda only_run=False: [theirs])
    monkeypatch.setattr(app, "refusal", lambda job_id: "only its own session, in another terminal, can write to it")
    app.v.sel = app.v.auto = None
    role_view(app, "builder")
    assert app.short_target() == "view only" and "view only: only its own session" in screen(app)
    say(app, "go on with it")
    assert app.v.buf == "go on with it" and "another terminal" in app.v.msg and len(app.m.roots) == 1 and not app.v.chat


def test_plain_text_goes_to_the_conversation_on_the_screen(app: _wintop.App) -> None:  # noqa: F811
    first = builder(app)
    say(app, "@qa look")  # any other role, then a second builder
    app.enter("")
    second = Live(len(app.m.roots) + 1, first.backend, first.cwd, [], app.m.conv_event)
    second.duty = _wteam.duty(app.hub.cfg, "builder")
    second.add(chat.Item("user", "second job"))
    app.m.roots.append(second)
    for root in (first, second):
        role_view(app, "builder")
        app.v.sel = root.id
        screen(app)
        assert app.short_target() == f"@Builder#{root.n}" and f"claude #{root.n}" in screen(app)
        assert "new claude" not in screen(app) and "type its first message" not in screen(app)
        say(app, f"for {root.n}")
        assert said(root)[-1] == f"for {root.n}" and app.v.target == root.id
        app.enter("")
    role_view(app, "builder")
    app.v.sel = first.id
    say(app, "@builder newest")  # named by its role alone: the newest one
    assert said(second)[-1] == "newest"


@pytest.mark.parametrize("desc", ["fix the parser", "zzz qqq"])
def test_a_finished_sub_agent_stays_in_the_chat_of_its_role(app: _wintop.App, desc: str) -> None:  # noqa: F811
    root = app.m.roots[0]
    app.m.backends["claude"].why = ""
    root.playbook, root.state = "team", "done"  # its lead is no builder
    kid = root.kids["k"] = Kid(root, "k", root, "general-purpose", desc)
    kid.state, app.v.only_run = "running", True
    role_view(app, "builder")
    assert app.selected() and app.selected().id == kid.id  # type: ignore[union-attr]
    kid.state = "done"
    screen(app)
    assert app.selected() and app.selected().id == kid.id  # type: ignore[union-attr]
    assert "No conversation of Builder" not in screen(app)
    app.hub.only = False
    assert kid.id not in [j.id for j in app.jobs()]  # the list of all roles keeps what is live


SLASHED = ["/etc/hosts has a wrong line", "/compact"]


@pytest.mark.parametrize("text", SLASHED)
def test_slash_text_in_a_role_view_goes_to_that_role(app: _wintop.App, text: str) -> None:  # noqa: F811
    root = builder(app)
    role_view(app, "builder")
    say(app, text)
    assert said(root)[-1] == text and len(app.m.roots) == 1 and app.v.target == root.id


@pytest.mark.parametrize("text", SLASHED)
def test_slash_text_in_a_role_view_starts_that_role(app: _wintop.App, text: str) -> None:  # noqa: F811
    role_view(app, "reviewer")
    say(app, text)
    new = app.m.roots[-1]
    assert len(app.m.roots) == 2 and new.duty and new.duty.kind == "reviewer" and said(new) == [text]


@pytest.mark.parametrize("text", SLASHED)
def test_slash_text_for_a_view_only_role_stays(app: _wintop.App, text: str) -> None:  # noqa: F811
    root = builder(app)
    kid = root.kids["k"] = Kid(root, "k", root, "reviewer", "check it")
    kid.backend = Driver("codex")
    role_view(app, "reviewer")
    say(app, text)
    assert app.v.buf == text and "one brief only" in app.v.msg and not said(kid) and len(app.m.roots) == 1


def test_a_command_of_the_hub_in_a_role_view_stays_one(app: _wintop.App) -> None:  # noqa: F811
    root = builder(app)
    before = said(root)
    role_view(app, "builder")
    say(app, "/history")
    assert not app.v.buf and said(root) == before and len(app.m.roots) == 1
