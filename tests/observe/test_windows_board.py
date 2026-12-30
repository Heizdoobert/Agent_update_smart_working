"""The one-window dashboard drawn from fake jobs: layout, clipping, folding, panels, picker, input box."""

from __future__ import annotations

import dataclasses
import json
import re
import time
import unicodedata
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_system.observe import _wbar, _whub, chat, top
from agent_system.observe import _winboard as wb

SIZES = [(14, 60), (24, 80), (30, 100), (50, 160), (90, 300)]
NAMES = ("green", "orange", "purple", "cyan", "red", "comment", "gold")
GATE = {n + "_gate" for n in ("", "bold", "comment", "gold", "goldb", "green", "red", "base")}
SEL = {n + "_sel" for n in ("", "bold", "comment", "green", "purple", "cyan", "gold", "orange", "red", "base")}
STYLES = (
    {
        k + s
        for k in ("", "dim", "dark", "border", "bold", "pink", "pinkb", "yel", "hi", "fail", "code", *NAMES, *(n + "b" for n in NAMES))
        for s in ("", "_row", "_bar")
    }
    | {"badge", "tab", "base_row", "base_bar"}
    | GATE
    | SEL
)
WHO = "@claude#1"


@pytest.fixture(autouse=True)
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))  # not the team of whoever runs the tests


@dataclasses.dataclass
class Job:
    id: str
    depth: int = 0
    role: str = ""
    model: str = "opus"
    state: str = "running"
    description: str = ""
    now: str = ""
    quiet: float | None = None
    result: str = ""
    new: bool = False
    needs_you: str = ""
    step: str = ""
    conv: chat.Conv | None = None
    row: Any = None
    secs: float = 720.0
    platform: str = "claude"
    old: bool = False
    active: float = 0.0


class App:
    pane: Any = None
    pane_job = pane_hint = last_sup = ""
    team: Any = None
    confirm: Any = None
    focus = ascii = help = False

    def __init__(self, jobs: list[Job], items: list[chat.Item] | None = None) -> None:
        self.v = top.View(cwd="D:\\work\\chat")
        self._jobs, self._items = jobs, items or []
        self.page = 10
        self.panel_scroll = 0
        self.comp_row = 0
        self.commands: list[tuple[str, str]] = []
        self.drawn: list[tuple[int, int, int]] = []
        self.steps_view = self.show_done = False
        self.tree = True  # most tests are about the view by parent
        self.opened: set[str] = set()
        self.picker: wb.Picker | None = None
        self.ask: wb.Panel | None = None
        self.waiting = ""
        self.parts: list[wb.Part] = []
        self.m = SimpleNamespace(loaded=True, backends={"claude": SimpleNamespace(why=None)}, transcript=lambda job: None, roots=[])
        self.m.pool = SimpleNamespace(waits_of=lambda sup: [])  # no approved brief waits
        self.m.info = {j.id: {"cwd": self.v.cwd} for j in jobs}  # the top line counts only the work of its folder
        self.hub = _whub.Hub(self)
        self.bar = _wbar.Bar(self)

    def jobs(self) -> list[Job]:
        return self._jobs

    def older(self) -> str:
        return ""

    def everyone(self) -> list[Job]:
        return self._jobs

    def selected(self) -> Job | None:
        return cast("Job | None", wb.selected(self._jobs, self.v))

    def refusal(self, job_id: str) -> str:
        return ""

    def aimed(self) -> str:
        return ""

    def _in_supervisor(self) -> None:
        return None

    def folder(self, job: Job) -> str:
        return ""

    def context(self, job: Job) -> tuple[int, int] | None:
        return None

    def short_target(self) -> str:
        return WHO

    def items(self, job: Job) -> list[chat.Item]:
        return self._items

    def note(self, job: Job) -> str:
        return "view only" if job.platform == "opencode" else ""

    def meta(self, job: Job) -> list[tuple[str, str]]:
        return [("folder", "D:\\work\\chat"), ("session", "abc-123")]

    def timing(self, item: chat.Item) -> tuple[str, float | None]:
        return "14:02:11", 1.25

    def panel(self) -> wb.Panel | None:
        return self.ask

    def progress(self, job: Job) -> tuple[str, list[wb.Part]]:
        return "tasks", self.parts

    def panel_drawn(self, first: int, stop: int, total: int, width: int) -> None:
        self.drawn.append((first, stop, total))

    def completion(self) -> list[tuple[str, str]]:
        return self.commands

    def header(self) -> str:
        return "claude #1 · opus · D:\\work\\chat"

    def queued(self) -> str:
        return self.waiting

    def cost(self) -> float | None:
        return 0.84


