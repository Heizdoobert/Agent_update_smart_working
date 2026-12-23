"""The hub in every size and every terminal: nothing overlaps or is cut, and each key that is named works."""

from __future__ import annotations

import ast
import dataclasses
import datetime as dt
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_system.observe import _whub, _winboard, _wintop, _wintui, _wrole, chat, top
from agent_system.observe._winlive import Driver

SIZES = [(45, 160), (60, 200), (40, 120), (40, 119), (30, 100), (30, 90), (30, 89), (24, 80), (14, 60)]
SIZES += [(h, w) for h in (14, 15, 17, 21, 24, 33, 34, 46) for w in (60, 75, 89, 90, 119, 120, 150)]
WIDE = "修复聊天窗口的大小调整问题并检查所有终端 Sửa lỗi cửa sổ"
FRAME = set("─│╭╮╰╯")


class Fake(Driver):
    def __init__(self, name: str, why: str | None = None) -> None:
        super().__init__(name)
        self.why = why

    def interactive(self, sid: str) -> list[str]:
        return [self.name]


def job(n: int, state: str, kind: str = "builder", **more: Any) -> _wintop.Job:
    at = dt.datetime.now(dt.UTC) - dt.timedelta(hours=n * 9, minutes=7)
    row = {"started_at": at.isoformat(), "session_id": f"s{n}", "uid": "nobody"}
    more = {"description": f"task {n} {WIDE}", "now": f"running {WIDE}", "model": "claude-sonnet-5-6", **more}
    group = _wrole.TEAM[kind][0]
    return _wintop.Job(f"main:{n}", state, "x", row=row, role="coder", group=group, session=f"s{n}", began=1000.0 - n, tools=n, **more)


def crowd() -> list[_wintop.Job]:
    return [
        job(1, "running"),
        job(2, "running", "chief-of-staff", description="short", progress=(3, 7)),
        job(3, "running", "researcher", needs_you="permission to run git"),
        job(4, "done", "reviewer", result="all is well", new=True),
        job(5, "failed", result="it broke", new=True),
        *(job(n, "done", result="old result") for n in range(6, 13)),
        job(13, "idle", "engineering-lead", turn="your turn now", new=True),
        *(job(n, "running", "reviewer") for n in range(14, 20)),
    ]


@pytest.fixture(autouse=True)
def own_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path))


def make(tmp_path: Path, jobs: list[_wintop.Job]) -> _wintop.App:
    m = _wintop.Model([], {}, "")
    m.backends = {"claude": Fake("claude"), "codex": Fake("codex", "not on PATH")}
    m.poll()
    m.jobs = lambda only_run=False: list(jobs)  # type: ignore[assignment, misc, return-value]
    a = _wintop.App(m, str(tmp_path))
    for p in a.hub.scan.rows:
        p.ok, p.about = True, "1.2.3"
    a.hub.scan.gpu = 34
    return a


def drawn(a: _wintop.App, h: int, w: int) -> str:
    """The frame as text; every op is inside the window, and no text lies on another one."""
    ops, taken = a.draw(h, w), dict[tuple[int, int], str]()
    for y, x, text, _ in ops:
        assert 0 <= y < h and 0 <= x and x + chat.wid(text) <= w, (h, w, y, x, text)
        for ch in text:
            size = chat.wid(ch)
            for cell in range(x, x + size):
                under = taken.get((y, cell), " ")
                assert ch == under or under == " " or under in FRAME, ("overlap", h, w, y, x, text, under)
                taken[y, cell] = ch
            x += size
    row, col = a.v.cursor
    assert 0 <= row < h and 0 <= col < w
    return top.plain(ops, h, w)


def show(a: _wintop.App, area: str, view: str) -> None:
    if view == "chat":
        a.enter("main:1")
    elif a.v.chat:
        a.enter("")
    a.hub.area = area if view != "chat" else "input"
    a.hub.kanban = view == "kanban"
    a.hub.tab = {"diff": 1, "trace": 2}.get(view, 0)


