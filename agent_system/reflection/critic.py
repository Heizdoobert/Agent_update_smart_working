"""Critic Coordinator and base schema validator."""

from __future__ import annotations

import json
from typing import Any

from agent_system.core.contracts import (
    CriticProtocol,
    CriticReport,
    CriticStatus,
    CriticVerdict,
    DiagnosticItem,
)


class SchemaCritic:
    """Validates structural JSON or dictionary schema invariants."""

    def __init__(self, required_keys: list[str] | None = None) -> None:
        self.required_keys = required_keys or []

    def validate(
        self, artifact: Any, context: dict[str, Any] | None = None
    ) -> CriticReport:
        diagnostics: list[DiagnosticItem] = []
        parsed = artifact

        if isinstance(artifact, str):
            try:
                parsed = json.loads(artifact)
            except Exception as e:
                diagnostics.append(
                    DiagnosticItem(
                        code="INVALID_JSON",
                        message=f"Artifact is not valid JSON: {e}",
                        severity="ERROR",
                        fix_recipe="Format string as valid JSON syntax",
                    )
                )
                return CriticReport(
                    verdict=CriticVerdict(
                        status=CriticStatus.REJECT,
                        score=0.0,
                        summary="Artifact failed JSON parsing",
                    ),
                    diagnostics=diagnostics,
                    raw_artifact=str(artifact),
                )

        if self.required_keys and not isinstance(parsed, dict):
            # An artifact that is not an object can never satisfy required keys.
            # Without this, non-dict JSON (e.g. `42`, `[1,2,3]`) silently passed
            # at 100.0 even when required_keys was set (false-negative).
            diagnostics.append(
                DiagnosticItem(
                    code="MISSING_KEY",
                    message=(
                        "Artifact is not a JSON object, so required keys "
                        f"{sorted(self.required_keys)} cannot be present"
                    ),
                    severity="ERROR",
                    fix_recipe="Provide a JSON object containing all required keys",
                )
            )
        elif isinstance(parsed, dict):
            for k in self.required_keys:
                if k not in parsed:
                    diagnostics.append(
                        DiagnosticItem(
                            code="MISSING_KEY",
                            message=f"Missing required key '{k}'",
                            severity="ERROR",
                            fix_recipe=f"Add '{k}' to dictionary",
                        )
                    )

        if diagnostics:
            score = max(0.0, 100.0 - len(diagnostics) * 25.0)
            status = CriticStatus.PASS if score >= 80.0 else CriticStatus.REJECT
            return CriticReport(
                verdict=CriticVerdict(
                    status=status,
                    score=score,
                    summary=f"Found {len(diagnostics)} schema violations",
                ),
                diagnostics=diagnostics,
                raw_artifact=str(artifact),
            )

        return CriticReport(
            verdict=CriticVerdict(
                status=CriticStatus.PASS,
                score=100.0,
                summary="Schema validated perfectly",
            ),
            diagnostics=[],
            raw_artifact=str(artifact),
        )


class CriticEngine:
    """Coordinates multiple critics and computes aggregated compliance verdict."""

    def __init__(self, critics: list[CriticProtocol] | None = None) -> None:
        self.critics: list[CriticProtocol] = critics or []

    def register_critic(self, critic: CriticProtocol) -> None:
        self.critics.append(critic)

    def evaluate(
        self, artifact: Any, context: dict[str, Any] | None = None
    ) -> CriticReport:
        if not self.critics:
            return CriticReport(
                verdict=CriticVerdict(
                    status=CriticStatus.PASS,
                    score=100.0,
                    summary="No critics registered; passed by default",
                ),
                raw_artifact=str(artifact),
            )

        all_diagnostics: list[DiagnosticItem] = []
        scores: list[float] = []

        for critic in self.critics:
            try:
                report = critic.validate(artifact, context=context)
            except Exception as e:  # noqa: BLE001 - isolation IS the contract here
                # A single misbehaving critic must degrade to REJECT, never take
                # down the whole engine (previously propagated and crashed every
                # caller: CLI `critic`, MCP `agent_critic`, reflector loops).
                all_diagnostics.append(
                    DiagnosticItem(
                        code="CRITIC_CRASHED",
                        message=f"Critic {type(critic).__name__} raised {type(e).__name__}: {e}",
                        severity="ERROR",
                        fix_recipe="Fix or remove the failing critic; aggregate result is REJECT",
                    )
                )
                scores.append(0.0)
                continue
            all_diagnostics.extend(report.diagnostics)
            scores.append(report.verdict.score)

        avg_score = sum(scores) / len(scores)
        has_error = any(d.severity == "ERROR" for d in all_diagnostics)

        status = CriticStatus.PASS if avg_score >= 80.0 and not has_error else CriticStatus.REJECT

        suggestions = [
            f"[{d.code}] {d.message} -> Suggested fix: {d.fix_recipe}"
            for d in all_diagnostics
            if d.fix_recipe
        ]

        return CriticReport(
            verdict=CriticVerdict(
                status=status,
                score=round(avg_score, 2),
                summary=f"Aggregated evaluation across {len(self.critics)} critics: {status.value} (Score: {avg_score:.1f}/100)",
            ),
            diagnostics=all_diagnostics,
            suggestions=suggestions,
            raw_artifact=str(artifact),
        )