def tool(name: str, key: str, value: str, status: str = "ok", out: str = "fine") -> chat.Item:
    return chat.Item("tool", out, f"{name}-{value}", name, json.dumps({key: value}, indent=1), status)


def jobs() -> list[Job]:
    return [
        Job("a", 0, "orchestrator", "opus", description="Fix chat resize", now="waiting for 2 helpers"),
        Job("b", 1, "coder", "sonnet", description="small win", now="editing chat.py", secs=240),
        Job("c", 1, "tester", "sonnet", description="60x14", now="install package", needs_you="install package"),
        Job("d", 0, "", "opencode", description="Find slow queries", now="searching 'JOIN'", quiet=660, platform="opencode"),
        Job("e", 0, "", "haiku", "done", "Check doc links", result="4 dead links", new=True, secs=180),
        Job("f", 0, state="done", description="Old finished job"),
    ]


def talk() -> list[chat.Item]:
    return [
        chat.Item("user", "Make the chat usable at 60x14."),
        chat.Item("text", "I split this in two. The coder shrinks the list first, the tester then checks the real console."),
        tool("Read", "file_path", "D:\\work\\chat\\chat.py"),
        tool("Read", "file_path", "D:\\work\\chat\\top.py"),
        tool("Bash", "command", "pytest -q tests/observe"),
        chat.Item("text", "The input line was cut off below 20 rows. That is **fixed**; the tester is checking it now."),
    ]


def session(jobs: list[Job], items: list[chat.Item]) -> App:
    app = App(jobs, items)
    app.v.chat = True
    return app


def draw(app: App, h: int, w: int) -> list[Any]:
    return _whub.draw(app, h, w)


def middle(out: str, w: int) -> str:
    """The middle panel alone, without the row of its tabs."""
    x, width, _ = wb.columns(w)
    return "\n".join(ln.ljust(w)[x + 2 : x + width - 2].rstrip() for ln in out.split("\n")[5:-5])


def render(app: App, h: int, w: int) -> str:
    ops = draw(app, h, w)
    for y, x, text, style in ops:
        assert 0 <= y < h and x >= 0 and x + chat.wid(text) <= w, (y, x, text)
        assert not any(unicodedata.category(ch).startswith("C") for ch in text), repr(text)
        assert style in STYLES, style
    cells: set[tuple[int, int]] = set()
    for y, x, text, style in ops:
        if not style.startswith("base") and not (text[0] in "╭╰" or set(text) == {"─"}):  # titles sit on borders
            got = {(y, i) for i in range(x, x + chat.wid(text))}
            assert not got & cells, ("drawn twice", y, x, text)
            cells |= got
    cy, cx = app.v.cursor
    assert 0 <= cy < h and 0 <= cx < w
    return top.plain(ops, h, w)


