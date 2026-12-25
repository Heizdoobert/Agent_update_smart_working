"""Dual-tier knowledge ingestion engine for brownfield repositories.

Synthesizes Tier 1 Level 1 Rules (<3KB, strictly truncated and validated)
and indexes Tier 2 documentation into Semantic Memory (SQLite Store).

Parent-Child wiring (Stage 2): each documentation file also gets a canonical
parent record in the EpisodicMemory ``traces`` table
(``doc_task_id = f"doc_parent:{rel_doc}"``). Tier-2 chunks carry that id as
``source_task_id`` in their metadata, so
``SemanticMemory.search(..., expand_parents=True)`` can pull the original
(32KB-capped) document back from the traces table when a small chunk matches.

v0.5.1 — Incremental Ingestion & Safe Bootstrap:

* Fingerprinting: each documentation file is fingerprinted as
  ``sha256(first MAX_DOC_READ_BYTES) + ":" + st_size`` and persisted in the
  ``checkout_documents`` table under the physical checkout. On re-run, unchanged files are SKIPPED
  (no parent upsert, no ``index_document`` call → 0 re-embed, 0 duplicate
  chunks). ``force=True`` bypasses the skip.
* ``memory_only=True``: run ONLY the Tier-2 memory path (SQLite writes).
  Do NOT create ``AGENTS.md`` symlink, do NOT write ``agent_plugin.json``,
  do NOT create ``.agent/`` rules. Useful for bootstrap on repos where the
  target tree must remain pristine (e.g. user's production app).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from agent_system.core.truncator import ContextBudget, StructuralTruncator
from agent_system.memory import embedder
from agent_system.memory.semantic import SemanticMemory, checkout_of
from agent_system.sdk.scanner import MAX_DOC_FILES, MAX_DOC_READ_BYTES, ProjectManifest
from agent_system.storage.sqlite_store import SQLiteStore

DEFAULT_RULES_BUDGET = 3072
# ponytail: fixed ceiling on publish retries per document; a file that keeps changing
# during embedding is counted in documents_failed and retried on the next run.
MAX_PUBLISH_ATTEMPTS = 3


@dataclass
class IngestionResult:
    """Outcome of knowledge ingestion for a brownfield repository.

    v0.5.1 additions (all have defaults — back-compat for existing callers):

    * ``memory_only``    — True when the run skipped Tier-1 (rules/plugin).
    * ``files_skipped``  — number of documentation files skipped as unchanged.
    * ``chunks_skipped`` — number of chunk index operations skipped (0 in v0.5.1
      because the skip is per-file, not per-chunk; kept for API stability).
    * ``documents_failed`` — documents that could not be read at index or publish
      time. Their previous index and checkout row are kept, so the next run retries them.
      ``success`` stays True: the run itself completed, and the count is the signal.
    """

    rules_path: Path
    plugin_path: Path
    rules_bytes: int
    chunks_indexed: int
    success: bool = True
    memory_only: bool = False
    files_skipped: int = 0
    chunks_skipped: int = 0
    documents_failed: int = 0


class KnowledgeIngester:
    """Ingests scanned brownfield manifest into Tier 1 rules and Tier 2 memory.

    v0.5.1 constructor additions (all default, all back-compat):

    * ``force``          — re-index every doc even if the fingerprint matches
                           (bypass incremental skip).
    * ``memory_only``    — only write Tier-2 memory (SQLite). Do not create
                           ``AGENTS.md``, ``agent_plugin.json``, or ``.agent/``
                           in the target repo.
    * ``max_doc_files``  — cap applied to the documentation file list (mirrors
                           ``CodebaseScanner.max_doc_files``).

    ``db_path`` resolution (v0.5.1):
        * Explicit ``db_path`` provided            → use it.
        * ``memory_only=False`` and ``db_path=None`` → ``root/.agent/memory.db``
          (legacy behavior — kept for back-compat with existing tests/callers).
        * ``memory_only=True``  and ``db_path=None`` → ``None`` → ``SQLiteStore``
          default (honours ``AGENT_SYSTEM_DB_DIR`` / ``~/.agent_system/agent_system.db``).
          This avoids creating a stray ``.agent/`` directory in a memory-only run.
    """

    def __init__(
        self,
        root_path: str | Path = ".",
        db_path: str | Path | None = None,
        max_rules_bytes: int = DEFAULT_RULES_BUDGET,
        *,
        force: bool = False,
        memory_only: bool = False,
        max_doc_files: int = MAX_DOC_FILES,
    ) -> None:
        self.root_path = Path(root_path).resolve()
        # v0.5.1 db_path resolution:
        #   - explicit db_path  → use it
        #   - memory_only + None → None (let SQLiteStore pick default; honors
        #     AGENT_SYSTEM_DB_DIR / ~/.agent_system/agent_system.db)
        #   - legacy (memory_only=False + None) → root/.agent/memory.db
        if db_path is not None:
            self.db_path: Path | None = Path(db_path).resolve()
        elif memory_only:
            self.db_path = None
        else:
            self.db_path = self.root_path / ".agent" / "memory.db"
        self.max_rules_bytes = max_rules_bytes
        self.force = force
        self.memory_only = memory_only
        self.max_doc_files = max(0, int(max_doc_files))

    # ── Public entry point ──────────────────────────────────────────────────

    def ingest(self, manifest: ProjectManifest) -> IngestionResult:
        """Run 2-tier ingestion: generate Level 1 rules and index Tier 2 docs.

        When ``memory_only=True``:
          * skip the ``.agent/`` mkdir, the ``rules.md`` write, the
            ``AGENTS.md`` symlink/fallback, and the ``agent_plugin.json`` write.
          * the Tier-2 memory path (SQLite writes) still runs.
        """
        # Tier 1: only when not memory_only.
        rules_path = Path("<memory-only>") if self.memory_only else self.root_path / ".agent" / "rules.md"
        plugin_path = Path("<memory-only>") if self.memory_only else self.root_path / "agent_plugin.json"
        rules_bytes = 0

        if not self.memory_only:
            # Ensure .agent directory exists
            agent_dir = self.root_path / ".agent"
            agent_dir.mkdir(parents=True, exist_ok=True)

            # 1. Synthesize Tier 1 Rules
            rules_path = agent_dir / "rules.md"
            rules_content = self._synthesize_rules(manifest)
            truncated_rules = StructuralTruncator.truncate_text(rules_content, max_bytes=self.max_rules_bytes)
            rules_bytes = len(truncated_rules.encode("utf-8"))
            rules_path.write_text(truncated_rules, encoding="utf-8", newline="\n")

            # Create symlink or companion AGENTS.md in repo root
            agents_link = self.root_path / "AGENTS.md"
            if not agents_link.exists():
                try:
                    # Attempt relative symlink: AGENTS.md -> .agent/rules.md
                    rel_target = Path(".agent") / "rules.md"
                    agents_link.symlink_to(rel_target)
                except (OSError, NotImplementedError):
                    # Fallback on filesystems that disallow symlinks
                    agents_link.write_text(truncated_rules, encoding="utf-8", newline="\n")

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
                plugin_path.write_text(json.dumps(manifest_data, indent=2), encoding="utf-8", newline="\n")

        # 2. Ingest Tier 2 Documentation into Semantic Memory (always runs).
        indexed, files_skipped, documents_failed = self._ingest_documentation_to_memory(manifest)

        return IngestionResult(
            rules_path=rules_path,
            plugin_path=plugin_path,
            rules_bytes=rules_bytes,
            chunks_indexed=indexed,
            success=True,
            memory_only=self.memory_only,
            files_skipped=files_skipped,
            chunks_skipped=0,
            documents_failed=documents_failed,
        )

    # ── Tier 1 helpers ──────────────────────────────────────────────────────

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

        lines.extend(
            [
                "",
                "## 2. Standard Commands",
                "```bash",
            ]
        )

        if manifest.build_commands:
            for name, cmd in manifest.build_commands.items():
                lines.append(f"# {name}")
                lines.append(cmd)
        else:
            lines.append("# No custom build/test commands detected")

        lines.extend(
            [
                "```",
                "",
                "## 3. Core Coding Conventions",
            ]
        )

        if manifest.detected_rules:
            # Clean prefix first so "- X" and "X" dedup together; keep first occurrence, top 8
            cleaned = [re.sub(r"^[-*]\s+", "", rule).strip() for rule in manifest.detected_rules]
            for clean in list(dict.fromkeys(cleaned))[:8]:
                lines.append(f"- {clean}")
        else:
            lines.extend(
                [
                    "- Maintain clean architecture and modular separation.",
                    "- Ensure all unit and integration tests pass before handoff.",
                    "- Adhere to official language conventions and safe error handling.",
                ]
            )

        lines.append("")
        return "\n".join(lines)

    # ── Fingerprint helpers (v0.5.1) ────────────────────────────────────────

    @staticmethod
    def _read_document(path: Path) -> tuple[bytes, str | None]:
        try:
            with path.open("rb") as stream:
                data = stream.read(MAX_DOC_READ_BYTES)
                size = os.fstat(stream.fileno()).st_size
        except FileNotFoundError:
            return b"", None
        return data, f"{hashlib.sha256(data).hexdigest()}:{size}"

    def _ingest_documentation_to_memory(self, manifest: ProjectManifest) -> tuple[int, int, int]:
        store = SQLiteStore(db_path=self.db_path)
        memory = SemanticMemory(store=store)
        checkout = checkout_of(self.root_path)  # git checkout of the root: subdir ingests match repo-root searches
        # Keep parent links already used by readers of checkout-private databases.
        private = store.db_path.resolve() == self.root_path / ".agent" / "memory.db"
        prefix = "" if private else hashlib.sha256(os.fsencode(checkout)).hexdigest() + ":"
        with store.transaction() as cur:
            known = dict(cur.execute("SELECT rel_doc, fingerprint FROM checkout_documents WHERE checkout=?", (checkout,)))
        indexed = skipped = failed = 0
        selected = manifest.documentation_files[: self.max_doc_files]
        stored_paths = {os.path.normcase(rel): rel for rel in known}
        selected = [stored_paths.get(os.path.normcase(rel), rel) for rel in selected]
        for rel in dict.fromkeys([*selected, *known]):
            path = self.root_path / rel
            parent = f"doc_parent:{prefix}{rel}"
            key = (checkout, rel)
            if rel not in selected:
                try:
                    path.stat()
                    continue
                except FileNotFoundError:
                    pass
                except OSError:
                    continue
            for _ in range(MAX_PUBLISH_ATTEMPTS):
                try:
                    data, fingerprint = self._read_document(path)
                except OSError:
                    failed += 1
                    break
                expected = known.get(rel)
                if fingerprint == expected and (fingerprint is None or not self.force):
                    skipped += int(fingerprint is not None)
                    break
                content = data.decode("utf-8", errors="ignore")
                chunks = self._chunk_markdown(content)
                texts = [f"[{rel} > {heading}]\n{body}" for heading, body in chunks]
                vectors = embedder.embed(texts) if texts else None
                with store.transaction(immediate=True) as cur:
                    row = cur.execute("SELECT fingerprint FROM checkout_documents WHERE checkout=? AND rel_doc=?", key).fetchone()
                    current = row[0] if row else None
                    if current != expected:
                        known[rel] = current
                        continue
                    try:
                        _, latest = self._read_document(path)
                    except OSError:
                        failed += 1
                        break
                    if latest != fingerprint:
                        continue
                    self._clear_document(cur, parent, memory.has_fts5)
                    if fingerprint is None:
                        cur.execute("DELETE FROM checkout_documents WHERE checkout=? AND rel_doc=?", key)
                        break
                    self._write_document(cur, parent, prefix, checkout, rel, content, chunks, texts, vectors, memory.has_fts5)
                    cur.execute("INSERT OR REPLACE INTO checkout_documents VALUES(?,?,?)", (*key, fingerprint))
                indexed += len(chunks)
                break
            else:
                # for/else: reached only when all attempts are exhausted
                failed += 1
        return indexed, skipped, failed

    @staticmethod
    def _metadata(meta_json: str | None) -> dict[str, object]:
        try:
            meta = json.loads(meta_json or "{}")
        except ValueError:
            return {}
        return meta if isinstance(meta, dict) else {}

    @staticmethod
    def _write_document(
        cur: sqlite3.Cursor,
        parent: str,
        prefix: str,
        checkout: str,
        rel: str,
        content: str,
        chunks: list[tuple[str, str]],
        texts: list[str],
        vectors: list[list[float]] | None,
        has_fts: bool,
    ) -> None:
        """Publish one parent and its chunk indexes inside the caller's write transaction."""
        now = time.time()
        observation = StructuralTruncator.truncate_text(content, max_bytes=ContextBudget.EPISODIC_PARENT_BYTES)
        cur.execute(
            "INSERT INTO traces(task_id,step_index,action,observation,reward,done,timestamp,metadata_json) "
            "VALUES(?,0,'ingest_doc',?,1,1,?,?)",
            (parent, observation, now, '{"kind":"brownfield_doc_parent"}'),
        )
        for idx, ((heading, _), text) in enumerate(zip(chunks, texts, strict=True)):
            item = f"doc:{prefix}{rel}:{idx}"
            meta = json.dumps(dict(category="brownfield_doc", source=rel, heading=heading, source_task_id=parent, checkout=checkout))
            blob = embedder.pack(vectors[idx]) if vectors else None
            cur.execute(
                "INSERT INTO semantic_memories(item_id,content,embedding,source_task_id,metadata_json,updated_at) VALUES(?,?,?,?,?,?)",
                (item, text, blob, parent, meta, now),
            )
            cur.execute(
                "INSERT INTO memories(item_id,category,content,score,timestamp,metadata_json) VALUES(?,'brownfield_doc',?,1,?,?)",
                (item, text, now, meta),
            )
            if has_fts:
                cur.execute("INSERT INTO semantic_fts(item_id,category,content) VALUES(?,'brownfield_doc',?)", (item, text))
            if blob is not None:
                cur.execute("INSERT INTO memory_vectors(item_id,vec) VALUES(?,?)", (item, blob))

    @staticmethod
    def _clear_document(cur: sqlite3.Cursor, parent: str, has_fts: bool) -> None:
        # Dedup may have merged an insight into a chunk row, replacing source_task_id: match chunk ids too.
        doc = parent.removeprefix("doc_parent:")
        stem = f"doc:{doc}:"
        rows = cur.execute(
            "SELECT s.item_id, s.source_task_id, s.metadata_json, m.category FROM semantic_memories s "
            "LEFT JOIN memories m ON m.item_id=s.item_id WHERE s.source_task_id=? OR (s.item_id>=? AND s.item_id<?)",
            (parent, stem, stem[:-1] + ";"),  # ";" sorts right after ":"
        ).fetchall()
        tables = ["semantic_memories", "memories", "memory_vectors", *(["semantic_fts"] if has_fts else [])]
        for item, source_task_id, meta_json, category in rows:
            # ASCII digits only: "doc:a.md:" also prefixes the chunks of a file named "a.md:b.md"
            chunk_id = item.startswith(stem) and re.fullmatch("[0-9]+", item.removeprefix(stem)) is not None
            if source_task_id != parent and not chunk_id:
                continue
            meta = KnowledgeIngester._metadata(meta_json)
            source = meta.get("source")
            # `doc` is the source, after the checkout hash in a shared DB. Any other source is an insight's own.
            ours = isinstance(source, str) and (doc == source or re.fullmatch("[0-9a-f]{64}:" + re.escape(source), doc) is not None)
            # memories.category: v0.3.0-v0.4.4 chunks have none in metadata; a dedup merge overwrites both.
            if chunk_id and category == "brownfield_doc" and ours:
                for table in tables:
                    cur.execute(f"DELETE FROM {table} WHERE item_id=?", (item,))
                continue
            # Not a chunk, so an insight: unlink it from the document and move it off a chunk id.
            kept = f"ins-{item}" if chunk_id else item
            while kept != item and cur.execute("SELECT 1 FROM memories WHERE item_id=?", (kept,)).fetchone():
                kept = f"ins-{kept}"
            kept_meta = json.dumps({k: v for k, v in meta.items() if not (k in ("task_id", "source_task_id") and v == parent)})
            # A merge left the chunk's embedding on the row; the insight's own is in memory_vectors.
            # Beside a NULL embedding that vector may be of older content: drop it.
            cur.execute(
                "UPDATE semantic_memories SET embedding=CASE WHEN embedding IS NOT NULL THEN "
                "COALESCE((SELECT vec FROM memory_vectors WHERE item_id=?),embedding) END,"
                "source_task_id=NULLIF(source_task_id,?) WHERE item_id=?",
                (item, parent, item),
            )
            cur.execute(
                "DELETE FROM memory_vectors WHERE item_id IN (SELECT item_id FROM semantic_memories WHERE item_id=? AND embedding IS NULL)",
                (item,),
            )
            for table in ("semantic_memories", "memories"):
                cur.execute(f"UPDATE {table} SET metadata_json=? WHERE item_id=?", (kept_meta, item))
            for table in tables:
                cur.execute(f"UPDATE {table} SET item_id=? WHERE item_id=?", (kept, item))
        cur.execute("DELETE FROM traces WHERE task_id=?", (parent,))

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
