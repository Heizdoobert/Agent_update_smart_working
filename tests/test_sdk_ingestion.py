"""Tests for KnowledgeIngester in agent_system.sdk.ingestion (incl. Stage 2 parent-child)."""
import json
import tempfile
from pathlib import Path

from agent_system.memory.episodic import EpisodicMemory
from agent_system.memory.semantic import SemanticMemory
from agent_system.reflection.adapters.config_rules import MarkdownRulesCritic
from agent_system.sdk.ingestion import IngestionResult, KnowledgeIngester
from agent_system.sdk.scanner import ProjectManifest
from agent_system.storage.sqlite_store import SQLiteStore


def test_ingestion_creates_tier1_rules_under_3kb_and_symlink():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmppath = Path(tmpdir)
        manifest = ProjectManifest(
            root_path=str(tmppath),
            primary_language="Python",
            tech_stack=["Python", "FastAPI", "pytest", "Docker"],
            test_framework="pytest",
            build_commands={"test": "pytest tests/ -v", "run": "uvicorn app:main"},
            documentation_files=[],
            detected_rules=[
                "Always write type hints for functions",
                "Keep functions under 50 lines",
                "Never log sensitive credentials",
            ],
            extra_metadata={},
        )
        ingester = KnowledgeIngester(root_path=tmppath)
        result = ingester.ingest(manifest)

        assert isinstance(result, IngestionResult)
        assert result.rules_bytes <= 3072
        assert result.rules_path.is_file()

        # Check rules content
        rules_text = result.rules_path.read_text(encoding="utf-8")
        assert "# Project Rules" in rules_text or "# " in rules_text
        assert "FastAPI" in rules_text
        assert "pytest tests/ -v" in rules_text

        # Validate with MarkdownRulesCritic
        critic = MarkdownRulesCritic()
        critic_report = critic.validate(rules_text)
        assert critic_report.is_passed
        assert critic_report.verdict.score >= 90.0

        # Check symlink or file for AGENTS.md
        agents_md = tmppath / "AGENTS.md"
        assert agents_md.exists()

        # Check agent_plugin.json created
        plugin_json = tmppath / "agent_plugin.json"
        assert plugin_json.is_file()


def test_ingestion_bold_rule_markdown_preserved():
    """A rule that already contains **bold** markers must not lose its leading *."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmppath = Path(tmpdir)
        manifest = ProjectManifest(
            root_path=str(tmppath),
            primary_language="TypeScript",
            tech_stack=["TypeScript"],
            detected_rules=[
                "**Single Durable Object Class**: Extend the DO class.",
                "**Batching & Flushing**: Accumulate increments.",
                "Always use type hints",
            ],
        )
        ingester = KnowledgeIngester(root_path=tmppath)
        result = ingester.ingest(manifest)
        rules_text = result.rules_path.read_text(encoding="utf-8")
        # Bold markers must be preserved (no lone * left)
        assert "**Single Durable Object Class**:" in rules_text
        assert "**Batching & Flushing**:" in rules_text
        # No malformed single-* line
        for line in rules_text.splitlines():
            stripped = line.strip()
            if stripped.startswith("- *") and not stripped.startswith("- **"):
                raise AssertionError(f"Malformed rule line: {stripped!r}")


def test_ingestion_tier2_semantic_memory_chunking():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmppath = Path(tmpdir)
        # Create a sample README with H2 sections
        readme = tmppath / "README.md"
        readme.write_text("""# Project Gateway

Overview of Gateway architecture.

## Deployment Guide
Deploy the container with docker-compose up. Ensure port 8080 is open.