@pytest.mark.parametrize(("h", "w"), SIZES)
def test_every_size_is_filled_and_nothing_passes_the_edge(h: int, w: int) -> None:
    app = App(jobs(), talk())
    app.v.sel = "a"
    out = render(app, h, w)
    rows = out.split("\n")[:-1]
    assert len(rows) == h
    assert rows[0].startswith(" ⚡ AGENT HUB") and re.search(r"\b1 needs? you", rows[0], re.I) and ("$0.84" in rows[0] or w < 80)
    signs = [wb._sign(j)[0] for j in jobs()]  # a quiet agent is not counted as running too
    assert f" {signs.count('*')} running" in out or h < 24  # there is no row for the tabs then
    assert "Claude: Ready" in rows[-1] or ("Tab]" in rows[-1] and w < 80)  # the keys go before it
    if h >= wb.BAR:
        assert "ctx -" in rows[-2] and "5h -" in rows[-2] and "mode -" in rows[-2]
        del rows[-2]
    assert rows[-2].startswith("╰─") and rows[-2].endswith("╯") and chat.wid(rows[-2]) == w and "/ for commands" in rows[-2]
    top_row = next(r for r in reversed(rows) if r.startswith("╭"))
    assert top_row.endswith("╮") and "claude #1 · opus" in top_row and chat.wid(top_row) == w and "? for shortcuts" in rows[-2]
    assert "CoS: Fix" in out and ("needs" in middle(out, w) or "◈ QA Reviewer" in middle(out, w))
    assert "you > Make" not in out and "[chat]" not in out  # no conversation beside the list
    app.v.chat = True
    out = render(app, h, w)
    rows = out.split("\n")[:-1]
    assert rows[0].startswith(" Fix ") and "CLAUDE · " in rows[0] and "1 other needs you" in rows[0] and "TEAM ROLES" not in out
    assert "The input line was cut off" in out and "[chat]" in out and "[←] Back to Flow" in rows[-1]
    assert (h < 24) or ("you > Make the chat" in out and "read 2 files, ran tests" in out)


@pytest.mark.parametrize(("h", "w"), [(13, 60), (14, 59), (1, 1), (0, 0), (5, 200)])
def test_too_small_keeps_the_cursor_inside(h: int, w: int) -> None:
    app = App(jobs())
    app.v.cursor = (50, 100)
    ops = draw(app, h, w)
    assert app.v.cursor == (0, 0) and app.hub.small and len(ops) == bool(h)


@pytest.mark.parametrize(("h", "w"), SIZES)
def test_long_and_wide_text(h: int, w: int) -> None:
    long = "漢字テスト e\u0301 " * 60 + "x" * 500 + "\x1b[31mred\x1b[0m\x07\u202e"
    every = [Job(f"j{i}", min(i, 6), long, long, description=long, now=long, result=long, needs_you=long if i == 2 else "")
             for i in range(12)]  # fmt: skip
    app = App(every, [chat.Item("user", long), chat.Item("text", long), tool("Bash", "command", long), chat.Item("note", long)])
    app.v.buf, app.v.pos, app.v.msg, app.waiting = long, len(long), long, long
    render(app, h, w)
    for app.v.expand, app.steps_view in ((True, False), (False, True)):
        render(app, h, w)
    app.ask = wb.Panel(long, [long], long, 3)
    render(app, h, w)
    app.picker = wb.Picker(platforms=[(long, long)], models=[long], model=long, folder=long, open=[long], field=2)
    render(app, h, w)
    app.picker.tab = "switch"
    render(app, h, w)


@pytest.mark.parametrize(("h", "w"), [(24, 80), (45, 160)])
def test_the_list_and_a_session_are_two_screens(h: int, w: int) -> None:
    app = App(jobs(), talk())
    app.v.sel = "a"
    board = render(app, h, w)
    assert "Find slow queries" in board and "you >" not in board and "(/steps)" not in board
    app.v.chat = True
    conv = render(app, h, w)
    assert "you > Make the chat" in conv and "Find slow queries" not in conv and "[chat]" in conv and "(/steps)" in conv


def test_finished_jobs_fold_after_they_were_looked_at() -> None:
    all_jobs = jobs()
    assert wb.folded(all_jobs, "a") == {"f"}
    assert wb.folded(all_jobs, "f") == set()
    assert wb.folded(all_jobs, "a", show_done=True) == set()
    tree = [Job("p", 0, state="done"), Job("k", 1, state="running"), Job("q", 0, state="failed"), Job("r", 1, state="stopped")]
    assert wb.folded(tree, None) == {"q", "r"}
    app = App(all_jobs)
    out = render(app, 30, 100)
    assert "+ done 1" in out and "Old finished job" not in out and "NEW" in out and "quiet 11m" in out
    app.v.sel = wb.DONE
    assert "Enter shows" in render(app, 30, 100)
    app.show_done = True
    assert "Old finished job" in render(app, 30, 100)


