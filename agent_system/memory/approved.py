"""Read path for the human-approved memory store (F-7): read-only, a fresh connection per search."""

from __future__ import annotations

import argparse
import contextlib
import json
import re
import sqlite3
import sys
import urllib.parse
from dataclasses import asdict, dataclass
from pathlib import Path

from agent_system.memory.inbox import APPROVED_DB

__all__ = ["Hit", "approved_search", "main", "open_approved"]


@dataclass(frozen=True)
class Hit:
    sha256: str
    kind: str
    key: str
    text: str
    source: str
    score: int


def open_approved(path: Path = APPROVED_DB) -> sqlite3.Connection:
    """Open ``path`` read-only. ``immutable=1`` caches the file, so never keep the connection."""
    return sqlite3.connect(f"file:{urllib.parse.quote(str(path))}?mode=ro&immutable=1", uri=True)


def approved_search(query: str, top_k: int = 5, path: Path = APPROVED_DB) -> list[Hit]:
    """Rank approved rows by the number of query tokens they contain; ``[]`` if ``path`` is absent.

    Opens a new connection per call, so a store published later by ``os.replace`` is seen.
    """
    if not path.exists():
        return []
    tokens = re.findall(r"\w+", query.lower())[:8]
    with contextlib.closing(open_approved(path)) as con:
        rows = con.execute("SELECT sha256, kind, key, text, source FROM approved").fetchall()
    hits = [
        Hit(sha, kind, key, text, source, sum(t in f"{text} {key}".lower() for t in tokens))
        for sha, kind, key, text, source in rows
    ]
    ranked = sorted((h for h in hits if h.score > 0), key=lambda h: (-h.score, h.sha256))
    return ranked[: max(1, min(top_k, 10))]


def main(argv: list[str] | None = None) -> int:
    if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):  # inline: the deployed tree has no agent_system.utf8
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(prog="python -m agent_system.memory.approved")
    parser.add_argument("--query", required=True)
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--approved", type=Path, default=APPROVED_DB)
    args = parser.parse_args(argv)
    hits = approved_search(args.query, args.top_k, args.approved)
    sys.stdout.write(json.dumps([asdict(h) for h in hits], ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
