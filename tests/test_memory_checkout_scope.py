"""`memory search` is scoped to the current git checkout; `--all` and non-git dirs search everything."""

import json
import subprocess

import pytest

from agent_system.cli.main import main
from agent_system.mcp.tools import CognitiveToolsDispatcher
from agent_system.memory import embedder
from agent_system.memory.semantic import SemanticMemory, checkout_key, git_toplevel
from agent_system.storage.sqlite_store import SQLiteStore


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path / "db"))
    monkeypatch.setattr(embedder, "embed", lambda texts, query=False: None)  # BM25 only, no model download


# the stored form of a tag; on Windows a raw "/repo/a" is not what search() compares against
REPO_A, REPO_B = checkout_key("/repo/a"), checkout_key("/repo/b")


def _repo(path):
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path


def _index(root, doc_id, content, capsys, *extra):
    assert main(["memory", "index", "--id", doc_id, "--content", content, "--root", str(root), *extra]) == 0
    capsys.readouterr()


def _search(capsys, monkeypatch, cwd, *extra):
    monkeypatch.chdir(cwd)
    assert main(["memory", "search", "--query", "zebra", "--top-k", "10", *extra]) == 0
    out = capsys.readouterr()
    return {r["id"] for r in json.loads(out.out)}, out.err


def test_search_scoped_to_checkout_all_and_outside_git(tmp_path, capsys, monkeypatch):
    repo_a = _repo(tmp_path / "repo_a")
    repo_b = _repo(tmp_path / "repo_b")
    _index(repo_a, "a-doc", "zebra alpha release notes", capsys)
    _index(repo_b, "b-doc", "zebra beta deploy notes", capsys)

    ids, _ = _search(capsys, monkeypatch, repo_a)
    assert ids == {"a-doc"}

    ids, _ = _search(capsys, monkeypatch, repo_b)
    assert ids == {"b-doc"}

    ids, _ = _search(capsys, monkeypatch, repo_a, "--all")
    assert ids == {"a-doc", "b-doc"}

    plain = tmp_path / "plain"  # not a git checkout: no filter, old behaviour
    plain.mkdir()
    ids, _ = _search(capsys, monkeypatch, plain)
    assert ids == {"a-doc", "b-doc"}


def test_index_without_root_uses_cwd(tmp_path, capsys, monkeypatch):
    repo_a = _repo(tmp_path / "repo_a")
    repo_b = _repo(tmp_path / "repo_b")
    monkeypatch.chdir(repo_a)
    assert main(["memory", "index", "--id", "cwd-doc", "--content", "zebra from cwd"]) == 0
    capsys.readouterr()

    ids, _ = _search(capsys, monkeypatch, repo_a)
    assert ids == {"cwd-doc"}
    ids, _ = _search(capsys, monkeypatch, repo_b)
    assert ids == set()


def test_legacy_untagged_items_are_kept_with_a_stderr_note(tmp_path, capsys, monkeypatch):
    from agent_system.memory.semantic import SemanticMemory
    from agent_system.storage.sqlite_store import SQLiteStore

    repo_a = _repo(tmp_path / "repo_a")
    _index(repo_a, "tagged", "zebra tagged note", capsys)
    # Written the way the old CLI did: no checkout metadata.
    SemanticMemory(store=SQLiteStore()).index_document("legacy", "zebra legacy note")

    ids, err = _search(capsys, monkeypatch, repo_a)
    assert ids == {"tagged", "legacy"}  # kept, not silently dropped
    assert "1 memory item(s) have no checkout tag" in err

    repo_b = _repo(tmp_path / "repo_b")
    _index(repo_b, "other", "zebra other note", capsys)
    ids, err = _search(capsys, monkeypatch, repo_b)
    assert ids == {"other", "legacy"}

    ids, err = _search(capsys, monkeypatch, repo_a, "--all")
    assert ids == {"tagged", "legacy", "other"}
    assert "no checkout tag" not in err


