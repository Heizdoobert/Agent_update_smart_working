"""Re-ingest after dedup merged an insight into a `doc:` chunk row (SB-20261224-01)."""

import json
import sys

import pytest

from agent_system.memory import embedder
from agent_system.memory.semantic import SemanticMemory
from agent_system.sdk.ingestion import KnowledgeIngester
from agent_system.sdk.scanner import ProjectManifest
from agent_system.storage.sqlite_store import SQLiteStore

INSIGHT = "zebra quokka retry backoff insight"


def _rows(store, sql, *args):
    with store.transaction() as cur:
        return [tuple(r) for r in cur.execute(sql, args)]


def _merge_insight(store, item_id, task_id):
    """What SemanticMemory's dedup UPDATE did to a chunk row, in raw SQL."""
    ((old_meta, parent),) = _rows(store, "SELECT metadata_json, source_task_id FROM semantic_memories WHERE item_id=?", item_id)
    meta = {"category": "general", "checkout": json.loads(old_meta)["checkout"]}
    if task_id:
        meta["task_id"] = task_id
    blob = embedder.pack([1.0] + [0.0] * 383)
    with store.transaction() as cur:
        # dedup only ever merged into a row that already had an embedding
        cur.execute("UPDATE semantic_memories SET embedding=COALESCE(embedding,?) WHERE item_id=?", (blob, item_id))
        cur.execute(
            "UPDATE semantic_memories SET content=?, source_task_id=?, metadata_json=?, reinforcement_count=2 WHERE item_id=?",
            (INSIGHT, task_id or parent, json.dumps(meta), item_id),
        )
        cur.execute(
            "UPDATE memories SET content=?, category='general', metadata_json=? WHERE item_id=?", (INSIGHT, json.dumps(meta), item_id)
        )
        cur.execute("DELETE FROM semantic_fts WHERE item_id=?", (item_id,))
        cur.execute("INSERT INTO semantic_fts(item_id,category,content) VALUES(?,'general',?)", (item_id, INSIGHT))
        cur.execute("INSERT OR REPLACE INTO memory_vectors(item_id,vec) VALUES(?,?)", (item_id, blob))


@pytest.mark.parametrize("task_id", [None, "task-42"])
def test_reingest_keeps_merged_insight(tmp_path, task_id):
    doc, neighbour = tmp_path / "notes.md", tmp_path / ("notes.md;extra.md" if sys.platform == "win32" else "notes.md:extra.md")  # NTFS has no ":" in names
    doc.write_text("## One\nalpha\n## Two\nbravo\n", encoding="utf-8")
    neighbour.write_text("## N\nneighbour body\n", encoding="utf-8")
    db = tmp_path / ".agent" / "memory.db"
    manifest = ProjectManifest(root_path=str(tmp_path), documentation_files=["notes.md", neighbour.name])

    def ingest():
        return KnowledgeIngester(root_path=tmp_path, db_path=db).ingest(manifest)

    ingest()
    store = SQLiteStore(db_path=db)
    _merge_insight(store, "doc:notes.md:1", task_id)

    def check():
        kept = "ins-doc:notes.md:1"
        for table in ("semantic_memories", "memories", "semantic_fts"):
            assert _rows(store, f"SELECT item_id FROM {table} WHERE content=?", INSIGHT) == [(kept,)]
        assert _rows(store, "SELECT item_id FROM memory_vectors WHERE item_id=?", kept)
        assert _rows(store, "SELECT source_task_id FROM semantic_memories WHERE item_id=?", kept) == [(task_id,)]
        assert kept in [r.item_id for r in SemanticMemory(store=store).search("zebra quokka", top_k=5)]
        assert _rows(store, "SELECT COUNT(*) FROM semantic_memories WHERE item_id LIKE ?", f"doc:{neighbour.name}:%") == [(1,)]

    doc.write_text("## One\nalpha edited\n## Two\nbravo edited\n", encoding="utf-8")
    ingest()
    check()
    ingest()
    check()

    # a second merge into the same chunk id must not collide with the rescued row
    _merge_insight(store, "doc:notes.md:1", task_id)
    doc.unlink()
    ingest()
    doc.write_text("## One\nreborn\n## Two\nreborn too\n", encoding="utf-8")
    ingest()
    assert len(_rows(store, "SELECT item_id FROM semantic_memories WHERE content=?", INSIGHT)) == 2
    assert _rows(store, "SELECT COUNT(*) FROM semantic_memories WHERE source_task_id='doc_parent:notes.md'") == [(2,)]