@pytest.mark.parametrize(("h", "w"), [(14, 60), (30, 100), (50, 160)])
def test_board_keeps_the_selection_visible(h: int, w: int) -> None:
    app = App([Job(f"j{i}", description=f"job number {i:03d}") for i in range(200)])
    for i in (0, 1, 57, 198, 199):
        app.v.sel = f"j{i}"
        out = render(app, h, w)
        assert f"> ◐ job number {i:03d}" in out, out
        assert ("▲" in out) == (i > 1 and "job number 000" not in out)


def test_old_idle_jobs_fold_but_never_what_runs_or_needs_you() -> None:
    old = [
        Job("i", state="idle"),
        Job("s", 1, state="stale"),
        Job("p", state="idle"),
        Job("k", 1, state="running"),
        Job("n", state="idle", needs_you="x"),
    ]
    for j in old:
        j.__dict__["old"] = True
    old[3].__dict__["old"] = False
    assert wb.folded(old, None) == {"i", "s"}
    assert "+ done 0, idle 2" in render(App(old), 30, 100)


@pytest.mark.parametrize("w", [160, 100, 80])
@pytest.mark.parametrize("depth", [0, 1])
def test_no_character_of_a_conversation_is_lost(w: int, depth: int) -> None:
    words = " ".join(f"w{i:03d}{'x' * (i % 7)}" for i in range(80)) + " " + "0123456789" * 30
    for item in (
        chat.Item("user", words),
        chat.Item("text", words),
        chat.Item("text", f"- {words}"),
        chat.Item("text", f"```\n{words}\n```"),
        chat.Item("note", words),
    ):
        app = App([Job("a", depth)], [item])
        app.v.sel, app.v.chat = "a", True
        out = render(app, 60, w)
        got = "".join(out.replace("│", "").split())  # a code block has a bar
        assert "".join(words.split()) in got, out


@pytest.mark.parametrize(
    ("commands", "want"),
    [
        (["touch gate-test.txt"], "ran touch gate-test.txt"),
        (["cat tests/a.py"], "ran cat tests/a.py"),
        (["cd x\npytest -q | tail"], "ran tests and more"),
        (["pytest -q", "npm test", "ls"], "ran tests, ran ls"),
        (["curl -u me:hunter2 x", "ls"], "ran 2 commands"),
        (["curl -u me:hunter2 x"], "ran curl"),
        (["sleep 5"], "waited"),
        ([""], "ran a command"),
    ],
)
def test_the_summary_says_what_a_command_was(commands: list[str], want: str) -> None:
    line = wb._summary(tuple(("Bash", json.dumps({"command": c}), "ok") for c in commands), 100)
    assert line[2][0] == want


@pytest.mark.parametrize(("status", "want"), [("run", "running touch a"), ("denied", "touch a"), ("fail", "touch a")])
def test_the_summary_says_ran_only_of_what_ended_well(status: str, want: str) -> None:
    assert wb._summary((("Bash", '{"command": "touch a"}', status),), 100)[2][0] == want


def test_steps_folded_and_open() -> None:
    app = session(jobs(), talk())
    closed = render(app, 40, 120)
    assert "+ 3 steps: read 2 files, ran tests" in closed and "(Ctrl+O opens)" in closed and '"command"' not in closed
    app.v.expand = True
    opened = render(app, 50, 160)
    assert '"command": "pytest -q tests/observe"' in opened and "output" in opened
    app.steps_view = True
    steps = render(app, 40, 120)
    assert "14:02:11 + Read chat.py" in steps and "Run pytest -q tests/observe" in steps and "done 1.2s" in steps
    assert "session" in steps and "[steps]" in steps and "you >" not in steps


def test_failed_step_shows_in_the_summary_and_cut_off_input_still_names_the_file() -> None:
    cut = chat.Item("tool", "", "1", "Write", '{\n "file_path": "D:\\\\a\\\\big.py",\n "content": "xxxx', "fail")
    app = session(jobs(), [cut, tool("Bash", "command", "ls", "run")])
    out = render(app, 40, 160)
    assert "edited big.py" in out and "1 failed" in out and "1 running" in out


