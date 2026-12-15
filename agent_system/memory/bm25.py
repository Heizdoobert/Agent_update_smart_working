"""Pure-Python BM25 keyword index: the fallback when SQLite FTS5 is unavailable."""

from __future__ import annotations

import math
from collections import Counter, defaultdict

from agent_system.core.contracts import MemoryItem
from agent_system.core.retrieval import tokenize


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
        return tokenize(text)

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
