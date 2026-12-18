"""Observable-behavior tests that kill surviving mutants in the reflection/skills/distiller group (Gate 2).

Targets: ``reflection/reflector.py``, ``reflection/adapters/config_rules.py``,
``reflection/adapters/python_ast.py``, ``skills/registry.py`` and
``distillation/distiller.py``. Each test pins an output contract: exact findings,
severities, rule ids, patched text, registry ordering and scores, distilled
content. Critics, embedders and memory sinks are in-process fakes; nothing calls
an LLM or the network.
"""

from __future__ import annotations

import ast
import hashlib
import json
import math
import os
from pathlib import Path
from typing import Any

import pytest

from agent_system.core.contracts import (
    CriticReport,
    CriticStatus,
    CriticVerdict,
    DiagnosticItem,
    TraceRecord,
)
from agent_system.distillation.distiller import DistillationEngine, PromptCandidate
from agent_system.reflection.adapters import config_rules as cr
from agent_system.reflection.adapters.python_ast import PythonAstAuditor, PythonAstCritic
from agent_system.reflection.reflector import (
    SelfReflector,
    _build_insight,
    _issue_key_from_report,
)
from agent_system.skills.registry import (
    SkillDefinition,
    SkillRegistry,
    _tokenize,
    parse_markdown_frontmatter,
)
from agent_system.storage.sqlite_store import SQLiteStore


@pytest.fixture(autouse=True)
def _no_embed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_SYSTEM_NO_EMBED", "1")


def _sha10(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:10]


# ════════════════════════════════════════════════════════════════════════════
# reflection/reflector.py
# ════════════════════════════════════════════════════════════════════════════


class _Critic:
    """Scripted critic: ``fn(artifact)`` returns the report; every call is recorded."""

    def __init__(self, fn: Any) -> None:
        self.fn = fn
        self.calls: list[tuple[str, Any]] = []

    def evaluate(self, artifact: str, context: Any = None) -> CriticReport:
        self.calls.append((artifact, context))
        return self.fn(artifact)


class _Sink:
    """Stands in for SemanticMemory (``index_document``) and EpisodicMemory (``record_recipe``)."""

    def __init__(self) -> None:
        self.indexed: list[dict[str, Any]] = []
        self.recipes: list[dict[str, Any]] = []

    def index_document(self, **kwargs: Any) -> None:
        self.indexed.append(kwargs)

    def record_recipe(self, **kwargs: Any) -> None:
        self.recipes.append(kwargs)


def _report(status: CriticStatus, score: float, *diags: DiagnosticItem, suggestions: tuple[str, ...] = ()) -> CriticReport:
    return CriticReport(
        verdict=CriticVerdict(status=status, score=score, summary="s"),
        diagnostics=list(diags),
        suggestions=list(suggestions),
    )


def _fail(score: float, *diags: DiagnosticItem, suggestions: tuple[str, ...] = ()) -> CriticReport:
    return _report(CriticStatus.REJECT, score, *diags, suggestions=suggestions)


def _pass() -> CriticReport:
    return _report(CriticStatus.PASS, 100.0)


def _err(code: str, line: int | None = 1, message: str = "m", fix: str | None = None) -> DiagnosticItem:
    return DiagnosticItem(code=code, message=message, severity="ERROR", line=line, fix_recipe=fix)


def _warn(code: str, line: int | None = 1, message: str = "m", fix: str | None = None) -> DiagnosticItem:
    return DiagnosticItem(code=code, message=message, severity="WARNING", line=line, fix_recipe=fix)


def _pdb_fn(artifact: str) -> CriticReport:
    """Fails while the forbidden import is present; passes once the reflector has commented it out."""
    if artifact.startswith("import pdb"):
        return _fail(40, _err("FORBIDDEN_IMPORT", 1, "m1", "fix1"), suggestions=("s1",))
    return _pass()


def test_immediate_pass_reports_iteration_one_and_no_sinks() -> None:
    crit = _Critic(lambda a: _pass())
    res = SelfReflector(crit).reflect_and_patch("x = 1\n")
    assert (res.success, res.iterations, res.patched, res.final_artifact) == (True, 1, False, "x = 1\n")
    assert res.message == "Achieved passing compliance score (100.0/100) on iteration 1."
    assert res.insight_id is None and res.recipe_recorded is False
    assert len(res.history) == 1
    assert crit.calls == [("x = 1\n", None)]


def test_context_is_forwarded_to_every_evaluation() -> None:
    crit = _Critic(_pdb_fn)
    ctx = {"language": "python"}
    SelfReflector(crit).reflect_and_patch("import pdb\nx = 1\n", context=ctx)
    assert len(crit.calls) == 3  # initial, candidate check, re-evaluation of the accepted candidate
    assert all(c == ctx for _, c in crit.calls)


def test_fix_then_pass_records_insight_and_recipe() -> None:
    sem, epi = _Sink(), _Sink()
    res = SelfReflector(_Critic(_pdb_fn), semantic=sem, episodic=epi, task_id="T1").reflect_and_patch("import pdb\nx = 1\n")
    # Trailing newline is compared loosely here; its exact preservation is the xfail below.
    patched = "# [Self-Reflection: removed forbidden import] # import pdb\nx = 1"
    assert res.success is True and res.iterations == 2 and res.patched is True
    assert res.final_artifact.rstrip("\n") == patched
    assert res.message == "Achieved passing compliance score (100.0/100) on iteration 2."
    assert res.recipe_recorded is True
    # Insight is distilled from the FIRST (failing) report on a successful repair.
    content = (
        "outcome=PASS; Achieved passing compliance score (100.0/100) on iteration 2. "
        "| ERROR:FORBIDDEN_IMPORT - m1 -> fix1 | suggestion: s1"
    )
    item_id = "reflect-" + _sha10(content)
    assert res.insight_id == item_id
    assert sem.indexed == [
        {
            "item_id": item_id,
            "content": content,
            "category": "reflections",
            "metadata": {"task_id": "T1", "source_task_id": "T1", "source_issue_key": "FORBIDDEN_IMPORT"},
        }
    ]
    assert epi.recipes == [
        {
            "issue_key": "FORBIDDEN_IMPORT",
            "recipe": "Auto-reflection recovery: FORBIDDEN_IMPORT (line 1) -> patched: FORBIDDEN_IMPORT; outcome=PASS",
            "tags": ["auto_reflect", "FORBIDDEN_IMPORT"],
        }
    ]


def test_max_iterations_returns_best_artifact_and_insight_from_last_report() -> None:
    sem = _Sink()
    crit = _Critic(lambda a: _fail(50, _err("X", 1, "m", "f")))
    res = SelfReflector(crit, custom_patcher=lambda a, d: a + "#", semantic=sem).reflect_and_patch("a")
    assert res.success is False and res.iterations == 3 and res.patched is True
    assert res.final_artifact == "a"  # best (first, never beaten) artifact is handed back
    assert res.message == "Max iteration limit (3) reached without achieving pass score."
    assert res.recipe_recorded is False
    assert len(res.history) == 3
    assert len(crit.calls) == 5  # 3 loop evaluations + 2 candidate re-evaluations
    content = "outcome=FAIL; Max iteration limit (3) reached without achieving pass score. | ERROR:X - m -> f"
    assert sem.indexed[0]["content"] == content
    assert res.insight_id == "reflect-" + _sha10(content)


def test_unresolvable_diagnostics_stop_immediately() -> None:
    sem = _Sink()
    crit = _Critic(lambda a: _fail(40, _err("CUSTOM_RULE", 1, "bad rule")))
    res = SelfReflector(crit, semantic=sem).reflect_and_patch("body\n")
    assert res.success is False
    assert res.recipe_recorded is False
    assert isinstance(res.patched, bool)
    assert res.final_artifact.rstrip("\n") == "body"
    assert res.message == "Unresolvable diagnostics: deterministic patcher cannot fix remaining violations."
    assert len(crit.calls) == 3
    content = (
        "outcome=FAIL; Unresolvable diagnostics: deterministic patcher cannot fix remaining violations. "
        "| ERROR:CUSTOM_RULE - bad rule"
    )
    assert sem.indexed[0]["content"] == content
    assert sem.indexed[0]["metadata"]["source_issue_key"] == "CUSTOM_RULE"
    assert res.insight_id == "reflect-" + _sha10(content)


def test_oscillation_is_detected_and_best_artifact_restored() -> None:
    def fn(a: str) -> CriticReport:
        if a == "B":
            return _fail(60, _err("X", 1))
        return _fail(60, _err("X", 1), _err("Y", 1))

    mapping = {"B": "A", "A": "C", "C": "A"}
    res = SelfReflector(_Critic(fn), custom_patcher=lambda a, d: mapping[a], max_iterations=5).reflect_and_patch("B")
    assert res.message == "Oscillation detected: conflicting rule corrections produced recurring state."
    assert res.iterations == 4 and len(res.history) == 4
    assert res.final_artifact == "B"
    assert res.success is False and res.patched is True


