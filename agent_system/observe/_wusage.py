"""Keeps the usage windows of the accounts current while the hub is open, also when no conversation of the hub runs.

One thread does all of it, so there are never two requests at once and the screen never waits. A request is a short process of
the CLI that is asked over its own protocol, without a model call, hooks or a transcript. A failed one changes nothing.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Any

from agent_system.observe._winlive import Driver, Live

EVERY = 300  # seconds from one request to the next
SOON = 20  # and to one for another account, so that logins in quick succession start no row of them
PATIENCE = 60  # seconds for one
LOOK = 2.0  # seconds between two looks at the file the CLI keeps, which other sessions write as well


class _Ask(Driver):
    """One request on behalf of a driver. Its conversation is in no list, so it has no row."""

    def __init__(self, be: Driver, argv: list[str], lines: list[dict[str, Any]]) -> None:
        super().__init__(be.name)
        self.be, self.command, self.lines = be, argv, lines

    def launch(self, sid: str) -> list[str]:
        return self.command

    def begin(self, conv: Live) -> None:
        for d in self.lines:
            conv.write(d)

    def read(self, conv: Any, d: dict[str, Any]) -> None:
        if self.be.metered(d):
            conv.release()


class Usage:
    def __init__(self, model: Any) -> None:
        self.model = model
        self.dirty = False
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        """Ends a request that is under way."""
        self._done.set()
        if self._thread.is_alive():
            self._thread.join(2)

    def _loop(self) -> None:
        while not self._done.is_set():
            for be in self.model.backends.values():
                if isinstance(be, Driver):
                    self._see(be)
            self._done.wait(LOOK)

    def _see(self, be: Driver) -> None:
        before = dict(be.limits)
        be.look()
        if be.why is None and time.monotonic() - be.asked >= EVERY and (request := be.meter()):
            be.asked = time.monotonic()
            self.dirty |= be.limits != before  # the old value stands there meanwhile
            self._ask(be, *request)
            be.look()
        self.dirty |= be.limits != before

    def _ask(self, be: Driver, argv: list[str], lines: list[dict[str, Any]]) -> None:
        c = Live(0, _Ask(be, argv, lines), os.path.expanduser("~"), [], lambda *_: None)  # a folder of its own would be remembered
        end = time.monotonic() + PATIENCE
        if c._start():
            while c.proc:
                if self._done.is_set() or time.monotonic() > end:
                    c.kills = 2
                    c._signal()
                c.pump()
                time.sleep(0.05)
