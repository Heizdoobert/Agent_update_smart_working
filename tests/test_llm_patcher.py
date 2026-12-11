"""Hardening tests for the opt-in LLM patcher. Never calls the real claude binary:
a fake CLI script is supplied through AGENT_SYSTEM_CLAUDE."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from agent_system.core.contracts import DiagnosticItem
from agent_system.reflection import llm_patcher
from agent_system.reflection.adapters.python_ast import PythonAstCritic
from agent_system.reflection.critic import CriticEngine
from agent_system.reflection.llm_patcher import claude_patcher
from agent_system.reflection.reflector import SelfReflector

ORIGINAL = "def f(x=[]):\n    return x\n"
FIX = "def f(x=None):\n    return [] if x is None else x\n"
DIAG = [DiagnosticItem(code="MUTABLE_DEFAULT_ARG", message="mutable default argument", line=1)]

FAKE = """#!{python}
import json, os, sys
d = {state!r}
sys.stdin.read()
with open(os.path.join(d, "calls.txt"), "a") as f:
    f.write("call\\n")
with open(os.path.join(d, "cwd.txt"), "w") as f:
    f.write(os.getcwd())
with open(os.path.join(d, "env.json"), "w") as f:
    json.dump(dict(os.environ), f)
mode = open(os.path.join(d, "mode.txt")).read().strip()
if mode == "fail":
    sys.exit(3)
if mode == "nonjson":
    print("definitely not json")
    sys.exit(0)
body = open(os.path.join(d, "candidate.txt")).read()
print(json.dumps({{"is_error": mode == "iserror", "result": body}}))
"""


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Install a fake claude CLI. Returns a setter for (mode, candidate) and the state dir."""
    state = tmp_path / "state"
    state.mkdir()
    script = tmp_path / "fake-claude"
    script.write_text(FAKE.format(python=sys.executable, state=str(state)), encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setenv("AGENT_SYSTEM_CLAUDE", str(script))

    def configure(candidate: str, mode: str = "ok") -> Path:
        (state / "candidate.txt").write_text(candidate, encoding="utf-8")
        (state / "mode.txt").write_text(mode, encoding="utf-8")
        return state

    return configure


def _calls(state: Path) -> int:
    path = state / "calls.txt"
    return len(path.read_text().splitlines()) if path.exists() else 0


def test_valid_fix_is_accepted(fake) -> None:
    state = fake(FIX)
    assert claude_patcher()(ORIGINAL, DIAG).strip() == FIX.strip()
    assert _calls(state) == 1


@pytest.mark.parametrize("mode", ["fail", "nonjson", "iserror"])
def test_error_outputs_fall_back_to_original(fake, mode: str) -> None:
    fake(FIX, mode=mode)
    assert claude_patcher()(ORIGINAL, DIAG) == ORIGINAL


def test_candidate_adding_import_is_rejected(fake) -> None:
    fake("import subprocess\n" + FIX)
    assert claude_patcher()(ORIGINAL, DIAG) == ORIGINAL


def test_candidate_adding_call_is_rejected(fake) -> None:
    fake("def f(x=None):\n    print(x)\n    return [] if x is None else x\n")
    assert claude_patcher()(ORIGINAL, DIAG) == ORIGINAL


def test_candidate_dropping_top_level_function_is_rejected(fake) -> None:
    original = "def f(x=[]):\n    return x\n\n\ndef g(y):\n    return y + 1\n"
    fake("def f(x=None):\n    return [] if x is None else x\n")
    assert claude_patcher()(original, DIAG) == original


def test_drastically_shorter_candidate_is_rejected(fake) -> None:
    original = "def f(x=[]):\n    a = 1\n    b = 2\n    c = 3\n    d = 4\n    return x\n"
    fake("def f(x=None):\n    pass\n")
    assert claude_patcher()(original, DIAG) == original


def test_unparseable_candidate_is_rejected(fake) -> None:
    fake("def f(x=[:\n")
    assert claude_patcher()(ORIGINAL, DIAG) == ORIGINAL


def test_child_runs_in_scratch_cwd_not_caller_cwd(fake, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    caller = tmp_path / "caller"
    caller.mkdir()
    monkeypatch.chdir(caller)
    state = fake(FIX)
    claude_patcher()(ORIGINAL, DIAG)
    child_cwd = Path((state / "cwd.txt").read_text())
    assert child_cwd.resolve() != caller.resolve()


def test_child_env_is_allowlisted(fake, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SECRET_TOKEN", "s3cret")
    monkeypatch.setenv("NO_SANDBOX", "1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k-test")
    state = fake(FIX)
    claude_patcher()(ORIGINAL, DIAG)
    env = json.loads((state / "env.json").read_text())
    assert "SECRET_TOKEN" not in env
    assert "NO_SANDBOX" not in env
    assert env.get("ANTHROPIC_API_KEY") == "k-test"
    assert "PATH" in env


def test_missing_binary_returns_original_without_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENT_SYSTEM_CLAUDE", raising=False)
    monkeypatch.setattr(llm_patcher.shutil, "which", lambda _name: None)
    assert claude_patcher()(ORIGINAL, DIAG) == ORIGINAL


def test_one_model_call_per_reflect_run(fake) -> None:
    # A syntax error is not rule-fixable, so the reflector keeps asking the patcher while it
    # changes the artifact. The fake returns a different candidate every time; the cap must
    # let only the first call reach the model.
    broken = "def f(x:\n    return 1\n"
    state = fake("def f(x: int) -> int:\n    return 1\n# touched\n")
    reflector = SelfReflector(CriticEngine([PythonAstCritic()]), custom_patcher=claude_patcher(), max_iterations=3)
    reflector.reflect_and_patch(broken)
    assert _calls(state) == 1
