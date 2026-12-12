"""Round-4 killers for llm_patcher. Regression tests for parser overflow in model output."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from agent_system.core.contracts import DiagnosticItem
from agent_system.reflection.llm_patcher import claude_patcher

ORIGINAL = "def f(x=[]):\n    return x\n"
DIAG = [DiagnosticItem(code="MUTABLE_DEFAULT_ARG", message="mutable default argument", line=1)]
NOTE = "[llm-patcher] candidate does not parse; keeping original\n"

# Fake CLI: writes the reply stored in reply.json to stdout. Absolute path via AGENT_SYSTEM_CLAUDE.
FAKE = """#!{python}
import json, os, sys
sys.stdin.read()
reply = json.load(open({reply!r}))
sys.stdout.write(reply["result_json"])
"""

# Each input is about 100k characters. "-" * N nests unary operators until the parser
# overflows its stack (MemoryError). A long attribute chain overflows the compiler's
# recursion limit (RecursionError).
OVERFLOW_CANDIDATES = {
    "parser_stack_overflow": "x = " + "-" * 100000 + "1\n",
    "compiler_recursion_overflow": "x = a" + ".b" * 50000 + "\n",
}


@pytest.mark.parametrize("name", list(OVERFLOW_CANDIDATES))
def test_parser_overflow_candidate_keeps_original_with_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    candidate = OVERFLOW_CANDIDATES[name]
    reply = tmp_path / "reply.json"
    reply.write_text(json.dumps({"result_json": json.dumps({"is_error": False, "result": candidate})}), encoding="utf-8")
    script = tmp_path / "fake-claude"
    script.write_text(FAKE.format(python=sys.executable, reply=str(reply)), encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setenv("AGENT_SYSTEM_CLAUDE", str(script))

    patch = claude_patcher()
    assert patch(ORIGINAL, DIAG) == ORIGINAL
    assert patch.produced_candidate is False
    assert capsys.readouterr().err == NOTE
