"""Exact-output killers for sdk.ingestion (mutation round 4).

Each test pins an observable value of KnowledgeIngester: rules text, plugin
JSON, symlink target, SQLite rows, chunk boundaries, fingerprints and skip
counters. Real tmp-path files and a real SQLite database are used throughout.
Golden values were produced by the implementation and checked by hand against
the branch logic. Survivors triaged as equivalent live in
docs/reports/ingestion_triage_r4.md.
"""

from __future__ import annotations

import codecs
import hashlib
import json
import locale
import os
import sqlite3
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from agent_system.memory import embedder
from agent_system.sdk.ingestion import DEFAULT_RULES_BUDGET, IngestionResult, KnowledgeIngester
from agent_system.sdk.scanner import MAX_DOC_READ_BYTES, ProjectManifest

README_TEXT = "# Gateway\n\nIntro line.\n\n## Deploy\nRun docker-compose up.\n\n## Notes\nPort 8080 is open.\n"
README_CHUNKS = [
    ("Gateway", "Intro line."),
    ("Deploy", "Run docker-compose up."),
    ("Notes", "Port 8080 is open."),
]


@pytest.fixture(autouse=True)
def _workspace_default_db(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests pin the workspace default DB; the env override (set by conftest) would win over it."""
    monkeypatch.delenv("AGENT_SYSTEM_DB_DIR")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _manifest(root: Path, **overrides: Any) -> ProjectManifest:
    fields: dict[str, Any] = dict(
        root_path=str(root),
        primary_language="Python",
        tech_stack=["Python"],
        documentation_files=[],
        detected_rules=[],
    )
    fields.update(overrides)
    return ProjectManifest(**fields)


def _query(db: Path, sql: str, params: tuple[object, ...] = ()) -> list[tuple[Any, ...]]:
    conn = sqlite3.connect(str(db))
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def _guard_embed(monkeypatch: pytest.MonkeyPatch, max_calls: int) -> list[list[str]]:
    """Count embed calls on the real embedder; fail fast past max_calls (turns a livelock into a failure)."""
    real_embed = embedder.embed
    calls: list[list[str]] = []

    def guarded(texts: list[str], query: bool = False) -> list[list[float]] | None:
        calls.append(texts)
        if len(calls) > max_calls:
            raise AssertionError(f"embed called {len(calls)} times, at most {max_calls} expected")
        return real_embed(texts, query)

    monkeypatch.setattr(embedder, "embed", guarded)
    return calls


def _repo(tmp_path: Path) -> Path:
    root = (tmp_path / "repo").resolve()
    root.mkdir()
    return root


# ── IngestionResult and KnowledgeIngester construction ─────────────────────


def test_default_rules_budget_is_3072_bytes() -> None:
    assert DEFAULT_RULES_BUDGET == 3072
    assert KnowledgeIngester(".").max_rules_bytes == 3072


def test_ingestion_result_defaults_for_optional_fields() -> None:
    result = IngestionResult(rules_path=Path("a"), plugin_path=Path("b"), rules_bytes=1, chunks_indexed=2)
    assert result.success is True
    assert result.memory_only is False
    assert result.files_skipped == 0
    assert result.chunks_skipped == 0


def test_default_root_is_current_working_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _repo(tmp_path)
    monkeypatch.chdir(root)
    assert KnowledgeIngester().root_path == root


def test_constructor_resolves_root_and_default_db_is_root_agent_memory_db(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    ingester = KnowledgeIngester(root_path=str(root))
    assert ingester.root_path == root
    assert ingester.db_path is None  # resolved at ingest time
    assert ingester.force is False
    assert ingester.memory_only is False
    assert ingester.max_doc_files == 500
    ingester.ingest(_manifest(root))
    assert (root / ".agent" / "memory.db").is_file()


def test_memory_only_without_db_path_leaves_db_to_store_default(tmp_path: Path) -> None:
    ingester = KnowledgeIngester(root_path=str(_repo(tmp_path)), memory_only=True)
    assert ingester.db_path is None


def test_explicit_db_path_wins_over_memory_only_default(tmp_path: Path) -> None:
    db = tmp_path / "custom" / "x.db"
    ingester = KnowledgeIngester(root_path=str(_repo(tmp_path)), db_path=db, memory_only=True)
    assert ingester.db_path == db.resolve()


def test_negative_max_doc_files_is_clamped_to_zero(tmp_path: Path) -> None:
    assert KnowledgeIngester(root_path=str(_repo(tmp_path)), max_doc_files=-3).max_doc_files == 0


# ── Tier 1: synthesized rules markdown ────────────────────────────────────


def test_rules_golden_text_with_commands_test_framework_and_dedup(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    manifest = _manifest(
        root,
        tech_stack=["Python", "FastAPI"],
        test_framework="pytest",
        build_commands={"test": "pytest -q", "run": "uvicorn app:main"},
        detected_rules=["- Always type hints", "* Keep functions short", "- Always type hints", "**Bold**: keep it"],
    )
    result = KnowledgeIngester(root_path=root).ingest(manifest)
    expected = "\n".join(
        [
            "# Project Rules: Python",
            "",
            "## 1. Environment & Tech Stack",
            "- **Primary Language:** Python",
            "- **Core Stack:** Python, FastAPI",
            "- **Test Framework:** pytest",
            "",
            "## 2. Standard Commands",
            "```bash",
            "# test",
            "pytest -q",
            "# run",
            "uvicorn app:main",
            "```",
            "",
            "## 3. Core Coding Conventions",
            "- Always type hints",
            "- Keep functions short",
            "- **Bold**: keep it",
            "",
        ]
    )
    assert result.rules_path.read_text(encoding="utf-8") == expected
    assert result.rules_bytes == len(expected.encode("utf-8"))


def test_rules_dedup_runs_after_prefix_cleanup(tmp_path: Path) -> None:
    # S6 (owner-approved): prefix is cleaned before dedup, so "- X" and "X" collapse to one rule.
    root = _repo(tmp_path)
    result = KnowledgeIngester(root_path=root).ingest(
        _manifest(root, detected_rules=["Always type hints", "- Always type hints"])
    )
    rule_lines = result.rules_path.read_text(encoding="utf-8").split("## 3. Core Coding Conventions\n", 1)[1]
    assert rule_lines == "- Always type hints\n"


def test_rules_defaults_for_unknown_language_no_stack_no_commands_no_rules(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    manifest = _manifest(root, primary_language="Unknown", tech_stack=[])
    result = KnowledgeIngester(root_path=root).ingest(manifest)
    expected = "\n".join(
        [
            "# Project Rules: Repository",
            "",
            "## 1. Environment & Tech Stack",
            "- **Primary Language:** Repository",
            "- **Core Stack:** Standard",
            "",
            "## 2. Standard Commands",
            "```bash",
            "# No custom build/test commands detected",
            "```",
            "",
            "## 3. Core Coding Conventions",
            "- Maintain clean architecture and modular separation.",
            "- Ensure all unit and integration tests pass before handoff.",
            "- Adhere to official language conventions and safe error handling.",
            "",
        ]
    )
    assert result.rules_path.read_text(encoding="utf-8") == expected


def test_rules_stack_line_keeps_only_first_ten_entries(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    stack = [f"T{i}" for i in range(12)]
    result = KnowledgeIngester(root_path=root).ingest(_manifest(root, tech_stack=stack))
    lines = result.rules_path.read_text(encoding="utf-8").splitlines()
    assert "- **Core Stack:** T0, T1, T2, T3, T4, T5, T6, T7, T8, T9" in lines


def test_rules_keep_only_first_eight_unique_rules_in_order(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    rules = ["R0", "R1", "R0", "R2", "R3", "R4", "R5", "R6", "R7", "R8", "R9"]
    result = KnowledgeIngester(root_path=root).ingest(_manifest(root, detected_rules=rules))
    text = result.rules_path.read_text(encoding="utf-8")
    rule_lines = text.split("## 3. Core Coding Conventions\n", 1)[1].splitlines()
    assert [line for line in rule_lines if line] == [f"- R{i}" for i in range(8)]


# ── Tier 1: truncation budget ─────────────────────────────────────────────


def test_rules_are_truncated_to_custom_budget_and_bytes_match_file(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    manifest = _manifest(root, detected_rules=[f"Rule number {i} with padding text" for i in range(8)])
    result = KnowledgeIngester(root_path=root, max_rules_bytes=120).ingest(manifest)
    written = result.rules_path.read_bytes()
    expected = "# Project Rules: Python\n\n## 1. Environment & Tech Stack\n- **Primary Language:** Python\n... [TRUNCATED]"
    assert len(written) == result.rules_bytes
    assert written.decode("utf-8") == expected
    assert result.rules_bytes == 102


# ── Tier 1: AGENTS.md companion and agent_plugin.json ─────────────────────


def test_agents_md_is_relative_symlink_to_rules(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    result = KnowledgeIngester(root_path=root).ingest(_manifest(root))
    agents = root / "AGENTS.md"
    assert agents.is_symlink()
    assert Path(os.readlink(agents)) == Path(".agent/rules.md")
    assert agents.read_text(encoding="utf-8") == result.rules_path.read_text(encoding="utf-8")


def test_existing_agents_md_is_never_overwritten(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "AGENTS.md").write_text("hand written\n", encoding="utf-8", newline="\n")
    KnowledgeIngester(root_path=root).ingest(_manifest(root))
    assert not (root / "AGENTS.md").is_symlink()
    assert (root / "AGENTS.md").read_text(encoding="utf-8") == "hand written\n"


def test_dangling_agents_symlink_falls_back_to_writing_through_link(tmp_path: Path) -> None:
    # Current behaviour (not a documented contract): exists() is False for a dangling
    # link, symlink_to() then raises FileExistsError, and the OSError fallback
    # write_text() follows the link and creates the missing target with the rules.
    root = _repo(tmp_path)
    (root / "AGENTS.md").symlink_to("missing-target.md")
    result = KnowledgeIngester(root_path=root).ingest(_manifest(root))
    assert (root / "AGENTS.md").is_symlink()
    assert os.readlink(root / "AGENTS.md") == "missing-target.md"
    assert (root / "missing-target.md").read_text(encoding="utf-8") == result.rules_path.read_text(encoding="utf-8")


def test_plugin_json_exact_content_for_directory_named_project(tmp_path: Path) -> None:
    root = (tmp_path / "Demo-App").resolve()
    root.mkdir()
    KnowledgeIngester(root_path=root).ingest(_manifest(root, primary_language="Go"))
    raw = (root / "agent_plugin.json").read_text(encoding="utf-8")
    assert raw == (
        "{\n"
        '  "name": "demo_app",\n'
        '  "version": "0.1.0",\n'
        '  "description": "Domain rules and actions for Go project.",\n'
        '  "rules_path": ".agent/rules.md",\n'
        '  "entrypoint": "plugin.py",\n'
        '  "actions": [],\n'
        '  "critics": []\n'
        "}"
    )
    data = json.loads(raw)
    assert data == {
        "name": "demo_app",
        "version": "0.1.0",
        "description": "Domain rules and actions for Go project.",
        "rules_path": ".agent/rules.md",
        "entrypoint": "plugin.py",
        "actions": [],
        "critics": [],
    }


def test_plugin_name_prefers_project_name_metadata_and_normalises(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    manifest = _manifest(root, extra_metadata={"project_name": "My App-Name"})
    KnowledgeIngester(root_path=root).ingest(manifest)
    assert json.loads((root / "agent_plugin.json").read_text(encoding="utf-8"))["name"] == "my_app_name"


def test_plugin_empty_project_name_falls_back_to_directory_name(tmp_path: Path) -> None:
    root = (tmp_path / "Demo-App").resolve()
    root.mkdir()
    manifest = _manifest(root, extra_metadata={"project_name": ""})
    KnowledgeIngester(root_path=root).ingest(manifest)
    assert json.loads((root / "agent_plugin.json").read_text(encoding="utf-8"))["name"] == "demo_app"


def test_plugin_non_identifier_name_becomes_project_plugin(tmp_path: Path) -> None:
    root = (tmp_path / "9lives").resolve()
    root.mkdir()
    KnowledgeIngester(root_path=root).ingest(_manifest(root))
    assert json.loads((root / "agent_plugin.json").read_text(encoding="utf-8"))["name"] == "project_plugin"


def test_plugin_dotted_name_becomes_project_plugin(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    manifest = _manifest(root, extra_metadata={"project_name": "my.app"})
    KnowledgeIngester(root_path=root).ingest(manifest)
    assert json.loads((root / "agent_plugin.json").read_text(encoding="utf-8"))["name"] == "project_plugin"


def test_existing_plugin_json_is_never_overwritten(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "agent_plugin.json").write_text('{"name": "keep"}', encoding="utf-8", newline="\n")
    KnowledgeIngester(root_path=root).ingest(_manifest(root))
    assert (root / "agent_plugin.json").read_text(encoding="utf-8") == '{"name": "keep"}'


def test_missing_root_directories_are_created_on_tier1_path_current_behaviour(tmp_path: Path) -> None:
    # Current behaviour (undocumented): the .agent mkdir uses parents=True, so a
    # missing repo root is created instead of raising.
    root = tmp_path / "made" / "on" / "the_fly"
    result = KnowledgeIngester(root_path=root).ingest(_manifest(root))
    assert result.rules_path == root / ".agent" / "rules.md"
    assert result.rules_path.is_file()


def test_existing_agent_directory_is_reused_and_user_files_kept(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / ".agent").mkdir()
    (root / ".agent" / "notes.txt").write_text("kept", encoding="utf-8", newline="\n")
    result = KnowledgeIngester(root_path=root).ingest(_manifest(root))
    assert result.rules_path == root / ".agent" / "rules.md"
    assert (root / ".agent" / "notes.txt").read_text(encoding="utf-8") == "kept"


def test_rules_are_rewritten_on_every_non_memory_only_run(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    KnowledgeIngester(root_path=root).ingest(_manifest(root, detected_rules=["First rule"]))
    KnowledgeIngester(root_path=root).ingest(_manifest(root, detected_rules=["Second rule"]))
    text = (root / ".agent" / "rules.md").read_text(encoding="utf-8")
    assert "- Second rule" in text
    assert "First rule" not in text


# ── memory_only contract ──────────────────────────────────────────────────


def test_memory_only_writes_no_tier1_artifacts_and_uses_store_default_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_dir = tmp_path / "dbdir"
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(db_dir))
    root = _repo(tmp_path)
    (root / "README.md").write_text(README_TEXT, encoding="utf-8", newline="\n")
    manifest = _manifest(root, documentation_files=["README.md"])
    result = KnowledgeIngester(root_path=root, memory_only=True).ingest(manifest)

    assert result.memory_only is True
    assert result.rules_path == Path("<memory-only>")
    assert result.plugin_path == Path("<memory-only>")
    assert result.rules_bytes == 0
    assert result.chunks_indexed == 3
    assert sorted(p.name for p in root.iterdir()) == ["README.md"]
    assert (db_dir / "agent_system.db").is_file()
    prefix = _sha(os.fsencode(os.path.normcase(str(root)))) + ":"
    parents = _query(db_dir / "agent_system.db", "SELECT task_id FROM traces")
    assert parents == [(f"doc_parent:{prefix}README.md",)]


def test_memory_only_with_explicit_db_writes_only_that_db(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "README.md").write_text(README_TEXT, encoding="utf-8", newline="\n")
    db = tmp_path / "side" / "memory.db"
    KnowledgeIngester(root_path=root, db_path=db, memory_only=True).ingest(
        _manifest(root, documentation_files=["README.md"])
    )
    assert db.is_file()
    assert not (root / ".agent").exists()


# ── _read_document fingerprint helper ─────────────────────────────────────


def test_read_document_missing_file_returns_empty_and_none(tmp_path: Path) -> None:
    assert KnowledgeIngester._read_document(tmp_path / "nope.md") == (b"", None)


def test_read_document_fingerprint_is_sha256_and_byte_size(tmp_path: Path) -> None:
    path = tmp_path / "abc.md"
    path.write_bytes(b"abc")
    data, fingerprint = KnowledgeIngester._read_document(path)
    assert data == b"abc"
    assert fingerprint == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad:3"


def test_read_document_hashes_only_first_read_limit_but_sizes_whole_file(tmp_path: Path) -> None:
    # Documented in the module docstring: fingerprint = sha256(first MAX_DOC_READ_BYTES) + ":" + st_size.
    path = tmp_path / "big.md"
    payload = b"a" * (MAX_DOC_READ_BYTES + 1234)
    path.write_bytes(payload)
    data, fingerprint = KnowledgeIngester._read_document(path)
    assert len(data) == MAX_DOC_READ_BYTES
    assert fingerprint == f"{_sha(payload[:MAX_DOC_READ_BYTES])}:{len(payload)}"


# ── _chunk_markdown: pure splitting rules ────────────────────────────────


def _chunks(text: str) -> list[tuple[str, str]]:
    return KnowledgeIngester(".")._chunk_markdown(text)


def test_chunk_empty_text_yields_no_chunks() -> None:
    assert _chunks("") == []


def test_chunk_text_without_headings_uses_overview_heading() -> None:
    assert _chunks("plain text only") == [("Overview", "plain text only")]


def test_chunk_h3_stays_inside_body_of_current_section() -> None:
    assert _chunks("intro\n## A\nbody a\n### sub\nmore\n## B\nbody b") == [
        ("Overview", "intro"),
        ("A", "body a\n### sub\nmore"),
        ("B", "body b"),
    ]


def test_chunk_hash_without_space_is_not_a_heading() -> None:
    assert _chunks("#NoSpace\n##  Spaced  \nx") == [("Overview", "#NoSpace"), ("Spaced", "x")]


def test_chunk_empty_section_is_dropped() -> None:
    assert _chunks("## Empty\n## Full\nbody") == [("Full", "body")]


def test_chunk_crlf_line_endings_are_normalised() -> None:
    assert _chunks("# A\r\nline one\r\n## B\r\nline two\r\n") == [("A", "line one"), ("B", "line two")]


def test_chunk_body_is_stripped_of_surrounding_blank_lines() -> None:
    assert _chunks("## Title\n\n\nbody\n\n") == [("Title", "body")]


def test_chunk_heading_is_stripped_of_trailing_spaces() -> None:
    assert _chunks("## Title   \nbody") == [("Title", "body")]


def test_chunk_sections_do_not_leak_lines_into_each_other() -> None:
    assert _chunks("## One\nfirst\n## Two\nsecond\nthird") == [("One", "first"), ("Two", "second\nthird")]


# ── Tier 2: row-level contract for a fresh ingest ─────────────────────────


def test_fresh_ingest_writes_exact_parent_chunk_and_fingerprint_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _repo(tmp_path)
    (root / "README.md").write_text(README_TEXT, encoding="utf-8", newline="\n")
    manifest = _manifest(root, documentation_files=["README.md"])
    calls = _guard_embed(monkeypatch, max_calls=1)
    result = KnowledgeIngester(root_path=root, memory_only=False).ingest(manifest)
    assert len(calls) == 1
    assert calls == [[f"[README.md > {heading}]\n{body}" for heading, body in README_CHUNKS]]
    db = root / ".agent" / "memory.db"

    assert result.chunks_indexed == 3
    assert result.files_skipped == 0
    assert result.chunks_skipped == 0
    assert result.success is True
    assert result.memory_only is False
    assert result.rules_path == root / ".agent" / "rules.md"
    assert result.plugin_path == root / "agent_plugin.json"

    texts = [f"[README.md > {heading}]\n{body}" for heading, body in README_CHUNKS]
    assert _query(db, "SELECT item_id, content, source_task_id FROM semantic_memories ORDER BY item_id") == [
        ("doc:README.md:0", texts[0], "doc_parent:README.md"),
        ("doc:README.md:1", texts[1], "doc_parent:README.md"),
        ("doc:README.md:2", texts[2], "doc_parent:README.md"),
    ]
    assert _query(db, "SELECT item_id, category, content, score FROM memories ORDER BY item_id") == [
        ("doc:README.md:0", "brownfield_doc", texts[0], 1),
        ("doc:README.md:1", "brownfield_doc", texts[1], 1),
        ("doc:README.md:2", "brownfield_doc", texts[2], 1),
    ]
    assert _query(db, "SELECT item_id, category, content FROM semantic_fts ORDER BY item_id") == [
        ("doc:README.md:0", "brownfield_doc", texts[0]),
        ("doc:README.md:1", "brownfield_doc", texts[1]),
        ("doc:README.md:2", "brownfield_doc", texts[2]),
    ]

    meta = json.loads(_query(db, "SELECT metadata_json FROM semantic_memories WHERE item_id='doc:README.md:1'")[0][0])
    assert meta == {
        "category": "brownfield_doc",
        "source": "README.md",
        "heading": "Deploy",
        "source_task_id": "doc_parent:README.md",
        "checkout": os.path.normcase(str(root)),
    }

    traces = _query(
        db,
        "SELECT task_id, step_index, action, observation, reward, done, metadata_json FROM traces",
    )
    assert traces == [
        ("doc_parent:README.md", 0, "ingest_doc", README_TEXT, 1.0, 1, '{"kind":"brownfield_doc_parent"}'),
    ]

    assert _query(db, "SELECT checkout, rel_doc, fingerprint FROM checkout_documents") == [
        (os.path.normcase(str(root)), "README.md", f"{_sha(README_TEXT.encode('utf-8'))}:{len(README_TEXT.encode('utf-8'))}"),
    ]


def test_index_rows_have_no_vectors_when_embeddings_disabled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_SYSTEM_NO_EMBED", "1")
    root = _repo(tmp_path)
    (root / "README.md").write_text(README_TEXT, encoding="utf-8", newline="\n")
    KnowledgeIngester(root_path=root).ingest(_manifest(root, documentation_files=["README.md"]))
    db = root / ".agent" / "memory.db"
    assert _query(db, "SELECT COUNT(*) FROM memory_vectors") == [(0,)]
    assert _query(db, "SELECT COUNT(*) FROM semantic_memories WHERE embedding IS NULL") == [(3,)]


def test_index_stores_packed_vectors_when_embedder_available(tmp_path: Path) -> None:
    texts = [f"[README.md > {heading}]\n{body}" for heading, body in README_CHUNKS]
    vectors = embedder.embed(texts)
    if vectors is None:
        pytest.skip("fastembed model unavailable in this environment")
    root = _repo(tmp_path)
    (root / "README.md").write_text(README_TEXT, encoding="utf-8", newline="\n")
    KnowledgeIngester(root_path=root).ingest(_manifest(root, documentation_files=["README.md"]))
    db = root / ".agent" / "memory.db"
    rows = _query(db, "SELECT item_id, vec FROM memory_vectors ORDER BY item_id")
    assert [item for item, _ in rows] == ["doc:README.md:0", "doc:README.md:1", "doc:README.md:2"]
    for (_, blob), vector in zip(rows, vectors, strict=True):
        assert blob == embedder.pack(vector)
    stored = _query(db, "SELECT embedding FROM semantic_memories ORDER BY item_id")
    assert [blob for (blob,) in stored] == [blob for _, blob in rows]


def test_parent_observation_is_truncated_to_episodic_parent_budget(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    big = "# Big\n" + "x" * 40_000
    (root / "big.md").write_text(big, encoding="utf-8", newline="\n")
    KnowledgeIngester(root_path=root).ingest(_manifest(root, documentation_files=["big.md"]))
    (observation,) = _query(root / ".agent" / "memory.db", "SELECT observation FROM traces")[0]
    encoded = observation.encode("utf-8")
    assert len(encoded) == 32_768
    assert observation == "# Big\n" + "x" * 32_746 + "\n... [TRUNCATED]"


def test_non_utf8_bytes_are_dropped_from_chunk_text(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "notes.md").write_bytes(b"## Keep\nval\xffue here\n")
    KnowledgeIngester(root_path=root).ingest(_manifest(root, documentation_files=["notes.md"]))
    db = root / ".agent" / "memory.db"
    assert _query(db, "SELECT content FROM semantic_memories") == [("[notes.md > Keep]\nvalue here",)]


def test_empty_document_records_parent_and_empty_fingerprint_without_chunks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _repo(tmp_path)
    (root / "empty.md").write_bytes(b"")
    manifest = _manifest(root, documentation_files=["empty.md"])
    calls = _guard_embed(monkeypatch, max_calls=0)  # current behaviour: embed is not invoked for an empty batch
    first = KnowledgeIngester(root_path=root).ingest(manifest)
    assert calls == []
    db = root / ".agent" / "memory.db"
    assert first.chunks_indexed == 0
    assert first.files_skipped == 0
    assert _query(db, "SELECT COUNT(*) FROM semantic_memories") == [(0,)]
    assert _query(db, "SELECT observation FROM traces") == [("",)]
    assert _query(db, "SELECT fingerprint FROM checkout_documents") == [(f"{_sha(b'')}:0",)]

    second = KnowledgeIngester(root_path=root).ingest(manifest)
    assert second.files_skipped == 1
    assert second.chunks_indexed == 0


def test_documentation_entry_that_is_a_directory_is_counted_as_failed(tmp_path: Path) -> None:
    # S7 (owner-approved): a listed entry that cannot be read as a file is a failed document, not a silent skip.
    root = _repo(tmp_path)
    (root / "guides").mkdir()
    result = KnowledgeIngester(root_path=root).ingest(_manifest(root, documentation_files=["guides"]))
    db = root / ".agent" / "memory.db"
    assert result.chunks_indexed == 0
    assert result.files_skipped == 0
    assert result.documents_failed == 1
    assert _query(db, "SELECT COUNT(*) FROM checkout_documents") == [(0,)]
    assert _query(db, "SELECT COUNT(*) FROM traces") == [(0,)]


def test_listed_but_missing_document_is_not_counted_as_skipped(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    result = KnowledgeIngester(root_path=root).ingest(_manifest(root, documentation_files=["ghost.md"]))
    assert result.chunks_indexed == 0
    assert result.files_skipped == 0
    assert _query(root / ".agent" / "memory.db", "SELECT COUNT(*) FROM checkout_documents") == [(0,)]


def test_non_private_db_namespaces_parent_and_chunk_ids_by_checkout(tmp_path: Path) -> None:
    # Current behaviour: a DB that is not root/.agent/memory.db prefixes ids with
    # sha256(checkout path) + ":" so two checkouts sharing one DB cannot collide.
    root = _repo(tmp_path)
    (root / "README.md").write_text(README_TEXT, encoding="utf-8", newline="\n")
    db = tmp_path / "shared.db"
    KnowledgeIngester(root_path=root, db_path=db).ingest(_manifest(root, documentation_files=["README.md"]))
    prefix = _sha(os.fsencode(os.path.normcase(str(root)))) + ":"
    assert _query(db, "SELECT task_id FROM traces") == [(f"doc_parent:{prefix}README.md",)]
    assert [r[0] for r in _query(db, "SELECT item_id FROM semantic_memories ORDER BY item_id")] == [
        f"doc:{prefix}README.md:0",
        f"doc:{prefix}README.md:1",
        f"doc:{prefix}README.md:2",
    ]
    assert _query(db, "SELECT source_task_id FROM semantic_memories LIMIT 1") == [(f"doc_parent:{prefix}README.md",)]


# ── Tier 2: incremental skip, force, change, deletion ─────────────────────


def test_unchanged_document_is_skipped_on_second_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _repo(tmp_path)
    (root / "README.md").write_text(README_TEXT, encoding="utf-8", newline="\n")
    manifest = _manifest(root, documentation_files=["README.md"])
    KnowledgeIngester(root_path=root).ingest(manifest)
    db = root / ".agent" / "memory.db"
    before = _query(db, "SELECT item_id, content FROM semantic_memories ORDER BY item_id")
    calls = _guard_embed(monkeypatch, max_calls=0)  # no re-embed on unchanged files (module docstring: 0 re-embed)
    second = KnowledgeIngester(root_path=root).ingest(manifest)
    assert calls == []
    assert second.files_skipped == 1
    assert second.chunks_indexed == 0
    assert _query(db, "SELECT item_id, content FROM semantic_memories ORDER BY item_id") == before


def test_force_reindexes_unchanged_document_without_duplicates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _repo(tmp_path)
    (root / "README.md").write_text(README_TEXT, encoding="utf-8", newline="\n")
    manifest = _manifest(root, documentation_files=["README.md"])
    KnowledgeIngester(root_path=root).ingest(manifest)
    calls = _guard_embed(monkeypatch, max_calls=1)
    forced = KnowledgeIngester(root_path=root, force=True).ingest(manifest)
    assert len(calls) == 1
    db = root / ".agent" / "memory.db"
    assert forced.files_skipped == 0
    assert forced.chunks_indexed == 3
    assert _query(db, "SELECT COUNT(*) FROM semantic_memories") == [(3,)]
    assert _query(db, "SELECT COUNT(*) FROM memories") == [(3,)]
    assert _query(db, "SELECT COUNT(*) FROM semantic_fts") == [(3,)]
    assert _query(db, "SELECT COUNT(*) FROM traces") == [(1,)]


def test_changed_document_replaces_old_rows_without_orphans(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _repo(tmp_path)
    doc = root / "README.md"
    doc.write_text(README_TEXT, encoding="utf-8", newline="\n")
    manifest = _manifest(root, documentation_files=["README.md"])
    KnowledgeIngester(root_path=root).ingest(manifest)

    updated = "# Gateway\n\nNew intro.\n\n## Retired\nOld body.\n"
    doc.write_text(updated, encoding="utf-8", newline="\n")
    calls = _guard_embed(monkeypatch, max_calls=1)
    again = KnowledgeIngester(root_path=root).ingest(manifest)
    assert len(calls) == 1
    db = root / ".agent" / "memory.db"

    assert again.files_skipped == 0
    assert again.chunks_indexed == 2
    assert _query(db, "SELECT content FROM semantic_memories ORDER BY item_id") == [
        ("[README.md > Gateway]\nNew intro.",),
        ("[README.md > Retired]\nOld body.",),
    ]
    assert _query(db, "SELECT COUNT(*) FROM memories") == [(2,)]
    assert _query(db, "SELECT COUNT(*) FROM semantic_fts") == [(2,)]
    assert _query(db, "SELECT observation FROM traces") == [(updated,)]
    assert _query(db, "SELECT COUNT(*) FROM checkout_documents") == [(1,)]


def test_fingerprint_change_in_first_read_window_triggers_reindex(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    doc = root / "big.md"
    original = b"# Big\n" + b"a" * (MAX_DOC_READ_BYTES + 10)
    doc.write_bytes(original)
    manifest = _manifest(root, documentation_files=["big.md"])
    KnowledgeIngester(root_path=root).ingest(manifest)

    edited = bytearray(original)
    edited[10] = ord("z")  # inside the hashed window, same byte size
    doc.write_bytes(bytes(edited))
    again = KnowledgeIngester(root_path=root).ingest(manifest)
    assert again.files_skipped == 0
    assert again.chunks_indexed == 1


def test_change_past_hash_window_with_same_size_is_skipped_by_design(tmp_path: Path) -> None:
    # Documented in the module docstring: only the first MAX_DOC_READ_BYTES are hashed.
    root = _repo(tmp_path)
    doc = root / "big.md"
    original = b"# Big\n" + b"a" * (MAX_DOC_READ_BYTES + 10)
    doc.write_bytes(original)
    manifest = _manifest(root, documentation_files=["big.md"])
    KnowledgeIngester(root_path=root).ingest(manifest)

    edited = bytearray(original)
    edited[-1] = ord("z")  # beyond the hashed window, same size
    doc.write_bytes(bytes(edited))
    again = KnowledgeIngester(root_path=root).ingest(manifest)
    assert again.files_skipped == 1
    assert again.chunks_indexed == 0


def test_deleted_document_is_removed_from_every_table(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "README.md").write_text(README_TEXT, encoding="utf-8", newline="\n")
    (root / "GUIDE.md").write_text("## Guide\nDo the steps.\n", encoding="utf-8", newline="\n")
    KnowledgeIngester(root_path=root).ingest(_manifest(root, documentation_files=["README.md", "GUIDE.md"]))
    db = root / ".agent" / "memory.db"
    assert _query(db, "SELECT COUNT(*) FROM semantic_memories WHERE source_task_id='doc_parent:GUIDE.md'") == [(1,)]

    (root / "GUIDE.md").unlink()
    result = KnowledgeIngester(root_path=root).ingest(_manifest(root, documentation_files=["README.md"]))
    assert result.chunks_indexed == 0
    assert result.files_skipped == 1
    assert _query(db, "SELECT rel_doc FROM checkout_documents ORDER BY rel_doc") == [("README.md",)]
    assert _query(db, "SELECT task_id FROM traces ORDER BY task_id") == [("doc_parent:README.md",)]
    assert _query(db, "SELECT COUNT(*) FROM semantic_memories WHERE source_task_id='doc_parent:GUIDE.md'") == [(0,)]
    assert _query(db, "SELECT COUNT(*) FROM memories WHERE content LIKE '[GUIDE.md%'") == [(0,)]
    assert _query(db, "SELECT COUNT(*) FROM semantic_fts WHERE content LIKE '[GUIDE.md%'") == [(0,)]


def test_known_document_outside_selection_is_kept_when_file_still_exists(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "README.md").write_text(README_TEXT, encoding="utf-8", newline="\n")
    (root / "GUIDE.md").write_text("## Guide\nDo the steps.\n", encoding="utf-8", newline="\n")
    KnowledgeIngester(root_path=root).ingest(_manifest(root, documentation_files=["README.md", "GUIDE.md"]))
    db = root / ".agent" / "memory.db"

    result = KnowledgeIngester(root_path=root).ingest(_manifest(root, documentation_files=["README.md"]))
    assert result.files_skipped == 1
    assert _query(db, "SELECT rel_doc FROM checkout_documents ORDER BY rel_doc") == [("GUIDE.md",), ("README.md",)]
    assert _query(db, "SELECT COUNT(*) FROM semantic_memories WHERE source_task_id='doc_parent:GUIDE.md'") == [(1,)]


def test_max_doc_files_caps_indexed_documents_in_manifest_order(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "a.md").write_text("## A\nalpha\n", encoding="utf-8", newline="\n")
    (root / "b.md").write_text("## B\nbeta\n", encoding="utf-8", newline="\n")
    manifest = _manifest(root, documentation_files=["a.md", "b.md"])
    result = KnowledgeIngester(root_path=root, max_doc_files=1).ingest(manifest)
    db = root / ".agent" / "memory.db"
    assert result.chunks_indexed == 1
    assert _query(db, "SELECT rel_doc FROM checkout_documents") == [("a.md",)]


def test_max_doc_files_zero_indexes_no_documents(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "a.md").write_text("## A\nalpha\n", encoding="utf-8", newline="\n")
    result = KnowledgeIngester(root_path=root, max_doc_files=0).ingest(
        _manifest(root, documentation_files=["a.md"])
    )
    assert result.chunks_indexed == 0
    assert _query(root / ".agent" / "memory.db", "SELECT COUNT(*) FROM checkout_documents") == [(0,)]


# ── Tier 2: fake clock for stored timestamps ──────────────────────────────


def test_stored_timestamps_come_from_one_clock_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(time, "time", lambda: 1700000000.5)
    root = _repo(tmp_path)
    (root / "README.md").write_text(README_TEXT, encoding="utf-8", newline="\n")
    KnowledgeIngester(root_path=root).ingest(_manifest(root, documentation_files=["README.md"]))
    db = root / ".agent" / "memory.db"
    assert _query(db, "SELECT timestamp FROM traces") == [(1700000000.5,)]
    assert _query(db, "SELECT updated_at FROM semantic_memories") == [(1700000000.5,)] * 3
    assert _query(db, "SELECT timestamp FROM memories") == [(1700000000.5,)] * 3


# ── Tier 2: traversal, stale-entry pruning and path-type edge cases ───────


def test_stale_entry_after_existing_unselected_doc_is_still_pruned(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    for name in ("README.md", "GUIDE.md", "OLD.md"):
        (root / name).write_text(f"## {name}\nbody of {name}\n", encoding="utf-8", newline="\n")
    KnowledgeIngester(root_path=root).ingest(_manifest(root, documentation_files=["README.md", "GUIDE.md", "OLD.md"]))
    db = root / ".agent" / "memory.db"
    (root / "OLD.md").unlink()

    KnowledgeIngester(root_path=root).ingest(_manifest(root, documentation_files=["README.md"]))
    assert _query(db, "SELECT rel_doc FROM checkout_documents ORDER BY rel_doc") == [("GUIDE.md",), ("README.md",)]
    assert _query(db, "SELECT COUNT(*) FROM traces WHERE task_id='doc_parent:OLD.md'") == [(0,)]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows reports FileNotFoundError, not NotADirectoryError, below a regular file")
def test_stale_entry_with_non_directory_parent_is_kept_and_later_entries_still_pruned(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "dir").mkdir()
    (root / "dir" / "inner.md").write_text("## Inner\nkept body\n", encoding="utf-8", newline="\n")
    (root / "zz.md").write_text("## Zed\ngone body\n", encoding="utf-8", newline="\n")
    KnowledgeIngester(root_path=root).ingest(_manifest(root, documentation_files=["dir/inner.md", "zz.md"]))
    db = root / ".agent" / "memory.db"

    (root / "dir" / "inner.md").unlink()
    (root / "dir").rmdir()
    (root / "dir").write_text("a regular file now\n", encoding="utf-8", newline="\n")
    (root / "zz.md").unlink()

    # path.stat() on "dir/inner.md" raises NotADirectoryError (not FileNotFoundError):
    # the entry is kept, and the loop still reaches zz.md and prunes it.
    result = KnowledgeIngester(root_path=root).ingest(_manifest(root))
    assert result.chunks_indexed == 0
    assert _query(db, "SELECT rel_doc FROM checkout_documents ORDER BY rel_doc") == [("dir/inner.md",)]
    assert _query(db, "SELECT COUNT(*) FROM traces WHERE task_id='doc_parent:dir/inner.md'") == [(1,)]
    assert _query(db, "SELECT COUNT(*) FROM traces WHERE task_id='doc_parent:zz.md'") == [(0,)]


def test_case_folding_platform_reuses_stored_spelling_for_known_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Simulated case-insensitive platform: normcase folds case, so the manifest
    # spelling "readme.md" must map back to the stored "README.md" row and skip it.
    monkeypatch.setattr(os.path, "normcase", lambda p: p.lower())
    root = _repo(tmp_path)
    (root / "README.md").write_text(README_TEXT, encoding="utf-8", newline="\n")
    KnowledgeIngester(root_path=root).ingest(_manifest(root, documentation_files=["README.md"]))
    db = root / ".agent" / "memory.db"

    second = KnowledgeIngester(root_path=root).ingest(_manifest(root, documentation_files=["readme.md"]))
    assert second.files_skipped == 1
    assert second.chunks_indexed == 0
    assert _query(db, "SELECT rel_doc FROM checkout_documents") == [("README.md",)]
    assert _query(db, "SELECT COUNT(*) FROM traces") == [(1,)]


# ── Tier 2: publish ordering (race window reached through an injected edit) ──


def test_document_edited_during_embedding_is_reread_before_publish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The embed call sits between the first file read and the publish transaction.
    # Editing the file there must make the publish loop re-read and index the newest bytes.
    root = _repo(tmp_path)
    doc = root / "README.md"
    doc.write_text(README_TEXT, encoding="utf-8", newline="\n")
    manifest = _manifest(root, documentation_files=["README.md"])
    KnowledgeIngester(root_path=root).ingest(manifest)

    doc.write_text("# Gateway\n\nEdited once.\n", encoding="utf-8", newline="\n")
    newest = "# Gateway\n\nEdited twice.\n"
    real_embed = embedder.embed
    calls: list[list[str]] = []

    def embed_with_edit(texts: list[str], query: bool = False) -> list[list[float]] | None:
        calls.append(texts)
        if len(calls) == 1:
            doc.write_text(newest, encoding="utf-8", newline="\n")
        return real_embed(texts, query)

    monkeypatch.setattr(embedder, "embed", embed_with_edit)
    result = KnowledgeIngester(root_path=root).ingest(manifest)
    db = root / ".agent" / "memory.db"

    assert result.chunks_indexed == 1
    assert result.files_skipped == 0
    assert _query(db, "SELECT content FROM semantic_memories ORDER BY item_id") == [
        ("[README.md > Gateway]\nEdited twice.",)
    ]
    assert _query(db, "SELECT observation FROM traces") == [(newest,)]
    assert _query(db, "SELECT fingerprint FROM checkout_documents") == [
        (f"{_sha(newest.encode('utf-8'))}:{len(newest.encode('utf-8'))}",)
    ]


def test_stored_fingerprint_changed_during_embedding_is_adopted_and_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A concurrent writer replaces the checkout row while embedding runs. The publish
    # loop must adopt the stored value, retry once, and then publish the current bytes.
    root = _repo(tmp_path)
    doc = root / "README.md"
    doc.write_text(README_TEXT, encoding="utf-8", newline="\n")
    manifest = _manifest(root, documentation_files=["README.md"])
    KnowledgeIngester(root_path=root).ingest(manifest)

    edited = "# Gateway\n\nFresh body.\n"
    doc.write_text(edited, encoding="utf-8", newline="\n")
    db = root / ".agent" / "memory.db"
    real_embed = embedder.embed
    calls: list[list[str]] = []

    def embed_with_foreign_write(texts: list[str], query: bool = False) -> list[list[float]] | None:
        calls.append(texts)
        if len(calls) == 1:
            conn = sqlite3.connect(str(db))
            try:
                conn.execute("UPDATE checkout_documents SET fingerprint='foreign' WHERE rel_doc='README.md'")
                conn.commit()
            finally:
                conn.close()
        if len(calls) > 3:
            raise RuntimeError("publish loop did not converge")
        return real_embed(texts, query)

    monkeypatch.setattr(embedder, "embed", embed_with_foreign_write)
    result = KnowledgeIngester(root_path=root).ingest(manifest)

    assert result.chunks_indexed == 1
    assert _query(db, "SELECT content FROM semantic_memories ORDER BY item_id") == [
        ("[README.md > Gateway]\nFresh body.",)
    ]
    assert _query(db, "SELECT fingerprint FROM checkout_documents") == [
        (f"{_sha(edited.encode('utf-8'))}:{len(edited.encode('utf-8'))}",)
    ]


def test_publish_transaction_takes_write_lock_before_reading_checkout_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Spy on the publish step (already inside the write transaction). A second connection
    # must be refused a write lock at that point; a deferred transaction would still allow it.
    root = _repo(tmp_path)
    (root / "README.md").write_text(README_TEXT, encoding="utf-8", newline="\n")
    db = root / ".agent" / "memory.db"
    outcomes: list[str] = []
    original_clear = KnowledgeIngester._clear_document

    def spy_clear(cur: sqlite3.Cursor, parent: str, has_fts: bool) -> None:
        other = sqlite3.connect(str(db), timeout=0)
        try:
            other.execute("BEGIN IMMEDIATE")
            outcomes.append("writable")
            other.execute("ROLLBACK")
        except sqlite3.OperationalError as exc:
            outcomes.append(str(exc))
        finally:
            other.close()
        original_clear(cur, parent, has_fts)

    monkeypatch.setattr(KnowledgeIngester, "_clear_document", staticmethod(spy_clear))
    KnowledgeIngester(root_path=root).ingest(_manifest(root, documentation_files=["README.md"]))
    assert outcomes == ["database is locked"]


def test_document_unreadable_at_publish_time_is_counted_as_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # S7 (owner-approved): a publish-time re-read OSError is counted in documents_failed.
    # The previous index and checkout row stay, so the next run retries the document.
    root = _repo(tmp_path)
    doc = root / "README.md"
    doc.write_text(README_TEXT, encoding="utf-8", newline="\n")
    manifest = _manifest(root, documentation_files=["README.md"])
    KnowledgeIngester(root_path=root).ingest(manifest)
    db = root / ".agent" / "memory.db"
    stored_before = _query(db, "SELECT item_id, content FROM semantic_memories ORDER BY item_id")

    doc.write_text("# Gateway\n\nReplacement.\n", encoding="utf-8", newline="\n")
    real_embed = embedder.embed

    def embed_then_replace_with_directory(texts: list[str], query: bool = False) -> list[list[float]] | None:
        result = real_embed(texts, query)
        doc.unlink()
        doc.mkdir()
        return result

    monkeypatch.setattr(embedder, "embed", embed_then_replace_with_directory)
    result = KnowledgeIngester(root_path=root).ingest(manifest)

    assert (result.chunks_indexed, result.files_skipped, result.documents_failed) == (0, 0, 1)
    assert result.success is True
    assert _query(db, "SELECT item_id, content FROM semantic_memories ORDER BY item_id") == stored_before
    assert _query(db, "SELECT fingerprint FROM checkout_documents") == [
        (f"{_sha(README_TEXT.encode('utf-8'))}:{len(README_TEXT.encode('utf-8'))}",)
    ]


def test_document_changing_on_every_embed_is_bounded_and_counted_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # S8 (owner-approved): a file that changes on every embed must not livelock the publish loop.
    # Three attempts (embed calls), then the document is counted failed and its row is left alone.
    root = _repo(tmp_path)
    doc = root / "README.md"
    doc.write_text(README_TEXT, encoding="utf-8", newline="\n")
    manifest = _manifest(root, documentation_files=["README.md"])
    KnowledgeIngester(root_path=root).ingest(manifest)
    db = root / ".agent" / "memory.db"
    stored_before = _query(db, "SELECT item_id, content FROM semantic_memories ORDER BY item_id")
    fingerprint_before = _query(db, "SELECT fingerprint FROM checkout_documents")

    doc.write_text("# Gateway\n\nRevision 0.\n", encoding="utf-8", newline="\n")
    real_embed = embedder.embed
    calls: list[list[str]] = []

    def embed_then_mutate(texts: list[str], query: bool = False) -> list[list[float]] | None:
        calls.append(texts)
        if len(calls) > 3:
            raise AssertionError(f"embed called {len(calls)} times, at most 3 expected")
        doc.write_text(f"# Gateway\n\nRevision {len(calls)}.\n", encoding="utf-8", newline="\n")
        return real_embed(texts, query)

    monkeypatch.setattr(embedder, "embed", embed_then_mutate)
    result = KnowledgeIngester(root_path=root).ingest(manifest)

    assert len(calls) == 3
    assert (result.chunks_indexed, result.files_skipped, result.documents_failed) == (0, 0, 1)
    assert _query(db, "SELECT item_id, content FROM semantic_memories ORDER BY item_id") == stored_before
    assert _query(db, "SELECT fingerprint FROM checkout_documents") == fingerprint_before


# ── Locale: explicit encoding must not depend on the process default ──────

_NON_ASCII_RULES_TEXT = (
    "# Project Rules: Python\n\n## 1. Environment & Tech Stack\n- **Primary Language:** Python\n"
    "- **Core Stack:** Python\n\n## 2. Standard Commands\n```bash\n# No custom build/test commands detected\n```\n\n"
    "## 3. Core Coding Conventions\n- Use caf\u00e9 au lait\n- Keep \u4e2d\u6587 notes\n"
)


def _ingest_in_process(root: Path, mode: str) -> None:
    if mode == "dangling":
        (root / "AGENTS.md").symlink_to("missing-target.md")
    manifest = ProjectManifest(
        root_path=str(root),
        primary_language="Python",
        tech_stack=["Python"],
        detected_rules=["Use caf\u00e9 au lait", "Keep \u4e2d\u6587 notes"],
    )
    KnowledgeIngester(root_path=root).ingest(manifest)


@pytest.fixture
def c_ctype_locale() -> Iterator[None]:
    """Run the test with LC_CTYPE=C so locale.getencoding() is ASCII; restore the saved locale afterwards."""
    if sys.flags.utf8_mode:
        pytest.skip("-X utf8 / PYTHONUTF8=1 forces UTF-8 regardless of LC_CTYPE; locale default cannot be exercised")
    saved = locale.setlocale(locale.LC_CTYPE)
    locale.setlocale(locale.LC_CTYPE, "C")
    try:
        name = codecs.lookup(locale.getencoding()).name
        if sys.platform == "win32" and name == "utf-8":
            pytest.skip("the ANSI code page is UTF-8, and setlocale cannot change it on Windows")
        # Windows keeps the ANSI code page (cp1252 on CI) whatever LC_CTYPE says: still a non-UTF-8 default
        assert name == "ascii" or sys.platform == "win32", "setlocale C did not make the default ASCII"
        yield
    finally:
        locale.setlocale(locale.LC_CTYPE, saved)


def test_rules_written_exactly_under_c_ctype_locale(tmp_path: Path, c_ctype_locale: None) -> None:
    root = _repo(tmp_path)
    _ingest_in_process(root, "plain")
    assert (root / ".agent" / "rules.md").read_bytes() == _NON_ASCII_RULES_TEXT.encode("utf-8")


def test_agents_fallback_written_exactly_under_c_ctype_locale(tmp_path: Path, c_ctype_locale: None) -> None:
    root = _repo(tmp_path)
    _ingest_in_process(root, "dangling")
    assert (root / "missing-target.md").read_bytes() == _NON_ASCII_RULES_TEXT.encode("utf-8")
