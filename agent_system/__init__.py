"""Agent System: Domain-Agnostic Cognitive Agent Framework."""

from __future__ import annotations

__version__: str


def __getattr__(name: str) -> str:
    """Resolve ``__version__`` on first use: importing importlib.metadata is too slow for hooks that never read it."""
    if name != "__version__":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from importlib.metadata import PackageNotFoundError, version

    try:
        resolved = version("agent-system")
    except PackageNotFoundError:  # source tree without installed distribution metadata
        resolved = "0.5.1+dev"
    globals()["__version__"] = resolved
    return resolved