def test_mcp_search_scoped_by_default_and_all_disables(tmp_path, monkeypatch):
    repo_a = _repo(tmp_path / "repo_a")
    repo_b = _repo(tmp_path / "repo_b")
    da = CognitiveToolsDispatcher(root_path=repo_a)
    db = CognitiveToolsDispatcher(root_path=repo_b)
    assert da.dispatch("agent_memory_index", {"text": "zebra insight A"}) == "indexed 1"
    assert db.dispatch("agent_memory_index", {"text": "zebra insight B"}) == "indexed 1"

    def contents(d, args):
        return {r["content"] for r in json.loads(d.dispatch("agent_memory_search", {"query": "zebra", **args}))}

    assert contents(da, {}) == {"zebra insight A"}
    assert contents(db, {}) == {"zebra insight B"}
    assert contents(da, {"all": True}) == {"zebra insight A", "zebra insight B"}


# ── Review round 2: dedup, owner guard, MCP/prompt scoping, git errors ─────


def _same_vector_embed(texts, query=False):  # deterministic: every text is a dedup candidate of every other
    return [[1.0, 0.0, 0.0] for _ in texts]


def _rows(store, sql):
    with store.transaction() as cur:
        return [tuple(r) for r in cur.execute(sql).fetchall()]


def test_dedup_never_merges_across_checkouts(tmp_path, monkeypatch):
    monkeypatch.setattr(embedder, "embed", _same_vector_embed)
    store = SQLiteStore(tmp_path / "d.db")
    mem = SemanticMemory(store=store)
    mem.index_document("a-doc", "zebra alpha notes", metadata={"checkout": REPO_A})
    mem.index_document("b-doc", "zebra beta notes", metadata={"checkout": REPO_B})
    assert dict(_rows(store, "SELECT item_id, content FROM semantic_memories")) == {
        "a-doc": "zebra alpha notes",
        "b-doc": "zebra beta notes",
    }
    assert {r.item_id for r in mem.search("zebra", checkout=REPO_A)} == {"a-doc"}
    assert {r.item_id for r in mem.search("zebra", checkout=REPO_B)} == {"b-doc"}


def test_dedup_still_merges_within_one_checkout(tmp_path, monkeypatch):
    monkeypatch.setattr(embedder, "embed", _same_vector_embed)
    store = SQLiteStore(tmp_path / "d.db")
    mem = SemanticMemory(store=store)
    mem.index_document("a-1", "zebra alpha notes", metadata={"checkout": REPO_A})
    mem.index_document("a-2", "zebra alpha notes updated", metadata={"checkout": REPO_A})
    assert _rows(store, "SELECT item_id, reinforcement_count FROM semantic_memories") == [("a-1", 2)]


def test_untagged_and_tagged_rows_do_not_merge(tmp_path, monkeypatch):
    monkeypatch.setattr(embedder, "embed", _same_vector_embed)
    store = SQLiteStore(tmp_path / "d.db")
    mem = SemanticMemory(store=store)
    mem.index_document("legacy", "zebra legacy notes")
    mem.index_document("a-1", "zebra alpha notes", metadata={"checkout": REPO_A})
    assert sorted(r[0] for r in _rows(store, "SELECT item_id FROM semantic_memories")) == ["a-1", "legacy"]
    mem.index_document("legacy-2", "zebra legacy again")  # untagged still dedups with untagged
    assert sorted(_rows(store, "SELECT item_id, reinforcement_count FROM semantic_memories")) == [("a-1", 1), ("legacy", 2)]


def test_same_id_from_another_checkout_is_refused(tmp_path, capsys, monkeypatch):
    repo_a = _repo(tmp_path / "repo_a")
    repo_b = _repo(tmp_path / "repo_b")
    _index(repo_a, "readme", "zebra alpha readme", capsys)
    assert main(["memory", "index", "--id", "readme", "--content", "zebra beta readme", "--root", str(repo_b)]) == 1
    assert "another checkout" in capsys.readouterr().err
    ids, _ = _search(capsys, monkeypatch, repo_a)
    assert ids == {"readme"}
    ids, _ = _search(capsys, monkeypatch, repo_b)
    assert ids == set()