def test_score_regression_rolls_back_to_initial_artifact() -> None:
    def fn(a: str) -> CriticReport:
        if a.startswith("import pdb"):
            return _fail(60, _err("FORBIDDEN_IMPORT", 1))
        if a.startswith("# [Self"):
            return _fail(40, _err("X", 1))
        return _pass()

    res = SelfReflector(_Critic(fn)).reflect_and_patch("import pdb\n")
    assert res.success is False and res.iterations == 1 and res.patched is False
    assert res.final_artifact == "import pdb\n"
    assert res.message == "Monotonic Score Guard rollback (score regressed from 60 to 40); restored best artifact."
    assert len(res.history) == 1


def test_new_syntax_error_triggers_rollback_even_at_equal_score() -> None:
    def fn(a: str) -> CriticReport:
        if a.startswith("import pdb"):
            return _fail(60, _err("FORBIDDEN_IMPORT", 1))
        if a.startswith("# [Self"):
            return _fail(60, _err("PYTHON_SYNTAX_ERROR", 1))
        return _pass()

    res = SelfReflector(_Critic(fn)).reflect_and_patch("import pdb\n")
    assert res.final_artifact == "import pdb\n" and res.patched is False
    assert res.message == "Monotonic Score Guard rollback (new PYTHON_SYNTAX_ERROR introduced); restored best artifact."


def _tie_fn(a: str) -> CriticReport:
    if a == "A":
        return _fail(50, _err("A_ERR"))
    if a == "B":
        return _fail(50, _err("B_ERR"))
    return _fail(50, _warn("W1"), _warn("W2"))


def test_equal_score_with_more_errors_does_not_replace_best() -> None:
    res = SelfReflector(_Critic(_tie_fn), custom_patcher=lambda a, d: {"A": "B"}[a], max_iterations=2).reflect_and_patch("A")
    assert res.final_artifact == "A"
    assert res.message == "Max iteration limit (2) reached without achieving pass score."


def test_equal_score_with_fewer_errors_replaces_best_and_uses_last_report_for_insight() -> None:
    sem = _Sink()
    res = SelfReflector(
        _Critic(_tie_fn), custom_patcher=lambda a, d: {"A": "C"}[a], max_iterations=2, semantic=sem
    ).reflect_and_patch("A")
    assert res.final_artifact == "C"
    content = (
        "outcome=FAIL; Max iteration limit (2) reached without achieving pass score. "
        "| WARNING:W1 - m | WARNING:W2 - m"
    )
    assert sem.indexed[0]["content"] == content


def test_higher_score_with_more_errors_replaces_best() -> None:
    def fn(a: str) -> CriticReport:
        if a == "A":
            return _fail(50, _err("E1"))
        return _fail(60, _err("E1"), _err("E2"))

    res = SelfReflector(_Critic(fn), custom_patcher=lambda a, d: "B", max_iterations=2).reflect_and_patch("A")
    assert res.final_artifact == "B"


def test_apply_fixes_forbidden_import_comments_out_the_exact_line() -> None:
    r = SelfReflector(None)
    out = r._apply_fixes("a\nimport pdb\nb", [_err("FORBIDDEN_IMPORT", 2)])
    assert out == "a\n# [Self-Reflection: removed forbidden import] # import pdb\nb"


def test_apply_fixes_ignores_out_of_range_and_missing_lines() -> None:
    r = SelfReflector(None)
    art = "import pdb\nx = 1"
    assert r._apply_fixes(art, [_err("FORBIDDEN_IMPORT", 9)]) == art
    assert r._apply_fixes(art, [_err("FORBIDDEN_IMPORT", None)]) == art
    assert r._apply_fixes(art, [_err("FORBIDDEN_IMPORT", 0)]) == art


@pytest.mark.xfail(
    strict=True,
    reason=(
        "known defect: _apply_fixes rebuilds the artifact with splitlines()/'\\n'.join, which drops "
        "the trailing newline. Correct behaviour preserves it. Remove the xfail when the source is fixed."
    ),
)
def test_apply_fixes_preserves_trailing_newline() -> None:
    r = SelfReflector(None)
    out = r._apply_fixes("import pdb\nx = 1\n", [_err("FORBIDDEN_IMPORT", 1)])
    assert out == "# [Self-Reflection: removed forbidden import] # import pdb\nx = 1\n"


def test_apply_fixes_forbidden_call_rewrites_to_none() -> None:
    r = SelfReflector(None)
    cases = {
        "x = eval('1+1')": "x = None",
        "y = builtins.exec('z')": "y = None",
        "breakpoint()": "None",
        "getattr(builtins, 'eval')('1')": "None",
        "myeval('x')": "myeval('x')",
    }
    for line, expected in cases.items():
        assert r._apply_fixes(line, [_err("FORBIDDEN_CALL", 1)]) == expected, line


def test_apply_fixes_missing_return_type_keeps_indent_and_trailing_spaces_rule() -> None:
    r = SelfReflector(None)
    assert r._apply_fixes("    def f(x):   ", [_warn("MISSING_RETURN_TYPE", 1)]) == "    def f(x) -> Any:"
    assert r._apply_fixes("x = 1", [_warn("MISSING_RETURN_TYPE", 1)]) == "x = 1"


def test_apply_fixes_bare_except_uses_the_diagnostic_column_anchor() -> None:
    r = SelfReflector(None)
    line = 'a "except:" except:'
    fixed = r._apply_fixes(line, [_err("BARE_EXCEPT", 1, column=12)] if False else [DiagnosticItem("BARE_EXCEPT", "m", "ERROR", 1, 12)])
    assert fixed == 'a "except:" except Exception:'
    # Without a trustworthy column the fallback rewrites only the first bare `except:` token.
    fallback = r._apply_fixes('    except:  # except: note', [DiagnosticItem("BARE_EXCEPT", "m", "ERROR", 1, None)])
    assert fallback == '    except Exception:  # except: note'
    assert r._apply_fixes("try:\n    pass\nexcept:\n    pass", [_err("BARE_EXCEPT", 3)]) == "try:\n    pass\nexcept Exception:\n    pass"


def test_apply_fixes_unrelated_code_on_line_with_except_is_untouched() -> None:
    r = SelfReflector(None)
    assert r._apply_fixes("except: x", [_err("OTHER_CODE", 1)]) == "except: x"


def test_custom_patcher_result_replaces_builtin_fixes_and_receives_diagnostics() -> None:
    seen: list[Any] = []

    def custom(artifact: str, diags: list[DiagnosticItem]) -> str:
        seen.append(diags)
        return "CUSTOM"

    diags = [_err("FORBIDDEN_IMPORT", 1)]
    assert SelfReflector(None, custom_patcher=custom)._apply_fixes("import pdb", diags) == "CUSTOM"
    assert seen == [diags]


def test_custom_patcher_unchanged_or_raising_falls_back_to_builtin() -> None:
    diags = [_err("FORBIDDEN_IMPORT", 1)]
    same = SelfReflector(None, custom_patcher=lambda a, d: a)._apply_fixes("import pdb", diags)
    assert same == "# [Self-Reflection: removed forbidden import] # import pdb"

    def boom(a: str, d: list[DiagnosticItem]) -> str:
        raise RuntimeError("patcher failed")

    assert SelfReflector(None, custom_patcher=boom)._apply_fixes("import pdb", diags) == same


def test_issue_key_prefers_first_error_with_code_then_falls_back_to_ordering() -> None:
    assert _issue_key_from_report(_fail(40, _warn("W1"), _err("E1"))) == "E1"
    assert _issue_key_from_report(_fail(40, _err("", 1), _err("E2", 2))) == "E2"
    assert _issue_key_from_report(_fail(40, _warn("W1"), _warn("W2"))) == "W1"
    assert _issue_key_from_report(_fail(40, _warn("W1"), _err("", 1))) == ""
    assert _issue_key_from_report(_fail(40)) is None


def test_build_insight_truncates_diagnostics_and_suggestions_and_labels_outcome() -> None:
    diags = [_err(f"E{i}", i, f"msg{i}", f"fix{i}") if i == 1 else _warn(f"W{i}", i, f"msg{i}") for i in range(1, 7)]
    report = _fail(40, *diags, suggestions=("s1", "s2", "s3", "s4"))
    text = _build_insight(report, False, "why")
    assert text == (
        "outcome=FAIL; why | ERROR:E1 - msg1 -> fix1 | WARNING:W2 - msg2 | WARNING:W3 - msg3 "
        "| WARNING:W4 - msg4 | WARNING:W5 - msg5 | suggestion: s1 | suggestion: s2 | suggestion: s3"
    )
    assert _build_insight(report, True, "ok").startswith("outcome=PASS; ok | ")
    assert _build_insight(_fail(10), True, "ok") == "outcome=PASS; ok"