def test_reingest_drops_v044_chunks(tmp_path):
    a, b = tmp_path / "a.md", tmp_path / "b.md"
    a.write_text("## A\nnew a\n", encoding="utf-8")
    b.write_text("## B\nnew b\n", encoding="utf-8")
    db = tmp_path / ".agent" / "memory.db"
    store = SQLiteStore(db_path=db)
    SemanticMemory(store=store)  # creates semantic_fts
    # v0.3.0-v0.4.4 chunk shape: no semantic_memories row, no `category` in the metadata
    with store.transaction() as cur:
        for rel in (a.name, b.name):
            for idx in range(2):
                item, text = f"doc:{rel}:{idx}", f"stale {rel} {idx}"
                meta = json.dumps({"source": rel, "heading": "Old"})
                cur.execute("INSERT INTO memories VALUES(?,'brownfield_doc',?,1,1,?)", (item, text, meta))
                cur.execute("INSERT INTO semantic_fts(item_id,category,content) VALUES(?,'brownfield_doc',?)", (item, text))
    manifest = ProjectManifest(root_path=str(tmp_path), documentation_files=[a.name, b.name])

    def ingest():
        KnowledgeIngester(root_path=tmp_path, db_path=db).ingest(manifest)

    def ids():
        tables = ("semantic_memories", "memories", "semantic_fts")
        return [sorted(r[0] for r in _rows(store, f"SELECT item_id FROM {t}")) for t in tables]

    ingest()
    assert ids() == [["doc:a.md:0", "doc:b.md:0"]] * 3
    a.write_text("## A\nedited a\n", encoding="utf-8")
    b.unlink()
    ingest()
    assert ids() == [["doc:a.md:0"]] * 3


def test_reingest_keeps_id_of_linked_note(tmp_path):
    doc = tmp_path / "notes.md"
    db = tmp_path / ".agent" / "memory.db"
    manifest = ProjectManifest(root_path=str(tmp_path), documentation_files=[doc.name])
    store = SQLiteStore(db_path=db)
    for round_no in range(4):
        SemanticMemory(store=store).index_document("note-1", INSIGHT, metadata={"source_task_id": "doc_parent:notes.md"})
        doc.write_text(f"## One\nround {round_no}\n", encoding="utf-8")
        KnowledgeIngester(root_path=tmp_path, db_path=db).ingest(manifest)
        for table in ("semantic_memories", "memories", "semantic_fts"):
            assert _rows(store, f"SELECT item_id FROM {table} WHERE content=?", INSIGHT) == [("note-1",)]
        assert _rows(store, "SELECT source_task_id FROM semantic_memories WHERE item_id='note-1'") == [(None,)]


def _ingest_notes(tmp_path, db=None, text="## One\nalpha\n## Two\nbravo\n"):
    (tmp_path / "notes.md").write_text(text, encoding="utf-8")
    db = db or tmp_path / ".agent" / "memory.db"
    manifest = ProjectManifest(root_path=str(tmp_path), documentation_files=["notes.md"])
    KnowledgeIngester(root_path=tmp_path, db_path=db).ingest(manifest)
    return SQLiteStore(db_path=db)


@pytest.mark.parametrize("item_id,source", [("doc:notes.md:1", "wiki"), ("doc:notes.md:\u00b2", "notes.md")])
def test_reingest_keeps_brownfield_category_insight(tmp_path, item_id, source):
    """F2: only an ASCII chunk index whose source is this document is a chunk."""
    store = _ingest_notes(tmp_path)
    meta = json.dumps({"category": "brownfield_doc", "source": source})
    with store.transaction() as cur:
        cur.execute("DELETE FROM semantic_memories WHERE item_id=?", (item_id,))
        cur.execute("INSERT INTO semantic_memories(item_id,content,metadata_json,updated_at) VALUES(?,?,?,1)", (item_id, INSIGHT, meta))
        cur.execute("INSERT OR REPLACE INTO memories VALUES(?,'brownfield_doc',?,1,1,?)", (item_id, INSIGHT, meta))
    _ingest_notes(tmp_path, text="## One\nedited\n## Two\nedited too\n")
    assert len(_rows(store, "SELECT item_id FROM memories WHERE content=?", INSIGHT)) == 1
    assert len(_rows(store, "SELECT item_id FROM semantic_memories WHERE content=?", INSIGHT)) == 1


def test_reingest_drops_stale_vector_of_unembedded_row(tmp_path, monkeypatch):
    """F3: HEAD with AGENT_SYSTEM_NO_EMBED left the old vector beside a NULL embedding."""
    monkeypatch.setenv("AGENT_SYSTEM_NO_EMBED", "1")
    store = _ingest_notes(tmp_path)
    _merge_insight(store, "doc:notes.md:1", None)
    with store.transaction() as cur:
        cur.execute("UPDATE semantic_memories SET embedding=NULL WHERE item_id='doc:notes.md:1'")
    _ingest_notes(tmp_path, text="## One\nedited\n## Two\nedited too\n")
    kept = "ins-doc:notes.md:1"
    assert _rows(store, "SELECT embedding FROM semantic_memories WHERE item_id=?", kept) == [(None,)]
    assert not _rows(store, "SELECT 1 FROM memory_vectors WHERE item_id=?", kept)


@pytest.mark.parametrize("meta", ["null", "[]"])
def test_reingest_survives_non_dict_metadata(tmp_path, meta):
    """F4."""
    store = _ingest_notes(tmp_path)
    _merge_insight(store, "doc:notes.md:1", None)
    with store.transaction() as cur:
        cur.execute("UPDATE semantic_memories SET metadata_json=? WHERE item_id='doc:notes.md:1'", (meta,))
    _ingest_notes(tmp_path, text="## One\nedited\n## Two\nedited too\n")
    assert _rows(store, "SELECT item_id FROM memories WHERE content=?", INSIGHT) == [("ins-doc:notes.md:1",)]
