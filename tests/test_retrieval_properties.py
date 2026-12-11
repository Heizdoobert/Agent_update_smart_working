"""Properties for lexical ranking and the shared RRF constant.

RRF fusion itself is inlined at two call sites (memory/semantic.py hybrid
search, skills/registry.py search). It is checked here through the shared
RRF_K contract and the BM25 keyword branch; the fused ordering is covered by
the existing hybrid-search tests. Tie order between equal-score documents is
deliberately NOT asserted.
"""
from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from agent_system.core.contracts import MemoryItem
from agent_system.core.retrieval import RRF_K
from agent_system.memory.bm25 import PurePythonBM25

VOCAB = ["alpha", "beta", "gamma", "delta", "eps"]
DOC = st.lists(st.sampled_from(VOCAB), min_size=1, max_size=8).map(" ".join)
CORPUS = st.lists(DOC, min_size=2, max_size=6)


def _index(texts: list[str]) -> PurePythonBM25:
    index = PurePythonBM25()
    for i, text in enumerate(texts):
        index.add_document(MemoryItem(item_id=f"d{i}", content=text))
    return index


def _scores(index: PurePythonBM25, query: str) -> dict[str, float]:
    return {item.item_id: item.score for item in index.search(query, top_k=len(index.docs))}


@settings(derandomize=True, deadline=None, max_examples=200)
@given(k=st.integers(min_value=0, max_value=500))
def test_rrf_contribution_strictly_decreases_with_rank(k: int) -> None:
    contributions = [1.0 / (k + rank) for rank in range(1, 200)]
    assert all(a > b for a, b in zip(contributions, contributions[1:], strict=False))


def test_rrf_constant_is_the_standard_sixty() -> None:
    assert RRF_K == 60


@settings(derandomize=True, deadline=None, max_examples=200)
@given(texts=CORPUS, query=DOC, data=st.data())
def test_bm25_scores_invariant_under_corpus_permutation(texts: list[str], query: str, data: st.DataObject) -> None:
    order = data.draw(st.permutations(list(range(len(texts)))))
    forward = _scores(_index(texts), query)
    permuted_texts = [texts[i] for i in order]
    permuted_index = _index(permuted_texts)
    permuted = _scores(permuted_index, query)
    # Map permuted ids back to original ids via their content position.
    back = {f"d{new}": f"d{old}" for new, old in enumerate(order)}
    remapped = {back[doc_id]: score for doc_id, score in permuted.items()}
    assert forward == remapped


@settings(derandomize=True, deadline=None, max_examples=200)
@given(low=st.integers(min_value=1, max_value=4), extra=st.integers(min_value=1, max_value=4),
       filler=st.integers(min_value=0, max_value=6))
def test_bm25_strictly_increasing_in_term_frequency_at_fixed_length(low: int, extra: int, filler: int) -> None:
    """Equal lengths, more occurrences of the query term => strictly higher BM25 score."""
    length = low + extra + filler
    less = " ".join(["alpha"] * low + ["gamma"] * (length - low))
    more = " ".join(["alpha"] * (low + extra) + ["gamma"] * (length - low - extra))
    assert len(less.split()) == len(more.split()) == length
    scores = _scores(_index([less, more, "gamma"]), "alpha")
    assert scores["d1"] > scores["d0"]