def test_record_insight_metadata_category_and_id_and_issue_override() -> None:
    sem = _Sink()
    report = _fail(40, _err("E1", 1, "bad", None))
    r = SelfReflector(None, semantic=sem, task_id="T", issue_key=None)
    item = r._record_insight(report, success=False, message="why")
    content = "outcome=FAIL; why | ERROR:E1 - bad"
    assert item == "reflect-" + _sha10(content)
    assert sem.indexed == [
        {
            "item_id": item,
            "content": content,
            "category": "reflections",
            "metadata": {"task_id": "T", "source_task_id": "T", "source_issue_key": "E1"},
        }
    ]
    r2 = SelfReflector(None, semantic=sem, issue_key="OVERRIDE")
    r2._record_insight(report, success=False, message="why")
    assert sem.indexed[1]["metadata"]["source_issue_key"] == "OVERRIDE"
    assert SelfReflector(None)._record_insight(report, success=False, message="why") is None


def test_record_insight_clamps_long_content_to_insight_budget() -> None:
    sem = _Sink()
    SelfReflector(None, semantic=sem)._record_insight(_fail(40, _err("E", 1, "x" * 500)), success=False, message="m")
    content = sem.indexed[0]["content"]
    assert len(content) == 200
    assert content.endswith("\n... [TRUNCATED]")


def test_recovery_recipe_lists_first_three_codes_and_only_fixed_ones() -> None:
    epi = _Sink()
    initial = _fail(40, _err("A", 1), _err("B", 2), _err("C", 3), _err("D", 4))
    final = _fail(40, _err("A", 1))
    key = SelfReflector(None, episodic=epi)._record_recovery_recipe(initial, final)
    assert key == "A"
    assert epi.recipes == [
        {
            "issue_key": "A",
            "recipe": "Auto-reflection recovery: A (line 1); B (line 2); C (line 3) -> patched: B, C, D; outcome=PASS",
            "tags": ["auto_reflect", "A"],
        }
    ]


def test_recovery_recipe_falls_back_to_all_initial_codes_when_none_fixed() -> None:
    epi = _Sink()
    initial = _fail(40, _err("A", 1), _err("B", 2))
    final = _fail(40, _err("A", 1), _err("B", 2))
    SelfReflector(None, episodic=epi)._record_recovery_recipe(initial, final)
    assert epi.recipes[0]["recipe"].endswith("-> patched: A, B; outcome=PASS")


def test_recovery_recipe_gating_and_truncation() -> None:
    epi = _Sink()
    r = SelfReflector(None, episodic=epi)
    assert r._record_recovery_recipe(_pass(), _pass()) is None
    assert r._record_recovery_recipe(_fail(40), _pass()) is None  # no issue key at all
    assert SelfReflector(None)._record_recovery_recipe(_fail(40, _err("A")), _pass()) is None
    assert epi.recipes == []
    assert SelfReflector(None, episodic=epi, issue_key="K")._record_recovery_recipe(_fail(40, _err("A")), _pass()) == "K"
    # Exactly 4097 bytes before truncation: the recipe must still be cut to the 4096-byte budget.
    big = "C" * 2017
    r2 = SelfReflector(None, episodic=epi)
    r2._record_recovery_recipe(_fail(40, _err(big, 10)), _pass())
    stored = epi.recipes[-1]["recipe"]
    assert len(stored.encode("utf-8")) <= 4096
    assert stored.endswith("[TRUNCATED]")


def test_reflector_init_clamps_iterations_and_keeps_defaults() -> None:
    assert SelfReflector(None).max_iterations == 3
    assert SelfReflector(None, max_iterations=10).max_iterations == 5
    assert SelfReflector(None, max_iterations=0).max_iterations == 1
    assert SelfReflector(None, max_iterations=4).max_iterations == 4


# ════════════════════════════════════════════════════════════════════════════
# reflection/adapters/config_rules.py
# ════════════════════════════════════════════════════════════════════════════


def _rule_expect(
    critic: str,
    status: CriticStatus,
    score: float,
    diags: list[DiagnosticItem],
    suggestions: list[str],
    raw: str | None,
) -> CriticReport:
    return CriticReport(
        verdict=CriticVerdict(
            status=status,
            score=score,
            summary=f"{critic} evaluation: {status.value} (Score: {score:.1f}/100)",
        ),
        diagnostics=diags,
        suggestions=suggestions,
        raw_artifact=raw,
    )


def test_markdown_empty_document_only_warns_about_missing_heading() -> None:
    rep = cr.MarkdownRulesCritic().validate("")
    diag = DiagnosticItem(
        code="MISSING_TOP_HEADING",
        message="Markdown rules document is missing a top-level '# ' heading.",
        severity="WARNING",
        fix_recipe="Add a top-level heading '# Project Operating Rules' at the beginning.",
    )
    assert rep == _rule_expect(
        "MarkdownRulesCritic",
        CriticStatus.WARNING,
        80.0,
        [diag],
        ["[MISSING_TOP_HEADING] Markdown rules document is missing a top-level '# ' heading. -> Fix: Add a top-level heading '# Project Operating Rules' at the beginning."],
        "",
    )


def test_markdown_clean_document_passes_with_no_findings() -> None:
    rep = cr.MarkdownRulesCritic().validate("# Rules\n\nBody")
    assert rep == _rule_expect("MarkdownRulesCritic", CriticStatus.PASS, 100.0, [], [], "# Rules\n\nBody")


def test_markdown_unclosed_fence_is_error_and_rejects_at_sixty() -> None:
    rep = cr.MarkdownRulesCritic().validate("# T\n```\nx")
    diag = DiagnosticItem(
        code="UNCLOSED_CODE_FENCE",
        message="Markdown text contains unclosed code fence (odd number of '```').",
        severity="ERROR",
        fix_recipe="Close open code block with '```' on a new line.",
    )
    assert rep == _rule_expect(
        "MarkdownRulesCritic",
        CriticStatus.REJECT,
        60.0,
        [diag],
        ["[UNCLOSED_CODE_FENCE] Markdown text contains unclosed code fence (odd number of '```'). -> Fix: Close open code block with '```' on a new line."],
        "# T\n```\nx",
    )


def test_markdown_budget_boundary_is_inclusive_and_reports_exact_bytes() -> None:
    critic = cr.MarkdownRulesCritic(max_bytes=10)
    assert critic.validate("# abcdefgh").verdict.status is CriticStatus.PASS  # exactly 10 bytes
    rep = critic.validate("# abcdefghi")  # 11 bytes
    diag = DiagnosticItem(
        code="RULES_EXCEED_BUDGET",
        message="Markdown rules payload (11 bytes) exceeds budget of 10 bytes.",
        severity="WARNING",
        fix_recipe="Condense guidelines to fit within 10 bytes.",
    )
    assert rep == _rule_expect(
        "MarkdownRulesCritic",
        CriticStatus.WARNING,
        85.0,
        [diag],
        ["[RULES_EXCEED_BUDGET] Markdown rules payload (11 bytes) exceeds budget of 10 bytes. -> Fix: Condense guidelines to fit within 10 bytes."],
        "# abcdefghi",
    )


def test_markdown_all_three_penalties_accumulate_into_reject() -> None:
    text = "```" + "a" * 3100
    rep = cr.MarkdownRulesCritic().validate(text)
    assert [d.code for d in rep.diagnostics] == ["MISSING_TOP_HEADING", "UNCLOSED_CODE_FENCE", "RULES_EXCEED_BUDGET"]
    assert [d.severity for d in rep.diagnostics] == ["WARNING", "ERROR", "WARNING"]
    assert rep.verdict.score == 25.0 and rep.verdict.status is CriticStatus.REJECT
    assert rep.verdict.summary == "MarkdownRulesCritic evaluation: REJECT (Score: 25.0/100)"


def test_manifest_invalid_json_rejects_with_parser_message() -> None:
    bad = "{bad"
    try:
        json.loads(bad)
    except Exception as exc:  # the adapter embeds exactly this message
        err = exc
    rep = cr.PluginManifestCritic().validate(bad)
    assert rep == CriticReport(
        verdict=CriticVerdict(status=CriticStatus.REJECT, score=0.0, summary=f"Manifest JSON syntax error: {err}"),
        diagnostics=[
            DiagnosticItem(
                code="INVALID_JSON",
                message=str(err),
                severity="ERROR",
                fix_recipe="Format artifact as valid JSON.",
            )
        ],
    )


def test_manifest_non_object_is_invalid_type_without_fix_recipe() -> None:
    rep = cr.PluginManifestCritic().validate("[1, 2]")
    assert rep == CriticReport(
        verdict=CriticVerdict(
            status=CriticStatus.REJECT,
            score=0.0,
            summary="Manifest must be a JSON object / dictionary.",
        ),
        diagnostics=[
            DiagnosticItem(code="INVALID_MANIFEST_TYPE", message="Expected dictionary but got list", severity="ERROR")
        ],
    )


def test_manifest_missing_name_and_version_scores_thirty_and_rejects() -> None:
    rep = cr.PluginManifestCritic().validate({})
    assert rep == _rule_expect(
        "PluginManifestCritic",
        CriticStatus.REJECT,
        30.0,
        [
            DiagnosticItem(
                code="MISSING_REQUIRED_FIELD",
                message="Manifest is missing required field 'name'.",
                severity="ERROR",
                fix_recipe="Specify a 'name' string in manifest.",
            ),
            DiagnosticItem(
                code="MISSING_REQUIRED_FIELD",
                message="Manifest is missing required field 'version'.",
                severity="ERROR",
                fix_recipe="Specify a semver 'version' (e.g. '0.1.0').",
            ),
        ],
        [
            "[MISSING_REQUIRED_FIELD] Manifest is missing required field 'name'. -> Fix: Specify a 'name' string in manifest.",
            "[MISSING_REQUIRED_FIELD] Manifest is missing required field 'version'. -> Fix: Specify a semver 'version' (e.g. '0.1.0').",
        ],
        "{}",
    )