@pytest.mark.parametrize("many", [False, True])
@pytest.mark.parametrize(("h", "w"), SIZES)
def test_nothing_overlaps_or_leaves_the_window(tmp_path: Path, h: int, w: int, many: bool) -> None:
    a = make(tmp_path, crowd() if many else crowd()[:2])
    for area in _whub.AREAS:
        for view in ("flow", "chat", "kanban", "diff", "trace"):
            for buf in ("", f"{WIDE} " * 9):
                show(a, area, view)
                a.v.buf, a.v.pos = buf, len(buf)
                out = drawn(a, h, w).split("\n")
                assert out[h - 1].strip()
                if view == "chat":
                    assert out[0].startswith(" task 1 ") and ("needs you" in out[0]) is many
                    continue
                assert out[0].startswith(" ⚡ AGENT HUB")
                assert (" 1 NEED YOU" if many else " 0 need you") in out[0]
                assert all(name in out[0] for name in ("CoS", "Lead", "Build", "QA"))
                assert out[h - 1].strip()


def test_too_small_says_so_at_any_size(tmp_path: Path) -> None:
    a = make(tmp_path, crowd())
    for h, w in ((13, 200), (40, 59), (1, 1), (0, 0), (5, 20)):
        assert all(y < h and x + chat.wid(text) <= w for y, x, text, _ in a.draw(h, w))


@pytest.mark.parametrize(("h", "w"), [(14, 60), (14, 100), (24, 80), (45, 160)])
def test_the_chosen_role_and_platform_are_visible(tmp_path: Path, h: int, w: int) -> None:
    a = make(tmp_path, [])
    for i, kind in enumerate(_whub.KINDS):
        a.hub.area, a.hub.role = "roles", i
        assert re.search(rf"[○◐✔] {_whub.SHORT[kind]} ", drawn(a, h, w))
    for i, p in enumerate(a.hub.scan.rows):
        a.hub.area, a.hub.platform = "platforms", i
        assert f"● {p.label}" in drawn(a, h, w)


@pytest.mark.parametrize(("h", "w"), SIZES)
def test_gauge_model_and_time_have_their_columns(tmp_path: Path, h: int, w: int) -> None:
    a = make(tmp_path, crowd())
    ends, models = set(), set()
    a.draw(h, w)
    ops = a.draw(h, w)
    for y, x, text, _ in ops:
        if re.fullmatch(r" sonnet\s*", text):
            models.add(x)
            ends |= {xx + chat.wid(t) for yy, xx, t, _ in ops if yy == y and re.fullmatch(r" +\d\S*[smh]", t)}
    assert len(models) == len(ends) == 1


def test_what_needs_you_comes_first_and_old_ones_are_folded(tmp_path: Path) -> None:
    a = make(tmp_path, crowd())
    out = drawn(a, 24, 80)
    assert out.index("RESEARCHER") < out.index("ENGINEER / BUILDER")
    assert "+ 7 old" in drawn(a, 60, 200) and "task 8" not in out


def test_one_sign_per_state_on_top_and_in_the_list(tmp_path: Path) -> None:
    out = drawn(make(tmp_path, crowd()), 45, 160)
    first = out.split("\n")[0]
    for kind, name, _ in _whub.PIPELINE:
        found = re.search(rf"{name} (\S)", first)
        assert found and re.search(rf"{re.escape(found[1])} {_whub.SHORT[kind]} .*\[Claude\]", out)


def test_the_note_about_the_filter_is_only_where_it_filters(tmp_path: Path) -> None:
    a = make(tmp_path, crowd())
    a.hub.only = True
    for view, there in (("flow", True), ("kanban", True), ("diff", False), ("trace", False)):
        show(a, "centre", view)
        assert ("only Builder, [0] shows all" in drawn(a, 45, 160)) is there
    show(a, "input", "flow")
    assert "only Builder" in (out := drawn(a, 45, 160)) and "[0]" not in out


# -- keys --

