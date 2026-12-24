"""One message for a background session of claude, typed into its own prompt on a screen that nobody sees.

`claude attach` is the only command that reaches a running session: `claude --bg --resume` sends the text to a copy of it. It
also wakes a stopped one, under the same id. The text is pasted only into an empty prompt, and Enter follows only when the
prompt shows that text and claude says that no turn runs: whatever could ask for a permission needs a turn first.
"""

from __future__ import annotations

import os
import re
import time

from agent_system.observe import _wtrans
from agent_system.observe._wpane import Pane, Screen

READY = ("idle", "shell")  # no turn and no sub-agent runs; with `shell` a command still does, in the background
ROWS, COLS = 40, 120
OPEN_SECS, TEXT_SECS, STEP_SECS, EXIT_SECS = 20, 3, 10, 3
SETTLED = 0.2  # the prompt shows the same for this long: it is not half drawn
_FOLDED = re.compile(r"\[(?:Pasted|\.\.\.Truncated) text #\d+[^\]]*\]")  # what the prompt shows of a long text


def prompt(screen: Screen) -> str | None:
    """What stands in the prompt of claude, "" = nothing; None = it has no prompt now, or something else has the keys."""
    if 25 not in screen.modes or 2004 not in screen.modes:  # a dialog hides the cursor
        return None
    rows = ["".join(t for t, _ in row) for row in screen.grid]
    top = next((y for y in range(screen.y - 1, -1, -1) if rows[y].startswith("───")), None)
    end = next((y for y in range(screen.y, len(rows)) if rows[y].startswith("───")), None)
    if top is None or end is None or not rows[top + 1].startswith("❯\xa0"):
        return None
    cells = [c for row in screen.grid[top + 1 : end] for c in row]
    return "".join(t for t, style in cells if "d" not in style.split(" ")[-1]).lstrip("❯").strip()  # a suggestion is dim


def _same(shown: str, text: str) -> bool:
    """Letters and digits only: the prompt wraps lines, and a terminal may draw the rest in another way."""
    a, b = ("".join(filter(str.isalnum, s)) for s in (shown, text))
    return bool(shown) and (a == b or _FOLDED.fullmatch(shown) is not None)


class Post:
    def __init__(self, row: str, sid: str, job: str, cwd: str, text: str) -> None:
        self.row, self.sid, self.job, self.cwd, self.text = row, sid, job, cwd, text
        self.pane: Pane | None = None
        self.entered = False  # Enter was pressed: it may have been sent
        self._typed = False
        self._why: str | None = None
        self._looked = self._began = self._since = 0.0
        self._shown: str | None = None

    def status(self) -> str:
        """What claude says of that session now, "stopped" without a process, "" = it is not this job any more."""
        runs = _wtrans.running(self.sid)
        if runs:
            return str(_wtrans.alive().get(self.sid.lower(), {}).get("status") or "") if runs[0] == self.job else ""
        ended = _wtrans.ended_job(self.sid)
        return "stopped" if ended and ended[0] == self.job else ""

    def pump(self) -> str | None:
        """None = it is still on its way, "" = delivered, else why it was not."""
        now = time.monotonic()
        if self._why is not None:  # only the client ends: the session runs on
            assert self.pane
            self.pane.pump()
            return self._why if self.pane.ended() else None
        if not self.pane:
            return self._open(now) if now - self._looked >= 0.5 else None
        self.pane.pump()
        if self.pane.ended():
            return "claude did not open it" if not self._typed else "claude closed it before it was sent"
        shown = prompt(self.pane.screen)
        if shown != self._shown:
            self._shown, self._since = shown, now
        if self.entered:
            if shown == "" or self.status() == "busy":
                self._leave("")
            elif now - self._began > STEP_SECS:
                self._leave("claude did not take it")
        elif self._typed:
            if shown is not None and _same(shown, self.text) and now - self._since >= SETTLED and self.status() in READY:
                self.pane.keys("\r")
                self.entered, self._began = True, now
            elif now - self._began > STEP_SECS:
                self._leave("something came between. The text stands in the input of that session")
        elif shown == "" and now - self._since >= SETTLED:
            status = self.status()
            if status in READY:
                # the space ends a name after "@", which Enter would complete, and keeps a last "\" from making a new line
                self.pane.keys(f"\x1b[200~{self.text} \x1b[201~")
                self._typed, self._began = True, now
            elif status == "busy":  # a turn began meanwhile: nothing was typed yet, so it waits for the end of that one
                self._began = now
        elif shown and now - self._since > TEXT_SECS:
            self._leave("another text stands in its input already")
        elif now - self._began > OPEN_SECS:
            self._leave("it shows something else than an empty input")
        return None

    def _open(self, now: float) -> str | None:
        self._looked, status = now, self.status()
        if not status:
            return "it is no longer there"
        if status in (*READY, "stopped"):
            try:
                self.pane = Pane(["claude", "attach", self.job], self.cwd, dict(os.environ), ROWS, COLS)
            except OSError as e:
                return f"cannot start claude: {e.strerror}"
            self._began = self._since = now
        return None

    def _leave(self, why: str) -> None:
        assert self.pane
        self._why = why
        self.pane.stop(EXIT_SECS)
