"""Exact-output killers for cli.commands.reasoning and cli.commands.reflection (mutation round 6).

Every test drives the real CLI entry (``main``) in-process against a tmp
SQLite store (``AGENT_SYSTEM_DB_DIR``) and a tmp ``HOME``/cwd. Nothing in the
planner, critic or reflector is replaced. The only stub is ``sys.stdin`` for
the stdin branches of ``_read_input``, which is the input boundary under test.
"""

from __future__ import annotations

import argparse
import io
import json
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from agent_system.cli.main import main
from agent_system.memory.semantic import SemanticMemory
from agent_system.storage.sqlite_store import SQLiteStore


class FakeStdin(io.StringIO):
    """A stdin stand-in with a controllable ``isatty``."""

    def __init__(self, text: str = "", *, tty: bool = False) -> None:
        super().__init__(text)
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path / "db"))
    monkeypatch.setenv("AGENT_SYSTEM_NO_EMBED", "1")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("AGENT_SYSTEM_LLM_PATCH", raising=False)
    monkeypatch.delenv("AGENT_SYSTEM_CLAUDE", raising=False)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def run(capsys: pytest.CaptureFixture[str], argv: list[str]) -> tuple[int, str, str]:
    rc = main(argv)
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


def as_json(text: str) -> Any:
    return json.loads(text)


# ── plan: input handling ─────────────────────────────────────────────────

ACTS = [
    {"name": "step_a", "preconditions": {"x": 0}, "effects": {"x": 1}, "cost": 1.5},
    {"name": "step_b", "preconditions": {"x": 1}, "effects": {"x": 2}, "cost": 2.5},
]
ACTS_JSON = json.dumps(ACTS)


def test_plan_without_initial_and_tty_stdin_reports_missing_state(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "stdin", FakeStdin(tty=True))
    rc, out, err = run(capsys, ["plan", "--goal-key", "x", "--actions", ACTS_JSON, "--no-memory-priors"])
    assert rc == 1
    assert out == ""
    assert err == "Error: Missing initial state JSON (--initial or stdin).\n"


def test_plan_reads_initial_state_from_piped_stdin(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "stdin", FakeStdin('{"x": 0}'))
    rc, out, err = run(capsys, ["plan", "--goal-key", "x", "--goal-value", "1", "--actions", ACTS_JSON, "--no-memory-priors"])
    assert rc == 0
    assert err == ""
    assert as_json(out)["steps"][0]["action"] == "step_a"


def test_plan_missing_actions_file_exits_with_file_error(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["plan", "--initial", '{"x": 0}', "--actions", "nope.json", "--goal-key", "x"])
    assert exc.value.code == 1
    assert capsys.readouterr().err == "Error: File 'nope.json' not found.\n"


def test_plan_empty_actions_string_uses_plugin_fallback_and_fails(capsys: pytest.CaptureFixture[str]) -> None:
    # An empty --actions is falsy, so the plugin fallback runs; with no plugin
    # in the cwd the command must say so, not report a missing actions JSON.
    rc, out, err = run(
        capsys, ["plan", "--initial", '{"x": 0}', "--actions", "", "--goal-key", "x", "--no-memory-priors"]
    )
    assert rc == 1
    assert out == ""
    assert err == "Error: No action definitions found via --actions or project plugin.\n"


