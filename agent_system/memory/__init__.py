"""3-Tier Memory System: Episodic, Semantic (FTS5 + BM25 Fallback), and Scratchpad.

The three classes load on first use: the inbox, review and MCP server modules in this
package must import only the stdlib, without numpy or the SQLite store.
"""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .episodic import EpisodicMemory
    from .scratchpad import WorkingScratchpad
    from .semantic import SemanticMemory

__all__ = ["EpisodicMemory", "SemanticMemory", "WorkingScratchpad"]

_LAZY = {"EpisodicMemory": "episodic", "SemanticMemory": "semantic", "WorkingScratchpad": "scratchpad"}


def __getattr__(name: str) -> Any:
    if name not in _LAZY:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(import_module(f"{__name__}.{_LAZY[name]}"), name)
