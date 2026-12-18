from __future__ import annotations

from pathlib import Path

import pytest

from agent_system.cli.main import main
from agent_system.memory import embedder
from agent_system.memory.semantic import SemanticMemory
from agent_system.metrics import get_default_telemetry
from agent_system.sdk.ingestion import KnowledgeIngester
from agent_system.sdk.scanner import CodebaseScanner
from agent_system.storage.sqlite_store import SQLiteStore


def test_e2e_ingest_to_search_flow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Setup fake repo
    repo_root = tmp_path / "fake_repo"
    repo_root.mkdir()
    
    doc1 = repo_root / "README.md"
    doc1.write_text("# Project Alpha\n\nThis is the main entry.\n\n## Installation\nRun pip install.")
    
    docs_dir = repo_root / "docs"
    docs_dir.mkdir()
    doc2 = docs_dir / "guide.md"
    doc2.write_text("# User Guide\n\nDetailed instructions.\n\n## Usage\nUse the CLI tool.")
    
    junk_dir = docs_dir / "node_modules"
    junk_dir.mkdir()
    junk_file = junk_dir / "junk.md"
    junk_file.write_text("# Junk\n\nThis should not be indexed.")
    
    db_dir = tmp_path / "db_dir"
    db_dir.mkdir()
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(db_dir))
    monkeypatch.setenv("AGENT_SYSTEM_NO_EMBED", "1")

    # Bound embed calls so a non-converging publish loop fails fast instead of hanging.
    # First run: one embed per documentation file with chunks (README.md, docs/guide.md).
    real_embed = embedder.embed
    embed_calls: list[list[str]] = []
    embed_limit = {"max": 2}

    def bounded_embed(texts: list[str], query: bool = False) -> list[list[float]] | None:
        embed_calls.append(texts)
        if len(embed_calls) > embed_limit["max"]:
            raise AssertionError(f"embed called {len(embed_calls)} times, at most {embed_limit['max']} expected")
        return real_embed(texts, query)

    monkeypatch.setattr(embedder, "embed", bounded_embed)

    # 2. Run 'init --auto --memory-only' (1st time)
    rc1 = main(["init", "--auto", "--memory-only", "--root", str(repo_root)])
    assert rc1 == 0
    assert len(embed_calls) == 2
    
    assert not (repo_root / ".agent").exists()
    assert not (repo_root / "AGENTS.md").exists()
    assert not (repo_root / "agent_plugin.json").exists()
    
    db_path = db_dir / "agent_system.db"
    store = SQLiteStore(db_path=db_path)
    
    count = store.execute_with_retry(lambda cur: cur.execute("SELECT COUNT(*) FROM semantic_memories").fetchone()[0])
    assert count > 0
    
    docs_count = store.execute_with_retry(lambda cur: cur.execute("SELECT COUNT(*) FROM checkout_documents").fetchone()[0])
    assert docs_count > 0
    
    junk_indexed = store.execute_with_retry(
        lambda cur: cur.execute(
            "SELECT COUNT(*) FROM checkout_documents WHERE rel_doc LIKE '%junk.md%'",
        ).fetchone()[0]
    )
    assert junk_indexed == 0

    # 3. Run 'init --auto --memory-only' (2nd time)
    scanner = CodebaseScanner(root_path=repo_root)
    manifest = scanner.scan()
    ingester = KnowledgeIngester(root_path=repo_root, db_path=db_path, memory_only=True)
    
    embed_calls.clear()
    embed_limit["max"] = 0  # unchanged documents must not be re-embedded
    res2 = ingester.ingest(manifest)
    assert embed_calls == []
    monkeypatch.setattr(embedder, "embed", real_embed)  # search below embeds its query
    assert res2.chunks_indexed == 0
    assert res2.files_skipped > 0

    # 4. Perform SemanticMemory.search(...)
    memory = SemanticMemory(store=store)
    hits = memory.search("Installation", top_k=5)
    
    assert len(hits) >= 1
    item = hits[0]
    
    assert "[PARENT TRACE" in item.content
    assert "source" in item.metadata
    assert "heading" in item.metadata
    
    telemetry = get_default_telemetry()
    snapshot = telemetry.snapshot()
    assert snapshot["parent_expansion_bytes_total"] > 0
