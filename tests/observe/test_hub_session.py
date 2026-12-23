"""Flow and the session: which one is on the screen, who gets the text, and what the arrows, Enter, Esc and a click do."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from agent_system.observe import _winboard, _wintop, _wteam, _wtrans, top
from agent_system.observe._winlive import Ask, Driver, Live

SIDS = [f"{n}2345678-1234-1234-1234-123456789abc" for n in range(1, 4)]


class Fake(Driver):
    def __init__(self, name: str = "claude") -> None:
        super().__init__(name)
        self.why = None
        self.sent: list[tuple[str, str]] = []

    def prompt(self, conv: Live, text: str) -> None:
        self.sent.append((conv.id, text))

    def interrupt(self, conv: Live) -> None:
        conv.turn_done()

    def interactive(self, sid: str) -> list[str]:
        return ["claude", "--resume", sid]


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _wintop.App:
    def start(self: Live) -> bool:
        self.proc = object()  # type: ignore[assignment]
        return True

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setattr(_wtrans, "SESSIONS", str(tmp_path / "sessions"))
    monkeypatch.setattr(_wtrans, "JOBS", str(tmp_path / "jobs"))
    monkeypatch.setattr(_wtrans, "ROOT", str(tmp_path / "projects"))
    monkeypatch.setattr(_wtrans, "live_elsewhere", lambda sid, own=(): "")
    monkeypatch.setattr(Live, "_start", start)
    monkeypatch.setattr(Live, "pump", lambda self: False)
    m = _wintop.Model([], {}, "")
    m.backends = {"claude": Fake(), "codex": Fake("codex")}
    m.poll()
    return _wintop.App(m, str(tmp_path))


def screen(a: _wintop.App, h: int = 45, w: int = 160) -> str:
    return top.plain(a.draw(h, w), h, w)


def elsewhere(a: _wintop.App, sid: str, ended: bool = True, **more: Any) -> str:
    base = {"session_id": sid, "uid": top._uid(), "cwd": a.v.cwd, **more}
    for i, name in enumerate(("SessionStart", "UserPromptSubmit", *(["SessionEnd"] if ended else []))):
        a.m.ingest({**base, "ts": f"2026-12-23T10:00:0{i}.000Z", "event": name, "input": "go", "tool_calls": 1})
    a.m.rows[f"main:{sid}"]["tool_calls"] = 1
    return f"main:{sid}"


def rows(a: _wintop.App) -> list[str]:
    return [r.id for r in _winboard.rows(a, a.jobs(), a.v.sel) if r.id]  # type: ignore[arg-type]


def sent(a: _wintop.App) -> list[tuple[str, str]]:
    return a.m.backends["claude"].sent  # type: ignore[attr-defined, no-any-return]


def talk(a: _wintop.App, text: str) -> Live:
    a.feed([*text, "\r"])
    return a.m.roots[-1]


def test_arrows_enter_type_enter(app: _wintop.App) -> None:
    one = talk(app, "one")
    app.feed(["LEFT"])
    two = talk(app, "two")
    app.feed(["LEFT"])
    assert not app.v.chat and app.v.sel == two.id and "new claude conversation" in screen(app)
    app.feed(["DOWN"])
    app.feed(["DOWN"])  # no further than the last one
    assert app.v.sel == one.id and app.v.target == "claude"
    app.feed(["UP"])
    app.feed(["DOWN"])
    app.feed(["\r"])
    out = screen(app)
    assert app.v.chat and app.v.target == one.id and out.startswith(" one · CLAUDE #1") and "TEAM ROLES" not in out
    one.turn_done()
    app.feed([*"more", "\r"])
    assert sent(app) == [(one.id, "one"), (two.id, "two"), (one.id, "more")] and len(app.m.roots) == 2


def test_text_in_the_list_starts_a_new_one_and_never_goes_to_the_row(app: _wintop.App) -> None:
    one = talk(app, "one")
    one.turn_done()
    app.feed(["LEFT"])
    assert app.v.sel == one.id
    app.feed([*"two", "\r"])
    assert sent(app)[-1] == ("conv:2", "two") and app.v.chat and app.v.target == "conv:2"


def test_the_chosen_platform_stays_while_sessions_are_visited(app: _wintop.App) -> None:
    one = talk(app, "one")
    app.feed(["LEFT"])
    app.feed([*"@codex", "\r"])
    assert app.v.target == "codex" and "new codex conversation" in screen(app)
    app.enter(one.id)
    app.feed(["LEFT"])
    assert app.v.target == "codex"


def test_up_and_down_with_text_are_lines_and_history(app: _wintop.App) -> None:
    one = talk(app, "first words")
    app.feed(["UP"])
    assert app.v.buf == "first words" and app.v.target == one.id  # in a session: what was sent
    app.feed(["DOWN"])
    assert app.v.buf == ""
    app.feed(["LEFT"])
    app.feed([*"a", "\n", *"b"])
    app.feed(["UP"])
    assert app.v.buf == "a\nb" and app.v.pos == 1
    app.feed(["UP"])
    assert app.v.buf == "first words"
    app.feed(["DOWN"])
    assert app.v.buf == "a\nb" and app.v.sel == one.id  # what was in the box is not lost
    app.feed(["DOWN"])
    assert app.v.buf == "a\nb" and app.v.sel == one.id


def test_a_click_opens_and_folds(app: _wintop.App) -> None:
    for sid in SIDS:
        elsewhere(app, sid)
    app.feed(["DOWN"])
    screen(app)
    spots = {i: (y, x) for y, x, _, i in app.v.spots}
    fold = next(i for i in spots if _winboard.is_fold(i))
    y, x = spots[fold]
    before = len(rows(app))
    app.feed([f"CLICK {y} {x + 3}"])
    assert not app.v.chat and len(rows(app)) > before
    screen(app)
    want = f"main:{SIDS[1]}"
    y, x = next((y, x) for y, x, _, i in app.v.spots if i == want)
    assert SIDS and _winboard.is_fold(fold)
    app.feed([f"CLICK {y} {x}"])
    assert app.v.chat and app.v.target == want
    screen(app)
    app.feed([f"CLICK {y} {x}"])  # there is no list any more
    assert app.v.target == want
    app.feed(["LEFT"])
    app.feed(["CLICK 0 0"])
    assert not app.v.chat
    screen(app)
    title = next(s for s in app.v.spots if s[3] == want)  # the line with the title of the session opens it too
    app.feed([f"CLICK {title[0]} {title[1]}"])
    assert app.v.target == want


def test_half_typed_text_stays_with_its_session(app: _wintop.App) -> None:
    one = talk(app, "one")
    app.feed([*"half"])
    app.feed(["LEFT"])
    assert app.v.chat and app.v.pos == 3  # with text it is only the cursor
    app.enter("")
    assert app.v.buf == ""
    app.feed([*"other"])
    app.enter(one.id)
    assert (app.v.buf, app.v.pos) == ("half", 3)
    app.enter("")
    assert app.v.buf == "other"


def test_esc_interrupts_but_closes_a_list_first(app: _wintop.App) -> None:
    one = talk(app, "one")
    one.commands = {"compact": "shorter"}
    app.feed(["/"])
    assert app.completion()
    app.feed(["\x1b"])
    assert one.state == "running" and not app.completion()
    app.feed(["\x15"])
    app.feed(["LEFT"])
    assert one.state == "running"  # going back does not stop it
    app.feed(["\x1b"])
    assert one.state == "running"  # nor does Esc in the list
    app.enter(one.id)
    assert "[Esc] Interrupt" in screen(app)
    app.feed(["\x1b"])
    assert one.state != "running" and app.v.chat
    assert "[Esc] Interrupt" not in screen(app)


@pytest.mark.parametrize(
    ("what", "live", "want"),
    [
        ("runs", "", "may still run in another terminal"),
        ("ended", "the session is running in another process (pid 7)", "open in another terminal"),
        ("ended", "cannot tell whether the session runs elsewhere: x", "may still run"),
        ("other user", "", "another user"),
        ("codex", "", "only sessions of claude"),
        ("gone", "", "no longer listed"),
        ("helper", "the session is running in another process (pid 7)", "only its own session"),
    ],
)
def test_who_takes_no_text_says_why_and_nobody_else_gets_it(
    app: _wintop.App, monkeypatch: pytest.MonkeyPatch, what: str, live: str, want: str
) -> None:
    talk(app, "one").turn_done()
    app.enter("")
    monkeypatch.setattr(_wtrans, "live_elsewhere", lambda sid, own=(): live)
    more = {"other user": {"uid": 1 << 20}, "codex": {"source_tool": "codex"}}.get(what, {})
    row = elsewhere(app, SIDS[0], what != "runs", **more)
    if what == "helper":
        app.m.ingest({"session_id": SIDS[0], "uid": top._uid(), "ts": "2026-12-23T10:00:05.000Z", "event": "SubagentStart",
                      "agent_id": "a1", "agent_type": "Explore"})  # fmt: skip
        row = "a1"
    if what == "gone":
        row = "main:never"
    app.enter(row)
    for w in (80, 160):
        assert want in screen(app, 24, w).split("❯")[1].split("\n")[0]
    app.feed([*"hello", "\r"])
    assert "not sent" in app.v.msg and want in app.v.msg and app.v.buf == "hello"
    assert len(app.m.roots) == 1 and len(sent(app)) == 1 and app.v.target == row


def test_a_row_that_went_away_shows_no_other_session(app: _wintop.App) -> None:
    talk(app, "one")
    app.enter("")
    row = elsewhere(app, SIDS[0])
    app.enter(row)
    del app.m.rows[row]
    app._resume.clear()
    out = screen(app)
    assert "no longer listed" in out and "CLAUDE #1" not in out and app.selected() is None


def test_a_finished_session_goes_on_here(app: _wintop.App) -> None:
    row = elsewhere(app, SIDS[0])
    app.feed(["\r"])
    assert app.v.target == row and "sending resumes" in screen(app)
    app.feed([*"go on", "\r"])
    (conv,) = app.m.roots
    assert conv.sid == SIDS[0] and sent(app) == [(conv.id, "go on")] and app.v.target == conv.id and app.v.chat
    app.feed(["LEFT"])
    assert app.v.sel == conv.id


@pytest.mark.parametrize("team", ["limits", "elsewhere", "not valid"])
@pytest.mark.parametrize("role", ["builder", "researcher", "chief-of-staff", "my-own", ""])
@pytest.mark.parametrize("how", ["sends", "opens"])
def test_a_role_goes_on_here_with_its_limits_or_says_that_they_are_gone(app: _wintop.App, role: str, team: str, how: str) -> None:
    cfg = _wteam.defaults()
    cfg["researcher"]["prompt"] = "Look twice."
    if team == "elsewhere":
        cfg.update({k: _wteam.bound(cfg[k], "codex", "gpt-x") for k in ("builder", "researcher")})
    _wteam.save(cfg, None)
    if team == "not valid":
        Path(_wteam.path()).write_text("{")
    elsewhere(app, SIDS[0])
    t = _wtrans.Transcript(os.path.join(_wtrans.ROOT, "p", f"{SIDS[0]}.jsonl"))
    if role:
        t._record({"type": "agent-setting", "agentSetting": role, "sessionId": SIDS[0]})
    app.m.transcript = lambda job: t  # type: ignore[method-assign]
    app.feed(["\r"])
    held = team == "limits" and role in ("builder", "researcher")
    warned = role in _wteam.ROLES and not held
    args = _wteam.solo_args(cfg, role) if held else []
    assert (f"not the limits of a role from BINDING ({role})" in screen(app)) is warned and not app.m.roots
    assert ("with the tools of its role from BINDING" in screen(app)) is held
    if how == "opens":
        app.open_cli()
        assert app.open and app.open[0] == ["claude", "--resume", SIDS[0], *args]
        assert ("without the limits" in app.why) is warned
        return
    app.feed([*"go on", "\r"])
    (conv,) = app.m.roots
    assert conv.extra == args and conv.duty == (_wteam.duty(cfg, role) if held else None)


def test_a_sub_agent_says_that_its_parent_passes_it_on(app: _wintop.App) -> None:
    kid = talk(app, "one").kid("k1", role="coder", desc="cut the parser")
    app.enter(kid.id)
    head = screen(app).split("\n")[:2]
    assert head[0].startswith(" cut the parser · CLAUDE") and "through its parent, claude #1" in head[1]


@pytest.mark.parametrize("state", ["running", "done"])
def test_a_job_on_another_cli_is_only_read(app: _wintop.App, state: str) -> None:
    lead = talk(app, "one")
    lead.sid, lead.commands = SIDS[0], {"compact": ""}
    kid = lead.kid("t1", lead, "builder", "fix add")
    kid.backend = Driver("codex")
    if state == "done":
        kid.end()
        lead.turn_done()
    app.feed(["LEFT"])
    app.feed(["DOWN"])
    assert app.v.sel == kid.id
    app.feed(["\r"])
    out = screen(app)
    assert app.v.chat and app.v.target == kid.id and "CODEX" in out.split("\n")[0] and "@" not in out.split("❯ ")[1].split("\n")[0]
    assert out.count("codex does this job, and it takes one brief only") == 2 and "relay" not in out and "/open" not in out
    for text in ("hello", "/model", "/compact", "/model opus"):  # a command would open the CLI of the lead, or go to it
        app.feed(["\x15", *text, "\r"])
        assert app.v.msg.startswith("not sent: codex does this job") and app.v.buf == text
    app.feed(["\x15"])
    for k in (*"/open", "\r"):
        app.feed([k])
    assert "one brief" in app.v.msg and not app.open and not app._pending
    if state == "running":
        app.feed(["\x1b"])
        assert "only with the turn of its lead: /stop on the row of #1" in app.v.msg and lead.state == "running"
        lead.asks.append(Ask("r", kid, "builder", "{}", lambda allow, text: None))
        said = len(kid.items)
        app.feed(["\x1b"])  # not started yet: the request is denied, and no more is said to its lead
        assert not lead.asks and "denied by you" in kid.items[-1].text and len(kid.items) == said + 1 and "stopping" in app.v.msg
    assert sent(app) == [(lead.id, "one")] and app.m.roots == [lead] and not lead.waiting and app.v.target == kid.id
    app.feed(["LEFT"])
    assert not app.v.chat and app.v.sel == kid.id


def test_a_request_is_answered_only_in_its_session(app: _wintop.App) -> None:
    one = talk(app, "one")
    app.feed(["LEFT"])
    two = talk(app, "two")
    got: list[bool] = []
    one.ask(Ask("1", one, "Bash", "make", lambda allow, _: got.append(allow)))
    out = screen(app)
    assert "PERMISSION" not in out and "1 other needs you" in out.split("\n")[0]
    for key in ("DOWN", "\r", "\x04", "\x19"):  # in another session this is no answer
        app.feed([key])
    app.feed(["LEFT"])
    assert "needs you: allow Bash?" in screen(app)
    app.v.sel = two.id
    app.feed(["UP"])
    assert not got and app.v.sel == one.id
    app.feed(["\r"])
    assert not got and app.v.target == one.id and "PERMISSION" in screen(app)
    app.feed(["\r"])
    assert not got  # it has only just appeared
    app._entered = app._ask_at = 0.0
    app.feed(["\r"])
    assert got == [False]


def test_the_panels_get_no_keys_inside_a_session(app: _wintop.App) -> None:
    talk(app, "one")
    app.feed(["BACKTAB"])
    app.feed([*"123p"])
    assert app.hub.area == "input" and app.v.buf == "123p" and app.hub.tab == 0
