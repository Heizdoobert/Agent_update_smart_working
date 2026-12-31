"""Exact-output killers for llm_patcher (mutation round 4).

Every subprocess test runs a real executable fake (absolute path via AGENT_SYSTEM_CLAUDE).
The fake records its argv, stdin, cwd and environment, and replays a configured stdout,
exit status or delay, so the argument list, prompt, env allowlist and failure notes are
asserted exactly. The real claude binary is never run.

Also holds the regression test for the parser-overflow fix (MemoryError/RecursionError).
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_system.core.contracts import DiagnosticItem
from agent_system.reflection.llm_patcher import (
    ClaudePatcher,
    _accept,
    _child_env,
    _mutation_root_is_import,
    claude_patcher,
    default_patcher,
)


@pytest.fixture(autouse=True)
def _isolate_spend_ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cross-run spend ledger (fix/audit-open-items) must not leak between tests or into HOME."""
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path / "db"))

ORIGINAL = "def f(x=[]):\n    return x\n"
FIX = "def f(x=None):\n    return [] if x is None else x\n"
FIX_STRIPPED = "def f(x=None):\n    return [] if x is None else x"
MUTABLE = DiagnosticItem(code="MUTABLE_DEFAULT_ARG", message="mutable default argument", line=1)
DIAG = [MUTABLE]

NOTE_UNPARSEABLE_ORIGINAL = "[llm-patcher] original does not parse; keeping original without calling the model\n"
NOTE_CANDIDATE_UNPARSEABLE = "[llm-patcher] candidate does not parse; keeping original\n"
NOTE_NO_BINARY = "[llm-patcher] no usable claude binary (set AGENT_SYSTEM_CLAUDE or install claude); keeping original\n"
NOTE_RELATIVE = "[llm-patcher] claude binary path is not absolute; refusing to run it\n"
NOTE_BAD_PAYLOAD = "[llm-patcher] claude reported an error or unexpected payload; keeping original\n"
NOTE_NOT_JSON = "[llm-patcher] claude output is not JSON; keeping original\n"
NOTE_SHORT = "[llm-patcher] candidate is drastically shorter than the original; keeping original\n"

EXPECTED_ARGV = [
    "-p", "--model", "haiku", "--output-format", "json", "--no-session-persistence",
    "--max-budget-usd", "0.2", "--setting-sources", "project", "--strict-mcp-config",
    "--disable-slash-commands", "--tools", "",
]

FAKE = """\
import json, os, sys, time
state = {state!r}
data = sys.stdin.read()
with open(os.path.join(state, "record.json"), "w", encoding="utf-8") as f:
    json.dump({{"argv": sys.argv[1:], "stdin": data, "cwd": os.getcwd(), "env": dict(os.environ)}}, f)
with open(os.path.join(state, "reply.json"), encoding="utf-8") as f:
    reply = json.load(f)
time.sleep(reply["sleep"])
sys.stdout.buffer.write(reply["stdout"].encode("utf-8", "surrogateescape"))
sys.exit(reply["exit"])
"""


def ok(result: str) -> str:
    return json.dumps({"is_error": False, "result": result})