SEQ = {"↑↓": "DOWN", "←": "LEFT", "Enter": "\r", "Esc": "\x1b", "Tab": "\t", "Space": " ", "⇧Tab": "BACKTAB", "^R": "\x12", "1-3": "3"}
DOES: dict[str, Callable[[_wintop.App], Any]] = {
    "[↑↓] Choose": lambda a: a.v.sel is not None and not a.v.chat,
    "[←] Back to Flow": lambda a: not a.v.chat and not a.hub.tab,
    "[↑↓] Scroll": lambda a: a.v.scroll >= 0 and a.v.chat,
    "[Esc] Type": lambda a: a.hub.area == "input",
    "[Esc] Close Kanban": lambda a: not a.hub.kanban,
    "[^R] Binding": lambda a: a.hub.area == "binding",
    "[⇧Tab] Panels": lambda a: a.hub.area == "platforms",
    "[⇧Tab] Panels, then": lambda a: a.hub.area == "platforms",
    "[⇧Tab] Roles": lambda a: a.hub.area == "roles",
    "[⇧Tab] Centre": lambda a: a.hub.area == "centre",
    "[⇧Tab] Binding": lambda a: a.hub.area == "binding",
    "[⇧Tab] Text": lambda a: a.hub.area == "input",
    "[Enter] Open it": lambda a: a.open and a.m.roots[0].backend.name == "claude",
    "[Enter] Only its jobs": lambda a: a.hub.only,
    "[Enter] All jobs": lambda a: not a.hub.only,
    "[Enter] Open": lambda a: a.v.chat and a.hub.area == "input" and not a.hub.kanban and not a.hub.tab,
    "[Space] On/off": lambda a: not a.hub.cfg["builder"]["active"],
    "[1-3] View": lambda a: a.hub.tab == 2 and not a.hub.kanban,
    "[P] Auto-Bind": lambda a: "recommended" in a.v.msg,
    "[A] +Platform": lambda a: "looking for platforms" in a.v.msg,
    "[Tab] Kanban": lambda a: a.hub.kanban,
    "[S] Start team": lambda a: "with the team" in a.v.msg,
}


@pytest.mark.parametrize("only", [False, True])
@pytest.mark.parametrize("view", ["flow", "chat", "kanban", "diff"])
@pytest.mark.parametrize("area", _whub.AREAS)
@pytest.mark.parametrize(("h", "w"), [(24, 80), (30, 100), (45, 160), (60, 200)])
def test_every_key_in_the_status_line_does_what_it_says(tmp_path: Path, h: int, w: int, area: str, view: str, only: bool) -> None:
    def fresh() -> _wintop.App:
        a = make(tmp_path, crowd())
        show(a, area, view)
        a.hub.only = only
        a.v.auto = "main:1"
        a.draw(h, w)
        return a

    line = drawn(fresh(), h, w).split("\n")[h - 1]
    hints = [x.strip() for x in re.findall(r"\[[^\]]+\] [^\[│]+", line)]
    assert hints and any(x.startswith("[←]" if view == "chat" else "[⇧Tab]") for x in hints)
    for hint in hints:
        a, key = fresh(), hint[1 : hint.index("]")]
        if any(x.endswith("then") for x in hints[: hints.index(hint)]):
            a.feed(["BACKTAB"])
        a.feed([SEQ.get(key, key.lower())])
        assert DOES[hint](a), hint


def test_no_keys_of_panels_while_something_else_has_them(tmp_path: Path) -> None:
    a = make(tmp_path, crowd())
    a.feed(["\x0b"])
    out = drawn(a, 45, 160)
    assert a.picker and "[⇧Tab]" not in out and "type a message" not in out and "^C stop" not in out


def test_kanban_arrows_enter_and_columns(tmp_path: Path) -> None:
    jobs = crowd()
    a = make(tmp_path, jobs)
    show(a, "centre", "kanban")
    a.v.sel = "main:1"
    seen = []
    for key in ("RIGHT", "RIGHT", "RIGHT", "DOWN", "LEFT", "LEFT", "LEFT", "LEFT"):
        a.feed([key])
        at = a.selected()
        assert at and f"task {at.id[5:]} " in drawn(a, 24, 80) or at and at.description == "short"
        seen.append([at in column for column in _whub.lanes(jobs)].index(True))
    assert seen == [2, 3, 3, 3, 2, 1, 0, 0]
    a.feed(["RIGHT"])
    a.feed(["\r"])
    assert not a.hub.kanban and a.v.chat and a.hub.area == "input"
    b = make(tmp_path, [job(1, "running"), job(2, "done")])
    show(b, "centre", "kanban")
    head = next(ln for ln in drawn(b, 24, 80).split("\n") if "WAITING" in ln)
    cols = [len(x) for x in head.strip("│").split("│")]
    assert cols[0] < 14 and cols[2] < 14 and min(cols[1], cols[3]) >= 24


def test_no_start_is_offered_without_claude(tmp_path: Path) -> None:
    a = make(tmp_path, crowd())
    a.hub.area = "binding"
    assert drawn(a, 45, 160).count("[S] Start") == 2
    a.m.backends["claude"].why = "not on PATH"
    assert "[S] Start" not in drawn(a, 45, 160) and "[Space] on/off" in drawn(a, 45, 160)
    a.feed(["s"])
    assert "not on PATH" in a.v.msg and not a.choice.get("claude")


