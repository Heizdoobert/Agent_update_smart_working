"""Agent System: Domain-Agnostic Cognitive Agent Framework."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("agent-system")
except PackageNotFoundError:  # source tree without installed distribution metadata
    __version__ = "0.5.1+dev"
