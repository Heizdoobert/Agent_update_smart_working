"""Batch Prompt Distillation and Teleprompter Optimization.

Beyond the in-memory optimizer this also bridges the engine to the persistent
stores: ``load_traces_from_store`` hydrates successful traces from the
EpisodicMemory ``traces`` table, and ``persist_distilled_to_semantic`` writes
the winning candidate's few-shot examples into SemanticMemory so future
sessions can retrieve them via hybrid search.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_system.core.contracts import TraceRecord
from agent_system.core.truncator import ContextBudget, StructuralTruncator
from agent_system.memory.semantic import SemanticMemory
from agent_system.storage.sqlite_store import SQLiteStore


@dataclass
class PromptCandidate:
    prompt_id: str
    system_prompt: str
    few_shot_examples: list[dict[str, str]] = field(default_factory=list)
    average_score: float = 0.0
    token_estimate: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)

    def render(self) -> str:
        parts = [self.system_prompt]
        if self.few_shot_examples:
            parts.append("\n## Examples:")
            for idx, ex in enumerate(self.few_shot_examples, 1):
                parts.append(f"### Example {idx}\nInput: {ex.get('input', '')}\nOutput: {ex.get('output', '')}")
        return "\n\n".join(parts)


class DistillationEngine:
    """Offline batch optimizer compressing teacher reasoning traces into compact student prompts."""

    def __init__(self, trace_store: list[TraceRecord] | None = None):
        self.traces = trace_store or []

    def record_trace(self, trace: TraceRecord) -> None:
        self.traces.append(trace)

    # ── Store bridges (SQLite-backed) ─────────────────────────────────────

    def load_traces_from_store(
        self, store: SQLiteStore, min_reward: float = 0.5, limit: int = 50, checkout: str | None = None
    ) -> int:
        """Hydrate ``self.traces`` with successful traces from the ``traces`` table.

        Reads ``reward >= min_reward`` rows (ordered by timestamp, newest last),
        capped at ``limit``, and appends them to the in-memory store so the
        existing in-memory optimizer (``extract_distilled_examples`` etc.) can
        operate on persisted data without re-recording. With ``checkout``, only
        that checkout's own rows are read (pass the same one to
        ``persist_distilled_to_semantic``).

        Returns the number of traces loaded.
        """

        def _fetch(cur: sqlite3.Cursor) -> list[sqlite3.Row]:
            cur.execute(
                """
                SELECT task_id, step_index, action, observation, reward, done,
                       timestamp, metadata_json
                FROM traces
                WHERE reward >= ?
                  AND (? IS NULL OR json_extract(metadata_json, '$.checkout') = ?)
                ORDER BY timestamp ASC, step_index ASC
                LIMIT ?;
                """,
                (min_reward, checkout, checkout, limit),
            )
            return cur.fetchall()

        rows = store.execute_with_retry(_fetch)
        for r in rows:
            self.traces.append(
                TraceRecord(
                    task_id=r["task_id"],
                    step_index=r["step_index"],
                    action=r["action"],
                    observation=r["observation"],
                    reward=r["reward"],
                    done=bool(r["done"]),
                    timestamp=r["timestamp"],
                    metadata=json.loads(r["metadata_json"] or "{}"),
                )
            )
        return len(rows)

    def persist_distilled_to_semantic(
        self,
        memory: SemanticMemory,
        candidate: PromptCandidate,
        task_id: str = "distillation",
        checkout: str | None = None,
    ) -> int:
        """Persist a candidate's few-shot examples into SemanticMemory.

        Each example is indexed with ``category="distilled_example"`` and
        metadata ``{"source_task_id": task_id, "prompt_id": candidate.prompt_id}``
        so later sessions can retrieve the proven examples through hybrid search
        and parent-expansion. Returns the number of examples persisted.
        """
        if not candidate.few_shot_examples:
            return 0

        persisted = 0
        for idx, ex in enumerate(candidate.few_shot_examples):
            inp = ex.get("input", "")
            out = ex.get("output", "")
            content = StructuralTruncator.truncate_text(
                f"Input: {inp}\nOutput: {out}",
                max_bytes=ContextBudget.SCRATCHPAD_STEP_BYTES,
            )
            item_id = f"distilled:{task_id}:{candidate.prompt_id}:{idx}"
            metadata: dict[str, Any] = {
                "source_task_id": task_id,
                "prompt_id": candidate.prompt_id,
                "example_index": idx,
            }
            if checkout is not None:
                metadata["checkout"] = checkout
            try:
                memory.index_document(
                    item_id=item_id,
                    content=content,
                    category="distilled_example",
                    score=1.0,
                    metadata=metadata,
                )
            except ValueError as exc:  # id owned by another checkout: skip this example, keep going
                print(f"warning: distilled example skipped ({exc})", file=sys.stderr)
                continue
            persisted += 1
        return persisted

    def extract_distilled_examples(
        self, min_reward: float = 0.5, max_examples: int = 5
    ) -> list[dict[str, str]]:
        """Filter traces by high reward to construct exemplary few-shot demonstrations."""
        successful_traces = [t for t in self.traces if t.reward >= min_reward]
        examples: list[dict[str, str]] = []

        for t in successful_traces[:max_examples]:
            examples.append(
                {
                    "input": f"Task: {t.task_id} (Step {t.step_index})",
                    "output": f"Action: {t.action} -> Observation: {t.observation}",
                }
            )

        return examples

    def generate_candidate_prompts(
        self,
        base_instruction: str,
        rules: list[str] | None = None,
        few_shot_pool: list[dict[str, str]] | None = None,
    ) -> list[PromptCandidate]:
        """Synthesize multiple candidate prompt variants (compact, detailed, rule-focused)."""
        rule_list = rules or []
        examples = few_shot_pool or self.extract_distilled_examples()

        candidates: list[PromptCandidate] = []

        # Candidate 1: Minimal concise instruction
        c1_text = f"{base_instruction}\n" + "\n".join(f"- {r}" for r in rule_list[:3])
        candidates.append(
            PromptCandidate(
                prompt_id="cand_minimal",
                system_prompt=c1_text,
                few_shot_examples=examples[:1],
                token_estimate=len(c1_text.split()),
            )
        )

        # Candidate 2: Full distilled instruction with top 3 examples
        c2_text = f"{base_instruction}\n\nStrict Operational Guidelines:\n" + "\n".join(f"{i+1}. {r}" for i, r in enumerate(rule_list))
        candidates.append(
            PromptCandidate(
                prompt_id="cand_full_distilled",
                system_prompt=c2_text,
                few_shot_examples=examples[:3],
                token_estimate=len(c2_text.split()),
            )
        )

        return candidates

    def benchmark_and_optimize(
        self,
        candidates: list[PromptCandidate],
        benchmark_dataset: list[dict[str, Any]],
        evaluator_fn: Callable[[PromptCandidate, dict[str, Any]], float],
    ) -> PromptCandidate:
        """Evaluate candidate prompts on benchmark cases and select highest performing prompt."""
        if not candidates:
            raise ValueError("No prompt candidates to benchmark.")

        for cand in candidates:
            total_score = 0.0
            for case in benchmark_dataset:
                score = evaluator_fn(cand, case)
                total_score += score
            cand.average_score = round(total_score / max(1, len(benchmark_dataset)), 2)

        # Sort by highest average score; break ties with lower token count (more compact)
        ranked = sorted(
            candidates,
            key=lambda c: (c.average_score, -c.token_estimate),
            reverse=True,
        )

        return ranked[0]

    def export_distilled_prompt(self, candidate: PromptCandidate, output_path: Path) -> None:
        """Save winning prompt candidate to disk as JSON."""
        output_path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "prompt_id": candidate.prompt_id,
            "average_score": candidate.average_score,
            "system_prompt": candidate.system_prompt,
            "few_shot_examples": candidate.few_shot_examples,
            "rendered": candidate.render(),
        }
        output_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
