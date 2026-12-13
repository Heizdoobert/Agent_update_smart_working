"""Semantic Memory: persistent SQLite (WAL) with FTS5/BM25 keyword + vector hybrid retrieval.

Architecture (zero-dependency, graceful fallback):
- Keyword branch: FTS5 virtual table, or PurePythonBM25 when FTS5 is unavailable.
- Vector branch: float32 embeddings in the `semantic_memories.embedding` BLOB column
  (arctic-embed-xs, 384-dim). If fastembed is missing the branch is skipped and
  search degrades to 100% keyword ranking without crashing.
- Fusion: Reciprocal Rank Fusion (RRF, k=60) over the two ranked lists.
- Parent-Child Expansion: top-3 results pull their parent trace/recipe from the
  episodic tables (budgeted via ContextBudget.EPISODIC_PARENT_BYTES).
- Lost-in-the-Middle ordering: Top1 first, Top2 last, rest in the middle.
"""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import subprocess
import sys
import time
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from agent_system.core.contracts import MemoryItem
from agent_system.core.truncator import ContextBudget, StructuralTruncator
from agent_system.memory import embedder
from agent_system.metrics import RuntimeTelemetryCollector, get_default_telemetry
from agent_system.storage.sqlite_store import SQLiteStore


def git_toplevel(root: str | Path) -> Path | None:
    """Git checkout root containing ``root``; None when not inside a git repo (no scope, silent).

    A git failure (git missing, timeout, unreadable repo) also returns None, but warns on
    stderr: the search then covers every checkout, and the user should know why.
    """
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"warning: memory checkout scope not applied (git failed: {exc})", file=sys.stderr)
        return None
    if out.returncode != 0:
        if "not a git repository" not in out.stderr.lower():
            print(f"warning: memory checkout scope not applied (git: {out.stderr.strip()[:200]})", file=sys.stderr)
        return None
    top = out.stdout.strip()
    return Path(top) if top else None


def checkout_key(path: str | Path) -> str:
    """Checkout tag stored in memory metadata (``checkout``); same form as sdk/ingestion uses."""
    return os.path.normcase(str(Path(path).resolve()))


def _checkout_clause(tag: str, untagged: bool) -> str:
    """SQL condition on a checkout tag; with ``untagged`` rows that have no tag also match."""
    if untagged:
        return f"({tag} IS NULL OR {tag} = ?)"
    return f"{tag} = ?"


def checkout_of(root: str | Path) -> str:
    """Tag for writes: the git checkout containing ``root``, else ``root`` itself."""
    return checkout_key(git_toplevel(root) or root)


RRF_K = 60  # standard RRF constant
DEDUP_THRESHOLD = 0.90  # cosine >= this merges into the existing record instead of inserting

# ── Polarity-aware dedup guards (v0.5) ─────────────────────────────────────
# Words/tokens whose presence flips the meaning of a memory. Counting total
# occurrences (not unique tokens) lets "not not" double-negations cancel out.
# Tokens are matched in NORMALIZED ASCII form (diacritics stripped), so the
# lists below are plain ASCII: "đừng" -> "dung", "không" -> "khong", "bật" -> "bat".
_POLARITY_NEGATIONS = frozenset(
    {
        "not", "never", "no", "dont", "cannot", "cant",
        "without", "avoid", "forbid", "instead", "deprecated", "remove", "drop",
        "khong", "dung", "cam", "tranh", "thay",
    }
)
# Multi-word negations that tokenizer splitting would break up — matched as
# lowercase phrases against the normalized text instead.
_POLARITY_NEGATION_PHRASES = ("loai bo", "go bo")
# Antonym pairs (A, B): A on one side + B on the other => semantic conflict.
# Both sides in normalized ASCII form ("bật"/"tắt" -> "bat"/"tat").
_POLARITY_ANTONYM_TOKENS: tuple[tuple[str, str], ...] = (
    ("enable", "disable"),
    ("allow", "deny"),
    ("true", "false"),
    ("include", "exclude"),
    ("always", "never"),
    ("bat", "tat"),
)
_POLARITY_ANTONYM_PHRASES: tuple[tuple[str, str], ...] = (("cho phep", "cam"),)

_TOKEN_RE = re.compile(r"[a-z0-9']+")


