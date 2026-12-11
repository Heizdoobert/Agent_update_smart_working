"""Exact-observable-output tests that kill SchemaCritic / CriticEngine mutants.

The surviving mutants in ``reflection/critic.py`` almost all change an *observable*
field (a diagnostic code/severity/message/fix_recipe, a verdict status/score/
summary, ``raw_artifact``, whether ``context`` is forwarded, or the rounding of
the aggregate score). Asserting the exact field values—not just "REJECT"—kills
them while documenting the contract.
"""

from __future__ import annotations

from typing import Any

from agent_system.core.contracts import (
    CriticReport,
    CriticStatus,
    CriticVerdict,
    DiagnosticItem,
)
from agent_system.reflection.critic import CriticEngine, SchemaCritic

# ── SchemaCritic: invalid JSON branch (exact diagnostic fields) ───────────────


def test_schema_critic_invalid_json_exact_fields() -> None:
    critic = SchemaCritic()
    report = critic.validate("{not json")

    assert report.verdict.status is CriticStatus.REJECT
    assert report.verdict.score == 0.0
    assert report.verdict.summary == "Artifact failed JSON parsing"
    assert report.raw_artifact == "{not json"
    assert len(report.diagnostics) == 1
    d = report.diagnostics[0]
    assert d.code == "INVALID_JSON"
    assert d.severity == "ERROR"
    assert d.fix_recipe == "Format string as valid JSON syntax"
    assert d.message.startswith("Artifact is not valid JSON: ")


# ── SchemaCritic: non-object with required keys (MISSING_KEY branch) ─────────


def test_schema_critic_non_object_exact_fields() -> None:
    critic = SchemaCritic(required_keys=["b", "a"])
    report = critic.validate("42")  # valid JSON, but not an object

    assert report.verdict.status is CriticStatus.REJECT
    assert report.verdict.score == 75.0
    assert report.verdict.summary == "Found 1 schema violations"
    assert len(report.diagnostics) == 1
    d = report.diagnostics[0]
    assert d.code == "MISSING_KEY"
    assert d.severity == "ERROR"
    assert d.fix_recipe == "Provide a JSON object containing all required keys"
    assert "not a JSON object" in d.message
    assert "['a', 'b']" in d.message


# ── SchemaCritic: missing key in a dict (exact message + aggregate score) ─────


def test_schema_critic_missing_key_exact_fields() -> None:
    critic = SchemaCritic(required_keys=["name", "version", "entrypoint"])
    report = critic.validate({"name": "x"})

    assert report.verdict.status is CriticStatus.REJECT
    assert report.verdict.score == 50.0  # 100 - 2*25
    assert report.verdict.summary == "Found 2 schema violations"
    codes = sorted(d.code for d in report.diagnostics)
    assert codes == ["MISSING_KEY", "MISSING_KEY"]
    messages = sorted(d.message for d in report.diagnostics)
    assert messages == ["Missing required key 'entrypoint'", "Missing required key 'version'"]
    for d in report.diagnostics:
        assert d.severity == "ERROR"
    recipes = sorted(d.fix_recipe for d in report.diagnostics)
    assert recipes == ["Add 'entrypoint' to dictionary", "Add 'version' to dictionary"]


def test_schema_critic_perfect_exact_fields() -> None:
    critic = SchemaCritic(required_keys=["name"])
    report = critic.validate({"name": "x"})
    assert report.verdict.status is CriticStatus.PASS
    assert report.verdict.score == 100.0
    assert report.verdict.summary == "Schema validated perfectly"
    assert report.diagnostics == []


# ── CriticEngine: aggregation, thresholds, rounding, context, suggestions ────


class _StubCritic:
    """Configurable critic that records the context it received."""

    def __init__(self, *, score: float, severity: str | None = None,
                 code: str = "X", recipe: str | None = "do it") -> None:
        self._score = score
        self._severity = severity
        self._code = code
        self._recipe = recipe
        self.seen_context: Any = "unset"

    def validate(self, artifact: Any, context: dict[str, Any] | None = None) -> CriticReport:
        self.seen_context = context
        diagnostics = []
        if self._severity is not None:
            diagnostics = [DiagnosticItem(
                code=self._code, message=f"m {self._code}",
                severity=self._severity, fix_recipe=self._recipe,
            )]
        return CriticReport(
            verdict=CriticVerdict(status=CriticStatus.PASS, score=self._score, summary="s"),
            diagnostics=diagnostics,
            raw_artifact=str(artifact),
        )


def test_critic_engine_no_critics_exact_fields() -> None:
    report = CriticEngine().evaluate({"x": 1})
    assert report.verdict.status is CriticStatus.PASS
    assert report.verdict.score == 100.0
    assert report.verdict.summary == "No critics registered; passed by default"
    assert report.raw_artifact == str({"x": 1})
    assert "critics" not in "".join(report.suggestions) or report.suggestions == []


def test_critic_engine_forwards_context_and_builds_suggestions() -> None:
    c = _StubCritic(score=90.0, severity="WARNING", code="W", recipe="fix it")
    engine = CriticEngine([c])
    ctx = {"k": "v"}
    report = engine.evaluate({"a": 1}, context=ctx)

    assert c.seen_context is ctx  # context forwarded (kills context=None/omitted)
    assert report.suggestions == ["[W] m W -> Suggested fix: fix it"]
    assert report.raw_artifact == str({"a": 1})
    assert report.verdict.status is CriticStatus.PASS


def test_critic_engine_threshold_boundary_at_80() -> None:
    # avg exactly 80.0 with no ERROR -> PASS (kills ``>= 80`` -> ``> 80`` / ``>= 81``).
    report = CriticEngine([_StubCritic(score=80.0, severity="WARNING")]).evaluate("x")
    assert report.verdict.score == 80.0
    assert report.verdict.status is CriticStatus.PASS


def test_critic_engine_error_forces_reject_even_with_high_score() -> None:
    report = CriticEngine([_StubCritic(score=100.0, severity="ERROR")]).evaluate("x")
    assert report.verdict.status is CriticStatus.REJECT


def test_critic_engine_rounds_score_to_two_places() -> None:
    # 66.6666 -> round(.,2)=66.67; round(.,3)=66.667; round-no-ndigits=67.
    report = CriticEngine([_StubCritic(score=66.6666)]).evaluate("x")
    assert report.verdict.score == 66.67
    assert "66.7/100" in report.verdict.summary


def test_critic_engine_summary_and_raw_artifact_exact() -> None:
    report = CriticEngine([_StubCritic(score=90.0)]).evaluate(123)
    assert report.raw_artifact == "123"
    assert report.verdict.summary == (
        "Aggregated evaluation across 1 critics: PASS (Score: 90.0/100)"
    )
