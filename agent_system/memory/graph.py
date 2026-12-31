"""Similarity graph over the stored embeddings (GraphRAG Zero): no embedding, LLM or network calls.

``memory_edges`` holds each edge in both directions. Edges are mutual top-k: two nodes are linked
only when each is among the other's k most similar, so no node has more than k neighbours.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter, defaultdict

from agent_system.memory import embedder
from agent_system.storage.sqlite_store import SQLiteStore

MIN_SIMILARITY = 0.75
MAX_NEIGHBOURS = 8


def rebuild_graph(store: SQLiteStore, checkout: str | None = None) -> tuple[int, int, int, bool]:
    """Replace all edges, or with ``checkout`` only those of that checkout.

    Returns (vector nodes, edges, untagged rows skipped, some checkout had >= 2 nodes).

    Only rows of one checkout are compared; rows without a checkout tag cannot be attributed and are
    skipped. Raises ImportError without numpy.

    ponytail: brute-force cosine, O(n^2) time per checkout (fine to some 10k nodes); use an ANN index past that.
    """
    np = embedder._np  # the only module allowed to import numpy
    if np is None:
        raise ImportError("No module named 'numpy'", name="numpy")

    def _load(cur: sqlite3.Cursor) -> list[sqlite3.Row]:
        return cur.execute(
            "SELECT m.item_id, m.metadata_json, v.vec FROM memory_vectors v "
            "JOIN memories m ON m.item_id = v.item_id ORDER BY m.item_id"
        ).fetchall()

    groups: dict[tuple[str, int], list[tuple[str, list[float]]]] = defaultdict(list)
    untagged = 0
    for row in store.execute_with_retry(_load):
        tag = json.loads(row["metadata_json"] or "{}").get("checkout")
        if tag is None:
            untagged += 1
            continue
        if checkout is not None and tag != checkout:
            continue
        # vectors of different sizes come from different models and are not comparable
        groups[tag, len(row["vec"])].append((row["item_id"], embedder.unpack(row["vec"])))

    edges: list[tuple[str, str, float]] = []
    for members in groups.values():
        matrix = np.asarray([vec for _, vec in members], dtype=np.float32)
        matrix /= np.maximum(np.linalg.norm(matrix, axis=1, keepdims=True), 1e-12)
        nearest: list[dict[int, float]] = []
        for i in range(len(members)):
            sims = matrix @ matrix[i]
            sims[i] = -2.0  # no self-edge
            top = np.argsort(-sims, kind="stable")[:MAX_NEIGHBOURS]  # ties: lower item_id first
            nearest.append({int(j): float(sims[j]) for j in top if sims[j] >= MIN_SIMILARITY})
        for i, neighbours in enumerate(nearest):
            edges.extend((members[i][0], members[j][0], w) for j, w in neighbours.items() if i in nearest[j])

    def _replace(cur: sqlite3.Cursor) -> None:
        cur.execute(
            "CREATE TABLE IF NOT EXISTS memory_edges "
            "(src TEXT NOT NULL, dst TEXT NOT NULL, weight REAL NOT NULL, PRIMARY KEY (src, dst))"
        )
        if checkout is None:
            cur.execute("DELETE FROM memory_edges")
        else:  # edges never cross checkouts, so the source tells whose an edge is
            cur.execute(
                "DELETE FROM memory_edges WHERE src IN "
                "(SELECT item_id FROM memories WHERE json_extract(metadata_json, '$.checkout') = ?)",
                (checkout,),
            )
        cur.executemany("INSERT INTO memory_edges (src, dst, weight) VALUES (?, ?, ?)", edges)

    store.execute_with_retry(_replace, immediate=True)
    sizes: Counter[str] = Counter()
    for (tag, _), members in groups.items():
        sizes[tag] += len(members)
    return sum(sizes.values()), len(edges) // 2, untagged, any(n >= 2 for n in sizes.values())


def centrality(store: SQLiteStore) -> dict[str, float]:
    """item_id -> sum of its edge weights / the largest such sum in its checkout, so (0, 1].

    Nodes without edges are absent (use ``.get(item_id, 0.0)``); empty before the first rebuild.
    """

    def _load(cur: sqlite3.Cursor) -> list[sqlite3.Row]:
        if not cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_edges'").fetchone():
            return []
        return cur.execute(
            "SELECT e.src, m.metadata_json, SUM(e.weight) AS total FROM memory_edges e "
            "JOIN memories m ON m.item_id = e.src GROUP BY e.src"
        ).fetchall()

    rows = store.execute_with_retry(_load)
    checkouts = {row["src"]: json.loads(row["metadata_json"] or "{}").get("checkout") for row in rows}
    peaks: dict[str, float] = defaultdict(float)
    for row in rows:
        peaks[checkouts[row["src"]]] = max(peaks[checkouts[row["src"]]], row["total"])
    return {row["src"]: row["total"] / peaks[checkouts[row["src"]]] for row in rows}


def neighbours(store: SQLiteStore, item_ids: list[str]) -> set[str]:
    """1-hop neighbours of ``item_ids``. Needs ``memory_edges`` (a non-empty ``centrality``)."""

    def _load(cur: sqlite3.Cursor) -> set[str]:
        marks = ",".join("?" * len(item_ids))
        return {r[0] for r in cur.execute(f"SELECT dst FROM memory_edges WHERE src IN ({marks})", item_ids)}

    return store.execute_with_retry(_load)