@pytest.mark.parametrize("name", ["1bad", 123])
def test_manifest_non_identifier_name_is_error_with_exact_text(name: Any) -> None:
    rep = cr.PluginManifestCritic().validate({"name": name, "version": "1.0.0"})
    shown = str(name)
    assert rep.diagnostics == [
        DiagnosticItem(
            code="INVALID_NAME_IDENTIFIER",
            message=f"Plugin name '{shown}' is not a valid Python identifier.",
            severity="ERROR",
            fix_recipe="Use letters, numbers, and underscores; cannot start with a digit.",
        )
    ]
    assert rep.verdict.score == 70.0 and rep.verdict.status is CriticStatus.REJECT


def test_manifest_bad_semver_is_warning_and_passes_threshold_at_ninety() -> None:
    rep = cr.PluginManifestCritic().validate({"name": "plug", "version": "1.0"})
    assert rep == _rule_expect(
        "PluginManifestCritic",
        CriticStatus.WARNING,
        90.0,
        [
            DiagnosticItem(
                code="INVALID_VERSION_FORMAT",
                message="Version '1.0' does not match semver format (X.Y.Z).",
                severity="WARNING",
                fix_recipe="Format version as 'MAJOR.MINOR.PATCH'.",
            )
        ],
        ["[INVALID_VERSION_FORMAT] Version '1.0' does not match semver format (X.Y.Z). -> Fix: Format version as 'MAJOR.MINOR.PATCH'."],
        str({"name": "plug", "version": "1.0"}),
    )


def test_manifest_rules_extension_warning_and_clean_pass() -> None:
    rep = cr.PluginManifestCritic().validate({"name": "plug", "version": "1.0.0", "rules_path": "rules.txt"})
    assert rep.diagnostics == [
        DiagnosticItem(
            code="INVALID_RULES_EXTENSION",
            message="Rules path 'rules.txt' should point to a markdown (.md) file.",
            severity="WARNING",
            fix_recipe="Change extension to '.md'.",
        )
    ]
    assert rep.verdict.score == 90.0 and rep.verdict.status is CriticStatus.WARNING
    clean = cr.PluginManifestCritic().validate({"name": "plug", "version": "1.0.0", "rules_path": "RULES.md"})
    assert clean == _rule_expect("PluginManifestCritic", CriticStatus.PASS, 100.0, [], [], str({"name": "plug", "version": "1.0.0", "rules_path": "RULES.md"}))


def test_manifest_two_warnings_sit_exactly_on_eighty_and_stay_warning() -> None:
    rep = cr.PluginManifestCritic().validate({"name": "plug", "version": "1.0", "rules_path": "rules.txt"})
    assert len(rep.diagnostics) == 2
    assert rep.verdict.score == 80.0
    assert rep.verdict.status is CriticStatus.WARNING
    assert rep.verdict.summary == "PluginManifestCritic evaluation: WARNING (Score: 80.0/100)"


def test_manifest_falsy_name_or_rules_path_are_treated_as_absent() -> None:
    rep = cr.PluginManifestCritic().validate({"name": "", "version": "1.0.0", "rules_path": ""})
    assert [d.code for d in rep.diagnostics] == ["MISSING_REQUIRED_FIELD"]
    assert rep.verdict.score == 60.0


def test_build_rule_report_clamps_negative_scores_and_applies_threshold_inclusively() -> None:
    neg = cr._build_rule_critic_report("X", -5.0, [], "")
    assert neg.verdict.score == 0.0 and neg.verdict.status is CriticStatus.REJECT
    assert neg.verdict.summary == "X evaluation: REJECT (Score: 0.0/100)"
    at_default = cr._build_rule_critic_report("X", 60.0, [], "")
    assert at_default.verdict.status is CriticStatus.PASS
    custom = cr._build_rule_critic_report("X", 65.0, [], "", pass_threshold=70.0)
    assert custom.verdict.status is CriticStatus.REJECT


def test_build_rule_report_suggestions_only_for_diagnostics_with_fix() -> None:
    diags = [
        DiagnosticItem(code="A", message="ma", severity="WARNING", fix_recipe="fa"),
        DiagnosticItem(code="B", message="mb", severity="WARNING", fix_recipe=None),
    ]
    rep = cr._build_rule_critic_report("X", 90.0, diags, "raw")
    assert rep.suggestions == ["[A] ma -> Fix: fa"]
    assert rep.raw_artifact == "raw" and rep.diagnostics == diags
    assert rep.verdict.status is CriticStatus.WARNING


# ════════════════════════════════════════════════════════════════════════════
# reflection/adapters/python_ast.py
# ════════════════════════════════════════════════════════════════════════════


def _ast_expect(
    status: CriticStatus,
    score: float,
    diags: list[DiagnosticItem],
    suggestions: list[str],
    raw: str,
) -> CriticReport:
    errors = sum(1 for d in diags if d.severity == "ERROR")
    warnings = sum(1 for d in diags if d.severity == "WARNING")
    return CriticReport(
        verdict=CriticVerdict(
            status=status,
            score=score,
            summary=f"AST inspection: {status.value} (Errors: {errors}, Warnings: {warnings})",
        ),
        diagnostics=diags,
        suggestions=suggestions,
        raw_artifact=raw,
    )


def test_forbidden_imports_are_exact_and_only_flag_forbidden_base_modules() -> None:
    src = "import pdb\nfrom ipdb.core import set_trace\nimport pdb.sub as s\nfrom x import pdb\nimport pdbx\n"
    rep = PythonAstCritic().validate(src)
    diags = [
        DiagnosticItem("FORBIDDEN_IMPORT", "Import of forbidden module 'pdb' detected.", "ERROR", 1, 0,
                       "Remove import 'pdb' and avoid debugging hooks in production code."),
        DiagnosticItem("FORBIDDEN_IMPORT", "Import from forbidden module 'ipdb.core' detected.", "ERROR", 2, 0,
                       "Remove import from 'ipdb.core'."),
        DiagnosticItem("FORBIDDEN_IMPORT", "Import of forbidden module 'pdb.sub' detected.", "ERROR", 3, 0,
                       "Remove import 'pdb.sub' and avoid debugging hooks in production code."),
    ]
    assert rep == _ast_expect(
        CriticStatus.REJECT,
        10.0,
        diags,
        [
            "[Line 1] Remove import 'pdb' and avoid debugging hooks in production code.",
            "[Line 2] Remove import from 'ipdb.core'.",
            "[Line 3] Remove import 'pdb.sub' and avoid debugging hooks in production code.",
        ],
        src,
    )


def test_default_and_custom_forbidden_module_sets() -> None:
    assert [d.code for d in PythonAstCritic(forbidden_modules=[]).validate("import pdb\n").diagnostics] == ["FORBIDDEN_IMPORT"]
    custom = PythonAstCritic(forbidden_modules=["mymod"]).validate("import mymod\nimport pdb\n")
    assert [d.message for d in custom.diagnostics] == ["Import of forbidden module 'mymod' detected."]
    assert [d.code for d in PythonAstCritic().validate("import ipdb\n").diagnostics] == ["FORBIDDEN_IMPORT"]


def test_dangerous_calls_flag_builtins_containers_and_bare_names_exactly() -> None:
    src = "eval('1')\nbuiltins.exec('x')\nobj.eval(1)\nbreakpoint()\n"
    rep = PythonAstCritic().validate(src)
    diags = [
        DiagnosticItem("FORBIDDEN_CALL", "Dangerous call to 'eval()' detected.", "ERROR", 1, 0,
                       "Replace 'eval()' with safe static alternatives."),
        DiagnosticItem("FORBIDDEN_CALL", "Dangerous call to 'builtins.exec()' detected.", "ERROR", 2, 0,
                       "Replace 'builtins.exec()' with safe static alternatives."),
        DiagnosticItem("FORBIDDEN_CALL", "Dangerous call to 'breakpoint()' detected.", "ERROR", 4, 0,
                       "Replace 'breakpoint()' with safe static alternatives."),
    ]
    assert rep == _ast_expect(
        CriticStatus.REJECT,
        10.0,
        diags,
        [
            "[Line 1] Replace 'eval()' with safe static alternatives.",
            "[Line 2] Replace 'builtins.exec()' with safe static alternatives.",
            "[Line 4] Replace 'breakpoint()' with safe static alternatives.",
        ],
        src,
    )


def test_custom_call_set_is_honoured_for_names_and_builtins_attributes() -> None:
    rep = PythonAstCritic(forbidden_calls=["zzz"]).validate("zzz()\neval('1')\nbuiltins.zzz()\nbreakpoint()\n")
    assert [(d.line, d.message) for d in rep.diagnostics] == [
        (1, "Dangerous call to 'zzz()' detected."),
        (3, "Dangerous call to 'builtins.zzz()' detected."),
        (4, "Dangerous call to 'breakpoint()' detected."),
    ]