def _normalize_ascii(text: str) -> str:
    """Lowercase + strip diacritics (VN/EN accents) so tokenization is stable.

    ``đừng`` -> ``dung``, ``không`` -> ``khong``, ``bật`` -> ``bat``,
    ``cho phép`` -> ``cho phep``. Non-latin characters drop out of the
    token stream entirely.
    """
    decomposed = unicodedata.normalize("NFKD", text.lower())
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    # "đ" (U+0111) does NOT decompose under NFKD (the stroke is part of the
    # base character) — map it explicitly so "đừng" -> "dung" matches the list.
    stripped = stripped.replace("đ", "d")
    # Drop apostrophes so "don't"/"can't" match the ASCII "dont"/"cant" entries.
    return stripped.replace("'", "")


def _has_polarity_conflict(text_a: str, text_b: str) -> bool:
    """Return True when two candidate memories likely mean the OPPOSITE thing.

    Two signals, both computed on normalized (diacritic-free, lowercased) text:

    1. Negation parity — total occurrences of negation words (token list +
       multi-word phrases). If one text has an odd count and the other an even
       count, one of them is asserting the opposite of the other.
    2. Antonym swap — one side uses word A, the other side uses its antonym B
       (e.g. "enable" vs "disable", "bật" vs "tắt", "cho phép" vs "cấm").

    Used as a dedup guard: near-duplicate embeddings of opposite meaning
    (e.g. "always enable X" vs "never enable X") must NOT be merged.
    """
    a = _normalize_ascii(text_a)
    b = _normalize_ascii(text_b)
    tokens_a = set(_TOKEN_RE.findall(a))
    tokens_b = set(_TOKEN_RE.findall(b))

    # 1. Negation parity (total occurrences, double-negations cancel).
    def _neg_count(text: str) -> int:
        n = 0
        for t in _TOKEN_RE.findall(text):
            if t in _POLARITY_NEGATIONS:
                n += 1
        for phrase in _POLARITY_NEGATION_PHRASES:
            n += text.count(phrase)
        return n

    if _neg_count(a) % 2 != _neg_count(b) % 2:
        return True

    # 2. Antonym pairs (single tokens).
    for token_a, token_b in _POLARITY_ANTONYM_TOKENS:
        if (token_a in tokens_a and token_b in tokens_b) or (token_a in tokens_b and token_b in tokens_a):
            return True

    # 3. Antonym pairs (multi-word phrases).
    for phrase_a, phrase_b in _POLARITY_ANTONYM_PHRASES:
        if (phrase_a in a and phrase_b in b) or (phrase_a in b and phrase_b in a):
            return True

    return False


