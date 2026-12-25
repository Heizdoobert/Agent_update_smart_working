"""The single keys of the hub: typed text is text; after Esc on an empty box one key acts."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from test_hub_gate import PASTE, SHA, app, check, gate, press, pull, screen, show  # noqa: F401  (app and gate are fixtures)
from test_hub_sizes import own_config  # noqa: F401  (a fixture)

from agent_system.observe import _whub, _wintop, chat
from agent_system.observe._winlive import Ask, Live

KEYS = "012dDeErRxXyY"
DID: dict[str, Callable[[_wintop.App], bool]] = {
    "0": lambda a: not a.hub.only,
    "1": lambda a: a.hub.face == 0,
    "2": lambda a: a.hub.face == 1,
    "D": lambda a: a.hub.face == 1,
    "E": lambda a: a.team is not None,
    "R": lambda a: a.confirm is not None,
    "X": lambda a: a.confirm is not None,
    "Y": lambda a: a.confirm is not None,
}


@pytest.fixture
def chat_of(app: _wintop.App, gate: list[_whub.Pull], monkeypatch: pytest.MonkeyPatch) -> _wintop.App:  # noqa: F811
    """The chat of the builder: a conversation of this window with a pull request that is ready."""
    root = app.m.roots[0]
    root.state = "done"
    own = app.m.jobs
    monkeypatch.setattr(app.m, "jobs", lambda only_run=False: [_as_builder(j) for j in own()])
    app.hub.area, app.hub.role, app.hub.only = "input", _whub.KINDS.index("builder"), True
    screen(app)
    assert app.hub.chatting and app.selected() and app.hub.gate
    return app


def _as_builder(j: Any) -> Any:
    j.group = _whub.TEAM["builder"][0]
    return j


def act(a: _wintop.App, key: str) -> None:
    press(a, "ESC", key)


def armed_screen(a: _wintop.App, h: int = 45, w: int = 160) -> str:
    press(a, "ESC")
    return screen(a, h, w)


@pytest.mark.parametrize("key", KEYS)
def test_a_key_is_text_without_esc(chat_of: _wintop.App, key: str) -> None:
    press(chat_of, key)
    assert chat_of.v.buf == key and nothing_done(chat_of)


@pytest.mark.parametrize("key", KEYS)
def test_a_key_acts_after_esc(chat_of: _wintop.App, key: str) -> None:
    a = chat_of
    a.hub.face = int(key == "1")
    act(a, key)
    assert DID[key.upper()](a) and (key.upper() == "E" or not a.v.buf)
    assert a.confirm is None or a.confirm.row == 0  # No


def nothing_done(a: _wintop.App) -> bool:
    return a.hub.only and a.hub.face == 0 and a.team is None and a.confirm is None


@pytest.mark.parametrize("key", KEYS)
def test_a_key_is_text_after_text(chat_of: _wintop.App, key: str) -> None:
    press(chat_of, "a", key)
    assert chat_of.v.buf == "a" + key and nothing_done(chat_of)


@pytest.mark.parametrize("key", KEYS)
def test_pasted_text_is_no_key(chat_of: _wintop.App, key: str) -> None:
    for keys in ([*PASTE[0], key, *PASTE[1]], [key, "z"]):
        chat_of.v.buf, chat_of.v.pos = "", 0
        chat_of.feed(keys)
        assert chat_of.v.buf.startswith(key) and nothing_done(chat_of), keys
    chat_of.v.buf, chat_of.v.pos = "", 0
    chat_of.feed(list(PASTE[0]))  # a paste in two reads: its letter comes by itself
    press(chat_of, key)
    assert chat_of.v.buf == key and nothing_done(chat_of)


@pytest.mark.parametrize("key", "12DERXY")
def test_without_a_role_view_it_is_text(chat_of: _wintop.App, key: str) -> None:
    chat_of.hub.only = False
    press(chat_of, key)
    assert chat_of.v.buf == key and chat_of.team is None and chat_of.confirm is None


def test_esc_arms_and_a_second_esc_leaves(chat_of: _wintop.App) -> None:
    a = chat_of
    out = screen(a)
    assert "[Esc] Actions" in out.rstrip().split("\n")[-1] and "[Y]" not in out and "[R]" not in out
    press(a, "ESC")
    out = screen(a)
    assert a.hub.armed and a.hub.only and "ACTION" in out.rstrip().split("\n")[-1] and "[Y] Confirm & Pass" in out
    assert "ACTION: press one key, or Esc to go back" in out
    press(a, "ESC")
    assert not a.hub.armed and not a.hub.only and not a.v.buf


@pytest.mark.parametrize("key", ["q", "3", " ", "?"])
def test_another_key_leaves_action_mode_and_loses_nothing(chat_of: _wintop.App, key: str) -> None:
    a = chat_of
    act(a, key)
    assert not a.hub.acting and nothing_done(a) and (a.help if key == "?" else a.v.buf == key)
    a.v.buf, a.v.pos, a.help = "", 0, False
    press(a, "y")
    assert a.v.buf == "y" and nothing_done(a)  # one key only


def test_a_paste_or_keys_together_never_act(chat_of: _wintop.App) -> None:
    a = chat_of
    for keys in ([*PASTE[0], "y", *PASTE[1]], ["y", "z"]):
        a.v.buf, a.v.pos = "", 0
        press(a, "ESC")
        a.feed(keys)
        assert a.v.buf.startswith("y") and not a.hub.acting and nothing_done(a), keys


@pytest.mark.parametrize("key", "yY")
def test_esc_and_y_answer_no_request(chat_of: _wintop.App, key: str) -> None:
    a, root, said = chat_of, chat_of.m.roots[0], list[Any]()
    press(a, "ESC")  # armed, then a request comes
    root.ask(Ask(root, "Bash", "ls", "", lambda *got: said.append(got)))
    screen(a)
    press(a, key)
    assert not said and root.asks and a.v.buf == key and a.confirm is None


def test_0_leaves_the_chat_of_a_role_and_esc_a_list_view(chat_of: _wintop.App) -> None:
    a = chat_of
    act(a, "0")
    assert not (a.hub.only or a.v.buf)
    a.hub.view(3)
    screen(a)
    press(a, "ESC")  # nothing to arm: 0 would only do the same
    assert not (a.hub.kanban or a.hub.acting)
    a.hub.area = "binding"  # there it looks for a model
    press(a, "0")
    assert a.hub.find == "0"
    a.hub.find, a.hub.area = "", "input"
    a.enter(a.m.roots[0].id)
    press(a, "0")
    assert a.v.buf == "0"  # a full conversation


@pytest.mark.parametrize("key", KEYS)
def test_a_request_keeps_the_keys_and_is_not_answered(chat_of: _wintop.App, key: str) -> None:
    a, root, said = chat_of, chat_of.m.roots[0], list[Any]()
    root.ask(Ask(root, "Bash", "ls", "", lambda *got: said.append(got)))
    screen(a)
    act(a, key)
    assert not said and root.asks and a.team is None and a.confirm is None and a.v.buf == key
    assert "[Y] Confirm" not in screen(a)


@pytest.mark.parametrize("key", "RXY")
def test_enter_alone_says_no(chat_of: _wintop.App, key: str, monkeypatch: pytest.MonkeyPatch) -> None:
    a, sent = chat_of, list[str]()
    monkeypatch.setattr(Live, "send", lambda self, text, shown="": sent.append(text) or True)
    merged = monkeypatch_merge(a, monkeypatch)
    act(a, key)
    screen(a)
    press(a, "\r")
    screen(a)
    assert a.confirm is None and not sent and not merged and len(a.m.roots) == 1


def monkeypatch_merge(a: _wintop.App, monkeypatch: pytest.MonkeyPatch) -> list[_whub.Pull]:
    merged: list[_whub.Pull] = []
    monkeypatch.setattr(a.hub.repo, "merge", merged.append)
    return merged


def yes(a: _wintop.App, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_whub, "CONFIRM", (0, 60))
    screen(a)
    press(a, "DOWN")
    screen(a)
    a.hub.alone, a._entered = True, 0.0
    press(a, "\r")


def test_r_sends_the_last_message_again(chat_of: _wintop.App, monkeypatch: pytest.MonkeyPatch) -> None:
    a, sent = chat_of, list[str]()
    root = a.m.roots[0]
    root.add(chat.Item("user", "[relay to x] not yours"))
    monkeypatch.setattr(Live, "send", lambda self, text, shown="": sent.append(text) or True)
    act(a, "R")
    assert '"fix it"' in screen(a)
    yes(a, monkeypatch)
    assert sent == ["fix it"] and a.v.chat and not a.v.buf


def test_x_starts_a_fresh_conversation_and_deletes_nothing(chat_of: _wintop.App, monkeypatch: pytest.MonkeyPatch) -> None:
    a, old = chat_of, chat_of.m.roots[0]
    said = list(old.items)
    act(a, "X")
    yes(a, monkeypatch)
    assert len(a.m.roots) == 2 and a.m.roots[0] is old and old.items == said
    assert a.v.target == a.m.roots[1].id and a.m.roots[1].duty and a.m.roots[1].duty.kind == "builder"


def test_y_merges_after_both_questions(chat_of: _wintop.App, monkeypatch: pytest.MonkeyPatch) -> None:
    a = chat_of
    merged = monkeypatch_merge(a, monkeypatch)
    act(a, "Y")
    yes(a, monkeypatch)
    assert a.confirm and a.confirm.row == 0 and not merged
    yes(a, monkeypatch)
    assert [(p.number, p.sha) for p in merged] == [(12, SHA)]


def test_y_says_why_nothing_can_be_passed(chat_of: _wintop.App) -> None:
    a = chat_of
    for held, why in (pull(check("a", "FAILURE")), "checks: 1 failed"), (None, "no pull request"):
        show(a, held)
        assert "[Y]" not in armed_screen(a)
        press(a, "Y")
        assert a.confirm is None and why in a.v.msg and not a.v.buf


def test_the_card_names_its_keys(chat_of: _wintop.App) -> None:
    a = chat_of
    out = armed_screen(a, 60, 200)
    for text in ("[0] Global Flow View", "[Y] Confirm & Pass", "[R] Re-run", "[D] Full Diff", "[E] PROMPT", "[X] Reset Role Context"):
        assert text in out, text
    y, x, _, _ = next(s for s in a.v.spots if s[3] == "flow")
    a._click(y, x)
    assert not a.hub.only
    out = screen(a, 60, 200)  # the click also ends action mode
    assert "[0] Global Flow View" in out and "[R]" not in out and "[E]" not in out and "[X]" not in out


@pytest.mark.parametrize("width", [60, 200])
def test_the_badges_wrap_and_are_never_cut(chat_of: _wintop.App, width: int) -> None:
    lines = armed_screen(chat_of, 45, width).split("\n")
    at = [next(i for i, ln in enumerate(lines) if _whub.BADGES[k] in ln) for k in "YRDN"]
    assert at == sorted(at) and (at[0] < at[-1] if width == 60 else at[0] == at[-1]), at


def test_the_help_lists_the_single_keys_only_while_the_box_is_empty(chat_of: _wintop.App) -> None:
    a = chat_of
    listed = ("empty input, Esc, then one key:", "0 all, 1 2 D views", "E prompt, R re-run, X reset", "Y confirm & pass, N flag PIP")
    press(a, "?")
    out = screen(a, 24, 80)
    assert all(text in out for text in (*listed, "@role text:")), out
    a.v.buf, a.v.pos = "a", 1
    out = screen(a, 24, 80)
    assert not any(text in out for text in listed) and "@role text:" in out


def test_a_narrow_armed_footer_drops_the_state_before_the_keys(chat_of: _wintop.App) -> None:
    chat_of.hub.scan.gpu = 6
    last = armed_screen(chat_of, 24, 80).rstrip().split("\n")[-1]
    assert _whub.BADGES["Y"] in last and _whub.BADGES["R"] in last, last
    assert "GPU" not in last and "Claude:" not in last, last
    assert "only Builder, Esc shows all" in screen(chat_of) and "(2x)" not in screen(chat_of)
    press(chat_of, "x", "BACKSPACE")
    assert "only Builder, Esc shows all (2x)" in screen(chat_of)
