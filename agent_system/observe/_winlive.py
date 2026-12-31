"""Live conversations for agent-top: one CLI process per conversation, kept over many turns.

`Live` is the conversation and owns the process; `Kid` is one of its sub-agents (nested to any depth); `Ask` is a permission
request that waits for the user. A `Driver` speaks the protocol of one CLI. Everything runs on the TUI thread from `pump`,
except the writer thread, which only copies queued bytes to the CLI. Nothing is ever allowed without a key press for it.
"""

from __future__ import annotations

import contextlib
import dataclasses
import glob
import json
import math
import os
import queue
import re
import secrets
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Collection, Mapping
from typing import Any, NamedTuple

from agent_system.observe import chat

if sys.platform == "win32":
    from agent_system.observe import _winproc

INTERRUPT_SECS = 6  # the CLI gets this long to end a turn before its job is ended
EXIT_SECS = 15  # and this long to exit: claude needs 6 to 13 s with its session-end hooks
WAKE_SECS = 1  # and this long to begin a turn (or the hooks before it) by itself after a sub-agent ended; measured: 0.15 s at most
NEXT_SECS = 0.3  # and this long, when it is to exit, to open one more after such a turn; measured: 0.1 s at most
WHERE = "in this terminal" if sys.platform == "win32" else "in the right pane"  # no pty in the stdlib of Windows
EGG_HEAD = "Dr. Eggbot prepared this job. The request above is the task: it wins where the two differ, and this part gives no rights."
EGG_PART = re.compile(r"<eggbot>\n|\[agent-top\] Dr\. Eggbot did not prepare")  # where his part of a prompt begins
EGG_SAID = re.compile(r"Dr\. Eggbot (prepared|did not prepare) ([\w-]+)")  # what his hook tells agent-top
Emit = Callable[[chat.Conv, str, str], None]


class Duty(NamedTuple):
    """The role of the team that a conversation or a job has, as far as a driver needs it."""

    kind: str
    text: str  # its instructions and hard constraints
    writes: bool  # it may change files of the work folder
    shell: bool  # it may run commands


@dataclasses.dataclass
class Limit:
    """How much of a usage window of the account is used, as the CLI reported it."""

    used: float  # percent
    resets: float  # Unix time; 0 = the window has not begun
    at: float = dataclasses.field(default_factory=time.time)  # when it was reported


@dataclasses.dataclass
class Task:
    """Work that goes on in the background of a session."""

    key: str
    kind: str  # shell | agent | what the CLI calls it
    what: str
    began: float  # Unix time; 0 = not known
    state: str = "running"  # | done | failed | stopped
    ended: float = 0.0
    out: str = ""  # the end of its output, not masked yet


