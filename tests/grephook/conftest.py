"""The tree-sitter grammar cache is verified against the real HOME (a different HOME makes it discard cached grammars)."""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest

_REAL = {k: os.environ[k] for k in ("HOME", "USERPROFILE") if os.environ.get(k)}


@pytest.fixture(autouse=True)
def _real_home_for_grammar_cache(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for k, v in _REAL.items():
        monkeypatch.setenv(k, v)
    yield