class Rig:
    """A fake claude installed as AGENT_SYSTEM_CLAUDE, plus its record and reply files."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make_script: Callable[[Path, str], Path]) -> None:
        self.tmp = tmp_path
        self.state = tmp_path / "state"
        self.state.mkdir()
        self.script = make_script(tmp_path / "fake-claude", FAKE.format(state=str(self.state)))
        monkeypatch.setenv("AGENT_SYSTEM_CLAUDE", str(self.script))
        self.reply(ok(FIX))

    def reply(self, stdout: str, exit: int = 0, sleep: float = 0) -> None:
        payload = {"stdout": stdout, "exit": exit, "sleep": sleep}
        (self.state / "reply.json").write_text(json.dumps(payload), encoding="utf-8")

    def record(self) -> dict[str, Any] | None:
        path = self.state / "record.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make_script: Callable[[Path, str], Path]) -> Rig:
    return Rig(tmp_path, monkeypatch, make_script)


# ── Regression: parser overflow in model output (fix commit) ──────────────

OVERFLOW_CANDIDATES = {
    "parser_stack_overflow": "x = " + "-" * 100000 + "1\n",
    "compiler_recursion_overflow": "x = a" + ".b" * 50000 + "\n",
}


@pytest.mark.parametrize("name", list(OVERFLOW_CANDIDATES))
def test_parser_overflow_candidate_keeps_original_with_note(
    rig: Rig, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    rig.reply(ok(OVERFLOW_CANDIDATES[name]))
    patch = claude_patcher()
    assert patch(ORIGINAL, DIAG) == ORIGINAL
    assert patch.produced_candidate is False
    assert capsys.readouterr().err == NOTE_CANDIDATE_UNPARSEABLE


# ── Regression: recursion in candidate analysis and stdout decode ─────────

CALL_CHAIN_CANDIDATE = "x = a" + "()" * 3000 + "\n"
DEEP_JSON_STDOUT = "[" * 100000 + "]" * 100000


def test_call_chain_candidate_keeps_original_with_note(rig: Rig, capsys: pytest.CaptureFixture[str]) -> None:
    rig.reply(ok(CALL_CHAIN_CANDIDATE))
    patch = claude_patcher()
    assert patch(ORIGINAL, DIAG) == ORIGINAL
    assert patch.produced_candidate is False
    assert capsys.readouterr().err == NOTE_CANDIDATE_UNPARSEABLE


def test_deep_nested_json_stdout_keeps_original_with_note(
    rig: Rig, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Whether the C decoder overflows on this input depends on the interpreter build and C stack
    # (3.14.4 with an 8 MB stack: RecursionError; CI 3.14.11 or a big stack: decodes, non-dict branch).
    # Simulate the overflow for this one payload so the RecursionError branch is checked everywhere.
    real_loads = json.loads

    def loads(s: Any, *args: Any, **kwargs: Any) -> Any:
        if s == DEEP_JSON_STDOUT:
            raise RecursionError("maximum recursion depth exceeded while decoding a JSON array")
        return real_loads(s, *args, **kwargs)

    monkeypatch.setattr(json, "loads", loads)
    rig.reply(DEEP_JSON_STDOUT)
    patch = claude_patcher()
    assert patch(ORIGINAL, DIAG) == ORIGINAL
    assert patch.produced_candidate is False
    assert capsys.readouterr().err == NOTE_NOT_JSON


def test_undecodable_stdout_keeps_original_with_note(rig: Rig, capsys: pytest.CaptureFixture[str]) -> None:
    rig.reply('{"is_error": false, "result": "\udcff\udcfe"}')  # written as raw bytes 0xff 0xfe
    patch = claude_patcher()
    assert patch(ORIGINAL, DIAG) == ORIGINAL
    assert patch.produced_candidate is False
    assert capsys.readouterr().err == NOTE_NOT_JSON


def test_unanalysable_source_fails_closed_in_root_check() -> None:
    assert _mutation_root_is_import("x = " + "-" * 100000 + "1\n", "t", set()) is True


# ── Child argument list and prompt ────────────────────────────────────────


def test_child_argv_is_exact_with_defaults(rig: Rig) -> None:
    claude_patcher()(ORIGINAL, DIAG)
    record = rig.record()
    assert record is not None
    assert record["argv"] == EXPECTED_ARGV


def test_child_argv_follows_constructor_arguments(rig: Rig) -> None:
    claude_patcher(model="sonnet", max_usd=0.3, timeout=30)(ORIGINAL, DIAG)
    record = rig.record()
    assert record is not None
    argv = record["argv"]
    assert argv[argv.index("--model") + 1] == "sonnet"
    assert argv[argv.index("--max-budget-usd") + 1] == "0.3"  # SPEND_CAP_USD is 0.40


def test_default_patcher_attributes_are_pinned() -> None:
    patch = claude_patcher()
    assert isinstance(patch, ClaudePatcher)
    assert (patch.model, patch.max_usd, patch.timeout) == ("haiku", 0.2, 120)
    assert (patch.calls, patch.produced_candidate) == (0, False)


def test_class_constructor_defaults_are_pinned() -> None:
    patch = ClaudePatcher()
    assert (patch.model, patch.max_usd, patch.timeout) == ("haiku", 0.2, 120)


def test_prompt_is_exact_and_excludes_rule_fixable_diagnostics(rig: Rig) -> None:
    diags = [
        MUTABLE,
        DiagnosticItem(code="BARE_EXCEPT", message="bare except", line=3),
        DiagnosticItem(code="UNUSED_IMPORT", message="unused import", line=2),
    ]
    claude_patcher()(ORIGINAL, diags)
    record = rig.record()
    assert record is not None
    assert record["stdin"] == (
        "Fix the violations in this code. Reply with ONLY the complete corrected code, "
        "no explanation, no markdown fences.\n\nViolations:\n"
        "- line 1: MUTABLE_DEFAULT_ARG mutable default argument\n"
        "- line 2: UNUSED_IMPORT unused import\n\n"
        "Code:\n" + ORIGINAL
    )


# ── Diagnostic filtering, parse-first and the call cap ────────────────────


@pytest.mark.parametrize("code", ["BARE_EXCEPT", "FORBIDDEN_CALL", "FORBIDDEN_IMPORT", "MISSING_RETURN_TYPE"])
def test_rule_fixable_only_diagnostics_never_reach_model(rig: Rig, code: str) -> None:
    diags = [DiagnosticItem(code=code, message="rule", line=1)]
    assert claude_patcher()(ORIGINAL, diags) == ORIGINAL
    assert rig.record() is None


def test_empty_diagnostics_never_reach_model(rig: Rig) -> None:
    assert claude_patcher()(ORIGINAL, []) == ORIGINAL
    assert rig.record() is None


def test_unparseable_original_note_is_exact(rig: Rig, capsys: pytest.CaptureFixture[str]) -> None:
    broken = "def f(x=[:\n"
    assert claude_patcher()(broken, DIAG) == broken
    assert capsys.readouterr().err == NOTE_UNPARSEABLE_ORIGINAL
    assert rig.record() is None


def test_calls_counts_attempts_and_second_call_is_capped(rig: Rig) -> None:
    patch = claude_patcher()
    assert patch.calls == 0
    assert patch(ORIGINAL, DIAG).strip() == FIX_STRIPPED
    assert patch.calls == 1
    assert patch(ORIGINAL, DIAG) == ORIGINAL
    assert patch.calls == 1


# ── Candidate handling: produced_candidate, identical output, notes ───────


def test_accepted_change_sets_produced_candidate(rig: Rig) -> None:
    patch = claude_patcher()
    assert patch(ORIGINAL, DIAG) == FIX_STRIPPED
    assert patch.produced_candidate is True


def test_identical_candidate_is_not_flagged(rig: Rig, capsys: pytest.CaptureFixture[str]) -> None:
    # The reply is stripped before comparison, so the artifact must have no trailing newline
    # for the reply to equal it exactly.
    artifact = ORIGINAL.rstrip("\n")
    rig.reply(ok(artifact))
    patch = claude_patcher()
    assert patch(artifact, DIAG) == artifact
    assert patch.produced_candidate is False
    assert capsys.readouterr().err == ""


def test_rejected_candidate_is_not_flagged_and_notes_import(rig: Rig, capsys: pytest.CaptureFixture[str]) -> None:
    rig.reply(ok("import subprocess\n" + FIX))
    patch = claude_patcher()
    assert patch(ORIGINAL, DIAG) == ORIGINAL
    assert patch.produced_candidate is False
    assert capsys.readouterr().err == "[llm-patcher] candidate adds imports ['subprocess']; keeping original\n"


def test_empty_result_returns_original_without_note(rig: Rig, capsys: pytest.CaptureFixture[str]) -> None:
    rig.reply(ok(""))
    patch = claude_patcher()
    assert patch(ORIGINAL, DIAG) == ORIGINAL
    assert patch.produced_candidate is False
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(
    "result",
    [
        "```python\n" + FIX + "```",
        "```\n" + FIX + "```",
        "\n\n" + FIX + "\n\n",
    ],
    ids=["tagged_fence", "bare_fence", "surrounding_whitespace"],
)
def test_fence_and_whitespace_are_stripped_exactly(rig: Rig, result: str) -> None:
    rig.reply(ok(result))
    assert claude_patcher()(ORIGINAL, DIAG) == FIX_STRIPPED


def test_prose_after_closing_fence_is_not_stripped(rig: Rig, capsys: pytest.CaptureFixture[str]) -> None:
    rig.reply(ok("```python\n" + FIX + "```\nThanks"))
    assert claude_patcher()(ORIGINAL, DIAG) == ORIGINAL
    assert capsys.readouterr().err == NOTE_CANDIDATE_UNPARSEABLE


# ── Process and payload failures, each with its exact note ───────────────


@pytest.mark.parametrize(
    "stdout",
    ["definitely not json", "", ],
    ids=["text", "empty"],
)
def test_non_json_output_note_is_exact(rig: Rig, capsys: pytest.CaptureFixture[str], stdout: str) -> None:
    rig.reply(stdout)
    assert claude_patcher()(ORIGINAL, DIAG) == ORIGINAL
    assert capsys.readouterr().err == NOTE_NOT_JSON


@pytest.mark.parametrize(
    "stdout",
    [
        "[1]",
        json.dumps({"is_error": True, "result": FIX}),
        json.dumps({"is_error": False}),
        json.dumps({"is_error": False, "result": 42}),
    ],
    ids=["list_payload", "is_error_true", "result_missing", "result_not_str"],
)
def test_unexpected_payload_note_is_exact(rig: Rig, capsys: pytest.CaptureFixture[str], stdout: str) -> None:
    rig.reply(stdout)
    assert claude_patcher()(ORIGINAL, DIAG) == ORIGINAL
    # Line B wording for a non-object payload is "unexpected payload"; error/missing-result keep the combined note.
    expected = "[llm-patcher] claude reported an unexpected payload; keeping original\n" if stdout.startswith("[") else NOTE_BAD_PAYLOAD
    assert capsys.readouterr().err == expected


def test_nonzero_exit_note_is_exact(rig: Rig, capsys: pytest.CaptureFixture[str]) -> None:
    rig.reply(ok(FIX), exit=3)
    assert claude_patcher()(ORIGINAL, DIAG) == ORIGINAL
    assert capsys.readouterr().err == "[llm-patcher] claude exited with status 3; keeping original\n"


def test_timeout_note_is_exact_and_returns_original(rig: Rig, capsys: pytest.CaptureFixture[str]) -> None:
    rig.reply(ok(FIX), sleep=20)
    start = time.monotonic()
    assert claude_patcher(timeout=1)(ORIGINAL, DIAG) == ORIGINAL
    assert time.monotonic() - start < 10  # the fake sleeps 20 s; the rest is room for a slow machine
    assert capsys.readouterr().err == "[llm-patcher] claude invocation failed: TimeoutExpired; keeping original\n"


GRANDCHILD_FAKE = """\
import subprocess, sys, time
later = "import sys, time; time.sleep(6); open(sys.argv[1], 'w').close()"
subprocess.Popen([sys.executable, "-c", later, {late!r}])  # it inherits stdout and stderr
open({started!r}, "w").close()
time.sleep(20)
"""


def test_timeout_ends_what_the_child_started(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make_script: Callable[[Path, str], Path]
) -> None:
    started, late = tmp_path / "started", tmp_path / "late"
    fake = make_script(tmp_path / "spawning-claude", GRANDCHILD_FAKE.format(started=str(started), late=str(late)))
    monkeypatch.setenv("AGENT_SYSTEM_CLAUDE", str(fake))
    start = time.monotonic()
    assert claude_patcher(timeout=3)(ORIGINAL, DIAG) == ORIGINAL
    assert time.monotonic() - start < 12
    assert started.exists()
    time.sleep(6.5)  # past the moment a grandchild that was left alive writes its file
    assert not late.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="no execute permission bit on Windows")
def test_unexecutable_binary_note_is_exact(rig: Rig, capsys: pytest.CaptureFixture[str]) -> None:
    rig.script.chmod(0o644)
    assert claude_patcher()(ORIGINAL, DIAG) == ORIGINAL
    assert capsys.readouterr().err == "[llm-patcher] claude invocation failed: PermissionError; keeping original\n"
    assert rig.record() is None


# ── Binary resolution ─────────────────────────────────────────────────────


def test_path_lookup_finds_claude_when_env_unset(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    bindir = rig.tmp / "pathbin"
    bindir.mkdir()
    shutil.copy(rig.script, bindir / f"claude{rig.script.suffix}")
    monkeypatch.delenv("AGENT_SYSTEM_CLAUDE")
    monkeypatch.setenv("PATH", str(bindir))
    assert claude_patcher()(ORIGINAL, DIAG).strip() == FIX_STRIPPED
    record = rig.record()
    assert record is not None and record["argv"] == EXPECTED_ARGV


def test_empty_env_var_falls_back_to_path_lookup(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    bindir = rig.tmp / "pathbin"
    bindir.mkdir()
    shutil.copy(rig.script, bindir / f"claude{rig.script.suffix}")
    monkeypatch.setenv("AGENT_SYSTEM_CLAUDE", "")
    monkeypatch.setenv("PATH", str(bindir))
    assert claude_patcher()(ORIGINAL, DIAG).strip() == FIX_STRIPPED
    assert rig.record() is not None


def test_relative_env_binary_is_refused_with_exact_notes(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(rig.tmp)
    monkeypatch.setenv("AGENT_SYSTEM_CLAUDE", "fake-claude")  # exists in cwd, relative
    assert claude_patcher()(ORIGINAL, DIAG) == ORIGINAL
    assert capsys.readouterr().err == NOTE_RELATIVE + NOTE_NO_BINARY
    assert rig.record() is None


def test_relative_path_entry_is_refused_with_exact_notes(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    relbin = rig.tmp / "relbin"
    relbin.mkdir()
    shutil.copy(rig.script, relbin / ("claude" + rig.script.suffix))  # Windows finds it on PATH only with its suffix
    monkeypatch.chdir(rig.tmp)
    monkeypatch.delenv("AGENT_SYSTEM_CLAUDE")
    monkeypatch.setenv("PATH", "relbin")
    assert claude_patcher()(ORIGINAL, DIAG) == ORIGINAL
    assert capsys.readouterr().err == NOTE_RELATIVE + NOTE_NO_BINARY
    assert rig.record() is None


def test_missing_binary_note_is_exact(rig: Rig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    empty = rig.tmp / "empty"
    empty.mkdir()
    monkeypatch.delenv("AGENT_SYSTEM_CLAUDE")
    monkeypatch.setenv("PATH", str(empty))
    patch = claude_patcher()
    assert patch(ORIGINAL, DIAG) == ORIGINAL
    assert capsys.readouterr().err == NOTE_NO_BINARY
    assert patch.calls == 1


# ── Environment allowlist ─────────────────────────────────────────────────

ALLOWED_NAMES = [
    "PATH", "HOME", "USER", "LANG", "LC_ALL", "TMPDIR",
    "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "ALL_PROXY",
    "https_proxy", "http_proxy", "no_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS",
]
if sys.platform == "win32":
    ALLOWED_NAMES = [n for n in ALLOWED_NAMES if n.isupper()]  # variable names are case-insensitive there
    ALLOWED_NAMES += ["USERPROFILE", "USERNAME", "APPDATA", "LOCALAPPDATA"]
# Not replaced by a sentinel: a Windows process cannot start, or make its temp dir, without the real value
ALLOWED_AS_IS = ["SYSTEMROOT", "COMSPEC", "PATHEXT", "TEMP", "TMP"] if sys.platform == "win32" else []
ALLOWED_PREFIX_NAMES = ["ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_X", "XDG_CONFIG_HOME"]
WITHHELD_NAMES = [
    "SECRET_TOKEN", "NO_SANDBOX", "AGENT_SYSTEM_LLM_PATCH", "AGENT_SYSTEM_DB_DIR",
    "ANTHROPIC", "ANTHROPICKEY", "CLAUDEX_KEY", "XDGFOO", "PATH_EXTRA", "HOMEX",
    "NO_PROXY_EXTRA", "https_proxy_x", "ALL_PROXYX", "LANGUAGE_X",
]


@pytest.mark.parametrize("name", ALLOWED_NAMES + ALLOWED_PREFIX_NAMES)
def test_allowlisted_variable_reaches_child_with_exact_value(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    value = str(tmp_path) if name == "TMPDIR" else f"sentinel-{name}"
    monkeypatch.setenv(name, value)
    claude_patcher()(ORIGINAL, DIAG)
    record = rig.record()
    assert record is not None
    assert record["env"][name] == value


@pytest.mark.parametrize("name", WITHHELD_NAMES)
def test_non_allowlisted_variable_is_withheld(rig: Rig, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    # The ledger dir must stay a usable path (fail-closed otherwise), so it gets a real directory.
    monkeypatch.setenv(name, "secret-value" if name != "AGENT_SYSTEM_DB_DIR" else str(rig.tmp / "other-db"))
    claude_patcher()(ORIGINAL, DIAG)
    record = rig.record()
    assert record is not None
    assert name not in record["env"]


def test_child_env_keys_are_exactly_the_allowlist(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in WITHHELD_NAMES:
        monkeypatch.setenv(name, "secret-value" if name != "AGENT_SYSTEM_DB_DIR" else str(rig.tmp / "other-db"))
    claude_patcher()(ORIGINAL, DIAG)
    record = rig.record()
    assert record is not None
    names = {*ALLOWED_NAMES, *ALLOWED_AS_IS}
    prefixes = ("ANTHROPIC_", "CLAUDE_", "XDG_")
    expected = {k for k in os.environ if k in names or k.startswith(prefixes)}
    # Added to the child by libSystem on macOS and by cmd.exe on Windows; the patcher does not pass them
    added = {"darwin": {"__CF_USER_TEXT_ENCODING"}, "win32": {"PROMPT"}}.get(sys.platform, set())
    assert not added & set(_child_env())
    assert set(record["env"]) - added == expected
    assert "AGENT_SYSTEM_CLAUDE" not in record["env"]


# ── default_patcher switch ────────────────────────────────────────────────


@pytest.mark.parametrize("value", [None, "0", "true", ""])
def test_default_patcher_is_off_unless_exactly_one(monkeypatch: pytest.MonkeyPatch, value: str | None) -> None:
    if value is None:
        monkeypatch.delenv("AGENT_SYSTEM_LLM_PATCH", raising=False)
    else:
        monkeypatch.setenv("AGENT_SYSTEM_LLM_PATCH", value)
    assert default_patcher() is None


def test_default_patcher_returns_claude_patcher_when_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_SYSTEM_LLM_PATCH", "1")
    patch = default_patcher()
    assert isinstance(patch, ClaudePatcher)
    assert (patch.model, patch.max_usd, patch.timeout) == ("haiku", 0.2, 120)


# ── _accept: length ratio, top-level definitions, imports, calls ─────────

HEAD = "def f():\n    return 1\n"


def test_length_exactly_half_is_accepted() -> None:
    original = HEAD + "#" * 78
    candidate = HEAD + "#" * 28
    assert (len(original), len(candidate)) == (100, 50)
    assert _accept(original, candidate) is True


def test_length_below_half_is_rejected_with_note(capsys: pytest.CaptureFixture[str]) -> None:
    original = HEAD + "#" * 78
    candidate = HEAD + "#" * 27
    assert (len(original), len(candidate)) == (100, 49)
    assert _accept(original, candidate) is False
    assert capsys.readouterr().err == NOTE_SHORT


def test_dropped_class_is_named_in_note(capsys: pytest.CaptureFixture[str]) -> None:
    assert _accept("class C:\n    x = 1\n", "class D:\n    x = 1\n") is False
    assert capsys.readouterr().err == "[llm-patcher] candidate drops top-level definitions ['C']; keeping original\n"


def test_dropped_async_def_is_named_in_note(capsys: pytest.CaptureFixture[str]) -> None:
    original = "async def af():\n    return 1\n"
    candidate = "def g():\n    return 1\n"
    assert _accept(original, candidate) is False
    assert capsys.readouterr().err == "[llm-patcher] candidate drops top-level definitions ['af']; keeping original\n"


def test_two_dropped_definitions_are_sorted_in_note(capsys: pytest.CaptureFixture[str]) -> None:
    original = "def f():\n    return 1\n\n\ndef g():\n    return 2\n"
    candidate = "def h():\n    return 3\n\n\n"
    assert _accept(original, candidate) is False
    assert capsys.readouterr().err == "[llm-patcher] candidate drops top-level definitions ['f', 'g']; keeping original\n"


def test_dropped_method_is_not_top_level_and_is_accepted(capsys: pytest.CaptureFixture[str]) -> None:
    original = "class C:\n    def m(self):\n        return 1\n"
    candidate = "class C:\n    pass\n" + "#" * 8 + "\n"
    assert _accept(original, candidate) is True
    assert capsys.readouterr().err == ""


def test_added_from_import_names_module_and_member(capsys: pytest.CaptureFixture[str]) -> None:
    assert _accept("x = 1\n", "from json import loads\nx = 1\n") is False
    assert capsys.readouterr().err == "[llm-patcher] candidate adds imports ['json', 'json.loads']; keeping original\n"


def test_added_relative_import_is_named_with_dots(capsys: pytest.CaptureFixture[str]) -> None:
    assert _accept("x = 1\n", "from . import helper\nx = 1\n") is False
    assert capsys.readouterr().err == "[llm-patcher] candidate adds imports ['.', '..helper']; keeping original\n"


def test_changed_call_counts_as_new(capsys: pytest.CaptureFixture[str]) -> None:
    assert _accept("x = f(1)\n", "x = f(2)\n") is False
    assert capsys.readouterr().err == "[llm-patcher] candidate adds, changes, or duplicates 1 call(s); keeping original\n"


def test_two_new_calls_are_counted(capsys: pytest.CaptureFixture[str]) -> None:
    assert _accept("x = 1\n", "print(x)\nlen(x)\nx = 1\n") is False
    assert capsys.readouterr().err == "[llm-patcher] candidate adds, changes, or duplicates 2 call(s); keeping original\n"


# ── _accept: forbidden names and dunders ──────────────────────────────────

FORBIDDEN = [
    "__builtins__", "__import__", "globals", "locals", "vars", "getattr",
    "setattr", "delattr", "compile", "eval", "exec", "open",
]


@pytest.mark.parametrize("name", FORBIDDEN)
def test_each_forbidden_name_introduced_is_rejected(name: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert _accept("x = 1\n", f"y = {name}\nx = 1\n") is False
    assert capsys.readouterr().err == f"[llm-patcher] candidate introduces ['{name}']; keeping original\n"


@pytest.mark.parametrize("attr", ["x._p__", "x.__p", "x.p__"])
def test_non_dunder_attribute_shapes_are_accepted(attr: str, capsys: pytest.CaptureFixture[str]) -> None:
    original = "def f(x):\n    return x\n"
    candidate = f"def f(x):\n    return {attr}\n"
    assert _accept(original, candidate) is True
    assert capsys.readouterr().err == ""


def test_new_dunder_attribute_is_named(capsys: pytest.CaptureFixture[str]) -> None:
    original = "def f(x):\n    return x\n"
    candidate = "def f(x):\n    return x.__init__\n"
    assert _accept(original, candidate) is False
    assert capsys.readouterr().err == "[llm-patcher] candidate introduces dunder attributes ['__init__']; keeping original\n"


# ── _accept: mutations rooted in imported names ───────────────────────────

IMPORT_ORIGINAL = "import os\nimport os.path as osp\nfrom subprocess import run as r\nx = {}\n"
ROOTED_STATEMENTS = {
    "subscript_root": "os.environ['k'] = 1\n",
    "delete_attribute": "del os.environ\n",
    "annotated_attribute": "os.x: int = 1\n",
    "augmented_attribute": "os.x += 1\n",
    "tuple_target": "a, os.x = 1, 2\n",
    "list_target": "[os.x] = [1]\n",
    "dotted_import_root": "os.path.x = 1\n",
    "import_alias_root": "osp.x = 1\n",
    "from_import_alias_root": "r.x = 1\n",
}


@pytest.mark.parametrize("stmt", list(ROOTED_STATEMENTS.values()), ids=list(ROOTED_STATEMENTS))
def test_rooted_mutation_of_imported_name_is_rejected(stmt: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert _accept(IMPORT_ORIGINAL, IMPORT_ORIGINAL + stmt) is False
    assert capsys.readouterr().err == (
        "[llm-patcher] candidate rebinds attributes of an imported name; keeping original\n"
    )


@pytest.mark.parametrize("stmt", ["z.x = 1\n", "[1, 2][0] = 3\n"], ids=["plain_name", "non_name_root"])
def test_mutation_rooted_outside_imports_is_accepted(stmt: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert _accept(IMPORT_ORIGINAL, IMPORT_ORIGINAL + stmt) is True
    assert capsys.readouterr().err == ""


def test_dotted_import_binds_only_its_root_name(capsys: pytest.CaptureFixture[str]) -> None:
    original = "import os.path\nx = {}\n"
    assert _accept(original, original + "os.sep = 1\n") is False
    assert capsys.readouterr().err == (
        "[llm-patcher] candidate rebinds attributes of an imported name; keeping original\n"
    )


def test_pre_existing_rooted_mutation_is_not_new(capsys: pytest.CaptureFixture[str]) -> None:
    original = "import os\nos.environ = {}\n"
    assert _accept(original, original + "# note\n") is True
    assert capsys.readouterr().err == ""


# ── _accept: non-dotted callees, including ones already in the original ───


@pytest.mark.parametrize(
    "original",
    ["import os\nx = os.getcwd().upper()\n", "import os\nx = [os.getcwd][0]()\n"],
    ids=["call_on_call_result", "subscript_callee"],
)
def test_unchanged_non_dotted_call_still_rejects_candidate(
    original: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _accept(original, original + "# note\n") is False
    assert capsys.readouterr().err == "[llm-patcher] candidate calls a non-dotted callee; keeping original\n"


def test_unchanged_dotted_call_is_accepted(capsys: pytest.CaptureFixture[str]) -> None:
    original = "import os\nx = os.getcwd()\n"
    assert _accept(original, original + "# note\n") is True
    assert capsys.readouterr().err == ""


# ── Parser overflow in the validator itself (direct) ─────────────────────


def test_validator_returns_false_for_parser_overflow(capsys: pytest.CaptureFixture[str]) -> None:
    assert _accept("x = 1\n", OVERFLOW_CANDIDATES["parser_stack_overflow"]) is False
    assert capsys.readouterr().err == "[llm-patcher] candidate does not parse; keeping original\n"
