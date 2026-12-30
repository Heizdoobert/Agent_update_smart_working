"""Drive a command in a console window of its own (Windows only).

    from wincon import Console
    with Console([sys.executable, "-m", "agent_system.observe.top"], cols=120, rows=30, pythonpath=ROOT) as con:
        con.wait_for("agent-top")
        print(con.text())
        con.keys("hello", "left", "^u", "pgup")
        con.paste("two\\rlines")        # one burst, as a paste arrives
        con.resize(200, 60)             # window in cells; scrollback=3000 keeps a taller buffer
        con.maximize(); con.restore()   # the window itself (visible consoles)
        con.screenshot("shot.png")      # pixels of this window only

host: "conhost" (conhost.exe is started explicitly), "wt" (a new Windows Terminal window with a unique title) or
"default" (CREATE_NEW_CONSOLE: whatever the user's default terminal is; with cols=0 the size is left alone, as for a
double-clicked program). Only processes started here are ever killed,
by pid: never a terminal by name, the user's own windows may live in the same process.

Attaching to a console replaces the caller's one, so the operations run in a helper process (this file, run as a
script), one per Console: starting Python can take seconds, so it is not done per operation. The command itself is started by a second small mode of this file, so that its environment, size and pid are
the same whatever hosts the console.
"""

from __future__ import annotations

import ctypes as C
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import uuid
import zlib
from collections.abc import Sequence
from ctypes import wintypes as W
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve()
# name -> (virtual key, character, control key state)
KEYS = {
    "enter": (0x0D, "\r", 0),
    "esc": (0x1B, "\x1b", 0),
    "tab": (0x09, "\t", 0),
    "backspace": (0x08, "\b", 0),
    "pgup": (0x21, "\0", 0x100),
    "pgdn": (0x22, "\0", 0x100),
    "end": (0x23, "\0", 0x100),
    "home": (0x24, "\0", 0x100),
    "left": (0x25, "\0", 0x100),
    "up": (0x26, "\0", 0x100),
    "right": (0x27, "\0", 0x100),
    "down": (0x28, "\0", 0x100),
    "delete": (0x2E, "\0", 0x100),
}


def clean_env(env: dict[str, str] | None = None, pythonpath: str | os.PathLike[str] | None = None) -> dict[str, str]:
    """The environment without what marks a Claude Code session. A terminal's own marks are dropped from the caller's
    environment (the new console is not that terminal), but kept in an `env` that was passed in."""
    drop = ("CLAUDECODE",) if env is not None else ("CLAUDECODE", "WT_SESSION", "WT_PROFILE_ID")
    src = os.environ if env is None else env
    out = {k: v for k, v in src.items() if k.upper() not in drop and not k.upper().startswith("CLAUDE_CODE_")}
    if pythonpath is not None:
        out["PYTHONPATH"] = str(pythonpath)
    return out


