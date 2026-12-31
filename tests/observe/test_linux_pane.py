"""The CLI inside the right pane: the screen model, what never gets out of it, and the process behind it."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest

if sys.platform == "win32":
    pytest.skip("no pty on Windows", allow_module_level=True)

from agent_system.observe import _whub, _wintop, _wpane, chat
from agent_system.observe._winlive import Ask, Driver, Live

FIXTURES = Path(__file__).parent / "fixtures"


def show(data: str, rows: int = 5, cols: int = 10, s: _wpane.Screen | None = None) -> list[str]:
    s = s or _wpane.Screen(rows, cols)
    s.feed(data.encode())
    assert len(s.grid) == s.rows and all(len(r) == s.cols for r in s.grid)
    return ["".join(t for t, _ in row).rstrip() for row in s.grid]


@pytest.mark.parametrize(
    ("data", "want"),
    [
        ("ab\r\ncd\x1b[1;2HX", ["aX", "cd", "", "", ""]),
        ("0123456789ab", ["0123456789", "ab", "", "", ""]),  # it wraps only when the next character comes
        ("0123456789\r\nab", ["0123456789", "ab", "", "", ""]),
        ("\x1b[?7l0123456789ab", ["012345678b", "", "", "", ""]),
        ("1\r\n2\r\n3\r\n4\r\n5\r\n6", ["2", "3", "4", "5", "6"]),
        ("1\r\n2\r\n3\r\n4\r\n5\x1b[2;4r\x1b[4;1H\nx", ["1", "3", "4", "x", "5"]),  # a scroll region
        ("1\r\n2\r\n3\x1b[2;4r\x1b[2;1H\x1bMx", ["1", "x", "2", "3", ""]),
        ("1\r\n2\r\n3\x1b[2;1H\x1b[Lx", ["1", "x", "2", "3", ""]),
        ("1\r\n2\r\n3\x1b[1;1H\x1b[M", ["2", "3", "", "", ""]),
        ("1\r\n2\r\n3\x1b[S", ["2", "3", "", "", ""]),
        ("abcdef\x1b[1;3H\x1b[2P", ["abef", "", "", "", ""]),
        ("abcdef\x1b[1;3H\x1b[2@", ["ab  cdef", "", "", "", ""]),
        ("abcdef\x1b[1;3H\x1b[2X", ["ab  ef", "", "", "", ""]),
        ("abcdef\x1b[1;3H\x1b[K", ["ab", "", "", "", ""]),
        ("abcdef\x1b[1;3H\x1b[1K", ["   def", "", "", "", ""]),
        ("abc\r\ndef\x1b[1;2H\x1b[J", ["a", "", "", "", ""]),
        ("a\x1b[3b", ["aaaa", "", "", "", ""]),
        ("\x1b(0lqk\x1b(Bq", ["┌─┐q", "", "", "", ""]),
        ("a日b\x1b[1;3HX", ["a Xb", "", "", "", ""]),  # half of a wide character never stays
        ("123456789日", ["123456789", "日", "", "", ""]),
        ("e\u0301\u200bx\ufe0f", ["e\u0301x", "", "", "", ""]),
        ("main\x1b[?1049hother\x1b[?1049l!", ["main!", "", "", "", ""]),
        ("a\tb\bc", ["a       c", "", "", "", ""]),
    ],
)
def test_the_screen(data: str, want: list[str]) -> None:
    assert show(data) == want
    s = _wpane.Screen(5, 10)
    for b in data.encode():  # sequences and characters may be cut anywhere
        s.feed(bytes([b]))
    assert show("", s=s) == want


def test_colours_and_attributes() -> None:
    s = _wpane.Screen(2, 40)
    show("a\x1b[1;31mb\x1b[38;5;200mc\x1b[22;48;2;1;2;3md\x1b[38:2::9:8:7me\x1b[0mf\x1b[7;92mg\x1b[27;39mh", s=s)
    assert [st for _, st in s.runs(0)][:7] == [
        "", "pty 1 - b", "pty 200 - b", "pty 200 #010203 ", "pty #090807 #010203 ", "", "pty 10 - r"]  # fmt: skip
    assert s.runs(0)[7][0].startswith("h") and s.runs(0)[7][1] == ""


def test_queries_are_answered_and_nothing_else_is() -> None:
    s = _wpane.Screen(5, 10)
    for ask, answer in (
        ("\x1b[3;4H\x1b[6n", "\x1b[3;4R"), ("\x1b[c", "\x1b[?62;22c"), ("\x1b[>c", "\x1b[>0;0;0c"), ("\x1b[5n", "\x1b[0n"),
        ("\x1b]11;?\x07", "\x1b]11;rgb:2828/2a2a/3636\x1b\\"), ("\x1b[?2026$p", "\x1b[?2026;0$y"),
        ("\x1b]52;c;?\x07", ""), ("\x1b[?u", ""), ("\x1b]2;title\x07", ""), ("\x1bP+q544e\x1b\\", ""), ("\x1b[21t", ""),
    ):  # fmt: skip
        s.reply = b""
        s.feed(ask.encode())
        assert s.reply.decode() == answer, ask


@pytest.mark.parametrize(
    "evil",
    [
        "\x1b]52;c;ZXZpbA==\x07", "\x1b]0;title\x1b\\", "\x1bPq#0;2;0;0;0~\x1b\\", "\x1b_Gf=100;AAAA\x1b\\", "\x1b^pm\x1b\\", "\x1bXsos\x1b\\",
        "\x1b[?1000h\x1b[>1u\x1b[=5u", "\x9d52;c;ZQ==\x9c", "\u202e\u2066\u200d\ufeff", "\x1b[12\x07\x1b\x1b[m", "\x1b]52;c;" + "A" * 100_000 + "\x07",
        "\x1b[" + "1;" * 5000 + "m", "\x1b[99999999999999999999A\x1b[0;0H", "\x1b]8;;http://x\x07",
    ],
)  # fmt: skip
def test_no_sequence_gets_out(evil: str) -> None:
    for size in (1, 7, 1 << 20):
        s = _wpane.Screen(5, 20)
        data = f"{evil}ok".encode()
        for i in range(0, len(data), size):
            s.feed(data[i : i + size])
        out = "".join(t for y in range(5) for t, _ in s.runs(y))
        assert out.isprintable() and "ok" in out and out == chat.clean(out)
        assert all(style == "" or style.startswith("pty ") for y in range(5) for _, style in s.runs(y))


def test_random_bytes_keep_the_grid_whole() -> None:
    import random

    rnd = random.Random(7)
    parts = [
        "\x1b[",
        "\x1b",
        ";",
        "日",
        "e\u0301",
        "\n",
        "\r",
        "?",
        *"ABCDHJKLMPSTXr@hlmbsu",
        *"0123456789",
        "a",
        "\x1b[?1049h",
        "\x1b[?1049l",
        "\x1b[4h",
    ]
    for _ in range(300):
        s = _wpane.Screen(rnd.randint(2, 6), rnd.randint(2, 12))
        for _ in range(8):
            show("".join(rnd.choice(parts) for _ in range(40)), s=s)
            s.resize(rnd.randint(2, 6), rnd.randint(2, 12))
            assert 0 <= s.y < s.rows and 0 <= s.x < s.cols
            for y in range(s.rows):
                assert chat.wid("".join(t for t, _ in s.grid[y])) in (s.cols, s.cols - 1, s.cols + 1)


@pytest.mark.parametrize("name", ["claude", "codex", "opencode"])
def test_recorded_first_screens(name: str) -> None:
    """What the three CLIs wrote to an 80x24 pty with an empty home (no account); the text was checked against pyte."""
    data = (FIXTURES / f"pane_{name}.raw").read_bytes()
    for size in (13, len(data)):
        s = _wpane.Screen(24, 80)
        for i in range(0, len(data), size):
            s.feed(data[i : i + size])
        assert "\n".join(show("", s=s)) + "\n" == (FIXTURES / f"pane_{name}.txt").read_text()


# -- the process --


def wait(done: Any, secs: float = 10) -> None:
    end = time.monotonic() + secs
    while not done():
        assert time.monotonic() < end, "timeout"
        time.sleep(0.02)


def pane(tmp_path: Path, code: str, **env: str) -> _wpane.Pane:
    return _wpane.Pane([sys.executable, "-c", code], str(tmp_path), {**os.environ, **env}, 6, 40)


def text(p: _wpane.Pane) -> str:
    p.pump()
    return "\n".join("".join(t for t, _ in row).rstrip() for row in p.screen.grid)


def end_now(p: _wpane.Pane) -> None:
    p.stop(0)
    wait(lambda: (p.pump(), p.ended())[1])  # on macOS a process cannot exit before its output was read


def test_it_has_a_terminal_of_its_own_and_learns_its_size(tmp_path: Path) -> None:
    code = (
        "import os, signal, sys, time\n"
        "def size(*_): print(*os.get_terminal_size(), os.getsid(0) == os.getpid() == os.tcgetpgrp(0), os.environ.get('TERM_PROGRAM'), flush=True)\n"
        "signal.signal(signal.SIGWINCH, size); size()\n"
        "open('/dev/tty').close()\n"
        "while True: time.sleep(1)\n"
    )
    p = pane(tmp_path, code, TERM_PROGRAM="x")
    wait(lambda: "40 6 True None" in text(p))
    p.resize(8, 50)
    wait(lambda: "50 8 True" in text(p))
    p.stop(5)
    wait(lambda: (p.pump(), p.ended())[1])
    assert p.fd == -1 and p.ended()


def test_a_deaf_process_and_what_it_started_are_killed(tmp_path: Path) -> None:
    code = (
        "import signal, subprocess, sys, time\n"
        "for s in (signal.SIGTERM, signal.SIGHUP): signal.signal(s, signal.SIG_IGN)\n"
        "k = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "print('kid', k.pid, flush=True); time.sleep(60)\n"
    )
    p = pane(tmp_path, code)
    wait(lambda: "kid" in text(p))
    kid = int(text(p).split()[1])
    p.stop(0.2)

    def gone() -> bool:
        p.pump()
        return p.ended()

    wait(gone)
    state = Path(f"/proc/{kid}/stat")
    wait(lambda: not state.exists() or state.read_text().split()[2] == "Z")


def test_keys_paste_and_mouse(tmp_path: Path) -> None:
    p = pane(tmp_path, "import time; time.sleep(60)")
    sent: list[bytes] = []
    p._write = lambda: (sent.append(p._out), setattr(p, "_out", b""))  # type: ignore[method-assign, assignment, func-returns-value]
    assert p.keys("a\x03\x1b[A") is None and sent[-1] == b"a\x03\x1b[A"
    assert p.keys("x\x1dyz") == "yz" and sent[-1] == b"x"
    assert p.keys("\x1b[200~a\x1db\x1b[201~") is None and sent[-1] == b"a\x1db"  # a paste cannot leave the pane
    p.at = (2, 10)
    p.keys("\x1b[<64;15;5M")
    assert sent[-1] == b""  # it did not ask for the mouse
    p.screen.feed(b"\x1b[?1h\x1b[?2004h\x1b[?1000h\x1b[?1006h")
    p.keys("\x1b[A\x1b[200~q\x1b[201~\x1b[<64;15;5M\x1b[<64;5;5M")
    assert sent[-1] == b"\x1bOA\x1b[200~q\x1b[201~\x1b[<64;5;3M"
    end_now(p)


class Fake(Driver):
    opens = {"hooks": "configured hooks"}  # noqa: RUF012

    def __init__(self) -> None:
        super().__init__("claude")
        self.why, self.sent = None, []  # type: ignore[var-annotated]

    def launch(self, sid: str) -> list[str]:
        return [sys.executable, "-c", "import sys; sys.stdin.read()"]

    def interactive(self, sid: str) -> list[str]:
        return [sys.executable, "-c", "print('\\x1b[2JOWN WINDOW', flush=True); print('got', input(), flush=True); input()"]

    def prompt(self, conv: Live, text: str) -> None:
        self.sent.append(text)

    def interrupt(self, conv: Live) -> None:
        pass

    def read(self, conv: Any, d: dict[str, Any]) -> None:
        pass


def test_in_the_window_and_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    be = Fake()
    m = _wintop.Model([], {}, "")
    m.backends = {"claude": be}
    a = _wintop.App(m, str(tmp_path))
    a.v.target = "claude"

    def screen() -> str:
        a.pump()
        rows = [[" "] * 120 for _ in range(30)]
        for y, x, t, _ in a.draw(30, 120):
            for i, ch in enumerate(t):
                if x + i < 120:
                    rows[y][x + i] = ch
        return "\n".join("".join(r) for r in rows)

    a.feed([*"/hooks", "\r"])
    assert a.open
    a.start_pane(30, 120)
    conv = m.roots[0]
    assert a.pane and a.focus and a.pane_job == conv.id and not conv.proc
    wait(lambda: "OWN WINDOW" in screen())
    out = screen()
    assert "TEAM ROLES" not in out and "Ctrl+] back to agent-top   the keys go to claude" in out and "it has the keys" in out
    a.feed([*"\x19hey\x11", "\r"])  # every key is for it, Ctrl+Y and Ctrl+Q too
    wait(lambda: "hey" in screen() and "got" in screen())
    assert not a.quit
    a.feed(["\x1d"])
    out = screen()
    assert not a.focus and "Ctrl+] back" not in out and "new claude conversation" in out and "TEAM ROLES" in out and "OWN WINDOW" not in out
    a.feed([*"/open", "\r"])
    assert a.focus
    a.feed(["\x1d"])
    a.feed(["\r"])  # its row is still selected: what was said there, never the screen of the CLI
    assert a.v.chat and a.v.target == conv.id and not a.focus and "/open goes back to it" in screen()
    a.v.chat, a.v.target = True, conv.id
    # a message never ends it, however long it has been silent: a tool of it may be at work
    time.sleep(0.1)
    a.pane.heard = time.monotonic() - 3600
    a.feed([*"next", "\r"])
    assert not a.pane.stop_at and a.v.buf == "next" and "/stop ends it" in a.v.msg and not be.sent
    a.feed(["\x15", *"/stop", "\r"])
    assert a.pane.stop_at
    a.feed([*"next"])
    a.feed(["\r"])
    assert not be.sent and not conv.proc
    wait(lambda: screen() and a.pane is None)
    assert not be.sent and a.v.buf == "next" and "back from claude" in "".join(i.text for i in conv.items)
    a.feed(["\r"])
    assert be.sent == ["next"] and conv.proc
    a.close()


def test_colours_of_the_pane_fit_the_terminal() -> None:
    from agent_system.observe import _wintui

    class Curses:
        COLOR_PAIRS = 65536
        COLOR_BLACK, COLOR_RED, COLOR_GREEN, COLOR_YELLOW, COLOR_BLUE, COLOR_MAGENTA, COLOR_CYAN, COLOR_WHITE = range(8)
        A_BOLD, A_DIM, A_UNDERLINE, A_REVERSE, A_INVIS, A_ITALIC = (1 << n for n in range(20, 26))

        def __init__(self, colours: int) -> None:
            self.COLORS, self.pairs = colours, dict[int, tuple[int, int]]()

        def has_colors(self) -> bool:
            return self.COLORS > 0

        def init_pair(self, n: int, fg: int, bg: int) -> None:
            assert 48 <= n < 256 and 0 <= fg < self.COLORS and 0 <= bg < self.COLORS
            self.pairs[n] = fg, bg

        def color_pair(self, n: int) -> int:
            return n << 8

    for colours in (256, 8):
        c = Curses(colours)
        attribute = _wintui.child_colours(c)
        for i in range(600):  # more than there are pairs
            attribute(f"pty {i % 256} #{i * 4099 % 0xFFFFFF:06x} ")
        assert attribute("pty 1 - bu") & ~0xFF00 == c.A_BOLD | c.A_UNDERLINE
        assert c.pairs[attribute("pty #ff0000 0 ") >> 8 & 255] == ((196, 0) if colours == 256 else (1, 0))
    assert _wintui.child_colours(Curses(0))("pty 1 2 r") == Curses.A_REVERSE


def test_quit_ends_the_cli_in_the_pane(tmp_path: Path) -> None:
    m = _wintop.Model([], {}, "")
    m.backends = {"claude": Fake()}
    a = _wintop.App(m, str(tmp_path))
    a.v.target = "claude"
    a.feed([*"/hooks", "\r"])
    a.start_pane(30, 120)
    pid = a.pane.proc.pid
    a.close()
    assert a.pane is None
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


SID = "0f8b6c1e-1111-4222-8333-944455556666"


def window(tmp_path: Path) -> _wintop.App:
    m = _wintop.Model([], {}, "")
    m.backends = {"claude": Fake()}
    a = _wintop.App(m, str(tmp_path))
    a.v.target = "claude"
    return a


def row_opened(a: _wintop.App, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """/open on a finished session from elsewhere."""
    job = _wintop.Job(f"main:{SID}", "done", "x", row={"uid": os.getuid(), "session_id": SID})
    with monkeypatch.context() as mp:
        mp.setattr(a, "selected", lambda: job)
        mp.setattr(a, "_check", lambda _: ("", SID, str(tmp_path)))
        mp.setattr(a, "_look_ended", lambda _: ("", "", ""))
        a.feed([*"/open", "\r"])


def test_enter_while_the_cli_is_still_checked_is_done_after_it(tmp_path: Path) -> None:
    for why, typed, opened, msg in [
        (None, "", True, ""),
        (None, "x", False, "not sent: something changed"),
        ("not on PATH", "", False, "claude is unavailable: not on PATH"),
    ]:
        a = window(tmp_path)
        be = a.m.backends["claude"]
        be.why = "checking"
        a.feed([*"/hooks", "\r"])
        a.pump()
        assert not a.open and a.v.buf == "/hooks" and "checking claude" in a.v.msg
        a.feed([*typed])
        be.why = why
        a.pump()
        assert bool(a.open) == opened and msg in a.v.msg
        assert a.v.buf == ("" if opened else "/hooks" + typed)
        a.v.msg = ""
        a.pump()
        assert not a.v.msg and len(a.m.roots) == opened  # once only


@pytest.mark.parametrize("what", ["request", "gate", "panel", "panel and back", "picker", "small"])
def test_an_enter_that_waits_for_the_check_is_dropped_when_something_comes_up(tmp_path: Path, what: str) -> None:
    a = window(tmp_path)
    be, got = a.m.backends["claude"], []  # type: ignore[var-annotated]
    be.why = "checking"
    a.feed([*"/hooks", "\r"])
    a.pump()
    assert a._early
    if what == "request":
        conv = Live(1, a.m.backends["claude"], str(tmp_path), [], a.m.conv_event)  # type: ignore[arg-type]
        a.m.roots.append(conv)
        conv.ask(Ask("1", conv, "Bash", "make", lambda allow, _: got.append(allow)))
    elif what == "gate":
        a.hub.gate = _whub.Pull  # type: ignore[assignment]  # any: it is on the screen
    elif what == "small":
        a.hub.small = True
    elif what == "picker":
        a._pick_open()
    else:
        a.hub.area = "roles"
    a.pump()
    if what == "panel and back":
        a.feed(["\x1b"])
        assert a.hub.area == "input"
    be.why = None
    a.pump()
    assert not a._early and not a.open and not got and a.v.buf == "/hooks"
    assert what == "panel and back" or "Press Enter again" in a.v.msg


def test_enter_before_the_pane_starts_does_not_start_a_second_process(tmp_path: Path) -> None:
    a = window(tmp_path)
    a.feed([*"/hooks", "\r", *"next", "\r"])  # all in one read: the loop had no chance to start the pane
    conv = a.m.roots[0]
    assert a.open and not conv.proc and conv.state == "new" and a.v.buf == "next" and "being opened" in a.v.msg


def test_a_session_opened_from_its_row_takes_no_message_meanwhile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a = window(tmp_path)
    row_opened(a, tmp_path, monkeypatch)
    a.start_pane(30, 120)
    assert a.pane and a.pane_job == f"main:{SID}"
    a.feed(["\x1d"])
    conv = Live(1, a.m.backends["claude"], str(tmp_path), [], a.m.conv_event, sid=SID)
    a.m.roots.append(conv)
    a.v.target = conv.id
    a.feed([*"next", "\r"])
    assert not conv.proc and conv.state == "new" and a.v.buf == "next"
    a.close()


def test_a_second_cli_is_refused_while_one_waits_to_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a = window(tmp_path)
    conv = Live(1, a.m.backends["claude"], str(tmp_path), [], a.m.conv_event, sid=SID)
    a.m.roots.append(conv)
    conv.state, a.v.sel = "done", conv.id
    with monkeypatch.context() as mp:
        mp.setattr(conv, "release", lambda: None)
        mp.setattr(conv, "proc", object())  # it takes a while to exit
        a.feed([*"/open", "\r"])
        assert not a.open
        row_opened(a, tmp_path, monkeypatch)
        assert not a.open and "another CLI" in a.v.msg
    a.pump()
    assert a.open
    a.start_pane(30, 120)
    assert a.pane_job == conv.id
    a._pending = conv  # however it came to this: one pane at a time
    a.pump()
    assert not a.open
    a._pending = None
    a.close()


def test_a_flood_does_not_hold_up_the_keys(tmp_path: Path) -> None:
    s = _wpane.Screen(45, 85)
    start = time.monotonic()
    s.feed(b"a" + b"\x1b[9999b" * 1000)
    assert time.monotonic() - start < 1
    assert show("a\x1b[9999b", s=_wpane.Screen(5, 10)) == ["a" * 10, "a", "", "", ""]  # no more than a line
    p = pane(tmp_path, "import sys\nwhile True: sys.stdout.write('a' + '\\x1b[9999b' * 500)")
    wait(lambda: "aaa" in text(p))
    for _ in range(5):
        start = time.monotonic()
        p.pump()
        assert time.monotonic() - start < 0.5
    end_now(p)


def test_answers_do_not_pile_up_for_a_process_that_never_reads(tmp_path: Path) -> None:
    p = pane(tmp_path, "import time; time.sleep(60)")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(p, "_write", lambda: None)
        for _ in range(100):
            p.screen.feed(b"\x1b[c" * 1000)
            p.pump()
    assert 0 < len(p._out) < 80_000 and not p.screen.reply
    end_now(p)


def test_a_process_that_closed_its_terminal_is_not_waited_for(tmp_path: Path) -> None:
    p = pane(tmp_path, "import os, time\nfor n in (0, 1, 2): os.close(n)\ntime.sleep(60)")
    wait(lambda: (p.pump(), p.closed)[1])
    assert not p.ended()
    end_now(p)


def test_a_paste_marker_cut_between_two_reads(tmp_path: Path) -> None:
    p = pane(tmp_path, "import time; time.sleep(60)")
    sent: list[bytes] = []
    p._write = lambda: (sent.append(p._out), setattr(p, "_out", b""))  # type: ignore[method-assign, assignment, func-returns-value]
    p.screen.feed(b"\x1b[?2004h")
    for cut in range(1, 6):
        sent.clear()
        end = "\x1b[201~"
        assert p.keys("\x1b[200~a\x1db" + end[:cut]) is None
        assert p.keys(end[cut:]) is None and not p.paste
        assert b"".join(sent) == b"\x1b[200~a\x1db\x1b[201~"
        assert p.keys("\x1d") == ""  # the way back works
    sent.clear()
    assert p.keys("\x1b") is None and sent == [b"\x1b"]  # Esc itself is not held back
    p.keys("\x1b[20")
    p.keys("0~x")
    assert p.paste
    end_now(p)


def test_what_is_typed_after_the_way_back_is_kept(tmp_path: Path) -> None:
    a = window(tmp_path)
    a.feed([*"/hooks", "\r"])
    a.start_pane(30, 120)
    a.feed([*"\x1b[200~a\x1db\x1b[201~\x1dhi\x19 there\x1b[D"])  # the first Ctrl+] is pasted text
    assert not a.focus and a.v.buf == "hi there"
    a.close()


@pytest.mark.parametrize("end", ["Ctrl+C", "TERM", "HUP", "TERM and HUP", "error"])
@pytest.mark.parametrize("focus", [True, False])
def test_the_mouse_is_given_back_however_it_ends(tmp_path: Path, end: str, focus: bool) -> None:
    """The real app with a CLI in the pane that asked for the mouse, closed its terminal and goes on."""
    import re
    import select
    import signal
    import termios

    cli = tmp_path / "claude"
    code = "import os,sys,time\nif '--version' in sys.argv: time.sleep(0.5); sys.exit()\nprint('\\x1b[?1000h\\x1b[?1003hINSIDE', flush=True); time.sleep(0.5)\n"
    cli.write_text(f"#!{sys.executable}\n{code}for n in (0, 1, 2): os.close(n)\ntime.sleep(60)\n")
    cli.chmod(0o755)
    run = "import sys; from agent_system.observe import _wintop, top; "
    if end == "error":  # raised in the loop on Ctrl+L
        run += "_wintop.App.redraw = property(lambda s: s.__dict__.get('r'), lambda s, x: 1 / 0 if x else None); "
    argv = [sys.executable, "-c", run + "sys.exit(top.main())", "--spool", str(tmp_path), "--flow-log", "x=/nonexistent", "--bridge", ""]
    env = {**os.environ, "TERM": "xterm-256color", "PATH": f"{tmp_path}:{os.environ['PATH']}", "PYTHONPATH": str(Path(__file__).parents[2])}
    env["XDG_CONFIG_HOME"] = str(tmp_path / "cfg")
    master, slave = os.openpty()
    termios.tcsetwinsize(slave, (30, 100))
    pid = os.fork()
    if not pid:
        try:
            os.login_tty(slave)
            os.chdir(tmp_path)
            os.execve(sys.executable, argv, env)
        finally:
            os._exit(99)
    out, status = b"", []

    def read() -> bytes:
        nonlocal out
        for _ in range(50):
            if not select.select([master], [], [], 0.02)[0] or not (data := os.read(master, 1 << 16)):
                break  # macOS takes the terminal away from all when its session ends: always readable, and empty
            out += data
        return out

    def ended() -> bool:
        read()
        p, s = os.waitpid(pid, os.WNOHANG)
        status.extend([s] if p else [])
        return bool(p)

    def cpu() -> int:
        if sys.platform != "linux":
            return 0
        return sum(map(int, Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[11:13]))

    try:
        wait(lambda: b"type its first message" in read(), 60)  # a busy disk makes the start slow
        os.write(master, b"/hooks\r")  # the check of the CLI is not over yet
        wait(lambda: b"INSIDE" in read())
        if end == "Ctrl+C" or not focus:
            before = len(out)
            os.write(master, b"\x1d")
            wait(lambda: b"PLATFORMS" in read()[before:])
        assert not termios.tcgetattr(slave)[3] & (termios.ISIG | termios.IEXTEN)  # Ctrl+Y, Ctrl+Z and Ctrl+C are keys, on macOS too
        time.sleep(0.8)  # the CLI has closed its terminal by now
        if end == "TERM":  # a second of measuring, once for each focus, is enough
            before = cpu()
            time.sleep(1)
            assert cpu() - before < 30, "it spins"
        if end == "error":
            os.write(master, b"\x0c" if not focus else b"\x1d\x0c")
        elif end == "Ctrl+C":
            os.write(master, b"\x03")
            time.sleep(0.3)
            os.write(master, b"\x03")
        for name in re.findall("TERM|HUP", end):
            os.kill(pid, signal.Signals[f"SIG{name}"])
        wait(ended, 25)
    finally:
        if not status:  # it failed: say what was on the screen
            os.kill(pid, signal.SIGKILL)
            print(out[-3000:])
            wait(ended)  # reads on: on macOS a process cannot exit while its output is unread
        os.close(master)
        os.close(slave)
    on: set[bytes] = set()
    for modes, how in re.findall(rb"\x1b\[\?([0-9;]+)([hl])", out):
        on = on | set(modes.split(b";")) if how == b"h" else on - set(modes.split(b";"))
    assert b"?1000" in out or b";1000" in out
    assert not on & {b"9", b"1000", b"1002", b"1003", b"1005", b"1006", b"1015", b"1049", b"2004"}
    assert os.waitstatus_to_exitcode(status[0]) == (1 if end == "error" else 0)


def test_no_key_suspends_the_cli(tmp_path: Path) -> None:
    p = pane(tmp_path, "print('ready', flush=True); print(repr(input()), flush=True); input()")
    wait(lambda: "ready" in text(p))
    p.keys("a\x19b\x1ac\x1b[200~\x1a\x1b[201~\r")  # Ctrl+Y suspends on macOS, Ctrl+Z everywhere, in line mode; claude acts on Ctrl+Z itself
    wait(lambda: r"'a\x19bc\x1a'" in text(p))
    end_now(p)


def test_leaving_an_attached_session_says_so_and_goes_to_the_next(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a = window(tmp_path)
    monkeypatch.setattr(a, "_look_running", lambda job_id: ("", job_id[-8:], str(tmp_path)))
    monkeypatch.setattr(chat, "resolve", lambda argv: [sys.executable, "-c", "import time; time.sleep(60)"])
    first, second = f"main:{SID}", f"main:{SID[:-8]}11112222"
    assert a.attach(first)
    a.start_pane(30, 120)
    assert a.focus and a.attached
    assert a.attach(second)
    wait(lambda: a.pump() and bool(a.open))
    assert a.open and a.open[0][2] == "11112222" and a.pane is None
    a.start_pane(30, 120)
    a.feed(["\x1d"])  # only the view of it ends
    assert not a.focus and not a.v.chat and a.v.sel == second
    wait(lambda: a.pump() and a.pane is None)
    assert "keeps running" in a.v.msg and not a.attached and not a.open
