"""Recovery recipes and parent traces stay inside the checkout that recorded them."""

from __future__ import annotations

from agent_system.core.contracts import TraceRecord
from agent_system.memory.episodic import EpisodicMemory
from agent_system.memory.semantic import SemanticMemory, checkout_of
from agent_system.storage.sqlite_store import SQLiteStore


def _recipe(memory: EpisodicMemory, key: str) -> str | None:
    found = memory.lookup_recipe(key)
    return found["recipe"] if found else None


def _trace(task_id: str, action: str) -> TraceRecord:
    return TraceRecord(task_id=task_id, step_index=0, action=action, observation="ok")


def test_same_key_in_two_checkouts_does_not_overwrite(tmp_path):
    store = SQLiteStore(tmp_path / "m.db")
    one = EpisodicMemory(store, checkout="/one")
    two = EpisodicMemory(store, checkout="/two")
    one.record_recipe("E", "fix one")
    two.record_recipe("E", "fix two")
    one.record_recipe("E", "fix one again")

    assert _recipe(one, "E") == "fix one again"
    assert _recipe(two, "E") == "fix two"
    found = one.lookup_recipe("E")
    assert found is not None and found["issue_key"] == "E" and found["success_count"] == 2


def test_untagged_recipe_is_the_fallback_and_stays_unchanged(tmp_path):
    store = SQLiteStore(tmp_path / "m.db")
    EpisodicMemory(store).record_recipe("E", "legacy fix")
    one = EpisodicMemory(store, checkout="/one")
    assert _recipe(one, "E") == "legacy fix"

    one.record_recipe("E", "fix one")
    assert _recipe(one, "E") == "fix one"
    assert _recipe(EpisodicMemory(store, checkout="/two"), "E") == "legacy fix"
    assert _recipe(EpisodicMemory(store), "E") == "legacy fix"


def test_other_checkouts_need_any_checkout(tmp_path):
    store = SQLiteStore(tmp_path / "m.db")
    EpisodicMemory(store, checkout="/one").record_recipe("E", "fix one")
    assert _recipe(EpisodicMemory(store, checkout="/two"), "E") is None
    assert _recipe(EpisodicMemory(store, checkout="/two", any_checkout=True), "E") == "fix one"


def test_search_expands_only_its_own_recipe_and_trace(tmp_path):
    store = SQLiteStore(tmp_path / "m.db")
    for name in ("one", "two"):
        episodic = EpisodicMemory(store, checkout=f"/{name}")
        episodic.record_recipe("E", f"recipe-{name}")
        episodic.record_trace(_trace("T", f"action-{name}"))
    semantic = SemanticMemory(store)
    semantic.index_document(
        "a", "alpha insight", metadata={"checkout": "/one", "issue_key": "E", "task_id": "T"}
    )

    content = semantic.search("alpha", top_k=1)[0].content  # unscoped, like --all
    assert "recipe-one" in content and "action-one" in content
    assert "recipe-two" not in content and "action-two" not in content


def test_untagged_hit_takes_parents_from_the_searched_checkout(tmp_path):
    store = SQLiteStore(tmp_path / "m.db")
    EpisodicMemory(store).record_recipe("E", "stale fix")
    checkout = checkout_of(tmp_path)
    EpisodicMemory(store, checkout=checkout).record_recipe("E", "new fix")
    semantic = SemanticMemory(store)
    semantic.index_document("a", "alpha insight", metadata={"issue_key": "E"})

    content = semantic.search("alpha", top_k=1, checkout=tmp_path, include_untagged=True)[0].content
    assert "new fix" in content and "stale fix" not in content


def test_traces_fall_back_to_untagged_rows_only(tmp_path):
    store = SQLiteStore(tmp_path / "m.db")
    EpisodicMemory(store).record_trace(_trace("T", "legacy"))
    EpisodicMemory(store, checkout="/two").record_trace(_trace("U", "foreign"))
    one = EpisodicMemory(store, checkout="/one")

    assert [t.action for t in one.get_traces("T")] == ["legacy"]
    assert one.get_traces("U") == []