class PurePythonBM25:
    """Pure-Python in-memory inverted index with BM25 ranking when FTS5 is missing."""

    def __init__(self, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = k1
        self.b = b
        self.docs: dict[str, MemoryItem] = {}
        self.doc_lengths: dict[str, int] = {}
        self.total_doc_len: int = 0
        self.avg_doc_len: float = 0.0
        self.inverted_index: dict[str, dict[str, int]] = defaultdict(dict)  # term -> {doc_id: freq}
        self.doc_count: int = 0

    def _tokenize(self, text: str) -> list[str]:
        return re.findall(r"\w+", text.lower(), re.UNICODE)

    def add_document(self, item: MemoryItem) -> None:
        if item.item_id in self.docs:
            old_item = self.docs[item.item_id]
            old_len = self.doc_lengths.get(item.item_id, 0)
            self.total_doc_len -= old_len
            # Targeted term cleanup instead of scanning entire vocabulary
            for term in set(self._tokenize(old_item.content)):
                if term in self.inverted_index:
                    self.inverted_index[term].pop(item.item_id, None)

        self.docs[item.item_id] = item
        tokens = self._tokenize(item.content)
        length = len(tokens)
        self.doc_lengths[item.item_id] = length
        self.total_doc_len += length

        counts = Counter(tokens)
        for term, freq in counts.items():
            self.inverted_index[term][item.item_id] = freq

        self.doc_count = len(self.docs)
        self.avg_doc_len = self.total_doc_len / max(1, self.doc_count)

    def search(
        self, query: str, category: str | None = None, top_k: int = 3
    ) -> list[MemoryItem]:
        query_terms = self._tokenize(query)
        if not query_terms or self.doc_count == 0:
            return []

        scores: dict[str, float] = defaultdict(float)

        for term in query_terms:
            if term not in self.inverted_index:
                continue
            matching_docs = self.inverted_index[term]
            df = len(matching_docs)
            # IDF with standard smoothing
            idf = math.log((self.doc_count - df + 0.5) / (df + 0.5) + 1.0)

            for doc_id, tf in matching_docs.items():
                doc = self.docs[doc_id]
                if category and doc.category != category:
                    continue

                doc_len = self.doc_lengths.get(doc_id, 1)
                num = tf * (self.k1 + 1)
                den = tf + self.k1 * (1 - self.b + self.b * (doc_len / max(1.0, self.avg_doc_len)))
                scores[doc_id] += idf * (num / den)

        ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)[:top_k]
        result: list[MemoryItem] = []
        for doc_id, score in ranked:
            item = self.docs[doc_id]
            # Preserve ALL fields (reinforcement_count + parent lineage), not just
            # the base 6. Rebuilding with only item_id/content/category/score/
            # timestamp/metadata silently reset reinforcement_count->1 and dropped
            # source_task_id/source_issue_key, making the no-FTS5 branch non-
            # equivalent to _row_to_item (FTS5 path) and breaking prior estimation
            # + parent expansion on the fallback. score/timestamp are overridden
            # below (ranked BM25 score); everything else carries over verbatim.
            result.append(
                MemoryItem(
                    item_id=item.item_id,
                    content=item.content,
                    category=item.category,
                    score=round(score, 4),
                    timestamp=item.timestamp,
                    metadata=item.metadata,
                    source_task_id=item.source_task_id,
                    source_issue_key=item.source_issue_key,
                    reinforcement_count=item.reinforcement_count,
                )
            )
        return result


def _row_to_item(row: sqlite3.Row) -> MemoryItem:
    """Build a MemoryItem from a keyword row, hydrating parent-child fields from metadata."""
    meta = json.loads(row["metadata_json"] or "{}")
    row_keys = row.keys()
    src_task = row["source_task_id"] if "source_task_id" in row_keys else None
    src_issue = row["source_issue_key"] if "source_issue_key" in row_keys else None
    raw_rc = row["reinforcement_count"] if "reinforcement_count" in row_keys else None
    source_task_id = src_task or meta.get("source_task_id") or meta.get("task_id")
    source_issue_key = src_issue or meta.get("source_issue_key") or meta.get("issue_key")
    meta.setdefault("source_task_id", source_task_id)
    meta.setdefault("source_issue_key", source_issue_key)
    return MemoryItem(
        item_id=row["item_id"],
        category=row["category"],
        content=row["content"],
        score=abs(float(row["rank"])) if "rank" in row_keys else 1.0,
        timestamp=row["timestamp"],
        metadata=meta,
        source_task_id=source_task_id,
        source_issue_key=source_issue_key,
        reinforcement_count=int(raw_rc) if raw_rc is not None else 1,
    )