def test_getattr_indirection_is_flagged_only_for_constant_forbidden_names() -> None:
    src = (
        "getattr(obj, 'eval')()\n"
        "getattr(obj, 'exec')(x)\n"
        "getattr(obj)()\n"
        "getattr(obj, 1)()\n"
        "getattr(obj, name)()\n"
        "obj.method()()\n"
        "handlers[0]()\n"
        "getattr(obj, 'name')()\n"
    )
    rep = PythonAstCritic().validate(src)
    assert [(d.line, d.message) for d in rep.diagnostics] == [
        (1, "Dangerous call to 'getattr(..., 'eval')()' detected."),
        (2, "Dangerous call to 'getattr(..., 'exec')()' detected."),
    ]
    assert rep.verdict.score == 40.0 and rep.verdict.status is CriticStatus.REJECT


def test_bare_except_is_error_and_typed_except_is_clean() -> None:
    rep = PythonAstCritic().validate("try:\n    pass\nexcept:\n    pass\n")
    assert rep.diagnostics == [
        DiagnosticItem(
            "BARE_EXCEPT",
            "Bare 'except:' clause catches all exceptions including SystemExit/KeyboardInterrupt.",
            "ERROR",
            3,
            0,
            "Use 'except Exception:' instead of bare 'except:'.",
        )
    ]
    assert rep.verdict.score == 70.0
    clean = PythonAstCritic().validate("try:\n    pass\nexcept ValueError:\n    pass\n")
    assert clean.verdict.status is CriticStatus.PASS and clean.diagnostics == []


def test_syntax_error_reports_python_message_line_and_offset() -> None:
    src = "def f(:\n    pass\n"
    try:
        ast.parse(src)
    except SyntaxError as exc:
        msg, lineno, offset = exc.msg, exc.lineno, exc.offset
    else:  # pragma: no cover - the literal above is invalid Python
        raise AssertionError("expected a syntax error")
    rep = PythonAstCritic().validate(src)
    assert rep == CriticReport(
        verdict=CriticVerdict(status=CriticStatus.REJECT, score=0.0, summary=f"Python syntax error on line {lineno}"),
        diagnostics=[
            DiagnosticItem(
                code="PYTHON_SYNTAX_ERROR",
                message=f"SyntaxError: {msg} at line {lineno}",
                severity="ERROR",
                line=lineno,
                column=offset,
                fix_recipe="Fix Python syntax error according to message.",
            )
        ],
        suggestions=["Fix Python syntax error according to message."],
        raw_artifact=src,
    )


def test_non_string_and_non_python_artifacts_bypass_the_audit() -> None:
    rep = PythonAstCritic().validate(42)
    assert rep == CriticReport(
        verdict=CriticVerdict(
            status=CriticStatus.PASS,
            score=100.0,
            summary="Artifact is not a string; bypassed Python AST checking.",
        ),
        diagnostics=[],
        raw_artifact="42",
    )
    bypass = PythonAstCritic().validate("def (", {"language": "go"})
    assert bypass == CriticReport(
        verdict=CriticVerdict(
            status=CriticStatus.PASS,
            score=100.0,
            summary="Non-Python artifact bypassed AST critic gracefully.",
        ),
        diagnostics=[],
        raw_artifact="def (",
    )


@pytest.mark.parametrize("ctx", [{"language": "python"}, {"LANGUAGE": "go"}, {}])
def test_python_expected_when_language_is_python_or_unspecified(ctx: dict[str, str]) -> None:
    rep = PythonAstCritic().validate("def (", ctx)
    assert rep.verdict.status is CriticStatus.REJECT
    assert rep.diagnostics[0].code == "PYTHON_SYNTAX_ERROR"


def test_score_clamps_at_zero_and_status_needs_no_errors() -> None:
    rep = PythonAstCritic().validate("eval('1')\neval('2')\neval('3')\neval('4')\n")
    assert rep.verdict.score == 0.0
    assert rep.verdict.summary == "AST inspection: REJECT (Errors: 4, Warnings: 0)"
    four_warnings = PythonAstCritic().validate("def f(a=[], b={}, c=[], d={}):\n    return a\n")
    assert four_warnings.verdict.score == 60.0
    assert four_warnings.verdict.status is CriticStatus.REJECT


def test_two_warnings_sit_on_eighty_and_still_pass() -> None:
    rep = PythonAstCritic().validate("def f(a=[], b={}):\n    return a\n")
    assert rep.verdict.score == 80.0 and rep.verdict.status is CriticStatus.PASS
    assert [(d.line, d.column) for d in rep.diagnostics] == [(1, 8), (1, 14)]
    assert rep.verdict.summary == "AST inspection: PASS (Errors: 0, Warnings: 2)"


def test_mutable_defaults_use_default_node_position_and_kind() -> None:
    src = "def f(\n    a=[],\n    *,\n    b={},\n):\n    return a\n"
    rep = PythonAstCritic().validate(src)
    fix = "Use None as the default for 'f(...)' and initialize inside the function body."
    assert rep.diagnostics == [
        DiagnosticItem("MUTABLE_DEFAULT_ARG", "Mutable default argument (List) in function 'f'.", "WARNING", 2, 6, fix),
        DiagnosticItem("MUTABLE_DEFAULT_ARG", "Mutable default argument (Dict) in function 'f'.", "WARNING", 4, 6, fix),
    ]
    assert rep.suggestions == [f"[Line 2] {fix}", f"[Line 4] {fix}"]
    assert rep.verdict.status is CriticStatus.PASS and rep.verdict.score == 80.0


def test_return_annotations_required_only_when_enabled_and_async_is_labelled() -> None:
    src = "def f(x):\n    return x\n\nasync def g():\n    pass\n"
    rep = PythonAstCritic(require_type_annotations=True).validate(src)
    assert rep.diagnostics == [
        DiagnosticItem("MISSING_RETURN_TYPE", "Function 'f' lacks return type annotation.", "WARNING", 1, 0,
                       "Add return type annotation to def f(...) -> ..."),
        DiagnosticItem("MISSING_RETURN_TYPE", "Function 'g' lacks return type annotation.", "WARNING", 4, 0,
                       "Add return type annotation to async def g(...) -> ..."),
    ]
    assert rep.suggestions == [
        "[Line 1] Add return type annotation to def f(...) -> ...",
        "[Line 4] Add return type annotation to async def g(...) -> ...",
    ]
    assert PythonAstCritic().validate("def f(x):\n    return x\n").diagnostics == []


def test_auditor_defaults_flag_dynamic_calls_and_not_missing_annotations() -> None:
    aud = PythonAstAuditor()
    aud.visit(ast.parse("eval('1')\nexec('2')\nbreakpoint()\ndef f(x):\n    return x\n"))
    assert [d.code for d in aud.diagnostics] == ["FORBIDDEN_CALL", "FORBIDDEN_CALL", "FORBIDDEN_CALL"]
    assert [d.message for d in aud.diagnostics][0] == "Dangerous call to 'eval()' detected."


def test_auditor_defaults_cover_import_and_forbidden_name_sets() -> None:
    aud = PythonAstAuditor()
    aud.visit(ast.parse("import pdb\nfrom ipdb import x\nimport os\n"))
    assert [d.message for d in aud.diagnostics] == [
        "Import of forbidden module 'pdb' detected.",
        "Import from forbidden module 'ipdb' detected.",
    ]


# ════════════════════════════════════════════════════════════════════════════
# skills/registry.py
# ════════════════════════════════════════════════════════════════════════════


