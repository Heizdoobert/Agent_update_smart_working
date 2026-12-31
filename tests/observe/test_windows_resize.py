"""agent-top on Windows fills its console window at any size, in Dracula colours. Real (hidden) conhost windows.

In some runs every console call of a program in a hidden window took 15-25 ms (seen there, not in a visible conhost;
the reason is not known), so one repaint of a large window could take 20 s: the timeouts are long on purpose.
"""

from __future__ import annotations

import os
import shutil
import sys
import time
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

# one worker: it sizes and maximizes real console windows on the one desktop, and takes pictures of one
pytestmark = [pytest.mark.skipif(sys.platform != "win32", reason="Windows only"), pytest.mark.xdist_group("windows_console")]

if sys.platform == "win32":
    sys.path.insert(0, str(Path(__file__).parent))
    from wincon import Console

ROOT = Path(__file__).parents[2]
# The base App, without the Windows one-window app: there Ctrl+Q quits. "lose" makes it lose resize events: while the file "hold" exists it
# reads no input, and then throws away what queued up, as after another program (the CLI of /open) has read the console.
STARTER = """
import curses, os, sys, time
sys.stderr = open(sys.argv[1], "w")
from agent_system.observe import top
assert top.__file__.startswith(sys.argv[2]), top.__file__
if sys.argv[3] == "lose":
    import ctypes
    from pathlib import Path

    kernel = ctypes.WinDLL("kernel32")
    kernel.GetStdHandle.restype = ctypes.c_void_p

    def pump(self):
        if Path("hold").exists():
            Path("held").touch()
            while Path("hold").exists():
                time.sleep(0.05)
            kernel.FlushConsoleInputBuffer(ctypes.c_void_p(kernel.GetStdHandle(-10)))
        return False

    top.App.pump = pump
args = top.argparse.Namespace(spool=[sys.argv[4]], flow_log=["x=none"], bridge="")
m = top.build_model(args)
m.backends = top.chat.backends()
top.run_tui(top.App(m, os.getcwd()))
"""


def start(tmp_path: Path, cols: int, rows: int, mode: str = "plain") -> Any:
    pytest.importorskip("curses")
    (tmp_path / "spool").mkdir(exist_ok=True)
    argv = [sys.executable, "-c", STARTER, str(tmp_path / "stderr.txt"), str(ROOT), mode, str(tmp_path / "spool")]
    return Console(argv, cols=cols, rows=rows, pythonpath=ROOT, cwd=tmp_path)


def room(got: dict[str, Any], cols: int, rows: int) -> None:
    """Skip when the desktop gave less than asked: the hidden desktop of a CI runner stops at 128x43."""
    if got["cols"] < cols or got["rows"] < rows:
        pytest.skip(f"this desktop allows {got['cols']}x{got['rows']} console cells, the test needs {cols}x{rows}")


def fills(screen: dict[str, Any]) -> bool:
    """The status bar is the last row, its clock ends one cell before the right edge, a rule spans the full width."""
    text, cols = screen["text"], screen["cols"]
    last = text[-1]
    return "0:shell" in last and len(last.rstrip()) == cols - 1 and any("┬" in row and len(row.rstrip()) == cols for row in text)


def settled(con: Any, cols: int, rows: int, timeout: float = 90, check: Callable[[dict[str, Any]], bool] | None = None) -> None:
    end = time.monotonic() + timeout
    while True:
        s = con.screen()
        if (s["cols"], s["rows"]) == (cols, rows) and (check or fills)(s):
            return
        assert con.returncode() is None and time.monotonic() < end, f"wanted {cols}x{rows}, got {s['cols']}x{s['rows']}\n{con.text()}"
        time.sleep(0.5)


def board_fills(screen: dict[str, Any]) -> bool:
    """The hub: its name in the first row, the whole bottom border of the text box above the status bar, if there is one, and the state line."""
    text, cols = screen["text"], screen["cols"]
    box = text[-3 if screen["rows"] >= 20 else -2].rstrip()
    whole = box.startswith("╰") and box.endswith("╯") and len(box) == cols
    return "AGENT HUB" in text[0] and whole and "Claude: " in text[-1]


