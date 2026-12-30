"""Deterministic mutation-killer tests for ``agent_system.memory.semantic``.

Each assertion pins an *exact* observable value (not a loose range) so that
mutmut's literal/operator/boundary mutants around the pure retrieval logic have
no escaping behaviour. Database write-path SQL text is exercised elsewhere; this
file concentrates on the in-process, deterministic units that dominate the
survivor count:

* ``_normalize_ascii`` / ``_has_polarity_conflict`` dedup guards
* ``PurePythonBM25`` tokenizer, index bookkeeping and BM25 scoring
* ``_row_to_item`` parent-field hydration
* ``_finalize_item`` parent/recipe expansion formatting
* ``_truncate_results`` byte budget
* ``format_for_prompt`` Lost-in-the-Middle ordering
* ``_search_fts5`` query sanitisation (SQL + params)
* ``_dedupe_or_none`` cross-issue / polarity guards
"""

from __future__ import annotations

import json
import math
import sqlite3
import time as _real_time
from collections.abc import Callable
from contextlib import contextmanager

import pytest

from agent_system.core.contracts import MemoryItem
from agent_system.memory import semantic
from agent_system.memory.semantic import (
    DEDUP_THRESHOLD,
    PurePythonBM25,
    SemanticMemory,
    _has_polarity_conflict,
    _normalize_ascii,
    _row_to_item,
)

# ── _normalize_ascii: lower, strip diacritics, map đ, drop apostrophes ───────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("ĐỪNG", "dung"),
        ("Không", "khong"),
        ("cho phép", "cho phep"),
        ("Bật", "bat"),
        ("TẮT", "tat"),
        ("café", "cafe"),
        ("don't", "dont"),
        ("Can't stop", "cant stop"),
    ],
)
def test_normalize_ascii_exact(raw: str, expected: str) -> None:
    # Kills lower()/NFKD/combining-filter/đ-replace/apostrophe mutants.
    assert _normalize_ascii(raw) == expected


# ── _has_polarity_conflict: negation parity, phrase negations, antonyms ─────


def test_polarity_negation_parity() -> None:
    # Odd vs even negation counts conflict; double negation cancels.
    assert _has_polarity_conflict("not enable X", "enable X") is True
    assert _has_polarity_conflict("not not enable X", "enable X") is False
    assert _has_polarity_conflict("never do it", "do it twice") is True


def test_polarity_vietnamese_negation_tokens() -> None:
    # Normalized VN negation tokens must be recognised.
    assert _has_polarity_conflict("đừng bật X", "bật X") is True
    assert _has_polarity_conflict("không dùng X", "dùng X") is True


def test_polarity_negation_phrases() -> None:
    # Multi-word phrase negations (tokenizer would split them).
    assert _has_polarity_conflict("loai bo X", "X") is True
    assert _has_polarity_conflict("go bo X", "X") is True


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("enable X", "disable X"),
        ("allow reading", "deny reading"),
        ("true flag", "false flag"),
        ("include X", "exclude X"),
        ("always run", "never run"),
        ("bật X", "tắt X"),
    ],
)
def test_polarity_antonym_tokens(a: str, b: str) -> None:
    # Every antonym pair must fire in either direction.
    assert _has_polarity_conflict(a, b) is True
    assert _has_polarity_conflict(b, a) is True


def test_polarity_antonym_phrase() -> None:
    assert _has_polarity_conflict("cho phep X", "cam X") is True
    assert _has_polarity_conflict("cam X", "cho phep X") is True


def test_polarity_no_conflict() -> None:
    # Same polarity, same meaning -> never a conflict.
    assert _has_polarity_conflict("enable X", "enable Y") is False
    assert _has_polarity_conflict("hello world", "goodbye moon") is False


# ── PurePythonBM25 ──────────────────────────────────────────────────────────


def test_bm25_defaults_and_tokenize() -> None:
    bm = PurePythonBM25()
    assert bm.k1 == 1.5
    assert bm.b == 0.75
    assert bm.doc_count == 0
    assert bm.avg_doc_len == 0.0
    # Unicode \w+ on lowercased text; apostrophe splits into two tokens.
    assert bm._tokenize("Hello, WORLD! don't") == ["hello", "world", "don", "t"]


def test_bm25_add_document_bookkeeping() -> None:
    bm = PurePythonBM25()
    bm.add_document(MemoryItem("d1", "python async python loop", "py"))
    bm.add_document(MemoryItem("d2", "database sqlite python", "db"))
    bm.add_document(MemoryItem("d3", "sqlite database query", "db"))

    assert bm.doc_count == 3
    assert bm.doc_lengths == {"d1": 4, "d2": 3, "d3": 3}
    assert bm.total_doc_len == 10
    assert bm.avg_doc_len == pytest.approx(10 / 3)
    assert bm.inverted_index["python"] == {"d1": 2, "d2": 1}
    assert bm.inverted_index["database"] == {"d2": 1, "d3": 1}
    assert bm.inverted_index["query"] == {"d3": 1}


def test_bm25_add_document_update_cleans_postings() -> None:
    bm = PurePythonBM25()
    bm.add_document(MemoryItem("d1", "python async python loop", "py"))
    bm.add_document(MemoryItem("d2", "database sqlite python", "db"))
    bm.add_document(MemoryItem("d3", "sqlite database query", "db"))

    bm.add_document(MemoryItem("d1", "go rust only", "py"))

    assert bm.doc_count == 3
    assert bm.doc_lengths == {"d1": 3, "d2": 3, "d3": 3}
    assert bm.total_doc_len == 9
    assert bm.avg_doc_len == pytest.approx(3.0)
    # Old d1 postings removed; empty vocab buckets remain but hold no d1.
    assert bm.inverted_index["python"] == {"d2": 1}
    assert bm.inverted_index["async"] == {}
    assert bm.inverted_index["loop"] == {}
    assert bm.inverted_index["go"] == {"d1": 1}
    assert bm.inverted_index["rust"] == {"d1": 1}
    assert bm.inverted_index["only"] == {"d1": 1}


def _three_doc_index() -> PurePythonBM25:
    bm = PurePythonBM25()
    bm.add_document(MemoryItem("d1", "python async python loop", "py"))
    bm.add_document(MemoryItem("d2", "database sqlite python", "db"))
    bm.add_document(MemoryItem("d3", "sqlite database query", "db"))
    return bm


def test_bm25_search_exact_scores() -> None:
    bm = _three_doc_index()
    assert [(r.item_id, r.score) for r in bm.search("python")] == [
        ("d1", 0.6309),
        ("d2", 0.4922),
    ]
    assert [(r.item_id, r.score) for r in bm.search("database sqlite")] == [
        ("d2", 0.9843),
        ("d3", 0.9843),
    ]
    # IDF smoothing keeps single-term scores positive and ordered.
    assert [(r.item_id, r.score) for r in bm.search("sqlite")] == [
        ("d2", 0.4922),
        ("d3", 0.4922),
    ]


def test_bm25_search_empty_and_unknown() -> None:
    bm = _three_doc_index()
    assert bm.search("zzz") == []
    assert bm.search("") == []
    assert PurePythonBM25().search("anything") == []


def test_bm25_search_category_and_top_k() -> None:
    bm = _three_doc_index()
    assert [(r.item_id, r.score) for r in bm.search("python", category="db")] == [
        ("d2", 0.4922)
    ]
    assert [r.item_id for r in bm.search("python", top_k=1)] == ["d1"]


def test_bm25_search_preserves_all_fields() -> None:
    bm = PurePythonBM25()
    bm.add_document(
        MemoryItem(
            "d1",
            "python async",
            "py",
            score=9.0,
            timestamp=123.0,
            metadata={"k": "v"},
            source_task_id="T",
            source_issue_key="I",
            reinforcement_count=7,
        )
    )
    (hit,) = bm.search("python")
    assert hit.item_id == "d1"
    assert hit.content == "python async"
    assert hit.category == "py"
    assert hit.timestamp == 123.0
    assert hit.metadata == {"k": "v"}
    assert hit.source_task_id == "T"
    assert hit.source_issue_key == "I"
    assert hit.reinforcement_count == 7
    assert hit.score == 0.2877  # round(score, 4); single doc, both terms absent weights


