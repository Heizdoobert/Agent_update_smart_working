"""Human review of the memory inbox: ``agent-system memory review`` (F-7, GAP-10).

The inbox belongs to uid ``agent``, so everything in it is hostile input: it is copied
first, every row sha256 is recomputed, and all output goes through ``esc``. An approval is
bound to the sha256 values on screen: the inbox is copied again after the prompt, and
nothing is published if a displayed row changed.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import os
import re
import sqlite3
import stat
import sys
import tempfile
import time
import unicodedata
import urllib.parse
from collections.abc import Callable
from pathlib import Path

from agent_system.memory import learn_gate
from agent_system.memory.approved import open_approved
from agent_system.memory.inbox import APPROVED_DB, APPROVED_DDL, INBOX_DB, row_sha

__all__ = ["ApprovedRow", "InboxRow", "cmd_review", "esc", "load_pending", "read_approved_rows", "review_publish", "snapshot_inbox"]

MAX_INBOX = 16 * 1024 * 1024  # bytes; the inbox belongs to uid agent, so a review must not copy an unbounded file
_NO_WINDOWS = "memory review is unsupported on Windows"


@dataclasses.dataclass(frozen=True)
class InboxRow:
    sha256: str
    kind: str
    key: str
    text: str
    source: str
    reason: str | None = None  # None = passed the screen


@dataclasses.dataclass(frozen=True)
class ApprovedRow:
    sha256: str
    kind: str
    key: str
    text: str
    source: str
    approved_at: float


def esc(s: str) -> str:
    """Make ``s`` safe to print: backslash, TAB, LF, invisible, space-like and combining characters are escaped."""
    out = []
    for c in s:
        if c in "\\\t\n":
            out.append({"\\": "\\\\", "\t": "\\t", "\n": "\\n"}[c])
        elif c != " " and (learn_gate.invisible(c) or unicodedata.category(c) in {"Zs", "Mn", "Me"}):
            cp = ord(c)
            out.append(f"\\x{cp:02x}" if cp < 0x100 else f"\\u{cp:04x}" if cp < 0x10000 else f"\\U{cp:08x}")
        else:
            out.append(c)
    return "".join(out)


def snapshot_inbox(src: Path, tmp_dir: Path) -> Path:
    """Copy the inbox to ``tmp_dir`` (0600). Refuses a symlink, anything but a regular file, or more than ``MAX_INBOX``."""
    if sys.platform == "win32":
        raise OSError(_NO_WINDOWS)
    dest = tmp_dir / "inbox.db"
    # O_NONBLOCK: a planted FIFO must not hang the open
    with open(os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as fin:
        if not stat.S_ISREG(os.fstat(fin.fileno()).st_mode):
            raise OSError(f"not a regular file: {src}")
        data = fin.read(MAX_INBOX + 1)  # bounded read, not st_size: the file can grow after a stat
        if len(data) > MAX_INBOX:
            raise OSError(f"larger than {MAX_INBOX} bytes: {src}")
        with open(os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as fout:
            fout.write(data)
    return dest


def _reason(stored: object, kind: object, key: object, text: object, source: object) -> str | None:
    if not (isinstance(kind, str) and isinstance(key, str) and isinstance(text, str) and isinstance(source, str)):
        return "bad column type"
    if row_sha(kind, key, text, source) != stored:
        return "sha256 mismatch"
    if kind not in ("mem", "rcp"):
        return "bad kind"
    try:
        learn_gate.screen(text, "text")
        learn_gate.screen(source, "source")
        if key:
            learn_gate.screen(key, "key")
    except learn_gate.LearnRejected as exc:
        return str(exc)
    return None


def load_pending(copy: Path, approved: set[str]) -> list[InboxRow]:
    """Read the pending rows of a snapshot, recomputing and screening every row."""
    with contextlib.closing(sqlite3.connect(f"file:{urllib.parse.quote(str(copy))}?mode=ro", uri=True)) as con:
        con.execute("PRAGMA query_only=ON")
        con.execute("PRAGMA trusted_schema=OFF")
        # Invalid UTF-8 becomes surrogates, which screen() refuses; by default it would abort the whole review
        con.text_factory = lambda b: b.decode("utf-8", "surrogateescape")
        # A view or a generated column can compute rows far larger than the file
        if con.execute("SELECT type FROM pragma_table_list('inbox') WHERE schema = 'main'").fetchall() != [("table",)] or con.execute(
            "SELECT 1 FROM pragma_table_xinfo('inbox') WHERE hidden"
        ).fetchone():
            raise sqlite3.DatabaseError("inbox is not a plain table")
        if con.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise sqlite3.DatabaseError("inbox failed quick_check")
        raw = con.execute("SELECT sha256, kind, key, text, source FROM inbox ORDER BY created, sha256").fetchall()
    rows: dict[str, InboxRow] = {}  # an agent-made table may lack the primary key: the first row of a sha256 wins
    for r in raw:
        sha, kind, key, text, source = (v if isinstance(v, str) else repr(v) for v in r)
        row = InboxRow(sha, kind, key, text, source, _reason(*r))
        if row.sha256 not in approved:
            rows.setdefault(row.sha256, row)
    return list(rows.values())


def read_approved_rows(path: Path) -> list[ApprovedRow]:
    """All published rows; ``[]`` if ``path`` is absent."""
    if not path.exists():
        return []
    with contextlib.closing(open_approved(path)) as con:
        return [ApprovedRow(*r) for r in con.execute("SELECT sha256, kind, key, text, source, approved_at FROM approved")]


def _fsync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def review_publish(rows: list[ApprovedRow], dest: Path) -> None:
    """Atomically replace ``dest`` with a read-only (0444) database holding exactly ``rows``."""
    if sys.platform == "win32":
        raise OSError(_NO_WINDOWS)
    tmp = dest.parent / f".approved.{os.getpid()}.tmp"
    os.close(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    try:
        with contextlib.closing(sqlite3.connect(tmp)) as con:
            con.execute("PRAGMA journal_mode=DELETE")
            con.execute(APPROVED_DDL)
            con.executemany("INSERT INTO approved VALUES (?, ?, ?, ?, ?, ?)", [dataclasses.astuple(r) for r in rows])
            con.commit()
        os.chmod(tmp, 0o444)
        _fsync(tmp)
        os.replace(tmp, dest)
        _fsync(dest.parent)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _pending(inbox: Path, dest: Path) -> list[InboxRow]:
    with tempfile.TemporaryDirectory() as d:
        try:
            copy = snapshot_inbox(inbox, Path(d))
        except FileNotFoundError:  # nothing was ever proposed
            return []
        return load_pending(copy, {r.sha256 for r in read_approved_rows(dest)})


def _line(r: InboxRow) -> str:
    status = "OK" if r.reason is None else f"REJECTED {r.reason}"
    return f"{esc(r.sha256)}\t{esc(r.kind)}\t{status}\t{esc(r.text[:80])}\n"


def _show(r: InboxRow) -> str:
    status = "OK" if r.reason is None else f"REJECTED {r.reason}"
    fields = (("sha256", r.sha256), ("kind", r.kind), ("key", r.key), ("source", r.source), ("text", r.text))
    return f"status: {status}\n" + "".join(f"{name}: {esc(value)}\n" for name, value in fields)


def _refuse(message: str) -> int:
    sys.stderr.write(message + "\n")
    return 3


def cmd_review(args: argparse.Namespace, *, read_tty: Callable[[str], str] | None = None) -> int:
    """List, show or approve inbox rows. Exit 0 ok, 2 usage, 3 refused, 4 no human terminal."""
    shas = [s for s in (args.show, args.approve) if s is not None]
    if len(shas) + args.approve_all > 1 or not all(re.fullmatch(r"[0-9a-f]{64}", s) for s in shas):
        sys.stderr.write("usage: memory review [--show SHA | --approve SHA | --approve-all]; SHA is 64 lowercase hex digits\n")
        return 2
    if (args.approve or args.approve_all) and not learn_gate.human_tty():
        sys.stderr.write("APPROVAL_REQUIRED: memory review needs a human terminal\n")
        return 4
    if sys.platform == "win32":
        return _refuse(f"error: {_NO_WINDOWS}")
    try:
        return _review(args, shas[0] if shas else None, read_tty or learn_gate.read_tty)
    except (OSError, sqlite3.Error) as exc:
        return _refuse(f"error: {esc(str(exc))}")


def _review(args: argparse.Namespace, sha: str | None, read_tty: Callable[[str], str]) -> int:
    inbox = Path(args.inbox or INBOX_DB)
    dest = Path(args.approved or APPROVED_DB)
    out = sys.stdout
    rows = _pending(inbox, dest)
    if sha:
        rows = [r for r in rows if r.sha256 == sha]
        if not rows:
            return _refuse(f"not pending: {sha}")
        out.write(_show(rows[0]))
        if args.show:
            return 0
        if rows[0].reason is not None:
            return _refuse(f"rejected: {sha}; nothing approved")
        chosen, answer, prompt = rows, "1", "Type 1 to approve this row: "
    else:
        chosen = [r for r in rows if r.reason is None]
        n = len(chosen)
        if args.approve_all:
            out.write(f"{n} OK, {len(rows) - n} REJECTED\n")
        # An approval covers the whole row, so --approve-all shows all of it; only the plain list is cut
        out.writelines(_show(r) if args.approve_all and r.reason is None else _line(r) for r in rows)
        if not args.approve_all:
            return 0
        if not n:
            out.write("approved 0\n")
            return 0
        answer, prompt = str(n), f"Type {n} to approve these {n} items: "
    out.flush()  # the rows must be on screen before the prompt, which goes straight to /dev/tty
    if read_tty(prompt) != answer:
        return _refuse("not confirmed; nothing approved")
    now = {r.sha256: r for r in _pending(inbox, dest)}
    for r in chosen:
        if now.get(r.sha256) != r:
            return _refuse(f"changed since display: {r.sha256}; nothing approved")
    stamp = time.time()
    new = [ApprovedRow(r.sha256, r.kind, r.key, r.text, r.source, stamp) for r in chosen]
    review_publish(read_approved_rows(dest) + new, dest)
    out.write(f"approved {len(new)}\n")
    return 0
