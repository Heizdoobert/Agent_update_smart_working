"""The tree-sitter grammar cache is verified against the real HOME (a different HOME makes it discard cached grammars)."""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest

_REAL_HOME = os.environ.get("HOME", "")


@pytest.fixture(autouse=True)
def _real_home_for_grammar_cache(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("HOME", _REAL_HOME)
    yield
