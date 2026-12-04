"""In-Memory Self-Reflection Engine with bounded iterations and oscillation detection."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from agent_system.core.contracts import CriticReport, DiagnosticItem
from agent_system.reflection.critic import CriticEngine


@dataclass
class ReflectionResult:
    """Result of self-reflection and repair loop."""
    success: bool
    final_artifact: str
    iterations: int
    history: list[CriticReport] = field(default_factory=list)
    patched: bool = False
    message: str = ""
    insight_id: str | None = None  # SemanticMemory item_id when the insight was persisted


def _issue_key_from_report(report: CriticReport) -> str | None:
    """Derive a stable issue key from the highest-severity diagnostic (error flow)."""
    ordered = sorted(report.diagnostics, key=lambda d: 0 if d.severity == "ERROR" else 1)
    for diag in ordered:
        if diag.severity == "ERROR" and diag.code:
            return diag.code
    if ordered:
        return ordered[0].code
    return None


def _build_insight(report: CriticReport, success: bool, message: str) -> str:
    """Compact, retrieval-friendly insight distilled from a CriticEngine report."""
    parts = [f"outcome={'PASS' if success else 'FAIL'}; {message}"]
    for d in report.diagnostics[:5]:
        parts.append(f"{d.severity}:{d.code} - {d.message}" + (f" -> {d.fix_recipe}" if d.fix_recipe else ""))
    for s in report.suggestions[:3]:
        parts.append(f"suggestion: {s}")
    return " | ".join(parts)


class SelfReflector:
    """Orchestrates in-memory self-reflection: evaluate -> reflect -> patch -> re-evaluate.

    When a SemanticMemory sink is provided, every report produced by the
    CriticEngine loop is distilled into an insight and persisted with its
    `source_task_id` (and `source_issue_key` on the error path) so that later
    hybrid searches can expand back to the parent trace/recipe.
    """

    def __init__(
        self,
        critic: CriticEngine,
        custom_patcher: Callable[[str, list[DiagnosticItem]], str] | None = None,
        max_iterations: int = 3,
        semantic: Any | None = None,
        task_id: str | None = None,
        issue_key: str | None = None,
    ) -> None:
        self.critic = critic
        self.custom_patcher = custom_patcher
        self.max_iterations = min(5, max(1, max_iterations))
        self.semantic = semantic
        self.task_id = task_id
        self.issue_key = issue_key

    def _record_insight(self, report: CriticReport, success: bool, message: str) -> str | None:
        """Persist a distilled insight to SemanticMemory with parent-child linkage."""
        if self.semantic is None:
            return None
        issue_key = self.issue_key or _issue_key_from_report(report)
        insight_id = f"reflect-{hashlib.sha256(_build_insight(report, success, message).encode('utf-8')).hexdigest()[:10]}"
        self.semantic.index_document(
            item_id=insight_id,
            content=_build_insight(report, success, message),
            category="reflections",
            metadata={
                "task_id": self.task_id,
                "source_task_id": self.task_id,
                "source_issue_key": issue_key,
            },
        )
        return insight_id

    def _finalize(
        self,
        success: bool,
        artifact: str,
        iterations: int,
        history: list[CriticReport],
        patched_any: bool,
        message: str,
    ) -> ReflectionResult:
        """Attach the persisted insight id to the terminal reflection result."""
        last = history[-1] if history else None
        insight_id = None
        if last is not None:
            insight_id = self._record_insight(last, success=success, message=message)
        return ReflectionResult(
            success=success,
            final_artifact=artifact,
            iterations=iterations,
            history=history,
            patched=patched_any,
            message=message,
            insight_id=insight_id,
        )

    def reflect_and_patch(
        self,
        initial_artifact: str,
        context: dict[str, Any] | None = None,
    ) -> ReflectionResult:
        """Run self-reflection loop with hard iteration bound and cycle detection."""
        current_artifact = initial_artifact
        history: list[CriticReport] = []
        seen_signatures: list[str] = []
        patched_any = False

        for iteration in range(1, self.max_iterations + 1):
            report = self.critic.evaluate(current_artifact, context=context)
            history.append(report)

            # Check if artifact meets compliance criteria
            if report.is_passed:
                return self._finalize(
                    success=True,
                    artifact=current_artifact,
                    iterations=iteration,
                    history=history,
                    patched_any=patched_any,
                    message=f"Achieved passing compliance score ({report.verdict.score}/100) on iteration {iteration}.",
                )

            # Generate state signature to detect rule oscillation loops
            diag_sig = "|".join(sorted(f"{d.code}:{d.line}" for d in report.diagnostics))
            content_hash = hashlib.sha256(current_artifact.encode("utf-8")).hexdigest()[:12]
            combined_sig = f"{content_hash}_{diag_sig}"

            if combined_sig in seen_signatures:
                return self._finalize(
                    success=False,
                    artifact=current_artifact,
                    iterations=iteration,
                    history=history,
                    patched_any=patched_any,
                    message="Oscillation detected: conflicting rule corrections produced recurring state.",
                )
            seen_signatures.append(combined_sig)

            # If reached max iterations, stop
            if iteration >= self.max_iterations:
                break

            # Apply patches based on diagnostics
            patched_code = self._apply_fixes(current_artifact, report.diagnostics)
            if patched_code == current_artifact:
                # No fixes could be applied deterministically
                return self._finalize(
                    success=False,
                    artifact=current_artifact,
                    iterations=iteration,
                    history=history,
                    patched_any=patched_any,
                    message="Unresolvable diagnostics: deterministic patcher cannot fix remaining violations.",
                )

            current_artifact = patched_code
            patched_any = True

        return self._finalize(
            success=False,
            artifact=current_artifact,
            iterations=self.max_iterations,
            history=history,
            patched_any=patched_any,
            message=f"Max iteration limit ({self.max_iterations}) reached without achieving pass score.",
        )

    def _apply_fixes(self, artifact: str, diagnostics: list[DiagnosticItem]) -> str:
        """Apply deterministic fix recipes for common static rule violations."""
        if self.custom_patcher:
            try:
                custom_result = self.custom_patcher(artifact, diagnostics)
                if custom_result != artifact:
                    return custom_result
            except Exception:
                pass

        lines = artifact.splitlines()

        for diag in diagnostics:
            # Fix 1: Forbidden import removal
            if diag.code == "FORBIDDEN_IMPORT" and diag.line is not None:
                line_idx = diag.line - 1
                if 0 <= line_idx < len(lines):
                    # Comment out or remove line
                    lines[line_idx] = f"# [Self-Reflection: removed forbidden import] # {lines[line_idx]}"

            # Fix 2: Dangerous call removal
            elif diag.code == "FORBIDDEN_CALL" and diag.line is not None:
                line_idx = diag.line - 1
                if 0 <= line_idx < len(lines):
                    patched = re.sub(
                        r"\b(?:builtins\.|__builtins__\.)?(?:eval|exec|breakpoint)\s*\([^)]*\)",
                        "None",
                        lines[line_idx],
                    )
                    if patched == lines[line_idx]:
                        patched = re.sub(
                            r"getattr\s*\(\s*(?:builtins|__builtins__)\s*,\s*['\"](?:eval|exec|breakpoint)['\"]\s*\)\s*\([^)]*\)",
                            "None",
                            lines[line_idx],
                        )
                    lines[line_idx] = patched

            # Fix 3: Missing return type annotation in Python
            elif diag.code == "MISSING_RETURN_TYPE" and diag.line is not None:
                line_idx = diag.line - 1
                if 0 <= line_idx < len(lines):
                    line_str = lines[line_idx]
                    if line_str.rstrip().endswith(":"):
                        lines[line_idx] = line_str.rstrip()[:-1] + " -> Any:"

        return "\n".join(lines)
