from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import venv
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CHECKER = ROOT / "scripts" / "check_static.py"


def _fixture(tmp_path: Path, source: str) -> Path:
    package = tmp_path / "agent_system"
    package.mkdir()
    (package / "__init__.py").write_text(source, encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text("[project]\ndependencies=[]\n", encoding="utf-8")
    return package


def _check(package: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CHECKER), "--root", str(package), "--imports", "--exports"],
        capture_output=True,
        text=True,
        check=False,
    )


def test_static_checker_rejects_undeclared_import(tmp_path: Path) -> None:
    result = _check(_fixture(tmp_path, "import definitely_not_declared\n"))
    assert result.returncode == 1
    assert "undeclared import" in result.stderr


def test_static_checker_rejects_import_cycle(tmp_path: Path) -> None:
    package = _fixture(tmp_path, "")
    (package / "a.py").write_text("from agent_system.b import value\n", encoding="utf-8")
    (package / "b.py").write_text("from agent_system.a import value\nvalue = 1\n", encoding="utf-8")
    result = _check(package)
    assert result.returncode == 1
    assert "import cycle" in result.stderr


def test_static_checker_rejects_missing_export(tmp_path: Path) -> None:
    result = _check(_fixture(tmp_path, '__all__ = ["missing"]\n'))
    assert result.returncode == 1
    assert "__all__ exports missing name missing" in result.stderr


def test_static_checker_accepts_resolved_barrel(tmp_path: Path) -> None:
    package = _fixture(tmp_path, 'from .value import answer\n__all__ = ["answer"]\n')
    (package / "value.py").write_text("answer = 42\n", encoding="utf-8")
    result = _check(package)
    assert result.returncode == 0


def test_static_checker_accepts_conditional_module_binding(tmp_path: Path) -> None:
    package = _fixture(tmp_path, 'try:\n    __version__ = "dev"\nexcept Exception:\n    __version__ = "fallback"\n')
    (package / "consumer.py").write_text("from agent_system import __version__\n", encoding="utf-8")
    result = _check(package)
    assert result.returncode == 0


@pytest.mark.parametrize("statement", ["from . import missing", "from . import value, missing", "from .. import missing"])
def test_static_checker_rejects_missing_relative_aliases(tmp_path: Path, statement: str) -> None:
    package = _fixture(tmp_path, "")
    (package / "value.py").write_text("answer = 42\n", encoding="utf-8")
    (package / "consumer.py").write_text(statement + "\n", encoding="utf-8")
    result = _check(package)
    assert result.returncode == 1, result.stderr
    assert "missing" in result.stderr or "unresolved local import" in result.stderr


def test_static_checker_accepts_relative_module_and_attribute(tmp_path: Path) -> None:
    package = _fixture(tmp_path, "answer = 42\n")
    (package / "value.py").write_text("value = 1\n", encoding="utf-8")
    (package / "consumer.py").write_text("from . import value, answer\n", encoding="utf-8")
    result = _check(package)
    assert result.returncode == 0, result.stderr


def test_static_checker_rejects_mixed_alias_cycle(tmp_path: Path) -> None:
    package = _fixture(tmp_path, "value = 1\nfrom .a import token\n")
    (package / "a.py").write_text("from agent_system import child, value\ntoken = 1\n", encoding="utf-8")
    (package / "child.py").write_text("", encoding="utf-8")
    result = _check(package)
    assert result.returncode == 1, result.stderr
    assert "import cycle: agent_system -> agent_system.a -> agent_system" in result.stderr


def test_static_checker_accepts_acyclic_mixed_aliases(tmp_path: Path) -> None:
    package = _fixture(tmp_path, "value = 1\n")
    (package / "a.py").write_text("from agent_system import child, value\ntoken = 1\n", encoding="utf-8")
    (package / "child.py").write_text("", encoding="utf-8")
    result = _check(package)
    assert result.returncode == 0, result.stderr
    assert "import cycle" not in result.stderr