def test_only_the_names_of_the_team_are_shown(tmp_path: Path) -> None:
    jobs = [*crowd()[:5], dataclasses.replace(job(6, "running", description="mix"), role="data-wrangler", group="other")]
    a = make(tmp_path, jobs)
    for tree in (False, True):
        a.tree = tree
        for view in ("flow", "chat", "kanban", "trace"):
            show(a, "centre", view)
            for j, name in zip(
                jobs, ("Engineer / Builder", "Chief of Staff", "Researcher", "Independent Reviewer", "", "other"), strict=True
            ):
                a.v.sel = j.id
                if view == "chat":
                    a.enter(j.id)
                text = drawn(a, 45, 160)
                assert "coder" not in text and "wrangler" not in text, (tree, view)
                assert view != "chat" or f" · {name}" in text
                assert view != "kanban" or all(
                    re.search(rf"[◐◈✔✖] {s} ", text) for s in ("Builder", "CoS", "Researcher", "QA Reviewer", "other")
                )
                assert view != "flow" or not tree or "other: mix" in text


# -- terminals --


def test_ascii_has_a_sign_for_every_one_of_ours(tmp_path: Path) -> None:
    folder = Path(_whub.__file__).parent
    names = ("_whub", "_winboard", "_wintop", "_wteam", "_wrole", "_winlive", "_wclaude", "_wcodex", "_wopencode", "_wplaybook", "_wtrans")
    for name in names:
        tree = ast.parse((folder / f"{name}.py").read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and not node.value.isascii():
                assert node.value.translate(_whub.ASCII).isascii(), (name, node.lineno, node.value)
    for sign, instead in _whub.ASCII.items():
        assert chat.wid(chr(sign)) == len(str(instead)), chr(sign)
    jobs = [
        job(n, s, description=f"task {n}", now="at work", needs_you="ok?" if n == 3 else "")
        for n, s in enumerate(("running", "done", "failed", "idle"))
    ]
    a = make(tmp_path, jobs)
    a.ascii = True
    for area in _whub.AREAS:
        for view in ("flow", "chat", "kanban", "diff", "trace"):
            show(a, area, view)
            assert drawn_ascii(a), (area, view)


def drawn_ascii(a: _wintop.App) -> bool:
    return all(text.isascii() for h, w in ((24, 80), (45, 160)) for _, _, text, _ in a.draw(h, w))


class Curses:
    """What `_wintui.theme` asks; an attribute is a set of bits, a pair is above them."""

    error = Exception
    A_BOLD, A_DIM, A_REVERSE = 1, 2, 4
    COLOR_BLACK, COLOR_RED, COLOR_GREEN, COLOR_YELLOW, COLOR_BLUE, COLOR_MAGENTA, COLOR_CYAN, COLOR_WHITE = range(8)

    def __init__(self, colours: int) -> None:
        self.COLORS, self.COLOR_PAIRS = colours, 64 if colours == 8 else 32767
        self.pairs: dict[int, tuple[int, int]] = {}

    def has_colors(self) -> bool:
        return self.COLORS > 0

    def can_change_color(self) -> bool:
        return False

    def init_pair(self, n: int, fg: int, bg: int) -> None:
        assert 0 < n < self.COLOR_PAIRS
        self.pairs[n] = fg, bg

    def color_pair(self, n: int) -> int:
        return n << 8


@pytest.mark.parametrize("colours", [0, 8, 256, 1 << 24])
def test_selection_focus_and_every_style_in_any_terminal(tmp_path: Path, colours: int) -> None:
    curses = Curses(colours)
    st = _wintui.theme(curses)
    assert len({st["base_row"], st[""]}) == len({st["base_sel"], st[""]}) == len({st["cyan"], st["border"]}) == 2
    if not colours:
        assert st["base_row"] & curses.A_REVERSE and st["_sel"] & curses.A_REVERSE and st["cyan"] & curses.A_BOLD
    assert all(fg != bg for fg, bg in curses.pairs.values())
    a = make(tmp_path, crowd())
    for area in _whub.AREAS:
        for view in ("flow", "chat", "kanban", "diff", "trace"):
            show(a, area, view)
            for *_, style in a.draw(45, 160):
                assert style in st, style


def test_a_long_time_keeps_its_column() -> None:
    assert {len(_winboard._ago(s)) <= 6 for s in (0, 59, 3599, 359_999, 360_000, 8_000_000)} == {True}