class Console:
    def __init__(
        self,
        argv: Sequence[str],
        *,
        cols: int = 80,
        rows: int = 24,
        scrollback: int = 0,
        font: int = 0,
        visible: bool = False,
        host: str = "conhost",
        env: dict[str, str] | None = None,
        cwd: str | os.PathLike[str] | None = None,
        pythonpath: str | os.PathLike[str] | None = None,
    ) -> None:
        self.title = f"wincon-{uuid.uuid4().hex[:12]}"
        self.host = host
        self.dir = Path(tempfile.mkdtemp(prefix="wincon-"))
        self.pid = 0
        self.proc: subprocess.Popen[bytes] | None = None
        self.helper: subprocess.Popen[bytes] | None = None
        child = clean_env(env, pythonpath)
        spec = {
            "argv": [str(a) for a in argv],
            "cwd": str(cwd or os.getcwd()),
            "env": child,
            "cols": cols,
            "rows": rows,
            "scrollback": scrollback,
            "font": font,
            "title": self.title,
            "host": host,
        }
        (self.dir / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
        boot = [*_PYTHON, str(HERE), "--boot", str(self.dir)]
        # Windows keeps the pid of a dead parent and uses pids again, so an older process (pytest) can look like a child
        self.before = {p[0] for p in _processes()}
        info = subprocess.STARTUPINFO()
        if not visible:
            info.dwFlags, info.wShowWindow = subprocess.STARTF_USESHOWWINDOW, 0
        if host == "wt":
            wt = shutil.which("wt.exe")
            if not wt:
                raise FileNotFoundError("Windows Terminal (wt.exe) is not installed")
            # a new window of its own; always visible
            cmd = [wt, "-w", self.title, "new-tab", "--title", self.title, "--suppressApplicationTitle", *boot]
            self.proc = subprocess.Popen(cmd, env=child)
        else:
            if host == "conhost":
                boot = [os.path.join(os.environ["SystemRoot"], "System32", "conhost.exe"), *boot]
            self.proc = subprocess.Popen(boot, env=child, creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=info)
        try:
            self.pid = int(self._file("pid", 20))
            self._file("child", 20)
        except BaseException:
            self.close()
            raise

    def __enter__(self) -> Console:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _file(self, name: str, timeout: float) -> str:
        end = time.monotonic() + timeout
        while True:
            p = self.dir / name
            if p.exists() and (text := p.read_text(encoding="utf-8")):
                return text
            if time.monotonic() > end:
                raise TimeoutError(f"no {name!r} from the console after {timeout}s")
            time.sleep(0.05)

    def call(self, op: str, **args: Any) -> Any:
        if self.helper is None or self.helper.poll() is not None:
            self.helper = subprocess.Popen(
                [*_PYTHON, str(HERE), "--serve", str(self.pid), self.title, self.host],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        assert self.helper.stdin and self.helper.stdout
        self.helper.stdin.write(json.dumps({"op": op, **args}).encode() + b"\n")
        self.helper.stdin.flush()
        reply = self.helper.stdout.readline()
        if not reply:
            raise RuntimeError(f"{op}: the console helper died")
        answer = json.loads(reply)
        if "error" in answer:
            raise RuntimeError(f"{op}: {answer['error']}")
        return answer["result"]

    # reading
    def info(self) -> dict[str, Any]:
        """cols/rows: the visible window (srWindow); buffer: the screen buffer; hwnd, class, maximized, font, largest."""
        return self.call("info")

    def screen(self) -> dict[str, Any]:
        """info() plus `text` (one string per visible row, a wide character once) and `attrs` (one per cell)."""
        return self.call("screen")

    def lines(self) -> list[str]:
        return self.screen()["text"]

    def text(self) -> str:
        return "\n".join(x.rstrip() for x in self.lines())

    def wait_for(self, what: str, timeout: float = 20) -> str:
        end = time.monotonic() + timeout
        while True:
            text = self.text()
            if what in text:
                return text
            if time.monotonic() > end or self.returncode() is not None:
                raise TimeoutError(f"{what!r} not on the screen (exit code {self.returncode()}):\n{text}")
            time.sleep(0.2)

    def screenshot(self, path: str | os.PathLike[str]) -> None:
        """A PNG of this console's window (PrintWindow), so only of a visible one."""
        self.call("screenshot", path=str(Path(path).resolve()))

    # input
    def keys(self, *keys: str) -> None:
        """A name of KEYS, "^x" for Ctrl-X, or text to type; each argument is one write."""
        for k in keys:
            self.call("keys", keys=[KEYS[k]] if k in KEYS else [_ctrl(k)] if len(k) == 2 and k[0] == "^" else [(0, c, 0) for c in k])

    def paste(self, text: str) -> None:
        """All of it in one write of the input buffer, newlines as Enter."""
        self.call("keys", keys=[KEYS["enter"] if c in "\r\n" else (0, c, 0) for c in text.replace("\r\n", "\n")])

    # window
    def resize(self, cols: int, rows: int, scrollback: int = 0, font: int = 0) -> dict[str, Any]:
        """Set the window to cols x rows cells (conhost). Returns info(): the system may give less than asked."""
        return self.call("resize", cols=cols, rows=rows, scrollback=scrollback, font=font)

    def move(self, width: int, height: int) -> dict[str, Any]:
        """Set the window size in pixels, as dragging its frame does (conhost and Windows Terminal)."""
        return self.call("move", width=width, height=height)

    def maximize(self) -> dict[str, Any]:
        return self.call("show", cmd=3)

    def restore(self) -> dict[str, Any]:
        return self.call("show", cmd=9)

    # processes
    def tree(self) -> list[tuple[int, int, str]]:
        """(pid, parent, image) of the starter in the console and everything under it, plus the host started here."""
        # wt.exe is left out: it may be what started WindowsTerminal.exe, which the user's own windows then share
        host = self.proc and self.host != "wt" and self.proc.poll() is None
        roots = {self.pid} | ({self.proc.pid} if self.proc and host else set())
        return _tree(roots, self.before)

    def returncode(self) -> int | None:
        """The command's exit code, or None while it runs."""
        p = self.dir / "exit"
        return int(p.read_text()) if p.exists() and p.read_text() else None

    def wait(self, timeout: float = 20) -> int:
        return int(self._file("exit", timeout))

    def close(self) -> None:
        """Kill what was started here, by pid, children first."""
        k = _kernel()
        for pid, _, _ in reversed(self.tree() if self.pid else []):
            h = k.OpenProcess(1, False, pid)
            if h:
                k.TerminateProcess(W.HANDLE(h), 1)
                k.CloseHandle(W.HANDLE(h))
        if self.helper:
            self.helper.kill()
            self.helper.wait()
        if self.proc:
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        shutil.rmtree(self.dir, ignore_errors=True)


# the interpreter itself, without site-packages: this file needs only the standard library
_PYTHON = [getattr(sys, "_base_executable", sys.executable), "-I", "-S"]


def _ctrl(k: str) -> tuple[int, str, int]:
    return ord(k[1].upper()), chr(ord(k[1].upper()) - 64), 8


class _COORD(C.Structure):
    _fields_ = [("X", W.SHORT), ("Y", W.SHORT)]


class _RECT(C.Structure):
    _fields_ = [("left", W.SHORT), ("top", W.SHORT), ("right", W.SHORT), ("bottom", W.SHORT)]


class _INFOEX(C.Structure):
    _fields_ = [
        ("cbSize", W.ULONG),
        ("size", _COORD),
        ("cursor", _COORD),
        ("attr", W.WORD),
        ("win", _RECT),
        ("largest", _COORD),
        ("popup", W.WORD),
        ("fullscreen", W.BOOL),
        ("colors", W.DWORD * 16),
    ]


class _FONT(C.Structure):
    _fields_ = [
        ("cbSize", W.ULONG),
        ("index", W.DWORD),
        ("size", _COORD),
        ("family", W.UINT),
        ("weight", W.UINT),
        ("face", W.WCHAR * 32),
    ]


class _CHAR(C.Structure):
    _fields_ = [("ch", W.WORD), ("attr", W.WORD)]


class _KEY(C.Structure):
    _fields_ = [("down", W.BOOL), ("repeat", W.WORD), ("vk", W.WORD), ("scan", W.WORD), ("ch", W.WORD), ("state", W.DWORD)]


class _REC(C.Structure):
    _fields_ = [("type", W.WORD), ("key", _KEY)]


class _ENTRY(C.Structure):
    _fields_ = [
        ("dwSize", W.DWORD),
        ("usage", W.DWORD),
        ("pid", W.DWORD),
        ("heap", C.c_size_t),
        ("module", W.DWORD),
        ("threads", W.DWORD),
        ("parent", W.DWORD),
        ("priority", W.LONG),
        ("flags", W.DWORD),
        ("exe", W.WCHAR * 260),
    ]


def _kernel() -> Any:
    k = C.WinDLL("kernel32", use_last_error=True)
    for f in (k.CreateFileW, k.CreateToolhelp32Snapshot, k.OpenProcess):
        f.restype = W.HANDLE
    k.GetConsoleWindow.restype = W.HWND
    return k


def _processes() -> list[tuple[int, int, str]]:
    """(pid, parent, image) of every process."""
    k = _kernel()
    snap = W.HANDLE(k.CreateToolhelp32Snapshot(2, 0))
    e = _ENTRY(dwSize=C.sizeof(_ENTRY))
    all_: list[tuple[int, int, str]] = []
    ok = k.Process32FirstW(snap, C.byref(e))
    while ok:
        all_.append((e.pid, e.parent, e.exe))
        ok = k.Process32NextW(snap, C.byref(e))
    k.CloseHandle(snap)
    return all_


def _tree(roots: set[int], before: set[int]) -> list[tuple[int, int, str]]:
    """The roots and what descends from them, never following a process that was there `before` the console."""
    all_ = _processes()
    out = [p for p in all_ if p[0] in roots]
    seen = {p[0] for p in out}
    for pid, _, _ in out:  # grows while walked: breadth first
        for p in all_:
            if p[1] == pid and p[0] not in seen and p[0] not in before:
                seen.add(p[0])
                out.append(p)
    return out


# --- helper process -------------------------------------------------------------------------------------------------


def _open(k: Any, name: str) -> W.HANDLE:
    h = k.CreateFileW(name, 0xC0000000, 3, None, 3, 0, None)
    if h == W.HANDLE(-1).value:
        raise C.WinError(C.get_last_error())
    return W.HANDLE(h)


def _infoex(k: Any, out: W.HANDLE) -> _INFOEX:
    i = _INFOEX(cbSize=C.sizeof(_INFOEX))
    if not k.GetConsoleScreenBufferInfoEx(out, C.byref(i)):
        raise C.WinError(C.get_last_error())
    return i


def _set_size(k: Any, out: W.HANDLE, cols: int, rows: int, scrollback: int, font: int) -> None:
    if font:
        f = _FONT(cbSize=C.sizeof(_FONT))
        f.size, f.family, f.weight, f.face = _COORD(0, font), 54, 400, "Consolas"
        k.SetCurrentConsoleFontEx(out, False, C.byref(f))
    i = _infoex(k, out)
    k.GetLargestConsoleWindowSize.restype = _COORD  # by font and display only; info's "largest" also by buffer
    most = k.GetLargestConsoleWindowSize(out)
    cols, rows = min(cols, most.X), min(rows, most.Y)
    height = max(rows, scrollback)
    # shrink the window below both sizes first, then the buffer is free to change, then grow the window
    small = _RECT(0, 0, min(cols, i.win.right - i.win.left + 1) - 1, min(rows, i.win.bottom - i.win.top + 1) - 1)
    k.SetConsoleWindowInfo(out, True, C.byref(small))
    if not k.SetConsoleScreenBufferSize(out, _COORD(cols, height)):
        raise C.WinError(C.get_last_error())
    if not k.SetConsoleWindowInfo(out, True, C.byref(_RECT(0, 0, cols - 1, rows - 1))):
        raise C.WinError(C.get_last_error())


def _window(k: Any, u: Any, job: dict[str, Any]) -> int:
    """The window that shows the console: conhost's own, or the Windows Terminal window with our title."""
    if job["host"] != "wt":
        hwnd = k.GetConsoleWindow() or 0
        name = C.create_unicode_buffer(80)
        u.GetClassNameW(W.HWND(hwnd), name, 80)
        if name.value == "ConsoleWindowClass":
            return hwnd
    found: list[int] = []

    @C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
    def each(h: int, _: int) -> bool:
        text = C.create_unicode_buffer(256)
        u.GetWindowTextW(W.HWND(h), text, 256)
        if job["title"] in text.value and u.IsWindowVisible(W.HWND(h)):
            found.append(h)
        return True

    u.EnumWindows(each, 0)
    return found[0] if found else 0


def _client(u: Any, hwnd: int) -> list[int]:
    r = W.RECT()
    u.GetClientRect(W.HWND(hwnd), C.byref(r))
    return [r.right, r.bottom]


def _describe(k: Any, u: Any, out: W.HANDLE, job: dict[str, Any]) -> dict[str, Any]:
    i = _infoex(k, out)
    f = _FONT(cbSize=C.sizeof(_FONT))
    k.GetCurrentConsoleFontEx(out, False, C.byref(f))
    hwnd = _window(k, u, job)
    name, rect = C.create_unicode_buffer(80), W.RECT()
    u.GetClassNameW(W.HWND(hwnd), name, 80)
    u.GetWindowRect(W.HWND(hwnd), C.byref(rect))
    return {
        "cols": i.win.right - i.win.left + 1,
        "rows": i.win.bottom - i.win.top + 1,
        "top": i.win.top,
        "buffer": [i.size.X, i.size.Y],
        "largest": [i.largest.X, i.largest.Y],
        "attr": i.attr,
        "palette": [f"#{c & 255:02x}{c >> 8 & 255:02x}{c >> 16 & 255:02x}" for c in i.colors],
        "font": [f.size.X, f.size.Y, f.face],
        "hwnd": hwnd,
        "class": name.value,
        "pixels": [rect.right - rect.left, rect.bottom - rect.top],
        "client": _client(u, hwnd),
        "maximized": bool(u.IsZoomed(W.HWND(hwnd))),
    }


def _read(k: Any, out: W.HANDLE) -> tuple[list[str], list[list[int]]]:
    i = _infoex(k, out)
    w = i.size.X
    cells = (_CHAR * w)()
    text, attrs = [], []
    for y in range(i.win.top, i.win.bottom + 1):
        region = _RECT(0, y, w - 1, y)
        if not k.ReadConsoleOutputW(out, cells, _COORD(w, 1), _COORD(0, 0), C.byref(region)):
            raise C.WinError(C.get_last_error())
        row = cells[i.win.left : i.win.right + 1]
        units = [c.ch for c in row if not c.attr & 0x200]  # 0x200: second cell of a wide character
        text.append(struct.pack(f"<{len(units)}H", *units).decode("utf-16-le", errors="replace"))
        attrs.append([c.attr for c in row])
    return text, attrs


def _send(k: Any, inp: W.HANDLE, keys: list[list[Any]]) -> None:
    u = C.WinDLL("user32")
    u.VkKeyScanW.restype = W.SHORT
    events = []
    for vk, ch, state in keys:
        if not vk and len(ch) == 1 and ord(ch) < 0x10000:
            scan = u.VkKeyScanW(W.WCHAR(ch))
            vk, state = (scan & 0xFF, 0x10 if scan & 0x100 else 0) if scan != -1 else (0, 0)
        units = struct.unpack(f"<{len(ch.encode('utf-16-le')) // 2}H", ch.encode("utf-16-le"))
        for unit in units:
            for down in (1, 0):
                events.append(_REC(1, _KEY(down, 1, vk, u.MapVirtualKeyW(vk, 0), unit, state)))
    n = W.DWORD()
    if not k.WriteConsoleInputW(inp, (_REC * len(events))(*events), len(events), C.byref(n)):
        raise C.WinError(C.get_last_error())


def _png(path: str, width: int, height: int, bgra: bytes) -> None:
    rows = bytearray()
    for y in range(height):
        line = bgra[y * width * 4 : (y + 1) * width * 4]
        rgb = bytearray(width * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = line[2::4], line[1::4], line[0::4]
        rows += b"\0" + rgb

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    head = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    Path(path).write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress(bytes(rows))) + chunk(b"IEND", b""))


def _shot(u: Any, hwnd: int, path: str) -> None:
    g = C.WinDLL("gdi32")
    for f in (u.GetWindowDC, g.CreateCompatibleDC, g.CreateCompatibleBitmap, g.SelectObject):
        f.restype = W.HANDLE
    rect = W.RECT()
    if not hwnd or not u.GetWindowRect(W.HWND(hwnd), C.byref(rect)):
        raise RuntimeError("no window to take a picture of")
    w, h = rect.right - rect.left, rect.bottom - rect.top
    screen = W.HANDLE(u.GetWindowDC(W.HWND(hwnd)))
    dc = W.HANDLE(g.CreateCompatibleDC(screen))
    bmp = W.HANDLE(g.CreateCompatibleBitmap(screen, w, h))
    old = W.HANDLE(g.SelectObject(dc, bmp))
    u.PrintWindow(W.HWND(hwnd), dc, 2)  # PW_RENDERFULLCONTENT
    head = C.create_string_buffer(struct.pack("<IiiHHIIiiII", 40, w, -h, 1, 32, 0, 0, 0, 0, 0, 0), 44)
    data = C.create_string_buffer(w * h * 4)
    g.SelectObject(dc, old)
    g.GetDIBits(dc, bmp, 0, h, data, head, 0)
    g.DeleteObject(bmp)
    g.DeleteDC(dc)
    u.ReleaseDC(W.HWND(hwnd), screen)
    _png(path, w, h, data.raw)


def _do(k: Any, u: Any, job: dict[str, Any]) -> Any:
    out, op = _open(k, "CONOUT$"), job["op"]  # a new handle each time: curses switches screen buffers
    try:
        if op in ("info", "screen"):
            result = _describe(k, u, out, job)
            if op == "screen":
                result["text"], result["attrs"] = _read(k, out)
            return result
        if op == "keys":
            inp = _open(k, "CONIN$")
            _send(k, inp, job["keys"])
            k.CloseHandle(inp)
            return None
        if op == "screenshot":
            return _shot(u, _window(k, u, job), job["path"])
        if op == "resize":
            _resize(k, u, out, job)
        else:
            hwnd = W.HWND(_window(k, u, job))
            if not hwnd:
                raise RuntimeError("the console has no window")
            if op == "show":
                u.ShowWindow(hwnd, job["cmd"])
            else:
                u.SetWindowPos(hwnd, None, 0, 0, job["width"], job["height"], 0x16)  # no move, no z order, no activate
        time.sleep(0.3)
        now = _open(k, "CONOUT$")
        result = _describe(k, u, now, job)
        k.CloseHandle(now)
        return result
    finally:
        k.CloseHandle(out)


def _resize(k: Any, u: Any, out: W.HANDLE, job: dict[str, Any]) -> None:
    """Drag the window to the size where there is one, as a user does. Setting buffer and window one after the other
    through the console API races with a program that answers the first change (curses does)."""
    if job["font"]:
        i = _describe(k, u, out, job)
        _set_size(k, out, i["cols"], i["rows"], 0, job["font"])
        time.sleep(0.5)
    hwnd = W.HWND(_window(k, u, job))
    if job["scrollback"] or job["host"] == "wt" or not hwnd or not u.GetWindowLongW(hwnd, -16) & 0x00C00000:  # no caption
        _set_size(k, out, job["cols"], job["rows"], job["scrollback"], 0)
        return
    u.ShowWindow(hwnd, 9) if u.IsZoomed(hwnd) else None
    for _ in range(4):
        now = _open(k, "CONOUT$")
        i = _describe(k, u, now, job)
        k.CloseHandle(now)
        dx, dy = job["cols"] - i["cols"], job["rows"] - i["rows"]
        if not dx and not dy:
            break
        width, height = i["pixels"][0] + dx * i["font"][0], i["pixels"][1] + dy * i["font"][1]
        u.SetWindowPos(hwnd, None, 0, 0, width, height, 0x16)
        time.sleep(0.5)


def _serve(pid: int, title: str, host: str) -> None:
    k, u = _kernel(), C.WinDLL("user32")
    u.SetProcessDPIAware()
    pipe_in, pipe_out = sys.stdin.buffer, sys.stdout.buffer  # kept from before the console changes
    k.FreeConsole()
    attached = k.AttachConsole(pid)
    error = "" if attached else str(C.WinError(C.get_last_error()))
    for line in pipe_in:
        try:
            if error:
                raise RuntimeError(error)
            answer = {"result": _do(k, u, {**json.loads(line), "title": title, "host": host})}
        except Exception as e:
            answer = {"error": f"{type(e).__name__}: {e}"}
        pipe_out.write(json.dumps(answer).encode() + b"\n")
        pipe_out.flush()


def _boot(folder: Path) -> None:
    """First process of the new console: size it, start the command in it, leave its pid and exit code behind."""
    import signal

    spec = json.loads((folder / "spec.json").read_text(encoding="utf-8"))
    signal.signal(signal.SIGINT, lambda *_: None)
    k = _kernel()
    k.SetConsoleTitleW(spec["title"])
    (folder / "pid").write_text(str(os.getpid()))
    if spec["host"] != "wt" and spec["cols"] and spec["rows"]:  # Windows Terminal owns its size
        _set_size(k, _open(k, "CONOUT$"), spec["cols"], spec["rows"], spec["scrollback"], spec["font"])
    # a terminal's own marks are what a user's program would see in it: curses changes its behaviour on WT_SESSION
    marks = {m: os.environ[m] for m in ("WT_SESSION", "WT_PROFILE_ID") if m in os.environ} if spec["host"] == "wt" else {}
    p = subprocess.Popen(spec["argv"], cwd=spec["cwd"], env={**spec["env"], **marks})
    (folder / "child").write_text(str(p.pid))
    code = p.wait()
    (folder / "exit").write_text(str(code))


if __name__ == "__main__":
    if sys.argv[1] == "--boot":
        _boot(Path(sys.argv[2]))
    else:
        _serve(int(sys.argv[2]), sys.argv[3], sys.argv[4])
