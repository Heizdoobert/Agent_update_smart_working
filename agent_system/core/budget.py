"""Context-window budget thresholds, shared by core and metrics.

Kept dependency-free: ``core`` must not import ``agent_system.metrics`` or
``agent_system.storage``. ``metrics.context_usage_pct`` wraps
:func:`context_usage` to keep its public ``Metric`` contract.
"""

from __future__ import annotations

CONTEXT_WARN = 30               # % of context window
CONTEXT_CRITICAL = 40           # % -> suggest "reset session"

_NO_DATA_ACTION = "no data — pass tokens_used + context window"
_CRITICAL_ACTION = "RESET SESSION NOW (context >40% — no summarization)"
_WARN_ACTION = "compact via handoff files (claude-progress.txt) before continuing"
_SAFE_ACTION = "continue"


def context_usage(tokens_used: int | None, window: int | None) -> tuple[float, str, str]:
    """Return ``(percent, level, action)`` for context usage.

    ``tokens_used=0`` is a valid measurement (empty context) and stays
    ``safe``; only ``None`` means "caller didn't measure".
    """
    if tokens_used is None or window is None or window <= 0:
        return (float("nan"), "no_data", _NO_DATA_ACTION)
    pct = min(100.0, (tokens_used / window) * 100.0)
    if pct >= CONTEXT_CRITICAL:
        return (round(pct, 1), "critical", _CRITICAL_ACTION)
    if pct >= CONTEXT_WARN:
        return (round(pct, 1), "warn", _WARN_ACTION)
    return (round(pct, 1), "safe", _SAFE_ACTION)
