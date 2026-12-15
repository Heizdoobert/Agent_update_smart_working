"""Observable-behavior killers for ``CriticReport.is_passed`` (Gate 2, ``core/contracts.py``).

``is_passed`` is ``status == PASS and score >= 80.0``. These tests pin the status
check, the inclusive 80.0 threshold and the value just below it. Pure in-process.

Note: mutmut 3.10 skips ``@property`` functions, so the real module yields zero
mutants. The Gate 2 measurement therefore uses a disposable proxy copy where the
body moves to an undecorated helper; these tests must kill that helper's mutants.
"""

from __future__ import annotations

import pytest

from agent_system.core.contracts import CriticReport, CriticStatus, CriticVerdict


def _report(status: CriticStatus, score: float) -> CriticReport:
    return CriticReport(verdict=CriticVerdict(status=status, score=score, summary="s"))


@pytest.mark.parametrize(
    ("status", "score", "expected"),
    [
        (CriticStatus.PASS, 80.0, True),  # inclusive threshold (>= not >)
        (CriticStatus.PASS, 81.0, True),
        (CriticStatus.PASS, 100.0, True),
        (CriticStatus.PASS, 79.999, False),  # just below threshold (not 81.0)
        (CriticStatus.PASS, 0.0, False),
        (CriticStatus.REJECT, 100.0, False),  # high score cannot override status (and, not or)
        (CriticStatus.WARNING, 100.0, False),
        (CriticStatus.WARNING, 80.0, False),
        (CriticStatus.REJECT, 0.0, False),
    ],
)
def test_is_passed_requires_pass_status_and_threshold(status: CriticStatus, score: float, expected: bool) -> None:
    assert _report(status, score).is_passed is expected


def test_is_passed_is_a_bool_property_not_a_method() -> None:
    report = _report(CriticStatus.PASS, 95.0)
    assert isinstance(report.is_passed, bool)
    assert report.is_passed is True


def test_is_passed_ignores_diagnostics_and_suggestions() -> None:
    # Status and score alone decide the gate; attached findings do not change it.
    from agent_system.core.contracts import DiagnosticItem

    report = CriticReport(
        verdict=CriticVerdict(status=CriticStatus.PASS, score=85.0, summary="s"),
        diagnostics=[DiagnosticItem(code="W1", message="minor", severity="WARNING")],
        suggestions=["tighten wording"],
    )
    assert report.is_passed is True