@pytest.mark.parametrize(("cols", "rows"), [(80, 24), (120, 30), (200, 60)])
def test_the_real_app_fills_the_window(tmp_path: Path, cols: int, rows: int) -> None:
    pytest.importorskip("curses")
    (tmp_path / "spool").mkdir()
    boot = "import sys; sys.stderr = open(sys.argv.pop(1), 'w'); from agent_system.observe import top; sys.exit(top.main())"
    argv = [sys.executable, "-c", boot, str(tmp_path / "stderr.txt"), "--spool", str(tmp_path / "spool")]
    argv += ["--flow-log", "x=none", "--bridge", "", "--cwd", str(tmp_path)]
    with Console(argv, cols=cols, rows=rows, pythonpath=ROOT, cwd=tmp_path) as con:
        room(con.info(), cols, rows)
        settled(con, cols, rows, check=board_fills)
        for w, h in ((cols + 30, rows + 3), (cols - 10, rows - 4)):
            room(con.resize(w, h), w, h)
            settled(con, w, h, check=board_fills)
        big = con.maximize()
        settled(con, big["cols"], big["rows"], check=board_fills)
        quit_(con, tmp_path)


def test_driver_reads_wide_characters_and_sends_a_paste_and_page_keys(tmp_path: Path) -> None:
    child = (
        "import msvcrt\n"
        "print('a\\u4f60\\u597db|', flush=True)\n"
        "got = ''\n"
        "while not got.endswith('q'):\n"
        "    got += msvcrt.getwch()\n"
        "print(ascii(got), flush=True)\n"
        "input()\n"
    )
    with Console([sys.executable, "-c", child], cols=80, rows=10) as con:
        con.wait_for("a\u4f60\u597db|")  # each wide character once
        con.paste("one\ntwo")
        con.keys("pgup", "pgdn", "q")
        # msvcrt gives a page key as a prefix and a scan code: I is PgUp, Q is PgDn
        con.wait_for(ascii("one\rtwo\xe0I\xe0Qq"))
        con.keys("enter")
        assert con.wait(30) == 0


def quit_(con: Any, tmp_path: Path, *keys: str) -> None:
    con.keys(*(keys or ("^c", "^c")))
    assert con.wait(60) == 0, (tmp_path / "stderr.txt").read_text(errors="replace")


@pytest.mark.parametrize(("cols", "rows"), [(80, 24), (120, 30), (200, 60)])
def test_fills_the_window_at_start_and_after_resizing(tmp_path: Path, cols: int, rows: int) -> None:
    with start(tmp_path, cols, rows) as con:
        room(con.info(), cols, rows)
        settled(con, cols, rows)
        for w, h in ((cols + 30, rows + 3), (cols - 10, rows - 4)):
            got = con.resize(w, h)
            room(got, w, h)
            assert (got["cols"], got["rows"]) == (w, h), got
            settled(con, w, h)
        big = con.maximize()
        assert big["cols"] > cols - 10
        settled(con, big["cols"], big["rows"])
        quit_(con, tmp_path, "^q")


def test_follows_the_window_when_the_resize_event_is_lost(tmp_path: Path) -> None:
    with start(tmp_path, 100, 30, "lose") as con:
        settled(con, 100, 30)
        for w, h in ((130, 40), (90, 26)):
            (tmp_path / "held").unlink(missing_ok=True)
            (tmp_path / "hold").touch()
            end = time.monotonic() + 60
            while not (tmp_path / "held").exists():
                assert time.monotonic() < end
                time.sleep(0.1)
            room(con.resize(w, h), w, h)
            (tmp_path / "hold").unlink()
            settled(con, w, h)
        quit_(con, tmp_path, "^q")


def test_dracula_leaves_the_console_palette_alone(tmp_path: Path) -> None:
    with Console([sys.executable, "-c", "import time; time.sleep(60)"]) as con:
        before = con.info()["palette"]
    with start(tmp_path, 100, 30) as con:
        settled(con, 100, 30)
        assert con.info()["palette"] == before  # the theme defines colours 16 and up only
        quit_(con, tmp_path, "^q")


