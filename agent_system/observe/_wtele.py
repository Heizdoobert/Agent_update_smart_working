"""The Telegram link of agent-top: briefs and pushbacks go to the owner's own bot, his Approve or Deny comes back.

docs/SUPERVISOR_LINK.md. Off without `telegram.json`. Two daemon threads do the network (`_sends`, `_polls`) and only that;
all state of agent-top is read and changed by `pump`, on the thread of the screen. No text of an error is ever kept or shown:
the URL of a request holds the token.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import os
import queue
import re
import secrets
import stat
import threading
import urllib.error
import urllib.request
from typing import Any

from agent_system.observe import _winboard, _wpool, _wteam, chat, redact

API = "https://api.telegram.org/bot"
PART = 3800  # UTF-16 units of one message, under the 4096 of Telegram with room for a note
ALERT_BYTES = 65536  # of one pushback
POLL = 50  # seconds of one long poll
WAITS = (1, 3)  # seconds between the tries of one message
NOT_WHOLE = "PART OF THIS BRIEF FAILED TO SEND. Approve it only on agent-top."
MASKED = "MASKED: what you read here is not what is sent to the Chief of Staff. Approve it only on agent-top."


class Down(Exception):
    """Telegram did not take or give; `wait` = the seconds it asked for. It carries no text of the request."""

    def __init__(self, wait: int = 0) -> None:
        super().__init__("Telegram cannot be reached")
        self.wait = wait


@dataclasses.dataclass
class Pending:
    ask: Any
    sha: str  # of the text of the brief
    allow: bool = False  # set only when all of it went out as it is


def path() -> str:
    return os.path.join(os.path.dirname(_wteam.path()), "telegram.json")


def load(file: str = "") -> tuple[Bridge | None, str]:
    """(the bridge, "") · (None, "") without a file · (None, why) for a file that is not used."""
    file = file or path()
    if not os.path.lexists(file):
        return None, ""
    no = f"Telegram is off, {file}: "
    if not hasattr(os, "getuid"):
        return None, no + "not supported on this system"
    try:
        fd = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None, no + "it is a symlink or cannot be opened"
    with open(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            return None, no + "it has to be a file of yours that nobody else can read (chmod 600)"
        try:
            d = json.loads(f.read(4096))
            token, chat_id = d["token"], d["chat_id"]
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            token, chat_id = None, None
    if not (isinstance(token, str) and re.fullmatch(r"\d+:[A-Za-z0-9_-]+", token) and type(chat_id) is int and chat_id > 0):
        return None, no + 'it has to be {"token": "...", "chat_id": <your id, a number above 0>}'
    return Bridge(token, chat_id), ""


def start() -> tuple[Bridge | None, str]:
    bridge, why = load()
    if bridge:
        for work in (bridge._sends, bridge._polls):
            threading.Thread(target=work, daemon=True).start()
    return bridge, why


def help_text(bridge: Bridge | None, why: str) -> str:
    state = why or ("Telegram is off: there is no config file." if not bridge else "Telegram is ON.")
    if bridge and bridge.down:
        state = "Telegram is on, but it cannot be reached now."
    file = path()
    ask = (
        f'python3 -c \'import json,urllib.request as u; t=json.load(open("{file}"))["token"]; '
        'print({x["message"]["chat"]["id"] for x in json.load(u.urlopen("https://api.telegram.org/bot"+t+"/getUpdates"))'
        '["result"] if "message" in x})\''
    )
    return "\n".join([
        state,
        "Setup:",
        "1. In Telegram, message @BotFather: /newbot, and take the token.",
        "2. Open your new bot and press Start, then send it one message.",
        f"3. install -m 600 /dev/null {file}",
        '4. Write into it, with an editor: {"token": "<the token>", "chat_id": 0}',
        f"5. Your id is what this prints: {ask}",
        "6. Put that number in place of the 0, and restart agent-top.",
        "It works only while agent-top is open. docs/SUPERVISOR_LINK.md has the limits.",
    ])  # fmt: skip


def split(text: str, room: int = PART) -> list[str]:
    """`text` in messages of at most `room` UTF-16 units, cut at the end of a line where one fits."""
    parts, now, used = [], "", 0
    for line in text.splitlines(keepends=True):
        size = len(line.encode("utf-16-le", "replace")) // 2
        if now and used + size > room:
            parts.append(now)
            now, used = "", 0
        while size > room:  # one long line
            cut = room // 2  # characters: two units each at most
            parts.append(line[:cut])
            line = line[cut:]
            size = len(line.encode("utf-16-le", "replace")) // 2
        now, used = now + line, used + size
    return [*parts, now] if now else parts


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


class Bridge:
    def __init__(self, token: str, chat_id: int) -> None:
        self._token, self.chat = token, chat_id
        self._open: Any = urllib.request.urlopen
        self.out: queue.Queue[tuple[str, Any]] = queue.Queue()  # ("say", (text, nonce, masked)) · ("answer", (id, text))
        self.got: queue.Queue[tuple[str, str, str]] = queue.Queue()  # (a or d, nonce, id of the callback) of the owner
        self.pending: dict[str, Pending] = {}  # nonce -> the brief that its buttons answer
        self.offset: int | None = None  # None = what was queued before this start is not discarded yet
        self.down = False
        self.stop = threading.Event()

    # -- the network, on the daemon threads --

    def call(self, method: str, data: dict[str, Any], timeout: float = 20) -> Any:
        wait = 0
        try:
            url = f"{API}{self._token}/{method}"
            req = urllib.request.Request(url, json.dumps(data).encode(), {"Content-Type": "application/json"})
            with self._open(req, timeout=timeout) as r:
                said = json.loads(r.read())
            if said["ok"] is True:
                self.down = False
                return said["result"]
        except urllib.error.HTTPError as e:
            with contextlib.suppress(Exception):
                wait = min(int(json.loads(e.read())["parameters"]["retry_after"]), 60)
        except Exception:  # whatever it is, its text may hold the URL
            pass
        self.down = True
        raise Down(wait)  # outside of the handlers: no context that holds the URL

    def _message(self, text: str, buttons: list[tuple[str, str]] | None = None) -> bool:
        data: dict[str, Any] = {"chat_id": self.chat, "text": text}  # no parse_mode: nothing of the text is read as markup
        if buttons:
            data["reply_markup"] = {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in buttons]]}
        for wait in (*WAITS, None):
            try:
                self.call("sendMessage", data)
                return True
            except Down as e:
                if wait is None or self.stop.wait(e.wait or wait):
                    break
        return False

    def say(self, text: str, nonce: str = "", masked: bool = False) -> None:
        """Send the whole text; with a nonce the last message has the buttons, and Approve only if all of it is there as it is."""
        parts = split(text)
        if len(parts) > 1:
            parts = [f"[{n}/{len(parts)}]\n{p}" for n, p in enumerate(parts, 1)]
        p = self.pending.get(nonce)
        if not p:  # a pushback: it stops at the first part that fails, so that a brief behind it does not wait for the rest
            all(map(self._message, parts))
            return
        *first, last = parts
        whole = all([self._message(x) for x in first])  # all are tried
        deny = ("Deny", f"d:{nonce}")
        if whole and not masked:
            p.allow = True
            if self._message(last, [deny, ("Approve", f"a:{nonce}")]):
                return
        elif self._message(f"{last}\n\n{MASKED if masked else NOT_WHOLE}", [deny]):
            return
        p.allow = False
        self._message(NOT_WHOLE, [deny])

    def poll(self) -> None:
        """One `getUpdates`. The first one only finds where the queue ends: a button of before this start does nothing."""
        ask: dict[str, Any] = {"allowed_updates": ["callback_query"]}
        if self.offset is None:
            old = self.call("getUpdates", {**ask, "offset": -1, "timeout": 0})
            self.offset = old[-1]["update_id"] + 1 if old else 0
            return
        for u in self.call("getUpdates", {**ask, "offset": self.offset, "timeout": POLL}, POLL + 15):
            with contextlib.suppress(KeyError, TypeError, ValueError, AttributeError):
                self.offset = max(self.offset, int(u["update_id"]) + 1)
                self._take(u)

    def _take(self, u: dict[str, Any]) -> None:
        """Only a button that the owner pressed in his private chat with the bot; all else is dropped without an answer."""
        q = u["callback_query"]
        where = q["message"]["chat"]
        if where["type"] != "private" or any(type(i) is not int or i != self.chat for i in (where["id"], q["from"]["id"])):
            return
        verb, _, nonce = str(q["data"]).partition(":")
        if verb in ("a", "d"):
            self.got.put((verb, nonce, str(q["id"])))

    def _polls(self) -> None:
        wait = 1
        while not self.stop.is_set():
            try:
                self.poll()
                wait = 1
            except Exception as e:  # nothing ends this thread
                self.stop.wait(getattr(e, "wait", 0) or wait)
                wait = min(wait * 2, 60)

    def _sends(self) -> None:
        while not self.stop.is_set():
            kind, what = self.out.get()
            with contextlib.suppress(Exception):  # nothing ends this thread
                if kind == "say":
                    self.say(*what)
                else:
                    self.call("answerCallbackQuery", {"callback_query_id": what[0], "text": what[1][:190]})

    # -- the thread of the screen --

    def pump(self, app: Any) -> bool:
        """Do what the owner pressed, then queue what is new. True = something of agent-top changed."""
        changed = False
        while not self.got.empty():
            verb, nonce, ident = self.got.get()
            said = self.press(app, verb, nonce)
            app.v.msg = f"Telegram: {said}"
            self.out.put(("answer", (ident, said)))
            changed = True
        for ask in app._asks():
            if ask.held and "told" not in ask.__dict__:  # a request that was made anew is told anew
                ask.__dict__["told"] = True
                self._brief(ask)
        alerts, app.m.pool.alerted = app.m.pool.alerted, []
        for run in alerts:
            self._alert(run)
        return changed

    def press(self, app: Any, verb: str, nonce: str) -> str:
        """What the key in the dialog does, `Live.answer`, for the brief of this nonce and only once."""
        p = self.pending.get(nonce)
        if not p:
            return "no longer pending"
        root = app._root_of(p.ask)
        if root not in app.m.roots or not any(a is p.ask for a in root.asks) or _sha(p.ask.body) != p.sha:
            del self.pending[nonce]
            return "no longer pending"
        if verb == "a" and not p.allow:
            return "no Approve for this one: answer it on agent-top"
        del self.pending[nonce]  # before it is delivered
        app.v.msg = ""
        root.answer(p.ask, verb == "a")
        return app.v.msg or ("approved" if verb == "a" else "denied")

    def shown(self, text: str) -> tuple[str, bool]:
        """(the text for the phone, whether masking changed it). Hidden characters are named as the dialog names them."""
        seen = "\n".join(_winboard._reveal(_winboard._visible(x)) for x in text.split("\n"))
        clean = "\n".join(_winboard._UNSEEN.sub("", chat.clean(x)) for x in re.split(r"\r\n?|\n", text))
        # first without the hidden characters: one in the middle of a secret would hide it from the patterns
        for s in (clean, seen):
            out = redact.mask_text(s).replace(self._token, redact.REDACTED)
            if out != s:
                return out, True
        return seen, False

    def _brief(self, ask: Any) -> None:
        nonce = secrets.token_urlsafe(16)
        self.pending[nonce] = Pending(ask, _sha(ask.body))
        head, _ = self.shown("\n".join([ask.tool, ask.why, *(ask.detail() if ask.detail else [])]))
        body, masked = self.shown(ask.body)
        self.out.put(("say", (f"{head}\n\n{body}", nonce, masked)))

    def _alert(self, run: Any) -> None:
        text = run.alert  # cut; the outbox has the whole of it
        with contextlib.suppress(OSError, ValueError):
            file = os.path.join(_wpool.where(run.folder), "outbox", f"{run.alert_id}.md")
            flags = getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
            with open(os.open(file, os.O_RDONLY | flags), "rb") as f:  # this is the thread of the screen
                raw = f.read(ALERT_BYTES + 1) if stat.S_ISREG(os.fstat(f.fileno()).st_mode) else b""
            if raw:
                text = raw[:ALERT_BYTES].decode("utf-8", "replace")
            if len(raw) > ALERT_BYTES:
                text += f"\n[cut: the whole text is in {file}]"
        head = f"PUSHBACK_ALERT alert_id={run.alert_id} brief_id={run.brief} role={run.role} job={run.title}"
        self.out.put(("say", (self.shown(f"{head}\n\n{text}")[0],)))