def test_a_call_still_streaming_and_a_search_in_a_folder() -> None:
    app = session(jobs(), [chat.Item("tool", id="1", name="Read", status="run")])
    assert "1 step: read a file" in render(app, 40, 120)
    app = session(jobs(), [chat.Item("tool", id="2", name="Grep", inp='{"path": "src", "pattern": "JOIN"}', status="ok")])
    app.steps_view = True
    assert "Search for JOIN" in render(app, 40, 120)


def test_plan_progress_and_a_helpers_prompt() -> None:
    plan = Job("p", description="Ship it")
    plan.progress = (2, 5)  # type: ignore[attr-defined]
    assert "40%" in render(App([plan]), 30, 100)
    app = session([Job("r"), Job("k", 1)], [chat.Item("user", "look at this")])
    app.v.sel = "k"
    assert "task > look at this" in render(app, 40, 120)


def test_scrolling_and_new_lines_below() -> None:
    items = [chat.Item("text", f"line {i}") for i in range(100)]
    app = session(jobs(), items)
    assert "line 99" in render(app, 40, 120)
    app.v.scroll = 1 << 30
    out = render(app, 40, 120)
    assert "line 0" in out and "line 99" not in out and "· End" in out
    top_line = app.v.scroll
    items.append(chat.Item("text", "one\ntwo"))
    assert "2 new below · End" in render(app, 40, 120) and app.v.scroll == top_line + 2
    app.v.scroll = 0
    assert "two" in render(app, 40, 120) and app.v.fresh == 0


@pytest.mark.parametrize(("h", "w"), [*SIZES, (34, 120)])
def test_permission_panel_keeps_the_input_and_shows_the_whole_request(h: int, w: int) -> None:
    app = App(jobs(), talk())
    app.v.buf, app.v.pos = "keep me", 7
    app.ask = wb.Panel("tester wants to run a command", [f"line-{i:02d}" for i in range(80)], "y allow   n deny", 2)
    seen = ""
    for app.panel_scroll in range(0, 90, 2):
        app.drawn.clear()
        out = render(app, h, w)
        ((first, stop, total),) = app.drawn  # what counts as shown is what is on the screen, no more and no less
        above = int((h, w) == (14, 60))  # there the frame cuts the title, so it is the first row as well
        assert total == 80 + above
        assert [i for i in range(80) if f"line-{i:02d}" in out] == list(range(max(0, first - above), stop - above))
        seen += out
        assert "keep me" in out and "y allow" in out and "1 of 2" in out
    assert all(f"line-{i:02d}" in seen for i in range(80))
    assert any(style in ("gold", "gold_gate") for *_, style in draw(app, h, w))


@pytest.mark.parametrize(("h", "w"), SIZES)
def test_picker(h: int, w: int) -> None:
    app = App(jobs(), talk())
    platforms: list[tuple[str, str | None]] = [("claude", None), ("codex", "not on PATH"), ("opencode", "checking")]
    app.picker = wb.Picker(platforms=platforms, models=["opus", "sonnet", "haiku"], model="opus", folder="D:\\work\\chat", field=2)
    out = render(app, h, w)
    assert "codex  unavailable: not on PATH" in out and "opencode  checking" in out and "[new conversation]" in out
    assert any(o[2] == "codex" and o[3] == "comment" for o in draw(app, h, w))
    y, x = app.v.cursor
    assert out.split("\n")[y][:x].endswith("D:\\work\\chat")
    app.picker = wb.Picker(tab="switch", open=[f"claude #{i}" for i in range(100)], row=80)
    assert "> claude #80" in render(app, h, w)


def test_hidden_characters_of_a_request_are_named() -> None:
    app = App(jobs())
    app.ask = wb.Panel("t", ["rm \u202egpj.exe\u200b\x07"], "y")
    out = render(app, 30, 100)
    assert "rm <U+202E>gpj.exe<U+200B><U+0007>" in out


@pytest.mark.parametrize(("h", "w"), SIZES)
def test_completion_list_and_playbook(h: int, w: int) -> None:
    app = App(jobs(), talk())
    app.commands = [(f"cmd{i:02d}", "does a thing") for i in range(30)]
    app.comp_row = 20
    app.v.buf, app.v.pos = "/cmd", 4
    out = render(app, h, w)
    assert "> /cmd20  does a thing" in out
    app.commands = []
    app.picker = wb.Picker(platforms=[("claude", None), ("codex", None), ("opencode", None)], field=3)
    assert "> playbook none" in render(app, h, w)