def test_index_from_subdirectory_is_visible_from_repo_root(tmp_path, capsys, monkeypatch):
    repo = _repo(tmp_path / "repo")
    sub = repo / "pkg"
    sub.mkdir()
    _index(sub, "sub-doc", "zebra subdir note", capsys)
    ids, _ = _search(capsys, monkeypatch, repo)
    assert ids == {"sub-doc"}


def test_git_error_warns_but_not_a_repo_is_silent(tmp_path, capsys, monkeypatch):
    import agent_system.memory.semantic as semantic

    plain = tmp_path / "plain"
    plain.mkdir()
    assert git_toplevel(plain) is None
    assert capsys.readouterr().err == ""  # not a git repo: documented, no filter, no noise

    def timeout(*_a, **_k):
        raise subprocess.TimeoutExpired("git", 5)

    monkeypatch.setattr(semantic.subprocess, "run", timeout)
    assert git_toplevel(plain) is None
    assert "warning" in capsys.readouterr().err

    def missing(*_a, **_k):
        raise FileNotFoundError("git")

    monkeypatch.setattr(semantic.subprocess, "run", missing)
    assert git_toplevel(plain) is None
    assert "warning" in capsys.readouterr().err


def test_untagged_note_counts_only_the_searched_category(tmp_path, capsys, monkeypatch):
    from agent_system.memory.semantic import SemanticMemory as SM

    repo_a = _repo(tmp_path / "repo_a")
    _index(repo_a, "tagged", "zebra tagged note", capsys)
    SM(store=SQLiteStore()).index_document("legacy-other", "zebra legacy note", category="other")
    _, err = _search(capsys, monkeypatch, repo_a, "--category", "general")
    assert "no checkout tag" not in err
    _, err = _search(capsys, monkeypatch, repo_a, "--category", "other")
    assert "1 memory item(s) have no checkout tag" in err


def test_format_for_prompt_and_priors_accept_a_checkout(tmp_path):
    from agent_system.reasoning.priors import MemoryPriorEstimator

    mem = SemanticMemory(store=SQLiteStore(tmp_path / "f.db"))
    mem.index_document("a", "zebra alpha act_x", metadata={"checkout": REPO_A})
    mem.index_document("b", "zebra beta act_x", metadata={"checkout": REPO_B})
    block = mem.format_for_prompt(query="zebra", checkout=REPO_A)
    assert "zebra alpha" in block and "zebra beta" not in block
    hit = MemoryPriorEstimator(semantic_memory=mem, checkout=REPO_B)._best_semantic_match("act_x", "")
    assert hit is not None and hit.item_id == "b"


def test_mcp_context_prepare_scoped_by_checkout(tmp_path):
    repo_a = _repo(tmp_path / "repo_a")
    repo_b = _repo(tmp_path / "repo_b")
    da = CognitiveToolsDispatcher(root_path=repo_a)
    db = CognitiveToolsDispatcher(root_path=repo_b)
    da.dispatch("agent_memory_index", {"text": "zebra insight A"})
    db.dispatch("agent_memory_index", {"text": "zebra insight B"})

    def contents(d, args):
        out = json.loads(d.dispatch("agent_context_prepare", {"goal": "zebra", "detail_level": "summary", **args}))
        return {m["content"] for m in out["memories"]}

    assert contents(da, {}) == {"zebra insight A"}
    assert contents(da, {"all": True}) == {"zebra insight A", "zebra insight B"}


