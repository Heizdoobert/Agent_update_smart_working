"""Agent-writable memory inbox (F-7, GAP-10).

Agent proposals land in ``memory/inbox/inbox.db``; a human later approves them into
``memory/approved/approved.db`` (``APPROVED_DDL``). The MCP tool ``inbox_add``
(B3-T5) calls ``inbox_add`` as uid ``agent``, so this module writes only the inbox
database and raises only ``LearnRejected`` or ``OSError``. Every field is screened
before the database file is created, so a refusal writes nothing.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path

from agent_system.memory.learn_gate import LearnRejected, screen

__all__ = [
    "APPROVED_DB",
    "APPROVED_DDL",
    "INBOX_DB",
    "inbox_add",
    "inbox_import",
    "row_sha",
]

INBOX_DB = Path("/var/lib/agent-bridge/memory/inbox/inbox.db")
APPROVED_DB = Path("/var/lib/agent-bridge/memory/approved/approved.db")
APPROVED_DDL: str = (
    "CREATE TABLE IF NOT EXISTS approved(sha256 TEXT PRIMARY KEY, kind TEXT NOT NULL, key TEXT NOT NULL, "
    "text TEXT NOT NULL, source TEXT NOT NULL, approved_at REAL NOT NULL)"
)
INBOX_DDL = (
    "CREATE TABLE IF NOT EXISTS inbox(sha256 TEXT PRIMARY KEY, "
    "kind TEXT NOT NULL CHECK(kind IN ('mem','rcp')), key TEXT NOT NULL, text TEXT NOT NULL, "
    "source TEXT NOT NULL, created REAL NOT NULL)"
)
_KINDS = ("mem", "rcp")


def row_sha(kind: str, key: str, text: str, source: str) -> str:
    """sha256 hex of the JSON array ``[kind, key, text, source]`` (the row identity)."""
    payload = json.dumps([kind, key, text, source], ensure_ascii=False).encode("utf-8", "surrogatepass")
    return hashlib.sha256(payload).hexdigest()


def inbox_add(text: str, source: str, db: Path = INBOX_DB, *, kind: str = "mem", key: str = "") -> str:
    """Screen and store one proposal; return its row sha256. Repeats are ignored (INSERT OR IGNORE).

    Raises ``LearnRejected`` before touching ``db`` if any field is refused, and
    ``OSError`` for any filesystem or SQLite failure.
    """
    if kind not in _KINDS:
        raise LearnRejected("kind: must be 'mem' or 'rcp'")
    screen(text, "text")
    screen(source, "source")
    if key:
        screen(key, "key")
    sha = row_sha(kind, key, text, source)
    existed = db.exists()
    try:
        with contextlib.closing(sqlite3.connect(db)) as con:
            con.execute("PRAGMA journal_mode=DELETE")
            with con:
                con.execute(INBOX_DDL)
                con.execute(
                    "INSERT OR IGNORE INTO inbox(sha256, kind, key, text, source, created) VALUES (?, ?, ?, ?, ?, ?)",
                    (sha, kind, key, text, source, time.time()),
                )
    except sqlite3.Error as exc:
        raise OSError(f"inbox database error: {exc}") from exc
    if not existed:
        os.chmod(db, 0o644)
    return sha


def inbox_import(path: Path, db: Path = INBOX_DB) -> tuple[int, list[str]]:
    """Import JSONL proposals ``{"text", "source", "kind"?, "key"?}`` into the inbox.

    Returns ``(accepted, errors)``; each bad line is skipped and listed as
    ``line N: reason`` (the reason never quotes the line). Blank lines are ignored.
    """
    accepted = 0
    errors: list[str] = []
    for n, raw in enumerate(path.read_bytes().splitlines(), start=1):
        if not raw.strip():
            continue
        try:
            line = raw.decode("utf-8")
        except UnicodeDecodeError:
            errors.append(f"line {n}: not valid UTF-8")
            continue
        try:
            obj: object = json.loads(line)
        except (ValueError, RecursionError):
            errors.append(f"line {n}: not valid JSON")
            continue
        if not isinstance(obj, dict):
            errors.append(f"line {n}: not a JSON object")
            continue
        text = obj.get("text")
        source = obj.get("source")
        kind = obj.get("kind", "mem")
        key = obj.get("key", "")
        if not (isinstance(text, str) and isinstance(source, str) and isinstance(kind, str) and isinstance(key, str)):
            errors.append(f"line {n}: text, source, kind and key must be strings")
            continue
        try:
            inbox_add(text, source, db, kind=kind, key=key)
        except LearnRejected as exc:
            errors.append(f"line {n}: {exc}")
            continue
        accepted += 1
    return accepted, errors