def test_static_checker_accepts_child_only_barrel(tmp_path: Path) -> None:
    package = _fixture(tmp_path, "from . import child\n")
    (package / "child.py").write_text("", encoding="utf-8")
    result = _check(package)
    assert result.returncode == 0, result.stderr
    assert "import cycle" not in result.stderr


@pytest.mark.parametrize("symbol, expected", [("answer", 0), ("missing", 1)])
def test_static_checker_resolves_relative_package_base(tmp_path: Path, symbol: str, expected: int) -> None:
    package = _fixture(tmp_path, "")
    nested = package / "nested"
    nested.mkdir()
    (nested / "value.py").write_text("answer = 42\n", encoding="utf-8")
    (nested / "__init__.py").write_text(f"from .value import {symbol}\n", encoding="utf-8")
    result = _check(package)
    assert result.returncode == expected, result.stderr


@pytest.mark.parametrize(
    "declaration, expected",
    [
        ('__all__ = ["present"] + ["missing"]', 1),
        ('__all__ = ["present"] + []', 0),
        ('__all__ = ("present",) + ()', 0),
        ('__all__: list[str] = ["missing"]', 1),
        ('__all__ = []; __all__ += ["missing"]', 1),
    ],
)
def test_static_checker_validates_literal_export_writes(tmp_path: Path, declaration: str, expected: int) -> None:
    result = _check(_fixture(tmp_path, "present = 1\n" + declaration + "\n"))
    assert result.returncode == expected, result.stderr
    assert "unverified" not in result.stderr


@pytest.mark.parametrize(
    "declaration",
    [
        'if True:\n    __all__ = ["missing"]',
        '__all__ = []; __all__.append("missing")',
        '__all__ = list(("missing",))',
        '__all__ = []; __all__[0:0] = ["missing"]',
    ],
)
def test_static_checker_reports_unsupported_export_writes(tmp_path: Path, declaration: str) -> None:
    result = _check(_fixture(tmp_path, declaration + "\n"))
    assert result.returncode == 0, result.stderr
    assert "__all__ unverified" in result.stderr


def test_static_checker_ignores_function_local_exports(tmp_path: Path) -> None:
    result = _check(_fixture(tmp_path, 'present = 1\n__all__ = ["present"]\ndef function():\n    __all__ = ["missing"]\n'))
    assert result.returncode == 0, result.stderr
    assert "unverified" not in result.stderr


@pytest.mark.parametrize("statement", ["import pytest", "from pytest import fixture", "import numpy", "from numpy import array"])
def test_static_checker_rejects_optional_imports_outside_boundary(tmp_path: Path, statement: str) -> None:
    package = _fixture(tmp_path, "")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\ndependencies=[]\n[project.optional-dependencies]\ntest=["pytest"]\n', encoding="utf-8"
    )
    (package / "consumer.py").write_text(statement + "\n", encoding="utf-8")
    result = _check(package)
    assert result.returncode == 1, result.stderr
    assert "undeclared import" in result.stderr


@pytest.mark.parametrize("statement", ["import numpy", "from numpy import array", "import fastembed", "from fastembed import TextEmbedding"])
def test_static_checker_reports_exact_optional_embedder_boundary(tmp_path: Path, statement: str) -> None:
    package = _fixture(tmp_path, "")
    memory = package / "memory"
    memory.mkdir()
    (memory / "__init__.py").write_text("", encoding="utf-8")
    (memory / "embedder.py").write_text(statement + "\n", encoding="utf-8")
    result = _check(package)
    assert result.returncode == 0, result.stderr
    assert "optional dependency" in result.stderr
    assert "unverified" in result.stderr


