"""Retrieval byte caps (item 3072, payload 9216) and the sandwich order."""

from __future__ import annotations

import json
from typing import Any

import pytest

from agent_system.core.truncator import _cut_json, sandwich
from agent_system.mcp.tools import CognitiveToolsDispatcher
from agent_system.memory.semantic import MemoryItem, SemanticMemory

ITEM, PAYLOAD = 3072, 9216
TEXTS = {
    "vietnamese": "Truy xuất bộ nhớ: đường dẫn và ngữ cảnh.\n" * 600,
    "fence": "Ví dụ:\n```python\nprint('xin chào')\n```\n" * 400,
    "open-late-fence": "đ" * 300 + "\n```\n" + "mã\n" * 5000 + "```",
}


def _size(obj: Any) -> int:
    return len(json.dumps(obj, ensure_ascii=False).encode("utf-8"))


@pytest.mark.parametrize(
    ("n", "want"),
    [(0, []), (1, [0]), (2, [0, 1]), (3, [0, 2, 1]), (7, [0, 2, 3, 4, 5, 6, 1])],
)
def test_sandwich(n: int, want: list[int]) -> None:
    items = list(range(n))
    assert sandwich(items) == want
    assert items == list(range(n))


def test_cut_before_an_open_fence_adds_no_lone_fence() -> None:
    text = "a" * 80 + "\n```\n" + "b" * 100
    for budget in range(40, 180):
        assert _cut_json(text, budget).count("```") % 2 == 0, budget


@pytest.mark.parametrize("text", TEXTS.values(), ids=TEXTS)
@pytest.mark.parametrize(("n_hits", "n_skills"), [(1, 0), (5, 5)])
def test_context_prepare_caps(tmp_path: Any, monkeypatch: pytest.MonkeyPatch, text: str, n_hits: int, n_skills: int) -> None:
    hits = [MemoryItem(item_id=f"m{i}", content=text, category="c") for i in range(n_hits)]
    skills = [{"name": f"s{i}", "description": "mô tả", "path": "p", "instructions": text} for i in range(n_skills)]
    monkeypatch.setattr(SemanticMemory, "search", lambda *a, **k: hits)
    monkeypatch.setattr(CognitiveToolsDispatcher, "_match_skills", lambda *a, **k: [dict(s) for s in skills])
    monkeypatch.chdir(tmp_path)
    out = CognitiveToolsDispatcher().dispatch("agent_context_prepare", {"goal": "mục tiêu " * 2000})

    assert len(out.encode("utf-8")) <= PAYLOAD
    payload = json.loads(out)
    assert [m["item_id"] for m in payload["memories"]] == sandwich([h.item_id for h in hits])
    assert [s["name"] for s in payload["matched_skills"]] == [s["name"] for s in skills]
    for item in [*payload["memories"], *payload["matched_skills"]]:
        assert _size(item) <= ITEM
        body = item.get("content") or item["instructions"]
        assert body.count("```") % 2 == 0 and "�" not in body and "[TRUNCATED]" in body
