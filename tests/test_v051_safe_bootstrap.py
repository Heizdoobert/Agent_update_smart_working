"""v0.5.1 — Safe Bootstrap & Incremental Ingestion tests (T1–T10).

Isolation:
  * All DB writes are routed to ``tmp_path`` (explicit ``db_path`` on
    KnowledgeIngester, or ``AGENT_SYSTEM_DB_DIR`` for CLI-level tests).
  * No test touches ``~/.agent_system`` or any real DB.
  * Embedding settings are isolated per test with monkeypatch.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from agent_system.cli.main import main
from agent_system.sdk.ingestion import IngestionResult, KnowledgeIngester
from agent_system.sdk.scanner import CodebaseScanner, ProjectManifest
from agent_system.storage.sqlite_store import SQLiteStore

# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────


def _mk_manifest(root: Path, docs: list[str]) -> ProjectManifest:
    """Build a minimal ProjectManifest for a tmp repo with the given docs."""
    return ProjectManifest(
        root_path=str(root),
        primary_language="Python",
        tech_stack=["Python"],
        documentation_files=list(docs),
        detected_rules=[],
    )


def _semantic_count(db_path: Path, pattern: str = "%") -> int:
    """Count rows in semantic_memories matching item_id LIKE pattern."""
    store = SQLiteStore(db_path=db_path)

    def _count(cur: sqlite3.Cursor) -> int:
        return cur.execute(
            "SELECT COUNT(*) AS n FROM semantic_memories WHERE item_id LIKE ?;",
            (pattern,),
        ).fetchone()["n"]

    return store.execute_with_retry(_count)


# ─────────────────────────────────────────────────────────────────────────────
# T1 — prune docs/node_modules
# ─────────────────────────────────────────────────────────────────────────────


def test_T1_prune_docs_node_modules(tmp_path: Path) -> None:
    """Files under docs/node_modules/ must NOT appear in documentation_files."""
    (tmp_path / "docs" / "node_modules" / "junk").mkdir(parents=True)
    (tmp_path / "docs" / "node_modules" / "junk" / "junk.md").write_text("vendor junk\n")
    (tmp_path / "docs" / "real.md").write_text("# Real doc\n\nContent.\n")

    scanner = CodebaseScanner(root_path=tmp_path)
    manifest = scanner.scan()

    assert "docs/real.md" in manifest.documentation_files
    assert not any("node_modules" in f for f in manifest.documentation_files)


# ─────────────────────────────────────────────────────────────────────────────
# T2 — prune ALL IGNORED_DIR_NAMES (parametrized)
# ─────────────────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def isolate_embedding_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_SYSTEM_NO_EMBED", "1")


@pytest.mark.parametrize(
    "ignored", ["node_modules", ".git", ".venv", "venv", "__pycache__", "dist", "build", "_build", ".docusaurus", ".next", "target"]
)
def test_T2_prune_all_ignored_dirs(tmp_path: Path, ignored: str) -> None:
    """Every name in IGNORED_DIR_NAMES must be pruned from the docs walk.

    The directory is created with the EXACT name from IGNORED_DIR_NAMES
    (e.g. ``.git``, ``node_modules``, ``__pycache__``) because the prune
    logic compares the actual directory name against that frozenset.
    """
    # Use the exact ignored name as the subdirectory under docs/
    (tmp_path / "docs" / ignored).mkdir(parents=True)
    (tmp_path / "docs" / ignored / "x.md").write_text("ignored content\n")
    (tmp_path / "docs" / "legit.md").write_text("legit\n")

    scanner = CodebaseScanner(root_path=tmp_path)
    manifest = scanner.scan()

    assert "docs/legit.md" in manifest.documentation_files
    # The file inside the ignored dir must NOT appear
    assert not any(f"docs/{ignored}/" in f for f in manifest.documentation_files)


# ─────────────────────────────────────────────────────────────────────────────
# T3 — MAX_DOC_FILES cap + docs_truncated flag
# ─────────────────────────────────────────────────────────────────────────────


def test_T3_max_doc_files_cap_and_truncation_flag(tmp_path: Path) -> None:
    """When docs/ has more .md files than max_doc_files, only the first-N
    (sorted by rel path) are kept and docs_truncated is True."""
    N = 10  # small cap for a fast test
    total = N + 20  # 30 files total
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    for i in range(total):
        (docs_dir / f"doc_{i:04d}.md").write_text(f"# doc {i}\n\nContent {i}.\n")

    scanner = CodebaseScanner(root_path=tmp_path, max_doc_files=N)
    manifest = scanner.scan()

    assert len(manifest.documentation_files) == N
    assert manifest.extra_metadata.get("docs_truncated") is True
    # Deterministic: first-N in sorted order
    expected = [f"docs/doc_{i:04d}.md" for i in range(N)]
    assert manifest.documentation_files == expected


# ─────────────────────────────────────────────────────────────────────────────
# T4 — deterministic ordering across two runs
# ─────────────────────────────────────────────────────────────────────────────


def test_T4_deterministic_ordering(tmp_path: Path) -> None:
    """Two consecutive scans on the same tree must produce identical order."""
    docs_dir = tmp_path / "docs"
    (docs_dir / "sub").mkdir(parents=True)
    for name in ["zeta.md", "alpha.md", "beta.md", "sub/gamma.md"]:
        (docs_dir / name).write_text(f"# {name}\n\nBody.\n")

    scanner = CodebaseScanner(root_path=tmp_path)
    run1 = scanner.scan().documentation_files
    run2 = scanner.scan().documentation_files

    assert run1 == run2
    # Sorted by POSIX relative path
    assert run1 == sorted(run1, key=lambda p: p.replace("\\", "/"))


# ─────────────────────────────────────────────────────────────────────────────
# T5 — incremental double-run: 0 re-index, 0 duplicate chunks
# ─────────────────────────────────────────────────────────────────────────────


def test_T5_incremental_double_run_skips_unchanged(tmp_path: Path) -> None:
    """Run 1 indexes N docs. Run 2 (same files) skips all N (0 chunks).
    semantic_memories row count must NOT increase after run 2."""
    (tmp_path / "docs").mkdir()
    (tmp_path / "README.md").write_text("# R\n\nIntro.\n\n## Guide\nStep 1.\n")
    (tmp_path / "docs" / "a.md").write_text("# A\n\nBody A.\n\n## S\nText.\n")
    (tmp_path / "docs" / "b.md").write_text("# B\n\nBody B.\n\n## S\nText.\n")
    docs = ["README.md", "docs/a.md", "docs/b.md"]

    db_path = tmp_path / "memory.db"
    manifest = _mk_manifest(tmp_path, docs)

    ing1 = KnowledgeIngester(root_path=tmp_path, db_path=db_path)
    r1 = ing1.ingest(manifest)
    assert r1.chunks_indexed > 0, "run 1 must index at least one chunk"
    assert r1.files_skipped == 0, "run 1 has no prior fingerprints"
    count_after_r1 = _semantic_count(db_path)
    assert count_after_r1 > 0

    ing2 = KnowledgeIngester(root_path=tmp_path, db_path=db_path)
    r2 = ing2.ingest(manifest)
    assert r2.chunks_indexed == 0, "run 2 must index 0 chunks (all skipped)"
    assert r2.files_skipped == len(docs), "run 2 must skip all 3 files"
    assert _semantic_count(db_path) == count_after_r1, "no new rows after run 2"


# ─────────────────────────────────────────────────────────────────────────────
# T6 — change detection: only the changed file is re-indexed
# ─────────────────────────────────────────────────────────────────────────────


def test_T6_change_detection_reindexes_only_changed(tmp_path: Path) -> None:
    """After run 1, modify ONE file → run 2 re-indexes only that file."""
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("# A\n\nBody A v1.\n\n## S\nText.\n")
    (tmp_path / "docs" / "b.md").write_text("# B\n\nBody B v1.\n\n## S\nText.\n")
    docs = ["docs/a.md", "docs/b.md"]
    db_path = tmp_path / "memory.db"
    manifest = _mk_manifest(tmp_path, docs)

    r1 = KnowledgeIngester(root_path=tmp_path, db_path=db_path).ingest(manifest)
    assert r1.chunks_indexed > 0
    assert r1.files_skipped == 0

    # Modify only a.md
    (tmp_path / "docs" / "a.md").write_text("# A\n\nBody A v2 CHANGED.\n\n## S\nText.\n")

    r2 = KnowledgeIngester(root_path=tmp_path, db_path=db_path).ingest(manifest)
    assert r2.files_skipped == 1, "only b.md should be skipped"
    assert r2.chunks_indexed > 0, "a.md must be re-indexed"


# ─────────────────────────────────────────────────────────────────────────────
# T7 — --force bypass: re-index ALL files
# ─────────────────────────────────────────────────────────────────────────────


def test_T7_force_bypass_reindexes_all(tmp_path: Path) -> None:
    """After run 1, --force run 2 re-indexes every file (0 skipped)."""
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("# A\n\nBody.\n\n## S\nText.\n")
    (tmp_path / "docs" / "b.md").write_text("# B\n\nBody.\n\n## S\nText.\n")
    docs = ["docs/a.md", "docs/b.md"]
    db_path = tmp_path / "memory.db"
    manifest = _mk_manifest(tmp_path, docs)

    r1 = KnowledgeIngester(root_path=tmp_path, db_path=db_path).ingest(manifest)
    assert r1.chunks_indexed > 0 and r1.files_skipped == 0

    r2 = KnowledgeIngester(root_path=tmp_path, db_path=db_path, force=True).ingest(manifest)
    assert r2.files_skipped == 0, "--force must skip 0 files"
    assert r2.chunks_indexed > 0, "--force must re-index chunks"


# ─────────────────────────────────────────────────────────────────────────────
# T8 — --memory-only: 0 junk files in target repo
# ─────────────────────────────────────────────────────────────────────────────


def test_T8_memory_only_creates_no_junk_in_target_repo(tmp_path: Path) -> None:
    """memory_only=True must NOT create AGENTS.md, agent_plugin.json, or
    .agent/ inside the target repo. It MUST still write to the DB."""
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("# A\n\nBody.\n\n## S\nText.\n")
    docs = ["docs/a.md"]
    db_path = tmp_path / "memory.db"  # explicit — no ~/.agent_system
    manifest = _mk_manifest(tmp_path, docs)

    ing = KnowledgeIngester(root_path=tmp_path, db_path=db_path, memory_only=True)
    result = ing.ingest(manifest)

    assert result.success is True
    assert result.memory_only is True
    assert result.chunks_indexed > 0, "must still index Tier-2 chunks"

    # ZERO junk in target repo
    assert not (tmp_path / "AGENTS.md").exists(), "AGENTS.md must not be created"
    assert not (tmp_path / "agent_plugin.json").exists(), "agent_plugin.json must not be created"
    assert not (tmp_path / ".agent").exists(), ".agent/ must not be created"
    assert not (tmp_path / "plugin.py").exists(), "plugin.py must not be created"

    # DB must have the chunk
    assert _semantic_count(db_path) > 0


# ─────────────────────────────────────────────────────────────────────────────
# T9 — back-compat: init --auto (no new flags) still creates all Tier-1 files
# ─────────────────────────────────────────────────────────────────────────────


def test_T9_back_compat_init_auto_creates_tier1_files(tmp_path: Path, monkeypatch) -> None:
    """`agent-system init --auto` without --force/--memory-only must still
    create AGENTS.md, agent_plugin.json, and .agent/rules.md (legacy behavior)."""
    (tmp_path / "pyproject.toml").write_text('name = "t9app"\\n')
    (tmp_path / "README.md").write_text("# T9\\n\\nIntro.\\n\\n## Guide\\nStep 1.\\n")

    monkeypatch.chdir(tmp_path)
    # Isolate DB to tmp_path (not ~/.agent_system)
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path / "dbdir"))

    rc = main(["init", "--auto", "--json"])
    assert rc == 0

    assert (tmp_path / "AGENTS.md").exists(), "AGENTS.md must be created (legacy)"
    assert (tmp_path / "agent_plugin.json").exists(), "agent_plugin.json must be created (legacy)"
    assert (tmp_path / ".agent" / "rules.md").exists(), ".agent/rules.md must be created (legacy)"


# ─────────────────────────────────────────────────────────────────────────────
# T10 — IngestionResult back-compat defaults
# ─────────────────────────────────────────────────────────────────────────────


def test_T10_ingestion_result_new_fields_default_zero() -> None:
    """IngestionResult must accept the old 5-arg constructor and expose the
    three new fields with safe defaults (memory_only=False, *skipped=0)."""
    from pathlib import Path as _P

    r = IngestionResult(
        rules_path=_P("/tmp/rules.md"),
        plugin_path=_P("/tmp/plugin.json"),
        rules_bytes=128,
        chunks_indexed=5,
    )
    assert r.success is True
    assert r.memory_only is False
    assert r.files_skipped == 0
    assert r.chunks_skipped == 0
    # Old positional order still works
    r2 = IngestionResult(_P("a"), _P("b"), 10, 3, True)
    assert r2.success is True
    assert r2.memory_only is False


def _ingest(root: Path, db: Path, force: bool = False) -> IngestionResult:
    return KnowledgeIngester(root, db, memory_only=True, force=force).ingest(CodebaseScanner(root).scan())


def test_shared_db_upgrade_and_embedding_work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_system.memory import embedder

    calls = []

    def count(texts: list[str], query: bool = False) -> list[list[float]]:
        calls.extend(texts)
        return [[1.0, 0.0] for text in texts]

    monkeypatch.setattr(embedder, "embed", count)
    db = tmp_path / "old.db"
    store = SQLiteStore(db_path=db)
    with store.transaction() as cur:
        cur.execute("DROP TABLE checkout_documents")
        # REMOVED: cur.execute("INSERT INTO ingest_fingerprints VALUES('README.md','legacy',9,0)")
    from agent_system.memory.semantic import SemanticMemory

    memory = SemanticMemory(store)
    memory.index_document("legacy-item", "common historical content")
    calls.clear()
    roots = [tmp_path / "one", tmp_path / "two"]
    for root in roots:
        root.mkdir()
        (root / "README.md").write_text("common")
        assert _ingest(root, db).chunks_indexed == 1
    assert len(calls) == 2
    assert _ingest(roots[0], db).files_skipped == 1
    assert len(calls) == 2
    (roots[0] / "README.md").write_text("changed")
    assert _ingest(roots[0], db).chunks_indexed == 1
    assert len(calls) == 3
    assert _ingest(roots[0], db, force=True).chunks_indexed == 1
    assert len(calls) == 4
    with store.transaction() as cur:
        assert cur.execute("SELECT COUNT(*) FROM memory_vectors").fetchone()[0] == 3
        assert {r[0] for r in cur.execute("SELECT observation FROM traces")} == {"changed", "common"}
        # REMOVED: assert cur.execute("SELECT fingerprint FROM ingest_fingerprints").fetchone()[0] == "legacy"

    for fts in [True, False]:
        memory.has_fts5 = fts
        for root, expected in zip(roots, ["changed", "common"], strict=True):
            hits = memory.search(expected, checkout=root)
            assert len(hits) == 1 and expected in hits[0].content
            assert hits[0].item_id != "legacy-item"
    assert "legacy-item" in {hit.item_id for hit in memory.search("historical")}


def test_document_replace_and_ingestion_retry(tmp_path: Path) -> None:
    db = tmp_path / "memory.db"
    doc = tmp_path / "README.md"
    doc.write_text("# First\napple\n## Second\npear")
    assert _ingest(tmp_path, db).chunks_indexed == 2
    store = SQLiteStore(db_path=db)
    doc.write_text("kiwi")
    with store.transaction() as cur:
        cur.execute("CREATE TRIGGER fault BEFORE INSERT ON checkout_documents BEGIN SELECT RAISE(ABORT,'fault'); END")
    with pytest.raises(sqlite3.IntegrityError, match="fault"):
        _ingest(tmp_path, db)
    with store.transaction() as cur:
        assert len(cur.execute("SELECT content FROM semantic_memories").fetchall()) == 2
        cur.execute("DROP TRIGGER fault")
    assert _ingest(tmp_path, db).chunks_indexed == 1
    for content in ["kiwi", ""]:
        doc.write_text(content)
        _ingest(tmp_path, db, force=True)
        with store.transaction() as cur:
            for table in ("semantic_memories", "memories", "semantic_fts"):
                if not cur.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
                    continue
                rows = [r[0] for r in cur.execute(f"SELECT content FROM {table}")]
                assert len(rows) == bool(content)
                assert all("kiwi" in row for row in rows)
            assert cur.execute("SELECT observation FROM traces").fetchone()[0] == content
    doc.unlink()
    _ingest(tmp_path, db)
    with store.transaction() as cur:
        assert cur.execute("SELECT COUNT(*) FROM checkout_documents").fetchone()[0] == 0
        assert cur.execute("SELECT COUNT(*) FROM traces").fetchone()[0] == 0


def test_competing_ingests(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from agent_system.memory import embedder

    db = tmp_path / "memory.db"
    doc = tmp_path / "README.md"
    doc.write_text("current")
    _ingest(tmp_path, db)
    entered, release = Event(), Event()

    def pause(texts: list[str]) -> None:
        if "obsolete" in texts[0]:
            entered.set()
            assert release.wait(10)

    monkeypatch.setattr(embedder, "embed", pause)
    doc.write_text("obsolete")
    with ThreadPoolExecutor(max_workers=1) as pool:
        older = pool.submit(_ingest, tmp_path, db)
        try:
            assert entered.wait(10)
            doc.write_text("current")
            assert _ingest(tmp_path, db).files_skipped == 1
        finally:
            release.set()
        older.result(timeout=10)
    with SQLiteStore(db_path=db).transaction() as cur:
        assert cur.execute("SELECT observation FROM traces").fetchone()[0] == "current"


@pytest.mark.parametrize("args", [[], ["--auto"]])
def test_memory_only_cli(tmp_path: Path, args: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    import json

    root = tmp_path / "repo"
    root.mkdir()
    (root / "README.md").write_text("hello")
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path / "db"))
    assert main(["init", "--root", str(root), "--memory-only", "--json", *args]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["rules_path"] is None and payload["chunks_indexed"] == 1
    assert list(root.iterdir()) == [root / "README.md"]
    assert _semantic_count(tmp_path / "db" / "agent_system.db") == 1


@pytest.mark.parametrize("count", [1, 2, 3])
def test_shared_scan_budget(tmp_path: Path, count: int) -> None:
    (tmp_path / "README.md").write_text("root")
    docs = tmp_path / "docs"
    docs.mkdir()
    for n in reversed(range(count - 1)):
        (docs / f"{n}.md").write_text(str(n))
    manifest = CodebaseScanner(tmp_path, max_doc_files=2).scan()
    assert manifest.documentation_files == ["README.md", "docs/0.md"][: min(count, 2)]
    assert bool(manifest.extra_metadata.get("docs_truncated")) == (count > 2)


def test_document_replace_preserves_capped_and_unreadable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    first, second = docs / "a.md", docs / "b.md"
    first.write_text("alpha")
    second.write_text("beta")
    db = tmp_path / "memory.db"
    assert _ingest(tmp_path, db).chunks_indexed == 2
    manifest = CodebaseScanner(tmp_path, max_doc_files=1).scan()
    read = KnowledgeIngester._read_document

    def deny(path: Path) -> tuple[bytes, str | None]:
        if path == first:
            raise PermissionError(path)
        return read(path)

    monkeypatch.setattr(KnowledgeIngester, "_read_document", staticmethod(deny))
    result = KnowledgeIngester(tmp_path, db, memory_only=True).ingest(manifest)
    assert result.chunks_indexed == 0
    with SQLiteStore(db_path=db).transaction() as cur:
        assert {r[0] for r in cur.execute("SELECT observation FROM traces")} == {"alpha", "beta"}


def test_scan_stops_after_lookahead(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from collections.abc import Iterator

    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a.md").write_text("first")
    (docs / "b.md").write_text("lookahead")
    late = docs / "z"
    late.mkdir()
    (late / "nested.md").write_text("late")
    iterate = Path.iterdir

    def monitored(path: Path) -> Iterator[Path]:
        assert path != late
        return iter(iterate(path))

    monkeypatch.setattr(Path, "iterdir", monitored)
    manifest = CodebaseScanner(tmp_path, max_doc_files=1).scan()
    assert manifest.documentation_files == ["docs/a.md"]
    assert manifest.extra_metadata["docs_truncated"]
