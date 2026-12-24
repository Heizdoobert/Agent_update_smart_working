"""Exact-output killers for core.truncator (mutation round 3).

Each test pins the byte-exact result of one killable survivor. Golden values
were produced by the implementation and checked by hand against the branch
arithmetic (budget minus marker/suffix bytes, 70% newline threshold, omitted
counts). Survivors proven equivalent are triaged in
docs/reports/truncator_triage_r3.md instead of being asserted here.
"""

from __future__ import annotations

from typing import Any

from agent_system.core.truncator import StructuralTruncator as T

# ── truncate_text: fence-adjusted path ────────────────────────────────────


def test_fence_marker_path_cuts_multibyte_char_without_raising() -> None:
    # Budget 21 leaves 1 byte for the fenced body: the first byte of "中" (3 bytes)
    # must be dropped silently (errors="ignore"), not raise or fall back to a
    # different error handler.
    out = T.truncate_text("中```truea:\n[null: 中", max_bytes=21, suffix="")
    assert out == "\n... [TRUNCATED]\n```"
    assert len(out.encode("utf-8")) == 20


def test_fence_path_newline_break_at_exactly_70_percent_is_taken() -> None:
    # Adjusted cut is "```\naaa\nbb" (10 chars); last newline at index 7 == 0.7 * 10.
    # The ">=" threshold must trim back to "```\naaa" (a ">" test would keep "bb").
    out = T.truncate_text("```\naaa\nbb" + "c" * 50, max_bytes=46)
    assert out == "```\naaa\n... [TRUNCATED]\n```\n... [TRUNCATED]"
    assert len(out.encode("utf-8")) == 43


# ── truncate_payload ──────────────────────────────────────────────────────


def test_json_text_exactly_at_budget_is_returned_verbatim() -> None:
    # Non-canonical spacing: json.dumps re-serialization would be 8 bytes and
    # overflow the 7-byte budget, so a re-serialized result would be "{}".
    assert T.truncate_payload('{"a":1}', max_bytes=7) == '{"a":1}'


def test_scalar_fallback_literal_is_zero_for_one_byte_budget() -> None:
    # Scalar -1 serializes to "-1" (2 bytes > 1). Fallback order is null, 0, {}:
    # only "0" fits, and the exact output must be "0".
    assert T.truncate_payload(-1, max_bytes=1) == "0"


# ── truncate_json: list branch ────────────────────────────────────────────


def test_list_candidate_exactly_at_budget_is_kept() -> None:
    nested: list[Any] = [
        "aaaaaaaa",
        [None, 3.5, [None, True]],
        {},
        [],
        [],
        [{"_omitted4": 0, "é5": 3.5}],
    ]
    assert T.truncate_json(nested, max_bytes=80) == [
        "aaaaaaaa",
        [None, 3.5, [None, True]],
        {},
        [],
        [],
        {"_truncated": "1 omitted"},
    ]


# ── truncate_json: dict branch ────────────────────────────────────────────


def test_dict_candidate_exactly_at_budget_is_kept() -> None:
    data: dict[str, Any] = {"é0": {"é0": 0, "é1": {}, "a2": 3.5}, "a2": []}
    assert T.truncate_json(data, max_bytes=41) == {"a2": [], "_omitted": "1 keys"}  # the small key fits; only "é0" is omitted


def test_nested_sub_truncation_budget_excludes_prior_keys() -> None:
    data: dict[str, Any] = {
        "cccc1": 0,
        "a2": {"a1": [123456789, 0, 0], "cccc2": {"a0": True, "k" * 26 + "1": 0}},
    }
    assert T.truncate_json(data, max_bytes=101) == {"cccc1": 0, "_omitted": "1 keys"}


def test_nested_list_sub_truncation_uses_full_budget() -> None:
    data: dict[str, Any] = {"a4": [{"bb1": "", "_truncated2": ""}, [123456789, "", "ünï", "ünï", 123456789, "aaaaa", "s"]]}
    assert T.truncate_json(data, max_bytes=99) == {
        "a4": [{"bb1": "", "_truncated2": ""}, {"_truncated": "1 omitted"}]
    }


def test_nested_budget_exactly_64_is_not_recursed() -> None:
    data: dict[str, Any] = {"bb0": [["a" * 35, "aaa", 3.5, "a" * 24, "ünï"]]}
    assert T.truncate_json(data, max_bytes=98) == {"_omitted": "1 keys"}


def test_sub_result_is_stored_not_none() -> None:
    data: dict[str, Any] = {"k" * 7 + "4": [[0, 3.5, "", 0, 3.5, "", 0], ["ünï", 0, True, None, 123456789, None, True, True, 0]]}
    assert T.truncate_json(data, max_bytes=99) == {
        "k" * 7 + "4": [[0, 3.5, "", 0, 3.5, "", 0], {"_truncated": "1 omitted"}]
    }


def test_long_key_nested_sub_must_fit_whole_candidate() -> None:
    # Key of 40 bytes pushes the candidate beyond the 32-byte overhead reserve;
    # the nested list must then be dropped entirely, not stored.
    data: dict[str, Any] = {"a": 1, "k" * 40: list(range(16))}
    assert T.truncate_json(data, max_bytes=105) == {"a": 1, "_omitted": "1 keys"}


def test_dict_omitted_indicator_absent_when_nothing_omitted() -> None:
    data: dict[str, Any] = {"a0": {"a3": {"é2": 0}, "é5": {"_omitted0": 0, "_truncated1": 0, "é2": 0, "bb3": "", "bb4": None}}}
    assert T.truncate_json(data, max_bytes=99) == {"a0": {"a3": {"é2": 0}, "_omitted": "1 keys"}}


def test_dict_candidate_size_boundary_uses_exact_omitted_count() -> None:
    data: dict[str, Any] = {"k" * 30 + "0": [0, 0, 0, 0, 0, 0, 0, 20, 21, 22, 23, 0, 0, 0, 27, 28, 29, 30, 31]}
    out = T.truncate_json(data, max_bytes=99)
    assert out == {"k" * 30 + "0": [0, 0, 0, 0, 0, 0, 0, 20, 21, 22, {"_truncated": "9 omitted"}]}


def test_dict_keeps_only_omitted_indicator_when_last_key_overflows() -> None:
    assert T.truncate_json({"a0": {}, "_truncated4": True}, max_bytes=22) == {"_omitted": "2 keys"}  # both keys dropped
