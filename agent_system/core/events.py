"""Opt-in event lines on stderr (stdlib only, runtime-truth Slice 1).

Off unless ``AGENT_SYSTEM_EVENTS=1``; the flag is read on every call. An enabled
event is one JSON line on ``sys.stderr``. stdout is the JSON-RPC channel and is
never written here. ``emit`` never raises: a failed event is dropped and counted
in ``dropped_count()``.
"""

from __future__ import annotations

import json
import os
import sys
import uuid
from contextvars import ContextVar, Token
from typing import Final

ENV_FLAG: Final = "AGENT_SYSTEM_EVENTS"
EVENT_KINDS: Final[frozenset[str]] = frozenset(
    {"tool_error", "budget_violation", "session_accounting_failed", "stdio_write_failed"}
)

_correlation: ContextVar[str | None] = ContextVar("agent_system_correlation", default=None)
_dropped: int = 0


def enabled() -> bool:
    return os.environ.get(ENV_FLAG) == "1"


def new_correlation_id() -> str:
    return uuid.uuid4().hex


def bind_correlation(cid: str) -> Token[str | None]:
    return _correlation.set(cid)


def reset_correlation(token: Token[str | None]) -> None:
    _correlation.reset(token)


def dropped_count() -> int:
    return _dropped


def _fmt(value: object) -> object:
    if isinstance(value, int):
        return value
    try:
        return str(value)
    except Exception:
        return f"<unformattable: {type(value).__name__}>"


def emit(kind: str, message: object, /, **fields: object) -> None:
    """Write one event line to stderr. Never raises; failures are counted."""
    global _dropped
    try:
        if not enabled():
            return
        if kind not in EVENT_KINDS:
            _dropped += 1
            return
        record: dict[str, object] = {name: _fmt(value) for name, value in fields.items()}
        record.update(kind=kind, correlation_id=_correlation.get(), message=_fmt(message))
        line = json.dumps(record)
        stream = sys.stderr
        if stream is None:
            # print(file=None) would fall back to stdout, which is the JSON-RPC channel.
            _dropped += 1
            return
        print(line, file=stream, flush=True)
    except Exception:
        _dropped += 1