# ── _row_to_item: rank/abs, parent hydration, rc fallback ──────────────────


def _rows(rows: list[tuple[object, ...]]) -> list[sqlite3.Row]:
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute(
        "CREATE TABLE t(item_id TEXT, category TEXT, content TEXT, rank REAL, "
        "timestamp REAL, metadata_json TEXT, source_task_id TEXT, "
        "source_issue_key TEXT, reinforcement_count INTEGER)"
    )
    con.executemany("INSERT INTO t VALUES(?,?,?,?,?,?,?,?,?)", rows)
    out = con.execute("SELECT * FROM t").fetchall()
    con.close()
    return out


def test_row_to_item_rank_abs_and_explicit_parents() -> None:
    (row,) = _rows(
        [
            (
                "i1",
                "cat",
                "hello",
                -0.5,
                123.0,
                json.dumps({"k": "v"}),
                "T1",
                "I1",
                5,
            )
        ]
    )
    item = _row_to_item(row)
    assert item.item_id == "i1"
    assert item.score == 0.5  # abs(-0.5)
    assert item.reinforcement_count == 5
    assert item.source_task_id == "T1"
    assert item.source_issue_key == "I1"
    # setdefault back-fills metadata with the resolved keys.
    assert item.metadata == {"k": "v", "source_task_id": "T1", "source_issue_key": "I1"}


def test_row_to_item_hydrates_from_metadata_and_defaults_rc_one() -> None:
    (row,) = _rows(
        [
            (
                "i2",
                "cat",
                "world",
                -0.25,
                0.0,
                json.dumps({"task_id": "MT", "issue_key": "MI"}),
                None,
                None,
                None,
            )
        ]
    )
    item = _row_to_item(row)
    assert item.source_task_id == "MT"
    assert item.source_issue_key == "MI"
    assert item.reinforcement_count == 1  # None -> 1
    assert item.metadata["source_task_id"] == "MT"
    assert item.metadata["source_issue_key"] == "MI"


# ── _finalize_item: rank clamp, parent expansion, byte accounting ──────────


def _bare_memory() -> SemanticMemory:
    """Build a SemanticMemory without touching a real store."""
    m = object.__new__(SemanticMemory)
    m._lookup_recipe = lambda key, checkout="": "RECIPE BODY" if key == "ISS" else None  # type: ignore[method-assign]
    m._fetch_trace_text = lambda tid, checkout="": "step 0: a -> b" if tid == "TSK" else None  # type: ignore[method-assign]
    return m


def _base(**kw: object) -> MemoryItem:
    data: dict[str, object] = {
        "item_id": "id",
        "content": "BODY",
        "category": "cat",
        "score": 1.0,
        "timestamp": 2.0,
        "metadata": {"m": 1},
        "source_task_id": "TSK",
        "source_issue_key": "ISS",
        "reinforcement_count": 3,
    }
    data.update(kw)
    return MemoryItem(**data)  # type: ignore[arg-type]


def test_finalize_item_rank4_clamps_and_scores_six_dp() -> None:
    m = _bare_memory()
    item, parent_bytes = m._finalize_item(_base(), 4, 0.123456789, True)
    # rank>3: no parent expansion, content clamped, 0 bytes accounted.
    assert parent_bytes == 0
    assert item.content == "BODY"
    assert item.score == 0.123457  # round(..., 6)
    assert item.reinforcement_count == 3
    assert item.source_task_id == "TSK"


def test_finalize_item_no_expand_flag() -> None:
    m = _bare_memory()
    item, parent_bytes = m._finalize_item(_base(), 1, 0.5, False)
    assert parent_bytes == 0
    assert item.content == "BODY"


def test_finalize_item_expands_recipe_and_trace_exact() -> None:
    m = _bare_memory()
    item, parent_bytes = m._finalize_item(_base(), 1, 0.123456789, True)
    expected_parent = (
        "[RECOVERY RECIPE ISS]\nRECIPE BODY"
        "\n\n[PARENT TRACE TSK]\nstep 0: a -> b"
    )
    assert item.content == "BODY\n\n" + expected_parent
    assert parent_bytes == len(expected_parent.encode("utf-8")) == 68
    assert item.score == 0.123457


def test_finalize_item_task_only_and_issue_only() -> None:
    m = _bare_memory()
    task = m._finalize_item(_base(source_issue_key=None), 2, 0.5, True)
    assert task[0].content == "BODY\n\n[PARENT TRACE TSK]\nstep 0: a -> b"
    assert task[1] == len(b"[PARENT TRACE TSK]\nstep 0: a -> b") == 33

    issue = m._finalize_item(_base(source_task_id=None), 2, 0.5, True)
    assert issue[0].content == "BODY\n\n[RECOVERY RECIPE ISS]\nRECIPE BODY"
    assert issue[1] == len(b"[RECOVERY RECIPE ISS]\nRECIPE BODY") == 33


def test_finalize_item_neither_source_has_no_parent() -> None:
    m = _bare_memory()
    item, parent_bytes = m._finalize_item(
        _base(source_task_id=None, source_issue_key=None), 1, 0.5, True
    )
    assert item.content == "BODY"
    assert parent_bytes == 0


# ── _truncate_results: <=64 break, oversize truncation, byte accounting ────


def test_truncate_results_sixty_four_byte_floor() -> None:
    m = _bare_memory()
    # remaining_bytes <= 64 breaks before adding anything.
    assert m._truncate_results([MemoryItem("a", "x")], 64) == []
    assert [i.item_id for i in m._truncate_results([MemoryItem("a", "x")], 65)] == ["a"]


def test_truncate_results_keeps_small_and_truncates_oversize_then_breaks() -> None:
    m = _bare_memory()
    rs = [MemoryItem("a", "x" * 10), MemoryItem("b", "y" * 300), MemoryItem("c", "z")]
    out = m._truncate_results(rs, 200)
    assert [i.item_id for i in out] == ["a", "b"]
    assert out[0].content == "x" * 10
    # 200 budget - 10 used = 190 remaining for the oversized b; truncated to 190.
    assert out[1].content == "y" * 174 + "\n... [TRUNCATED]"
    assert len(out[1].content.encode("utf-8")) == 190


def test_truncate_results_exact_fit_not_truncated() -> None:
    m = _bare_memory()
    rs = [MemoryItem("a", "x" * 10), MemoryItem("b", "y" * 10)]
    out = m._truncate_results(rs, 100)
    assert [i.item_id for i in out] == ["a", "b"]
    assert out[0].content == "x" * 10
    assert out[1].content == "y" * 10


# ── format_for_prompt: Lost-in-the-Middle ordering + exact block text ──────


def test_format_for_prompt_ordering_exact() -> None:
    m = _bare_memory()
    rs = [MemoryItem(f"id{n}", f"c{n}") for n in range(1, 5)]
    # 4 items: Top1 first, Top2 last, rest in the middle.
    assert m.format_for_prompt(rs) == (
        "## Long-term Memory 1 (item: id1)\nc1\n\n"
        "## Long-term Memory 2 (item: id3)\nc3\n\n"
        "## Long-term Memory 3 (item: id4)\nc4\n\n"
        "## Long-term Memory 4 (item: id2)\nc2"
    )


def test_format_for_prompt_small_and_empty() -> None:
    m = _bare_memory()
    rs = [MemoryItem(f"id{n}", f"c{n}") for n in range(1, 4)]
    assert m.format_for_prompt(rs[:2]) == (
        "## Long-term Memory 1 (item: id1)\nc1\n\n## Long-term Memory 2 (item: id2)\nc2"
    )
    assert m.format_for_prompt(rs[:1]) == "## Long-term Memory 1 (item: id1)\nc1"
    assert m.format_for_prompt([]) == ""


# ── _search_fts5: sanitised MATCH string and parameter ordering ────────────


class _CapturingStore:
    def __init__(self) -> None:
        self.sql = ""
        self.params: list[object] = []

    def execute_with_retry(self, fn: Callable[[object], object]) -> list[MemoryItem]:
        outer = self

        class _Cur:
            def execute(self, sql: str, params: list[object]) -> None:
                outer.sql = sql
                outer.params = list(params)

            def fetchall(self) -> list[object]:
                return []

        fn(_Cur())
        return []