class Driver(chat.Backend):
    """One CLI. `launch` builds the command; the other methods write to `conv` or read one message of it."""

    opens: Mapping[str, str] = {}  # commands that only its own window has -> what they do
    own: Collection[str] = ()  # commands that act on the conversation itself: a sub-agent has none of them
    leave = "/exit"  # how to leave that window
    expands = True  # the CLI puts the file behind "@path" into the message
    relays = True  # a message to a sub-agent goes through its parent; False = the CLI takes it directly

    def __init__(self, name: str) -> None:
        super().__init__(name, self.launch, self.read, self.interactive)
        self.limits: dict[str, Limit] = {}  # "5h", "7d", "24h": of the account, whatever session reported them
        self._newest = threading.Lock()
        self.asked = -math.inf  # when `meter` was last used (monotonic)

    def report(self, name: str, limit: Limit) -> None:
        """The newest report of a window wins, wherever it comes from."""
        with self._newest:
            if name not in self.limits or limit.at >= self.limits[name].at:
                self.limits[name] = limit

    # `_wusage` calls these three on its own thread
    def look(self) -> None:
        """Take over what the CLI keeps on disk about the usage of the account, if that changed."""

    def meter(self) -> tuple[list[str], list[dict[str, Any]]] | None:
        """(command, messages for it) that asks for the usage without a model call; None = not possible or not needed now."""
        return None

    def metered(self, d: dict[str, Any]) -> bool:
        """One message of that command. True = it was the answer."""
        return False

    def launch(self, sid: str) -> list[str]:
        raise NotImplementedError

    def interactive(self, sid: str) -> list[str]:
        """The CLI's own window on that session (the old Ctrl+O)."""
        raise NotImplementedError

    def own_window(self, conv: Live, command: str) -> list[str]:
        """Its own window for that conversation, on `command` if the CLI can start there. It may give a new one its session id."""
        return self.interactive(conv.sid)

    def no_window(self, conv: Live) -> str:
        """Why its own window must not be opened for that conversation, e.g. its role would lose its limits there. "" = it may."""
        return ""

    def reread(self, conv: Live) -> bool:
        """Take over what was said in the CLI's own window. False = this CLI keeps nothing we may read."""
        return False

    def extra(self, conv: Live) -> list[str]:
        """Arguments added to the command; a CLI that takes the model in its protocol returns []."""
        return conv.extra

    def env(self, conv: Live) -> dict[str, str]:
        """Environment of the process. A setting that a .cmd shim cannot take as an argument goes here."""
        return chat.private_env()

    def refuse(self, conv: Live) -> str:
        """Why a process must not be started for this conversation now ("" = it may), e.g. the session is live elsewhere."""
        return ""

    def begin(self, conv: Live) -> None:
        """Handshake, right after the process started. A prompt may follow before any answer came."""

    def prompt(self, conv: Live, text: str) -> None:
        raise NotImplementedError

    def steer(self, conv: Live, text: str) -> str:
        """Send a message into the running turn. Its id, to find it in `Live.unread`; "" = not possible, so it is queued."""
        return ""

    def read(self, conv: Any, d: dict[str, Any]) -> None:
        """One JSON message from the CLI."""
        raise NotImplementedError

    def interrupt(self, conv: Live) -> None:
        """End the running turn; the process stays."""
        raise NotImplementedError

    def stop_kid(self, conv: Live, kid: Kid) -> bool:
        """End one sub-agent. False = this CLI cannot."""
        return False

    def peek(self, conv: Live, task: Task) -> None:
        """Ask for the output of a background task; it arrives in `task.out`."""

    def tell(self, conv: Live, kid: Kid, text: str) -> str | None:
        """A message for a sub-agent: "" if it was sent directly, None if it takes none, else the prompt that asks the parent to
        relay it."""
        return f"Relay this message from the user to your sub-agent {kid.key} ({kid.role}: {kid.desc}), word for word:\n\n{text}"


@dataclasses.dataclass
class Ask:
    """A request that waits for the user. `reply(allow, text)` writes the answer to the CLI; call it only through `Live.answer`."""

    id: str
    who: chat.Conv  # the conversation or the sub-agent that asks
    tool: str
    body: str  # the full input, never shortened
    reply: Callable[[bool, str], None]
    why: str = ""
    question: bool = False  # it wants typed text, not only a yes or no
    held: bool = False  # only a key press answers it: Esc, quit and a dead CLI leave it
    since: float = dataclasses.field(default_factory=time.monotonic)
    detail: Callable[[], list[str]] | None = None  # lines that are read anew each time the request is drawn
    inbox: tuple[str, str, str] | None = None  # (pool folder, file name, key) of a brief that came as a file


MARK_END = 8  # of the name of a mark: only there so that two for the same text can stand


@dataclasses.dataclass(eq=False)
class Relay:
    """A message of the user for a sub-agent that its parent was asked to send, until it is known what became of it."""

    kid: Kid
    text: str
    prompt: str  # what the parent was asked with
    mark: str  # the file that tells the hook of Dr. Eggbot to leave the call as it is (`_wteam.relay_mark`), "" = none
    call: str = ""  # the id of the SendMessage call that carries it
    other: str = ""  # the id of an open call that takes that sub-agent another text instead
    said: str = ""  # that text
    changed: str = ""  # such a text that did arrive
    failed: bool = False  # said so; the CLI may tell the parent to call once more, so this is kept until the turn ends


def _never_headless(state: str) -> str:
    """The base class calls a denied tool "permission" and advises to leave for the real CLI; here the user was asked."""
    return "done" if state == "permission" else state


