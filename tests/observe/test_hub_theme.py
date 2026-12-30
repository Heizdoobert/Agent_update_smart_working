"""WCAG contrast of the hub's colours."""

from __future__ import annotations

import itertools
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_hub_sizes import Curses, crowd, job, make, own_config  # noqa: F401  (own_config is a fixture)

from agent_system.observe import _whub, _winboard, _winlive, _wintop, _wintui, _wrole, chat


def _light(rgb: int) -> float:
    parts = [(rgb >> shift & 255) / 255 for shift in (16, 8, 0)]
    r, g, b = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _ratio(a: str, b: str) -> float:
    low, high = sorted((_light(_wintui.PALETTE[a]), _light(_wintui.PALETTE[b])))
    return (high + 0.05) / (low + 0.05)


def _theme(colours: int = 1 << 24) -> tuple[dict[str, int], dict[int, tuple[int, int]]]:
    """The styles on a terminal of so many colours (by default one that takes RGB values), and the colours of every pair; an attribute is the pair number."""
    pairs: dict[int, tuple[int, int]] = {}
    curses = SimpleNamespace(
        COLORS=colours,
        A_BOLD=1 << 30,
        has_colors=lambda: True,
        init_pair=lambda n, fg, bg: pairs.__setitem__(n, (fg, bg)),
        color_pair=lambda n: n,
    )
    return _wintui.theme(curses), pairs


def test_styles() -> None:
    st, pairs = _theme()
    colours = {name: pairs[a & ~(1 << 30)] for name, a in st.items()}
    p = _wintui.PALETTE
    for name in ("comment_row", "comment_bar", "commentb_row", "comment_sel"):
        assert colours[name] == (p["comment"], p["sel" if name.endswith("sel") else "line"]), name
    assert colours["gold_chip"] == (p["bg"], p["gold"]) and colours["code"] == (p["fg"], p["line"])
    assert colours["comment"] == colours["dim"] == (p["comment"], p["bg"])
    assert colours["active"] == (p["fg"], p["bg"]) and bool(st["active"] & 1 << 30) == (sys.platform != "win32")  # no bold there: it is another colour