def test_mcp_plan_priors_scoped_by_checkout(tmp_path, monkeypatch):
    repo_a = _repo(tmp_path / "repo_a")
    d = CognitiveToolsDispatcher(root_path=repo_a)
    seen = {}

    class Spy:
        def __init__(self, **kw):
            seen.update(kw)

        def estimate(self, *_a, **_k):
            from agent_system.reasoning.priors import PriorEstimationResult

            return PriorEstimationResult()

    monkeypatch.setattr("agent_system.mcp.handlers.reasoning.MemoryPriorEstimator", Spy)
    d._tool_agent_plan(
        {"initial": {"x": 0}, "goal_key": "x", "goal_value": 1, "actions": [{"name": "set", "effects": {"x": 1}}]}
    )
    assert seen.get("checkout") == checkout_key(repo_a)


# ── Round 3: a write never changes another checkout's row; reflector/distiller collisions ──


def test_untagged_write_cannot_take_over_a_tagged_id(tmp_path):
    store = SQLiteStore(tmp_path / "w.db")
    mem = SemanticMemory(store=store)
    mem.index_document("readme", "zebra alpha readme", metadata={"checkout": REPO_A})
    with pytest.raises(ValueError, match="another checkout"):
        mem.index_document("readme", "zebra untagged readme")  # no metadata: must not drop A's tag
    assert _rows(store, "SELECT content, metadata_json FROM memories WHERE item_id = 'readme'")[0][0] == "zebra alpha readme"
    assert json.loads(_rows(store, "SELECT metadata_json FROM memories WHERE item_id = 'readme'")[0][0])["checkout"] == REPO_A
    assert {r.item_id for r in mem.search("zebra", checkout=REPO_B)} == set()  # invisible from B
    assert {r.item_id for r in mem.search("zebra", checkout=REPO_A)} == {"readme"}
    mem.index_document("legacy", "zebra legacy note")
    mem.index_document("legacy", "zebra legacy note v2")  # untagged onto untagged is still a normal overwrite


def test_reflector_insight_collision_is_skipped_not_raised(tmp_path, capsys):
    from agent_system.core.contracts import CriticReport, CriticStatus, CriticVerdict
    from agent_system.reflection.reflector import SelfReflector

    class Capture:
        def __init__(self):
            self.ids = []

        def index_document(self, item_id, content, **_kw):
            self.ids.append(item_id)

    report = CriticReport(verdict=CriticVerdict(status=CriticStatus.PASS, score=90.0, summary="ok"))
    cap = Capture()
    iid = SelfReflector(critic=None, semantic=cap, task_id="t")._record_insight(report, True, "ok")
    assert iid == cap.ids[0]

    mem = SemanticMemory(store=SQLiteStore(tmp_path / "r.db"))
    mem.index_document(iid, "insight written by another repo", metadata={"checkout": REPO_A})
    got = SelfReflector(critic=None, semantic=mem, task_id="t")._record_insight(report, True, "ok")
    assert got is None  # skipped, the caller's flow goes on
    assert "skipped" in capsys.readouterr().err
    assert {r.item_id for r in mem.search("insight", checkout=REPO_A)} == {iid}


def test_distiller_collision_is_skipped_not_raised(tmp_path, capsys):
    from agent_system.distillation.distiller import DistillationEngine, PromptCandidate

    mem = SemanticMemory(store=SQLiteStore(tmp_path / "d.db"))
    mem.index_document("distilled:task-1:p1:0", "other repo example", metadata={"checkout": REPO_A})
    cand = PromptCandidate(prompt_id="p1", system_prompt="s", few_shot_examples=[{"input": "i", "output": "o"}])
    engine = object.__new__(DistillationEngine)
    assert engine.persist_distilled_to_semantic(mem, cand, task_id="task-1") == 0  # untagged caller: skipped
    assert "skipped" in capsys.readouterr().err
    assert {r.item_id for r in mem.search("other", checkout=REPO_A)} == {"distilled:task-1:p1:0"}
    assert engine.persist_distilled_to_semantic(mem, cand, task_id="task-1", checkout=REPO_A) == 1
