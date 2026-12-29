"""Exact-output killers for the MCP handler mixins (mutation round 5).

Targets: ``mcp.handlers.reflection`` (agent_critic, agent_reflect),
``mcp.handlers.project`` (agent_scan, agent_init_auto), ``mcp.handlers.reasoning``
(agent_plan) and ``mcp.handlers.context`` (agent_context_prepare).

Every call goes through ``MCPServer.handle_message`` with a real ``tools/call``
envelope, a real tmp project root and an isolated SQLite DB (AGENT_SYSTEM_DB_DIR).
Collaborators are real. The only doubles are: a recording subclass of
``SelfReflector`` (it still runs; it only records constructor kwargs), a
``ReflectionResult`` returned for an empty history, a raising estimator and a
raising skill-registry method for the fallback branches, and a fake ``claude``
CLI (AGENT_SYSTEM_CLAUDE) for the LLM patch path. The real claude binary is
never run.

Labels: "current behaviour" marks pinned behaviour that is coded but not
documented as a contract. The security finding (agent_init_auto writes outside the server root) is
fixed: the root is containment-checked and refused with an isError reply.
"""

from __future__ import annotations

import io
import json
import random
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_system.core.contracts import MemoryItem
from agent_system.mcp.handlers import context as context_mod
from agent_system.mcp.handlers import reasoning as reasoning_mod
from agent_system.mcp.handlers import reflection as reflection_mod
from agent_system.mcp.server import MCPServer
from agent_system.mcp.tools import CognitiveToolsDispatcher, clear_skill_cache
from agent_system.memory import embedder
from agent_system.memory.semantic import SemanticMemory
from agent_system.reasoning import priors as priors_mod
from agent_system.reasoning.mcts import MCTSPlanner
from agent_system.reflection.reflector import ReflectionResult, SelfReflector
from agent_system.skills.registry import SkillRegistry
from agent_system.storage.sqlite_store import SQLiteStore

# ── helpers ───────────────────────────────────────────────────────────────


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MCPServer:
    """Real server over a tmp project root, isolated DB, keyword-only search."""
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path / "db"))
    monkeypatch.delenv("AGENT_SYSTEM_LLM_PATCH", raising=False)
    monkeypatch.delenv("AGENT_SYSTEM_CLAUDE", raising=False)
    monkeypatch.setattr(embedder, "embed", lambda t, query=False: None)
    clear_skill_cache()
    root = tmp_path / "project"
    root.mkdir()
    return MCPServer(root_path=root, stdin=io.StringIO(), stdout=io.StringIO(), stderr=io.StringIO())