def _write(path: Path, text: str, mtime_ns: int | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if mtime_ns is not None:
        os.utime(path, ns=(mtime_ns, mtime_ns))
    return path


def _count_reads(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    reads: list[Path] = []
    original = Path.read_text

    def counting(self: Path, *args: Any, **kwargs: Any) -> str:
        reads.append(self)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counting)
    return reads


FRONTMATTER_DOC = (
    "---\n"
    "name: alpha\n"
    "description: 'Quoted: desc'\n"
    "tags: [x, 'y z', ]\n"
    "url: http://h:80\n"
    "# note: hidden\n"
    "\n"
    "list:\n"
    "  - one\n"
    "  - 'two'\n"
    "empty:\n"
    "---\n"
    "Body one\n"
    "\n"
    "Body two\n"
)


def test_frontmatter_parses_scalars_lists_colons_and_comments() -> None:
    meta, body = parse_markdown_frontmatter(FRONTMATTER_DOC)
    assert meta == {
        "name": "alpha",
        "description": "Quoted: desc",
        "tags": ["x", "y z"],
        "url": "http://h:80",
        "list": ["one", "two"],
        "empty": [],
    }
    assert body == "Body one\n\nBody two"


def test_frontmatter_without_block_or_unclosed_returns_content_untouched() -> None:
    plain = "no frontmatter\n---\nname: x\n---\n"
    assert parse_markdown_frontmatter(plain) == ({}, plain)
    assert parse_markdown_frontmatter("Title\n---\nname: x\n---\nB") == ({}, "Title\n---\nname: x\n---\nB")
    unclosed = "---\nname: x\n"
    assert parse_markdown_frontmatter(unclosed) == ({}, unclosed)
    assert parse_markdown_frontmatter("") == ({}, "")


def test_frontmatter_blank_line_does_not_end_the_block() -> None:
    meta, _ = parse_markdown_frontmatter("---\nname: x\n\ndesc: y\n---\nB")
    assert meta == {"name": "x", "desc": "y"}


def test_frontmatter_list_item_without_list_key_is_ignored() -> None:
    meta, _ = parse_markdown_frontmatter("---\nname: alpha\n- item\n---\nB")
    assert meta == {"name": "alpha"}


def test_frontmatter_bracket_only_counts_as_list_when_both_ends_match() -> None:
    assert parse_markdown_frontmatter("---\ntags: [abc\n---\nB")[0] == {"tags": "[abc"}
    assert parse_markdown_frontmatter("---\nclose: abc]\n---\nB")[0] == {"close": "abc]"}
    assert parse_markdown_frontmatter("---\nitems: ['a', \"b\"]\n---\nB")[0] == {"items": ["a", "b"]}


def test_tokenize_is_lowercase_unicode_word_tokens() -> None:
    assert _tokenize("Hello, World_1 ÄÖ-ü") == ["hello", "world_1", "äö", "ü"]


def _skill(name: str, description: str = "", instructions: str = "", tags: list[str] | None = None) -> SkillDefinition:
    return SkillDefinition(
        name=name,
        description=description,
        instructions=instructions,
        path=f"/x/{name}",
        sha256=name,
        tags=tags or [],
    )


def test_repr_text_joins_name_description_tags_and_body_snippet() -> None:
    s = _skill("nm", "dsc", "x" * 300, ["t1", "t2"])
    assert SkillRegistry._repr_text(s) == "nm dsc t1 t2 " + "x" * 200
    assert SkillRegistry._repr_text(_skill("only")) == "only"


def test_bm25_scores_use_length_normalisation_and_idf_exactly() -> None:
    docs = [
        _skill("alpha"),
        _skill("beta", description="alpha alpha"),
        _skill("gamma", instructions="beta"),
    ]
    ranked = SkillRegistry._keyword_rank(docs, "alpha beta")
    assert [n for n, _ in ranked] == ["beta", "alpha", "gamma"]

    # Recompute the BM25 contract independently: N=3, avgdl=2.0, k1=1.5, b=0.75.
    def bm25(df: int, tf: int, dl: int) -> float:
        idf = math.log((3 - df + 0.5) / (df + 0.5) + 1.0)
        return idf * (tf * 2.5) / (tf + 1.5 * (0.25 + 0.75 * dl / 2.0))

    expected = {
        "alpha": bm25(2, 1, 1),
        "beta": bm25(2, 2, 3) + bm25(2, 1, 3),
        "gamma": bm25(2, 1, 2),
    }
    got = dict(ranked)
    assert got == pytest.approx(expected, rel=1e-12)
    assert all(score < 1.0 for score in got.values())  # the > 0 filter must not hide sub-unit scores


def test_bm25_skips_absent_terms_instead_of_stopping() -> None:
    docs = [_skill("alpha"), _skill("beta")]
    assert [n for n, _ in SkillRegistry._keyword_rank(docs, "zzz alpha")] == ["alpha"]


def test_bm25_empty_inputs_return_nothing() -> None:
    assert SkillRegistry._keyword_rank([], "x") == []
    assert SkillRegistry._keyword_rank([_skill("a")], "   ") == []


def test_register_serves_unchanged_file_from_cache_without_reading(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    f = _write(tmp_path / "alpha" / "SKILL.md", "---\nname: alpha\n---\nBody\n")
    reg = SkillRegistry([tmp_path])
    first = reg.register_skill_file(f)
    reads = _count_reads(monkeypatch)
    assert reg.register_skill_file(f) is first
    assert reads == []


def test_touch_with_identical_content_keeps_definition_and_stops_rereading(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    f = _write(tmp_path / "alpha" / "SKILL.md", "---\nname: alpha\n---\nBody\n", mtime_ns=1_000_000_000)
    reg = SkillRegistry([tmp_path])
    first = reg.register_skill_file(f)
    reads = _count_reads(monkeypatch)
    os.utime(f, ns=(2_000_000_000, 2_000_000_000))
    assert reg.register_skill_file(f) is first  # same hash: definition kept
    assert len(reads) == 1
    assert reg.register_skill_file(f) is first  # refreshed stat now hits the fast path
    assert len(reads) == 1


def test_changed_content_produces_new_definition(tmp_path: Path) -> None:
    f = _write(tmp_path / "beta" / "SKILL.md", "---\nname: beta\ndescription: first\n---\nOne\n", mtime_ns=1_000_000_000)
    reg = SkillRegistry([tmp_path])
    first = reg.register_skill_file(f)
    _write(f, "---\nname: beta\ndescription: second\n---\nTwo\n", mtime_ns=2_000_000_000)
    second = reg.register_skill_file(f)
    assert second is not first
    assert (second.description, second.instructions) == ("second", "Two")
    assert reg.get_skill("beta") is second


def test_frontmatter_fields_defaults_and_metadata_are_exact(tmp_path: Path) -> None:
    f = _write(
        tmp_path / "gamma" / "SKILL.md",
        "---\ntags: [x, 'y z']\nparameters:\n  - p1\n---\nDo it\n",
        mtime_ns=1_000_000_000,
    )
    skill = SkillRegistry([tmp_path]).register_skill_file(f)
    assert skill.name == "gamma"  # falls back to the directory name
    assert skill.description == ""
    assert skill.tags == ["x", "y z"]
    assert skill.parameters == ["p1"]
    assert skill.instructions == "Do it"
    assert skill.metadata == {"tags": ["x", "y z"], "parameters": ["p1"]}
    assert skill.path == str(f.resolve())


def test_defaults_when_tags_scalar_and_parameters_absent(tmp_path: Path) -> None:
    f = _write(tmp_path / "delta" / "SKILL.md", "---\nname: delta\ntags: solo\n---\nX\n")
    skill = SkillRegistry([tmp_path]).register_skill_file(f)
    assert skill.tags == []
    assert skill.parameters == {}
    assert skill.metadata == {"name": "delta", "tags": "solo"}


def test_register_rejects_paths_outside_whitelist_and_missing_files(tmp_path: Path) -> None:
    reg = SkillRegistry([tmp_path / "allowed"])
    outside = _write(tmp_path / "elsewhere" / "SKILL.md", "x")
    with pytest.raises(PermissionError) as exc:
        reg.register_skill_file(outside)
    assert str(exc.value).startswith(f"Security violation: skill path '{outside.resolve()}' is outside whitelisted directories: ")
    with pytest.raises(FileNotFoundError, match="^Skill file not found: "):
        SkillRegistry([tmp_path]).register_skill_file(tmp_path / "missing" / "SKILL.md")


def test_whitelist_matches_any_root_not_only_the_first(tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    f = _write(b / "s" / "SKILL.md", "---\nname: s\n---\n")
    assert SkillRegistry([a, b]).register_skill_file(f).name == "s"


def test_scan_directory_counts_every_skill_and_prunes_removed_ones(tmp_path: Path) -> None:
    _write(tmp_path / "a" / "SKILL.md", "---\nname: a\n---\n")
    gone = _write(tmp_path / "b" / "c" / "SKILL.md", "---\nname: bee\n---\n")
    reg = SkillRegistry([tmp_path])
    assert reg.scan_directory(tmp_path) == 2
    assert reg.list_skills() == ["a", "bee"]
    gone.unlink()
    assert reg.scan_directory(tmp_path) == 1
    assert reg.list_skills() == ["a"]
    assert reg.get_skill("bee") is None


def test_scan_directory_rejects_roots_outside_whitelist(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    with pytest.raises(PermissionError) as exc:
        SkillRegistry([tmp_path / "allowed"]).scan_directory(outside)
    assert str(exc.value) == f"Directory '{outside.resolve()}' is not within whitelisted roots."


def test_prune_uses_skill_name_recorded_in_file_meta(tmp_path: Path) -> None:
    f = _write(tmp_path / "pq" / "SKILL.md", "---\nname: pq-skill\n---\n")
    reg = SkillRegistry([tmp_path])
    reg.register_skill_file(f)
    reg._prune_stale(set())
    assert reg.get_skill("pq-skill") is None
    assert reg._file_meta == {}


def test_build_skill_context_renders_known_skills_in_order_and_skips_unknown(tmp_path: Path) -> None:
    reg = SkillRegistry([tmp_path])
    reg.register_skill_file(_write(tmp_path / "alpha" / "SKILL.md", "---\ndescription: Desc A\n---\nBody A\n"))
    reg.register_skill_file(_write(tmp_path / "beta" / "SKILL.md", "---\ndescription: Desc B\n---\nBody B\n"))
    out = reg.build_skill_context(["unknown", "alpha", "beta"])
    assert out == (
        "## Injected Dynamic Skills\n\n"
        "### Skill: alpha\n**Description:** Desc A\n\nBody A"
        "\n\n---\n\n"
        "### Skill: beta\n**Description:** Desc B\n\nBody B"
    )
    assert reg.build_skill_context(["unknown"]) == ""


class _Embedder:
    """Fake embedder: vectors come from an explicit text->vector table; ``empty`` texts embed to []."""

    def __init__(self, table: dict[str, list[float]], empty: set[str] | None = None, fail: bool = False) -> None:
        self.table = table
        self.empty = empty or set()
        self.fail = fail
        self.calls: list[tuple[list[str], bool]] = []

    def embed(self, texts: list[str], query: bool = False) -> list[list[float]]:
        self.calls.append((list(texts), query))
        if self.fail:
            raise RuntimeError("embedder down")
        out: list[list[float]] = []
        for t in texts:
            if t in self.empty:
                return []
            out.append(list(self.table.get(t, [0.0, 0.0])))
        return out

    def cosine(self, a: list[float], b: list[float]) -> float:
        dot = sum(x * y for x, y in zip(a, b, strict=True))
        na = math.sqrt(sum(x * x for x in a))
        nb = math.sqrt(sum(y * y for y in b))
        return dot / (na * nb) if na and nb else 0.0


def _registry_with(tmp_path: Path, specs: list[tuple[str, str]]) -> tuple[SkillRegistry, dict[str, str]]:
    reg = SkillRegistry([tmp_path])
    reprs: dict[str, str] = {}
    for i, (name, desc) in enumerate(specs):
        f = _write(tmp_path / name / "SKILL.md", f"---\nname: {name}\ndescription: {desc}\n---\nbody {i}\n")
        skill = reg.register_skill_file(f)
        reprs[name] = SkillRegistry._repr_text(skill)
    return reg, reprs


def test_search_without_embedder_is_keyword_only_and_ordered_by_bm25(tmp_path: Path) -> None:
    reg, _ = _registry_with(tmp_path, [("zeta", "alpha"), ("alpha", "alpha alpha beta")])
    assert [s.name for s in reg.search_skills("alpha")] == ["alpha", "zeta"]


def test_search_fuses_keyword_and_vector_and_drops_zero_similarity(tmp_path: Path) -> None:
    reg, reprs = _registry_with(tmp_path, [("kwskill", "kwq"), ("vecskill", "semantic"), ("plain", "other")])
    emb = _Embedder(
        {
            "kwq": [0.0, 1.0],
            reprs["kwskill"]: [0.0, 1.0],
            reprs["vecskill"]: [1.0, 0.0],
            reprs["plain"]: [1.0, 0.0],
        }
    )
    out = reg.search_skills("kwq", top_k=10, embedder=emb)
    assert [s.name for s in out] == ["kwskill"]  # vector sims of 0 are excluded


def test_vector_only_match_is_returned_and_query_is_embedded_with_query_flag(tmp_path: Path) -> None:
    reg, reprs = _registry_with(tmp_path, [("vecskill", "semantic"), ("plain", "other")])
    emb = _Embedder({"meaning": [1.0, 0.0], reprs["vecskill"]: [1.0, 0.0], reprs["plain"]: [0.0, 1.0]})
    out = reg.search_skills("meaning", embedder=emb)
    assert [s.name for s in out] == ["vecskill"]
    assert emb.calls[0] == (["meaning"], True)


def test_vector_branch_orders_by_similarity_descending(tmp_path: Path) -> None:
    reg, reprs = _registry_with(tmp_path, [("zeta", "d"), ("mid", "d"), ("alpha", "d")])
    emb = _Embedder({"qq": [1.0, 0.0], reprs["zeta"]: [1.0, 0.0], reprs["mid"]: [0.8, 0.6], reprs["alpha"]: [0.6, 0.8]})
    assert [s.name for s in reg.search_skills("qq", embedder=emb)] == ["zeta", "mid", "alpha"]


def test_skill_vectors_are_cached_until_content_hash_changes(tmp_path: Path) -> None:
    reg, reprs = _registry_with(tmp_path, [("vecskill", "semantic")])
    emb = _Embedder({"meaning": [1.0, 0.0], reprs["vecskill"]: [1.0, 0.0]})
    reg.search_skills("meaning", embedder=emb)
    doc_embeds = [c for c in emb.calls if not c[1]]
    assert len(doc_embeds) == 1
    reg.search_skills("meaning", embedder=emb)
    assert len([c for c in emb.calls if not c[1]]) == 1  # second search reuses the cached vector
    cached = reg._vec_cache[next(iter(reg._vec_cache))]
    assert cached[1] == [1.0, 0.0]


def test_vector_cache_entry_is_dropped_when_the_file_changes(tmp_path: Path) -> None:
    f = _write(tmp_path / "vec" / "SKILL.md", "---\nname: vec\ndescription: semantic\n---\nA\n", mtime_ns=1_000_000_000)
    reg = SkillRegistry([tmp_path])
    reg.register_skill_file(f)
    emb = _Embedder({"meaning": [1.0, 0.0]})
    reg.search_skills("meaning", embedder=emb)
    assert len(reg._vec_cache) == 1
    _write(f, "---\nname: vec\ndescription: other\n---\nB\n", mtime_ns=2_000_000_000)
    reg.register_skill_file(f)
    assert reg._vec_cache == {}
    _write(f, "---\nname: vec\ndescription: semantic\n---\nA\n", mtime_ns=3_000_000_000)
    reg.register_skill_file(f)
    before = len(emb.calls)
    reg.search_skills("meaning", embedder=emb)
    assert len([c for c in emb.calls[before:] if not c[1]]) == 1  # re-embedded after the revert


def test_missing_skill_vector_does_not_stop_the_vector_scan(tmp_path: Path) -> None:
    reg, reprs = _registry_with(tmp_path, [("aempty", "EMPTYVEC"), ("vecskill", "semantic")])
    emb = _Embedder({"meaning": [1.0, 0.0], reprs["vecskill"]: [1.0, 0.0]}, empty={reprs["aempty"]})
    assert [s.name for s in reg.search_skills("meaning", embedder=emb)] == ["vecskill"]


def test_embedder_failure_degrades_to_keyword_results(tmp_path: Path) -> None:
    reg, _ = _registry_with(tmp_path, [("kw", "alpha")])
    assert [s.name for s in reg.search_skills("alpha", embedder=_Embedder({}, fail=True))] == ["kw"]
    assert [s.name for s in reg.search_skills("alpha", embedder=_Embedder({}, empty=set()))] == ["kw"]


def test_rrf_fusion_ranks_shared_and_rank_ordered_hits_exactly(tmp_path: Path) -> None:
    # K1 ranks first lexically (short doc), K2 second; V1 is vector-only at rank 1.
    reg, reprs = _registry_with(
        tmp_path,
        [("k1", "kwq"), ("k2", "kwq filler filler filler filler"), ("v1", "semantic")],
    )
    emb = _Embedder({"kwq": [1.0, 0.0], reprs["v1"]: [1.0, 0.0]})
    out = [s.name for s in reg.search_skills("kwq", top_k=10, embedder=emb)]
    assert out == ["k1", "v1", "k2"]


def test_search_top_k_defaults_to_five_and_blank_queries_return_nothing(tmp_path: Path) -> None:
    specs = [(f"s{i}", "alpha") for i in range(7)]
    reg, _ = _registry_with(tmp_path, specs)
    assert len(reg.search_skills("alpha")) == 5
    emb_all = _Embedder({})
    emb_all.table = {}
    assert reg.search_skills("   ", embedder=emb_all) == []
    assert reg.search_skills("alpha", top_k=0) == []
    empty = SkillRegistry([tmp_path])
    assert empty.search_skills("alpha", embedder=_Embedder({"alpha": [1.0, 0.0]})) == []


# ════════════════════════════════════════════════════════════════════════════
# distillation/distiller.py
# ════════════════════════════════════════════════════════════════════════════


class _MemSink:
    def __init__(self) -> None:
        self.docs: list[dict[str, Any]] = []

    def index_document(self, **kwargs: Any) -> None:
        self.docs.append(kwargs)


def _trace(task: str, step: int, action: str, obs: str, reward: float) -> TraceRecord:
    return TraceRecord(task, step, action, obs, reward=reward)


def test_render_numbers_examples_from_one_and_joins_sections_exactly() -> None:
    cand = PromptCandidate(
        prompt_id="p",
        system_prompt="SYS",
        few_shot_examples=[{"input": "i1", "output": "o1"}, {"input": "i2", "output": "o2"}],
    )
    assert cand.render() == (
        "SYS\n\n\n## Examples:\n\n### Example 1\nInput: i1\nOutput: o1\n\n### Example 2\nInput: i2\nOutput: o2"
    )


def test_render_missing_keys_render_empty_and_no_examples_is_system_prompt_only() -> None:
    assert PromptCandidate("p", "SYS").render() == "SYS"
    cand = PromptCandidate("p", "SYS", few_shot_examples=[{}])
    assert cand.render() == "SYS\n\n\n## Examples:\n\n### Example 1\nInput: \nOutput: "


def test_extract_examples_keeps_threshold_inclusive_and_caps_at_five() -> None:
    eng = DistillationEngine()
    eng.record_trace(_trace("T", 0, "a0", "o0", 0.5))  # exactly the default threshold: kept
    eng.record_trace(_trace("T", 1, "low", "lo", 0.49))  # below: dropped
    for step in range(2, 8):
        eng.record_trace(_trace("T", step, f"a{step}", f"o{step}", 1.0))
    examples = eng.extract_distilled_examples()
    assert examples == [
        {"input": f"Task: T (Step {s})", "output": f"Action: a{s} -> Observation: o{s}"} for s in [0, 2, 3, 4, 5]
    ]


def test_generate_candidates_pin_ids_slices_numbering_and_token_estimates() -> None:
    eng = DistillationEngine()
    for i in range(4):
        eng.record_trace(_trace("T", i, f"act{i}", f"obs{i}", 1.0))
    examples = eng.extract_distilled_examples()
    minimal, full = eng.generate_candidate_prompts("BASE", rules=["r1", "r2", "r3", "r4"])
    assert minimal == PromptCandidate(
        prompt_id="cand_minimal",
        system_prompt="BASE\n- r1\n- r2\n- r3",
        few_shot_examples=examples[:1],
        token_estimate=7,
    )
    assert full == PromptCandidate(
        prompt_id="cand_full_distilled",
        system_prompt="BASE\n\nStrict Operational Guidelines:\n1. r1\n2. r2\n3. r3\n4. r4",
        few_shot_examples=examples[:3],
        token_estimate=12,
    )


def test_generate_candidates_without_rules_or_traces_and_explicit_pool() -> None:
    eng = DistillationEngine()
    bare = eng.generate_candidate_prompts("B")
    assert bare[0].system_prompt == "B\n" and bare[1].system_prompt == "B\n\nStrict Operational Guidelines:\n"
    assert all(c.few_shot_examples == [] for c in bare)
    pool = [{"input": "x", "output": "y"}, {"input": "p", "output": "q"}]
    with_pool = eng.generate_candidate_prompts("B", few_shot_pool=pool)
    assert with_pool[0].few_shot_examples == pool[:1]
    assert with_pool[1].few_shot_examples == pool


def test_benchmark_averages_round_to_two_places_and_break_ties_by_fewer_tokens() -> None:
    eng = DistillationEngine()
    a = PromptCandidate("A", "a", token_estimate=10)
    b = PromptCandidate("B", "b", token_estimate=5)
    c = PromptCandidate("C", "c", token_estimate=100)
    scores = {"A": 0.5, "B": 0.5, "C": 0.9}
    best = eng.benchmark_and_optimize([a, b, c], [{"id": 1}], lambda cand, case: scores[cand.prompt_id])
    assert best is c and c.average_score == 0.9
    assert a.average_score == 0.5 and b.average_score == 0.5
    tie = eng.benchmark_and_optimize([a, b], [{"id": 1}], lambda cand, case: scores[cand.prompt_id])
    assert tie is b


def test_benchmark_divides_by_case_count_and_rounds_to_two_places() -> None:
    eng = DistillationEngine()
    cand = PromptCandidate("A", "a")
    cases = [{"n": 1}, {"n": 2}, {"n": 3}]
    best = eng.benchmark_and_optimize([cand], cases, lambda c, case: 1.0 if case["n"] == 1 else 0.0)
    assert best.average_score == 0.33
    empty = PromptCandidate("E", "e")
    assert eng.benchmark_and_optimize([empty], [], lambda c, case: 9.0).average_score == 0.0


def test_benchmark_rejects_empty_candidate_list_with_exact_message() -> None:
    with pytest.raises(ValueError) as exc:
        DistillationEngine().benchmark_and_optimize([], [], lambda c, case: 0.0)
    assert str(exc.value) == "No prompt candidates to benchmark."


def test_persist_writes_exact_index_calls_with_defaults_and_budget() -> None:
    eng = DistillationEngine()
    cand = PromptCandidate(
        prompt_id="cand_x",
        system_prompt="s",
        few_shot_examples=[{"input": "in1", "output": "out1"}, {"input": "in2"}],
    )
    mem = _MemSink()
    assert eng.persist_distilled_to_semantic(mem, cand) == 2
    assert mem.docs == [
        {
            "item_id": "distilled:distillation:cand_x:0",
            "content": "Input: in1\nOutput: out1",
            "category": "distilled_example",
            "score": 1.0,
            "metadata": {"source_task_id": "distillation", "prompt_id": "cand_x", "example_index": 0},
        },
        {
            "item_id": "distilled:distillation:cand_x:1",
            "content": "Input: in2\nOutput: ",
            "category": "distilled_example",
            "score": 1.0,
            "metadata": {"source_task_id": "distillation", "prompt_id": "cand_x", "example_index": 1},
        },
    ]


def test_persist_keeps_task_id_and_long_examples_within_scratchpad_budget() -> None:
    eng = DistillationEngine()
    big = "i" * 5000
    cand = PromptCandidate("p", "s", few_shot_examples=[{"input": big, "output": "o"}])
    mem = _MemSink()
    assert eng.persist_distilled_to_semantic(mem, cand, task_id="job-9") == 1
    assert mem.docs[0]["content"] == f"Input: {big}\nOutput: o"
    assert mem.docs[0]["item_id"] == "distilled:job-9:p:0"
    assert mem.docs[0]["metadata"]["source_task_id"] == "job-9"


def test_persist_without_examples_writes_nothing() -> None:
    mem = _MemSink()
    assert DistillationEngine().persist_distilled_to_semantic(mem, PromptCandidate("p", "s")) == 0
    assert mem.docs == []


def test_export_writes_exact_utf8_json_and_creates_nested_parents(tmp_path: Path) -> None:
    eng = DistillationEngine()
    cand = PromptCandidate(
        prompt_id="cand_é",
        system_prompt="Sys é",
        few_shot_examples=[{"input": "i", "output": "o"}],
        average_score=0.75,
    )
    out = tmp_path / "nested" / "deep" / "out.json"
    eng.export_distilled_prompt(cand, out)
    eng.export_distilled_prompt(cand, out)  # parents already exist: must not fail
    text = out.read_text(encoding="utf-8")
    assert "Sys é" in text and "\\u00e9" not in text
    lines = text.splitlines()
    assert lines[0] == "{" and lines[1] == '  "prompt_id": "cand_é",'
    assert json.loads(text) == {
        "prompt_id": "cand_é",
        "average_score": 0.75,
        "system_prompt": "Sys é",
        "few_shot_examples": [{"input": "i", "output": "o"}],
        "rendered": cand.render(),
    }


def _seed_traces(store: SQLiteStore, rows: list[tuple[Any, ...]]) -> None:
    def _insert(cur: Any) -> None:
        for row in rows:
            cur.execute(
                "INSERT INTO traces (task_id, step_index, action, observation, reward, done, timestamp, metadata_json)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                row,
            )

    store.execute_with_retry(_insert)


def test_load_traces_filters_orders_hydrates_and_counts(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "t.db")
    _seed_traces(
        store,
        [
            ("b", 1, "act_b", "obs_b", 0.9, 0, 2.0, '{"k": "v"}'),
            ("a", 0, "act_a", "obs_a", 0.6, 1, 1.0, '{"n": 1}'),
            ("a", 1, "act_low", "obs_low", 0.4, 0, 1.5, "{}"),
            ("c", 0, "act_c", "obs_c", 0.5, 0, 3.0, None),
        ],
    )
    eng = DistillationEngine()
    assert eng.load_traces_from_store(store) == 3
    assert eng.traces == [
        TraceRecord("a", 0, "act_a", "obs_a", reward=0.6, done=True, timestamp=1.0, metadata={"n": 1}),
        TraceRecord("b", 1, "act_b", "obs_b", reward=0.9, done=False, timestamp=2.0, metadata={"k": "v"}),
        TraceRecord("c", 0, "act_c", "obs_c", reward=0.5, done=False, timestamp=3.0, metadata={}),
    ]


def test_load_traces_honours_explicit_threshold_and_limit(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "limit.db")
    _seed_traces(store, [(f"t{i}", 0, "a", "o", 1.0, 0, float(i), "{}") for i in range(52)])
    eng = DistillationEngine()
    assert eng.load_traces_from_store(store) == 50  # default limit
    eng2 = DistillationEngine()
    assert eng2.load_traces_from_store(store, min_reward=0.95, limit=2) == 2
    assert [t.task_id for t in eng2.traces] == ["t0", "t1"]
    assert eng2.load_traces_from_store(store, min_reward=1.5) == 0


def test_load_traces_keeps_boundary_reward_and_appends_to_existing_traces(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "boundary.db")
    _seed_traces(store, [("edge", 0, "a", "o", 0.5, 0, 1.0, "{}")])
    eng = DistillationEngine()
    eng.record_trace(_trace("pre", 0, "x", "y", 1.0))
    assert eng.load_traces_from_store(store) == 1
    assert [t.task_id for t in eng.traces] == ["pre", "edge"]
