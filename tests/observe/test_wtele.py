"""The Telegram link: only the owner's button, once, for the very brief he read; the token is nowhere. No real network."""

from __future__ import annotations

import io
import json
import os
import signal
import socket
import sys
import time
import urllib.error
from pathlib import Path
from typing import Any

import pytest
from test_wpool import add, app, chief, config, end, got, hub, job, press  # noqa: F401
from test_wsupervisor import OWN, asked, choose, drop, linux, peek, told
from test_wsupervisor import link as inbox

from agent_system.observe import _winboard, _wintop, _wpool, _wsuper, _wtele

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX only")

TOKEN, ME = "123:FAKE", 4242


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*a: Any, **k: Any) -> None:
        raise AssertionError("a real connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(_wtele, "WAITS", (0, 0))


class Telegram:
    """What the Bot API would see and say."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.updates: list[dict[str, Any]] = []
        self.fails: list[int] = []  # numbers of the sendMessage calls that fail, from 0
        self.sends = 0
        self.no_approve = False  # the message with that button does not go

    def __call__(self, req: Any, timeout: float = 0) -> io.BytesIO:
        method, data = req.full_url.rsplit("/", 1)[1], json.loads(req.data)
        if method == "sendMessage":
            self.sends += 1
            if self.sends - 1 in self.fails or self.no_approve and "Approve" in str(data.get("reply_markup")):
                raise urllib.error.URLError(f"no route to {req.full_url}")
        self.calls.append((method, data))
        result: Any = True
        if method == "getUpdates":
            result = self.updates[-1:] if data["offset"] == -1 else [u for u in self.updates if u["update_id"] >= data["offset"]]
        return io.BytesIO(json.dumps({"ok": True, "result": result}).encode())

    @property
    def sent(self) -> list[dict[str, Any]]:
        return [d for m, d in self.calls if m == "sendMessage"]

    def buttons(self, at: int = -1) -> dict[str, str]:
        return {b["text"]: b["callback_data"] for b in self.sent[at]["reply_markup"]["inline_keyboard"][0]}

    def press(self, data: str, chat: Any = ME, who: Any = ME, kind: str = "private") -> None:
        n = len(self.updates) + 1
        q = {"id": str(n), "data": data, "from": {"id": who}, "message": {"chat": {"id": chat, "type": kind}}}
        self.updates.append({"update_id": n, "callback_query": q})


def link(hub: _wintop.App) -> tuple[_wtele.Bridge, Telegram]:  # noqa: F811
    bridge, api = _wtele.Bridge(TOKEN, ME), Telegram()
    bridge._open, hub.tele = api, bridge
    bridge.poll()  # what was queued before is gone
    return bridge, api


def flush(bridge: _wtele.Bridge) -> None:
    """What the sender thread would do."""
    while not bridge.out.empty():
        kind, what = bridge.out.get()
        if kind == "say":
            bridge.say(*what)
        else:
            bridge.call("answerCallbackQuery", {"callback_query_id": what[0], "text": what[1]})


def round_(hub: _wintop.App, bridge: _wtele.Bridge) -> None:  # noqa: F811
    """One poll, one look of agent-top, one send."""
    bridge.poll()
    hub.pump()
    flush(bridge)


def brief(hub: _wintop.App, text: str = OWN) -> tuple[_wtele.Bridge, Telegram]:  # noqa: F811
    bridge, api = link(hub)
    told(hub, text)
    round_(hub, bridge)
    return bridge, api


def again(hub: _wintop.App, text: str) -> None:  # noqa: F811
    """Another turn of the Supervisor, also while a brief waits."""
    sup = hub.supervisor()
    assert sup
    sup.send("go on")
    end(sup, text)
    hub.pump()


def cos_got(hub: _wintop.App) -> list[str]:  # noqa: F811
    return [m for r in hub.m.roots if r.team for m in got(hub, r)]


def write(file: Path, d: Any = None, mode: int = 0o600) -> Path:
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(d or {"token": TOKEN, "chat_id": ME}))
    file.chmod(mode)
    return file


def test_only_a_private_file_of_the_user_is_the_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = tmp_path / "telegram.json"
    assert _wtele.load(str(file)) == (None, "")
    bridge, why = _wtele.load(str(write(file)))
    assert bridge and bridge.chat == ME and not why
    for mode in (0o640, 0o604, 0o620):
        bridge, why = _wtele.load(str(write(file, mode=mode)))
        assert not bridge and "chmod 600" in why and TOKEN not in why
    write(file)
    link_ = tmp_path / "link.json"
    link_.symlink_to(file)
    bridge, why = _wtele.load(str(link_))
    assert not bridge and "symlink" in why
    for bad in ({"token": TOKEN}, {"token": TOKEN, "chat_id": True}, {"token": "x/y", "chat_id": ME}, [TOKEN]):
        bridge, why = _wtele.load(str(write(file, bad)))
        assert not bridge and "it has to be" in why and TOKEN not in why
    write(file)
    monkeypatch.setattr(os, "getuid", lambda: os.stat(file).st_uid + 1)
    assert _wtele.load(str(file))[0] is None


def test_the_token_is_in_no_error_message_or_screen(hub: _wintop.App, capsys: pytest.CaptureFixture[str]) -> None:  # noqa: F811
    bridge, api = link(hub)

    def broken(req: Any, timeout: float = 0) -> Any:
        raise urllib.error.HTTPError(req.full_url, 401, f"bad {req.full_url}", {}, io.BytesIO(req.full_url.encode()))  # type: ignore[arg-type]

    bridge._open = broken
    with pytest.raises(_wtele.Down) as e:
        bridge.call("sendMessage", {})
    assert TOKEN not in f"{e.value!s} {e.value!r}" and e.value.__context__ is None and e.value.__cause__ is None
    bridge._open = api
    told(hub, f"{_wsuper.BRIEF} SB-9\nuse {TOKEN} now\n")
    round_(hub, bridge)
    hub.telegram_help()
    out = capsys.readouterr()
    everything = json.dumps(api.calls) + _wtele.help_text(bridge, "") + out.out + out.err + hub.v.msg + " ".join(sys.argv)
    assert TOKEN not in everything and "Approve" not in api.buttons()


def test_only_the_owner_in_his_private_chat_is_heard(hub: _wintop.App) -> None:  # noqa: F811
    bridge, api = brief(hub)
    ok, sends = api.buttons()["Approve"], len(api.calls)
    api.press(ok, chat=1)
    api.press(ok, who=1)
    api.press(ok, kind="group")
    api.press(ok, chat=str(ME), who=str(ME))
    api.updates.append({"update_id": 9, "message": {"text": "approve", "chat": {"id": ME, "type": "private"}, "from": {"id": ME}}})
    api.updates.append({"update_id": 10, "callback_query": {"data": ok}})
    bridge.poll()
    hub.pump()
    flush(bridge)
    assert asked(hub) and not cos_got(hub)
    assert [m for m, _ in api.calls[sends:]] == ["getUpdates"]  # nothing is answered


def test_what_was_queued_before_the_start_is_discarded(hub: _wintop.App) -> None:  # noqa: F811
    bridge, api = _wtele.Bridge(TOKEN, ME), Telegram()
    bridge._open, hub.tele = api, bridge
    told(hub, OWN)
    hub.pump()
    flush(bridge)
    api.press(api.buttons()["Approve"])
    bridge.poll()
    bridge.poll()
    assert bridge.got.empty() and asked(hub) and not cos_got(hub)


def test_approve_goes_the_way_of_the_key_and_only_once(hub: _wintop.App) -> None:  # noqa: F811
    bridge, api = brief(hub)
    data = api.buttons()["Approve"]
    assert len(data.encode()) <= 64
    api.press(data)
    api.press(data)
    round_(hub, bridge)
    sent = _wsuper.named(OWN, f"SB-{time.strftime('%Y%m%d')}-01")
    assert f"Supervisor {hub.supervisor().name} · to the Chief of Staff of {hub.v.cwd}" in "".join(d.get("text", "") for _, d in api.calls)
    assert cos_got(hub) == [sent] and not asked(hub) and hub.current_ask() is None
    assert data.split(":")[1] not in bridge.pending  # the nonce is used up
    said = [d["text"] for m, d in api.calls if m == "answerCallbackQuery"]
    assert "approved" in said[0] and said[1] == "no longer pending"


def test_an_old_answered_or_changed_brief_cannot_be_approved(hub: _wintop.App) -> None:  # noqa: F811
    bridge, api = brief(hub)
    old = api.buttons()["Approve"]
    again(hub, f"{_wsuper.BRIEF} SB-7\nsomething else\n")  # the same id, a new version
    round_(hub, bridge)
    new = api.buttons()["Approve"]
    api.press(old)
    round_(hub, bridge)
    assert new != old and asked(hub) and not cos_got(hub)
    old = new
    again(hub, f"{_wsuper.BRIEF} SB-7\nsomething else\n")  # the same text anew replaces it too
    round_(hub, bridge)
    new = api.buttons()["Approve"]
    api.press(old)
    round_(hub, bridge)
    assert new != old and not cos_got(hub)
    assert [d["text"] for m, d in api.calls if m == "answerCallbackQuery"][-1] == "no longer pending"
    asked(hub)[0].body += "rm -rf\n"  # not the text that he read
    api.press(new)
    round_(hub, bridge)
    assert not cos_got(hub)
    again(hub, f"{_wsuper.BRIEF} SB-8\nnot this one\n")
    round_(hub, bridge)
    last = api.buttons()["Approve"]
    while asked(hub):
        choose(hub, "ENTER")  # Deny on the screen
    api.press(last)
    round_(hub, bridge)
    assert not cos_got(hub)


def test_the_whole_text_is_sent_and_the_buttons_are_on_the_last_message(hub: _wintop.App) -> None:  # noqa: F811
    lines = [f"line {n} " + "x" * 170 for n in range(45)]
    text = f"{_wsuper.BRIEF} SB-3\n" + "\n".join(lines) + "\nhidden‮here\n"
    bridge, api = brief(hub, text)
    said = [d["text"] for d in api.sent]
    assert len(said) > 1 and all(len(s.encode("utf-16-le")) // 2 <= 4096 for s in said)
    assert ["reply_markup" in d for d in api.sent] == [False] * (len(said) - 1) + [True]
    whole = "".join(s.split("\n", 1)[1] for s in said)
    assert all(x in whole for x in lines) and "hidden<U+202E>here" in whole and all("parse_mode" not in d for d in api.sent)


def test_a_masked_brief_can_only_be_denied(hub: _wintop.App) -> None:  # noqa: F811
    bridge, api = brief(hub, f"{_wsuper.BRIEF} SB-4\npass​word=hunter2\n")
    assert list(api.buttons()) == ["Deny"] and "MASKED" in api.sent[-1]["text"] and "hunter2" not in json.dumps(api.calls)
    api.press(api.buttons()["Deny"].replace("d:", "a:"))  # made up
    round_(hub, bridge)
    assert asked(hub) and not cos_got(hub)
    api.press(api.buttons()["Deny"])
    round_(hub, bridge)
    assert not asked(hub) and not cos_got(hub)


@pytest.mark.parametrize("fails", [[0, 1, 2], "last"])
def test_when_a_part_fails_there_is_only_deny(hub: _wintop.App, fails: Any) -> None:  # noqa: F811
    bridge, api = link(hub)
    text = f"{_wsuper.BRIEF} SB-5\n" + ("x" * 150 + "\n") * 45
    if fails == "last":
        api.no_approve = True
    else:
        api.fails = fails
    told(hub, text)
    round_(hub, bridge)
    assert list(api.buttons()) == ["Deny"] and "FAILED TO SEND" in api.sent[-1]["text"]
    api.press(api.buttons()["Deny"].replace("d:", "a:"))
    round_(hub, bridge)
    assert asked(hub) and not cos_got(hub)


def test_a_brief_that_cannot_be_delivered_is_asked_again(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    # the folder of the brief is gone. It was: the window is in another one, which no longer stops an Approve
    home = hub.v.cwd
    (tmp_path / "gone").mkdir()
    hub.v.cwd = str(tmp_path / "gone")  # the Supervisor is made in it
    bridge, api = brief(hub)
    hub.v.cwd = home
    (tmp_path / "gone").rmdir()
    api.press(api.buttons()["Approve"])
    round_(hub, bridge)
    said = [d["text"] for m, d in api.calls if m == "answerCallbackQuery"]
    assert "not sent" in said[0] and asked(hub) and not cos_got(hub) and "Approve" in api.buttons()


def test_network_errors_and_bad_answers_do_not_end_anything(hub: _wintop.App, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    bridge, _ = link(hub)
    answers: list[Any] = [OSError("down"), b"no json", b"[]", b'{"ok": false}', b'{"ok": true, "result": 5}']
    waits: list[float] = []

    def bad(req: Any, timeout: float = 0) -> Any:
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return io.BytesIO(a)

    def wait(seconds: float) -> bool:
        waits.append(seconds)
        if not answers:
            bridge.stop.set()
        return False

    bridge._open = bad
    monkeypatch.setattr(bridge.stop, "wait", wait)
    bridge._polls()
    assert waits == [1, 2, 4, 8, 16]
    bridge.stop.clear()
    told(hub, OWN)
    hub.pump()  # the send fails, the screen goes on
    bridge._open = lambda req, timeout=0: (_ for _ in ()).throw(OSError("down"))
    flush(bridge)
    assert asked(hub) and "cannot be reached" in _wtele.help_text(bridge, "")


def test_a_pushback_is_sent_once_and_has_no_buttons(hub: _wintop.App) -> None:  # noqa: F811
    bridge, api = link(hub)
    chief(hub)
    job(hub, said="PUSHBACK_ALERT\n" + "the brief is wrong\n" * 300 + "password=hunter2\nthe end")
    for _ in range(3):
        round_(hub, bridge)
    said = "".join(d["text"] for d in api.sent)
    assert said.count("PUSHBACK_ALERT alert_id=") == 1 and "the end" in said and "hunter2" not in said
    assert said.count("the brief is wrong") == 300 and not any("reply_markup" in d for d in api.sent)


def test_supervisor_help_says_whether_it_is_on_and_how_to_set_it_up(hub: _wintop.App) -> None:  # noqa: F811
    hub.enter("")
    press(hub, *"/supervisor help", "\r")
    sup = hub.supervisor()
    assert sup and all(w in sup.items[-1].text for w in ("Telegram is off", "@BotFather", "telegram.json"))
    hub.tele = _wtele.Bridge(TOKEN, ME)
    hub.telegram_help()
    assert "Telegram is ON" in sup.items[-1].text and TOKEN not in sup.items[-1].text


@pytest.mark.parametrize("hidden", ["\ufe0f", "\U000e0101", "\u3164", "\u115f", "\u1160", "\uffa0", "\u034f", "\u2800", "\u200d"])
def test_a_character_that_is_not_seen_is_named_and_hides_no_secret(hidden: str) -> None:
    named = f"<U+{ord(hidden):04X}>"
    assert _winboard._reveal(f"a{hidden}b") == f"a{named}b"  # the dialog
    bridge = _wtele.Bridge(TOKEN, ME)
    assert bridge.shown(f"a{hidden}b") == (f"a{named}b", False)
    out, masked = bridge.shown(f"pass{hidden}word=hunter2")
    assert masked and "hunter2" not in out


@linux
def test_a_replaced_inbox_brief_cannot_be_approved(hub: _wintop.App) -> None:  # noqa: F811
    box = inbox(hub)
    chief(hub)
    bridge, api = link(hub)
    drop(box, "1.md", OWN)
    peek(hub)
    flush(bridge)
    old = api.buttons()["Approve"]
    drop(box, "2.md", f"{_wsuper.BRIEF} SB-7\nthe new one\n")
    drop(box, "3.md", f"{_wsuper.BRIEF} SB-8\nanother\n")
    peek(hub)
    flush(bridge)
    assert sorted(a.body.split("\n")[1] for a in asked(hub)) == ["another", "the new one"]
    assert len(hub.m.pool.inbox.locks) == 2
    api.press(old)
    round_(hub, bridge)
    peek(hub)
    assert len(cos_got(hub)) == 1 and len(asked(hub)) == 2  # only the goal; the old one does not come back


@linux
@pytest.mark.parametrize("change", ["overwritten", "deleted"])
def test_a_file_that_changed_cannot_be_approved(hub: _wintop.App, change: str) -> None:  # noqa: F811
    box = inbox(hub)
    chief(hub)
    bridge, api = link(hub)
    file = drop(box, "1.md", OWN)
    peek(hub)
    flush(bridge)
    if change == "deleted":
        file.unlink()
    else:
        drop(box, "1.md", f"{_wsuper.BRIEF} SB-7\nthe new one\n")
    api.press(api.buttons()["Approve"])
    round_(hub, bridge)  # no look at the inbox in between
    assert len(cos_got(hub)) == 1 and not asked(hub) and not hub.m.pool.inbox.locks
    assert "gone or was changed" in [d["text"] for m, d in api.calls if m == "answerCallbackQuery"][-1]


@pytest.mark.parametrize("kind", ["fifo", "symlink"])
def test_only_a_regular_file_of_the_outbox_is_read(hub: _wintop.App, tmp_path: Path, kind: str) -> None:  # noqa: F811
    bridge = _wtele.Bridge(TOKEN, ME)
    out = Path(_wpool.where(hub.v.cwd), "outbox")
    out.mkdir(parents=True)
    if kind == "fifo":
        os.mkfifo(out / "A.md")
    else:
        (tmp_path / "elsewhere").write_text("not for the phone")
        (out / "A.md").symlink_to(tmp_path / "elsewhere")
    signal.signal(signal.SIGALRM, lambda *_: pytest.fail("it blocks"))
    signal.alarm(5)
    try:
        bridge._alert(_wpool.Run("k", "c", "", "builder", hub.v.cwd, 0.0, alert="cut text", alert_id="A"))
    finally:
        signal.alarm(0)
    text = bridge.out.get_nowait()[1][0]
    assert "cut text" in text and "not for the phone" not in text


def test_a_pushback_stops_at_its_first_failed_part(hub: _wintop.App) -> None:  # noqa: F811
    bridge, api = link(hub)
    api.fails = list(range(100))
    bridge.say("x\n" * 9000)
    assert api.sends == len(_wtele.WAITS) + 1  # the tries of the first part only