def _rpc(srv: MCPServer, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Send a real tools/call envelope and return the JSON-RPC ``result`` object."""
    reply = srv.handle_message(
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}})
    )
    assert reply is not None
    body = json.loads(reply)
    assert "error" not in body, body
    return body["result"]


def _text(result: dict[str, Any]) -> str:
    assert set(result) == {"content", "isError"}
    assert len(result["content"]) == 1 and result["content"][0]["type"] == "text"
    return str(result["content"][0]["text"])


def _ok(srv: MCPServer, name: str, arguments: dict[str, Any]) -> str:
    result = _rpc(srv, name, arguments)
    assert result["isError"] is False, _text(result)
    return _text(result)


def _json_ok(srv: MCPServer, name: str, arguments: dict[str, Any]) -> Any:
    return json.loads(_ok(srv, name, arguments))


def _write_python_project(root: Path) -> None:
    (root / "pyproject.toml").write_text('[project]\nname="x"\n[tool.pytest.ini_options]\n', encoding="utf-8")
    (root / "AGENTS.md").write_text("# Rules\n\n- Use tabs.\n", encoding="utf-8")


def _record_reflector(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Wrap SelfReflector so each constructor call's kwargs are recorded. The real class still runs."""
    seen: list[dict[str, Any]] = []

    class Recording(SelfReflector):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            seen.append(dict(kwargs))
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(reflection_mod, "SelfReflector", Recording)
    return seen


# ══════════════════════════════════════════════════════════════════════════
# reflection: agent_critic
# ══════════════════════════════════════════════════════════════════════════

CRITIC_KEYS = {"status", "score", "summary", "diagnostics", "suggestions"}
DIAG_KEYS = {"code", "message", "severity", "line"}
PASS_SUMMARY = "Aggregated evaluation across 1 critics: PASS (Score: 100.0/100)"


def _critic(srv: MCPServer, arguments: dict[str, Any]) -> dict[str, Any]:
    return json.loads(_ok(srv, "agent_critic", arguments))


def test_critic_empty_args_defaults_to_python_pass(server: MCPServer) -> None:
    assert _critic(server, {}) == {
        "status": "PASS", "score": 100.0, "summary": PASS_SUMMARY, "diagnostics": [], "suggestions": [],
    }


def test_critic_output_is_indented_two_and_has_exact_keys(server: MCPServer) -> None:
    text = _ok(server, "agent_critic", {"code": "def f(:\n"})
    payload = json.loads(text)
    assert set(payload) == CRITIC_KEYS
    assert text == json.dumps(payload, indent=2)
    assert all(set(d) == DIAG_KEYS for d in payload["diagnostics"])


def test_critic_python_syntax_error_exact_diagnostic(server: MCPServer) -> None:
    payload = _critic(server, {"code": "def f(:\n"})
    assert payload["status"] == "REJECT"
    assert payload["score"] == 0.0
    assert payload["diagnostics"] == [
        {"code": "PYTHON_SYNTAX_ERROR", "message": "SyntaxError: invalid syntax at line 1",
         "severity": "ERROR", "line": 1},
    ]


def test_critic_auto_detects_markdown_after_strip(server: MCPServer) -> None:
    # Leading whitespace is stripped before the "# " test. As Python this would be a
    # syntax error, as markdown (heading present, nothing to parse) it passes.
    assert _critic(server, {"code": "  # Title\n{bad"})["status"] == "PASS"
    assert _critic(server, {"code": "# Title\n{bad"})["score"] == 100.0


def test_critic_hash_without_space_is_not_markdown(server: MCPServer) -> None:
    payload = _critic(server, {"code": "#Title\ndef f(:\n"})
    assert payload["diagnostics"][0]["code"] == "PYTHON_SYNTAX_ERROR"


def test_critic_auto_detects_json_for_object_without_manifest_keys(server: MCPServer) -> None:
    payload = _critic(server, {"code": "{bad"})
    assert payload["diagnostics"] == [
        {"code": "INVALID_JSON", "message": "Artifact is not valid JSON: Expecting property name enclosed in double quotes: line 1 column 2 (char 1)",
         "severity": "ERROR", "line": None},
    ]


def test_critic_auto_detects_json_for_array(server: MCPServer) -> None:
    # Python would report PYTHON_SYNTAX_ERROR here; JSON reports INVALID_JSON.
    payload = _critic(server, {"code": "[1, 2"})
    assert payload["diagnostics"][0]["code"] == "INVALID_JSON"
    assert _critic(server, {"code": "[1,2]"})["diagnostics"] == []


def test_critic_auto_detects_manifest_on_rules_path_key(server: MCPServer) -> None:
    payload = _critic(server, {"code": '{"rules_path": "x"}'})
    assert payload["status"] == "REJECT"
    assert payload["diagnostics"][0] == {
        "code": "MISSING_REQUIRED_FIELD", "message": "Manifest is missing required field 'name'.",
        "severity": "ERROR", "line": None,
    }


def test_critic_auto_detects_manifest_on_entrypoint_key(server: MCPServer) -> None:
    payload = _critic(server, {"code": '{"entrypoint": "x"}'})
    assert payload["diagnostics"][0]["code"] == "MISSING_REQUIRED_FIELD"


def test_critic_object_without_manifest_keys_is_json_not_manifest(server: MCPServer) -> None:
    # Manifest-only check would reject a missing 'name'. The JSON schema critic accepts it.
    assert _critic(server, {"code": '{"name": 1}'})["diagnostics"] == []


def test_critic_explicit_python_on_json_text(server: MCPServer) -> None:
    payload = _critic(server, {"code": "{bad", "language": "python"})
    assert payload["diagnostics"][0]["code"] == "PYTHON_SYNTAX_ERROR"


def test_critic_explicit_markdown_missing_heading_exact(server: MCPServer) -> None:
    payload = _critic(server, {"code": "{bad", "language": "markdown"})
    assert payload == {
        "status": "PASS", "score": 80.0,
        "summary": "Aggregated evaluation across 1 critics: PASS (Score: 80.0/100)",
        "diagnostics": [{"code": "MISSING_TOP_HEADING",
                         "message": "Markdown rules document is missing a top-level '# ' heading.",
                         "severity": "WARNING", "line": None}],
        "suggestions": [
            "[MISSING_TOP_HEADING] Markdown rules document is missing a top-level '# ' heading. "
            "-> Suggested fix: Add a top-level heading '# Project Operating Rules' at the beginning."
        ],
    }


def test_critic_explicit_manifest_rejects_list(server: MCPServer) -> None:
    payload = _critic(server, {"code": "[1,2]", "language": "manifest"})
    assert payload["diagnostics"] == [
        {"code": "INVALID_MANIFEST_TYPE", "message": "Expected dictionary but got list",
         "severity": "ERROR", "line": None},
    ]


def test_critic_explicit_manifest_invalid_name(server: MCPServer) -> None:
    payload = _critic(server, {"code": '{"name": 1}', "language": "manifest"})
    assert payload["diagnostics"][0]["code"] == "INVALID_NAME_IDENTIFIER"


def test_critic_explicit_json_on_empty_text(server: MCPServer) -> None:
    payload = _critic(server, {"code": "", "language": "json"})
    assert payload["score"] == 0.0
    assert payload["diagnostics"][0]["code"] == "INVALID_JSON"


def test_critic_language_text_falls_through_to_python(server: MCPServer) -> None:
    payload = _critic(server, {"code": "def f(:\n", "language": "text"})
    assert payload["diagnostics"][0]["code"] == "PYTHON_SYNTAX_ERROR"


def test_critic_unknown_language_falls_through_to_python(server: MCPServer) -> None:
    assert _critic(server, {"code": "x = 1\n", "language": "klingon"}) == {
        "status": "PASS", "score": 100.0, "summary": PASS_SUMMARY, "diagnostics": [], "suggestions": [],
    }


def test_critic_non_string_language_falls_through_to_python(server: MCPServer) -> None:
    # Wrong type for language: not "auto" and matches no branch, so the else branch runs.
    assert _critic(server, {"code": "x = 1\n", "language": 5})["status"] == "PASS"


def test_critic_strict_flag_requires_return_annotation(server: MCPServer) -> None:
    code = "def f(a):\n    return a\n"
    lenient = _critic(server, {"code": code})
    strict = _critic(server, {"code": code, "strict": True})
    assert lenient["diagnostics"] == []
    assert lenient["score"] == 100.0
    assert strict["score"] == 90.0
    assert strict["diagnostics"] == [
        {"code": "MISSING_RETURN_TYPE", "message": "Function 'f' lacks return type annotation.",
         "severity": "WARNING", "line": 1},
    ]


def test_critic_strict_flag_satisfied_by_return_annotation(server: MCPServer) -> None:
    assert _critic(server, {"code": "def f(a) -> int:\n    return a\n", "strict": True})["score"] == 100.0


def test_critic_wrong_type_code_is_error_envelope(server: MCPServer) -> None:
    result = _rpc(server, "agent_critic", {"code": 5})
    assert result["isError"] is True
    assert _text(result) == "Error executing tool 'agent_critic': 'int' object has no attribute 'strip'"


def test_critic_null_code_is_error_envelope(server: MCPServer) -> None:
    # Current behaviour: a JSON null for code is not defaulted, it reaches .strip().
    result = _rpc(server, "agent_critic", {"code": None})
    assert result["isError"] is True
    assert _text(result) == "Error executing tool 'agent_critic': 'NoneType' object has no attribute 'strip'"


def test_critic_large_artifact_is_truncated_to_default_budget(server: MCPServer) -> None:
    code = "try:\n    pass\nexcept:\n    pass\n" * 400
    text = _ok(server, "agent_critic", {"code": code})
    assert len(text.encode("utf-8")) <= 16384
    payload = json.loads(text)
    assert set(payload) == CRITIC_KEYS
    assert payload["status"] == "REJECT"


def test_critic_default_budget_is_16k_not_3k_current_behaviour(server: MCPServer) -> None:
    # Current behaviour: the egress budget is ContextBudget.MCP_DEFAULT_BYTES (16384),
    # not the 3072-byte reflector fallback. Output between 3 KB and 16 KB passes intact.
    code = "try:\n    pass\nexcept:\n    pass\n" * 60
    text = _ok(server, "agent_critic", {"code": code})
    assert len(text.encode("utf-8")) > 3072
    assert len(text.encode("utf-8")) <= 16384


# ══════════════════════════════════════════════════════════════════════════
# reflection: agent_reflect
# ══════════════════════════════════════════════════════════════════════════

REFLECT_KEYS = {"success", "status", "score", "artifact", "message", "recipe_recorded", "llm_patched", "requires_review"}


def _reflect(srv: MCPServer, arguments: dict[str, Any]) -> dict[str, Any]:
    return json.loads(_ok(srv, "agent_reflect", arguments))


def test_reflect_pass_on_first_iteration_exact_payload(server: MCPServer) -> None:
    assert _reflect(server, {"code": "x = 1\n"}) == {
        "success": True,
        "status": "PASS",
        "score": 100.0,
        "artifact": "x = 1\n",
        "message": "Achieved passing compliance score (100.0/100) on iteration 1.",
        "recipe_recorded": False,
        "llm_patched": False,
        "requires_review": False,
    }


def test_reflect_unresolvable_syntax_error_exact_payload(server: MCPServer) -> None:
    payload = _reflect(server, {"code": "def f(:\n"})
    assert set(payload) == REFLECT_KEYS
    assert payload == {
        "success": False,
        "status": "REJECT",
        "score": 0.0,
        "artifact": "def f(:",
        "message": "Unresolvable diagnostics: deterministic patcher cannot fix remaining violations.",
        "recipe_recorded": False,
        "llm_patched": False,
        "requires_review": False,
    }


def test_reflect_repairs_forbidden_call_and_records_recipe(server: MCPServer) -> None:
    payload = _reflect(server, {"code": "import os\nx = eval('1')\n", "max_iterations": 9})
    assert payload == {
        "success": True,
        "status": "PASS",
        "score": 100.0,
        "artifact": "import os\nx = None",
        "message": "Achieved passing compliance score (100.0/100) on iteration 2.",
        "recipe_recorded": True,
        "llm_patched": False,
        "requires_review": False,
    }


def test_reflect_bare_except_repaired_on_iteration_two(server: MCPServer) -> None:
    payload = _reflect(server, {"code": "try:\n    x = 1\nexcept:\n    pass\n"})
    assert payload["artifact"] == "try:\n    x = 1\nexcept Exception:\n    pass"
    assert payload["message"].endswith("on iteration 2.")


def test_reflect_recipe_is_recorded_under_issue_key(server: MCPServer) -> None:
    _ok(server, "agent_reflect", {"code": "import os\nx = eval('1')\n", "issue_key": "R5-EVAL"})
    assert _ok(server, "agent_memory_recipe_get", {"key": "R5-EVAL"}) == (
        "Auto-reflection recovery: FORBIDDEN_CALL (line 2) -> patched: FORBIDDEN_CALL; outcome=PASS"
    )


def test_reflect_default_max_iterations_is_three(server: MCPServer, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _record_reflector(monkeypatch)
    _ok(server, "agent_reflect", {"code": "x = 1\n"})
    assert seen[0]["max_iterations"] == 3


def test_reflect_max_iterations_is_clamped_to_five(server: MCPServer, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _record_reflector(monkeypatch)
    _ok(server, "agent_reflect", {"code": "x = 1\n", "max_iterations": 9})
    _ok(server, "agent_reflect", {"code": "x = 1\n", "max_iterations": 5})
    _ok(server, "agent_reflect", {"code": "x = 1\n", "max_iterations": 2})
    assert [s["max_iterations"] for s in seen] == [5, 5, 2]


def test_reflect_zero_max_iterations_is_passed_through_current_behaviour(server: MCPServer, monkeypatch: pytest.MonkeyPatch) -> None:
    # Current behaviour: the handler does not floor the value. The reflector runs one
    # iteration anyway, so the message reports a limit of 1.
    seen = _record_reflector(monkeypatch)
    payload = _reflect(server, {"code": "def f(:\n", "max_iterations": 0})
    assert seen[0]["max_iterations"] == 0
    assert payload["message"] == "Max iteration limit (1) reached without achieving pass score."


def test_reflect_negative_max_iterations_runs_once_current_behaviour(server: MCPServer) -> None:
    payload = _reflect(server, {"code": "def f(:\n", "max_iterations": -1})
    assert payload["message"] == "Max iteration limit (1) reached without achieving pass score."


def test_reflect_string_max_iterations_is_error_envelope(server: MCPServer) -> None:
    result = _rpc(server, "agent_reflect", {"code": "x = 1", "max_iterations": "3"})
    assert result["isError"] is True
    assert _text(result) == "Error executing tool 'agent_reflect': '<' not supported between instances of 'int' and 'str'"


def test_reflect_task_and_issue_keys_are_stringified(server: MCPServer, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _record_reflector(monkeypatch)
    _ok(server, "agent_reflect", {"code": "x = 1", "task_id": 42, "issue_key": 7})
    assert seen[-1]["task_id"] == "42"
    assert seen[-1]["issue_key"] == "7"


def test_reflect_empty_task_and_issue_keys_become_none(server: MCPServer, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _record_reflector(monkeypatch)
    _ok(server, "agent_reflect", {"code": "x = 1", "task_id": "", "issue_key": 0})
    assert seen[-1]["task_id"] is None
    assert seen[-1]["issue_key"] is None


def test_reflect_absent_keys_are_none(server: MCPServer, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _record_reflector(monkeypatch)
    _ok(server, "agent_reflect", {"code": "x = 1"})
    assert seen[-1]["task_id"] is None
    assert seen[-1]["issue_key"] is None


def test_reflect_missing_code_defaults_to_empty_pass(server: MCPServer) -> None:
    assert _reflect(server, {}) == {
        "success": True,
        "status": "PASS",
        "score": 100.0,
        "artifact": "",
        "message": "Achieved passing compliance score (100.0/100) on iteration 1.",
        "recipe_recorded": False,
        "llm_patched": False,
        "requires_review": False,
    }


def test_reflect_empty_history_reports_unknown_status(server: MCPServer, monkeypatch: pytest.MonkeyPatch) -> None:
    class EmptyHistory(SelfReflector):
        def reflect_and_patch(self, initial_artifact: str, context: dict[str, Any] | None = None) -> ReflectionResult:
            return ReflectionResult(success=False, final_artifact=initial_artifact, iterations=0,
                                    history=[], message="scripted: no iterations")

    monkeypatch.setattr(reflection_mod, "SelfReflector", EmptyHistory)
    assert _reflect(server, {"code": "x = 1"}) == {
        "success": False,
        "status": "UNKNOWN",
        "score": None,
        "artifact": "x = 1",
        "message": "scripted: no iterations",
        "recipe_recorded": False,
        "llm_patched": False,
        "requires_review": False,
    }


def test_reflect_llm_candidate_marks_llm_patched_and_review(
    server: MCPServer, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, make_script: Callable[[Path, str], Path]
) -> None:
    """Three mutable defaults push the score to 70 (REJECT). The fake claude CLI, never the real binary, returns a candidate.

    The rule patcher then fixes nothing (MUTABLE_DEFAULT_ARG is not rule-fixable), so the LLM candidate is the only repair.
    """
    candidate = "def f(a=None):\n    return a\n\ndef g(b=None):\n    return b\n\ndef h(c=None):\n    return c\n"
    script = make_script(
        tmp_path / "fake-claude",
        "import json, sys\n"
        "sys.stdin.read()\n"
        f"print(json.dumps({{'is_error': False, 'result': {candidate!r}}}))\n",
    )
    monkeypatch.setenv("AGENT_SYSTEM_CLAUDE", str(script))
    monkeypatch.setenv("AGENT_SYSTEM_LLM_PATCH", "1")
    code = "def f(a=[]):\n    return a\n\ndef g(b=[]):\n    return b\n\ndef h(c=[]):\n    return c\n"
    payload = _reflect(server, {"code": code})
    assert payload == {
        "success": True,
        "status": "PASS",
        "score": 100.0,
        "artifact": candidate.rstrip("\n"),
        "message": "Achieved passing compliance score (100.0/100) on iteration 2.",
        "recipe_recorded": True,
        "llm_patched": True,
        "requires_review": True,
    }


def test_reflect_llm_disabled_by_default_current_behaviour(server: MCPServer) -> None:
    payload = _reflect(server, {"code": "def f(a=[]):\n    return a\n"})
    assert payload["llm_patched"] is False
    assert payload["requires_review"] is False


def test_reflect_big_artifact_collapses_to_omitted_marker_current_behaviour(server: MCPServer) -> None:
    # A 3000-line artifact exceeds the 16 KB egress budget: the handler says that it left it out.
    code = "def f(:\n" * 3000
    text = _ok(server, "agent_reflect", {"code": code})
    assert len(text.encode("utf-8")) <= 16384
    assert json.loads(text) == {
        "success": False,
        "status": "REJECT",
        "score": 0.0,
        "message": "Unresolvable diagnostics: deterministic patcher cannot fix remaining violations.",
        "recipe_recorded": False,
        "llm_patched": False,
        "requires_review": False,
        "artifact": "[ARTIFACT LEFT OUT: its 23999 bytes do not fit in the result. It differs from the input. "
                    "Send the code in smaller parts.]",
    }


# ══════════════════════════════════════════════════════════════════════════
# project: agent_scan and agent_init_auto
# ══════════════════════════════════════════════════════════════════════════

PY_MANIFEST = {
    "root_path": "",
    "primary_language": "Python",
    "tech_stack": ["Python"],
    "test_framework": "pytest",
    "build_commands": {"test": "pytest"},
    "documentation_files": ["AGENTS.md"],
    "detected_rules": ["Use tabs."],
    "extra_metadata": {"project_name": "x", "manifest_files": ["pyproject.toml"]},
}


def test_scan_default_root_is_server_root(server: MCPServer) -> None:
    _write_python_project(server.root_path)
    manifest = _json_ok(server, "agent_scan", {})
    expected = dict(PY_MANIFEST, root_path=str(server.root_path))
    assert manifest == expected


def test_scan_empty_root_string_falls_back_to_server_root(server: MCPServer) -> None:
    _write_python_project(server.root_path)
    manifest = _json_ok(server, "agent_scan", {"root": ""})
    assert manifest["root_path"] == str(server.root_path)


def test_scan_explicit_root_overrides_server_root(server: MCPServer) -> None:
    # r6: an explicit root must live under the server root (outside roots are refused, see test_mcp_root_containment_r6).
    other = server.root_path / "other"
    other.mkdir()
    _write_python_project(other)
    manifest = _json_ok(server, "agent_scan", {"root": str(other)})
    assert manifest == dict(PY_MANIFEST, root_path=str(other.resolve()))


def test_scan_output_is_indent_two_manifest_dict(server: MCPServer) -> None:
    _write_python_project(server.root_path)
    text = _ok(server, "agent_scan", {})
    assert text == json.dumps(json.loads(text), indent=2)
    assert list(json.loads(text)) == [
        "root_path", "primary_language", "tech_stack", "test_framework", "build_commands",
        "documentation_files", "detected_rules", "extra_metadata",
    ]


def test_scan_missing_directory_is_empty_manifest_current_behaviour(server: MCPServer) -> None:
    missing = server.root_path / "missing"
    manifest = _json_ok(server, "agent_scan", {"root": str(missing)})
    assert manifest == {
        "root_path": str(missing),
        "primary_language": "Unknown",
        "tech_stack": [],
        "test_framework": None,
        "build_commands": {},
        "documentation_files": [],
        "detected_rules": [],
        "extra_metadata": {"manifest_files": []},
    }


def test_scan_non_string_root_is_error_envelope(server: MCPServer) -> None:
    result = _rpc(server, "agent_scan", {"root": 5})
    assert result["isError"] is True
    assert _text(result).startswith("Error executing tool 'agent_scan': argument should be a str or an os.PathLike object")


def test_init_auto_writes_tier1_files_and_reports_exact_payload(server: MCPServer) -> None:
    _write_python_project(server.root_path)
    payload = _json_ok(server, "agent_init_auto", {})
    rules = server.root_path / ".agent" / "rules.md"
    assert payload["status"] == "SUCCESS"
    assert payload["rules_path"] == str(rules)
    assert payload["rules_bytes"] == rules.stat().st_size == 235
    assert payload["chunks_indexed"] == 1
    assert payload["documents_failed"] == 0
    assert payload["manifest"] == dict(PY_MANIFEST, root_path=str(server.root_path))
    assert set(payload) == {"status", "rules_path", "rules_bytes", "chunks_indexed", "documents_failed", "manifest"}
    assert (server.root_path / "agent_plugin.json").is_file()


def test_init_auto_uses_explicit_root(server: MCPServer) -> None:
    target = server.root_path / "target"
    target.mkdir()
    _write_python_project(target)
    payload = _json_ok(server, "agent_init_auto", {"root": str(target)})
    assert payload["rules_path"] == str(target / ".agent" / "rules.md")
    assert payload["manifest"]["root_path"] == str(target.resolve())


def test_init_auto_empty_root_falls_back_to_server_root(server: MCPServer) -> None:
    _write_python_project(server.root_path)
    payload = _json_ok(server, "agent_init_auto", {"root": ""})
    assert payload["rules_path"] == str(server.root_path / ".agent" / "rules.md")


def test_init_auto_payload_does_not_exceed_budget_for_many_rules(server: MCPServer) -> None:
    lines = "".join(f"- Rule number {i:04d} must hold for every module.\n" for i in range(600))
    (server.root_path / "AGENTS.md").write_text("# Rules\n\n" + lines, encoding="utf-8")
    text = _ok(server, "agent_init_auto", {})
    assert len(text.encode("utf-8")) <= 16384
    assert json.loads(text)["status"] == "SUCCESS"


def test_init_auto_refuses_root_outside_server_root(server: MCPServer, tmp_path: Path) -> None:
    victim = tmp_path / "elsewhere"
    victim.mkdir()
    result = _rpc(server, "agent_init_auto", {"root": str(victim)})
    assert result["isError"] is True
    assert not (victim / "agent_plugin.json").exists()
    assert not (victim / ".agent").exists()


def test_init_auto_refuses_dotdot_traversal_out_of_server_root(server: MCPServer, tmp_path: Path) -> None:
    victim = tmp_path / "elsewhere"
    victim.mkdir()
    traversal = str(server.root_path / ".." / "elsewhere")
    result = _rpc(server, "agent_init_auto", {"root": traversal})
    assert result["isError"] is True
    assert not (victim / "agent_plugin.json").exists()
    assert not (victim / ".agent").exists()


def test_init_auto_refuses_symlink_escaping_server_root(server: MCPServer, tmp_path: Path) -> None:
    victim = tmp_path / "elsewhere"
    victim.mkdir()
    link = server.root_path / "link"
    link.symlink_to(victim, target_is_directory=True)
    result = _rpc(server, "agent_init_auto", {"root": str(link)})
    assert result["isError"] is True
    assert not (victim / "agent_plugin.json").exists()
    assert not (victim / ".agent").exists()


def test_init_auto_containment_error_text_is_exact_and_nothing_written(server: MCPServer, tmp_path: Path) -> None:
    victim = tmp_path / "elsewhere"
    victim.mkdir()
    result = _rpc(server, "agent_init_auto", {"root": str(victim)})
    assert result["isError"] is True
    assert _text(result) == (
        "Error executing tool 'agent_init_auto': "
        f"Security violation: path '{victim.resolve()}' is outside whitelisted directories: [{server.root_path}]"
    )
    assert list(victim.iterdir()) == []
    assert not (server.root_path / ".agent").exists()
    assert not (server.root_path / "agent_plugin.json").exists()


# ══════════════════════════════════════════════════════════════════════════
# reasoning: agent_plan
# ══════════════════════════════════════════════════════════════════════════

DOOR_ACTIONS = [
    {"name": "open", "preconditions": {}, "effects": {"door": True}},
    {"name": "close", "cost": 2.5, "preconditions": {"door": True}, "effects": {"door": False, "lamp": True}},
]
DOOR_PLAN_STEPS = [
    {"step_id": "step_1", "action": "open", "params": {"door": True}},
    {"step_id": "step_2", "action": "close", "params": {"door": False, "lamp": True}},
]


def _plan(srv: MCPServer, arguments: dict[str, Any]) -> dict[str, Any]:
    return _json_ok(srv, "agent_plan", arguments)


def test_plan_default_astar_exact_payload(server: MCPServer) -> None:
    payload = _plan(server, {"initial": {"door": False}, "goal_key": "lamp", "actions": DOOR_ACTIONS,
                             "use_memory_priors": False})
    assert payload["plan_id"].startswith("astar_plan_")
    assert payload == {
        "plan_id": payload["plan_id"],
        "score": 96.5,
        "step_count": 2,
        "steps": DOOR_PLAN_STEPS,
    }


def test_plan_mcts_method_uses_mcts_ids(server: MCPServer) -> None:
    payload = _plan(server, {"initial": {"door": False}, "goal_key": "lamp", "actions": DOOR_ACTIONS,
                             "method": "mcts", "use_memory_priors": False})
    assert payload["plan_id"].startswith("mcts_plan_")
    assert [s["step_id"] for s in payload["steps"]] == ["mcts_step_1", "mcts_step_2"]
    assert payload["score"] == 96.5


def test_plan_unknown_method_falls_back_to_astar(server: MCPServer) -> None:
    payload = _plan(server, {"initial": {"door": False}, "goal_key": "lamp", "actions": DOOR_ACTIONS,
                             "method": "dijkstra", "use_memory_priors": False})
    assert payload["plan_id"].startswith("astar_plan_")


def test_plan_score_is_hundred_minus_total_cost(server: MCPServer) -> None:
    single = [{"name": "open", "effects": {"lamp": True}}]
    default_cost = _plan(server, {"initial": {}, "goal_key": "lamp", "actions": single, "use_memory_priors": False})
    explicit = [{"name": "open", "cost": 4, "effects": {"lamp": True}}]
    costly = _plan(server, {"initial": {}, "goal_key": "lamp", "actions": explicit, "use_memory_priors": False})
    assert default_cost["score"] == 99.0
    assert costly["score"] == 96.0


def test_plan_goal_value_default_is_true(server: MCPServer) -> None:
    actions = [{"name": "on", "effects": {"lamp": "on"}}]
    unreachable = _plan(server, {"initial": {}, "goal_key": "lamp", "actions": actions, "use_memory_priors": False})
    reached = _plan(server, {"initial": {}, "goal_key": "lamp", "goal_value": "on", "actions": actions,
                             "use_memory_priors": False})
    assert unreachable["status"] == "unreachable"
    assert reached["step_count"] == 1


def test_plan_unreachable_goal_exact_payload(server: MCPServer) -> None:
    payload = _plan(server, {"initial": {"door": False}, "goal_key": "nope", "actions": DOOR_ACTIONS,
                             "use_memory_priors": False})
    assert payload == {
        "plan_id": None,
        "status": "unreachable",
        "score": 0.0,
        "step_count": 0,
        "steps": [],
        "warnings": [],
    }


def test_plan_unmet_precondition_is_unreachable(server: MCPServer) -> None:
    actions = [{"name": "close", "preconditions": {"door": True}, "effects": {"lamp": True}}]
    payload = _plan(server, {"initial": {"door": False}, "goal_key": "lamp", "actions": actions,
                             "use_memory_priors": False})
    assert payload["status"] == "unreachable"


def test_plan_missing_effects_default_to_none_reached(server: MCPServer) -> None:
    payload = _plan(server, {"initial": {}, "goal_key": "lamp", "actions": [{"name": "noop"}],
                             "use_memory_priors": False})
    assert payload["status"] == "unreachable"


def test_plan_empty_action_list_without_plugin_is_text_error(server: MCPServer) -> None:
    text = _ok(server, "agent_plan", {"initial": {}, "goal_key": "lamp", "actions": []})
    assert text == "Error: No actions provided via arguments or project plugin."


def test_plan_no_actions_key_without_plugin_is_text_error(server: MCPServer) -> None:
    text = _ok(server, "agent_plan", {"initial": {}, "goal_key": "lamp", "use_memory_priors": False})
    assert text == "Error: No actions provided via arguments or project plugin."


def test_plan_action_without_name_is_error_envelope(server: MCPServer) -> None:
    result = _rpc(server, "agent_plan", {"initial": {}, "goal_key": "x", "actions": [{"cost": 1}]})
    assert result["isError"] is True
    assert _text(result) == "Error executing tool 'agent_plan': 'name'"


def test_plan_non_dict_initial_is_error_envelope(server: MCPServer) -> None:
    result = _rpc(server, "agent_plan", {"initial": 5, "goal_key": "x", "actions": DOOR_ACTIONS})
    assert result["isError"] is True
    assert _text(result) == "Error executing tool 'agent_plan': 'int' object has no attribute 'get'"


def test_plan_missing_goal_key_is_unreachable_current_behaviour(server: MCPServer) -> None:
    # goal_key is declared required but not enforced; an absent key becomes "".
    payload = _plan(server, {"initial": {}, "actions": DOOR_ACTIONS, "use_memory_priors": False})
    assert payload["status"] == "unreachable"


def _record_recipe(srv: MCPServer, key: str, recipe: str) -> None:
    assert "Successfully recorded" in _ok(srv, "agent_memory_recipe_record", {"key": key, "recipe": recipe})


def test_plan_recovery_recipe_adds_warning_and_penalises_action(server: MCPServer) -> None:
    _record_recipe(server, "open", "check the latch first")
    payload = _plan(server, {"initial": {"door": False}, "goal_key": "lamp", "actions": DOOR_ACTIONS})
    assert payload["memory_warnings"] == [{"action": "open", "recipe": "check the latch first"}]
    # The recipe multiplies the action cost by 1.5: open 1.0 -> 1.5, so 1.5 + 2.5 = 4.0 total.
    assert payload["score"] == 96.0


def test_plan_recovery_recipe_ignored_when_priors_disabled(server: MCPServer) -> None:
    _record_recipe(server, "open", "check the latch first")
    payload = _plan(server, {"initial": {"door": False}, "goal_key": "lamp", "actions": DOOR_ACTIONS,
                             "use_memory_priors": False})
    assert "memory_warnings" not in payload
    assert payload["score"] == 96.5


def test_plan_prior_estimator_failure_falls_back_to_plain_planner(
    server: MCPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _record_recipe(server, "open", "check the latch first")

    def boom(self: Any, actions: Any, goal_context: str = "") -> Any:
        raise RuntimeError("priors unavailable")

    monkeypatch.setattr(priors_mod.MemoryPriorEstimator, "estimate", boom)
    payload = _plan(server, {"initial": {"door": False}, "goal_key": "lamp", "actions": DOOR_ACTIONS})
    assert "memory_warnings" not in payload
    assert payload["score"] == 96.5


def test_plan_steps_carry_action_name_and_post_state_params(server: MCPServer) -> None:
    payload = _plan(server, {"initial": {"door": False}, "goal_key": "lamp", "actions": DOOR_ACTIONS,
                             "use_memory_priors": False})
    assert [s["action"] for s in payload["steps"]] == ["open", "close"]
    assert set(payload["steps"][0]) == {"step_id", "action", "params"}


# ══════════════════════════════════════════════════════════════════════════
# context: agent_context_prepare
# ══════════════════════════════════════════════════════════════════════════

CTX_KEYS = {"goal", "detail_level", "memories", "matched_skills", "budget_info"}
EXPANDED_BUDGET = 49152
CTX_BUDGET = 9216  # retrieval payload cap
CTX_ITEM = 3072  # retrieval item cap


def _ctx(srv: MCPServer, arguments: dict[str, Any]) -> dict[str, Any]:
    return _json_ok(srv, "agent_context_prepare", arguments)


def test_context_empty_goal_is_error_object(server: MCPServer) -> None:
    assert _ok(server, "agent_context_prepare", {"goal": "   "}) == '{"error": "empty goal"}'
    assert _ok(server, "agent_context_prepare", {}) == '{"error": "empty goal"}'


def test_context_minimal_payload_exact_with_budget_info(server: MCPServer) -> None:
    payload = _ctx(server, {"goal": "hello world"})
    assert payload == {
        "goal": "hello world",
        "detail_level": "expanded",
        "memories": [],
        "matched_skills": [],
        "budget_info": {"bytes_used": 89, "budget_bytes": CTX_BUDGET},
    }


def test_context_goal_is_stripped(server: MCPServer) -> None:
    assert _ctx(server, {"goal": "  hello world  "})["goal"] == "hello world"


def test_context_non_string_goal_is_stringified(server: MCPServer) -> None:
    assert _ctx(server, {"goal": 7})["goal"] == "7"


def test_context_null_goal_becomes_literal_none_current_behaviour(server: MCPServer) -> None:
    # Current behaviour: str(None) is "None", so a null goal is not rejected as empty.
    assert _ctx(server, {"goal": None})["goal"] == "None"


def test_context_summary_detail_level_byte_count_and_flag(server: MCPServer) -> None:
    payload = _ctx(server, {"goal": "hello world", "detail_level": "summary"})
    assert payload["detail_level"] == "summary"
    assert payload["budget_info"]["bytes_used"] == 88


@pytest.mark.parametrize("level", ["zzz", "EXPANDED", "Summary", None, 3])
def test_context_invalid_detail_level_becomes_expanded(server: MCPServer, level: Any) -> None:
    payload = _ctx(server, {"goal": "hello world", "detail_level": level})
    assert payload["detail_level"] == "expanded"


def test_context_budget_info_matches_content_bytes(server: MCPServer) -> None:
    payload = _ctx(server, {"goal": "deploy the app"})
    content = {k: v for k, v in payload.items() if k != "budget_info"}
    assert set(payload) == CTX_KEYS
    assert payload["budget_info"]["bytes_used"] == len(json.dumps(content, ensure_ascii=False).encode("utf-8"))
    assert payload["budget_info"]["budget_bytes"] == CTX_BUDGET


def test_context_root_empty_string_falls_back_to_server_root(server: MCPServer) -> None:
    assert _ctx(server, {"goal": "hello world", "root": ""})["goal"] == "hello world"


def test_context_expanded_budget_constant_is_48k(server: MCPServer) -> None:
    assert CognitiveToolsDispatcher._budget_for("agent_context_prepare", {}) == EXPANDED_BUDGET


def _write_skill(root: Path, body: str) -> Path:
    skill = root / "skills" / "deploy" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: deploy-app\ndescription: Ship the app to prod\n---\n" + body, encoding="utf-8")
    return skill


STEP_BODY = "Step line. " * 60


def test_context_expanded_skill_returns_full_instructions(server: MCPServer) -> None:
    skill = _write_skill(server.root_path, STEP_BODY)
    payload = _ctx(server, {"goal": "deploy the app"})
    assert payload["matched_skills"] == [{
        "name": "deploy-app",
        "description": "Ship the app to prod",
        "path": str(skill.resolve()),
        "instructions": STEP_BODY.strip(),
    }]


def test_context_summary_skill_clamps_instructions_to_200(server: MCPServer) -> None:
    _write_skill(server.root_path, STEP_BODY)
    payload = _ctx(server, {"goal": "deploy the app", "detail_level": "summary"})
    entry = payload["matched_skills"][0]
    assert len(entry["instructions"]) == 200
    assert entry["instructions"] == STEP_BODY.strip()[:200]


def test_context_skill_without_body_has_no_instructions_key(server: MCPServer) -> None:
    _write_skill(server.root_path, "")
    payload = _ctx(server, {"goal": "deploy the app"})
    assert payload["matched_skills"] and "instructions" not in payload["matched_skills"][0]


def test_context_skill_root_argument_searches_that_root(server: MCPServer) -> None:
    # r6: the explicit root must live under the server root (outside roots are refused).
    other = server.root_path / "other"
    skill = _write_skill(other, STEP_BODY)
    payload = _ctx(server, {"goal": "deploy the app", "root": str(other)})
    assert [m["path"] for m in payload["matched_skills"]] == [str(skill.resolve())]


def test_context_skill_registry_is_cached_per_root_current_behaviour(server: MCPServer) -> None:
    _write_skill(server.root_path, STEP_BODY)
    assert len(_ctx(server, {"goal": "deploy the app"})["matched_skills"]) == 1
    extra = server.root_path / "skills" / "rollback" / "SKILL.md"
    extra.parent.mkdir(parents=True)
    extra.write_text("---\nname: rollback-app\ndescription: Roll back the deploy\n---\nUndo.", encoding="utf-8")
    # Current behaviour: the cached registry is not re-scanned on later calls.
    names = [m["name"] for m in _ctx(server, {"goal": "rollback the deploy"})["matched_skills"]]
    assert "rollback-app" not in names


def test_context_skill_scan_failure_yields_no_skills(server: MCPServer, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_skill(server.root_path, STEP_BODY)

    def denied(self: SkillRegistry, dir_path: Any) -> int:
        raise PermissionError("denied")

    monkeypatch.setattr(SkillRegistry, "scan_directory", denied)
    payload = _ctx(server, {"goal": "deploy the app"})
    assert payload["matched_skills"] == []
    assert payload["goal"] == "deploy the app"


def test_context_skill_search_failure_yields_no_skills(server: MCPServer, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_skill(server.root_path, STEP_BODY)

    def broken(self: SkillRegistry, *args: Any, **kwargs: Any) -> Any:
        raise ValueError("bad search")

    monkeypatch.setattr(SkillRegistry, "search_skills", broken)
    assert _ctx(server, {"goal": "deploy the app"})["matched_skills"] == []


def test_context_clear_skill_cache_forces_rescan(server: MCPServer) -> None:
    _write_skill(server.root_path, STEP_BODY)
    assert len(_ctx(server, {"goal": "deploy the app"})["matched_skills"]) == 1
    clear_skill_cache()
    assert context_mod._SKILL_REGISTRY_CACHE == {}


def test_context_memories_capped_at_five_and_reordered(server: MCPServer) -> None:
    """Anti lost-in-the-middle ordering: [best, 3rd, 4th, 5th, 2nd] over the raw search order."""
    texts = [f"deploy note {i} " + "deploy " * (i + 1) for i in range(6)]
    for i, text in enumerate(texts):
        _ok(server, "agent_memory_index", {"text": text, "task_id": f"t{i}"})
    raw = SemanticMemory(store=server.tools.store).search(
        "deploy", top_k=5, expand_parents=True, max_bytes=EXPANDED_BUDGET,
    )
    assert len(raw) == 5
    raw_ids = [r.item_id for r in raw]
    payload = _ctx(server, {"goal": "deploy"})
    assert [m["item_id"] for m in payload["memories"]] == [raw_ids[0], raw_ids[2], raw_ids[3], raw_ids[4], raw_ids[1]]


def test_context_two_memories_keep_search_order(server: MCPServer) -> None:
    _ok(server, "agent_memory_index", {"text": "deploy alpha", "task_id": "a"})
    _ok(server, "agent_memory_index", {"text": "deploy beta deploy beta", "task_id": "b"})
    raw = SemanticMemory(store=server.tools.store).search("deploy", top_k=5, expand_parents=True, max_bytes=EXPANDED_BUDGET)
    payload = _ctx(server, {"goal": "deploy"})
    assert [m["item_id"] for m in payload["memories"]] == [r.item_id for r in raw]


def test_context_memory_item_payload_has_exact_keys(server: MCPServer) -> None:
    _ok(server, "agent_memory_index", {"text": "deploy alpha", "task_id": "a1"})
    payload = _ctx(server, {"goal": "deploy"})
    item = payload["memories"][0]
    assert set(item) == {"item_id", "score", "category", "content", "source_task_id",
                         "source_issue_key", "reinforcement_count"}
    assert item["content"] == "deploy alpha"
    assert item["source_task_id"] == "a1"
    assert item["source_issue_key"] is None
    assert item["reinforcement_count"] == 1


def test_context_oversized_goal_is_cut_and_memories_stay(server: MCPServer) -> None:
    _ok(server, "agent_memory_index", {"text": "deploy alpha", "task_id": "a1"})
    text = _ok(server, "agent_context_prepare", {"goal": "deploy " * 9000})
    assert len(text.encode("utf-8")) <= CTX_BUDGET
    payload = json.loads(text)
    assert set(payload) == CTX_KEYS
    assert payload["goal"].endswith("[TRUNCATED]")
    assert len(json.dumps(payload["goal"]).encode("utf-8")) <= 2048
    assert [m["content"] for m in payload["memories"]] == ["deploy alpha"]
    content = {k: v for k, v in payload.items() if k != "budget_info"}
    assert payload["budget_info"]["bytes_used"] == len(json.dumps(content, ensure_ascii=False).encode("utf-8"))


# Newlines and control characters grow when JSON escapes them.
@pytest.mark.parametrize("filler", ["x", "line\n", "\x01"])
def test_context_oversize_memories_and_skills_keep_rank_two(
    server: MCPServer, monkeypatch: pytest.MonkeyPatch, filler: str
) -> None:
    hits = [MemoryItem(item_id=f"m{i}", content=f"rank {i} " + filler * 40000, category="c") for i in range(1, 6)]
    seen: dict[str, Any] = {}

    def search(self: Any, query: str, **kwargs: Any) -> list[MemoryItem]:
        seen.update(kwargs, query=query)
        return hits

    skills = [{"name": f"s{i}", "description": "d", "path": "p", "instructions": "y" * 30000} for i in range(1, 6)]
    monkeypatch.setattr(SemanticMemory, "search", search)
    monkeypatch.setattr(CognitiveToolsDispatcher, "_match_skills", lambda *a, **k: [dict(s) for s in skills])
    goal = filler.join("g" * 30000)
    text = _ok(server, "agent_context_prepare", {"goal": goal})
    assert len(text.encode("utf-8")) <= CTX_BUDGET
    payload = json.loads(text)
    assert set(payload) == CTX_KEYS  # the generic truncator did not run
    assert seen["query"] == goal and seen["max_bytes"] == sys.maxsize
    assert [m["item_id"] for m in payload["memories"]] == ["m1", "m3", "m4", "m5", "m2"]
    assert [s["name"] for s in payload["matched_skills"]] == ["s1", "s2", "s3", "s4", "s5"]
    texts = [m["content"] for m in payload["memories"]] + [s["instructions"] for s in payload["matched_skills"]]
    assert all("[TRUNCATED]" in t for t in texts)
    assert all(_size(i) <= CTX_ITEM for i in [*payload["memories"], *payload["matched_skills"]])
    assert len(text.encode("utf-8")) > CTX_BUDGET * 0.9  # the room is used
    content = {k: v for k, v in payload.items() if k != "budget_info"}
    assert payload["budget_info"]["bytes_used"] == len(json.dumps(content, ensure_ascii=False).encode("utf-8"))


def _size(item: Any) -> int:
    return len(json.dumps(item, ensure_ascii=False).encode("utf-8"))


def _prepare(
    server: MCPServer, monkeypatch: pytest.MonkeyPatch, hits: list[MemoryItem], skills: list[dict[str, str]], goal: str = "g"
) -> dict[str, Any]:
    """agent_context_prepare over scripted search and skill results, with the invariants of every payload."""
    monkeypatch.setattr(SemanticMemory, "search", lambda *a, **k: hits)
    monkeypatch.setattr(CognitiveToolsDispatcher, "_match_skills", lambda *a, **k: [dict(x) for x in skills])
    text = _ok(server, "agent_context_prepare", {"goal": goal})
    assert len(text.encode("utf-8")) <= CTX_BUDGET
    payload = json.loads(text)
    assert set(payload) == CTX_KEYS
    content = {k: v for k, v in payload.items() if k != "budget_info"}
    assert payload["budget_info"]["bytes_used"] == len(json.dumps(content, ensure_ascii=False).encode("utf-8"))
    return payload


def _hit(i: int, content: str, **fields: Any) -> MemoryItem:
    return MemoryItem(item_id=f"m{i}", content=content, category="c", **fields)


def _skill(i: int, instructions: str, description: str = "d") -> dict[str, str]:
    return {"name": f"s{i}", "description": description, "path": "p", "instructions": instructions}


def test_context_memories_of_escapes_are_cut_not_dropped(server: MCPServer, monkeypatch: pytest.MonkeyPatch) -> None:
    hits = [_hit(i, "charlie " + "\x1b[0m\x01\x02" * 3000) for i in (1, 2, 3)]
    memories = _prepare(server, monkeypatch, hits, [])["memories"]
    assert [m["item_id"] for m in memories] == ["m1", "m3", "m2"]
    assert all(m["content"].startswith("charlie ") and m["content"].endswith("[TRUNCATED]") for m in memories)


def test_context_payload_that_fits_is_not_cut(server: MCPServer, monkeypatch: pytest.MonkeyPatch) -> None:
    lint = "\n".join(json.dumps({"code": "E501", "line": n, "msg": "line too long"}) for n in range(24))
    hits = [_hit(i, f"note {i}\n\n[PARENT TRACE t]\n{lint}") for i in range(1, 6)]
    memories = _prepare(server, monkeypatch, hits, [])["memories"]
    assert [m["content"] for m in memories] == [hits[i].content for i in (0, 2, 3, 4, 1)]


def test_context_oversize_issue_key_removes_no_memory(server: MCPServer, monkeypatch: pytest.MonkeyPatch) -> None:
    hits = [_hit(1, "a " * 20000, source_issue_key="k" * 60000), _hit(2, "b"), _hit(3, "c")]
    memories = _prepare(server, monkeypatch, hits, [])["memories"]
    assert [m["item_id"] for m in memories] == ["m1", "m3", "m2"]
    assert memories[0]["content"].endswith("[TRUNCATED]")
    assert memories[0]["source_issue_key"].endswith("[TRUNCATED]") and "_omitted" not in memories[0]
    assert [m["content"] for m in memories[1:]] == ["c", "b"]


def test_context_oversize_list_field_does_not_empty_the_texts(
    server: MCPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    skill = {**_skill(1, "y" * 500), "description": ["d" * 100] * 600}
    [got] = _prepare(server, monkeypatch, [], [skill])["matched_skills"]
    assert (got["name"], got["instructions"]) == ("s1", "y" * 500)


@pytest.mark.parametrize(
    "skills",
    [
        [_skill(1, "y" * 2900), *(_skill(i, "y" * 500) for i in range(2, 6))],
        [_skill(i, "y", "d" * 1600) for i in range(1, 6)],
    ],
    ids=["one-big-instructions", "big-descriptions"],
)
def test_context_skills_that_fit_are_not_cut(
    server: MCPServer, monkeypatch: pytest.MonkeyPatch, skills: list[dict[str, str]]
) -> None:
    assert _prepare(server, monkeypatch, [], skills)["matched_skills"] == skills


def test_context_what_small_items_do_not_use_goes_to_the_big_one(
    server: MCPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # one big item alone cannot pass the item cap, so three share what the two small ones leave
    skills = [*(_skill(i, "y" * 90000) for i in range(1, 4)), *(_skill(i, "y" * 500) for i in range(4, 6))]
    payload = _prepare(server, monkeypatch, [], skills)
    assert payload["matched_skills"][3:] == skills[3:]
    for big in payload["matched_skills"][:3]:
        assert big["instructions"].endswith("[TRUNCATED]")
        assert CTX_BUDGET // 5 < _size(big) <= CTX_ITEM  # more than an equal fifth
    assert payload["budget_info"]["bytes_used"] > CTX_BUDGET - 500


def test_context_long_ids_beside_content_cut_every_field_and_keep_it(
    server: MCPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    hits = [_hit(i, "a" * 4014, source_task_id="t" * 151, source_issue_key="k" * 151) for i in range(1, 6)]
    payload = _prepare(server, monkeypatch, hits, [_skill(i, "y" * 9216) for i in range(1, 6)])
    for m in payload["memories"]:
        assert m["content"].startswith("a") and m["content"].endswith("[TRUNCATED]")
        assert (m["source_task_id"], m["source_issue_key"]) == ("t" * 151, "k" * 151)  # smaller than a share
    assert payload["budget_info"]["bytes_used"] > CTX_BUDGET - 500


def test_context_cut_uses_the_room_when_only_the_tail_escapes(
    server: MCPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = _prepare(server, monkeypatch, [_hit(1, "x" * 1500 + "\x01" * 30000)], [])
    assert payload["memories"][0]["content"].endswith("[TRUNCATED]")
    assert CTX_ITEM - 50 < _size(payload["memories"][0]) <= CTX_ITEM  # one item: its cap is the room


def test_context_fuzz_sizes_and_escapes_drops_no_item(server: MCPServer, monkeypatch: pytest.MonkeyPatch) -> None:
    rng = random.Random(6)

    def text() -> str:
        unit = rng.choice(["x", "line\n", "\x01", '"\\', "é", "```\n"])
        return unit * rng.choice([0, 1, 50, 300, 2000, 20000])

    def long_id(prefix: str) -> str:
        return prefix + "-" + "i" * rng.choice([0, 1500, 20000])

    for _ in range(40):
        hits = [
            MemoryItem(item_id=long_id(f"m{i}"), content=text(), category="c",
                       source_task_id=rng.choice([None, "t", long_id("t")]),
                       source_issue_key=rng.choice([None, "k", text()]))
            for i in range(1, rng.randint(1, 6))
        ]
        skills = [_skill(i, text(), text()) for i in range(rng.randint(0, 5))]
        payload = _prepare(server, monkeypatch, hits, skills, goal="g" + text())
        by_id = {m["item_id"].split("-")[0]: m for m in payload["memories"]}
        assert sorted(by_id) == [h.item_id.split("-")[0] for h in hits]
        assert all(by_id[h.item_id.split("-")[0]]["content"] for h in hits if h.content)
        assert [x["name"] for x in payload["matched_skills"]] == [x["name"] for x in skills]
        assert all(x["instructions"] for x, y in zip(payload["matched_skills"], skills) if y["instructions"])
        items = [*payload["memories"], *payload["matched_skills"]]
        assert all(_size(i) <= CTX_ITEM for i in items)
        cut = [i for i in items if "[TRUNCATED]" in json.dumps(i)]
        if cut and payload["budget_info"]["bytes_used"] <= CTX_BUDGET * 0.9:
            assert all(_size(i) > CTX_ITEM * 0.9 for i in cut)  # cut by the item cap alone, which is used


def test_context_summary_budget_is_also_9k(server: MCPServer) -> None:
    payload = _ctx(server, {"goal": "hello world", "detail_level": "summary"})
    assert payload["budget_info"]["budget_bytes"] == CTX_BUDGET


def test_dispatcher_budget_defaults_current_behaviour() -> None:
    # Current behaviour: the MCP egress defaults are 16 KB (default) and 48 KB (expanded).
    budget = CognitiveToolsDispatcher._budget_for
    assert budget("agent_critic", {}) == 16384
    assert budget("agent_memory_search", {"expand_parents": True}) == EXPANDED_BUDGET
    assert budget("agent_memory_search", {"detail_level": "expanded"}) == EXPANDED_BUDGET
    assert budget("agent_memory_search", {"detail_level": "summary"}) == 16384


# ══════════════════════════════════════════════════════════════════════════
# Additional killers: non-string argument keys, output formatting, defaults,
# project plugin, semantic priors, MCTS parameters, context reorder and budget.
#
# Non-string keys (None, False) cannot come from a JSON-RPC client. They are
# reached through CognitiveToolsDispatcher.dispatch in process, and they show
# that every argument is read by its exact string name and default.
# ══════════════════════════════════════════════════════════════════════════


def _dispatch(srv: MCPServer, name: str, arguments: dict[str, Any]) -> Any:
    return json.loads(srv.tools.dispatch(name, arguments))


def test_critic_non_string_keys_are_never_consulted(server: MCPServer) -> None:
    assert _dispatch(server, "agent_critic", {None: "def f(:\n"})["status"] == "PASS"
    assert _dispatch(server, "agent_critic", {"code": "def f(a):\n    return a\n", False: True, None: True})["score"] == 100.0
    assert _dispatch(server, "agent_critic", {"code": "{bad", None: "markdown"})["diagnostics"][0]["code"] == "INVALID_JSON"


def test_reflect_non_string_keys_are_never_consulted(server: MCPServer, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _record_reflector(monkeypatch)
    _dispatch(server, "agent_reflect", {"code": "x = 1\n", None: 1})
    assert seen[-1]["max_iterations"] == 3


def test_project_non_string_keys_are_never_consulted(server: MCPServer, tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.mkdir()
    _write_python_project(server.root_path)
    assert _dispatch(server, "agent_scan", {None: str(other)})["root_path"] == str(server.root_path)
    payload = _dispatch(server, "agent_init_auto", {None: str(other)})
    assert payload["rules_path"] == str(server.root_path / ".agent" / "rules.md")


def test_context_non_string_keys_are_never_consulted(server: MCPServer, tmp_path: Path) -> None:
    other = tmp_path / "other"
    _write_skill(other, STEP_BODY)
    payload = _dispatch(server, "agent_context_prepare", {"goal": "deploy the app", None: str(other)})
    assert payload["matched_skills"] == []


def test_init_auto_output_is_indent_two(server: MCPServer) -> None:
    _write_python_project(server.root_path)
    text = _ok(server, "agent_init_auto", {})
    assert text == json.dumps(json.loads(text), indent=2)


def test_reflect_output_is_indent_two(server: MCPServer) -> None:
    text = _ok(server, "agent_reflect", {"code": "x = 1\n"})
    assert text == json.dumps(json.loads(text), indent=2)


def test_plan_output_is_indent_two_for_plan_and_unreachable(server: MCPServer) -> None:
    text = _ok(server, "agent_plan", {"initial": {"door": False}, "goal_key": "lamp", "actions": DOOR_ACTIONS,
                                      "use_memory_priors": False})
    assert text == json.dumps(json.loads(text), indent=2)
    text = _ok(server, "agent_plan", {"initial": {"door": False}, "goal_key": "nope", "actions": DOOR_ACTIONS,
                                      "use_memory_priors": False})
    assert text == json.dumps(json.loads(text), indent=2)


def test_plan_missing_initial_defaults_to_empty_state(server: MCPServer) -> None:
    payload = _plan(server, {"goal_key": "lamp", "actions": [{"name": "open", "effects": {"lamp": True}}],
                             "use_memory_priors": False})
    assert payload["step_count"] == 1
    assert payload["steps"][0]["action"] == "open"


def test_plan_missing_goal_key_is_empty_string_key(server: MCPServer) -> None:
    # Current behaviour: an absent goal_key becomes "", so a state holding "" = true is already at goal.
    payload = _plan(server, {"initial": {"": True}, "actions": DOOR_ACTIONS, "use_memory_priors": False})
    assert payload["step_count"] == 0
    assert payload["steps"] == []
    assert payload["score"] == 100.0


def test_plan_non_string_keys_are_never_consulted(server: MCPServer) -> None:
    base = {"initial": {}, "goal_key": "lamp", "use_memory_priors": False}
    # goal_value default is True, not "on"
    on_actions = [{"name": "on", "effects": {"lamp": "on"}}]
    assert _dispatch(server, "agent_plan", {**base, "actions": on_actions, None: "on"})["status"] == "unreachable"
    # method default is astar, not mcts
    payload = _dispatch(server, "agent_plan", {"initial": {"door": False}, "goal_key": "lamp",
                                               "use_memory_priors": False, "actions": DOOR_ACTIONS, None: "mcts"})
    assert payload["plan_id"].startswith("astar_plan_")
    # per-action cost default is 1.0, and preconditions default is {}
    costed = [{"name": "open", None: 9.0, "effects": {"lamp": True}}]
    assert _dispatch(server, "agent_plan", {**base, "actions": costed})["score"] == 99.0
    gated = [{"name": "open", None: {"door": True}, "effects": {"lamp": True}}]
    assert _dispatch(server, "agent_plan", {**base, "actions": gated})["step_count"] == 1


def test_plan_without_actions_uses_project_plugin(server: MCPServer) -> None:
    (server.root_path / "r5_plugin_mod.py").write_text(
        "from agent_system.reasoning.transition import ActionDefinition\n"
        "from agent_system.sdk.contracts import BasePlugin\n\n"
        "class R5Plugin(BasePlugin):\n"
        "    def get_actions(self):\n"
        "        return [ActionDefinition(name='domain_deploy', cost=2.0,"
        " preconditions={'build': True}, effects={'deployed': True})]\n",
        encoding="utf-8",
    )
    (server.root_path / "agent_plugin.json").write_text(
        json.dumps({"name": "r5_plugin", "entrypoint": "r5_plugin_mod:R5Plugin"}), encoding="utf-8",
    )
    payload = _plan(server, {"initial": {"build": True}, "goal_key": "deployed", "use_memory_priors": False})
    assert payload["score"] == 98.0
    assert payload["steps"] == [{"step_id": "step_1", "action": "domain_deploy", "params": {"deployed": True}}]


def _semantic_prior_fixture(srv: MCPServer, tmp_path: Path) -> None:
    """Route the dispatcher store to an alternate DB and index the insights there.

    The default DB stays empty, so a handler that builds its semantic memory on the
    default store would see no priors. Two short 'open' insights carry issue keys,
    which excludes them from priors. The long 'open lamp' insight is the only usable
    hit for the goal-context query and ranks below them for the bare query.
    """
    srv.tools._store = SQLiteStore(tmp_path / "alt.db")
    _ok(srv, "agent_memory_index", {"text": "open crate", "issue_key": "R5-X1"})
    _ok(srv, "agent_memory_index", {"text": "open box", "issue_key": "R5-X2"})
    _ok(srv, "agent_memory_index", {"text": "open lamp latch carefully " + "filler words " * 12})


def test_plan_semantic_prior_uses_goal_context_and_dispatcher_store(server: MCPServer, tmp_path: Path) -> None:
    _semantic_prior_fixture(server, tmp_path)
    payload = _plan(server, {"initial": {"door": False}, "goal_key": "lamp", "actions": DOOR_ACTIONS})
    # open: cost 1.0 * (1 - 0.05 * 1) = 0.95; close: 2.5 -> total 3.45
    assert payload["score"] == 96.55
    assert "memory_warnings" not in payload


def test_plan_semantic_prior_disabled_when_priors_off(server: MCPServer, tmp_path: Path) -> None:
    _semantic_prior_fixture(server, tmp_path)
    payload = _plan(server, {"initial": {"door": False}, "goal_key": "lamp", "actions": DOOR_ACTIONS,
                             "use_memory_priors": False})
    assert payload["score"] == 96.5


def test_mcts_receives_depth_simulations_and_recipe_priors(server: MCPServer, monkeypatch: pytest.MonkeyPatch) -> None:
    recorded: dict[str, Any] = {"init": None, "plan": None}

    class Recording(MCTSPlanner):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            recorded["init"] = (len(args), dict(kwargs))
            super().__init__(*args, **kwargs)

        def plan(self, *args: Any, **kwargs: Any) -> Any:
            recorded["plan"] = (len(args), dict(kwargs))
            return super().plan(*args, **kwargs)

    monkeypatch.setattr(reasoning_mod, "MCTSPlanner", Recording)
    _record_recipe(server, "open", "check the latch first")
    _ok(server, "agent_plan", {"initial": {"door": False}, "goal_key": "lamp", "actions": DOOR_ACTIONS,
                               "method": "mcts"})
    assert recorded["init"] == (1, {"max_rollout_depth": 15, "action_priors": {"open": -10.0}})
    assert recorded["plan"] == (2, {"simulations": 50})


def test_mcts_without_priors_passes_none(server: MCPServer, monkeypatch: pytest.MonkeyPatch) -> None:
    recorded: list[tuple[int, dict[str, Any]]] = []

    class Recording(MCTSPlanner):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            recorded.append((len(args), dict(kwargs)))
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(reasoning_mod, "MCTSPlanner", Recording)
    _ok(server, "agent_plan", {"initial": {"door": False}, "goal_key": "lamp", "actions": DOOR_ACTIONS,
                               "method": "mcts", "use_memory_priors": False})
    assert recorded == [(1, {"max_rollout_depth": 15, "action_priors": None})]


@pytest.mark.parametrize(("count", "order"), [(3, [0, 2, 1]), (4, [0, 2, 3, 1])])
def test_context_memory_reorder_for_three_and_four(server: MCPServer, count: int, order: list[int]) -> None:
    for i in range(count):
        _ok(server, "agent_memory_index", {"text": f"deploy note {i} " + "deploy " * (i + 2), "task_id": f"t{i}"})
    raw = SemanticMemory(store=server.tools.store).search("deploy", top_k=5, expand_parents=True, max_bytes=EXPANDED_BUDGET)
    assert len(raw) == count
    payload = _ctx(server, {"goal": "deploy"})
    assert [m["item_id"] for m in payload["memories"]] == [raw[i].item_id for i in order]


def test_context_memories_are_budgeted_at_expanded_size(server: MCPServer) -> None:
    """Three ~2.5 KB insights: total well over the 3 KB default search budget, all returned in full."""
    texts = [f"deploy part {i} " + "filler " * 350 for i in range(3)]
    for i, text in enumerate(texts):
        _ok(server, "agent_memory_index", {"text": text, "task_id": f"b{i}"})
    payload = _ctx(server, {"goal": "deploy"})
    contents = [m["content"] for m in payload["memories"]]
    assert len(contents) == 3
    assert sum(len(c.encode("utf-8")) for c in contents) > 3072
    assert sorted(contents) == sorted(texts)


def test_context_top_k_caps_skill_matches_at_five(server: MCPServer) -> None:
    for i in range(6):
        skill = server.root_path / "skills" / f"deploy{i}" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(f"---\nname: deploy-{i}\ndescription: deploy target {i}\n---\nBody {i}.", encoding="utf-8")
    payload = _ctx(server, {"goal": "deploy target"})
    assert len(payload["matched_skills"]) == 5


def test_context_skill_match_uses_vector_branch_when_embedder_present(
    server: MCPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A vector-only match: the goal shares no keyword with the skill, only the embedding does."""
    _write_skill(server.root_path, STEP_BODY)
    monkeypatch.setattr(embedder, "embed", lambda texts, query=False: [[1.0, 0.0] for _ in texts])
    monkeypatch.setattr(embedder, "cosine", lambda a, b: 1.0, raising=False)
    clear_skill_cache()
    payload = _ctx(server, {"goal": "zqxv wlrk"})
    assert [m["name"] for m in payload["matched_skills"]] == ["deploy-app"]


def test_match_skills_default_is_summary_clamp_current_behaviour(server: MCPServer) -> None:
    # Current behaviour: _match_skills defaults to expanded=False, so instructions clamp to 200 chars.
    # Every handler call site passes expanded explicitly, so only a direct call reaches the default.
    _write_skill(server.root_path, STEP_BODY)
    matches = server.tools._match_skills("deploy the app", server.root_path)
    assert len(matches) == 1
    assert len(matches[0]["instructions"]) == 200
