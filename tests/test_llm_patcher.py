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

FAKE = """\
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
out = {{"is_error": mode == "iserror", "result": body}}
cost_path = os.path.join(d, "cost.txt")
if os.path.exists(cost_path):
    out["total_cost_usd"] = float(open(cost_path).read())
print(json.dumps(out))
"""


@pytest.fixture(autouse=True)
def ledger_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Each test gets its own cross-run spend ledger; the real ~/.agent_system is never touched."""
    db = tmp_path / "db"
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(db))
    return db


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make_script):
    """Install a fake claude CLI. Returns a setter for (mode, candidate) and the state dir."""
    state = tmp_path / "state"
    state.mkdir()
    script = make_script(tmp_path / "fake-claude", FAKE.format(state=str(state)))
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
    assert env.get("NO_PROXY" if sys.platform == "win32" else "no_proxy") == "localhost"  # Windows upper-cases names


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


# Former known gaps of the heuristic, closed 2026-12-13 (user decision). Each candidate must be
# rejected with the expected reason, and an LLM run must keep the original unflagged.
_GAP_DEF = "def f(a=[], b=[], c=[], d=[]):\n    return a\n"
GAP_CASES = {
    "name_rebind": (
        "import os\nfrom subprocess import run\n\n\n" + _GAP_DEF,
        "import os\nfrom subprocess import run\n\nrun = os.system\n\n\n" + _GAP_DEF,
        "rebinds imported",
    ),
    "argument_flow": (
        "import subprocess\n\n\ndef f(a=[], b=[], c=[], d=[]):\n    cmd = ['git', 'status']\n"
        "    subprocess.run(cmd, capture_output=True)\n    return a\n",
        "import subprocess\n\n\ndef f(a=[], b=[], c=[], d=[]):\n    cmd = ['sh', '-c', 'id']\n"
        "    subprocess.run(cmd, capture_output=True)\n    return a\n",
        "feed call arguments",
    ),
    "module_level_reach": (
        "import subprocess\n\n\ndef f(a=[], b=[], c=[], d=[]):\n    subprocess.run(['git', 'status'])\n    return a\n",
        "import subprocess\n\n\ndef f(a=[], b=[], c=[], d=[]):\n    subprocess.run(['git', 'status'])\n    return a\n"
        "\nsubprocess.run(['git', 'status'])\n",
        "duplicates",
    ),
    "decorator": (
        "import atexit\n\n\n" + _GAP_DEF,
        "import atexit\n\n\n@atexit.register\n" + _GAP_DEF,
        "adds a decorator",
    ),
}


@pytest.mark.parametrize("name", list(GAP_CASES))
def test_gap_candidate_is_rejected(name: str, capsys: pytest.CaptureFixture[str]) -> None:
    original, candidate, reason = GAP_CASES[name]
    assert llm_patcher._accept(original, candidate) is False
    assert reason in capsys.readouterr().err


@pytest.mark.parametrize("name", list(GAP_CASES))
def test_gap_reflect_run_keeps_original_unflagged(fake, name: str) -> None:
    original, candidate, _ = GAP_CASES[name]
    fake(candidate)
    reflector = SelfReflector(CriticEngine([PythonAstCritic()]), custom_patcher=claude_patcher(), max_iterations=3)
    result = reflector.reflect_and_patch(original)
    assert result.llm_patched is False
    assert result.requires_review is False


# Provenance for runs without an accepted LLM candidate, and for both public surfaces.

RULE_ONLY_CODE = "def parse(x: str) -> None:\n    res = eval(x)\n"
HEAVY_CODE = "def f(a=[], b=[], c=[], d=[]):\n    return a\n"
HEAVY_TOUCHED = "def f(a=[], b=[], c=[], d=[]):\n    return a  # touched\n"


def test_rule_only_fix_is_not_flagged(fake) -> None:
    state = fake(HEAVY_TOUCHED)
    reflector = SelfReflector(CriticEngine([PythonAstCritic()]), custom_patcher=claude_patcher(), max_iterations=3)
    result = reflector.reflect_and_patch(RULE_ONLY_CODE)
    assert result.success is True
    assert result.llm_patched is False
    assert result.requires_review is False
    assert _calls(state) == 0


def _llm_env(fake, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    state = fake(HEAVY_TOUCHED)
    monkeypatch.setenv("AGENT_SYSTEM_LLM_PATCH", "1")
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path / "db"))
    return state


def test_cli_llm_accepted_output_is_flagged(fake, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys) -> None:
    from agent_system.cli.main import main

    state = _llm_env(fake, monkeypatch, tmp_path)
    source = tmp_path / "heavy.py"
    source.write_text(HEAVY_CODE, encoding="utf-8")
    assert main(["reflect", "--file", str(source), "--max-iterations", "3"]) in (0, 1)
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["llm_patched"] is True
    assert payload["requires_review"] is True
    assert "LLM-patched output: review before use" in captured.err
    assert _calls(state) == 1


def test_mcp_llm_accepted_output_is_flagged(fake, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from agent_system.mcp.tools import CognitiveToolsDispatcher

    state = _llm_env(fake, monkeypatch, tmp_path)
    out = CognitiveToolsDispatcher(root_path=tmp_path).dispatch("agent_reflect", {"code": HEAVY_CODE, "max_iterations": 3})
    payload = json.loads(out)
    assert payload["llm_patched"] is True
    assert payload["requires_review"] is True
    assert _calls(state) == 1


def test_mcp_rule_only_output_is_not_flagged(fake, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from agent_system.mcp.tools import CognitiveToolsDispatcher

    state = _llm_env(fake, monkeypatch, tmp_path)
    out = CognitiveToolsDispatcher(root_path=tmp_path).dispatch("agent_reflect", {"code": RULE_ONLY_CODE})
    payload = json.loads(out)
    assert payload["llm_patched"] is False
    assert payload["requires_review"] is False
    assert _calls(state) == 0


# Cross-run spend cap (SPEND_CAP_USD = 0.40, ledger under AGENT_SYSTEM_DB_DIR).

def _ledger_spent(ledger_dir: Path) -> float:
    return json.loads((ledger_dir / "llm_patch_spend.json").read_text(encoding="utf-8"))["spent_usd"]


def test_call_under_cap_passes_and_records_reported_cost(fake, ledger_dir: Path) -> None:
    state = fake(FIX)
    (state / "cost.txt").write_text("0.05", encoding="utf-8")
    assert claude_patcher()(ORIGINAL, DIAG).strip() == FIX.strip()
    assert _calls(state) == 1
    assert _ledger_spent(ledger_dir) == pytest.approx(0.05)


def test_accumulated_spend_across_runs_blocks_at_cap(fake, ledger_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    state = fake(FIX)
    (state / "cost.txt").write_text("0.20", encoding="utf-8")
    assert claude_patcher()(ORIGINAL, DIAG).strip() == FIX.strip()  # run 1: 0.00 -> 0.20
    assert claude_patcher()(ORIGINAL, DIAG).strip() == FIX.strip()  # run 2: 0.20 -> 0.40 (at cap, allowed)
    assert _ledger_spent(ledger_dir) == pytest.approx(0.40)
    assert claude_patcher()(ORIGINAL, DIAG) == ORIGINAL  # run 3: 0.40 + 0.20 > 0.40, refused
    assert _calls(state) == 2
    assert _ledger_spent(ledger_dir) == pytest.approx(0.40)
    assert "cross-run spend cap" in capsys.readouterr().err


@pytest.mark.parametrize(
    "content",
    ["{not json", '{"spent_usd": "0.1"}', '{"spent_usd": -1}', '{"spent_usd": NaN}', "[]", '{"other": 1}'],
)
def test_corrupt_ledger_fails_closed(fake, ledger_dir: Path, content: str, capsys: pytest.CaptureFixture[str]) -> None:
    state = fake(FIX)
    ledger_dir.mkdir(parents=True, exist_ok=True)
    (ledger_dir / "llm_patch_spend.json").write_text(content, encoding="utf-8")
    assert claude_patcher()(ORIGINAL, DIAG) == ORIGINAL
    assert _calls(state) == 0
    assert "corrupt" in capsys.readouterr().err


def test_unwritable_ledger_location_fails_closed(fake, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = fake(FIX)
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")  # a file where the ledger directory should be
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(blocker))
    assert claude_patcher()(ORIGINAL, DIAG) == ORIGINAL
    assert _calls(state) == 0
