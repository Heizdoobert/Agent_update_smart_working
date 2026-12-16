"""Exact-output killers for reflection.reflector (mutation round 4).

Each test pins one behaviour that a surviving mutant at baseline changed.
Collaborators (critic, semantic and episodic sinks, custom patcher) are
scripted doubles so that every score, diagnostic and artifact sequence is
explicit. The reflector itself is never mocked.

Tests labelled "CURRENT BEHAVIOUR" pin behaviour that is coded but not
documented as a contract. Survivors that are equivalent, or killable only by
inputs outside the contract, are triaged in docs/reports/reflector_triage_r4.md.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from typing import Any

import pytest

from agent_system.core.contracts import (
    CriticReport,
    CriticStatus,
    CriticVerdict,
    DiagnosticItem,
)
from agent_system.core.truncator import ContextBudget
from agent_system.reflection.critic import CriticEngine
from agent_system.reflection.reflector import (
    SelfReflector,
    _build_insight,
    _issue_key_from_report,
)

# ── helpers ───────────────────────────────────────────────────────────────


def diag(
    code: str,
    severity: str = "ERROR",
    line: int | None = None,
    column: int | None = None,
    fix_recipe: str | None = None,
) -> DiagnosticItem:
    return DiagnosticItem(
        code=code,
        message=f"{code} message",
        severity=severity,
        line=line,
        column=column,
        fix_recipe=fix_recipe,
    )


def report(
    score: float,
    *diags: DiagnosticItem,
    suggestions: tuple[str, ...] = (),
) -> CriticReport:
    """Build a report whose status follows the engine rule (score>=80, no ERROR)."""
    has_error = any(d.severity == "ERROR" for d in diags)
    status = CriticStatus.PASS if score >= 80.0 and not has_error else CriticStatus.REJECT
    return CriticReport(
        verdict=CriticVerdict(status=status, score=score, summary="scripted"),
        diagnostics=list(diags),
        suggestions=list(suggestions),
    )


class ScriptedCritic(CriticEngine):
    """Critic double: returns scripted reports per artifact and records each call.

    A per-artifact queue is consumed in order; the last entry repeats.
    Unscripted artifacts raise KeyError so a mutant that evaluates an
    unexpected artifact fails loudly.
    """

    def __init__(self, script: dict[str, list[CriticReport]]) -> None:
        super().__init__([])
        self._script = {k: list(v) for k, v in script.items()}
        self.calls: list[tuple[str, dict[str, Any] | None]] = []

    def evaluate(self, artifact: Any, context: dict[str, Any] | None = None) -> CriticReport:
        self.calls.append((artifact, context))
        queue = self._script[artifact]
        return queue.pop(0) if len(queue) > 1 else queue[0]


def patch_map(mapping: dict[str, str]) -> Callable[[str, list[DiagnosticItem]], str]:
    return lambda artifact, _diags: mapping.get(artifact, artifact)


class RecordingSemantic:
    def __init__(self) -> None:
        self.documents: list[dict[str, Any]] = []

    def index_document(
        self,
        item_id: str,
        content: str,
        category: str = "general",
        score: float = 1.0,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self.documents.append(
            {"item_id": item_id, "content": content, "category": category, "metadata": metadata}
        )


class RecordingEpisodic:
    def __init__(self) -> None:
        self.recipes: list[dict[str, Any]] = []

    def record_recipe(self, issue_key: str, recipe: str, tags: list[str] | None = None) -> None:
        self.recipes.append({"issue_key": issue_key, "recipe": recipe, "tags": tags})


def _reflector(
    critic: CriticEngine,
    **kwargs: Any,
) -> SelfReflector:
    return SelfReflector(critic, **kwargs)


# ── _issue_key_from_report ────────────────────────────────────────────────


def test_issue_key_prefers_error_with_code_over_earlier_warning() -> None:
    r = report(70, diag("W1", "WARNING"), diag("E1", "ERROR"))
    assert _issue_key_from_report(r) == "E1"


def test_issue_key_skips_error_without_code_and_takes_next_error_code() -> None:
    # Sorted ERROR-first: the empty-code ERROR is skipped, E2 is returned.
    r = report(40, diag("", "ERROR"), diag("E2", "ERROR"))
    assert _issue_key_from_report(r) == "E2"


def test_issue_key_fallback_returns_first_ordered_code_current_behaviour() -> None:
    # CURRENT BEHAVIOUR: with no ERROR carrying a code, the first ordered
    # diagnostic's code is returned, even when that code is empty.
    r = report(90, diag("W1", "WARNING"), diag("", "ERROR"))
    assert _issue_key_from_report(r) == ""


def test_issue_key_warning_only_report_returns_first_warning_code() -> None:
    r = report(90, diag("W1", "WARNING"), diag("W2", "WARNING"))
    assert _issue_key_from_report(r) == "W1"


def test_issue_key_none_without_diagnostics() -> None:
    assert _issue_key_from_report(report(100)) is None


# ── _build_insight ────────────────────────────────────────────────────────


def test_build_insight_exact_pass_text_with_caps_and_arrows() -> None:
    diags = [
        diag("C1", "ERROR", fix_recipe="f1"),
        diag("C2", "WARNING"),
        diag("C3", "ERROR"),
        diag("C4", "ERROR"),
        diag("C5", "ERROR"),
        diag("C6", "ERROR"),  # sixth diagnostic is dropped (cap is 5)
    ]
    r = report(70, *diags, suggestions=("s1", "s2", "s3", "s4"))  # cap is 3
    assert _build_insight(r, success=True, message="ok") == (
        "outcome=PASS; ok"
        " | ERROR:C1 - C1 message -> f1"
        " | WARNING:C2 - C2 message"
        " | ERROR:C3 - C3 message"
        " | ERROR:C4 - C4 message"
        " | ERROR:C5 - C5 message"
        " | suggestion: s1 | suggestion: s2 | suggestion: s3"
    )


def test_build_insight_fail_outcome_for_unsuccessful_run() -> None:
    assert _build_insight(report(60), success=False, message="bad") == "outcome=FAIL; bad"


# ── __init__ clamp ────────────────────────────────────────────────────────


def test_default_max_iterations_is_three() -> None:
    assert _reflector(ScriptedCritic({})).max_iterations == 3


def test_max_iterations_is_clamped_to_one_through_five() -> None:
    assert _reflector(ScriptedCritic({}), max_iterations=10).max_iterations == 5
    assert _reflector(ScriptedCritic({}), max_iterations=5).max_iterations == 5
    assert _reflector(ScriptedCritic({}), max_iterations=0).max_iterations == 1


# ── _record_insight ───────────────────────────────────────────────────────


def test_record_insight_persists_exact_document_and_linkage() -> None:
    sem = RecordingSemantic()
    refl = _reflector(ScriptedCritic({}), semantic=sem, task_id="T1")
    r = report(70, diag("E1", "ERROR", line=3, fix_recipe="fix it"))

    insight_id = refl._record_insight(r, success=True, message="done")

    content = "outcome=PASS; done | ERROR:E1 - E1 message -> fix it"
    expected_id = "reflect-" + hashlib.sha256(content.encode("utf-8")).hexdigest()[:10]
    assert insight_id == expected_id
    assert sem.documents == [
        {
            "item_id": expected_id,
            "content": content,
            "category": "reflections",
            "metadata": {
                "task_id": "T1",
                "source_task_id": "T1",
                "source_issue_key": "E1",
            },
        }
    ]


def test_record_insight_prefers_configured_issue_key() -> None:
    sem = RecordingSemantic()
    refl = _reflector(ScriptedCritic({}), semantic=sem, issue_key="K")
    refl._record_insight(report(70, diag("E1")), success=False, message="m")
    assert sem.documents[0]["metadata"]["source_issue_key"] == "K"


def test_record_insight_without_sink_is_noop() -> None:
    refl = _reflector(ScriptedCritic({}))
    assert refl._record_insight(report(70, diag("E1")), success=False, message="m") is None


def test_record_insight_content_is_clamped_to_insight_budget() -> None:
    sem = RecordingSemantic()
    refl = _reflector(ScriptedCritic({}), semantic=sem)
    long_message = "x" * 400
    refl._record_insight(
        report(70, DiagnosticItem(code="E1", message=long_message, severity="ERROR")),
        success=False,
        message="m",
    )
    content = sem.documents[0]["content"]
    assert len(content) == 200
    assert content.endswith("\n... [TRUNCATED]")


def test_record_insight_honours_configured_insight_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    # The clamp must follow ContextBudget.INSIGHT_MAX_CHARS (the documented,
    # named budget), not a hard-coded default. Lowering the budget makes the
    # two diverge: the stored insight must be cut to exactly 40 characters.
    monkeypatch.setattr(ContextBudget, "INSIGHT_MAX_CHARS", 40)
    sem = RecordingSemantic()
    refl = _reflector(ScriptedCritic({}), semantic=sem)
    long_message = "y" * 60
    refl._record_insight(
        report(70, DiagnosticItem(code="E1", message=long_message, severity="ERROR")),
        success=False,
        message="m",
    )
    content = sem.documents[0]["content"]
    assert len(content) == 40
    # 40 - len("\n... [TRUNCATED]") == 24 characters of insight text survive.
    assert content == ("outcome=FAIL; m | ERROR:E1 - " + long_message)[:24] + "\n... [TRUNCATED]"


# ── _record_recovery_recipe ───────────────────────────────────────────────


def test_recovery_recipe_exact_text_for_two_fixed_codes() -> None:
    epi = RecordingEpisodic()
    refl = _reflector(ScriptedCritic({}), episodic=epi)
    initial = report(60, diag("A", line=1), diag("B", line=2))

    key = refl._record_recovery_recipe(initial, report(95))

    assert key == "A"
    assert epi.recipes == [
        {
            "issue_key": "A",
            "recipe": "Auto-reflection recovery: A (line 1); B (line 2) -> patched: A, B; outcome=PASS",
            "tags": ["auto_reflect", "A"],
        }
    ]


def test_recovery_recipe_lists_only_first_three_diagnostics() -> None:
    epi = RecordingEpisodic()
    refl = _reflector(ScriptedCritic({}), episodic=epi)
    initial = report(
        60,
        diag("A", line=1),
        diag("B", line=2),
        diag("C", line=3),
        diag("D", line=4),
    )

    refl._record_recovery_recipe(initial, report(95))

    # The "patched" list still names every cleared code (all four).
    assert epi.recipes[0]["recipe"] == (
        "Auto-reflection recovery: A (line 1); B (line 2); C (line 3)"
        " -> patched: A, B, C, D; outcome=PASS"
    )


def test_recovery_recipe_reports_only_codes_actually_cleared() -> None:
    epi = RecordingEpisodic()
    refl = _reflector(ScriptedCritic({}), episodic=epi)
    initial = report(60, diag("A", line=1), diag("B", line=2))
    # A still present (as a WARNING) in the final report, so only B was cleared.
    final = report(90, diag("A", "WARNING", line=1))

    refl._record_recovery_recipe(initial, final)

    assert epi.recipes[0]["recipe"] == (
        "Auto-reflection recovery: A (line 1); B (line 2) -> patched: B; outcome=PASS"
    )


def test_recovery_recipe_falls_back_to_initial_codes_when_none_cleared() -> None:
    epi = RecordingEpisodic()
    refl = _reflector(ScriptedCritic({}), episodic=epi)
    initial = report(60, diag("A", line=1))
    final = report(90, diag("A", "WARNING", line=1))

    refl._record_recovery_recipe(initial, final)

    assert epi.recipes[0]["recipe"] == (
        "Auto-reflection recovery: A (line 1) -> patched: A; outcome=PASS"
    )


def test_recovery_recipe_is_truncated_at_4096_bytes() -> None:
    # Recipe length is 4097 bytes: one byte over the documented 4096 limit.
    # 63 + 2*2017 = 4097 (fixed text plus the code twice, "line 10" tag).
    code = "C" * 2017
    full = f"Auto-reflection recovery: {code} (line 10) -> patched: {code}; outcome=PASS"
    assert len(full) == 4097

    epi = RecordingEpisodic()
    refl = _reflector(ScriptedCritic({}), episodic=epi)
    refl._record_recovery_recipe(report(60, diag(code, line=10)), report(95))

    # Byte budget 4096 minus the 16-byte marker leaves 4080 bytes of text.
    assert epi.recipes[0]["recipe"] == full[:4080] + "\n... [TRUNCATED]"
    assert len(epi.recipes[0]["recipe"].encode("utf-8")) == 4096


def test_recovery_recipe_is_not_truncated_below_4096_bytes() -> None:
    # 3088 bytes: above the 3072 default budget but within the 4096 recipe budget.
    a, b, c = "A" * 500, "B" * 500, "C" * 500
    full = (
        "Auto-reflection recovery: "
        f"{a} (line 1); {b} (line 2); {c} (line 3)"
        f" -> patched: {a}, {b}, {c}; outcome=PASS"
    )
    assert 3072 < len(full) <= 4096

    epi = RecordingEpisodic()
    refl = _reflector(ScriptedCritic({}), episodic=epi)
    refl._record_recovery_recipe(
        report(60, diag(a, line=1), diag(b, line=2), diag(c, line=3)),
        report(95),
    )

    assert epi.recipes[0]["recipe"] == full


def test_recovery_recipe_none_when_initial_passed() -> None:
    epi = RecordingEpisodic()
    refl = _reflector(ScriptedCritic({}), episodic=epi)
    assert refl._record_recovery_recipe(report(95), report(95)) is None
    assert epi.recipes == []


def test_recovery_recipe_none_without_any_issue_key() -> None:
    epi = RecordingEpisodic()
    refl = _reflector(ScriptedCritic({}), episodic=epi)
    assert refl._record_recovery_recipe(report(60), report(95)) is None
    assert epi.recipes == []


def test_recovery_recipe_dedupes_auto_reflect_tag() -> None:
    epi = RecordingEpisodic()
    refl = _reflector(ScriptedCritic({}), episodic=epi, issue_key="auto_reflect")
    refl._record_recovery_recipe(report(60, diag("A", line=1)), report(95))
    assert epi.recipes[0]["tags"] == ["auto_reflect"]


# ── _finalize ─────────────────────────────────────────────────────────────


def test_finalize_without_history_has_no_insight_current_behaviour() -> None:
    # CURRENT BEHAVIOUR: an empty history has no base report, so no insight is
    # stored and the terminal result is not marked as recipe-recorded.
    sem = RecordingSemantic()
    refl = _reflector(ScriptedCritic({}), semantic=sem)

    res = refl._finalize(
        success=False,
        artifact="A",
        iterations=0,
        history=[],
        patched_any=True,
        message="m",
    )

    assert res.insight_id is None
    assert res.recipe_recorded is False
    assert res.final_artifact == "A"
    assert sem.documents == []


def test_finalize_failure_distills_last_report() -> None:
    sem = RecordingSemantic()
    refl = _reflector(ScriptedCritic({}), semantic=sem)
    r1 = report(60, diag("A", line=1))
    r2 = report(60, diag("B", line=2))

    refl._finalize(
        success=False,
        artifact="B",
        iterations=2,
        history=[r1, r2],
        patched_any=True,
        message="m",
    )

    assert [d["content"] for d in sem.documents] == ["outcome=FAIL; m | ERROR:B - B message"]
    assert sem.documents[0]["metadata"]["source_issue_key"] == "B"


def test_finalize_success_after_patch_distills_first_failing_report() -> None:
    sem = RecordingSemantic()
    refl = _reflector(ScriptedCritic({}), semantic=sem)
    r1 = report(60, diag("A", line=1))
    r2 = report(95)

    refl._finalize(
        success=True,
        artifact="B",
        iterations=2,
        history=[r1, r2],
        patched_any=True,
        message="m",
    )

    assert [d["content"] for d in sem.documents] == ["outcome=PASS; m | ERROR:A - A message"]
    assert sem.documents[0]["metadata"]["source_issue_key"] == "A"


def test_finalize_success_without_failing_start_distills_last_report() -> None:
    sem = RecordingSemantic()
    refl = _reflector(ScriptedCritic({}), semantic=sem)

    refl._finalize(
        success=True,
        artifact="A",
        iterations=1,
        history=[report(95)],
        patched_any=True,
        message="m",
    )

    assert [d["content"] for d in sem.documents] == ["outcome=PASS; m"]
    assert sem.documents[0]["metadata"]["source_issue_key"] is None


# ── reflect_and_patch / _reflect: context forwarding ─────────────────────


def test_context_is_forwarded_to_every_evaluation() -> None:
    critic = ScriptedCritic({"A": [report(60, diag("E1", line=1))], "B": [report(95)]})
    refl = _reflector(critic, custom_patcher=patch_map({"A": "B"}))
    ctx = {"language": "python"}

    res = refl.reflect_and_patch("A", context=ctx)

    assert res.success is True
    assert critic.calls == [("A", ctx), ("B", ctx), ("B", ctx)]


# ── _reflect: terminal results ────────────────────────────────────────────


def test_clean_artifact_passes_with_exact_result() -> None:
    critic = ScriptedCritic({"A": [report(95.0)]})
    res = _reflector(critic).reflect_and_patch("A")

    assert res.success is True
    assert res.iterations == 1
    assert res.patched is False
    assert res.recipe_recorded is False
    assert res.message == "Achieved passing compliance score (95.0/100) on iteration 1."


def test_recovered_artifact_records_recipe_and_flags_it() -> None:
    epi = RecordingEpisodic()
    critic = ScriptedCritic({"A": [report(60, diag("FORBIDDEN_IMPORT", line=1))], "B": [report(95)]})
    refl = _reflector(critic, custom_patcher=patch_map({"A": "B"}), episodic=epi)

    res = refl.reflect_and_patch("A")

    assert res.success is True
    assert res.iterations == 2
    assert res.patched is True
    assert res.recipe_recorded is True
    assert epi.recipes[0]["recipe"] == (
        "Auto-reflection recovery: FORBIDDEN_IMPORT (line 1)"
        " -> patched: FORBIDDEN_IMPORT; outcome=PASS"
    )


def test_unresolvable_diagnostics_exact_message() -> None:
    critic = ScriptedCritic({"A": [report(60, diag("E1", line=1))]})
    res = _reflector(critic).reflect_and_patch("A")

    assert res.success is False
    assert res.final_artifact == "A"
    assert res.iterations == 1
    assert len(res.history) == 1
    assert res.patched is False
    assert res.message == (
        "Unresolvable diagnostics: deterministic patcher cannot fix remaining violations."
    )


def test_max_iterations_exhaustion_bounds_evaluations_exactly() -> None:
    # Three distinct artifacts with the same single error: no oscillation, so the
    # loop must stop at the bound. Evaluations: A, B(next), B, C(next), C.
    # The mutant with an off-by-one bound would also evaluate D.
    same = report(60, diag("E1", line=1))
    critic = ScriptedCritic({"A": [same], "B": [same], "C": [same], "D": [same]})
    refl = _reflector(
        critic,
        custom_patcher=patch_map({"A": "B", "B": "C", "C": "D"}),
        max_iterations=3,
    )

    res = refl.reflect_and_patch("A")

    assert [artifact for artifact, _ in critic.calls] == ["A", "B", "B", "C", "C"]
    assert res.success is False
    assert res.final_artifact == "A"
    assert res.iterations == 3
    assert len(res.history) == 3
    assert res.patched is True  # patcher changed the text on some iteration; net-zero result still counts as patched
    assert res.message == "Max iteration limit (3) reached without achieving pass score."


def test_no_improvement_keeps_earlier_best_on_max_iterations() -> None:
    # B is not regressed but is not better (same score, more errors): best stays A.
    critic = ScriptedCritic(
        {
            "A": [report(60, diag("E1", line=1))],
            "B": [report(60, diag("E1", line=1), diag("E2", line=2))],
        }
    )
    refl = _reflector(critic, custom_patcher=patch_map({"A": "B"}), max_iterations=2)

    res = refl.reflect_and_patch("A")

    assert res.final_artifact == "A"
    assert res.iterations == 2
    assert len(res.history) == 2
    assert res.patched is True  # patcher changed the text on some iteration; net-zero result still counts as patched
    assert res.message == "Max iteration limit (2) reached without achieving pass score."


def test_improvement_becomes_best_artifact() -> None:
    critic = ScriptedCritic(
        {
            "A": [report(60, diag("E1", line=1), diag("E2", line=2))],
            "B": [report(70, diag("E1", line=1))],
        }
    )
    refl = _reflector(critic, custom_patcher=patch_map({"A": "B"}), max_iterations=2)

    res = refl.reflect_and_patch("A")

    assert res.final_artifact == "B"
    assert res.message == "Max iteration limit (2) reached without achieving pass score."


# ── _reflect: best-report tie-break (_better) ─────────────────────────────


def test_equal_score_fewer_errors_replaces_best() -> None:
    critic = ScriptedCritic(
        {
            "A": [report(60, diag("E1", line=1), diag("E2", line=2))],
            # Two WARNINGs make the non-ERROR count differ from the ERROR count.
            "B": [
                report(
                    60,
                    diag("E3", line=1),
                    diag("W1", "WARNING", line=2),
                    diag("W2", "WARNING", line=3),
                )
            ],
        }
    )
    refl = _reflector(critic, custom_patcher=patch_map({"A": "B"}), max_iterations=2)

    res = refl.reflect_and_patch("A")

    assert res.final_artifact == "B"


def test_equal_score_equal_errors_keeps_earlier_best() -> None:
    critic = ScriptedCritic(
        {
            "A": [report(60, diag("E1", line=1))],
            "B": [report(60, diag("E2", line=1))],
        }
    )
    refl = _reflector(critic, custom_patcher=patch_map({"A": "B"}), max_iterations=2)

    res = refl.reflect_and_patch("A")

    assert res.final_artifact == "A"


def test_equal_score_more_errors_never_replaces_best() -> None:
    critic = ScriptedCritic(
        {
            "A": [report(60, diag("E1", line=1))],
            "B": [report(60, diag("E2", line=1), diag("E3", line=2), diag("E4", line=3))],
        }
    )
    refl = _reflector(critic, custom_patcher=patch_map({"A": "B"}), max_iterations=2)

    res = refl.reflect_and_patch("A")

    assert res.final_artifact == "A"


# ── _reflect: Monotonic Score Guard (syntax regression) ───────────────────


def test_new_syntax_error_rolls_back_with_exact_result() -> None:
    critic = ScriptedCritic(
        {
            "A": [report(70, diag("FORBIDDEN_IMPORT", line=1))],
            "B": [report(70, diag("PYTHON_SYNTAX_ERROR", line=1))],
        }
    )
    refl = _reflector(critic, custom_patcher=patch_map({"A": "B"}), max_iterations=3)

    res = refl.reflect_and_patch("A")

    assert res.success is False
    assert res.final_artifact == "A"
    assert res.iterations == 1
    assert len(res.history) == 1
    assert res.patched is False
    assert res.message == (
        "Monotonic Score Guard rollback (new PYTHON_SYNTAX_ERROR introduced);"
        " restored best artifact."
    )


def test_syntax_error_already_in_best_is_not_a_regression() -> None:
    critic = ScriptedCritic(
        {
            "A": [report(70, diag("PYTHON_SYNTAX_ERROR", line=1))],
            "B": [report(70, diag("PYTHON_SYNTAX_ERROR", line=2))],
        }
    )
    refl = _reflector(critic, custom_patcher=patch_map({"A": "B"}), max_iterations=2)

    res = refl.reflect_and_patch("A")

    assert res.final_artifact == "A"
    assert res.iterations == 2
    assert res.patched is True  # patcher changed the text on some iteration; net-zero result still counts as patched
    assert res.message == "Max iteration limit (2) reached without achieving pass score."


# ── _reflect: oscillation and signatures ──────────────────────────────────


def test_oscillation_returns_best_when_current_differs() -> None:
    critic = ScriptedCritic(
        {
            "A": [report(60, diag("E1", line=1), diag("E2", line=2))],
            "B": [report(60, diag("E1", line=1))],
        }
    )
    refl = _reflector(
        critic,
        custom_patcher=patch_map({"A": "B", "B": "A"}),
        max_iterations=3,
    )

    res = refl.reflect_and_patch("A")

    # B became best (fewer errors). The loop returns to A, which recurs with the
    # same signature, so the oscillation branch returns the best artifact B.
    assert res.success is False
    assert res.final_artifact == "B"
    assert res.iterations == 3
    assert len(res.history) == 3
    assert res.patched is True
    assert res.message == (
        "Oscillation detected: conflicting rule corrections produced recurring state."
    )


def test_same_content_with_unchanged_diagnostics_is_not_oscillation_when_content_differs() -> None:
    # A2 differs from A in content but has the same diagnostics. Content must
    # be part of the signature, so this is not reported as an oscillation.
    critic = ScriptedCritic(
        {
            "A": [report(70, diag("E1", line=1))],
            "A2": [report(70, diag("E1", line=1))],
        }
    )
    refl = _reflector(critic, custom_patcher=patch_map({"A": "A2"}), max_iterations=2)

    res = refl.reflect_and_patch("A")

    assert res.final_artifact == "A"
    assert res.message == "Max iteration limit (2) reached without achieving pass score."


def test_same_artifact_with_different_diagnostics_is_not_oscillation_current_behaviour() -> None:
    # CURRENT BEHAVIOUR: the state signature combines content and diagnostics.
    # The same artifact re-evaluated with different diagnostics is a new state.
    critic = ScriptedCritic(
        {
            "A": [report(70, diag("E1", line=1)), report(70, diag("E2", line=2))],
            "B": [report(70, diag("E7", line=1))],
        }
    )
    refl = _reflector(critic, custom_patcher=patch_map({"A": "B", "B": "A"}), max_iterations=3)

    res = refl.reflect_and_patch("A")

    assert res.final_artifact == "A"
    assert res.iterations == 3
    assert res.message == "Max iteration limit (3) reached without achieving pass score."


def test_oscillation_signature_width_is_twelve_hex_chars_current_behaviour() -> None:
    # CURRENT BEHAVIOUR: oscillation signature width is 12 hex chars. These two
    # artifacts have SHA-256 hex prefixes that agree on the first 12 characters
    # (7992bfc967eb) and differ at the 13th (4 vs b). Equal 12-char prefixes plus
    # equal diagnostics make the signature repeat at iteration 2.
    art_a = "4312b7a9a9ef"
    art_b = "093fd17ac563"
    assert hashlib.sha256(art_a.encode("utf-8")).hexdigest()[:12] == "7992bfc967eb"
    assert hashlib.sha256(art_b.encode("utf-8")).hexdigest()[:12] == "7992bfc967eb"
    assert hashlib.sha256(art_a.encode("utf-8")).hexdigest()[12] != (
        hashlib.sha256(art_b.encode("utf-8")).hexdigest()[12]
    )
    critic = ScriptedCritic(
        {
            art_a: [report(60, diag("E1", line=1))],
            art_b: [report(60, diag("E1", line=1))],
        }
    )
    refl = _reflector(critic, custom_patcher=patch_map({art_a: art_b}), max_iterations=3)

    res = refl.reflect_and_patch(art_a)

    assert res.success is False
    assert res.iterations == 2
    assert res.final_artifact == art_a
    assert res.message == (
        "Oscillation detected: conflicting rule corrections produced recurring state."
    )


def test_diag_signature_is_injective_for_pipe_in_code() -> None:
    # Diagnostic sets {code "x:1|y", line 2} and {"x" line 1, "y" line 2} used to
    # join to the same "x:1|y:2" string. Same artifact content on iteration 1 and
    # iteration 3 then looked like an oscillation. They are distinct states.
    critic = ScriptedCritic(
        {
            "A": [
                report(60, diag("x:1|y", line=2)),
                report(60, diag("x", line=1), diag("y", line=2)),
            ],
            "B": [report(60, diag("Z", line=9))],
        }
    )
    refl = _reflector(critic, custom_patcher=patch_map({"A": "B", "B": "A"}), max_iterations=3)

    res = refl.reflect_and_patch("A")

    assert res.message == "Max iteration limit (3) reached without achieving pass score."
    assert res.iterations == 3


# ── _apply_fixes: deterministic fix recipes ───────────────────────────────


def _fixer() -> SelfReflector:
    return _reflector(ScriptedCritic({}))


def test_forbidden_import_on_first_line_is_commented_out() -> None:
    out = _fixer()._apply_fixes("import pdb\nx = 1", [diag("FORBIDDEN_IMPORT", line=1)])
    assert out == "# [Self-Reflection: removed forbidden import] # import pdb\nx = 1"


def test_forbidden_import_with_out_of_range_line_is_ignored() -> None:
    out = _fixer()._apply_fixes("import pdb", [diag("FORBIDDEN_IMPORT", line=2)])
    assert out == "import pdb"


def test_forbidden_call_with_out_of_range_line_is_ignored() -> None:
    out = _fixer()._apply_fixes("x = 1", [diag("FORBIDDEN_CALL", line=2)])
    assert out == "x = 1"


def test_forbidden_call_eval_is_replaced_with_none() -> None:
    out = _fixer()._apply_fixes("def f(x):\n    return eval(x)", [diag("FORBIDDEN_CALL", line=2)])
    assert out == "def f(x):\n    return None"


def test_forbidden_call_breakpoint_is_replaced_with_none() -> None:
    out = _fixer()._apply_fixes("breakpoint()", [diag("FORBIDDEN_CALL", line=1)])
    assert out == "None"


def test_forbidden_call_builtins_attribute_is_replaced_with_none() -> None:
    out = _fixer()._apply_fixes("x = builtins.exec(code)", [diag("FORBIDDEN_CALL", line=1)])
    assert out == "x = None"


def test_forbidden_call_getattr_builtins_lookup_is_replaced_with_none() -> None:
    out = _fixer()._apply_fixes(
        "    res = getattr(builtins, 'eval')(payload)",
        [diag("FORBIDDEN_CALL", line=1)],
    )
    assert out == "    res = None"


def test_forbidden_call_getattr_with_double_quotes_is_replaced_with_none() -> None:
    out = _fixer()._apply_fixes(
        'x = getattr(__builtins__, "breakpoint")()',
        [diag("FORBIDDEN_CALL", line=1)],
    )
    assert out == "x = None"


def test_forbidden_call_on_ordinary_getattr_is_left_alone() -> None:
    line = "x = getattr(obj, 'eval')(payload)"
    out = _fixer()._apply_fixes(line, [diag("FORBIDDEN_CALL", line=1)])
    assert out == line


def test_missing_return_type_appends_any_annotation() -> None:
    out = _fixer()._apply_fixes(
        "def f(x: int):",
        [diag("MISSING_RETURN_TYPE", "WARNING", line=1)],
    )
    assert out == "def f(x: int) -> Any:"


def test_missing_return_type_tolerates_trailing_spaces() -> None:
    out = _fixer()._apply_fixes(
        "def f(x: int):   ",
        [diag("MISSING_RETURN_TYPE", "WARNING", line=1)],
    )
    assert out == "def f(x: int) -> Any:"


def test_missing_return_type_keeps_indentation() -> None:
    out = _fixer()._apply_fixes(
        "class C:\n    def m(self):\n        return 1",
        [diag("MISSING_RETURN_TYPE", "WARNING", line=2)],
    )
    assert out == "class C:\n    def m(self) -> Any:\n        return 1"


def test_missing_return_type_first_line_is_fixed() -> None:
    out = _fixer()._apply_fixes("def f():", [diag("MISSING_RETURN_TYPE", "WARNING", line=1)])
    assert out == "def f() -> Any:"


def test_missing_return_type_out_of_range_is_ignored() -> None:
    out = _fixer()._apply_fixes("def f():", [diag("MISSING_RETURN_TYPE", "WARNING", line=2)])
    assert out == "def f():"


def test_bare_except_with_column_anchor_replaces_keyword_only() -> None:
    out = _fixer()._apply_fixes(
        "try:\n    x()\n    except:\n        pass",
        [diag("BARE_EXCEPT", line=3, column=4)],
    )
    assert out == "try:\n    x()\n    except Exception:\n        pass"


def test_bare_except_anchor_preserves_space_before_colon_current_behaviour() -> None:
    # CURRENT BEHAVIOUR: a trusted column anchors the replacement to the
    # keyword, so the original spacing before the colon is preserved.
    out = _fixer()._apply_fixes("    except :", [diag("BARE_EXCEPT", line=1, column=4)])
    assert out == "    except Exception :"


def test_bare_except_column_zero_is_trusted_current_behaviour() -> None:
    out = _fixer()._apply_fixes("except :", [diag("BARE_EXCEPT", line=1, column=0)])
    assert out == "except Exception :"


def test_bare_except_negative_column_is_untrusted_and_falls_back() -> None:
    # CURRENT BEHAVIOUR: a negative column is not a trustworthy anchor; the
    # colon-only fallback match is used instead.
    out = _fixer()._apply_fixes("except :", [diag("BARE_EXCEPT", line=1, column=-8)])
    assert out == "except Exception:"


def test_bare_except_without_column_uses_first_colon_match_only() -> None:
    out = _fixer()._apply_fixes(
        "    except:  # note except: catches all",
        [diag("BARE_EXCEPT", line=1, column=None)],
    )
    assert out == "    except Exception:  # note except: catches all"


def test_bare_except_on_first_line_is_fixed() -> None:
    out = _fixer()._apply_fixes("except:", [diag("BARE_EXCEPT", line=1, column=0)])
    assert out == "except Exception:"


def test_bare_except_out_of_range_line_is_ignored() -> None:
    out = _fixer()._apply_fixes("except:", [diag("BARE_EXCEPT", line=2, column=0)])
    assert out == "except:"


def test_unknown_code_on_a_line_with_except_text_is_not_rewritten() -> None:
    out = _fixer()._apply_fixes("    except:", [diag("SOME_OTHER_RULE", line=1)])
    assert out == "    except:"


def test_oscillation_without_net_change_reports_patched_attempt() -> None:
    # A -> B -> A: equal scores, so no candidate is better and best stays A. The
    # oscillation guard returns A, which is byte-identical to the input, so the
    # result still reports patched: main semantics (a patch iteration ran).
    critic = ScriptedCritic(
        {
            "A": [report(60, diag("E1", line=1))],
            "B": [report(60, diag("E1", line=1))],
        }
    )
    refl = _reflector(critic, custom_patcher=patch_map({"A": "B", "B": "A"}), max_iterations=3)

    res = refl.reflect_and_patch("A")

    assert res.success is False
    assert res.final_artifact == "A"
    assert res.message == "Oscillation detected: conflicting rule corrections produced recurring state."
    assert res.patched is True