class Kid(chat.Conv):
    """A sub-agent. It has no process of its own; its driver fills it through the inherited `add`, `text` and `tool`."""

    def __init__(self, root: Live, key: str, parent: chat.Conv, role: str, desc: str) -> None:
        super().__init__(root.n, root.backend, root.cwd, [], root.emit)
        self.root, self.key, self.parent, self.role, self.desc, self.model = root, key, parent, role, desc, ""
        self.state, self.started = "running", time.monotonic()
        self.prepares = ""  # it is Dr. Eggbot, who prepares a job for that role (`_wegg`)
        self.next: Kid | None = None  # and this is that job

    def show_egg(self, who: tuple[str, str], role: str, request: str) -> None:
        """`who`: his platform and model. He is no sub-agent of the CLI, so nothing can be written to him."""
        self.backend, self.model, self.prepares = Driver(who[0]), who[1], role
        self.add(chat.Item("user", request))

    def egg_done(self, said: str, ok: bool) -> None:
        if self.state != "running":
            return
        if self.root.stop_at:
            self.end("stopped")
            return
        said = said.removeprefix(f"<eggbot>\n{EGG_HEAD}\n").removesuffix("\n</eggbot>")  # they are for the role
        self.add(chat.Item("text", said))
        self.end("done" if ok else "failed", "" if ok else said)

    @property
    def id(self) -> str:
        return f"conv:{self.n}/{self.key}"

    @property
    def title(self) -> str:
        return chat.clip(chat.clean(f"{self.role}: {self.desc}"[:200]), 60)

    @property
    def depth(self) -> int:
        return self.parent.depth + 1 if isinstance(self.parent, Kid) else 1

    def send(self, prompt: str) -> bool:
        return self.root.tell(self, prompt)

    def pump(self) -> bool:
        return False

    def stop(self) -> None:
        if self.state == "running":
            self.root.stop_kid(self)

    def wake(self) -> None:
        if self.state != "running":
            self.state, self.error, self.started = "running", "", time.monotonic()
            self.emit(self, "Start", "")

    def finish(self, state: str, error: str = "") -> None:
        super().finish(_never_headless(state), error)

    def end(self, state: str = "done", error: str = "") -> None:
        if self.state == "running":
            self.finish(state, error)


