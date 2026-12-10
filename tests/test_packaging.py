"""Guard: setuptools discovery must ship every subpackage in the wheel.

A bare ``include = ["agent_system"]`` matches only the top-level package, so
non-editable wheels would omit every subpackage (core/, memory/, mcp/, ...).
This asserts the pyproject include patterns cover all real packages without
needing setuptools installed in the test environment.
"""
from __future__ import annotations

import fnmatch
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _include_patterns() -> list[str]:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return data["tool"]["setuptools"]["packages"]["find"]["include"]


def _discovered_packages() -> list[str]:
    skip = {".venv", "venv", "build", "dist", "Archive", "tests", "__pycache__"}
    packages: list[str] = []
    for init in ROOT.rglob("__init__.py"):
        rel = init.parent.relative_to(ROOT)
        if any(part in skip for part in rel.parts):
            continue
        packages.append(".".join(rel.parts))
    return packages


def test_all_agent_system_subpackages_are_packaged():
    includes = _include_patterns()
    packages = [
        p for p in _discovered_packages()
        if p == "agent_system" or p.startswith("agent_system.")
    ]
    assert packages, "no agent_system packages discovered"
    missing = [
        p for p in packages
        if not any(fnmatch.fnmatchcase(p, pattern) for pattern in includes)
    ]
    assert not missing, (
        f"pyproject include={includes!r} drops subpackages from the wheel: {missing}"
    )


def test_top_level_package_is_packaged():
    includes = _include_patterns()
    assert any(fnmatch.fnmatchcase("agent_system", p) for p in includes)
