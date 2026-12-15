"""Path containment check shared by the plugin and skill registries."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path


def is_within_roots(path: Path, roots: Iterable[Path]) -> bool:
    """Return True when ``path`` resolves to a location under one of the (resolved) ``roots``."""
    resolved = path.resolve()
    for root in roots:
        try:
            resolved.relative_to(root)
            return True
        except ValueError:
            continue
    return False
