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
import sqlite3
from collections.abc import Callable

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
    m._lookup_recipe = lambda key: "RECIPE BODY" if key == "ISS" else None  # type: ignore[method-assign]
    m._fetch_trace_text = lambda tid: "step 0: a -> b" if tid == "TSK" else None  # type: ignore[method-assign]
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
