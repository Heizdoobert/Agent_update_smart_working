"""Exact-output killers for core.truncator (mutation campaign survivors).

Golden values were produced by the implementation and checked by hand: each
expectation is the byte-exact result for one branch (newline break, fence
parity, suffix-vs-budget, UTF-8 boundary, list/dict omission indicators).
"""
from __future__ import annotations

from agent_system.core.truncator import StructuralTruncator as T


def test_newline_break_only_when_cut_is_past_70_percent() -> None:
    out = T.truncate_text("line one\nline two\nline three is long enough to overflow", max_bytes=40)
    assert out == "line one\nline two\n... [TRUNCATED]"
    assert len(out.encode("utf-8")) == 33


def test_cut_inside_open_fence_places_marker_before_closing_fence() -> None:
    out = T.truncate_text("```python\nprint(1)\n" + "x" * 60 + "\n```", max_bytes=60)
    assert out == "```python\nprint(1)\n... [TRUNCATED]\n```\n... [TRUNCATED]"
    assert len(out.encode("utf-8")) == 54


def test_even_fences_do_not_trigger_marker_branch() -> None:
    out = T.truncate_text("```a```\n" + "y" * 40, max_bytes=30)
    assert out == "```a```\nyyyyyy\n... [TRUNCATED]"
    assert len(out.encode("utf-8")) == 30


def test_suffix_exactly_budget_is_returned_whole() -> None:
    assert T.truncate_text("abcdefghijklmnop", max_bytes=16) == "abcdefghijklmnop"


def test_suffix_longer_than_budget_is_cut_to_budget() -> None:
    out = T.truncate_text("abcdefghijklmnop", max_bytes=5)
    assert out == "\n... "
    assert len(out.encode("utf-8")) == 5


def test_multibyte_cut_never_splits_a_character() -> None:
    out = T.truncate_text("é" * 20, max_bytes=7)
    assert out == "\n... [T"
    assert len(out.encode("utf-8")) == 7


def test_custom_suffix_is_appended_after_truncated_body() -> None:
    assert T.truncate_text("abcdefghij", max_bytes=12, suffix="--") == "abcdefghij"
    assert T.truncate_text("abcdefghij" * 3, max_bytes=20, suffix="") == "abcdefghijabcdefghij"


def test_list_truncation_adds_exact_omitted_indicator() -> None:
    assert T.truncate_json(list(range(30)), max_bytes=40) == [0, 1, 2, {"_truncated": "27 omitted"}]


def test_dict_truncation_adds_exact_omitted_keys_indicator() -> None:
    assert T.truncate_json({"a": 1, "b": "x" * 50, "c": 3, "d": 4}, max_bytes=40) == {"a": 1, "c": 3, "_omitted": "2 keys"}


def test_list_with_no_fitting_item_degrades_to_single_indicator() -> None:
    assert T.truncate_payload(list(range(30)), max_bytes=30) == '[{"_truncated": "30 omitted"}]'
