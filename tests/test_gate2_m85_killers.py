"""Observable-behavior tests that kill surviving mutants in the 85% group (Gate 2).

Scope so far: ``reflection/llm_patcher.py``, which had 94 untested mutants and
6 survivors. The ``claude`` subprocess is replaced by a fake so the tests never
spend tokens. Each test pins one observable contract: the text handed back to
the reflector, the CLI argv that controls cost and isolation, and the env gate.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from agent_system.core.contracts import DiagnosticItem
from agent_system.reflection import llm_patcher as lp

# abspath: a path with no drive is not absolute on Windows, and the patcher refuses it
FAKE, CUSTOM, USR = (os.path.abspath(p) for p in ("/fake/claude", "/custom/bin/claude", "/usr/bin/claude"))


class _Recorder:
    def __init__(self, returncode: int = 0, result: str | None = "fixed", stdout: str | None = None) -> None:
        self.returncode = returncode
        self.stdout = stdout if stdout is not None else json.dumps({"result": result})
        self.calls: list[dict[str, Any]] = []

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append({"argv": argv, **kwargs})
        return subprocess.CompletedProcess(argv, self.returncode, stdout=self.stdout.encode("utf-8"), stderr=b"")


@pytest.fixture
def fake_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _Recorder:
    rec = _Recorder()
    monkeypatch.setattr(lp.subprocess, "run", rec)
    monkeypatch.setenv("AGENT_SYSTEM_CLAUDE", FAKE)
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path / "db"))  # isolate the cross-run spend ledger
    return rec


def _d(code: str, line: int = 3) -> DiagnosticItem:
    return DiagnosticItem(code=code, message=f"{code} msg", line=line)


def test_rule_fixable_diagnostics_are_not_sent_to_llm(fake_run: _Recorder) -> None:
    """Rule-fixable codes are handled by the rule patcher, so only the remaining ones reach the model."""
    patch = lp.claude_patcher()
    out = patch("x = 1\n", [_d("BARE_EXCEPT"), _d("SOME_OTHER", line=7)])
    assert out == "fixed"
    prompt = fake_run.calls[0]["input"].decode("utf-8")
    assert "SOME_OTHER" in prompt and "- line 7: SOME_OTHER SOME_OTHER msg" in prompt
    assert "BARE_EXCEPT" not in prompt


def test_only_rule_fixable_diagnostics_returns_artifact_without_call(fake_run: _Recorder) -> None:
    """If every diagnostic is rule-fixable, the artifact comes back unchanged and no process starts."""
    patch = lp.claude_patcher()
    artifact = "print(1)\n"
    assert patch(artifact, [_d(c) for c in sorted(lp.RULE_FIXABLE)]) == artifact
    assert fake_run.calls == []


def test_empty_diagnostics_returns_artifact_without_call(fake_run: _Recorder) -> None:
    artifact = "a = 2\n"
    assert lp.claude_patcher()(artifact, []) == artifact
    assert fake_run.calls == []


def test_prompt_contains_instructions_and_full_artifact(fake_run: _Recorder) -> None:
    artifact = "def f():\n    return 1\n"
    lp.claude_patcher()(artifact, [_d("CUSTOM")])
    prompt = fake_run.calls[0]["input"].decode("utf-8")
    assert prompt.startswith("Fix the violations in this code. Reply with ONLY the complete corrected code,")
    assert "no explanation, no markdown fences." in prompt
    assert prompt.endswith("Code:\n" + artifact)


def test_cli_argv_pins_model_budget_timeout_and_isolation(fake_run: _Recorder) -> None:
    """Cost and isolation flags are the safety contract: budget cap, no tools, no session, strict MCP."""
    lp.claude_patcher(model="sonnet", max_usd=0.3, timeout=45)("a", [_d("X")])
    call = fake_run.calls[0]
    argv = call["argv"]
    assert argv[0] == FAKE
    assert argv[1:] == [
        "-p", "--model", "sonnet", "--output-format", "json", "--no-session-persistence",
        "--max-budget-usd", "0.3", "--setting-sources", "project", "--strict-mcp-config",
        "--disable-slash-commands", "--tools", "",
    ]
    assert call["timeout"] == 45
    assert call["capture_output"] is True and isinstance(call["input"], bytes)  # UTF-8 bytes: text mode is the ANSI code page on Windows
    assert not call.keys() & {"text", "encoding", "universal_newlines"}
    # Line B hardening: the child env is an allow-list; NO_SANDBOX is no longer forwarded to the host binary.
    assert "NO_SANDBOX" not in call["env"]


def test_default_model_and_budget(fake_run: _Recorder) -> None:
    lp.claude_patcher()("a", [_d("X")])
    argv = fake_run.calls[0]["argv"]
    assert argv[argv.index("--model") + 1] == "haiku"
    assert argv[argv.index("--max-budget-usd") + 1] == "0.2"
    assert fake_run.calls[0]["timeout"] == 120


def test_nonzero_exit_returns_original_artifact(fake_run: _Recorder) -> None:
    fake_run.returncode = 1
    assert lp.claude_patcher()("orig", [_d("X")]) == "orig"


def test_fenced_reply_is_unwrapped(fake_run: _Recorder) -> None:
    fake_run.stdout = json.dumps({"result": "```python\nx = 1\ny = 2\n```"})
    assert lp.claude_patcher()("orig", [_d("X")]) == "x = 1\ny = 2"


def test_fence_without_language_is_unwrapped(fake_run: _Recorder) -> None:
    fake_run.stdout = json.dumps({"result": "```\nz = 3\n```"})
    assert lp.claude_patcher()("orig", [_d("X")]) == "z = 3"


def test_plain_reply_is_stripped_and_returned(fake_run: _Recorder) -> None:
    fake_run.stdout = json.dumps({"result": "  new = 4  \n"})
    assert lp.claude_patcher()("orig", [_d("X")]) == "new = 4"


def test_empty_reply_falls_back_to_artifact(fake_run: _Recorder) -> None:
    fake_run.stdout = json.dumps({"result": "   "})
    assert lp.claude_patcher()("orig", [_d("X")]) == "orig"


def test_missing_result_key_falls_back_to_artifact(fake_run: _Recorder) -> None:
    fake_run.stdout = json.dumps({"other": 1})
    assert lp.claude_patcher()("orig", [_d("X")]) == "orig"


def test_explicit_env_override_selects_binary(monkeypatch: pytest.MonkeyPatch, fake_run: _Recorder) -> None:
    monkeypatch.setenv("AGENT_SYSTEM_CLAUDE", CUSTOM)
    lp.claude_patcher()("a", [_d("X")])
    assert fake_run.calls[0]["argv"][0] == CUSTOM


def test_default_binary_resolves_via_path_when_no_override(monkeypatch: pytest.MonkeyPatch, fake_run: _Recorder) -> None:
    # Line B hardening: no ~/.local/bin/claude.real preference; the binary comes from PATH (absolute only).
    monkeypatch.delenv("AGENT_SYSTEM_CLAUDE", raising=False)
    monkeypatch.setattr(lp.shutil, "which", lambda name: USR if name == "claude" else None)
    lp.claude_patcher()("a", [_d("X")])
    assert fake_run.calls[0]["argv"][0] == USR


def test_default_binary_ignores_claude_real_under_home(monkeypatch: pytest.MonkeyPatch, fake_run: _Recorder, tmp_path: Path) -> None:
    # Line B hardening: a claude.real under HOME is no longer preferred over the PATH binary.
    monkeypatch.delenv("AGENT_SYSTEM_CLAUDE", raising=False)
    real = tmp_path / ".local" / "bin" / "claude.real"
    real.parent.mkdir(parents=True)
    real.write_text("#!/bin/sh\n")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(lp.shutil, "which", lambda name: USR if name == "claude" else None)
    lp.claude_patcher()("a", [_d("X")])
    assert fake_run.calls[0]["argv"][0] == USR


def test_default_patcher_off_without_env_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENT_SYSTEM_LLM_PATCH", raising=False)
    assert lp.default_patcher() is None


@pytest.mark.parametrize("value", ["0", "true", "yes", " 1", ""])
def test_default_patcher_requires_exact_one(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("AGENT_SYSTEM_LLM_PATCH", value)
    assert lp.default_patcher() is None


def test_default_patcher_enabled_by_exact_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_SYSTEM_LLM_PATCH", "1")
    patch = lp.default_patcher()
    assert callable(patch)


def test_multiple_diagnostics_are_listed_one_per_line(fake_run: _Recorder) -> None:
    """The violation list is newline-separated, one 'line N: CODE message' entry per diagnostic."""
    lp.claude_patcher()("a", [_d("ALPHA", line=1), _d("BETA", line=9)])
    prompt = fake_run.calls[0]["input"].decode("utf-8")
    assert "Violations:\n- line 1: ALPHA ALPHA msg\n- line 9: BETA BETA msg\n\nCode:\na" in prompt
