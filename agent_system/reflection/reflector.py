"""In-Memory Self-Reflection Engine with bounded iterations, oscillation detection,
monotonic score guard (safe rollback) and auto-recipe feedback loop."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from agent_system.core.contracts import CriticReport, DiagnosticItem
from agent_system.core.truncator import ContextBudget, StructuralTruncator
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
    recipe_recorded: bool = False  # True when a recovery recipe was auto-recorded in episodic memory
    llm_patched: bool = False  # True when an LLM-produced candidate passed validation during this run

    @property
    def requires_review(self) -> bool:
        """LLM-produced code is untrusted: it must be reviewed before use."""
        return self.llm_patched


@runtime_checkable
class LLMProvenance(Protocol):
    """Implemented by patchers that call a model; True once their output was accepted."""

    produced_candidate: bool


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
        episodic: Any | None = None,
        task_id: str | None = None,
        issue_key: str | None = None,
        checkout: str | None = None,
    ) -> None:
        self.critic = critic
        self.checkout = checkout  # git checkout tag of the caller's root; None = untagged insight
        self.custom_patcher = custom_patcher
        self.max_iterations = min(5, max(1, max_iterations))
        self.semantic = semantic
        self.episodic = episodic
        self.task_id = task_id
        self.issue_key = issue_key

    def _record_insight(self, report: CriticReport, success: bool, message: str) -> str | None:
        """Persist a distilled insight to SemanticMemory with parent-child linkage."""
        if self.semantic is None:
            return None
        issue_key = self.issue_key or _issue_key_from_report(report)
        # INSIGHT_MAX_CHARS is a CHARACTER budget (see ContextBudget); use the
        # char-based clamp so the stored length matches the documented semantics
        # instead of the byte-based truncate_text().
        content = StructuralTruncator.truncate_chars(
            _build_insight(report, success, message),
            max_chars=ContextBudget.INSIGHT_MAX_CHARS,
        )
        insight_id = f"reflect-{hashlib.sha256(content.encode('utf-8')).hexdigest()[:10]}"
        metadata: dict[str, Any] = {
            "task_id": self.task_id,
            "source_task_id": self.task_id,
            "source_issue_key": issue_key,
        }
        if self.checkout is not None:
            metadata["checkout"] = self.checkout
        try:
            self.semantic.index_document(item_id=insight_id, content=content, category="reflections", metadata=metadata)
        except ValueError as exc:  # same insight text already stored by another checkout: keep the caller going
            print(f"warning: reflection insight skipped ({exc})", file=sys.stderr)
            return None
        return insight_id

    def _record_recovery_recipe(
        self,
        initial_report: CriticReport,
        final_report: CriticReport,
    ) -> str | None:
        """Close the auto-recipe feedback loop into episodic memory.

        Fires only when the initial artifact FAILED and the loop FINISHED
        successfully with at least one patch applied. Returns the issue key
        when a recipe was recorded, otherwise ``None``.
        """
        if self.episodic is None or initial_report.is_passed:
            return None
        issue_key = self.issue_key or _issue_key_from_report(initial_report)
        if issue_key is None:
            return None
        initial_codes = sorted({d.code for d in initial_report.diagnostics if d.code})
        remaining = {d.code for d in final_report.diagnostics if d.code}
        fixed_codes = sorted(set(initial_codes) - remaining) or initial_codes
        recipe = (
            "Auto-reflection recovery: "
            + "; ".join(f"{d.code} (line {d.line})" for d in initial_report.diagnostics[:3] if d.code)
            + f" -> patched: {', '.join(fixed_codes)}; outcome=PASS"
        )
        recipe = StructuralTruncator.truncate_text(recipe, max_bytes=4096)
        self.episodic.record_recipe(
            issue_key=issue_key,
            recipe=recipe,
            # Dedupe (order-preserving): issue_key can already be "auto_reflect",
            # which would otherwise store the tag twice.
            tags=list(dict.fromkeys(["auto_reflect", issue_key])),
        )
        return issue_key

    def _finalize(
        self,
        success: bool,
        artifact: str,
        iterations: int,
        history: list[CriticReport],
        initial_artifact: str,
        message: str,
        recipe_recorded: bool = False,
    ) -> ReflectionResult:
        """Attach the persisted insight id to the terminal reflection result.

        On a successful repair, the insight is distilled from the FIRST report
        (the one that actually carries the violation codes) so the stored text
        stays retrievable by the original issue codes.
        """
        last = history[-1] if history else None
        base_report: CriticReport | None
        if (
            success
            and len(history) > 1
            and not history[0].is_passed
        ):
            base_report = history[0]
        else:
            base_report = last
        insight_id = None
        if base_report is not None:
            insight_id = self._record_insight(base_report, success=success, message=message)
        return ReflectionResult(
            success=success,
            final_artifact=artifact,
            iterations=iterations,
            history=history,
            # Single place that reports `patched`: the returned artifact differs from the input.
            patched=artifact != initial_artifact,
            message=message,
            insight_id=insight_id,
            recipe_recorded=recipe_recorded,
        )

    def reflect_and_patch(
        self,
        initial_artifact: str,
        context: dict[str, Any] | None = None,
    ) -> ReflectionResult:
        """Run the reflection loop and record whether LLM-produced code was accepted."""
        result = self._reflect(initial_artifact, context)
        patcher = self.custom_patcher
        result.llm_patched = isinstance(patcher, LLMProvenance) and patcher.produced_candidate
        return result

    def _reflect(
        self,
        initial_artifact: str,
        context: dict[str, Any] | None = None,
    ) -> ReflectionResult:
        """Run self-reflection loop with hard iteration bound and cycle detection.

        Monotonic Score Guard: the best (score, fewest errors) artifact seen so
        far is tracked; a candidate that regresses (new PYTHON_SYNTAX_ERROR or
        lower score) is rolled back to the best artifact and the loop stops.
        """
        current_artifact = initial_artifact
        history: list[CriticReport] = []
        seen_signatures: list[str] = []
        patched_any = False
        best_artifact = initial_artifact
        best_report: CriticReport | None = None

        def _better(candidate: CriticReport, current_best: CriticReport | None) -> bool:
            """Higher score wins; on tie, fewer ERROR diagnostics win."""
            if current_best is None:
                return True
            cand_score = candidate.verdict.score
            best_score = current_best.verdict.score
            if cand_score != best_score:
                return cand_score > best_score
            cand_errors = sum(1 for d in candidate.diagnostics if d.severity == "ERROR")
            best_errors = sum(1 for d in current_best.diagnostics if d.severity == "ERROR")
            return cand_errors < best_errors

        def _regressed(candidate: CriticReport, current_best: CriticReport) -> tuple[bool, str]:
            """Detect a monotonic regression that must trigger rollback."""
            if candidate.verdict.score < current_best.verdict.score:
                return True, (
                    f"score regressed from {current_best.verdict.score} to {candidate.verdict.score}"
                )
            cand_syntax = any(d.code == "PYTHON_SYNTAX_ERROR" for d in candidate.diagnostics)
            best_syntax = any(d.code == "PYTHON_SYNTAX_ERROR" for d in current_best.diagnostics)
            if cand_syntax and not best_syntax:
                return True, "new PYTHON_SYNTAX_ERROR introduced"
            return False, ""

        def _rollback(message: str, iterations: int, initial_artifact: str) -> ReflectionResult:
            # _finalize reports `patched` from the net effect (returned artifact vs input).
            return self._finalize(
                success=False,
                artifact=best_artifact,
                iterations=iterations,
                history=history,
                initial_artifact=initial_artifact,
                message=f"Monotonic Score Guard rollback ({message}); restored best artifact.",
            )

        for iteration in range(1, self.max_iterations + 1):
            report = self.critic.evaluate(current_artifact, context=context)
            history.append(report)

            if best_report is None or _better(report, best_report):
                best_report = report
                best_artifact = current_artifact

            # Check if artifact meets compliance criteria
            if report.is_passed:
                recipe_recorded = False
                if not history[0].is_passed and patched_any:
                    issue_key = self._record_recovery_recipe(history[0], report)
                    recipe_recorded = issue_key is not None
                return self._finalize(
                    success=True,
                    artifact=current_artifact,
                    iterations=iteration,
                    history=history,
                    initial_artifact=initial_artifact,
                    message=f"Achieved passing compliance score ({report.verdict.score}/100) on iteration {iteration}.",
                    recipe_recorded=recipe_recorded,
                )

            # Generate state signature to detect rule oscillation loops
            diag_sig = json.dumps(sorted(f"{d.code}:{d.line}" for d in report.diagnostics))
            content_hash = hashlib.sha256(current_artifact.encode("utf-8")).hexdigest()[:12]
            combined_sig = f"{content_hash}_{diag_sig}"

            if combined_sig in seen_signatures:
                return self._finalize(
                    success=False,
                    artifact=best_artifact if best_artifact != current_artifact else current_artifact,
                    iterations=iteration,
                    history=history,
                    initial_artifact=initial_artifact,
                    message="Oscillation detected: conflicting rule corrections produced recurring state.",
                )
            seen_signatures.append(combined_sig)

            # If reached max iterations, stop
            if iteration >= self.max_iterations:
                break

            # Apply patches based on diagnostics
            next_artifact = self._apply_fixes(current_artifact, report.diagnostics)
            if next_artifact == current_artifact:
                # No fixes could be applied deterministically
                return self._finalize(
                    success=False,
                    artifact=current_artifact,
                    iterations=iteration,
                    history=history,
                    initial_artifact=initial_artifact,
                    message="Unresolvable diagnostics: deterministic patcher cannot fix remaining violations.",
                )

            # Monotonic Score Guard: evaluate the candidate before accepting it.
            next_report = self.critic.evaluate(next_artifact, context=context)
            regressed, reason = _regressed(next_report, best_report)
            if regressed:
                return _rollback(reason, iteration, initial_artifact)

            if _better(next_report, best_report):
                best_report = next_report
                best_artifact = next_artifact

            current_artifact = next_artifact
            patched_any = True

        return self._finalize(
            success=False,
            artifact=best_artifact,
            iterations=self.max_iterations,
            history=history,
            # Net effect, same rule as the rollback path: the returned artifact differs from the input.
            initial_artifact=initial_artifact,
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

            # Fix 4: Bare except -> except Exception.
            # Anchor on the EXACT `except:` token (whitespace before a colon, no
            # type) at the diagnostic's column so we never rewrite the lookalike
            # `except:` inside a trailing comment (e.g. `# note: except: ...`).
            elif diag.code == "BARE_EXCEPT" and diag.line is not None:
                line_idx = diag.line - 1
                if 0 <= line_idx < len(lines):
                    original = lines[line_idx]
                    col = diag.column if (diag.column is not None and diag.column >= 0) else None
                    if col is not None and original[col: col + 6] == "except":
                        lines[line_idx] = (
                            original[:col]
                            + "except Exception"
                            + original[col + 6:]
                        )
                    else:
                        # No trustworthy column anchor: fall back to a bounded,
                        # colon-only match (count=1) so a bare `except:` is still
                        # fixed, without touching any `except Exception` / comment.
                        lines[line_idx] = re.sub(r"except\s*:", "except Exception:", original, count=1)

        return "\n".join(lines)