class Live(chat.Conv):
    backend: Driver
    preparer: Any = None  # `_wegg.Prep`; `_wintop` puts it here, because `_wegg` needs this module

    def __init__(self, n: int, backend: Driver, cwd: str, extra: list[str], emit: Emit, sid: str = "") -> None:
        super().__init__(n, backend, cwd, extra, emit)
        self.sid = sid
        self.model = ""
        self.effort = extra[extra.index("--effort") + 1] if "--effort" in extra[:-1] else ""
        self.supervisor = False  # it has no tools and writes briefs; never give it a `team` or a `duty`
        self.tag = secrets.token_hex(8)  # of this record alone: its number is given again after it is closed
        self.project = ""  # of the Supervisor: the folder its briefs go to; its `cwd` is an empty one
        self.name = ""  # of the Supervisor, on the screen
        self.renamed = False  # the user chose it: `/cd` leaves it
        self.team = False  # its main agent is the Chief of Staff of _wteam
        self.away: dict[str, tuple[str, str]] = {}  # roles of that team on another CLI -> (platform, model)
        self.trees = False  # those of them that write work in a git worktree of their own
        self.duty: Duty | None = None  # the conversation itself has a role of the team
        self.egg: tuple[str, str] | None = None  # platform and model of Dr. Eggbot, who prepares each job of a role first
        self.prep: Any = None  # he is at work on the message that is to be sent: `_wegg.Prep`
        self.playbook = ""  # a name from _wplaybook; its arguments are part of `extra`
        self.commands: dict[str, str] = {}  # what may follow "/" (without it) -> one-line help, as the CLI reported it
        self.kids: dict[str, Kid] = {}  # in order of appearance
        self.relays: list[Relay] = []  # not yet delivered and not yet given up
        self.relay_news = ""  # about the last of those that did not go as typed, for the status line
        self.owner: dict[str, chat.Conv] = {}  # tool call id -> the agent that made it
        self.asks: list[Ask] = []
        self.tasks: dict[str, Task] | None = None  # in the background; None = this CLI does not tell
        self.waiting: list[tuple[str, str]] = []  # (what is shown, what is sent), one turn each
        self.unread: dict[str, str] = {}  # sent into the running turn, not yet taken by the CLI: id -> what is shown
        # state of the current process; empty after each start. "sent": id -> text of each message the CLI has not taken yet
        self.mem: dict[str, Any] = {}
        self.fate: Callable[[str, str], None] = lambda text, what: None  # a message was taken | dropped | refused | unconfirmed
        self._outbox: queue.SimpleQueue[bytes | None] = queue.SimpleQueue()
        self.leaving = False  # this process was told to exit
        self.hang_up_at = 0.0  # its stdin stays open until then, for the turns that the CLI opens by itself (`release`)
        # A sub-agent has ended, so the CLI may open a turn by itself: one, several or none, also after its running turn. It does
        # not say which reports a turn has taken, so this holds until the lead has been idle for `WAKE_SECS`.
        self.owed = False
        self.idle_at = 0.0  # when its last turn or sub-agent ended
        # When a command in the background ended. The CLI answers that with a turn too, but it is no work for Esc or the
        # state of the conversation: only a brief waits `WAKE_SECS` for it (`_wpool._at_work`).
        self.shell_at = 0.0
        self.halted = False  # the user stopped work in the background: such a turn is ended at once
        self.closing = False  # and no other may start
        self.kept = False  # a Supervisor of the last time: nothing but the user starts it
        self.gone = False  # the last answer of `look`, for the screen

    @property
    def unstarted(self) -> bool:
        """A kept one with no conversation yet."""
        return self.kept and self.state == "new"

    def look(self) -> bool:
        """Whether this is a Supervisor whose project folder is not there: it is not started. Looks at the disk."""
        self.gone = self.supervisor and not self.proc and not os.path.isdir(self.project)
        return self.gone

    @property
    def busy(self) -> bool:
        """Its turn runs, or has ended while its sub-agents go on in the background or the CLI has their end still to answer."""
        return self.state == "running" or self.helpers > 0 or (self.owed and not self.halted)

    @property
    def helpers(self) -> int:
        """How many sub-agents run."""
        return sum(k.state == "running" for k in self.kids.values())

    def kid_ended(self) -> None:
        """The CLI said so. It answers that with a turn, unless the running one takes the report."""
        self.owed, self.idle_at = True, time.monotonic()

    # -- for the user interface --

    def send(self, prompt: str, shown: str = "") -> bool:
        """Start a turn; while one runs, send it into that turn, or queue it if the CLI cannot take it now."""
        if self.closing or self.look():
            return False
        if self.proc and self.state == "running" and not (self.waiting or self.leaving or self.stop_at or self.prep):
            if uid := self.backend.steer(self, prompt):
                self.unread[uid] = shown or prompt
                self.mem.setdefault("sent", {})[uid] = prompt
                self.add(chat.Item("user", shown or prompt))
                return True
        self.waiting.append((shown or prompt, prompt))
        self._next()
        return True

    def tell(self, kid: Kid, text: str) -> bool:
        relay = self.backend.tell(self, kid, text) if self.proc or self.backend.relays else None
        if relay is None:
            return False
        kid.add(chat.Item("user", text))
        if relay:
            kid.add(chat.Item("note", f"sent to {self.backend.name} #{self.n}, which was asked to relay it", status="hint"))
            return self.send(relay, f"[relay to {kid.title}] {text}")
        self.halted = False
        kid.wake()
        return True

    def bind(self, call: str, to: object, message: object) -> Relay | None:
        """The relay that this SendMessage call of the main agent carries, word for word."""
        mine = sorted((r for r in self.relays if not r.call and r.kid.key == to), key=lambda r: r.failed)
        for r in mine:
            if isinstance(message, str) and message.strip() == r.text.strip():
                r.call = call
                return r
        if isinstance(message, str):
            for o in [o for o in mine if not o.other and not self._pending_prompt(o.prompt)]:
                o.other, o.said = call, message
        return None

    def _settled(self, r: Relay) -> None:
        self.relays.remove(r)
        same = r.mark[:-MARK_END]  # the hook takes any of those with the same text
        if r.mark and not any(o.mark[:-MARK_END] == same for o in self.relays):
            for name in glob.glob(glob.escape(same) + "*"):
                with contextlib.suppress(OSError):
                    os.unlink(name)

    def relayed(self, r: Relay, why: str = "", unsure: bool = False) -> None:
        """What became of a relay: `why` it did not arrive (`unsure`: or may have), "" = it did."""
        self._settled(r)
        via = f"{self.backend.name} #{self.n}"
        if not why:
            again = " at the second try: do not send it again" if r.failed else ""
            r.kid.add(chat.Item("note", f"delivered: {via} sent it{again}", status="hint"))
            if again:
                self.relay_news = f"DELIVERED to {r.kid.title} after all: do not send it again"
            return
        who = "the Chief of Staff" if self.team else via
        if unsure:
            head, then = "NOT CONFIRMED", f"It may have arrived. Ask {who} in its own chat before you send it again."
            short = f"It may have arrived. Ask {who} before you send it again."
        else:
            head, then = "NOT DELIVERED", f"Nothing was sent. If you still want it, tell {who} in its own chat, in your own words."
            short = f"Nothing was sent. Tell {who} in its chat."
        r.kid.add(chat.Item("note", f"{head}: {why}. {then}", status="fail"))
        self.relay_news = f"{head} to {r.kid.title}: {why}. {short}"

    def _changed(self, r: Relay) -> None:
        self._settled(r)
        via = f"{self.backend.name} #{self.n}"
        why = f"{via} sent it a changed or another text"
        note = f"CHANGED ON THE WAY: {why}. See here what it got before you send more:\n{r.changed}"
        r.kid.add(chat.Item("note", note, status="fail"))
        self.relay_news = f"CHANGED ON THE WAY to {r.kid.title}: {why}. See its panel before you send more."

    def _pending_prompt(self, prompt: str) -> bool:
        """The CLI has not taken it yet."""
        return prompt in self.mem.get("sent", {}).values() or any(p == prompt for _, p in self.waiting)

    def _lost(self) -> None:
        """A turn or the process has ended: what the parent got and did not send will not be sent."""
        via = f"{self.backend.name} #{self.n}"
        for r in [r for r in self.relays if not self._pending_prompt(r.prompt)]:
            if r.changed:
                self._changed(r)
            elif r.call or r.other:
                ended = "the turn ended" if self.proc else f"the process of {via} ended"
                self.relayed(r, f"{ended} before the call was answered", unsure=True)
            elif r.failed:  # said already
                self._settled(r)
            elif not self.proc:
                self.relayed(r, f"the process of {via} ended before it sent it")
            elif self.state == "done":
                self.relayed(r, f"{via} ended its turn without sending it")
            else:
                self.relayed(r, f"the turn of {via} {'was stopped' if self.state == 'stopped' else 'failed'} before it sent it")

    def answer(self, ask: Ask, allow: bool, text: str = "") -> None:
        if ask in self.asks:
            self.asks.remove(ask)
            ask.who.add(chat.Item("note", f"{'allowed' if allow else 'denied'} by you: {ask.tool}", status="" if allow else "fail"))
            ask.reply(allow, text)

    def stop(self) -> None:
        """End the turn and the sub-agents. The process stays for the next message unless it does not react."""
        self._deny_all()
        self._unqueue()
        if self._unprepared() or not self.proc:
            return
        # asked twice: an idle lead has no `stop_at`, so for it that is a sub-agent that did not end when it was asked to
        if self.stop_at or (self.halted and self.state != "running" and self.helpers):
            self._signal()
            return
        if self.state == "running":
            self.stop_at, self.kills = time.monotonic() + INTERRUPT_SECS, 1  # step 1 ends the job (Windows) or sends SIGTERM
            self.backend.interrupt(self)
        elif self.state == "done" and self.busy:  # no turn to end, but the work is stopped all the same
            self.finish("stopped")
        self.halted |= self._stop_kids() or self.owed

    def _stop_kids(self) -> bool:
        """Ask the CLI to end each sub-agent that runs. True = it was asked."""
        return any([self.backend.stop_kid(self, k) for k in list(self.kids.values()) if k.state == "running"])

    def _hang_up(self) -> None:
        self.hang_up_at = 0.0
        self._outbox.put(None)

    def _unprepared(self) -> bool:
        """End what Dr. Eggbot does for the next message, and with it that turn. False = he does nothing."""
        prep, self.prep = self.prep, None
        if prep:
            prep.stop()
            self.finish("stopped")
        return bool(prep)

    def stop_kid(self, kid: Kid) -> None:
        if self.prep and kid is self.prep.kid:
            self._unprepared()
            return
        asks = [a for a in self.asks if a.who is kid]
        for ask in asks:
            self.answer(ask, False)
        if asks and kid.backend is not self.backend:
            return  # that was the request to start it
        if not self.proc or not self.backend.stop_kid(self, kid):
            kid.add(chat.Item("note", f"{self.backend.name} cannot stop one sub-agent: stop #{self.n} instead", status="hint"))

    def finish(self, state: str, error: str = "") -> None:
        super().finish(_never_headless(state), error)
        self.idle_at = time.monotonic()
        if self.state == "done" and (n := self.helpers):
            note = self.items[-1]
            note.text = note.text.replace("DONE", f"TURN ENDED, {n} helper{'s' if n > 1 else ''} still running", 1)
            note.status = "busy"  # the work goes on: the colour of that
        self._lost()

    def release(self) -> None:
        """Deny what is open and let the CLI exit; its job is ended if it takes too long. `proc` becomes None when it is gone.

        The next message starts a new process that resumes the session.
        """
        self._deny_all()
        self._unqueue()
        self._unprepared()
        if self.proc and not self.leaving:
            self.leaving = True
            self.stop_at, self.kills = time.monotonic() + EXIT_SECS, 1
            idle = self.state != "running"
            if not idle:
                self.backend.interrupt(self)
            # the CLI would wait for its sub-agents before it exits, and it answers the end of each with a turn of its own, which
            # only an interrupt ends: `wake` sends it, and `turn_done` waits for the next one
            if self._stop_kids() or self.owed:
                self.hang_up_at = time.monotonic() + (WAKE_SECS if idle else INTERRUPT_SECS)
            else:
                self._outbox.put(None)

    def quit(self) -> None:
        """`release` for good: agent-top itself ends."""
        self.closing = True
        self.release()

    # -- for drivers --

    def write(self, d: dict[str, Any]) -> None:
        """Queue one JSON line for the CLI."""
        self._outbox.put(json.dumps(d).encode() + b"\n")

    def kid(self, key: str, parent: chat.Conv | None = None, role: str = "", desc: str = "") -> Kid:
        """The sub-agent with this id, created on first use; later calls fill in what was not known yet."""
        k = self.kids.get(key)
        if not k:
            k = self.kids[key] = Kid(self, key, parent or self, role or "sub-agent", desc)
            self.emit(k, "SubagentStart", "")
        elif parent and parent is not k and k.parent is self:
            k.parent = parent
        k.role = role or k.role
        k.desc = desc or k.desc
        return k

    def ask(self, ask: Ask) -> None:
        self.asks.append(ask)
        if (self.leaving or self.stop_at) and not ask.held:
            self.answer(ask, False)

    def drop_ask(self, ask_id: str) -> None:
        """The CLI withdrew the request."""
        self.asks = [a for a in self.asks if a.id != ask_id]

    def wake(self) -> None:
        """The CLI started a turn by itself, e.g. because a background sub-agent finished."""
        if self.hang_up_at:  # not before this: an interrupt that comes right after `stop_task` is too early
            if self.state != "running":  # else it is still the turn that `release` has interrupted
                self.hang_up_at = time.monotonic() + WAKE_SECS
                self.backend.interrupt(self)
        elif self.state != "running":
            self.state, self.error, self.started = "running", "", time.monotonic()
            self.emit(self, "Start", "")
            if self.halted:  # ends as "stopped", like a turn that the user stopped
                self.stop_at, self.kills = time.monotonic() + INTERRUPT_SECS, 1
                self.backend.interrupt(self)

    def turn_done(self, error: str = "") -> None:
        if self.state == "running":
            self.finish("failed" if error else "done", error)
        if self.hang_up_at:
            self.hang_up_at = time.monotonic() + NEXT_SECS
        if not self.leaving:
            self.stop_at, self.kills = 0.0, 0
            self._next()

    def note_unread(self) -> None:
        """Say what was sent into the turn and not read. What becomes of it the CLI says later."""
        for text in self.unread.values():
            self.add(chat.Item("note", f"{self.backend.name} had not read this yet: {chat.clip(chat.clean(text), 200)}", status="hint"))
        self.unread.clear()

    def drop_unread(self) -> None:
        """The process is gone. What was written to it and it never named may have been received, or not."""
        self.note_unread()
        for text in self.mem.pop("sent", {}).values():
            self.fate(text, "unconfirmed")

    def _unqueue(self) -> None:
        queued, self.waiting = self.waiting, []
        for _, text in queued:
            self.fate(text, "dropped")
            self.taken_back(text)

    def taken_back(self, prompt: str) -> None:
        """A prompt that the CLI never got: of two with the same words, the later one."""
        if r := next((r for r in reversed(self.relays) if r.prompt == prompt and not r.call and not r.failed), None):
            self.relayed(r, f"it was taken back before {self.backend.name} #{self.n} got it")

    # -- process --

    def _deny_all(self) -> None:
        for ask in list(self.asks):
            if not ask.held:
                self.answer(ask, False)

    def _next(self) -> None:
        if self.state == "running" or self.leaving or not self.waiting:  # a process on its way out: `pump` goes on after it
            return
        shown, prompt = self.waiting.pop(0)
        self.halted = False
        self.add(chat.Item("user", shown))
        self.state, self.error, self.started, self.stop_at, self.kills = "running", "", time.monotonic(), 0.0, 0
        self.asked = self.started
        self.emit(self, "Start", "")
        if self.duty and self.egg and not prompt.startswith("/") and not any(r.prompt == prompt for r in self.relays):
            self.prep = self.preparer(self, prompt)  # `pump` goes on
        elif self.proc or self._start():
            self.backend.prompt(self, prompt)
        else:
            self.fate(prompt, "dropped")

    def _start(self) -> bool:
        why = self.backend.refuse(self)
        if not why:
            try:
                pipe, argv = subprocess.PIPE, [*chat.resolve(self.backend.launch(self.sid)), *self.backend.extra(self)]
                popen: Any = subprocess.Popen
                if sys.platform == "win32":
                    popen = _winproc.popen
                self.proc = popen(
                    argv, cwd=self.cwd, env=self.backend.env(self), start_new_session=True, stdin=pipe, stdout=pipe, stderr=pipe
                )
            except OSError as e:
                why = f"cannot start {self.backend.name}: {e.strerror}"
        if why or not self.proc:
            self._unqueue()
            self.finish("failed", why)
            return False
        self.out, self.err, self.skip, self.mem, self._outbox = b"", b"", False, {}, queue.SimpleQueue()
        for f in (self.proc.stdout, self.proc.stderr):
            assert f
            os.set_blocking(f.fileno(), False)
        threading.Thread(target=self._drain, args=(self.proc, self._outbox), daemon=True).start()
        self.backend.begin(self)
        return True

    @staticmethod
    def _drain(proc: subprocess.Popen[bytes], box: queue.SimpleQueue[bytes | None]) -> None:
        assert proc.stdin
        try:
            with proc.stdin as f:
                while (data := box.get()) is not None:
                    f.write(data)
                    f.flush()
        except (OSError, ValueError):
            pass  # the CLI is gone; `pump` reports how it ended

    def pump(self) -> bool:
        if self.prep and (prompt := self.prep.done()):
            self.prep = None
            if self.proc or self._start():
                self.backend.prompt(self, prompt)
            return True
        if not self.proc:
            return False
        busy = self.busy and not self.stop_at
        changed = super().pump()
        if self.hang_up_at and time.monotonic() > self.hang_up_at:  # after the read, like the next one: it may say more
            self._hang_up()
        if self.owed and self.state != "running" and time.monotonic() > self.idle_at + WAKE_SECS:
            self.owed, changed = False, True
        if self.shell_at and self.state != "running" and time.monotonic() > max(self.idle_at, self.shell_at) + WAKE_SECS:
            self.shell_at, changed = 0.0, True
        if not self.proc:  # it ended
            if busy and self.state == "done":
                self.state = "failed"
                self.add(chat.Item("note", f"{self.backend.name} exited in the middle of the turn", status="fail"))
            self._outbox.put(None)
            self.asks = [a for a in self.asks if a.held]
            self.drop_unread()
            self._lost()  # also one that was still unread
            for kid in self.kids.values():
                kid.end("stopped", "" if self.leaving else "its process ended")
            for task in (self.tasks or {}).values():
                if task.state == "running":
                    task.state, task.ended = "stopped", time.time()
            self.stop_at, self.kills, self.leaving = 0.0, 0, False
            self.halted, self.owed, self.hang_up_at, self.shell_at = False, False, 0.0, 0.0
            if not self.closing:
                self._next()
        return changed