def test_theme_has_every_style_in_256_and_8_colours() -> None:
    curses = pytest.importorskip("curses")
    from agent_system.observe import _wintui

    class Fake:
        error = curses.error
        A_BOLD, A_DIM, A_REVERSE = 1 << 30, 1 << 29, 1 << 28

        def __init__(self, colors: int, change: bool) -> None:
            self.COLORS, self.change = colors, change
            self.defined: dict[int, tuple[int, ...]] = {}
            self.pairs: dict[int, tuple[int, int]] = {}
            for name in ("BLACK", "BLUE", "GREEN", "CYAN", "RED", "MAGENTA", "YELLOW", "WHITE"):
                setattr(self, f"COLOR_{name}", getattr(curses, f"COLOR_{name}"))

        def has_colors(self) -> bool:
            return True

        def can_change_color(self) -> bool:
            return self.change

        def init_color(self, n: int, *rgb: int) -> None:
            self.defined[n] = rgb

        def init_pair(self, n: int, fg: int, bg: int) -> None:
            self.pairs[n] = fg, bg

        def color_pair(self, n: int) -> int:
            return n

    names = ["", "dim", "dark", "border", "bold", "pink", "pinkb", "yel", "hi", "fail", "code"]
    names += [c + b for c in ("green", "orange", "purple", "cyan", "red", "comment", "gold") for b in ("", "b")]
    for colors, change in ((768, True), (256, False), (8, False)):
        fake = Fake(colors, change)
        st = _wintui.theme(fake)
        assert {n + s for n in names for s in ("", "_row", "_bar")} | {"badge", "tab", "base_row", "base_bar"} <= set(st)
        assert {f"{n}_sel" for n in ("", "bold", "comment", "green", "purple", "cyan", "gold", "orange", "red", "base")} <= set(st)
        assert {f"{n}_gate" for n in ("", "bold", "comment", "gold", "goldb", "green", "red", "base")} <= set(st)
        assert all(0 <= c < colors for pair in fake.pairs.values() for c in pair)
        if colors >= 256:  # A_BOLD would turn colour n into n|8
            assert not any(v & fake.A_BOLD for v in st.values())
        assert set(fake.defined) == (set(range(16, 16 + len(_wintui.PALETTE))) if change else set())


# The one-window app, where Ctrl+O gives the screen to another program, as /open does, and leaves a file behind.
OPENS = """
import os, sys
from pathlib import Path
sys.stderr = open(sys.argv[1], "w")
from agent_system.observe import _wintop, top

feed = _wintop.App.feed


def press(self, keys):
    if "\\x0f" in keys:
        self.open = ([sys.executable, "-c", "open('ran', 'w')"], os.getcwd(), dict(os.environ))
    else:
        feed(self, keys)


_wintop.App.feed = press
sys.exit(top.main(["--spool", sys.argv[2], "--flow-log", "x=none", "--bridge", ""]))
"""


def painted(con: Any, path: Path) -> int:
    """How many pixels of the window have the theme's background, in a picture as wincon writes it."""
    from agent_system.observe import _wintui

    con.screenshot(path)
    png = path.read_bytes()
    width = int.from_bytes(png[16:20], "big")
    raw = zlib.decompress(png[41 : 41 + int.from_bytes(png[33:37], "big")])
    line, bg = width * 3 + 1, _wintui.PALETTE["bg"].to_bytes(3, "big")
    return sum(raw[y + x : y + x + 3] == bg for y in range(0, len(raw), line) for x in range(1, line, 3))


def test_background_is_painted_again_after_another_program_had_the_screen(tmp_path: Path) -> None:
    """Only Windows Terminal showed it, so this one opens a real, visible window there."""
    pytest.importorskip("curses")
    if not shutil.which("wt.exe"):
        pytest.skip("Windows Terminal is not installed")
    (tmp_path / "spool").mkdir()
    argv = [sys.executable, "-c", OPENS, str(tmp_path / "stderr.txt"), str(tmp_path / "spool")]
    import _curses

    # conftest moves APPDATA, and with it a user's site-packages: the child is told where curses is
    path = os.pathsep.join([str(ROOT), str(Path(_curses.__file__).parent)])
    with Console(argv, host="wt", pythonpath=path, cwd=tmp_path) as con:
        con.wait_for("AGENT HUB", 60)
        time.sleep(4)
        before = painted(con, tmp_path / "before.png")
        con.keys("^o")
        end = time.monotonic() + 60
        while not (tmp_path / "ran").exists():
            assert time.monotonic() < end
            time.sleep(0.1)
        time.sleep(5)
        after = painted(con, tmp_path / "after.png")
        assert after > before * 0.95, f"{before} pixels of background before, {after} after"
        quit_(con, tmp_path)
