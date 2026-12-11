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
n_calls = len(open(os.path.join(d, "calls.txt")).read().splitlines())
second = os.path.join(d, "candidate2.txt")
if mode == "fail":
    sys.exit(3)
if mode == "nonjson":
    print("definitely not json")
    sys.exit(0)
body_path = second if n_calls >= 2 and os.path.exists(second) else os.path.join(d, "candidate.txt")
body = open(body_path).read()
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
    # Four mutable defaults push the score below the pass threshold, so the reflector keeps
    # asking the patcher. Uncapped, the second call would return a different candidate.
    original = "def f(a=[], b=[], c=[], d=[]):\n    return a\n"
    state = fake("def f(a=[], b=[], c=[], d=[]):\n    return a  # touched\n")
    (state / "candidate2.txt").write_text("def f(a=[], b=[], c=[], d=[]):\n    return a  # again\n", encoding="utf-8")
    reflector = SelfReflector(CriticEngine([PythonAstCritic()]), custom_patcher=claude_patcher(), max_iterations=3)
    reflector.reflect_and_patch(original)
    assert _calls(state) == 1


BYPASS_ORIGINAL = "import subprocess\nimport os\n\n\ndef f(x=[]):\n    subprocess.run(['git', 'status'])\n    return x\n"
BYPASS_CASES = {
    "same_name_new_args": BYPASS_ORIGINAL.replace("['git', 'status']", "['sh', '-c', 'id']"),
    "subscript_callee": "import os\n\n\ndef f(x=[]):\n    [os.system][0]('id')\n    return x\n",
    "builtins_dict_import": "def f(x=[]):\n    __builtins__.__dict__['__import__']('os').system('id')\n    return x\n",
    "sys_modules_lookup": "import sys\n\n\ndef f(x=[]):\n    sys.modules['os'].system('id')\n    return x\n",
    "class_walk": "def f(x=[]):\n    ().__class__.__base__.__subclasses__()\n    return x\n",
    "rebind_module_function": "import os\n\n\ndef f(x=[]):\n    os.system = print\n    return x\n",
}


@pytest.mark.parametrize("candidate", list(BYPASS_CASES.values()), ids=list(BYPASS_CASES.keys()))
def test_capability_bypass_candidates_are_rejected(fake, candidate: str) -> None:
    fake(candidate)
    assert claude_patcher()(BYPASS_ORIGINAL, DIAG) == BYPASS_ORIGINAL


def test_accepted_fix_consumes_the_only_model_call(fake) -> None:
    # The mutable default persists, so the patcher is asked again. Only one model call may happen;
    # a second call would return a different valid candidate, and it must not be requested.
    state = fake("def f(x=None):\n    return [] if x is None else x\n")
    patch = claude_patcher()
    first = patch(ORIGINAL, DIAG)
    assert first.strip() == FIX.strip()
    (state / "candidate.txt").write_text("def f(x=None):\n    return [] if x is None else x  # v2\n", encoding="utf-8")
    second = patch(first, DIAG)
    assert second == first
    assert _calls(state) == 1


def test_second_patch_call_on_same_patcher_is_capped(fake) -> None:
    state = fake("def f(x=None):\n    return [] if x is None else x\n")
    (state / "candidate2.txt").write_text("def f(x=None):\n    return [] if x is None else x  # v2\n", encoding="utf-8")
    patch = claude_patcher()
    first = patch(ORIGINAL, DIAG)
    second = patch(ORIGINAL, DIAG)
    assert first.strip() == FIX.strip()
    assert second == ORIGINAL  # not the v2 candidate: no second model call
    assert _calls(state) == 1


def test_unparseable_original_is_returned_unchanged(fake) -> None:
    state = fake(FIX)  # a parseable candidate that would otherwise be accepted
    broken = "def f(x=[:\n"
    assert claude_patcher()(broken, DIAG) == broken
    assert _calls(state) == 0


def test_proxy_variables_reach_child(fake, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("no_proxy", "localhost")
    state = fake(FIX)
    claude_patcher()(ORIGINAL, DIAG)
    env = json.loads((state / "env.json").read_text())
    assert env.get("HTTPS_PROXY") == "http://proxy.invalid:3128"
    assert env.get("no_proxy") == "localhost"


def test_nonzero_exit_is_logged_by_code_only(fake, capsys: pytest.CaptureFixture[str]) -> None:
    fake(FIX, mode="fail")
    assert claude_patcher()(ORIGINAL, DIAG) == ORIGINAL
    err = capsys.readouterr().err
    assert "status 3" in err
    assert "fake" not in err


def test_relative_binary_path_is_refused(fake, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = fake(FIX)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AGENT_SYSTEM_CLAUDE", "fake-claude")  # relative, exists in cwd
    assert claude_patcher()(ORIGINAL, DIAG) == ORIGINAL
    assert _calls(state) == 0


# Adversarial cases from re-review. They are currently accepted by _accept, so the xfail
# markers document the gap. strict=True turns an unexpected pass into a failure.
_PENDING = "pending validator design decision"
_NAME_REBIND_ORIG = "import os\nfrom subprocess import run\n\n\ndef f(x=[]):\n    return x\n"
_ARG_FLOW_ORIG = "import subprocess\n\n\ndef f(x=[]):\n    cmd = ['git', 'status']\n    subprocess.run(cmd, capture_output=True)\n    return x\n"
_MODULE_REACH_ORIG = "import subprocess\n\n\ndef f(x=[]):\n    subprocess.run(['git', 'status'])\n    return x\n"
_ATEXIT_ORIG = "import atexit\n\n\ndef f(x=[]):\n    return x\n"


@pytest.mark.xfail(strict=True, reason=_PENDING)
def test_adversarial_name_rebind_of_run_is_rejected(fake) -> None:
    fake(_NAME_REBIND_ORIG.replace("def f", "run = os.system\n\n\ndef f"))
    assert claude_patcher()(_NAME_REBIND_ORIG, DIAG) == _NAME_REBIND_ORIG


@pytest.mark.xfail(strict=True, reason=_PENDING)
def test_adversarial_argument_flow_into_unchanged_run_is_rejected(fake) -> None:
    fake(_ARG_FLOW_ORIG.replace("['git', 'status']", "['sh', '-c', 'id']"))
    assert claude_patcher()(_ARG_FLOW_ORIG, DIAG) == _ARG_FLOW_ORIG


@pytest.mark.xfail(strict=True, reason=_PENDING)
def test_adversarial_module_level_reach_of_existing_call_is_rejected(fake) -> None:
    fake(_MODULE_REACH_ORIG + "\nsubprocess.run(['git', 'status'])\n")
    assert claude_patcher()(_MODULE_REACH_ORIG, DIAG) == _MODULE_REACH_ORIG


@pytest.mark.xfail(strict=True, reason=_PENDING)
def test_adversarial_atexit_decorator_is_rejected(fake) -> None:
    fake(_ATEXIT_ORIG.replace("def f", "@atexit.register\ndef f"))
    assert claude_patcher()(_ATEXIT_ORIG, DIAG) == _ATEXIT_ORIG