def test_search_fts5_sanitizes_words_and_forwards_params() -> None:
    m = object.__new__(SemanticMemory)
    store = _CapturingStore()
    m.store = store  # type: ignore[assignment]
    m._search_fts5("foo bar", category="cat", top_k=7)
    assert store.params == ['"foo" OR "bar"', "cat", 7]
    assert "ORDER BY rank ASC LIMIT ?" in store.sql


def test_search_fts5_empty_query_returns_without_sql() -> None:
    m = object.__new__(SemanticMemory)
    store = _CapturingStore()
    m.store = store  # type: ignore[assignment]
    assert m._search_fts5("   ", top_k=3) == []
    assert store.sql == ""


def test_search_fts5_checkout_filter_param_order() -> None:
    m = object.__new__(SemanticMemory)
    store = _CapturingStore()
    m.store = store  # type: ignore[assignment]
    m._search_fts5("a", top_k=3, checkout="/x")
    assert store.params == ['"a"', "/x", 3]
    assert "json_extract(m.metadata_json, '$.checkout') = ?" in store.sql


# ── _dedupe_or_none: None fast-path, cross-issue and polarity guards ───────


class _FakeDedupeStore:
    def __init__(self, rows: list[dict[str, object]]) -> None:
        self.rows = rows

    def execute_with_retry(self, fn: Callable[[object], object]) -> object:
        outer = self

        class _Cur:
            def execute(self, sql: str, params: tuple[object, ...] = ()) -> _Cur:
                return self

            def fetchall(self) -> list[dict[str, object]]:
                return outer.rows

        return fn(_Cur())


def _dedupe(monkeypatch: pytest.MonkeyPatch, rows: list[dict[str, object]], **kw: object) -> object:
    m = object.__new__(SemanticMemory)
    m.store = _FakeDedupeStore(rows)  # type: ignore[assignment]
    # Deterministic embeddings: cosine returns the row's declared similarity.
    monkeypatch.setattr(semantic.embedder, "unpack", lambda blob: blob)
    monkeypatch.setattr(
        semantic.embedder,
        "cosine",
        lambda a, b: float(b),  # type: ignore[arg-type]
    )
    monkeypatch.setattr(semantic, "_has_polarity_conflict", lambda a, b: False)
    return m._dedupe_or_none(kw.get("content", "new"), b"v", kw.get("category", "c"), kw.get("meta", {}), 0.0)


def _row(item_id: str, sim: float, content: str = "x", issue: object = None) -> dict[str, object]:
    return {"item_id": item_id, "embedding": sim, "content": content, "source_issue_key": issue}


def test_dedupe_none_embedding_returns_none() -> None:
    m = object.__new__(SemanticMemory)
    assert m._dedupe_or_none("c", None, "cat", {}, 0.0) is None