class SemanticMemory:
    """Hybrid Semantic Memory: SQLite FTS5 + optional vector search, fused with RRF.

    All state persists to the SQLite DB (WAL mode), so memories survive process
    restarts; the in-memory BM25 index is rebuilt from `semantic_memories` on
    construction and only used when FTS5 is unavailable.
    """

    def __init__(
        self,
        store: SQLiteStore | None = None,
        telemetry: RuntimeTelemetryCollector | None = None,
    ) -> None:
        self.store = store or SQLiteStore()
        self._telemetry = telemetry if telemetry is not None else get_default_telemetry()
        self.has_fts5 = self._check_and_init_fts5()
        self.fallback_bm25 = PurePythonBM25()
        self._ensure_legacy_rows()
        if not self.has_fts5:
            self._load_fallback_from_db()

    # ── Schema ────────────────────────────────────────────────────────────

    def _check_and_init_fts5(self) -> bool:
        """Attempt to initialize FTS5 virtual table. Return False if module unavailable."""
        try:
            with self.store.transaction() as cur:
                cur.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS semantic_fts USING fts5(
                        item_id UNINDEXED,
                        category,
                        content,
                        tokenize='porter unicode61'
                    );
                    """
                )
            return True
        except sqlite3.OperationalError:
            # FTS5 module not compiled in SQLite
            return False

    def _ensure_legacy_rows(self) -> None:
        """Copy rows from the legacy `memories` table into `semantic_memories` once (safe migration)."""

        def _migrate(cur: sqlite3.Cursor) -> None:
            cur.execute("SELECT COUNT(*) AS n FROM memories;")
            legacy = cur.fetchone()["n"]
            cur.execute("SELECT COUNT(*) AS n FROM semantic_memories;")
            new_count = cur.fetchone()["n"]
            if legacy == 0 or new_count >= legacy:
                return
            cur.execute(
                """
                INSERT OR IGNORE INTO semantic_memories
                    (item_id, content, source_task_id, source_issue_key, reinforcement_count, metadata_json, updated_at)
                SELECT
                    item_id,
                    content,
                    COALESCE(json_extract(metadata_json, '$.task_id'), json_extract(metadata_json, '$.source_task_id')),
                    json_extract(metadata_json, '$.issue_key'),
                    1,
                    metadata_json,
                    timestamp
                FROM memories;
                """
            )

        self.store.execute_with_retry(_migrate)

    def _load_fallback_from_db(self, checkout: str | None = None, untagged: bool = False) -> PurePythonBM25:
        """Sync persistent semantic_memories into the in-memory pure-Python BM25 index."""

        index = PurePythonBM25()

        def _load(cur: sqlite3.Cursor) -> None:
            sql = "SELECT item_id, content, metadata_json, updated_at, reinforcement_count FROM semantic_memories"
            if checkout is None:
                cur.execute(sql)
            else:
                cur.execute(sql + " WHERE " + _checkout_clause("json_extract(metadata_json, '$.checkout')", untagged), (checkout,))
            rows = cur.fetchall()
            for r in rows:
                meta = json.loads(r["metadata_json"] or "{}")
                item = MemoryItem(
                    item_id=r["item_id"],
                    category=meta.get("category", "general"),
                    content=r["content"],
                    score=1.0,
                    timestamp=r["updated_at"] or 0.0,
                    metadata=meta,
                    source_task_id=meta.get("source_task_id") or meta.get("task_id"),
                    source_issue_key=meta.get("source_issue_key") or meta.get("issue_key"),
                    reinforcement_count=int(r["reinforcement_count"]),
                )
                index.add_document(item)

        self.store.execute_with_retry(_load)
        if checkout is None:
            self.fallback_bm25 = index
        return index

    # ── Write path (with semantic dedup) ─────────────────────────────────

    def index_document(
        self,
        item_id: str,
        content: str,
        category: str = "general",
        score: float = 1.0,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """Index a document into semantic memory.

        Writes to `semantic_memories` (persistent) + `memories` (legacy/keyword)
        + FTS5; computes an embedding when the embedder is available and runs
        semantic deduplication (cosine >= 0.90 merges into the existing row).
        """
        now = time.time()
        meta = dict(metadata or {})
        meta.setdefault("category", category)
        source_task_id = meta.get("source_task_id") or meta.get("task_id")
        source_issue_key = meta.get("source_issue_key") or meta.get("issue_key")
        meta_json = json.dumps(meta, ensure_ascii=False)
        item = MemoryItem(
            item_id=item_id,
            content=content,
            category=category,
            score=score,
            timestamp=now,
            metadata=meta,
            source_task_id=source_task_id,
            source_issue_key=source_issue_key,
        )

        embedding_blob: bytes | None = None
        vecs = embedder.embed([content])
        if vecs:
            embedding_blob = embedder.pack(vecs[0])

        new_checkout = meta.get("checkout")
        owner = self.store.execute_with_retry(
            lambda cur: cur.execute("SELECT metadata_json FROM memories WHERE item_id = ?;", (item_id,)).fetchone()
        )
        if owner is not None:
            # A write never changes an existing row's checkout: a tagged row is refused for any other
            # writer, tagged or not. Untagged onto untagged stays a plain overwrite.
            old_checkout = json.loads(owner[0] or "{}").get("checkout")
            if old_checkout is not None and old_checkout != new_checkout:
                raise ValueError(f"item id {item_id!r} already belongs to another checkout; use a different id")

        merged_id = self._dedupe_or_none(content, embedding_blob, category, meta, now)

        def _persist(cur: sqlite3.Cursor) -> None:
            # 1. Persistent semantic table
            if merged_id is not None:
                # Dedup hit: refresh the canonical row instead of inserting a duplicate
                cur.execute(
                    """
                    UPDATE semantic_memories SET
                        content = ?,
                        source_task_id = COALESCE(?, source_task_id),
                        source_issue_key = COALESCE(?, source_issue_key),
                        reinforcement_count = reinforcement_count + 1,
                        metadata_json = ?,
                        updated_at = ?
                    WHERE item_id = ?;
                    """,
                    (content, source_task_id, source_issue_key, meta_json, now, merged_id),
                )
                canonical_id = merged_id
            else:
                cur.execute(
                    """
                    INSERT OR REPLACE INTO semantic_memories
                        (item_id, content, embedding, source_task_id, source_issue_key,
                         reinforcement_count, metadata_json, updated_at)
                    VALUES (?, ?, ?, ?, ?, 1, ?, ?);
                    """,
                    (item_id, content, embedding_blob, source_task_id, source_issue_key, meta_json, now),
                )
                canonical_id = item_id

            # 2. Legacy memories table (keyword source of truth for FTS5)
            cur.execute(
                """
                INSERT INTO memories (item_id, category, content, score, timestamp, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(item_id) DO UPDATE SET
                    category = excluded.category,
                    content = excluded.content,
                    score = excluded.score,
                    timestamp = excluded.timestamp,
                    metadata_json = excluded.metadata_json;
                """,
                (canonical_id, category, content, score, now, meta_json),
            )
            # 3. FTS5 virtual table sync
            if self.has_fts5:
                cur.execute("DELETE FROM semantic_fts WHERE item_id = ?;", (canonical_id,))
                cur.execute(
                    "INSERT INTO semantic_fts (item_id, category, content) VALUES (?, ?, ?);",
                    (canonical_id, category, content),
                )

        self.store.execute_with_retry(_persist)

        # 4. In-memory BM25 fallback index (keyed by canonical id)
        if merged_id is not None:
            item = MemoryItem(
                **{**item.__dict__, "item_id": merged_id, "reinforcement_count": 2}
            )
        self.fallback_bm25.add_document(item)

        # 5. Vector table (kept for backward compat with old readers)
        if embedding_blob is not None:
            self.store.execute_with_retry(
                lambda cur: cur.execute(
                    "INSERT OR REPLACE INTO memory_vectors (item_id, vec) VALUES (?, ?);",
                    (merged_id or item_id, embedding_blob),
                )
            )

    def _dedupe_or_none(
        self,
        content: str,
        embedding_blob: bytes | None,
        category: str,
        meta: dict[str, Any],
        now: float,
    ) -> str | None:
        """Return the item_id of an existing near-duplicate (cosine >= threshold), else None.

        Runs before the write so a merge happens in the same transaction.
        """
        if embedding_blob is None:
            return None

        # v0.5 polarity/issue guards: a near-duplicate must not be merged when
        # it means the opposite (negation/antonym) or belongs to a different
        # issue lineage (different source_issue_key).
        new_issue_key: str | None = None
        if meta is not None:
            new_issue_key = meta.get("source_issue_key") or meta.get("issue_key")
            if new_issue_key is not None:
                new_issue_key = str(new_issue_key)

        new_checkout = meta.get("checkout") if meta is not None else None

        def _scan(cur: sqlite3.Cursor) -> str | None:
            # IS is NULL-safe: untagged rows match an untagged new item, tagged rows only their own checkout.
            rows = cur.execute(
                "SELECT item_id, embedding, content, source_issue_key FROM semantic_memories "
                "WHERE embedding IS NOT NULL AND json_extract(metadata_json, '$.checkout') IS ?;",
                (new_checkout,),
            ).fetchall()
            new_vec = embedder.unpack(embedding_blob)
            best_id: str | None = None
            best_sim = DEDUP_THRESHOLD
            for r in rows:
                sim = embedder.cosine(new_vec, embedder.unpack(r["embedding"]))
                if sim >= best_sim:
                    row_issue = r["source_issue_key"]
                    if new_issue_key and row_issue and str(row_issue) != new_issue_key:
                        continue  # different issue lineage — never cross-merge
                    if _has_polarity_conflict(content, r["content"] or ""):
                        continue  # opposite meaning — keep as separate records
                    best_sim = sim
                    best_id = r["item_id"]
            return best_id

        return self.store.execute_with_retry(_scan)

    # ── Read path: hybrid RRF search ─────────────────────────────────────

    def search(
        self,
        query: str,
        category: str | None = None,
        top_k: int = 10,
        max_bytes: int = StructuralTruncator.DEFAULT_MAX_BYTES,
        expand_parents: bool = True,
        *,
        checkout: str | Path | None = None,
        include_untagged: bool = False,
    ) -> list[MemoryItem]:
        """Hybrid search: keyword (FTS5/BM25) + vector, fused with Reciprocal Rank Fusion.

        - ``checkout``: keep only items tagged with this checkout. Items with no checkout tag
          are dropped unless ``include_untagged`` (pre-checkout rows cannot be attributed).

        - Keyword branch: Top-25 ranked list (rank_kw starting at 1).
        - Vector branch: Top-25 cosine-similarity list (rank_vec starting at 1);
          skipped entirely when the embedder is unavailable (pure keyword RRF).
        - rrf_score = 1/(60+rank_kw) + 1/(60+rank_vec), missing branch omitted.
        - Top-3 results get parent-child context expansion (traces / recipes)
          when expand_parents=True; rank 4+ are clamped to short insight text.
        - Results are truncated to max_bytes total (UTF-8 + code-fence safe).
        """
        scope: dict[str, Any] = (
            {"checkout": checkout_key(checkout), "untagged": include_untagged} if checkout is not None else {}
        )
        pool = 25
        t0 = time.perf_counter()
        kw_ranked = self._keyword_search(query, category, top_k=pool, **scope)
        vec_ranked = self._vector_search(query, category, top_k=pool, **scope)

        kw_scores = {item.item_id: item for item in kw_ranked}
        vec_scores = {item.item_id: item for item in vec_ranked}

        rrf: dict[str, float] = defaultdict(float)
        for rank, item_id in enumerate(kw_ranked, start=1):
            rrf[item_id.item_id] += 1.0 / (RRF_K + rank)
        for rank, item_id in enumerate(vec_ranked, start=1):
            rrf[item_id.item_id] += 1.0 / (RRF_K + rank)

        ranked_ids = sorted(rrf.keys(), key=lambda i: rrf[i], reverse=True)[:top_k]
        results: list[MemoryItem] = []
        parent_expansion_bytes = 0
        for idx, rid in enumerate(ranked_ids, start=1):
            base = kw_scores.get(rid)
            if base is None:
                base = vec_scores[rid]  # guaranteed present: rrf keys come from one of the two lists
            item, parent_bytes = self._finalize_item(base, idx, rrf[rid], expand_parents)
            results.append(item)
            parent_expansion_bytes += parent_bytes

        # Runtime telemetry: latency spans keyword + vector + RRF fusion + parent
        # expansion; never let an accounting error break the search path.
        try:
            self._telemetry.record_rrf_search(
                (time.perf_counter() - t0) * 1000.0, parent_expansion_bytes
            )
        except Exception:
            pass  # telemetry is best-effort

        return self._truncate_results(results, max_bytes)

    def _finalize_item(
        self, base: MemoryItem, rank: int, rrf_score: float, expand_parents: bool
    ) -> tuple[MemoryItem, int]:
        """Attach parent-child context (top 3) or clamp to insight size (rank 4+).

        Returns the item plus the UTF-8 byte count of the parent context attached
        (0 when no parent expansion happened) for runtime telemetry accounting.
        """
        if rank > 3 or not expand_parents:
            content = base.content
            if rank > 3:
                content = StructuralTruncator.truncate_chars(
                    content, max_chars=max(ContextBudget.INSIGHT_MAX_CHARS, 64)
                )
            return (
                MemoryItem(
                    item_id=base.item_id,
                    content=content,
                    category=base.category,
                    score=round(rrf_score, 6),
                    timestamp=base.timestamp,
                    metadata=base.metadata,
                    source_task_id=base.source_task_id,
                    source_issue_key=base.source_issue_key,
                    reinforcement_count=base.reinforcement_count,
                ),
                0,
            )

        parent = ""
        if base.source_issue_key:
            recipe = self._lookup_recipe(base.source_issue_key)
            if recipe:
                parent = f"[RECOVERY RECIPE {base.source_issue_key}]\n{recipe}"
        if base.source_task_id:
            trace_text = self._fetch_trace_text(base.source_task_id)
            if trace_text:
                trace_text = StructuralTruncator.truncate_text(
                    trace_text, max_bytes=ContextBudget.EPISODIC_PARENT_BYTES
                )
                parent = (parent + "\n\n" if parent else "") + (
                    f"[PARENT TRACE {base.source_task_id}]\n{trace_text}"
                )

        content = base.content
        if parent:
            content = f"{content}\n\n{parent}"
        return (
            MemoryItem(
                item_id=base.item_id,
                content=content,
                category=base.category,
                score=round(rrf_score, 6),
                timestamp=base.timestamp,
                metadata=base.metadata,
                source_task_id=base.source_task_id,
                source_issue_key=base.source_issue_key,
                reinforcement_count=base.reinforcement_count,
            ),
            len(parent.encode("utf-8")) if parent else 0,
        )

    def _lookup_recipe(self, issue_key: str) -> str | None:
        def _get(cur: sqlite3.Cursor) -> str | None:
            row = cur.execute(
                "SELECT recipe FROM recovery_recipes WHERE issue_key = ?;", (issue_key,)
            ).fetchone()
            return row["recipe"] if row else None

        try:
            return self.store.execute_with_retry(_get)
        except sqlite3.OperationalError:
            return None  # table absent (pre-migration DB)

    def _fetch_trace_text(self, task_id: str) -> str | None:
        def _get(cur: sqlite3.Cursor) -> str | None:
            rows = cur.execute(
                """
                SELECT action, observation FROM traces
                WHERE task_id = ? ORDER BY step_index ASC;
                """,
                (task_id,),
            ).fetchall()
            if not rows:
                return None
            lines = [f"step {i}: {r['action']} -> {r['observation']}" for i, r in enumerate(rows)]
            return "\n".join(lines)

        try:
            return self.store.execute_with_retry(_get)
        except sqlite3.OperationalError:
            return None

    # ── Keyword branch ────────────────────────────────────────────────────

    def _keyword_search(
        self, query: str, category: str | None, top_k: int, checkout: str | None = None, untagged: bool = False
    ) -> list[MemoryItem]:
        if self.has_fts5:
            try:
                return self._search_fts5(query, category=category, top_k=top_k, checkout=checkout, untagged=untagged)
            except sqlite3.OperationalError:
                pass  # degrade to pure-Python BM25
        index = self._load_fallback_from_db(checkout, untagged)
        return index.search(query, category=category, top_k=top_k)

    def _search_fts5(
        self,
        query: str,
        category: str | None = None,
        top_k: int = 3,
        checkout: str | None = None,
        untagged: bool = False,
    ) -> list[MemoryItem]:
        # Sanitize query for FTS5 (escape quotes, split words)
        words = re.findall(r"\w+", query, re.UNICODE)
        if not words:
            return []
        sanitized = " OR ".join(f'"{w}"' for w in words)

        def _query_db(cur: sqlite3.Cursor) -> list[MemoryItem]:
            sql = """
                SELECT f.item_id, f.category, f.content, bm25(semantic_fts) as rank,
                       m.metadata_json, m.timestamp,
                       s.source_task_id, s.source_issue_key, s.reinforcement_count
                FROM semantic_fts f
                JOIN memories m ON f.item_id = m.item_id
                LEFT JOIN semantic_memories s ON s.item_id = f.item_id
                WHERE semantic_fts MATCH ?
            """
            params: list[str | int] = [sanitized]
            if category:
                sql += " AND f.category = ?"
                params.append(category)
            if checkout is not None:
                sql += " AND " + _checkout_clause("json_extract(m.metadata_json, '$.checkout')", untagged)
                params.append(checkout)
            cur.execute(sql + " ORDER BY rank ASC LIMIT ?", [*params, top_k])

            return [_row_to_item(r) for r in cur.fetchall()]

        return self.store.execute_with_retry(_query_db)

    # ── Vector branch ─────────────────────────────────────────────────────

    def _vector_search(
        self, query: str, category: str | None, top_k: int, checkout: str | None = None, untagged: bool = False
    ) -> list[MemoryItem]:
        """Brute-force cosine over stored vectors. ponytail: O(n) scan, add ANN past ~10k rows."""
        qv = embedder.embed([query], query=True)
        if not qv:
            return []

        def _load(cur: sqlite3.Cursor) -> list[sqlite3.Row]:
            sql = (
                "SELECT m.item_id, m.category, m.content, m.timestamp, m.metadata_json, v.vec, "
                "s.reinforcement_count "
                "FROM memory_vectors v JOIN memories m ON m.item_id = v.item_id "
                "LEFT JOIN semantic_memories s ON s.item_id = v.item_id"
            )
            filters = []
            params = []
            if category:
                filters.append("m.category = ?")
                params.append(category)
            if checkout is not None:
                filters.append(_checkout_clause("json_extract(m.metadata_json, '$.checkout')", untagged))
                params.append(checkout)
            if filters:
                sql += " WHERE " + " AND ".join(filters)
            cur.execute(sql, params)
            return cur.fetchall()

        rows = self.store.execute_with_retry(_load)
        scored = sorted(
            ((embedder.cosine(qv[0], embedder.unpack(r["vec"])), r) for r in rows),
            key=lambda x: x[0],
            reverse=True,
        )[:top_k]
        results: list[MemoryItem] = []
        for s, r in scored:
            meta = json.loads(r["metadata_json"] or "{}")
            # Hydrate parent-child keys exactly like the keyword branch
            # (_row_to_item) so a vector-only hit still expands its parent.
            results.append(
                MemoryItem(
                    item_id=r["item_id"],
                    category=r["category"],
                    content=r["content"],
                    score=round(s, 4),
                    timestamp=r["timestamp"],
                    metadata=meta,
                    source_task_id=meta.get("source_task_id") or meta.get("task_id"),
                    source_issue_key=meta.get("source_issue_key") or meta.get("issue_key"),
                    reinforcement_count=int(r["reinforcement_count"])
                    if r["reinforcement_count"] is not None
                    else 1,
                )
            )
        return results

    # ── Budget & prompt formatting ────────────────────────────────────────

    def _truncate_results(
        self, results: list[MemoryItem], max_bytes: int
    ) -> list[MemoryItem]:
        truncated_results: list[MemoryItem] = []
        used_bytes = 0

        for item in results:
            item_bytes = len(item.content.encode("utf-8"))
            remaining_bytes = max_bytes - used_bytes
            if remaining_bytes <= 64:
                break

            if item_bytes > remaining_bytes:
                safe_content = StructuralTruncator.truncate_text(
                    item.content, max_bytes=remaining_bytes
                )
                truncated_item = MemoryItem(
                    item_id=item.item_id,
                    content=safe_content,
                    category=item.category,
                    score=item.score,
                    timestamp=item.timestamp,
                    metadata=item.metadata,
                    source_task_id=item.source_task_id,
                    source_issue_key=item.source_issue_key,
                    reinforcement_count=item.reinforcement_count,
                )
                truncated_results.append(truncated_item)
                used_bytes += len(safe_content.encode("utf-8"))
                break
            else:
                truncated_results.append(item)
                used_bytes += item_bytes

        return truncated_results

    def format_for_prompt(
        self,
        results: list[MemoryItem] | None = None,
        query: str = "",
        *,
        checkout: str | Path | None = None,
    ) -> str:
        """Format search results for System Prompt injection with anti 'Lost in the Middle' ordering.

        Top 1 (with parent context) goes FIRST, Top 2 goes LAST, the rest in
        the middle. The whole block is truncated to ContextBudget.TOTAL_MEMORY_PROMPT_BYTES.
        """
        if results is None and query:
            scope: dict[str, Any] = {"checkout": checkout, "include_untagged": True} if checkout is not None else {}
            results = self.search(query, top_k=10, expand_parents=True, **scope)
        if not results:
            return ""

        if len(results) == 1:
            ordered = list(results)
        elif len(results) == 2:
            ordered = [results[0], results[1]]
        else:
            ordered = [results[0], *results[2:], results[1]]

        blocks = [f"## Long-term Memory {i} (item: {r.item_id})\n{r.content}" for i, r in enumerate(ordered, 1)]
        joined = "\n\n".join(blocks)
        return StructuralTruncator.truncate_text(
            joined, max_bytes=ContextBudget.TOTAL_MEMORY_PROMPT_BYTES
        )
