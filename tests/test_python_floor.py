"""Guard: codebase requires Python >= 3.14.

One check: sys.version_info, so a run on Python < 3.14 fails early.
"""
from __future__ import annotations

import sys


def test_python_floor_is_at_least_3_14():
    assert sys.version_info >= (3, 14), (
        f"agent-system requires Python >= 3.14, "
        f"running {sys.version_info.major}.{sys.version_info.minor}"
    )