def test_plan_empty_actions_list_reports_no_actions(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, err = run(capsys, ["plan", "--initial", '{"x": 0}', "--actions", "[]", "--goal-key", "x", "--no-memory-priors"])
    assert rc == 1
    assert out == ""
    assert err == "Error: No action definitions found via --actions or project plugin.\n"


# ── plan: A* output contract ─────────────────────────────────────────────


def test_plan_astar_two_steps_exact_steps_and_score(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, err = run(
        capsys,
        ["plan", "--initial", '{"x": 0}', "--actions", ACTS_JSON, "--goal-key", "x", "--goal-value", "2", "--no-memory-priors"],
    )
    assert rc == 0
    assert err == ""
    data = as_json(out)
    assert data["plan_id"].startswith("astar_plan_")
    assert data["goal_id"] == "goal"
    # total cost 1.5 + 2.5 = 4.0 -> score 100 - 4.0
    assert data["score"] == 96.0
    assert "Total cost: 4.0" in data["rationale"]
    assert data["rationale"].startswith("Optimal A* path found in ")
    assert data["steps"] == [
        {"step": "step_1", "action": "step_a", "params": {"x": 1}},
        {"step": "step_2", "action": "step_b", "params": {"x": 2}},
    ]
    assert out == json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def test_plan_goal_value_is_json_decoded(capsys: pytest.CaptureFixture[str]) -> None:
    # goal-value "2" decodes to the int 2 and matches the int state value.
    rc, _, _ = run(
        capsys, ["plan", "--initial", '{"x": 0}', "--actions", ACTS_JSON, "--goal-key", "x", "--goal-value", "2", "--no-memory-priors"]
    )
    assert rc == 0


def test_plan_quoted_goal_value_is_a_string_and_does_not_match(capsys: pytest.CaptureFixture[str]) -> None:
    # goal-value '"2"' decodes to the str "2", which never equals the int 2.
    rc, out, err = run(
        capsys, ["plan", "--initial", '{"x": 0}', "--actions", ACTS_JSON, "--goal-key", "x", "--goal-value", '"2"', "--no-memory-priors"]
    )
    assert rc == 1
    assert out == ""
    assert err == "Planning failed: No valid path found to goal.\n"


def test_plan_plain_text_goal_value_is_kept_as_string(capsys: pytest.CaptureFixture[str]) -> None:
    acts = json.dumps([{"name": "ready", "effects": {"status": "ready"}}])
    rc, out, _ = run(
        capsys,
        ["plan", "--initial", '{"status": "idle"}', "--actions", acts, "--goal-key", "status", "--goal-value", "ready", "--no-memory-priors"],
    )
    assert rc == 0
    assert as_json(out)["steps"][0]["action"] == "ready"


def test_plan_without_goal_value_targets_boolean_true(capsys: pytest.CaptureFixture[str]) -> None:
    acts = json.dumps([{"name": "finish", "effects": {"done": True}}])
    rc, out, _ = run(
        capsys, ["plan", "--initial", '{"done": false}', "--actions", acts, "--goal-key", "done", "--no-memory-priors"]
    )
    assert rc == 0
    assert as_json(out)["steps"] == [{"step": "step_1", "action": "finish", "params": {"done": True}}]


def test_plan_unreachable_goal_reports_no_path(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, err = run(
        capsys, ["plan", "--initial", '{"x": 0}', "--actions", ACTS_JSON, "--goal-key", "x", "--goal-value", "9", "--no-memory-priors"]
    )
    assert rc == 1
    assert out == ""
    assert err == "Planning failed: No valid path found to goal.\n"


# ── plan: MCTS path ──────────────────────────────────────────────────────


def test_plan_mcts_reports_requested_simulations(capsys: pytest.CaptureFixture[str]) -> None:
    acts = json.dumps([{"name": "inc", "effects": {"x": 1}}])
    rc, out, err = run(
        capsys,
        [
            "plan",
            "--initial",
            '{"x": 0}',
            "--actions",
            acts,
            "--goal-key",
            "x",
            "--goal-value",
            "1",
            "--method",
            "mcts",
            "--simulations",
            "20",
            "--no-memory-priors",
        ],
    )
    assert rc == 0
    assert err == ""
    data = as_json(out)
    assert data["plan_id"].startswith("mcts_plan_")
    assert data["goal_id"] == "mcts_goal"
    assert data["rationale"].startswith("MCTS synthesized path in 20 simulations ")
    assert data["rationale"].endswith("Steps: 1")
    assert data["steps"] == [{"step": "mcts_step_1", "action": "inc", "params": {"x": 1}}]


def test_plan_mcts_default_simulations_is_fifty(capsys: pytest.CaptureFixture[str]) -> None:
    acts = json.dumps([{"name": "inc", "effects": {"x": 1}}])
    rc, out, _ = run(
        capsys,
        ["plan", "--initial", '{"x": 0}', "--actions", acts, "--goal-key", "x", "--goal-value", "1", "--method", "mcts", "--no-memory-priors"],
    )
    assert rc == 0
    assert as_json(out)["rationale"].startswith("MCTS synthesized path in 50 simulations ")


# ── plan: memory priors ──────────────────────────────────────────────────


def test_plan_recipe_prior_warns_and_raises_cost(capsys: pytest.CaptureFixture[str]) -> None:
    rc, _, _ = run(capsys, ["memory", "recipe-record", "--key", "step_a", "--recipe", "step_a is flaky on CI"])
    assert rc == 0
    capsys.readouterr()

    rc, out, err = run(
        capsys, ["plan", "--initial", '{"x": 0}', "--actions", ACTS_JSON, "--goal-key", "x", "--goal-value", "2"]
    )
    assert rc == 0
    assert err == "Memory warning for action 'step_a': step_a is flaky on CI\n"
    data = as_json(out)
    assert data["memory_warnings"] == [{"action": "step_a", "recipe": "step_a is flaky on CI"}]
    # step_a cost 1.5 x recipe multiplier 1.5 = 2.25, plus step_b 2.5 = 4.75
    assert data["score"] == 95.25
    assert data["rationale"].endswith("Total cost: 4.75")


def test_plan_no_memory_priors_ignores_recorded_recipe(capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, ["memory", "recipe-record", "--key", "step_a", "--recipe", "step_a is flaky on CI"])
    capsys.readouterr()

    rc, out, err = run(
        capsys,
        ["plan", "--initial", '{"x": 0}', "--actions", ACTS_JSON, "--goal-key", "x", "--goal-value", "2", "--no-memory-priors"],
    )
    assert rc == 0
    assert err == ""
    data = as_json(out)
    assert "memory_warnings" not in data
    assert data["score"] == 96.0


# ── critic ───────────────────────────────────────────────────────────────


def test_critic_manifest_by_filename_is_case_insensitive(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    (tmp_path / "Agent_Plugin.JSON").write_text('{"name": 1}', encoding="utf-8")
    rc, out, _ = run(capsys, ["critic", "--file", "Agent_Plugin.JSON"])
    assert rc == 1
    data = as_json(out)
    assert data["status"] == "REJECT"
    assert data["score"] == 40.0
    assert [d["code"] for d in data["diagnostics"]] == ["INVALID_NAME_IDENTIFIER", "MISSING_REQUIRED_FIELD"]


def test_critic_plain_json_file_uses_schema_critic(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    (tmp_path / "data.json").write_text('{"a": 1}', encoding="utf-8")
    rc, out, _ = run(capsys, ["critic", "--file", "data.json"])
    assert rc == 0
    assert out == (
        '{\n  "status": "PASS",\n  "score": 100.0,\n'
        '  "summary": "Aggregated evaluation across 1 critics: PASS (Score: 100.0/100)",\n'
        '  "diagnostics": [],\n  "suggestions": []\n}\n'
    )


def test_critic_invalid_json_file_is_rejected_with_zero_score(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    (tmp_path / "bad.json").write_text("not json", encoding="utf-8")
    rc, out, _ = run(capsys, ["critic", "--file", "bad.json"])
    assert rc == 1
    data = as_json(out)
    assert data["score"] == 0.0
    assert [d["code"] for d in data["diagnostics"]] == ["INVALID_JSON"]
    assert data["diagnostics"][0]["fix"] == "Format string as valid JSON syntax"


def test_critic_markdown_by_extension_uses_markdown_critic(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    (tmp_path / "README.MD").write_text("# Title\n\nbody text\n", encoding="utf-8")
    rc, out, _ = run(capsys, ["critic", "--file", "README.MD"])
    assert rc == 0
    assert as_json(out)["status"] == "PASS"


def test_critic_stdin_heading_is_markdown_not_python(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    # The body is not valid Python, so only the markdown critic can pass it.
    monkeypatch.setattr(sys, "stdin", FakeStdin("# Title\n\nbody text\n"))
    rc, out, _ = run(capsys, ["critic"])
    assert rc == 0
    assert as_json(out)["score"] == 100.0


def test_critic_markdown_extension_without_heading_uses_markdown(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    # Plain prose is not valid Python, so a pass here proves the markdown critic ran.
    (tmp_path / "notes.md").write_text("plain words here\n", encoding="utf-8")
    rc, out, _ = run(capsys, ["critic", "--file", "notes.md"])
    rc2, out2, _ = run(capsys, ["critic", "--file", "notes.md", "--language", "markdown"])
    assert rc == 0
    assert (rc, out) == (rc2, out2)


def test_critic_markdown_suffix_is_recognised_for_markdown_dot_extension(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    (tmp_path / "guide.markdown").write_text("plain words here\n", encoding="utf-8")
    rc, out, _ = run(capsys, ["critic", "--file", "guide.markdown"])
    rc2, out2, _ = run(capsys, ["critic", "--file", "guide.markdown", "--language", "markdown"])
    assert (rc, out) == (rc2, out2)
    assert rc == 0


def test_critic_manifest_by_plain_manifest_json_name(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    (tmp_path / "manifest.json").write_text('{"name": 1}', encoding="utf-8")
    rc, out, _ = run(capsys, ["critic", "--file", "manifest.json"])
    assert rc == 1
    assert [d["code"] for d in as_json(out)["diagnostics"]] == ["INVALID_NAME_IDENTIFIER", "MISSING_REQUIRED_FIELD"]


def test_critic_namespace_without_language_still_autodetects(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    from agent_system.cli.commands.reflection import cmd_critic

    (tmp_path / "notes.md").write_text("plain words here\n", encoding="utf-8")
    rc_direct = cmd_critic(argparse.Namespace(file="notes.md", strict=False))
    direct = capsys.readouterr().out
    rc_cli, cli_out, _ = run(capsys, ["critic", "--file", "notes.md"])
    assert rc_direct == rc_cli == 0
    assert direct == cli_out


def test_critic_stdin_json_object_with_rules_path_is_manifest(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "stdin", FakeStdin('{"rules_path": 1}'))
    rc, out, _ = run(capsys, ["critic"])
    assert rc == 1
    data = as_json(out)
    assert data["score"] == 20.0
    assert [d["code"] for d in data["diagnostics"]] == [
        "MISSING_REQUIRED_FIELD",
        "MISSING_REQUIRED_FIELD",
        "INVALID_RULES_EXTENSION",
    ]


def test_critic_stdin_json_object_without_manifest_keys_is_plain_json(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Starts with "{" but has neither rules_path nor entrypoint: plain JSON, not manifest.
    monkeypatch.setattr(sys, "stdin", FakeStdin('{"a": 1}'))
    rc, out, _ = run(capsys, ["critic"])
    assert rc == 0
    assert as_json(out)["score"] == 100.0


def test_critic_stdin_json_array_is_plain_json(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdin", FakeStdin("[1]"))
    rc, out, _ = run(capsys, ["critic"])
    assert rc == 0
    assert as_json(out)["status"] == "PASS"


def test_critic_explicit_language_overrides_detection(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    (tmp_path / "code.py").write_text("def f(a):\n    return a\n", encoding="utf-8")
    rc, out, _ = run(capsys, ["critic", "--file", "code.py", "--language", "json"])
    assert rc == 1
    assert [d["code"] for d in as_json(out)["diagnostics"]] == ["INVALID_JSON"]


def test_critic_python_strict_flags_missing_return_annotation(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    (tmp_path / "code.py").write_text("def f(a):\n    return a\n", encoding="utf-8")
    rc, out, _ = run(capsys, ["critic", "--file", "code.py", "--strict"])
    assert rc == 0
    data = as_json(out)
    assert data["score"] == 90.0
    assert [d["code"] for d in data["diagnostics"]] == ["MISSING_RETURN_TYPE"]
    assert data["diagnostics"][0]["line"] == 1


def test_critic_python_non_strict_accepts_unannotated_function(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    (tmp_path / "code.py").write_text("def f(a):\n    return a\n", encoding="utf-8")
    rc, out, _ = run(capsys, ["critic", "--file", "code.py"])
    assert rc == 0
    data = as_json(out)
    assert data["score"] == 100.0
    assert data["diagnostics"] == []


def test_critic_unknown_extension_defaults_to_python(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    (tmp_path / "snippet.txt").write_text("def f(a):\n    return a\n", encoding="utf-8")
    rc, out, _ = run(capsys, ["critic", "--file", "snippet.txt", "--strict"])
    assert rc == 0
    assert [d["code"] for d in as_json(out)["diagnostics"]] == ["MISSING_RETURN_TYPE"]


def test_critic_empty_stdin_reports_no_content(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdin", FakeStdin(""))
    rc, out, err = run(capsys, ["critic"])
    assert rc == 1
    assert out == ""
    assert err == "Error: No artifact content provided to evaluate.\n"


# ── reflect ──────────────────────────────────────────────────────────────


def test_reflect_failing_artifact_reports_iteration_limit(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    (tmp_path / "bad.py").write_text("def f(:\n", encoding="utf-8")
    rc, out, err = run(capsys, ["reflect", "--file", "bad.py", "--max-iterations", "1"])
    assert rc == 1
    assert err == ""
    assert as_json(out) == {
        "success": False,
        "iterations": 1,
        "patched": False,
        "message": "Max iteration limit (1) reached without achieving pass score.",
        "final_artifact": "def f(:\n",
        "llm_patched": False,
        "requires_review": False,
    }


def test_reflect_passing_artifact_json_report(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    (tmp_path / "ok.py").write_text("def f(a):\n    return a\n", encoding="utf-8")
    rc, out, err = run(capsys, ["reflect", "--file", "ok.py", "--strict"])
    assert rc == 0
    assert err == ""
    assert as_json(out) == {
        "success": True,
        "iterations": 1,
        "patched": False,
        "message": "Achieved passing compliance score (90.0/100) on iteration 1.",
        "final_artifact": "def f(a):\n    return a\n",
        "llm_patched": False,
        "requires_review": False,
    }


def test_reflect_output_code_prints_raw_artifact_only(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    (tmp_path / "ok.py").write_text("def f(a):\n    return a\n", encoding="utf-8")
    rc, out, err = run(capsys, ["reflect", "--file", "ok.py", "--strict", "--output-code"])
    assert rc == 0
    assert out == "def f(a):\n    return a\n\n"
    assert err == ""


def test_reflect_output_code_on_failure_exits_one(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    (tmp_path / "bad.py").write_text("def f(:\n", encoding="utf-8")
    rc, out, _ = run(capsys, ["reflect", "--file", "bad.py", "--max-iterations", "1", "--output-code"])
    assert rc == 1
    assert out == "def f(:\n\n"


def test_reflect_empty_stdin_reports_no_artifact(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdin", FakeStdin(""))
    rc, out, err = run(capsys, ["reflect"])
    assert rc == 1
    assert out == ""
    assert err == "Error: No artifact provided to reflect and patch.\n"


# ── reflect: LLM-patched path (fake claude binary, never the real CLI) ──

FOUR_MUTABLE_DEFAULTS = "def f(a=[], b={}, c=[], d={}) -> int:\n    return a\n"
FIXED_CANDIDATE = "def f(a=None, b=None, c=None, d=None) -> int:\n    return a\n"


def _fake_claude(tmp_path: Path, reply: str) -> Path:
    """Absolute, executable stand-in for ``claude -p``: reads the prompt, prints a JSON result."""
    payload = json.dumps({"result": reply, "is_error": False})
    script = tmp_path / "fake-claude"
    script.write_text(
        f"#!{sys.executable}\nimport sys\nsys.stdin.read()\nsys.stdout.write({payload!r})\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


def test_reflect_llm_patch_reports_review_and_persists_recipe_and_insight(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_SYSTEM_LLM_PATCH", "1")
    monkeypatch.setenv("AGENT_SYSTEM_CLAUDE", str(_fake_claude(tmp_path, FIXED_CANDIDATE)))
    (tmp_path / "c.py").write_text(FOUR_MUTABLE_DEFAULTS, encoding="utf-8")

    rc, out, err = run(
        capsys, ["reflect", "--file", "c.py", "--task-id", "T1", "--issue-key", "K1"]
    )
    assert rc == 0
    assert err == "LLM-patched output: review before use\n"
    assert as_json(out) == {
        "success": True,
        "iterations": 2,
        "patched": True,
        "message": "Achieved passing compliance score (100.0/100) on iteration 2.",
        "final_artifact": FIXED_CANDIDATE.rstrip("\n"),
        "llm_patched": True,
        "requires_review": True,
    }

    rc, out, _ = run(capsys, ["memory", "recipe-get", "--key", "K1"])
    assert rc == 0
    recipe = as_json(out)
    assert recipe["issue_key"] == "K1"
    assert recipe["tags"] == ["auto_reflect", "K1"]
    assert recipe["recipe"] == (
        "Auto-reflection recovery: MUTABLE_DEFAULT_ARG (line 1); MUTABLE_DEFAULT_ARG (line 1); "
        "MUTABLE_DEFAULT_ARG (line 1) -> patched: MUTABLE_DEFAULT_ARG; outcome=PASS"
    )

    insights = SemanticMemory(store=SQLiteStore()).search("outcome", category="reflections")
    assert len(insights) == 1
    assert insights[0].metadata["task_id"] == "T1"
    assert insights[0].metadata["source_task_id"] == "T1"
    assert insights[0].metadata["source_issue_key"] == "K1"
    assert insights[0].content.startswith("outcome=PASS; Achieved passing compliance score (100.0/100) on iteration 2.")


def test_reflect_without_llm_switch_never_calls_the_binary(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "called"
    script = tmp_path / "fake-claude"
    script.write_text(
        f"#!{sys.executable}\nimport pathlib\npathlib.Path({str(marker)!r}).write_text('x')\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("AGENT_SYSTEM_CLAUDE", str(script))
    (tmp_path / "c.py").write_text(FOUR_MUTABLE_DEFAULTS, encoding="utf-8")

    rc, out, err = run(capsys, ["reflect", "--file", "c.py"])
    assert rc == 1
    assert err == ""
    assert not marker.exists()
    assert as_json(out) == {
        "success": False,
        "iterations": 2,
        "patched": True,
        "message": "Unresolvable diagnostics: deterministic patcher cannot fix remaining violations.",
        "final_artifact": FOUR_MUTABLE_DEFAULTS.rstrip("\n"),
        "llm_patched": False,
        "requires_review": False,
    }


def test_reflect_json_keeps_non_ascii_text_unescaped(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    (tmp_path / "c.py").write_text("def f(a=[], b={}, c=[], d={}) -> int:\n    return 'Thư'\n", encoding="utf-8")
    rc, out, _ = run(capsys, ["reflect", "--file", "c.py", "--max-iterations", "1"])
    assert rc == 1
    assert as_json(out)["final_artifact"] == "def f(a=[], b={}, c=[], d={}) -> int:\n    return 'Thư'\n"
    assert "Thư" in out
    assert "\\u01b0" not in out


def test_critic_non_ascii_identifier_is_not_escaped(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    (tmp_path / "t.py").write_text("def tên(a):\n    return a\n", encoding="utf-8")
    rc, out, _ = run(capsys, ["critic", "--file", "t.py", "--strict"])
    assert rc == 0
    assert "Function 'tên' lacks return type annotation." in out
    assert "\\u00" not in out


def test_critic_diagnostic_object_is_exact(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    (tmp_path / "code.py").write_text("def f(a):\n    return a\n", encoding="utf-8")
    rc, out, _ = run(capsys, ["critic", "--file", "code.py", "--strict"])
    assert rc == 0
    assert as_json(out) == {
        "status": "PASS",
        "score": 90.0,
        "summary": "Aggregated evaluation across 1 critics: PASS (Score: 90.0/100)",
        "diagnostics": [
            {
                "code": "MISSING_RETURN_TYPE",
                "message": "Function 'f' lacks return type annotation.",
                "severity": "WARNING",
                "line": 1,
                "fix": "Add return type annotation to def f(...) -> ...",
            }
        ],
        "suggestions": [
            "[MISSING_RETURN_TYPE] Function 'f' lacks return type annotation. -> Suggested fix: Add return type annotation to def f(...) -> ..."
        ],
    }


# ── plan: more input, storage and default-field paths ─────────────────────


def test_plan_plugin_manifest_parse_failure_is_reported_then_no_actions(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    (tmp_path / "agent_plugin.json").write_text("not json", encoding="utf-8")
    rc, out, err = run(capsys, ["plan", "--initial", '{"x": 0}', "--goal-key", "x", "--no-memory-priors"])
    assert rc == 1
    assert out == ""
    manifest = tmp_path.resolve() / "agent_plugin.json"
    assert err == (
        f"Warning: Failed to parse plugin manifest '{manifest}': Expecting value: line 1 column 1 (char 0)\n"
        "Error: No action definitions found via --actions or project plugin.\n"
    )


def test_plan_actions_from_empty_stdin_reports_missing_actions(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "stdin", FakeStdin(tty=True))
    rc, out, err = run(capsys, ["plan", "--initial", '{"x": 0}', "--actions", "-", "--goal-key", "x", "--no-memory-priors"])
    assert rc == 1
    assert out == ""
    assert err == "Error: Missing actions JSON (--actions).\n"


def test_plan_survives_unusable_store_without_priors(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = tmp_path / "db-is-a-file"
    broken.write_text("not a directory", encoding="utf-8")
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(broken))
    rc, out, err = run(
        capsys, ["plan", "--initial", '{"x": 0}', "--actions", ACTS_JSON, "--goal-key", "x", "--goal-value", "2"]
    )
    assert rc == 0
    assert err == ""
    data = as_json(out)
    assert "memory_warnings" not in data
    assert data["score"] == 96.0
    assert [s["action"] for s in data["steps"]] == ["step_a", "step_b"]


def test_plan_action_without_effects_is_a_no_op_step(capsys: pytest.CaptureFixture[str]) -> None:
    acts = json.dumps([{"name": "noop", "cost": 0.5}, {"name": "set", "effects": {"done": True}}])
    rc, out, err = run(
        capsys,
        ["plan", "--initial", '{"done": false}', "--actions", acts, "--goal-key", "done", "--goal-value", "true", "--no-memory-priors"],
    )
    assert rc == 0
    assert err == ""
    data = as_json(out)
    assert data["steps"] == [{"step": "step_1", "action": "set", "params": {"done": True}}]
    assert data["score"] == 99.0
    assert data["rationale"].endswith("Total cost: 1.0")


def test_plan_action_without_cost_defaults_to_one(capsys: pytest.CaptureFixture[str]) -> None:
    acts = json.dumps([{"name": "a1", "effects": {"y": 1}}, {"name": "a2", "effects": {"z": 1}, "preconditions": {"y": 1}}])
    rc, out, _ = run(
        capsys, ["plan", "--initial", '{"y": 0}', "--actions", acts, "--goal-key", "z", "--goal-value", "1", "--no-memory-priors"]
    )
    assert rc == 0
    data = as_json(out)
    assert data["score"] == 98.0
    assert data["rationale"].endswith("Total cost: 2.0")
    assert [s["action"] for s in data["steps"]] == ["a1", "a2"]


# ── critic: detection branches and raw JSON text (round 6 survivors) ─────


def test_critic_py_suffix_keeps_python_even_when_content_looks_like_manifest(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    (tmp_path / "m.py").write_text('{"rules_path": 1}', encoding="utf-8")
    rc, out, _ = run(capsys, ["critic", "--file", "m.py"])
    assert rc == 0
    assert as_json(out)["diagnostics"] == []


def test_critic_braced_or_bracketed_invalid_text_is_json_not_python(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    for text in ('{"a": 1', "[1,"):
        monkeypatch.setattr(sys, "stdin", FakeStdin(text))
        rc, out, _ = run(capsys, ["critic"])
        assert rc == 1
        assert [d["code"] for d in as_json(out)["diagnostics"]] == ["INVALID_JSON"]


def test_critic_entrypoint_object_is_manifest(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdin", FakeStdin('{"entrypoint": "x"}'))
    rc, out, _ = run(capsys, ["critic"])
    assert rc == 1
    assert [d["code"] for d in as_json(out)["diagnostics"]][0] == "MISSING_REQUIRED_FIELD"


def test_critic_heading_with_unclosed_fence_is_rejected_by_markdown_critic(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # A "# " heading routes to the markdown critic, which rejects the open fence.
    monkeypatch.setattr(sys, "stdin", FakeStdin("# Title\n\n```python\nprint('x')\n"))
    rc, out, _ = run(capsys, ["critic"])
    assert rc == 1
    assert [d["code"] for d in as_json(out)["diagnostics"]] == ["UNCLOSED_CODE_FENCE"]


def test_critic_language_text_skips_python_checks(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    # "text" is not python: the python critic is registered but skips AST checks for it.
    (tmp_path / "broken.txt").write_text("def f(:\n", encoding="utf-8")
    rc, out, _ = run(capsys, ["critic", "--file", "broken.txt", "--language", "text"])
    assert rc == 0
    assert as_json(out)["status"] == "PASS"


# ── reflect and metrics: raw JSON text, not just parsed values ────────────


def test_reflect_failure_json_raw_text_is_exact(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    (tmp_path / "bad.py").write_text("def f(:\n", encoding="utf-8")
    rc, out, _ = run(capsys, ["reflect", "--file", "bad.py", "--max-iterations", "1"])
    assert rc == 1
    assert out == (
        "{\n"
        '  "success": false,\n'
        '  "iterations": 1,\n'
        '  "patched": false,\n'
        '  "message": "Max iteration limit (1) reached without achieving pass score.",\n'
        '  "final_artifact": "def f(:\\n",\n'
        '  "llm_patched": false,\n'
        '  "requires_review": false\n'
        "}\n"
    )


def test_plan_json_raw_text_keeps_unicode_and_two_space_indent(capsys: pytest.CaptureFixture[str]) -> None:
    acts = json.dumps([{"name": "bước", "effects": {"x": 1}}])
    rc, out, _ = run(capsys, ["plan", "--initial", '{"x": 0}', "--actions", acts, "--goal-key", "x", "--goal-value", "1", "--no-memory-priors"])
    assert rc == 0
    lines = out.splitlines()
    assert lines[2] == '  "goal_id": "goal",'
    assert '"action": "bước"' in out
    assert "\\u01b0" not in out


@pytest.mark.xfail(
    strict=True,
    reason=(
        "BUG (round 6, not fixed): reflector max-iteration path sets patched_any=True after every "
        "iteration, so patched is True even when the returned artifact equals the input. The rollback "
        "path already uses the net-effect rule (best_artifact != initial_artifact)."
    ),
)
def test_reflector_max_iteration_noop_patcher_reports_not_patched() -> None:
    from agent_system.reflection.adapters.python_ast import PythonAstCritic
    from agent_system.reflection.critic import CriticEngine
    from agent_system.reflection.reflector import SelfReflector

    unfixable = "def f(a) -> int:\n    return (a\n"
    reflector = SelfReflector(
        CriticEngine([PythonAstCritic()]),
        custom_patcher=lambda artifact, _diags: artifact,
        max_iterations=2,
    )
    res = reflector.reflect_and_patch(unfixable, context={"language": "python"})
    assert res.success is False
    assert res.final_artifact == unfixable
    assert res.patched is False