## Troubleshooting
If connection fails with code 502, check Redis cache server status.
""")
        manifest = ProjectManifest(
            root_path=str(tmppath),
            primary_language="Python",
            tech_stack=["Python"],
            documentation_files=["README.md"],
            detected_rules=[],
        )
        db_path = tmppath / ".agent" / "memory.db"
        ingester = KnowledgeIngester(root_path=tmppath, db_path=db_path)
        result = ingester.ingest(manifest)

        assert result.chunks_indexed >= 2

        # Verify semantic memory can search this knowledge
        store = SQLiteStore(db_path=db_path)
        memory = SemanticMemory(store=store)

        search_results = memory.search("502 Redis cache server", top_k=3)
        assert len(search_results) > 0
        assert any("Redis" in r.content or "502" in r.content for r in search_results)


def test_ingestion_huge_rules_list_strictly_truncated():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmppath = Path(tmpdir)
        # Create 100 long rules that would normally exceed 5KB
        huge_rules = [f"Rule #{i}: " + ("x" * 100) for i in range(100)]
        manifest = ProjectManifest(
            root_path=str(tmppath),
            primary_language="Python",
            tech_stack=["Python"] * 50,
            detected_rules=huge_rules,
        )
        ingester = KnowledgeIngester(root_path=tmppath)
        result = ingester.ingest(manifest)

        assert result.rules_bytes <= 3072
        assert len(result.rules_path.read_bytes()) <= 3072


# ── Stage 2: Parent-Child wiring for brownfield documentation ────────────────


def test_ingestion_writes_parent_trace_and_links_chunks():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmppath = Path(tmpdir)
        readme = tmppath / "README.md"
        readme.write_text(
            """# Project Gateway

Overview of Gateway architecture.

## Deployment Guide
Deploy the container with docker-compose up. Ensure port 8080 is open.

## Troubleshooting
If connection fails with code 502, check Redis cache server status.
"""
        )
        manifest = ProjectManifest(
            root_path=str(tmppath),
            primary_language="Python",
            tech_stack=["Python"],
            documentation_files=["README.md"],
            detected_rules=[],
        )
        db_path = tmppath / ".agent" / "memory.db"
        ingester = KnowledgeIngester(root_path=tmppath, db_path=db_path)
        result = ingester.ingest(manifest)
        assert result.chunks_indexed >= 2

        store = SQLiteStore(db_path=db_path)

        # 1. Parent record exists in the episodic traces table under the canonical id
        episodic = EpisodicMemory(store=store)
        parent_traces = episodic.get_traces("doc_parent:README.md")
        assert len(parent_traces) == 1
        assert parent_traces[0].action == "ingest_doc"
        assert parent_traces[0].reward == 1.0
        assert parent_traces[0].done is True
        assert "Redis cache server status" in parent_traces[0].observation

        # 2. Chunks carry the canonical source_task_id in metadata
        memory = SemanticMemory(store=store)
        def _rows(cur):
            return cur.execute(
                "SELECT item_id, metadata_json FROM semantic_memories WHERE item_id LIKE 'doc:README.md:%';"
            ).fetchall()
        rows = store.execute_with_retry(_rows)
        assert rows, "doc chunks must be present in semantic_memories"
        for r in rows:
            meta = json.loads(r["metadata_json"] or "{}")
            assert meta["source_task_id"] == "doc_parent:README.md"
            assert meta["source"] == "README.md"

        # 3. Hybrid search (expand_parents default=True) pulls the full doc from traces
        results = memory.search("502 Redis cache server", top_k=3, expand_parents=True)
        assert results
        top = results[0]
        assert top.source_task_id == "doc_parent:README.md"
        assert "[PARENT TRACE doc_parent:README.md]" in top.content
        # Parent must carry content from the ORIGINAL file, including a section
        # that is not in the matched chunk itself (proof it came from traces).
        assert "docker-compose up" in top.content or "port 8080" in top.content


def test_ingestion_parent_record_idempotent_on_reingest():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmppath = Path(tmpdir)
        (tmppath / "README.md").write_text("# T\n\nIntro.\n\n## Guide\nDo the guide steps.\n")
        manifest = ProjectManifest(
            root_path=str(tmppath),
            primary_language="Python",
            tech_stack=["Python"],
            documentation_files=["README.md"],
            detected_rules=[],
        )
        db_path = tmppath / ".agent" / "memory.db"
        ingester = KnowledgeIngester(root_path=tmppath, db_path=db_path)
        ingester.ingest(manifest)
        ingester.ingest(manifest)  # re-ingest must not duplicate the parent row

        store = SQLiteStore(db_path=db_path)
        episodic = EpisodicMemory(store=store)
        assert len(episodic.get_traces("doc_parent:README.md")) == 1