def test_dedupe_picks_best_similarity(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [_row("a", 0.91), _row("b", 0.95), _row("c", 0.99)]
    assert _dedupe(monkeypatch, rows) == "c"


def test_dedupe_below_threshold_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [_row("a", DEDUP_THRESHOLD - 0.01)]
    assert _dedupe(monkeypatch, rows) is None


def test_dedupe_at_threshold_is_merged(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [_row("a", DEDUP_THRESHOLD)]
    assert _dedupe(monkeypatch, rows) == "a"


def test_dedupe_skips_different_issue_lineage(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [_row("same", 0.95, issue="ISSUE-A"), _row("other", 0.99, issue="ISSUE-B")]
    assert _dedupe(monkeypatch, rows, meta={"source_issue_key": "ISSUE-A"}) == "same"


def test_dedupe_skips_polarity_conflict(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [_row("opp", 0.99, content="disable X")]
    m = object.__new__(SemanticMemory)
    m.store = _FakeDedupeStore(rows)  # type: ignore[assignment]
    monkeypatch.setattr(semantic.embedder, "unpack", lambda blob: blob)
    monkeypatch.setattr(semantic.embedder, "cosine", lambda a, b: float(b))  # type: ignore[arg-type]
    monkeypatch.setattr(semantic, "_has_polarity_conflict", lambda a, b: True)
    assert m._dedupe_or_none("enable X", b"v", "c", {}, 0.0) is None


# ═══════════════════════════════════════════════════════════════════════════
# Wave 2 — kills specific surviving mutants in the pure units.
# ═══════════════════════════════════════════════════════════════════════════


# ── _has_polarity_conflict: reach the phrase-antonym loop, mutate modulo ────


def test_polarity_negation_parity_modulo() -> None:
    # KILLS mutmut_27: it compares ``_neg_count(b) % 3`` instead of ``% 2``.
    # Side a has one negation (odd), side b has four (even). The correct parity
    # check differs (1 != 0) but 4 % 3 == 1 would wrongly report "same parity".
    assert _has_polarity_conflict("not enable", "not not not not enable") is True
    # Trivial parity sanity (three odd negations vs zero still conflicts).
    assert _has_polarity_conflict("not not not enable", "enable") is True


def test_polarity_phrase_loop_reachable_and_true() -> None:
    # KILLS mutmut_37 / mutmut_44: both sides carry an equal negation parity so
    # the guard reaches the phrase loop ("cho phep" vs "cam"), where a single
    # direction must suffice and the loop must return True.
    assert _has_polarity_conflict("cho phep khong X", "cam Y") is True


@pytest.mark.parametrize(
    ("a", "b"),
    [
        # KILLS mutmut_38: one-sided phrase token must NOT be a conflict.
        ("cho phep X", "nothing"),
        # KILLS mutmut_39: negation on one side + phrase token on the other.
        ("khong X", "cam Y"),
        # KILLS mutmut_40: phrase token with no partner.
        ("cho phep X", "plain Y"),
        # KILLS mutmut_41 / mutmut_43: phrase token on the far side only.
        ("khong X", "cho phep khong Y"),
        # KILLS mutmut_42: negation token on near side, phrase elsewhere.
        ("cam X", "khong Y"),
    ],
)
def test_polarity_phrase_one_sided_is_not_conflict(a: str, b: str) -> None:
    assert _has_polarity_conflict(a, b) is False


# ── _row_to_item: missing optional columns, metadata hydration, timestamp ──


def test_row_to_item_without_optional_columns() -> None:
    # KILLS mutmut_10/18/26 (``... or True`` forces a missing-column lookup that
    # raises) and mutmut_87/95 (rank absent must default score to exactly 1.0).
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute(
        "CREATE TABLE t(item_id TEXT, category TEXT, content TEXT, "
        "timestamp REAL, metadata_json TEXT)"
    )
    con.execute(
        "INSERT INTO t VALUES('i9','cat','body',7.5,'{}')",
    )
    row = con.execute("SELECT * FROM t").fetchone()
    con.close()
    item = _row_to_item(row)
    assert item.score == 1.0
    assert item.source_task_id is None
    assert item.source_issue_key is None
    assert item.reinforcement_count == 1
    assert item.timestamp == 7.5


def test_row_to_item_hydrates_explicit_source_keys_from_metadata() -> None:
    # KILLS mutmut_35/36/37 and 44/45/46: the ``meta.get("source_task_id")`` /
    # ``meta.get("source_issue_key")`` lookups must use the right constant key.
    (row,) = _rows(
        [
            (
                "i3",
                "cat",
                "body",
                -2.0,
                1.0,
                json.dumps({"source_task_id": "ST", "source_issue_key": "SI"}),
                None,
                None,
                None,
            )
        ]
    )
    item = _row_to_item(row)
    assert item.source_task_id == "ST"
    assert item.source_issue_key == "SI"
    assert item.metadata["source_task_id"] == "ST"
    assert item.metadata["source_issue_key"] == "SI"


def test_row_to_item_null_metadata_json_defaults_to_empty_dict() -> None:
    # KILLS mutmut_6: ``row["metadata_json"] or "{}"`` must parse the real "{}"
    # fallback; a mutated sentinel is not valid JSON and raises.
    (row,) = _rows(
        [
            (
                "i4",
                "cat",
                "body",
                1.0,
                1.0,
                None,
                None,
                None,
                None,
            )
        ]
    )
    item = _row_to_item(row)
    assert item.metadata == {"source_task_id": None, "source_issue_key": None}


def test_row_to_item_preserves_timestamp() -> None:
    # KILLS mutmut_66 / mutmut_75: dropping or nulling the timestamp field.
    (row,) = _rows(
        [
            (
                "i5",
                "cat",
                "body",
                -0.5,
                123.0,
                json.dumps({}),
                "T",
                "I",
                2,
            )
        ]
    )
    item = _row_to_item(row)
    assert item.timestamp == 123.0


# ── _truncate_results: field preservation + byte accounting mutants ─────────


def test_truncate_results_preserves_every_field_on_truncated_item() -> None:
    # KILLS mutmut_19..25 and 28..34: any field nulled or dropped from the
    # truncated-item rebuild changes an observable attribute.
    m = _bare_memory()
    item = MemoryItem(
        "keep",
        "x" * 300,
        category="CAT",
        score=3.5,
        timestamp=9.0,
        metadata={"z": 1},
        source_task_id="T",
        source_issue_key="I",
        reinforcement_count=4,
    )
    (out,) = m._truncate_results([item], 100)
    assert out.item_id == "keep"
    assert out.category == "CAT"
    assert out.score == 3.5
    assert out.timestamp == 9.0
    assert out.metadata == {"z": 1}
    assert out.source_task_id == "T"
    assert out.source_issue_key == "I"
    assert out.reinforcement_count == 4
    assert out.content == "x" * 84 + "\n... [TRUNCATED]"


def test_truncate_results_exact_remaining_bytes_kept_verbatim() -> None:
    # KILLS mutmut_10: an item whose size EQUALS the remaining budget must be
    # kept untouched (``>`` not ``>=``).
    m = _bare_memory()
    rs = [MemoryItem("a", "x" * 10), MemoryItem("b", "y" * 90)]
    out = m._truncate_results(rs, 100)
    assert [i.item_id for i in out] == ["a", "b"]
    assert out[1].content == "y" * 90


def test_truncate_results_accumulates_used_bytes() -> None:
    # KILLS mutmut_40: ``used_bytes +=`` must accumulate, not reset to the last
    # item size. Three 30-byte items with a 100-byte budget: after two items 60
    # bytes are used, leaving 40 (<=64) so the third must be dropped.
    m = _bare_memory()
    rs = [MemoryItem(n, "x" * 30) for n in ("a", "b", "c")]
    out = m._truncate_results(rs, 100)
    assert [i.item_id for i in out] == ["a", "b"]


# ── format_for_prompt: search-call args, condition, 3-item order, budget ────


class _SearchSpy(SemanticMemory):
    def __init__(self) -> None:  # noqa: D401 - no real store needed
        self.calls: list[tuple[tuple[object, ...], dict[str, object]]] = []
        self._reply: list[MemoryItem] = [MemoryItem("hit", "content")]

    def search(self, *args: object, **kwargs: object) -> list[MemoryItem]:  # type: ignore[override]
        self.calls.append((args, kwargs))
        return self._reply


def test_format_for_prompt_no_args_does_not_search() -> None:
    # KILLS mutmut_1: default ``query=""`` must stay falsy so no search runs.
    spy = _SearchSpy()
    assert spy.format_for_prompt() == ""
    assert spy.calls == []


def test_format_for_prompt_results_empty_with_query_does_not_search() -> None:
    # KILLS mutmut_2: ``results is None AND query`` — an empty list is not None,
    # so a query must not trigger a search.
    spy = _SearchSpy()
    assert spy.format_for_prompt(results=[], query="x") == ""
    assert spy.calls == []


def test_format_for_prompt_none_results_with_query_searches() -> None:
    # KILLS mutmut_3 / mutmut_4 / mutmut_5: only ``results is None and query``
    # searches, passing the query through unchanged.
    spy = _SearchSpy()
    out = spy.format_for_prompt(results=None, query="hi")
    assert out == "## Long-term Memory 1 (item: hit)\ncontent"
    assert spy.calls == [(("hi",), {"top_k": 10, "expand_parents": True})]


def test_format_for_prompt_search_call_arguments_exact() -> None:
    # KILLS mutmut_6/7/9/10/11/12: every keyword argument of the internal search
    # call is pinned (top_k None/11, expand_parents None/False, query dropped).
    spy = _SearchSpy()
    spy.format_for_prompt(results=None, query="q")
    (args, kwargs), = spy.calls
    assert args == ("q",)
    assert kwargs == {"top_k": 10, "expand_parents": True}


def test_format_for_prompt_three_item_ordering() -> None:
    # KILLS mutmut_20: ``len(results) == 2`` must not become ``== 3``; with 3
    # results the middle slot holds item 3 (index 2), not item 2.
    m = _bare_memory()
    rs = [MemoryItem(f"id{n}", f"c{n}") for n in range(1, 4)]
    assert m.format_for_prompt(rs) == (
        "## Long-term Memory 1 (item: id1)\nc1\n\n"
        "## Long-term Memory 2 (item: id3)\nc3\n\n"
        "## Long-term Memory 3 (item: id2)\nc2"
    )


def test_format_for_prompt_uses_total_prompt_budget() -> None:
    # KILLS mutmut_40: dropping the explicit max_bytes silently falls back to the
    # 3072-byte default, truncating content that fits the 98_304-byte budget.
    m = _bare_memory()
    big = MemoryItem("big", "x" * 5000)
    out = m.format_for_prompt([big])
    assert "[TRUNCATED]" not in out
    assert out.endswith("x" * 5000)


# ── _search_fts5: exact SQL shape + default top_k ──────────────────────────


def _norm_sql(sql: str) -> str:
    return " ".join(sql.split())


_SQL_HEAD = (
    "SELECT f.item_id, f.category, f.content, bm25(semantic_fts) as rank, "
    "m.metadata_json, m.timestamp, s.source_task_id, s.source_issue_key, "
    "s.reinforcement_count FROM semantic_fts f "
    "JOIN memories m ON f.item_id = m.item_id "
    "LEFT JOIN semantic_memories s ON s.item_id = f.item_id "
    "WHERE semantic_fts MATCH ?"
)
_SQL_TAIL = "ORDER BY rank ASC LIMIT ?"


def test_search_fts5_category_sql_exact() -> None:
    # KILLS mutmut_17/19/20/21: the category clause must be APPENDED (not
    # overwrite the SELECT) with the exact upper-case text and no sentinel.
    m = object.__new__(SemanticMemory)
    store = _CapturingStore()
    m.store = store  # type: ignore[assignment]
    m._search_fts5("foo bar", category="cat", top_k=7)
    assert _norm_sql(store.sql) == f"{_SQL_HEAD} AND f.category = ? {_SQL_TAIL}"
    assert store.params == ['"foo" OR "bar"', "cat", 7]


def test_search_fts5_checkout_sql_exact() -> None:
    # KILLS mutmut_24/26/27/35: append semantics + exact clause/tail text.
    m = object.__new__(SemanticMemory)
    store = _CapturingStore()
    m.store = store  # type: ignore[assignment]
    m._search_fts5("foo bar", top_k=3, checkout="/x")
    assert _norm_sql(store.sql) == (
        f"{_SQL_HEAD} AND json_extract(m.metadata_json, '$.checkout') = ? {_SQL_TAIL}"
    )
    assert store.params == ['"foo" OR "bar"', "/x", 3]


def test_search_fts5_no_filter_sql_exact_and_default_top_k() -> None:
    # KILLS mutmut_1 (default top_k 3, not 4) and pins the filter-free SQL.
    m = object.__new__(SemanticMemory)
    store = _CapturingStore()
    m.store = store  # type: ignore[assignment]
    m._search_fts5("foo bar")
    assert _norm_sql(store.sql) == f"{_SQL_HEAD} {_SQL_TAIL}"
    assert store.params == ['"foo" OR "bar"', 3]


# ── Gate 2 killers: persisted rows, reload fallback, vector branch ───────────
# Real temp SQLite files. The embedder is replaced by a table lookup so vectors
# and cosine values are exact; FTS5 is switched off where the BM25 reload path
# is under test (that is the documented no-FTS5 capability path).

from agent_system.memory import embedder  # noqa: E402
from agent_system.storage.sqlite_store import SQLiteStore  # noqa: E402


@pytest.fixture
def no_embed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(embedder, "embed", lambda texts, query=False: None)


def _vectors(monkeypatch: pytest.MonkeyPatch, table: dict[str, list[float]]) -> None:
    dim = len(next(iter(table.values())))
    monkeypatch.setattr(
        embedder, "embed", lambda texts, query=False: [list(table.get(t, [0.0] * dim)) for t in texts]
    )


def _no_fts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(SemanticMemory, "_check_and_init_fts5", lambda self: False)


def _sql(db, query: str, args: tuple = ()) -> list[tuple]:
    conn = sqlite3.connect(str(db))
    try:
        return conn.execute(query, args).fetchall()
    finally:
        conn.close()


def test_index_document_persists_semantic_and_memories_rows(tmp_path, no_embed) -> None:
    import time as _time

    db = tmp_path / "rows.db"
    mem = SemanticMemory(SQLiteStore(db))
    before = _time.time()
    mem.index_document("doc-1", "Rotate the TLS certificate", metadata={"task_id": "T-9", "issue_key": "ISS-4", "note": "Việt"})
    after = _time.time()

    ((content, task, issue, rc, meta_json, updated, emb),) = _sql(
        db,
        "SELECT content, source_task_id, source_issue_key, reinforcement_count, metadata_json, updated_at, embedding "
        "FROM semantic_memories WHERE item_id = 'doc-1'",
    )
    assert content == "Rotate the TLS certificate"
    assert (task, issue, rc, emb) == ("T-9", "ISS-4", 1, None)
    assert before <= updated <= after
    assert json.loads(meta_json) == {"category": "general", "task_id": "T-9", "issue_key": "ISS-4", "note": "Việt"}
    assert '"Việt"' in meta_json  # raw UTF-8, not \u escapes

    ((cat, score, ts, mj),) = _sql(db, "SELECT category, score, timestamp, metadata_json FROM memories WHERE item_id = 'doc-1'")
    assert (cat, score) == ("general", 1.0)
    assert before <= ts <= after
    assert mj == meta_json


def test_index_document_explicit_category_and_score_reach_legacy_row(tmp_path, no_embed) -> None:
    db = tmp_path / "rows2.db"
    mem = SemanticMemory(SQLiteStore(db))
    mem.index_document("doc-2", "Deploy freeze window", category="recipe", score=2.5, metadata={"category": "meta-cat"})
    ((cat, score, mj),) = _sql(db, "SELECT category, score, metadata_json FROM memories WHERE item_id = 'doc-2'")
    assert (cat, score) == ("recipe", 2.5)
    assert json.loads(mj)["category"] == "meta-cat"  # caller's metadata category wins in the payload


@pytest.mark.parametrize(
    ("meta", "task", "issue"),
    [
        ({"task_id": "T-1"}, "T-1", None),
        ({"issue_key": "I-1"}, None, "I-1"),
        ({"source_task_id": "S-1", "task_id": "T-1"}, "S-1", None),
        ({"source_issue_key": "SI-1", "issue_key": "I-1"}, None, "SI-1"),
        ({"source_task_id": "", "task_id": "T-2"}, "T-2", None),
        ({"unrelated": 1}, None, None),
    ],
)
def test_source_keys_resolve_with_documented_precedence(tmp_path, no_embed, meta, task, issue) -> None:
    db = tmp_path / "keys.db"
    SemanticMemory(SQLiteStore(db)).index_document("k", "key precedence text", metadata=meta)
    assert _sql(db, "SELECT source_task_id, source_issue_key FROM semantic_memories WHERE item_id = 'k'") == [(task, issue)]


def test_reopened_bm25_index_restores_item_fields(tmp_path, no_embed, monkeypatch) -> None:
    # No-FTS5 build: the reload path rebuilds the in-memory index from semantic_memories.
    _no_fts(monkeypatch)
    db = tmp_path / "reload.db"
    SemanticMemory(SQLiteStore(db)).index_document(
        "d1", "database failover runbook", category="ops", score=0.75, metadata={"task_id": "T-5", "issue_key": "I-5"}
    )
    reopened = SemanticMemory(SQLiteStore(db))
    (item,) = [i for i in reopened.search("failover", top_k=5, expand_parents=False) if i.item_id == "d1"]
    assert item.item_id == "d1"
    assert item.category == "ops"
    assert item.content == "database failover runbook"
    assert item.source_task_id == "T-5"
    assert item.source_issue_key == "I-5"
    assert item.reinforcement_count == 1
    assert item.metadata == {"category": "ops", "task_id": "T-5", "issue_key": "I-5"}
    assert item.timestamp > 1_000_000_000

    # Explicit source_* keys win on reload too (no task_id/issue_key fallback needed).
    SemanticMemory(SQLiteStore(db)).index_document(
        "d2", "failover drill checklist", metadata={"source_task_id": "S-R", "source_issue_key": "SI-R"}
    )
    second = SemanticMemory(SQLiteStore(db))
    (item2,) = [i for i in second.search("failover drill", top_k=5, expand_parents=False) if i.item_id == "d2"]
    assert (item2.source_task_id, item2.source_issue_key) == ("S-R", "SI-R")


def test_reload_defaults_for_bare_legacy_row(tmp_path, no_embed, monkeypatch) -> None:
    _no_fts(monkeypatch)
    db = tmp_path / "bare.db"
    store = SQLiteStore(db)
    SemanticMemory(store)  # creates schema
    conn = sqlite3.connect(str(db))
    conn.execute(
        "INSERT INTO semantic_memories (item_id, content, reinforcement_count, metadata_json, updated_at) "
        "VALUES ('bare', 'legacy bare row content', 3, NULL, NULL)"
    )
    conn.commit()
    conn.close()
    index = SemanticMemory(store)._load_fallback_from_db()
    (item,) = index.search("legacy", top_k=5)
    assert item.item_id == "bare"
    assert item.category == "general"
    assert item.score > 0  # BM25 relevance, not the stored score
    assert item.timestamp == 0.0
    assert item.metadata == {}
    assert item.source_task_id is None and item.source_issue_key is None
    assert item.reinforcement_count == 3


def test_checkout_scoped_reload_returns_only_matching_rows(tmp_path, no_embed, monkeypatch) -> None:
    _no_fts(monkeypatch)
    db = tmp_path / "ckpt.db"
    mem = SemanticMemory(SQLiteStore(db))
    mem.index_document("in", "shared phrase alpha", metadata={"checkout": "/proj/a"})
    mem.index_document("out", "shared phrase alpha", metadata={"checkout": "/proj/b"})
    mem.index_document("none", "shared phrase alpha")
    scoped = mem._load_fallback_from_db(checkout="/proj/a")
    assert [i.item_id for i in scoped.search("alpha", top_k=10)] == ["in"]
    assert sorted(i.item_id for i in mem._load_fallback_from_db().search("alpha", top_k=10)) == ["in", "none", "out"]


def test_dedupe_merge_keeps_canonical_id_and_reports_reinforcement(tmp_path, monkeypatch) -> None:
    table = {"Redis restore procedure": [1.0, 0.0, 0.0, 0.0, 0.0], "Redis restore procedure copy": [0.99, 0.1, 0.0, 0.0, 0.0]}
    _vectors(monkeypatch, table)
    db = tmp_path / "merge.db"
    mem = SemanticMemory(SQLiteStore(db))
    mem.index_document("orig", "Redis restore procedure")
    mem.index_document("dup", "Redis restore procedure copy", metadata={"task_id": "T-D"})
    assert {r[0] for r in _sql(db, "SELECT item_id FROM memories")} == {"orig"}
    assert _sql(db, "SELECT reinforcement_count, source_task_id FROM semantic_memories") == [(2, "T-D")]
    merged = SemanticMemory(SQLiteStore(db)).search("restore", top_k=5, expand_parents=False)
    assert [i.item_id for i in merged] == ["orig"]


def test_index_document_stores_vector_row_for_new_document(tmp_path, monkeypatch) -> None:
    _vectors(monkeypatch, {"vector doc": [0.0, 1.0, 0.0]})
    db = tmp_path / "vec.db"
    SemanticMemory(SQLiteStore(db)).index_document("v1", "vector doc")
    ((item_id, blob),) = _sql(db, "SELECT item_id, vec FROM memory_vectors")
    assert item_id == "v1"
    assert embedder.unpack(blob) == pytest.approx([0.0, 1.0, 0.0])


def test_vector_search_orders_scores_and_honours_filters(tmp_path, monkeypatch) -> None:
    table = {
        "alpha doc": [1.0, 0.0, 0.0],
        "beta doc": [0.6, 0.8, 0.0],
        "gamma doc": [0.0, 1.0, 0.0],
        "Q-alpha": [1.0, 0.0, 0.0],
        "Q-odd": [1.0, 0.7, 0.0],
    }
    _vectors(monkeypatch, table)
    db = tmp_path / "vsearch.db"
    mem = SemanticMemory(SQLiteStore(db))
    mem.index_document("a", "alpha doc", category="ops", metadata={"task_id": "T-A", "checkout": "/p"})
    mem.index_document("b", "beta doc", category="ops", metadata={"issue_key": "I-B"})
    mem.index_document("g", "gamma doc", category="recipe")

    hits = mem._vector_search("Q-alpha", None, top_k=3)
    assert [h.item_id for h in hits] == ["a", "b", "g"]
    assert [h.score for h in hits] == [1.0, 0.6, 0.0]
    assert hits[0].source_task_id == "T-A" and hits[0].category == "ops" and hits[0].content == "alpha doc"
    assert hits[1].source_issue_key == "I-B" and hits[1].source_task_id is None
    assert all(h.reinforcement_count == 1 for h in hits)

    assert [h.item_id for h in mem._vector_search("Q-alpha", None, top_k=2)] == ["a", "b"]
    assert [h.item_id for h in mem._vector_search("Q-alpha", "recipe", top_k=5)] == ["g"]
    assert [h.item_id for h in mem._vector_search("Q-alpha", None, top_k=5, checkout="/p")] == ["a"]

    odd = next(h for h in mem._vector_search("Q-odd", None, top_k=5) if h.item_id == "a")
    assert odd.score == pytest.approx(0.8192)  # cos = 1/sqrt(1.49), rounded to 4 dp, not 5


def test_vector_search_without_query_vector_is_empty(tmp_path, monkeypatch) -> None:
    _vectors(monkeypatch, {"doc": [1.0, 0.0]})
    mem = SemanticMemory(SQLiteStore(tmp_path / "vnone.db"))
    mem.index_document("d", "doc")
    monkeypatch.setattr(embedder, "embed", lambda texts, query=False: None)
    assert mem._vector_search("anything", None, top_k=5) == []


def test_vector_only_row_without_semantic_row_defaults_reinforcement_to_one(tmp_path, monkeypatch) -> None:
    _vectors(monkeypatch, {"Q": [1.0, 0.0]})
    db = tmp_path / "orphan.db"
    mem = SemanticMemory(SQLiteStore(db))
    conn = sqlite3.connect(str(db))
    conn.execute(
        "INSERT INTO memories (item_id, category, content, score, timestamp, metadata_json) "
        "VALUES ('orphan', 'general', 'orphan text', 1.0, 5.0, '{\"issue_key\": \"O-1\"}')"
    )
    conn.execute("INSERT INTO memory_vectors (item_id, vec) VALUES ('orphan', ?)", (embedder.pack([1.0, 0.0]),))
    conn.commit()
    conn.close()
    (hit,) = mem._vector_search("Q", None, top_k=5)
    assert hit.reinforcement_count == 1
    assert hit.source_issue_key == "O-1"
    assert hit.timestamp == 5.0


# ── Gate 2 killers, round 2: search fusion, dedupe scan, migration, telemetry ──
# Same discipline as above: real temp SQLite, table-driven embeddings, and exact
# expected values (RRF = sum 1/(60+rank), BM25 with the textbook formula).

from types import SimpleNamespace  # noqa: E402

from agent_system.core.contracts import TraceRecord  # noqa: E402
from agent_system.core.truncator import ContextBudget  # noqa: E402
from agent_system.memory import semantic as semantic_mod  # noqa: E402
from agent_system.memory.episodic import EpisodicMemory  # noqa: E402


def _recording_vectors(monkeypatch: pytest.MonkeyPatch, table: dict[str, list[float]]) -> list[tuple[tuple[str, ...], bool]]:
    calls: list[tuple[tuple[str, ...], bool]] = []
    dim = len(next(iter(table.values())))

    def fake(texts, query=False):  # type: ignore[no-untyped-def]
        calls.append((tuple(texts), bool(query)))
        return [list(table.get(t, [0.0] * dim)) for t in texts]

    monkeypatch.setattr(embedder, "embed", fake)
    return calls


def _sql_rows(db, query: str, args: tuple = ()) -> list[tuple]:
    return _sql(db, query, args)


def test_keyword_pool_is_max_of_25_and_top_k_and_category_filter_applies(tmp_path, no_embed, monkeypatch) -> None:
    monkeypatch.setattr(SemanticMemory, "_check_and_init_fts5", lambda self: False)
    mem = SemanticMemory(SQLiteStore(tmp_path / "pool.db"))
    for i in range(45):
        mem.index_document(f"p{i}", f"alpha item {i}", category="ops" if i % 2 == 0 else "recipe")
    pools: list[int] = []
    real = mem._keyword_search

    def spy(*args, **kwargs):  # type: ignore[no-untyped-def]
        found = real(*args, **kwargs)
        pools.append(len(found))
        return found

    monkeypatch.setattr(mem, "_keyword_search", spy)
    assert len(mem.search("alpha", top_k=10, expand_parents=False)) == 10
    assert len(mem.search("alpha", top_k=40, expand_parents=False)) == 40
    assert pools == [25, 40]  # pool = max(25, top_k)
    ops = mem.search("alpha", category="ops", top_k=40, expand_parents=False)
    assert ops and all(item.category == "ops" for item in ops)


def test_search_default_top_k_is_ten(tmp_path, no_embed, monkeypatch) -> None:
    monkeypatch.setattr(SemanticMemory, "_check_and_init_fts5", lambda self: False)
    mem = SemanticMemory(SQLiteStore(tmp_path / "topk.db"))
    for i in range(12):
        mem.index_document(f"t{i}", f"alpha note {i}")
    assert len(mem.search("alpha", expand_parents=False)) == 10


def test_bm25_default_top_k_and_unknown_first_term(tmp_path) -> None:
    idx = PurePythonBM25()
    for i in range(5):
        idx.add_document(_base(item_id=f"b{i}", content=f"alpha body {i}"))
    assert len(idx.search("alpha")) == 3  # default top_k
    assert len(idx.search("zzz alpha", top_k=5)) == 5  # an unknown term must not stop the scan


def test_bm25_scores_match_textbook_formula_on_one_token_corpus() -> None:
    # avg_doc_len is exactly 1 here; the length normalisation must use that, not a floor of 2.
    idx = PurePythonBM25()
    for item_id, text in (("x", "alpha"), ("y", "beta"), ("z", "gamma")):
        idx.add_document(_base(item_id=item_id, content=text))
    n, df = 3, 1
    idf = math.log((n - df + 0.5) / (df + 0.5) + 1.0)
    k1, b, tf, doc_len, avg = 1.5, 0.75, 1, 1, 1.0
    expected = idf * (tf * (k1 + 1)) / (tf + k1 * (1 - b + b * (doc_len / avg)))
    (hit,) = idx.search("alpha", top_k=3)
    assert hit.item_id == "x"
    assert hit.score == pytest.approx(round(expected, 4), abs=1e-4)


def test_index_document_item_fields_visible_in_memory_search(tmp_path, no_embed, monkeypatch) -> None:
    monkeypatch.setattr(SemanticMemory, "_check_and_init_fts5", lambda self: False)
    db = tmp_path / "fields.db"
    mem = SemanticMemory(SQLiteStore(db))
    mem.index_document(
        "f1", "gamma runbook text", category="ops", metadata={"source_task_id": "S-F", "source_issue_key": "SI-F"}
    )
    ((updated,),) = _sql(db, "SELECT updated_at FROM semantic_memories WHERE item_id = 'f1'")
    (item,) = mem.search("gamma", expand_parents=False)
    assert item.item_id == "f1"
    assert item.category == "ops"
    assert item.content == "gamma runbook text"
    assert item.timestamp == pytest.approx(updated)
    assert item.metadata == {"category": "ops", "source_task_id": "S-F", "source_issue_key": "SI-F"}
    assert (item.source_task_id, item.source_issue_key, item.reinforcement_count) == ("S-F", "SI-F", 1)


def test_rrf_scores_are_exact_sums_of_reciprocal_ranks(tmp_path, no_embed, monkeypatch) -> None:
    monkeypatch.setattr(SemanticMemory, "_check_and_init_fts5", lambda self: False)
    mem = SemanticMemory(SQLiteStore(tmp_path / "kw.db"))
    mem.index_document("shared", "alpha shared")
    mem.index_document("other", "alpha other padded with more words")
    by_id = {i.item_id: i for i in mem.search("alpha", top_k=5, expand_parents=False)}
    assert by_id["shared"].score == pytest.approx(round(1 / 61, 6))  # keyword rank 1
    assert by_id["other"].score == pytest.approx(round(1 / 62, 6))  # keyword rank 2


def test_vector_scores_are_exact_cosines(tmp_path, monkeypatch) -> None:
    table = {"alpha shared": [1.0, 0.0, 0.0], "beta other": [0.5, 0.866025, 0.0], "alpha": [1.0, 0.0, 0.0]}
    _vectors(monkeypatch, table)
    mem = SemanticMemory(SQLiteStore(tmp_path / "rrf.db"))
    mem.index_document("shared", "alpha shared")
    mem.index_document("other", "beta other")
    by_id = {i.item_id: i for i in mem.search("alpha", top_k=5, expand_parents=False)}
    assert by_id["shared"].score == pytest.approx(1.0)  # cosine, no edges: centrality 0
    assert by_id["other"].score == pytest.approx(0.5, abs=1e-4)


def test_rrf_list_position_drives_the_rank_four_clamp(tmp_path, no_embed, monkeypatch) -> None:
    monkeypatch.setattr(SemanticMemory, "_check_and_init_fts5", lambda self: False)
    mem = SemanticMemory(SQLiteStore(tmp_path / "clamp.db"))
    originals = []
    for i in range(5):
        text = "alpha " + "x" * 395 + f" doc{i}"
        originals.append(text)
        mem.index_document(f"c{i}", text, metadata={"task_id": "T-NONE"})
    results = mem.search("alpha", top_k=5, expand_parents=False)
    assert [r.item_id for r in results] == [f"c{i}" for i in range(5)]
    assert [r.content for r in results[:3]] == originals[:3]  # ranks 1-3 keep full text
    for r, original in zip(results[3:], originals[3:]):
        assert len(r.content) < len(original)  # ranks 4+ are clamped to an insight


def test_parent_trace_text_is_joined_by_newlines_and_not_capped_at_3kb(tmp_path, no_embed, monkeypatch) -> None:
    monkeypatch.setattr(SemanticMemory, "_check_and_init_fts5", lambda self: False)
    store = SQLiteStore(tmp_path / "parent.db")
    episodic = EpisodicMemory(store)
    episodic.record_trace(TraceRecord("T-P", 0, "a", "o0"))
    episodic.record_trace(TraceRecord("T-P", 1, "b", "o" * 5000))
    mem = SemanticMemory(store)
    mem.index_document("p1", "alpha parent doc", metadata={"task_id": "T-P"})
    (item,) = mem.search("alpha", top_k=1, max_bytes=ContextBudget.EPISODIC_PARENT_BYTES + 4096)
    assert "[PARENT TRACE T-P]\nstep 0: a -> o0\nstep 1: b -> " in item.content
    assert item.content.count("o") >= 5000
    assert "[TRUNCATED]" not in item.content


def test_dedupe_merge_is_visible_on_same_instance_search(tmp_path, monkeypatch) -> None:
    _vectors(monkeypatch, {"Redis restore procedure": [1.0, 0.0, 0.0], "Redis restore copy": [0.99, 0.1, 0.0]})
    monkeypatch.setattr(SemanticMemory, "_check_and_init_fts5", lambda self: False)
    db = tmp_path / "samehit.db"
    mem = SemanticMemory(SQLiteStore(db))
    mem.index_document("orig", "Redis restore procedure")
    mem.index_document("dup", "Redis restore copy")
    (hit,) = mem.search("restore", top_k=5, expand_parents=False)
    assert hit.item_id == "orig"
    assert hit.reinforcement_count == 2
    (vhit,) = mem._vector_search("Redis restore procedure", None, top_k=5)
    assert (vhit.item_id, vhit.reinforcement_count) == ("orig", 2)


def test_dedupe_newcomer_without_issue_key_still_merges(tmp_path, monkeypatch) -> None:
    _vectors(monkeypatch, {"keyed row": [1.0, 0.0], "issueless copy": [1.0, 0.0]})
    db = tmp_path / "issueless.db"
    mem = SemanticMemory(SQLiteStore(db))
    mem.index_document("keyed", "keyed row", metadata={"issue_key": "I-1"})
    mem.index_document("plain", "issueless copy")
    assert _sql(db, "SELECT item_id FROM semantic_memories") == [("keyed",)]


def test_dedupe_scan_skips_other_lineage_and_polarity_then_merges(tmp_path, monkeypatch) -> None:
    table = {
        "Other lineage restore": [1.0, 0.0, 0.0],
        "Disable redis restore procedure": [0.99, 0.141067, 0.0],
        "Enable redis restore procedure backup": [0.95, 0.312250, 0.0],
        "Enable redis restore procedure": [1.0, 0.0, 0.0],
    }
    _vectors(monkeypatch, table)
    db = tmp_path / "scan.db"
    mem = SemanticMemory(SQLiteStore(db))
    mem.index_document("r1", "Other lineage restore", metadata={"issue_key": "I-OTHER"})
    mem.index_document("r2", "Disable redis restore procedure", metadata={"issue_key": "I-NEW"})
    mem.index_document("r3", "Enable redis restore procedure backup", metadata={"issue_key": "I-NEW"})
    assert {r[0] for r in _sql(db, "SELECT item_id FROM semantic_memories")} == {"r1", "r2", "r3"}
    mem.index_document("newdoc", "Enable redis restore procedure", metadata={"issue_key": "I-NEW"})
    assert {r[0] for r in _sql(db, "SELECT item_id FROM semantic_memories")} == {"r1", "r2", "r3"}
    assert _sql(db, "SELECT reinforcement_count FROM semantic_memories WHERE item_id = 'r3'") == [(2,)]


@pytest.mark.parametrize(
    ("legacy_rows", "semantic_rows", "expect_copied"),
    [
        (1, 0, True),  # a single legacy row must still migrate
        (2, 0, True),
        (0, 0, False),
        (2, 2, False),  # semantic store already at least as large: no migration
    ],
)
def test_legacy_memories_migrate_only_when_semantic_store_is_behind(tmp_path, legacy_rows, semantic_rows, expect_copied) -> None:
    db = tmp_path / f"mig-{legacy_rows}-{semantic_rows}.db"
    store = SQLiteStore(db)
    SemanticMemory(store)  # schema only
    conn = sqlite3.connect(str(db))
    for i in range(legacy_rows):
        conn.execute(
            "INSERT INTO memories (item_id, category, content, score, timestamp, metadata_json) VALUES (?, 'general', ?, 1.0, 5.0, ?)",
            (f"L{i}", f"legacy text {i}", json.dumps({"task_id": f"T-L{i}"})),
        )
    for i in range(semantic_rows):
        conn.execute(
            "INSERT INTO semantic_memories (item_id, content, reinforcement_count, metadata_json, updated_at) "
            "VALUES (?, ?, 1, '{}', 1.0)",
            (f"S{i}", f"semantic text {i}"),
        )
    conn.commit()
    conn.close()

    SemanticMemory(store)  # the migration runs in the constructor
    ids = {r[0] for r in _sql(db, "SELECT item_id FROM semantic_memories")}
    if expect_copied:
        assert ids == {f"L{i}" for i in range(legacy_rows)}
        rows = _sql(db, "SELECT item_id, source_task_id, reinforcement_count, updated_at FROM semantic_memories ORDER BY item_id")
        assert rows[0] == ("L0", "T-L0", 1, 5.0)
    else:
        assert ids == {f"S{i}" for i in range(semantic_rows)}


def test_failed_fts5_probe_disables_fts_and_search_still_answers(tmp_path, no_embed) -> None:
    class _NoFts5Cursor:
        def __init__(self, inner: sqlite3.Cursor) -> None:
            self._inner = inner

        def execute(self, sql: str, *args: object) -> sqlite3.Cursor:
            if "fts5" in sql.lower():
                raise sqlite3.OperationalError("no such module: fts5")
            return self._inner.execute(sql, *args)

        def __getattr__(self, name: str) -> object:
            return getattr(self._inner, name)

    class _NoFts5Store(SQLiteStore):
        @contextmanager
        def transaction(self, immediate: bool = False):  # type: ignore[no-untyped-def]
            with super().transaction(immediate=immediate) as cur:
                yield _NoFts5Cursor(cur)

    mem = SemanticMemory(_NoFts5Store(tmp_path / "nofts.db"))
    assert mem.has_fts5 is False
    mem.index_document("n1", "fallback keyword path works")
    assert [i.item_id for i in mem.search("fallback", expand_parents=False)] == ["n1"]


def test_default_telemetry_collector_is_used_when_none_passed(tmp_path, no_embed, monkeypatch) -> None:
    class _Collector:
        def __init__(self) -> None:
            self.calls: list[tuple[float, int]] = []

        def record_rrf_search(self, latency_ms: float, parent_expansion_bytes: int) -> None:
            self.calls.append((latency_ms, parent_expansion_bytes))

    default = _Collector()
    monkeypatch.setattr(semantic_mod, "get_default_telemetry", lambda: default)
    mem = SemanticMemory(SQLiteStore(tmp_path / "tel.db"))
    mem.index_document("t1", "telemetry probe text")
    mem.search("telemetry", expand_parents=False)
    assert len(default.calls) == 1


def test_search_reports_latency_in_milliseconds_and_expansion_bytes(tmp_path, no_embed, monkeypatch) -> None:
    class _Collector:
        def __init__(self) -> None:
            self.calls: list[tuple[float, int]] = []

        def record_rrf_search(self, latency_ms: float, parent_expansion_bytes: int) -> None:
            self.calls.append((latency_ms, parent_expansion_bytes))

    collector = _Collector()
    mem = SemanticMemory(SQLiteStore(tmp_path / "lat.db"), telemetry=collector)
    mem.index_document("l1", "latency probe text")
    clock = iter([1.0, 1.25])
    monkeypatch.setattr(semantic_mod, "time", SimpleNamespace(perf_counter=lambda: next(clock), time=_real_time.time))
    mem.search("latency", expand_parents=False)
    assert collector.calls == [(250.0, 0)]


def test_vector_branch_receives_query_flag_and_honours_both_filters(tmp_path, monkeypatch) -> None:
    table = {"alpha doc": [1.0, 0.0, 0.0], "Q-alpha": [1.0, 0.0, 0.0]}
    calls = _recording_vectors(monkeypatch, table)
    mem = SemanticMemory(SQLiteStore(tmp_path / "flag.db"))
    mem.index_document("a", "alpha doc", category="ops", metadata={"checkout": "/p"})
    hits = mem._vector_search("Q-alpha", "ops", top_k=5, checkout="/p")
    assert [h.item_id for h in hits] == ["a"]
    assert ((("Q-alpha",), True)) in calls  # query embedding is requested with query=True
    assert all(flag is False for texts, flag in calls if texts == ("alpha doc",))


def test_vector_hits_expose_metadata_keys_and_null_metadata_defaults(tmp_path, monkeypatch) -> None:
    table = {"vec doc": [1.0, 0.0], "Q": [1.0, 0.0]}
    _vectors(monkeypatch, table)
    db = tmp_path / "vmeta.db"
    mem = SemanticMemory(SQLiteStore(db))
    mem.index_document(
        "v1", "vec doc", metadata={"source_task_id": "S-V", "task_id": "T-V", "source_issue_key": "SI-V"}
    )
    (hit,) = mem._vector_search("Q", None, top_k=5)
    assert hit.metadata == {"category": "general", "source_task_id": "S-V", "task_id": "T-V", "source_issue_key": "SI-V"}
    assert (hit.source_task_id, hit.source_issue_key) == ("S-V", "SI-V")

    conn = sqlite3.connect(str(db))
    conn.execute(
        "INSERT INTO memories (item_id, category, content, score, timestamp, metadata_json) "
        "VALUES ('nullmeta', 'general', 'null meta text', 1.0, 2.0, NULL)"
    )
    conn.execute("INSERT INTO memory_vectors (item_id, vec) VALUES ('nullmeta', ?)", (embedder.pack([1.0, 0.0]),))
    conn.commit()
    conn.close()
    null_hit = next(h for h in mem._vector_search("Q", None, top_k=5) if h.item_id == "nullmeta")
    assert null_hit.metadata == {}
    assert null_hit.reinforcement_count == 1


def test_search_category_filter_also_applies_to_vector_branch(tmp_path, monkeypatch) -> None:
    table = {"ops doc": [1.0, 0.0], "recipe doc": [0.9, 0.436], "Q": [1.0, 0.0]}
    _vectors(monkeypatch, table)
    mem = SemanticMemory(SQLiteStore(tmp_path / "catvec.db"))
    mem.index_document("ops1", "ops doc", category="ops")
    mem.index_document("rec1", "recipe doc", category="recipe")
    hits = mem.search("Q", category="recipe", top_k=5, expand_parents=False)
    assert [h.item_id for h in hits] == ["rec1"]


def test_vector_branch_pool_is_max_of_25_and_top_k(tmp_path, monkeypatch) -> None:
    # Orthogonal unit vectors: no pair is near-duplicate. Cosine to Q falls strictly from v0 to v41.
    table = {f"vec {i}": [1.0 if j == i else 0.0 for j in range(42)] for i in range(42)}
    table["Q"] = [float(42 - i) for i in range(42)]
    _vectors(monkeypatch, table)
    mem = SemanticMemory(SQLiteStore(tmp_path / "vcap.db"))
    for i in range(42):
        mem.index_document(f"v{i}", f"vec {i}")

    def top_ids(top_k: int, boosted: str) -> list[str]:
        # A huge centrality puts ``boosted`` first, but only if it made it into the pool.
        monkeypatch.setattr(semantic_mod, "centrality", lambda store: {boosted: 100.0})
        # no keyword match: vector branch only
        return [h.item_id for h in mem.search("Q", top_k=top_k, expand_parents=False)]

    assert top_ids(5, "v24")[0] == "v24"  # 25th candidate is in
    assert top_ids(5, "v25") == ["v0", "v1", "v2", "v3", "v4"]  # 26th is out
    assert top_ids(40, "v39")[0] == "v39"  # 40th is in
    assert top_ids(40, "v40") == [f"v{i}" for i in range(40)]  # 41st is out


def test_rank_three_keeps_parent_expansion_and_timestamps_are_preserved(tmp_path, no_embed, monkeypatch) -> None:
    monkeypatch.setattr(SemanticMemory, "_check_and_init_fts5", lambda self: False)
    store = SQLiteStore(tmp_path / "rank3.db")
    EpisodicMemory(store).record_trace(TraceRecord("T-R3", 0, "a", "o"))
    mem = SemanticMemory(store)
    for i in range(4):
        mem.index_document(f"r{i}", f"alpha rank doc {i}", metadata={"task_id": "T-R3"})
    hits = mem.search("alpha", top_k=4, max_bytes=ContextBudget.EPISODIC_PARENT_BYTES)
    assert [h.item_id for h in hits][:3] == ["r0", "r1", "r2"]
    for h in hits[:3]:
        assert "[PARENT TRACE T-R3]" in h.content  # rank 3 is still expanded
    stored = dict(_sql(tmp_path / "rank3.db", "SELECT item_id, updated_at FROM semantic_memories"))
    for h in hits:
        assert h.timestamp == pytest.approx(stored[h.item_id])