def test_step_of_a_playbook_is_shown() -> None:
    app = App([Job("a", description="Ship it", step="3/6 implement", now="working")])
    assert "3/6 implement" in render(app, 24, 80) and "3/6 implement" in render(app, 50, 160)


def test_input_box_grows_and_places_the_cursor() -> None:
    app = App(jobs())
    left = 5 + len(WHO)
    app.v.buf = "also check 80x24\nand\twide 漢字"
    for pos, before in ((0, ""), (16, "also check 80x24"), (17, ""), (len(app.v.buf), "and wide 漢字")):
        app.v.pos = pos
        out = render(app, 30, 100).split("\n")
        y, x = app.v.cursor
        assert out[y].startswith("│") and out[y][left:].startswith(before), (pos, out[y])
        assert x == left + chat.wid(before)
    app.v.buf = "word " * 200
    app.v.pos = len(app.v.buf)
    rows = render(app, 30, 100).split("\n")
    assert len([r for r in rows if r[left:].startswith("word")]) >= 5
    assert app.v.cursor[0] == 30 - 4
    app.v.pos = 0
    render(app, 30, 100)
    assert app.v.cursor == (30 - 9, left) and WHO in render(app, 30, 100)
    render(app, 14, 60)


@pytest.mark.parametrize("width", [4, 10, 56])
def test_input_layout_covers_every_character(width: int) -> None:
    for para in ("", "a" * 130, "hello world " * 9, "漢字" * 40, "x\u0301 y\t\tz " * 11):
        spans = wb._layout(para, width)
        assert spans[0][0] == 0 and spans[-1][1] == len(para)
        assert all(a[1] == b[0] for a, b in zip(spans, spans[1:]))
        assert all(chat.wid(wb._row_text(para, a, b)) <= width for a, b in spans)


def test_a_busy_frame_is_fast() -> None:
    items = [chat.Item("text", "some words in a reply, " * 40 + str(i)) if i % 3 else tool("Read", "file_path", f"f{i}.py")
             for i in range(1650)]  # fmt: skip
    items.append(chat.Item("text", "a long answer that is still streaming. " * 100))
    assert sum(len(i.text) for i in items) > 1_000_000
    every = [Job(f"j{i}", i % 4, "coder", description="something to do " * 5, now="editing 漢字.py") for i in range(200)]
    app = App(every, items)
    draw(app, 90, 300)
    took: dict[str, float] = {}
    for step in ("warm", "append", "key"):
        runs = []
        for _ in range(5):
            if step == "append":
                items[-1].text += " more"
            if step == "key":
                app.v.buf += "k"
                app.v.pos += 1
            start = time.perf_counter()
            draw(app, 90, 300)
            runs.append(time.perf_counter() - start)
        took[step] = min(runs)  # other programs slow some of them down
    start = time.perf_counter()
    for _ in range(100_000):
        len("x")
    slow = max(1.0, (time.perf_counter() - start) / 0.008)  # 30 ms is for an unthrottled machine
    print({k: f"{v * 1000:.1f}ms" for k, v in took.items()}, f"slow={slow:.1f}")
    assert max(took.values()) < 0.03 * slow, (took, slow)


