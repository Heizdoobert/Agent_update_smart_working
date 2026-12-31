"""Semantic Memory: persistent SQLite (WAL) with FTS5/BM25 keyword + vector hybrid retrieval.

Architecture (zero-dependency, graceful fallback):
- Keyword branch: FTS5 virtual table, or PurePythonBM25 when FTS5 is unavailable.
- Vector branch: float32 embeddings in the `semantic_memories.embedding` BLOB column
  (arctic-embed-xs, 384-dim). If fastembed is missing the branch is skipped and
  search degrades to 100% keyword ranking without crashing.
- Ranking: cosine + 0.1 * graph centrality; Reciprocal Rank Fusion (RRF, k=60) without an embedder.
- Deep search (``deep=True``): also the 1-hop graph neighbours of the top 3.
- Parent-Child Expansion: top-3 results pull their parent trace/recipe from the
  episodic tables (budgeted via ContextBudget.EPISODIC_PARENT_BYTES).
- Lost-in-the-Middle ordering: Top1 first, Top2 last, rest in the middle.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from agent_system.core.contracts import MemoryItem
from agent_system.core.retrieval import RRF_K
from agent_system.core.truncator import ContextBudget, StructuralTruncator
from agent_system.memory import embedder
from agent_system.memory.bm25 import PurePythonBM25
from agent_system.memory.episodic import lookup_recipe_row, trace_rows
from agent_system.memory.graph import centrality, neighbours
from agent_system.memory.polarity import _has_polarity_conflict
from agent_system.memory.polarity import _normalize_ascii as _normalize_ascii  # re-export for callers
from agent_system.metrics import RuntimeTelemetryCollector, get_default_telemetry
from agent_system.storage.sqlite_store import SQLiteStore

DEDUP_THRESHOLD = 0.90  # cosine >= this merges into the existing record instead of inserting
CENTRALITY_WEIGHT = 0.1


_warned_global: set[Path] = set()  # workspace DBs already warned about, once per process


def resolve_db_path(root: str | Path, db_path: str | Path | None = None) -> Path | None:
    """DB shared by init, CLI and MCP; None means the SQLiteStore default.

    An explicit ``db_path`` or ``AGENT_SYSTEM_DB_DIR`` wins. Otherwise the nearest directory
    from ``root`` upward (never $HOME) holding ``.agent/memory.db`` or ``.agent/rules.md`` is
    the workspace, and its ``.agent/memory.db`` is used.
    """
    if db_path is not None:
        return Path(db_path).resolve()
    if os.environ.get("AGENT_SYSTEM_DB_DIR"):
        return None
    start, home = Path(root).resolve(), Path.home().resolve()
    for directory in (start, *start.parents):
        agent = directory / ".agent"
        if directory != home and ((agent / "memory.db").is_file() or (agent / "rules.md").is_file()):
            path = agent / "memory.db"
            _warn_global_db(path)
            return path
    return None


def _warn_global_db(workspace_db: Path) -> None:
    """Say on stderr that memories in the global DB are not searched here. Reads it read-only."""
    global_db = Path.home() / ".agent_system" / "agent_system.db"
    if workspace_db in _warned_global or not global_db.is_file():
        return
    try:
        conn = sqlite3.connect(f"{global_db.resolve().as_uri()}?mode=ro", uri=True)
        try:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            # sessions always live in the global DB, so only memory tables count as data
            has_data = any(
                conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
                for table in ("semantic_memories", "memories", "recovery_recipes", "checkout_recipes")
                if table in tables
            )
        finally:
            conn.close()
    except sqlite3.Error:
        return
    if has_data:
        _warned_global.add(workspace_db)
        sys.stderr.write(
            f"warning: using workspace memory DB {workspace_db}; memories in the global DB {global_db} "
            "are not searched (left untouched).\n"
        )


def git_toplevel(root: str | Path) -> Path | None:
    """Git checkout root containing ``root``; None when not inside a git repo (no scope, silent).

    A git failure (git missing, timeout, unreadable repo) also returns None, but warns on
    stderr: the search then covers every checkout, and the user should know why.
    """
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
            capture_output=True,
            encoding="utf-8",  # git prints paths in UTF-8 on every OS
            errors="surrogateescape",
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
        merge: bool = True,
    ) -> None:
        """Index a document into semantic memory.

        Writes to `semantic_memories` (persistent) + `memories` (legacy/keyword)
        + FTS5; computes an embedding when the embedder is available and runs
        semantic deduplication (cosine >= 0.90 merges into the existing row).

        ``merge=False`` keeps the row apart in both directions: it merges into nothing, and its vector goes
        only to ``memory_vectors``, so the duplicate scan of no writer (old processes too) can pick it.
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

        merged_id = self._dedupe_or_none(content, embedding_blob, category, meta, now) if merge else None

        def _persist(cur: sqlite3.Cursor) -> None:
            # 1. Persistent semantic table
            if merged_id is not None:
                # Dedup hit: refresh the canonical row instead of inserting a duplicate
                cur.execute(
                    """
                    UPDATE semantic_memories SET
                        content = ?,
                        embedding = ?,
                        source_task_id = COALESCE(?, source_task_id),
                        source_issue_key = COALESCE(?, source_issue_key),
                        reinforcement_count = reinforcement_count + 1,
                        metadata_json = ?,
                        updated_at = ?
                    WHERE item_id = ?;
                    """,
                    (content, embedding_blob, source_task_id, source_issue_key, meta_json, now, merged_id),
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
                    (item_id, content, embedding_blob if merge else None, source_task_id, source_issue_key, meta_json, now),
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
            # 4. Vector table (kept for backward compat with old readers), same transaction
            if embedding_blob is None:
                cur.execute("DELETE FROM memory_vectors WHERE item_id = ?;", (canonical_id,))
            else:
                cur.execute(
                    "INSERT OR REPLACE INTO memory_vectors (item_id, vec) VALUES (?, ?);",
                    (canonical_id, embedding_blob),
                )

        self.store.execute_with_retry(_persist)

        # 5. In-memory BM25 fallback index (keyed by canonical id)
        if merged_id is not None:
            item = MemoryItem(
                **{**item.__dict__, "item_id": merged_id, "reinforcement_count": 2}
            )
        self.fallback_bm25.add_document(item)

    def forget(self, item_ids: list[str]) -> None:
        """Delete these rows from every table, with their graph edges."""

        def _drop(cur: sqlite3.Cursor) -> None:
            ids = [(i,) for i in item_ids]
            tables = ["semantic_memories", "memories", "memory_vectors", *(["semantic_fts"] if self.has_fts5 else [])]
            for table in tables:
                cur.executemany(f"DELETE FROM {table} WHERE item_id = ?;", ids)
            if cur.execute("SELECT 1 FROM sqlite_master WHERE name = 'memory_edges';").fetchone():
                cur.executemany("DELETE FROM memory_edges WHERE ? IN (src, dst);", ids)

        self.store.execute_with_retry(_drop)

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
        `doc:` chunks are never a target: they belong to the ingester, which rewrites them by id.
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
                "WHERE embedding IS NOT NULL AND item_id NOT GLOB 'doc:*' AND json_extract(metadata_json, '$.checkout') IS ?;",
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
        deep: bool = False,
    ) -> list[MemoryItem]:
        """Hybrid search: keyword (FTS5/BM25) + vector.

        With an embedder, score = cosine + 0.1 * centrality (0 for a keyword hit without a vector) and
        the highest-cosine item is always within top_k. Without one, Reciprocal Rank Fusion.

        - ``checkout``: keep only items tagged with this checkout. Items with no checkout tag
          are dropped unless ``include_untagged`` (pre-checkout rows cannot be attributed).

        - Keyword branch: Top-max(25, top_k) ranked list (rank_kw starting at 1).
        - Vector branch: Top-max(25, top_k) cosine-similarity list (rank_vec starting at 1);
          skipped entirely when the embedder is unavailable (pure keyword RRF).
        - rrf_score = 1/(60+rank_kw), used only without vectors.
        - ``deep``: append the 1-hop neighbours of the top 3, on top of top_k. Without vectors or
          graph edges it warns and returns the plain result.
        - Top-3 results get parent-child context expansion (traces / recipes)
          when expand_parents=True; rank 4+ are clamped to short insight text.
        - Results are truncated to max_bytes total (UTF-8 + code-fence safe).
        """
        scope: dict[str, Any] = (
            {"checkout": checkout_key(checkout), "untagged": include_untagged} if checkout is not None else {}
        )
        top_k = max(top_k, 0)  # a negative slice or SQL LIMIT would return nearly everything
        pool = max(25, top_k)
        t0 = time.perf_counter()
        kw_ranked = self._keyword_search(query, category, top_k=pool, **scope)
        vec_all = self._vector_search(query, category, top_k=None, **scope)
        vec_ranked = vec_all[:pool]

        # every filtered row (deep neighbours may be outside the pools); the keyword row wins as the base item
        items = {item.item_id: item for item in [*vec_all, *kw_ranked]}
        candidates = dict.fromkeys(item.item_id for item in [*kw_ranked, *vec_ranked])
        central: dict[str, float] = {}
        scores: dict[str, float] = defaultdict(float)
        if vec_ranked:
            central = centrality(self.store)
            cosines = {item.item_id: item.score for item in vec_all}
            for item_id in items:
                scores[item_id] = cosines.get(item_id, 0.0) + CENTRALITY_WEIGHT * central.get(item_id, 0.0)
        else:
            for rank, item in enumerate(kw_ranked, start=1):
                scores[item.item_id] += 1.0 / (RRF_K + rank)

        ranked_ids = sorted(candidates, key=lambda i: scores[i], reverse=True)[:top_k]
        if vec_ranked and ranked_ids and vec_ranked[0].item_id not in ranked_ids:
            ranked_ids[-1] = vec_ranked[0].item_id
        if deep:
            linked = list(central.keys() & items.keys())
            # an edge between two searched items, not one that leaves the category or checkout
            if linked and not neighbours(self.store, linked).isdisjoint(items):
                ranked_ids += self._deep_expand(ranked_ids, scores)
            else:
                print(
                    "warning: deep search unavailable (no embedder or no graph edges; "
                    "see `memory rebuild-graph`), using fast search",
                    file=sys.stderr,
                )
        results: list[MemoryItem] = []
        parent_expansion_bytes = 0
        for idx, rid in enumerate(ranked_ids, start=1):
            item, parent_bytes = self._finalize_item(
                items[rid], idx, scores[rid], expand_parents, scope.get("checkout", "")
            )
            results.append(item)
            parent_expansion_bytes += parent_bytes

        # Runtime telemetry: latency spans keyword + vector + ranking + parent
        # expansion; never let an accounting error break the search path.
        try:
            self._telemetry.record_rrf_search(
                (time.perf_counter() - t0) * 1000.0, parent_expansion_bytes
            )
        except Exception:
            pass  # telemetry is best-effort

        return self._truncate_results(results, max_bytes)

    def _deep_expand(self, ranked_ids: list[str], scores: dict[str, float]) -> list[str]:
        """1-hop neighbours of the top 3, best first. ``scores`` holds only rows inside the search filters."""
        found = neighbours(self.store, ranked_ids[:3]) - set(ranked_ids)
        return sorted((i for i in found if i in scores), key=lambda i: (-scores[i], i))

    def _finalize_item(
        self, base: MemoryItem, rank: int, rrf_score: float, expand_parents: bool, searched: str = ""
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
        # Parents follow the hit's own checkout, so an all-checkouts search stays correct;
        # an untagged hit takes them from the checkout being searched.
        checkout = str(base.metadata.get("checkout") or searched)
        if base.source_issue_key:
            recipe = self._lookup_recipe(base.source_issue_key, checkout)
            if recipe:
                parent = f"[RECOVERY RECIPE {base.source_issue_key}]\n{recipe}"
        if base.source_task_id:
            trace_text = self._fetch_trace_text(base.source_task_id, checkout)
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

    def _lookup_recipe(self, issue_key: str, checkout: str = "") -> str | None:
        def _get(cur: sqlite3.Cursor) -> str | None:
            row = lookup_recipe_row(cur, issue_key, checkout)
            return row["recipe"] if row else None

        try:
            return self.store.execute_with_retry(_get)
        except sqlite3.OperationalError:
            return None  # table absent (pre-migration DB)

    def _fetch_trace_text(self, task_id: str, checkout: str = "") -> str | None:
        def _get(cur: sqlite3.Cursor) -> str | None:
            rows = trace_rows(cur, task_id, checkout)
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
        self, query: str, category: str | None, top_k: int | None, checkout: str | None = None, untagged: bool = False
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