def test_hook_refuses_partial_staging(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / ".githooks").mkdir()
    (repo / "scripts").mkdir()
    (repo / ".githooks" / "pre-commit").write_bytes((ROOT / ".githooks" / "pre-commit").read_bytes())
    (repo / ".githooks" / "pre-commit").chmod(0o755)
    (repo / "scripts" / "check_static.py").write_text("", encoding="utf-8")
    (repo / "probe.txt").write_text("staged\nworking\n", encoding="utf-8")
    subprocess.run(["git", "add", "probe.txt"], cwd=repo, check=True)
    (repo / "probe.txt").write_text("staged\nunstaged\n", encoding="utf-8")
    result = subprocess.run(
        ["git", "-c", "user.name=Probe", "-c", "user.email=probe@example.invalid", "-c", "core.hooksPath=.githooks", "commit", "-m", "probe"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "partial staging" in result.stderr


def _hook_repo(tmp_path: Path, with_venv: bool = True) -> tuple[Path, dict[str, str]]:
    repo = tmp_path / "hook-repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / ".githooks").mkdir()
    (repo / "scripts").mkdir()
    (repo / "agent_system").mkdir()
    hook_path = repo / ".githooks" / "pre-commit"
    hook_path.write_bytes((ROOT / ".githooks" / "pre-commit").read_bytes())
    hook_path.chmod(0o755)
    (repo / "scripts" / "check_static.py").write_bytes((ROOT / "scripts" / "check_static.py").read_bytes())
    (repo / "agent_system" / "__init__.py").write_text("value = 1\n", encoding="utf-8")
    (repo / "pyproject.toml").write_text("[project]\ndependencies=[]\n", encoding="utf-8")
    bin_dir = repo / "bin"
    bin_dir.mkdir()
    # check_static runs `mypy` by name and `python -m mypy`; stub both so the hook
    # gates only its own logic. `-m` puts the repo root on sys.path, so the stub
    # package here is found without the real mypy installed.
    (repo / "mypy").mkdir()
    (repo / "mypy" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "mypy" / "__main__.py").write_text("raise SystemExit(0)\n", encoding="utf-8")
    for tool in ("ruff", "mypy"):
        if os.name == "nt":  # Windows only resolves PATHEXT-suffixed files
            tool_path = bin_dir / f"{tool}.cmd"
            tool_path.write_text("@exit /b 0\r\n", encoding="utf-8")
        else:
            tool_path = bin_dir / tool
            tool_path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            tool_path.chmod(0o755)
    # The hook runs only the project .venv python (beside the git common dir),
    # never a bare `python` from PATH; the interpreter dir is dropped from PATH.
    if with_venv:
        venv.create(repo / ".venv", with_pip=False, symlinks=os.name != "nt")
    # Windows env names are case-insensitive: keep one PATH key, not "PATH" beside "Path".
    env = dict(os.environ)
    path_key = next((k for k in env if k.upper() == "PATH"), "PATH")
    interpreter_dir = os.path.normcase(str(Path(sys.executable).parent))
    inherited = [p for p in env.get(path_key, "").split(os.pathsep) if p and os.path.normcase(p) != interpreter_dir]
    env[path_key] = os.pathsep.join([str(bin_dir), *inherited])
    return repo, env


def _commit(repo: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "git",
            "-c",
            "user.name=Probe",
            "-c",
            "user.email=probe@example.invalid",
            "-c",
            "core.hooksPath=.githooks",
            "commit",
            "-m",
            "probe",
        ],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_hook_clean_commit_passes(tmp_path: Path) -> None:
    repo, env = _hook_repo(tmp_path)
    subprocess.run(["git", "add", ".githooks", "scripts", "agent_system", "mypy", "pyproject.toml"], cwd=repo, check=True)
    result = _commit(repo, env)
    assert result.returncode == 0, result.stderr


def test_hook_static_error_commit_fails(tmp_path: Path) -> None:
    repo, env = _hook_repo(tmp_path)
    (repo / "agent_system" / "__init__.py").write_text("import undeclared_probe\n", encoding="utf-8")
    subprocess.run(["git", "add", ".githooks", "scripts", "agent_system", "mypy", "pyproject.toml"], cwd=repo, check=True)
    result = _commit(repo, env)
    assert result.returncode == 1
    assert "undeclared_probe" in result.stderr
    assert "undeclared import" in result.stderr or "Cannot find implementation or library stub" in result.stderr


def test_hook_refuses_untracked_python_input(tmp_path: Path) -> None:
    repo, env = _hook_repo(tmp_path)
    subprocess.run(["git", "add", ".githooks", "scripts", "agent_system", "mypy", "pyproject.toml"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "base"], cwd=repo, env={**env, "GIT_AUTHOR_NAME": "Probe", "GIT_AUTHOR_EMAIL": "probe@example.invalid", "GIT_COMMITTER_NAME": "Probe", "GIT_COMMITTER_EMAIL": "probe@example.invalid"}, check=True)
    (repo / "agent_system" / "untracked.py").write_text("value = 1\n", encoding="utf-8")
    result = _commit(repo, env)
    assert result.returncode == 1
    assert "untracked analysis input" in result.stderr


_GIT_ID = {
    "GIT_AUTHOR_NAME": "Probe",
    "GIT_AUTHOR_EMAIL": "probe@example.invalid",
    "GIT_COMMITTER_NAME": "Probe",
    "GIT_COMMITTER_EMAIL": "probe@example.invalid",
}


def test_hook_fails_closed_and_ignores_worktree_venv(tmp_path: Path) -> None:
    repo, env = _hook_repo(tmp_path, with_venv=False)
    subprocess.run(["git", "add", ".githooks", "scripts", "agent_system", "mypy", "pyproject.toml"], cwd=repo, check=True)
    result = _commit(repo, env)
    assert result.returncode == 1
    assert "no project .venv python" in result.stderr

    subprocess.run(["git", "commit", "-q", "-m", "base"], cwd=repo, env={**env, **_GIT_ID}, check=True)
    wt = tmp_path / "wt"
    subprocess.run(["git", "worktree", "add", "-q", str(wt)], cwd=repo, env=env, check=True)
    for stub in (wt / ".venv" / "bin" / "python", wt / ".venv" / "Scripts" / "python.exe"):
        stub.parent.mkdir(parents=True, exist_ok=True)
        stub.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        stub.chmod(0o755)
    (wt / "agent_system" / "__init__.py").write_text("value = 2\n", encoding="utf-8")
    subprocess.run(["git", "add", "agent_system"], cwd=wt, check=True)
    result = _commit(wt, env)
    assert result.returncode == 1
    assert "no project .venv python" in result.stderr


def test_tool_prefers_sibling_of_interpreter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spec = importlib.util.spec_from_file_location("check_static_probe", CHECKER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    tool = tmp_path / ("ruff.cmd" if os.name == "nt" else "ruff")
    tool.write_text("@exit /b 0\r\n" if os.name == "nt" else "#!/bin/sh\nexit 0\n", encoding="utf-8")
    tool.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python"))
    assert Path(module._tool("ruff")) == tool


@pytest.mark.skipif(os.name == "nt", reason="deploy/ shell scripts are Linux-only; bash -n needs a POSIX bash")
@pytest.mark.parametrize("name", ["bad.sh", "bad-launcher"])
def test_hook_static_gate_rejects_deploy_shell_syntax_error(tmp_path: Path, name: str) -> None:
    repo, env = _hook_repo(tmp_path)
    script = repo / "deploy" / "b1" / name
    script.parent.mkdir(parents=True)
    script.write_text("#!/usr/bin/env bash\nif true; then\n", encoding="utf-8")
    subprocess.run(["git", "add", ".githooks", "scripts", "agent_system", "mypy", "pyproject.toml", "deploy"], cwd=repo, check=True)
    result = _commit(repo, env)
    assert result.returncode == 1
    assert f"bash -n deploy/b1/{name}" in result.stderr  # git routes hook stdout to stderr
