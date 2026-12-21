"""Point the tree-sitter grammar cache at the real home (the root conftest pins HOME to a tmp dir)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

_REAL_CACHE = str(Path.home() / ".cache")
FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def _real_grammar_cache(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("GREPHOOK_TS_CACHE", os.environ.get("GREPHOOK_TS_CACHE", _REAL_CACHE))
    yield