@pytest.mark.parametrize("colours", [8, 256])
def test_labels_are_bold_only_with_enough_colours(colours: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    st = _wintui.theme(Curses(colours))
    assert {bool(a & Curses.A_BOLD) for name, a in st.items() if "_chip" in name} == {colours >= 256}


def test_each_role_has_a_colour_of_its_own() -> None:
    colours = [_wintui.PALETTE[_wintui.ROLE[name]] for name, _ in _wrole.TEAM.values()]
    assert len(set(colours)) == len(colours) and _wintui.PALETTE[_wintui.NEEDS] not in colours


@pytest.mark.parametrize(
    ("msg", "asks"),
    [
        ("claude #2 needs you", True),
        ("claude #2 needs you (+1 more)", True),
        ("a request waits: answer it first", True),
        ("a request came up: look at it first", True),
        ("not merged: a session waits for your permission first", True),
        (_wintop.NEEDS_YOU, True),
        ("Brief B-1 was not received: it is paused, send it on or take it back", True),
        ("Brief B-1 is paused, the CoS failed: send it on or take it back at Supervisor one", True),
        ("not changed: a brief waits for the CoS: send it or take it back", True),
        ("Fix the needs you label: finished", False),
        ("error: nothing needs you here", False),
    ],
)
def test_the_status_line_is_yellow_only_to_ask(tmp_path: Path, msg: str, asks: bool) -> None:
    a = make(tmp_path, [])
    a.v.msg = msg
    said = [style for y, _, text, style in a.draw(30, 160) if y == 29 and text == msg]
    assert said == [_wintui.NEEDS if asks else "yel"]


def test_of_all_news_the_one_that_needs_you_is_shown(tmp_path: Path) -> None:
    a = make(tmp_path, [])
    a._news = lambda: ["task: finished", "claude #2 needs you"]  # type: ignore[method-assign]
    a._waited = 0.0
    a.pump()
    assert a.v.msg == "claude #2 needs you (+1 more)"


@pytest.mark.parametrize("w", [80, 120])
def test_the_title_is_whole_where_curses_holds_a_wide_sign_in_one_cell(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, w: int) -> None:
    """PDCurses (Windows) writes the cells of one attribute in one go, the console moves two columns for the ⚡."""
    with monkeypatch.context() as windows:
        windows.setattr(sys, "platform", "win32")  # no bold with 256 colours: it is another colour there
        st = _wintui.theme(Curses(256))
    cells = [(" ", st[""])] * w
    for y, x, text, style in make(tmp_path, []).draw(30, w):
        if y == 0:
            cells[x : x + len(text)] = [(ch, st[style]) for ch in text]
    screen = [" "] * (w + 8)
    for _, run in itertools.groupby(enumerate(cells), key=lambda cell: cell[1][1]):
        at = -1
        for x, (ch, _) in run:
            at = x if at < 0 else at
            screen[at] = ch
            at += chat.wid(ch)
    assert "AGENT HUB" in "".join(screen)


def _xterm(n: int) -> int:
    """The RGB value of a fixed colour of the 256-colour table."""
    if n >= 232:
        return (8 + 10 * (n - 232)) * 0x10101
    level = (0, 95, 135, 175, 215, 255)
    n -= 16
    return level[n // 36] << 16 | level[n // 6 % 6] << 8 | level[n % 6]


@pytest.mark.parametrize("colours", [256, 1 << 24])
def test_contrast(colours: int, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every text the theme can draw, chips, selected rows and the question box too; frames are lines, not text."""
    monkeypatch.setattr(sys, "platform", "linux")
    st, pairs = _theme(colours)
    assert len(pairs) < 96  # `child_colours` has the pairs from 96 up
    for name, attribute in st.items():
        if name.split("_")[0] in ("dark", "border"):
            continue
        fg, bg = (_xterm(c) if colours == 256 else c for c in pairs[attribute & ~(1 << 30)])
        low, high = sorted((_light(fg), _light(bg)))
        assert (high + 0.05) / (low + 0.05) >= 4.5, name


def test_a_role_has_one_colour(tmp_path: Path) -> None:
    for kind, _, colour in _whub.PIPELINE:
        assert _wintui.ROLE[_wrole.TEAM[kind][0]] == _wintui.ROLE[_wrole.SHORT[kind]] == colour
    a = make(tmp_path, crowd())
    names = {n.upper(): c for n, c in _wintui.ROLE.items()}
    seen = set()
    for kanban in (False, True):
        a.hub.kanban = kanban
        for _, _, text, style in a.draw(45, 160):
            if colour := names.get(text.strip().upper()):
                assert style.split("_")[0].removesuffix("b") in (colour, "comment"), (text, style)  # "comment": off
                seen.add(colour)
    assert len(seen) >= 4, seen


def test_a_state_has_one_colour() -> None:
    """Busy light blue, done green, failed red, waiting for the user yellow."""
    st, pairs = _theme()
    p = _wintui.PALETTE
    four = (_wintui.BUSY, _wintui.GOOD, _wintui.BAD, _wintui.NEEDS)
    assert [pairs[st[s] & ~(1 << 30)][0] for s in four] == [p["run"], p["green"], p["red"], p["gold"]]
    signs = [_whub.SIGNS[s][1] for s in ("running", "done", "failed", "needs")]
    assert tuple(signs) == four
    assert tuple(s for _, s in _whub.LANES[1:]) == (_wintui.BUSY, _wintui.NEEDS, _wintui.GOOD)
    job = {"needs_you": "", "alert": "", "quiet": None, "turn": ""}
    for state, want in zip(("running", "done", "failed"), four, strict=False):
        assert _winboard._sign(SimpleNamespace(**job, state=state))[1] == want
    assert _winboard._sign(SimpleNamespace(**job | {"needs_you": "answer"}, state="running"))[1] == _wintui.NEEDS
    for status, want in (("run", _wintui.BUSY), ("ok", _wintui.GOOD), ("fail", "fail"), ("denied", "fail")):
        assert chat.Item("tool", name="Bash", status=status).lines(80, False)[0][0][1] == want, status


def _job(state: str, group: str = "", **more: object) -> SimpleNamespace:
    return SimpleNamespace(**{"state": state, "group": group, "alert": "", "needs_you": ""} | more)


def test_done_is_green_only_when_nothing_went_wrong() -> None:
    assert _winboard.done_colour([_job("done"), _job("running")]) == "green"
    for bad in (_job("failed"), _job("stopped"), _job("done", alert="PUSHBACK_ALERT")):
        assert _winboard.done_colour([_job("done"), bad]) == "comment", bad


def test_the_marks_of_parts_and_steps() -> None:
    assert _winboard._MARKS["done"][1] == "green"
    app = SimpleNamespace(timing=lambda item: ("", None))
    for status, mark, want in (("ok", "greenb", "green"), ("fail", "redb", "red"), ("run", "runb", "run"), ("denied", "orangeb", "orange")):
        line = _winboard._step(app, chat.Item("tool", name="Bash", status=status), 80)
        assert (line[0 if len(line) < 4 else 1][1], line[-1][1]) == (mark, want), status


def _said(canvas: _winboard._Canvas, part: str) -> set[str]:
    return {style for _, _, text, style in canvas.ops if part in text}


def test_the_done_count_of_a_role(tmp_path: Path) -> None:
    jobs = [job(n, "done") for n in (1, 2)]
    a = make(tmp_path, jobs)

    def count() -> set[str]:
        rows = _winboard._role_rows(a, jobs, None)
        return {style for row in rows for text, style in row.text if text.endswith(" done")}

    assert count() == {"green"}
    jobs.append(job(3, "failed"))
    assert count() == {"comment"}


@pytest.mark.parametrize(("state", "want"), [("failed", "red"), ("done", "green"), ("running", "run")])
def test_the_supervisor_above_the_middle(tmp_path: Path, state: str, want: str) -> None:
    a = make(tmp_path, [])
    sup = a.supervisor()
    assert sup
    sup.state, a.hub.sup_shown = state, False
    canvas = _winboard._Canvas(30, 120)
    _whub._supervisor(canvas, a, [], (0, 0, 20, 100))
    assert _said(canvas, "✖ failed" if state == "failed" else f"#{sup.n} {state}") == {want}


def test_whether_the_chief_has_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cases = {
        ("received", "received"): "green",
        ("sent", "on its way"): "run",
        ("waiting", "waiting, none in this folder: /start, playbook team"): "gold",
        ("waiting", "waiting, now"): "comment",
        ("role", "went to the role"): "comment",
        ("no", "not sent, stopped by you"): "comment",
    }
    a = make(tmp_path, [])
    lines: list[chat.Line] = []
    monkeypatch.setattr(_whub, "_lines", lambda c, hub, said, r: lines.extend(said))
    for (chief, words), want in cases.items():
        run = SimpleNamespace(needs="", state="done", role="builder", platform="claude", model="opus", ended=2.0, began=1.0)
        run.__dict__.update(folder="/w", title="t", result="", chief=chief)
        a.m.pool = SimpleNamespace(auto={}, why="", shown=lambda cwd, run=run: [run], chief=lambda app, r, words=words: words)
        lines.clear()
        _whub._pool(_winboard._Canvas(30, 120), a, None, (0, 0, 20, 100))
        assert [style for line in lines for text, style in line if text == words] == [want], words


@pytest.mark.parametrize(
    ("state", "quiet", "want"), [("running", None, "run"), ("running", 700.0, "purple"), ("stopped", None, "purple"), ("done", None, "green")]
)
def test_the_bar_above_a_conversation(state: str, quiet: float | None, want: str) -> None:
    part = SimpleNamespace(state="done", title="t", role="", detail="", secs=None)
    app = SimpleNamespace(progress=lambda job: ("tasks", [part]), v=SimpleNamespace(tick=0))
    doing = _job(state, progress=(1, 3), quiet=quiet, step="", turn="", tools=1, used=0)
    canvas = _winboard._Canvas(30, 120)
    _winboard._progress(canvas, app, doing, 0, 0, 100, 10)
    assert _said(canvas, "  tasks") == {"bold"} and _said(canvas, "%") == {want}


def _lead(tmp_path: Path, **more: object) -> tuple[_wintop.App, _winlive.Live]:
    """A Supervisor whose turn has ended."""
    a = make(tmp_path, [])
    sup = a.supervisor()
    assert sup
    sup.state = "done"
    for name, value in more.items():
        setattr(sup, name, value)
    return a, sup


@pytest.mark.parametrize("more", [{"kids": {"k": SimpleNamespace(state="running")}}, {"owed": True}], ids=["helpers", "owed"])
def test_a_busy_lead_is_not_done(tmp_path: Path, more: dict[str, object]) -> None:
    a, sup = _lead(tmp_path, **more)
    canvas = _winboard._Canvas(30, 120)
    _whub._supervisor(canvas, a, [], (0, 0, 20, 100))
    assert _said(canvas, f"#{sup.n} running") == {_wintui.BUSY} and not _said(canvas, f"#{sup.n} done")
    canvas = _winboard._Canvas(40, 120)
    _whub._sup_row(canvas, a.hub, (0, 0, 20, 40), 0, [])
    assert _said(canvas, "working") == {f"{_wintui.BUSY}_chip"} and not _said(canvas, "idle")


def test_the_note_of_a_turn_that_ended_while_helpers_run(tmp_path: Path) -> None:
    for kids, words, want in (({"k": SimpleNamespace(state="running")}, "TURN ENDED, 1 helper still running", _wintui.BUSY), ({}, "DONE", "dim")):
        _, sup = _lead(tmp_path, kids=kids, state="running", emit=lambda *a: None)
        sup.finish("done")
        note = sup.items[-1]
        assert words in note.text and note.lines(80, False)[0][0][1] == want


def test_stopped_and_permission_at_the_end_of_a_turn() -> None:
    for state, want in (("stopped", "dim"), ("permission", "fail")):
        conv = chat.Conv(1, SimpleNamespace(name="claude"), "/w", [], lambda *a: None)  # type: ignore[arg-type]
        conv.finish(state)
        note = next(i for i in conv.items if state.upper() in i.text)
        assert note.lines(80, False)[0][0][1] == want, state
    assert _winboard._sign(_job("stopped", quiet=None))[1:] == ("comment", "stopped")


def test_a_pushback_of_a_busy_lead_is_red() -> None:
    j = _job("running", group=_wrole.TEAM["builder"][0], alert="PUSHBACK_ALERT\nno", new=True, quiet=None, turn="")
    assert _winboard._sign(j) == ("!", _wintui.BAD, "pushback")
    assert _whub.SIGNS[_whub.state_of("builder", [j])][1] == _wintui.BAD
    assert _whub.lanes([j])[2] == [j]  # NEEDS YOU, not RUNNING


def test_the_row_of_a_lead_whose_turn_ended_while_a_helper_runs(tmp_path: Path) -> None:
    a, sup = _lead(tmp_path)
    sup.kids["k"] = _winlive.Kid(sup, "k", sup, "coder", "helper")
    j = a.m._conv_job(sup, time.monotonic())
    assert _winboard._sign(j) == ("*", _wintui.BUSY, "running") and j.now.startswith("turn ended, 1 helper still running")
    canvas = _winboard._Canvas(30, 120)
    row = _winboard.Row(j.id, j)
    _winboard._job_lines(canvas, 0, 0, 118, 2, row, False, 0)
    assert _said(canvas, "turn ended") == {""}
