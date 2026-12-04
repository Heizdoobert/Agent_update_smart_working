"""Dual-tier knowledge ingestion engine for brownfield repositories.

Synthesizes Tier 1 Level 1 Rules (<3KB, strictly truncated and validated)
and indexes Tier 2 documentation into Semantic Memory (SQLite Store).

Parent-Child wiring (Stage 2): each documentation file also gets a canonical
parent record in the EpisodicMemory ``traces`` table
(``doc_task_id = f"doc_parent:{rel_doc}"``). Tier-2 chunks carry that id as
``source_task_id`` in their metadata, so
``SemanticMemory.search(..., expand_parents=True)`` can pull the original
(32KB-capped) document back from the traces table when a small chunk matches.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path

from agent_system.core.truncator import ContextBudget, StructuralTruncator
from agent_system.memory.semantic import SemanticMemory
from agent_system.sdk.scanner import ProjectManifest
from agent_system.storage.sqlite_store import SQLiteStore

DEFAULT_RULES_BUDGET = 3072


@dataclass
class IngestionResult:
    """Outcome of knowledge ingestion for a brownfield repository."""

    rules_path: Path
    plugin_path: Path
    rules_bytes: int
    chunks_indexed: int
    success: bool = True


class KnowledgeIngester:
    """Ingests scanned brownfield manifest into Tier 1 rules and Tier 2 memory."""

    def __init__(
        self,
        root_path: str | Path = ".",
        db_path: str | Path | None = None,
        max_rules_bytes: int = DEFAULT_RULES_BUDGET,
    ) -> None:
        self.root_path = Path(root_path).resolve()
        self.db_path = Path(db_path).resolve() if db_path else self.root_path / ".agent" / "memory.db"
        self.max_rules_bytes = max_rules_bytes

    def ingest(self, manifest: ProjectManifest) -> IngestionResult:
        """Run 2-tier ingestion: generate Level 1 rules and index Tier 2 docs."""
        # Ensure .agent directory exists
        agent_dir = self.root_path / ".agent"
        agent_dir.mkdir(parents=True, exist_ok=True)

        # 1. Synthesize Tier 1 Rules
        rules_path = agent_dir / "rules.md"
        rules_content = self._synthesize_rules(manifest)
        truncated_rules = StructuralTruncator.truncate_text(rules_content, max_bytes=self.max_rules_bytes)
        rules_bytes = truncated_rules.encode("utf-8")
        rules_path.write_text(truncated_rules, encoding="utf-8")

        # Create symlink or companion AGENTS.md in repo root
        agents_link = self.root_path / "AGENTS.md"
        if not agents_link.exists():
            try:
                # Attempt relative symlink: AGENTS.md -> .agent/rules.md
                rel_target = Path(".agent") / "rules.md"
                agents_link.symlink_to(rel_target)
            except (OSError, NotImplementedError):
                # Fallback on filesystems that disallow symlinks
                agents_link.write_text(truncated_rules, encoding="utf-8")

        # Create agent_plugin.json if absent
        plugin_path = self.root_path / "agent_plugin.json"
        if not plugin_path.exists():
            raw_name = manifest.extra_metadata.get("project_name") or Path(manifest.root_path).name
            pkg_name = str(raw_name).lower().replace("-", "_").replace(" ", "_")
            if not pkg_name or not pkg_name.isidentifier():
                pkg_name = "project_plugin"
            manifest_data = {
                "name": pkg_name,
                "version": "0.1.0",
                "description": f"Domain rules and actions for {manifest.primary_language} project.",
                "rules_path": ".agent/rules.md",
                "entrypoint": "plugin.py",
                "actions": [],
                "critics": [],
            }
            plugin_path.write_text(json.dumps(manifest_data, indent=2), encoding="utf-8")

        # 2. Ingest Tier 2 Documentation into Semantic Memory
        chunks_indexed = self._ingest_documentation_to_memory(manifest)

        return IngestionResult(
            rules_path=rules_path,
            plugin_path=plugin_path,
            rules_bytes=len(rules_bytes),
            chunks_indexed=chunks_indexed,
            success=True,
        )

    def _synthesize_rules(self, manifest: ProjectManifest) -> str:
        """Compose structured Level 1 rules markdown from project manifest."""
        lang = manifest.primary_language if manifest.primary_language != "Unknown" else "Repository"
        stack_str = ", ".join(manifest.tech_stack[:10]) if manifest.tech_stack else "Standard"

        lines: list[str] = [
            f"# Project Rules: {lang}",
            "",
            "## 1. Environment & Tech Stack",
            f"- **Primary Language:** {lang}",
            f"- **Core Stack:** {stack_str}",
        ]

        if manifest.test_framework:
            lines.append(f"- **Test Framework:** {manifest.test_framework}")

        lines.extend([
            "",
            "## 2. Standard Commands",
            "```bash",
        ])

        if manifest.build_commands:
            for name, cmd in manifest.build_commands.items():
                lines.append(f"# {name}")
                lines.append(cmd)
        else:
            lines.append("# No custom build/test commands detected")

        lines.extend([
            "```",
            "",
            "## 3. Core Coding Conventions",
        ])

        if manifest.detected_rules:
            # Dedup and pick top 8 rules
            dedup_rules = list(dict.fromkeys(manifest.detected_rules))[:8]
            for rule in dedup_rules:
                # Clean prefix
                clean = re.sub(r"^[-*]\s*", "", rule).strip()
                lines.append(f"- {clean}")
        else:
            lines.extend([
                "- Maintain clean architecture and modular separation.",
                "- Ensure all unit and integration tests pass before handoff.",
                "- Adhere to official language conventions and safe error handling.",
            ])

        lines.append("")
        return "\n".join(lines)

    def _record_doc_parent(self, store: SQLiteStore, doc_task_id: str, doc_text: str) -> None:
        """Write the canonical parent record for a documentation file.

        Idempotent: replaces any earlier parent row for the same ``doc_task_id``
        so re-ingesting the same repo never duplicates the parent context.
        """
        truncated = StructuralTruncator.truncate_text(doc_text, max_bytes=ContextBudget.EPISODIC_PARENT_BYTES)
        ts = time.time()
        metadata_json = json.dumps({"kind": "brownfield_doc_parent"}, ensure_ascii=False)

        def _upsert(cur):
            cur.execute("DELETE FROM traces WHERE task_id = ?;", (doc_task_id,))
            cur.execute(
                """
                INSERT INTO traces (task_id, step_index, action, observation, reward, done, timestamp, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (doc_task_id, 0, "ingest_doc", truncated, 1.0, 1, ts, metadata_json),
            )

        store.execute_with_retry(_upsert)

    def _ingest_documentation_to_memory(self, manifest: ProjectManifest) -> int:
        """Split documentation files by H2 headings and index into SemanticMemory.

        Each file also gets a parent record in the episodic ``traces`` table
        (``doc_parent:{rel_doc}``) and its chunks link to it via
        ``source_task_id`` — enabling parent expansion on hybrid search.
        """
        if not manifest.documentation_files:
            return 0

        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        store = SQLiteStore(db_path=self.db_path)
        memory = SemanticMemory(store=store)

        chunks_count = 0
        for rel_doc in manifest.documentation_files:
            doc_file = self.root_path / rel_doc
            if not doc_file.is_file():
                continue

            try:
                with open(doc_file, "rb") as f:
                    content = f.read(50_000).decode("utf-8", errors="ignore")
            except OSError:
                continue

            # Parent-Child wiring: canonical parent id + full (32KB-capped) doc in traces
            doc_task_id = f"doc_parent:{rel_doc}"
            self._record_doc_parent(store, doc_task_id, content)

            # Split by markdown headings: ## or #
            sections = self._chunk_markdown(content)
            for idx, (heading, chunk_body) in enumerate(sections):
                item_id = f"doc:{rel_doc}:{idx}"
                full_text = f"[{rel_doc} > {heading}]\n{chunk_body}"
                memory.index_document(
                    item_id=item_id,
                    content=full_text,
                    category="brownfield_doc",
                    score=1.0,
                    metadata={
                        "source": rel_doc,
                        "heading": heading,
                        "source_task_id": doc_task_id,
                    },
                )
                chunks_count += 1

        return chunks_count

    def _chunk_markdown(self, content: str) -> list[tuple[str, str]]:
        """Split markdown text by H2 (##) or H1 (#) headings."""
        chunks: list[tuple[str, str]] = []
        current_heading = "Overview"
        current_lines: list[str] = []

        def _flush() -> None:
            text = "\n".join(current_lines).strip()
            if text:
                chunks.append((current_heading, text))
            current_lines.clear()

        for line in content.splitlines():
            if re.match(r"^#{1,2}\s+", line):
                _flush()
                current_heading = re.sub(r"^#{1,2}\s+", "", line).strip()
            else:
                current_lines.append(line)

        _flush()
        return chunks