def test_role_view_groups_by_role_and_session_with_the_urgent_ones_first() -> None:
    def job(name: str, group: str, session: str, state: str = "running", **kw: Any) -> Job:
        j = Job(name, state=state, description=name)
        for k, val in {"group": group, "session": session, "session_title": f"title {session}", "unit": "steps", **kw}.items():
            setattr(j, k, val)
        return j

    jobs = [
        job("old one", "Engineer / Builder", "s1", "done", active=1.0),
        job("writes it", "Engineer / Builder", "s1", active=900.0, progress=(2, 5), step="3/5 fix"),
        job("other work", "Engineer / Builder", "s2", active=300.0),
        job("tests it", "Researcher", "s1", "done", active=800.0),
        job("asks", "Independent Reviewer", "s2", needs_you="allow Bash?"),
    ]
    a = App(jobs)
    a.tree = False
    text = middle(render(a, 80, 160), 160)
    order = ["GATEKEEPER", "INDEPENDENT REVIEWER", "asks", "── WORKER", "ENGINEER / BUILDER", "title s1", "writes it"]
    order += ["title s2", "other work", "RESEARCHER"]
    at = 0
    for x in [*order, "+ 1 old"]:
        at = text.index(x, at)  # each one after the last
    assert "2 running" in text and "3/5 fix" in text and "├─" in text and "└─" in text
    assert "── WORKER" not in render(a, 18, 160)  # a heading of a tier only takes a row that is free
    ids = [r.id for r in wb.rows(cast(Any, a), cast(Any, jobs), None) if r.id]
    assert {"asks", "writes it", "other work"} <= set(ids)  # never folded
    a.v.sel = "other work"
    render(a, 80, 160)
    jobs.reverse()
    render(a, 80, 160)
    assert a.v.sel == "other work"


def test_a_percent_counts_finished_items_and_is_never_invented() -> None:
    def gauge(state: str, progress: Any = None, frame: int = 0, **more: Any) -> tuple[str, str, str]:
        j = Job("x", state=state)
        j.__dict__.update(progress=progress, **more)
        return wb.gauge(cast(Any, j), frame)

    assert gauge("running", (4, 7)) == ("[####----]", "57%", "4/7")
    assert gauge("running", (0, 7)) == ("[--------]", "0%", "0/7")
    assert gauge("running", (199, 200))[:2] == ("[#######-]", "99%")
    assert gauge("done", (7, 7)) == ("[########]", "100%", "done")
    assert gauge("done", (3, 5)) == ("[####----]", "60%", "done")  # it ended with tasks left
    for state, bar in (("failed", "[xxxxxxxx]"), ("stopped", "[        ]")):  # all items ticked off, and yet it is not done
        assert gauge(state, (5, 5)) == (bar, "", state)
    assert gauge("done") == ("[########]", "", "done")
    # no total, or all ticked off but still at work: a bar that slides, no number
    assert gauge("running") == ("[==      ]", "", "")
    assert gauge("running", (5, 5)) == ("[==      ]", "", "5/5")
    assert gauge("running", (3, None)) == ("[==      ]", "", "3 done")
    seen = [gauge("running", frame=f)[0] for f in range(13)]
    assert seen[3] == "[   ==   ]" and seen[6] == "[      ==]" and seen[12] == seen[0] and seen[7] == seen[5]
    # no activity: it stands still and says so
    for more, word in (({"idle": 61.0}, "silent"), ({"quiet": 400.0}, "quiet")):
        assert {gauge("running", None, f, **more) for f in range(9)} == {("[........]", "", word)}
        assert gauge("running", (4, 7), **more) == ("[####....]", "57%", word)
    fills = {gauge(s, (4, 7), **m)[0] for s, m in (("running", {}), ("running", {"needs_you": "x"}), ("failed", {}), ("stopped", {}))}
    assert fills == {"[####----]", "[####!!!!]", "[####xxxx]", "[####    ]"}


@pytest.mark.parametrize(("h", "w"), [(24, 80), (45, 160), (30, 100)])
def test_the_bars_stand_in_one_column(h: int, w: int) -> None:
    some = [Job(f"j{i}", state=s, description=f"Job {i}", model=m, new=True) for i, (s, m) in enumerate(
        (("running", "opus"), ("running", ""), ("failed", "claude-haiku-4-5"), ("done", "gpt-6-luna")))]  # fmt: skip
    some[0].__dict__["progress"] = (4, 7)
    app = App(some)
    rows = [r for r in render(app, h, w).split("\n") if re.search(r"Job \d.*? [▒░x]{4,8} ", r)]
    assert len(rows) == 4 and len({re.search(r" [▒░x]{4,8} ", r).start() for r in rows}) == 1  # type: ignore[union-attr]
    assert "57%" in rows[0] and app.v.moving


