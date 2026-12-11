"""Property checks: truncate_payload keeps JSON payloads valid JSON within budget.

Scope: dict/list payloads (JSON by construction). Plain-text payloads are
returned as text by design and are covered by truncate_text tests.
"""
from __future__ import annotations

import json

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from agent_system.core.truncator import StructuralTruncator

TEXT = st.text(alphabet=st.sampled_from(list("abc \n`é🌙\"\\")), max_size=40)
LEAF = st.one_of(st.none(), st.booleans(), st.integers(-5, 5), TEXT)
JSON_VALUE = st.recursive(
    LEAF,
    lambda inner: st.one_of(
        st.lists(inner, max_size=5),
        st.dictionaries(st.text(alphabet="kv_é", min_size=1, max_size=4), inner, max_size=5),
    ),
    max_leaves=25,
)
PAYLOAD = st.one_of(st.lists(JSON_VALUE, max_size=6), st.dictionaries(TEXT, JSON_VALUE, max_size=6))


@settings(derandomize=True, deadline=None, max_examples=400)
@given(payload=PAYLOAD, budget=st.integers(min_value=2, max_value=600))
def test_json_payload_output_is_valid_json_within_budget(payload: object, budget: int) -> None:
    out = StructuralTruncator.truncate_payload(payload, max_bytes=budget)
    assert len(out.encode("utf-8")) <= budget
    json.loads(out)  # must not raise


@settings(derandomize=True, deadline=None, max_examples=200)
@given(payload=PAYLOAD)
def test_json_payload_within_budget_is_returned_unchanged(payload: object) -> None:
    text = json.dumps(payload, ensure_ascii=False)
    budget = len(text.encode("utf-8")) + 5
    assert StructuralTruncator.truncate_payload(payload, max_bytes=budget) == text


@pytest.mark.xfail(strict=True, reason="S1: budget<=1 returns empty string, which is not valid JSON; pending fix")
@pytest.mark.parametrize("budget", [0, 1])
@pytest.mark.parametrize("payload", [{"a": 1}, [1, 2], "\"text\""])
def test_pinned_s1_tiny_budget_returns_valid_json(payload: object, budget: int) -> None:
    json.loads(StructuralTruncator.truncate_payload(payload, max_bytes=budget))