def test_progress_block() -> None:
    a = session([Job("x", state="running", description="lead")], [chat.Item("text", "hello")])
    assert "PROGRESS" not in render(a, 50, 160)
    a.parts = [wb.Part("done", f"part {i}", "tester", "ok", 60.0) for i in range(5)]
    a.parts += [wb.Part("running", "part 5", "coder", "editing auth.py", 5.0), *(wb.Part("todo", f"part {i}") for i in range(6, 12))]
    text = render(a, 50, 160)
    block = text[text.index("PROGRESS") :]
    assert "+ part 3" in block and "* part 5" in block and "editing auth.py" in block and ". part 8" in block
    assert "+ 6 more" in block and "part 9" not in block and "part 2" not in block and "hello" in text
    small = render(a, 24, 80)
    assert "PROGRESS" in small and "part 5" in small and "part 6" not in small  # one line


def crowd() -> App:
    """20 running jobs in 20 sessions, one that needs you at the start of the list, and finished ones."""
    out = [Job(f"r{i}", state="running", description=f"job {i:02d}", now=f"editing {i}.py") for i in range(20)]
    out += [Job(f"d{i}", state="done", description=f"gone {i}") for i in range(5)] + [Job("n", description="asks", needs_you="allow Bash?")]
    for i, j in enumerate(out):
        j.__dict__.update(group="Engineer / Builder", session=f"s{i}", session_title=f"title {i}", began=float(i))
    a = App(out)
    a.tree = False
    return a


def test_a_long_board_uses_one_line_per_job() -> None:
    a = crowd()
    out = render(a, 150, 160)
    assert not a.v.tight and "now: editing 7.py" in out and "├─ title 7" in out and "└─ + 5 old" in out
    out = middle(render(a, 33, 160), 160)
    assert a.v.tight and all(f"job {i:02d} · title {i} " in out for i in range(10, 20)), out
    assert "job 17 · title 17 · editing 17.py" in render(a, 33, 220)
    assert "needs you: allow Bash?" in out and "+ 5 old" in out.split("\n")[0] and "ENGINEER / BUILDER" in out.split("\n")[0]
    ids = [r.id for r in wb.rows(cast(Any, a), cast(Any, a.jobs()), None) if r.id]
    assert ids[:2] == [wb.OLD + "Engineer / Builder", "n"]  # the keys go through what is drawn
    a.v.sel = wb.OLD + "Engineer / Builder"
    assert "Enter shows" in render(a, 33, 160)
    a.opened.add("Engineer / Builder")
    assert "gone 3" in render(a, 80, 160)


def test_what_is_hidden_is_counted_with_the_urgent_first() -> None:
    a = crowd()
    a.v.sel = "r0"  # the last one
    out = render(a, 24, 80)
    assert "▲ 1 needs you, " in out and "running" in out[out.index("▲") :].split("\n")[0] and "▼" not in out
    a.v.sel = "n"
    out = render(a, 24, 80)
    assert re.search(r"▼ \d+ running\n", out + "\n") or re.search(r"▼ \d+ running", out), out


def test_sessions_keep_their_place_when_a_helper_starts() -> None:
    a = App([Job("a", description="a"), Job("b", description="b"), Job("i", description="i", state="idle")])
    a.tree = False
    for j, session, began in zip(a.jobs(), ("one", "two", "three"), (1.0, 2.0, 3.0), strict=True):
        j.__dict__.update(group="Engineer / Builder", session=session, session_title=session, began=began)

    def order() -> list[str]:
        return [r.text[0][0] for r in wb.rows(cast(Any, a), cast(Any, a.jobs()), None) if r.first and not r.id]

    assert order() == ["two", "one", "three"]
    new = Job("c", description="c")
    new.__dict__.update(group="Engineer / Builder", session="one", session_title="one", began=9.0)
    a.jobs().append(new)
    assert order() == ["two", "one", "three"]


def test_a_heading_counts_each_job_once() -> None:
    j = Job("n", description="asks", state="idle", needs_you="an open dialog")
    j.__dict__.update(group="Engineer / Builder", session="s", session_title="t", began=1.0)
    a = App([j])
    a.tree = False
    out = render(a, 30, 160)
    assert "1 needs you" in out and "1 idle" not in out
    j.state = "done"
    assert "1 done" not in render(a, 30, 160)
