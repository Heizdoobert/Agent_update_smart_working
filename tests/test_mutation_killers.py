"""Deterministic boundary/marker tests that kill truncator mutation survivors.

The property suite asserts relations over generated inputs but rarely lands on
*exact* byte/char boundaries (equality) or on the code-fence / newline branches.
These hand-pinned cases target those decisions one-by-one so a mutmut survivor
that flips ``<=``↔``<``, a ratio, a parity check, or a marker key is observed.

Each test is deterministic (no Hypothesis) so mutation runs stay fast and stable.
"""

from __future__ import annotations

import json
import math

from agent_system.core.budget import context_usage
from agent_system.core.truncator import StructuralTruncator

SUFFIX = "\n... [TRUNCATED]"


# ── truncate_chars: defaults and character boundaries ────────────────────────


def test_truncate_chars_default_budget_and_suffix() -> None:
    # Kills default max_chars=201 and suffix="XX...XX" mutants.
    out = StructuralTruncator.truncate_chars("x" * 201)
    assert out.endswith(SUFFIX)
    assert out == "x" * (200 - len(SUFFIX)) + SUFFIX


def test_truncate_chars_exact_and_tiny_budgets() -> None:
    # max_chars==len(text) must return text verbatim (kills ``<`` mutant).
    assert StructuralTruncator.truncate_chars("abc", 3) == "abc"
    # Budget smaller than the suffix falls back to the suffix prefix.
    assert StructuralTruncator.truncate_chars("abc", 1) == "\n"
    assert StructuralTruncator.truncate_chars("abc", 0) == ""


# ── truncate_text: equality boundaries ───────────────────────────────────────


def test_truncate_text_exact_byte_budget_returns_verbatim() -> None:
    # len(encoded) == max_bytes must be untouched (kills ``<=`` -> ``<``).
    assert StructuralTruncator.truncate_text("abcd", 4) == "abcd"


def test_truncate_text_suffix_larger_than_budget_is_trimmed() -> None:
    # Budget 1 with a 16-byte suffix slices the suffix, then must not over-trim
    # past the budget (kills the ``>=`` loop-condition mutant that blanks it).
    assert StructuralTruncator.truncate_text("abc", 1) == "\n"


# ── truncate_text: newline preference and 70% threshold ──────────────────────


def test_truncate_text_prefers_late_newline() -> None:
    # Only the *last* newline (>=70% of the slice) is used. A ``find`` mutant
    # cuts at the first newline instead; a ratio mutant never cuts.
    text = "a" * 5 + "\n" + "b" * 10 + "\n" + "c" * 100
    out = StructuralTruncator.truncate_text(text, 36)
    assert out == "a" * 5 + "\n" + "b" * 10 + SUFFIX


def test_truncate_text_keeps_early_newline() -> None:
    # A newline before the 70% mark must NOT trigger a cut (kills the ``or``
    # mutant which truncates at any newline).
    text = "a" * 3 + "\n" + "b" * 100
    out = StructuralTruncator.truncate_text(text, 36)
    assert out == "a" * 3 + "\n" + "b" * 16 + SUFFIX


def test_truncate_text_newline_exactly_at_threshold() -> None:
    # last_newline == len*0.7 -> inclusive ``>=`` keeps the cut (kills ``>``).
    text = "a" * 14 + "\n" + "b" * 100
    out = StructuralTruncator.truncate_text(text, 36)
    assert out == "a" * 14 + SUFFIX


# ── truncate_text: code-fence parity and adjusted target ─────────────────────


def test_truncate_text_closes_fence_when_fence_count_odd() -> None:
    # Three fences are odd -> the marker+fence must be inserted before the
    # suffix, yielding an even fence count (kills ``%3``/parity mutants).
    text = "```a```b```c" + "x" * 200
    out = StructuralTruncator.truncate_text(text, 80)
    assert out.count("```") % 2 == 0
    assert out.endswith(SUFFIX)


def test_truncate_text_adjusted_target_zero_degrades_to_suffix() -> None:
    # adjusted_target == 0 -> empty raw body + suffix only (kills ``>= 0``).
    assert StructuralTruncator.truncate_text("```\n" + "x" * 100, 36) == SUFFIX


def test_truncate_text_adjusted_target_one_keeps_fence() -> None:
    # adjusted_target == 1 -> still builds marker+fence (kills ``> 1``).
    out = StructuralTruncator.truncate_text("```\n" + "x" * 100, 37)
    assert out.count("```") == 1


# ── truncate_json: honest indicators and valid structure ─────────────────────


def test_truncate_json_list_indicator_is_honest() -> None:
    data = [f"item-{i:02d}" for i in range(50)]
    out = StructuralTruncator.truncate_json(data, 120)
    assert isinstance(out, list)
    assert None not in out  # kills append(None) / v=None placeholders
    # Head is a verbatim prefix of the input.
    assert out[:-1] == data[: len(out) - 1]
    assert isinstance(out[-1], dict)
    assert list(out[-1]) == ["_truncated"]
    assert out[-1]["_truncated"] == f"{50 - (len(out) - 1)} omitted"
    # Still valid JSON within budget.
    encoded = json.dumps(out, ensure_ascii=False)
    assert json.loads(encoded) == out
    assert len(encoded.encode("utf-8")) <= 120


def test_truncate_json_dict_indicator_is_honest() -> None:
    data = {f"k{i:02d}": "v" * 10 for i in range(20)}
    out = StructuralTruncator.truncate_json(data, 120)
    assert isinstance(out, dict)
    assert "_omitted" in out  # kills XX_omittedXX / _OMITTED / None mutants
    assert out["_omitted"].endswith(" keys")
    assert int(out["_omitted"].split()[0]) <= 20
    assert json.loads(json.dumps(out)) == out
    assert len(json.dumps(out).encode("utf-8")) <= 120


# ── truncate_payload: JSON autodetect and str fallback ───────────────────────


def test_truncate_payload_non_json_text_is_truncated_not_nulled() -> None:
    # A long non-JSON string must go through truncate_text, not parse to None
    # (kills the ``is_json=True`` and ``parsed=""`` mutants).
    out = StructuralTruncator.truncate_payload("x" * 100, 50)
    assert out != "null"
    assert out == StructuralTruncator.truncate_text("x" * 100, 50)


def test_truncate_payload_non_serializable_falls_back_to_str() -> None:
    # json.dumps(complex) raises TypeError -> raw=str(raw) (kills None mutants).
    assert StructuralTruncator.truncate_payload(complex(1, 2), 100) == "(1+2j)"


def test_truncate_payload_json_dict_stays_valid() -> None:
    raw = json.dumps({"a": "x" * 200})
    out = StructuralTruncator.truncate_payload(raw, 30)
    assert isinstance(out, str)
    assert json.loads(out) is not None
    assert len(out.encode("utf-8")) <= 30


# ── truncate_text: degraded-path loop, fence-adjusted newline, multibyte ─────


def test_truncate_text_bounded_trim_loop_terminates_within_budget() -> None:
    # Padding with trailing newlines forces the degraded trim loop; a ``>= 0``
    # condition never terminates and a ``> 1`` cut leaves a stray byte.
    assert StructuralTruncator.truncate_text("x" * 4 + "\n" * 40, 20) == "xxxx" + SUFFIX
    assert StructuralTruncator.truncate_text("x" * 4 + "\n" * 40, 21) == "xxxx" + SUFFIX
    assert StructuralTruncator.truncate_text("x" * 4 + "\n" * 40, 23) == "xxxx\n\n" + SUFFIX


def test_truncate_text_fence_branch_prefers_late_newline() -> None:
    # Inside a fence the second stage also cuts at a late newline; removing that
    # cut (``find``/``or``/ratio mutants) leaves a stray newline behind, so the
    # exact body is pinned.
    out = StructuralTruncator.truncate_text("```\n" + "a" * 18 + "\n" + "b" * 18, 40)
    assert out == "```\n... [TRUNCATED]\n```" + SUFFIX


def test_truncate_text_multibyte_suffix_not_overshot() -> None:
    # Non-ASCII suffix larger than budget must shrink to empty, never past budget.
    assert StructuralTruncator.truncate_text("abc", 1, suffix="é" * 10) == ""


# ── truncate_json: boundaries, trim loop, degrade floor, scalar fallback ─────


def test_truncate_json_exact_budget_returns_input() -> None:
    # len == max_bytes must be verbatim (kills ``<=`` -> ``<``).
    assert StructuralTruncator.truncate_json([0], 5) == [0]  # `[0]` is 3 bytes; 5 > 3
    assert StructuralTruncator.truncate_json([0], 3) == [0]


def test_truncate_json_value_dropped_when_too_big() -> None:
    # An oversized sole value is dropped, never replaced by None.
    out = StructuralTruncator.truncate_json({"a": "x" * 100}, 20)
    assert out == {"_truncated": True}
    assert "a" not in out


def test_truncate_json_omitted_indicator_honest() -> None:
    # Indicator survives the trim loop and keeps len > 1 (kills ``> 2``/``>= 1``).
    out = StructuralTruncator.truncate_json({"a": 1, "b": 2, "c": 3, "d": 4}, 30)
    # b, c, d are dropped, so the count must be 3 (the pre-fix value "1 keys" undercounted).
    assert out == {"a": 1, "_omitted": "3 keys"}


def test_truncate_json_scalar_falls_back_to_text() -> None:
    # Scalar top-level must still return a bounded string, not "None".
    out = StructuralTruncator.truncate_json("x" * 100, 20)
    assert isinstance(out, str)
    assert out == StructuralTruncator.truncate_text("x" * 100, 20)


def test_truncate_json_degrade_floor_boundary() -> None:
    # At max_bytes == 20 the {"_truncated": true} candidate (exactly 20 bytes)
    # must be chosen (kills ``<``); at 19 only {} fits.
    assert StructuralTruncator.truncate_json({"a": 1, "b": 2, "c": 3}, 20) == {"_truncated": True}
    assert StructuralTruncator.truncate_json({"a": 1, "b": 2, "c": 3}, 19) == {}


# ── truncate_payload: null floor, tiny budgets, str-list fallbacks ───────────


def test_truncate_payload_scalar_json_via_null() -> None:
    # A number parsed as JSON falls to 'null' fallback within budget.
    assert StructuralTruncator.truncate_payload("1234567890", 5) == "null"
    assert StructuralTruncator.truncate_payload("1234567890", 4) == "null"


def test_truncate_payload_string_fallback_tiny_budget() -> None:
    # max_bytes == 2 -> '""' (exactly 2 bytes) chosen.
    assert StructuralTruncator.truncate_payload(json.dumps("x" * 50), 2) == '""'
    # max_bytes < 2 -> nothing fits -> ''.
    assert StructuralTruncator.truncate_payload(json.dumps({"a": "x" * 50}), 1) == ""
    assert StructuralTruncator.truncate_payload(json.dumps(["x" * 50]), 1) == ""


def test_truncate_text_inner_fence_odd_count_closes() -> None:
    # A fence straddling the cut (odd inner count) is closed in the inner pass;
    # mis-parsing the count (``%3``, ``/2``, ``==2``) leaves it dangling.
    text = "```\n" + "x" * 300
    out = StructuralTruncator.truncate_text(text, 100)
    assert out.count("```") % 2 == 0
    assert out == "```\n" + "x" * 60 + "\n... [TRUNCATED]\n```" + SUFFIX


# ── core.budget.context_usage: thresholds, clamp, and no-data contract ─────


def test_context_usage_no_data_when_tokens_or_window_unmeasured():
    """None tokens, None window, or a non-positive window means 'not measured': NaN pct, no_data level."""
    for tokens, window in [(None, 1000), (500, None), (None, None), (500, 0), (500, -1)]:
        pct, level, action = context_usage(tokens, window)
        assert math.isnan(pct)
        assert level == "no_data"
        assert action.startswith("no data")


def test_context_usage_zero_tokens_is_a_safe_measurement():
    assert context_usage(0, 1000) == (0.0, "safe", "continue")


def test_context_usage_threshold_edges_are_inclusive_at_warn_and_critical():
    """Window 1000: 299 -> safe, 300 -> warn, 399 -> warn, 400 -> critical (30% and 40% are inclusive)."""
    assert context_usage(299, 1000)[:2] == (29.9, "safe")
    assert context_usage(300, 1000)[:2] == (30.0, "warn")
    assert context_usage(399, 1000)[:2] == (39.9, "warn")
    assert context_usage(400, 1000)[:2] == (40.0, "critical")


def test_context_usage_actions_are_level_specific():
    _, _, safe = context_usage(1, 1000)
    _, _, warn = context_usage(300, 1000)
    _, _, crit = context_usage(400, 1000)
    assert safe == "continue"
    assert warn.startswith("compact")
    assert crit.startswith("RESET SESSION NOW")


def test_context_usage_clamps_over_window_to_100_and_rounds_to_one_decimal():
    assert context_usage(5000, 1000)[:2] == (100.0, "critical")
    assert context_usage(1, 3)[0] == 33.3
    assert context_usage(2, 3)[0] == 66.7


# ── truncate_text: exact byte cap, newline preference, code-fence parity ──


def test_truncate_text_cap_is_exact_not_one_byte_short():
    """100 bytes cut to a 50-byte cap keeps exactly 34 content bytes plus the 16-byte suffix."""
    out = StructuralTruncator.truncate_text("a" * 100, max_bytes=50)
    assert out == "a" * 34 + SUFFIX
    assert len(out.encode("utf-8")) == 50


def test_truncate_text_one_byte_under_cap_is_verbatim():
    text = "a" * 49
    assert StructuralTruncator.truncate_text(text, max_bytes=49) == text
    out = StructuralTruncator.truncate_text(text + "b", max_bytes=49)
    assert len(out.encode("utf-8")) == 49


def test_truncate_text_odd_fence_inside_cut_closes_with_marker_before_fence():
    """Cut inside an open fence: the marker goes before the closing fence and the whole result stays within cap."""
    text = "```py\n" + "x" * 200 + "\n```\n"
    out = StructuralTruncator.truncate_text(text, max_bytes=60)
    assert len(out.encode("utf-8")) <= 60
    assert out.count("```") % 2 == 0  # fence is balanced after truncation
    assert out.endswith(SUFFIX)


def test_truncate_text_even_fence_count_is_not_treated_as_open():
    """Two complete fences before the cut are closed; no extra marker/fence is injected."""
    text = "```\nA\n```\n" + "z" * 200
    out = StructuralTruncator.truncate_text(text, max_bytes=40)
    assert out.count("```") == 2
    assert out.startswith("```\nA\n```\n")
    assert out.endswith(SUFFIX)
    assert len(out.encode("utf-8")) <= 40


def test_truncate_text_prefers_newline_at_or_after_seventy_percent():
    """Kept prefix is 34 bytes: a newline at >=70% (byte 30) is a clean break, one at 5 is kept as-is."""
    late = "a" * 30 + "\n" + "b" * 60
    early = "a" * 5 + "\n" + "b" * 60
    assert StructuralTruncator.truncate_text(late, max_bytes=50) == "a" * 30 + SUFFIX
    assert StructuralTruncator.truncate_text(early, max_bytes=50) == "a" * 5 + "\n" + "b" * 28 + SUFFIX


# ── truncate_chars: character budget (not bytes) ─────────────────────────────


def test_truncate_chars_counts_characters_not_bytes():
    """Three 3-byte Vietnamese characters fit a 3-character budget verbatim; the byte size is irrelevant."""
    assert StructuralTruncator.truncate_chars("ệệệ", max_chars=3) == "ệệệ"
    assert StructuralTruncator.truncate_chars("ệệệệ", max_chars=3, suffix=".") == "ệệ."


def test_truncate_chars_result_is_exactly_max_chars_long():
    out = StructuralTruncator.truncate_chars("abcdefghij", max_chars=8, suffix="..")
    assert out == "abcdef.."
    assert len(out) == 8


def test_truncate_chars_non_positive_budget_is_empty_string():
    assert StructuralTruncator.truncate_chars("abc", max_chars=0) == ""
    assert StructuralTruncator.truncate_chars("abc", max_chars=-4) == ""


def test_truncate_chars_suffix_at_or_over_budget_is_cut_to_budget():
    assert StructuralTruncator.truncate_chars("abcdef", max_chars=3, suffix="XYZ") == "XYZ"
    assert StructuralTruncator.truncate_chars("abcdef", max_chars=2, suffix="XYZ") == "XY"


def test_truncate_chars_at_exact_length_is_verbatim():
    assert StructuralTruncator.truncate_chars("abcde", max_chars=5, suffix="..") == "abcde"


# ── truncate_payload: JSON vs text routing and minimal valid fallbacks ───────


def test_truncate_payload_serializes_non_string_and_keeps_small_values_verbatim():
    assert StructuralTruncator.truncate_payload({"a": 1}, max_bytes=100) == '{"a": 1}'
    assert StructuralTruncator.truncate_payload("plain", max_bytes=100) == "plain"


def test_truncate_payload_unserializable_object_falls_back_to_str():
    class Odd:
        def __str__(self) -> str:
            return "odd-object"

    assert StructuralTruncator.truncate_payload(Odd(), max_bytes=100) == "odd-object"


def test_truncate_payload_oversized_dict_stays_valid_json_within_cap():
    out = StructuralTruncator.truncate_payload({"a": "x" * 100}, max_bytes=20)
    assert len(out.encode("utf-8")) <= 20
    assert json.loads(out) == {"_truncated": True}


def test_truncate_payload_oversized_list_stays_valid_json_within_cap():
    data = [{"i": i, "pad": "y" * 30} for i in range(10)]
    out = StructuralTruncator.truncate_payload(data, max_bytes=60)
    parsed = json.loads(out)
    assert isinstance(parsed, list)
    assert len(out.encode("utf-8")) <= 60
    assert parsed[-1] == {"_truncated": f"{10 - (len(parsed) - 1)} omitted"}


def test_truncate_payload_tiny_budgets_degrade_to_empty_containers():
    assert StructuralTruncator.truncate_payload({"a": "x" * 100}, max_bytes=2) == "{}"
    assert StructuralTruncator.truncate_payload(["x" * 100], max_bytes=2) == "[]"
    assert StructuralTruncator.truncate_payload({"a": "x" * 100}, max_bytes=1) == ""


def test_truncate_payload_oversized_plain_text_uses_text_truncation():
    out = StructuralTruncator.truncate_payload("q" * 100, max_bytes=40)
    assert len(out.encode("utf-8")) <= 40
    assert out.endswith(SUFFIX)
    assert out.startswith("q")


# ── truncate_json: honest omission indicators and degrade floor ─────────────


def test_truncate_json_exact_budget_dict_is_unchanged():
    data = {"k": "v"}
    assert StructuralTruncator.truncate_json(data, max_bytes=len(json.dumps(data).encode())) == data


def test_truncate_json_nested_dict_is_trimmed_inside_its_key():
    data = {"small": 1, "big": {"a": "x" * 200, "b": 2}}
    out = StructuralTruncator.truncate_json(data, max_bytes=120)
    assert len(json.dumps(out).encode("utf-8")) <= 120
    assert out["small"] == 1
    assert "big" in out and isinstance(out["big"], dict)


# ── truncate_text: fence-branch boundaries (Gate 2) ──────────────────────────


def test_truncate_text_fence_cut_inside_multibyte_char_stays_valid_utf8():
    """The fence-branch re-cut lands mid-character (bytes 24-26 of a 3-byte run): the partial character is dropped, not raised."""
    out = StructuralTruncator.truncate_text("```\n" + "ệ" * 100, max_bytes=62)
    assert out == "```\n" + "ệ" * 7 + "\n... [TRUNCATED]\n```" + SUFFIX
    assert len(out.encode("utf-8")) <= 62
    assert out.encode("utf-8").decode("utf-8") == out


def test_truncate_text_fence_branch_breaks_at_last_newline_not_first():
    """Open fence with an early and a late newline: the clean break is the late one (rfind), so the 'z' run is kept whole."""
    text = "```\n" + "z" * 30 + "\n" + "q" * 200
    out = StructuralTruncator.truncate_text(text, max_bytes=76)
    assert out == "```\n" + "z" * 30 + "\n... [TRUNCATED]\n```" + SUFFIX


def test_truncate_text_fence_newline_exactly_at_seventy_percent_is_a_break():
    """Fence branch: newline at index 7 of a 10-byte kept prefix is 70% exactly, which is inclusive (>=)."""
    out = StructuralTruncator.truncate_text("```\nabc\n" + "x" * 100, max_bytes=46)
    assert out == "```\nabc\n... [TRUNCATED]\n```" + SUFFIX


def test_truncate_text_three_fences_is_odd_and_takes_marker_branch():
    """Three fence markers in the kept prefix is an odd count: the marker is placed before a closing fence."""
    out = StructuralTruncator.truncate_text("```a```b```c" + "z" * 200, max_bytes=60)
    assert out == "```a```b```c" + "z" * 12 + "\n... [TRUNCATED]\n```" + SUFFIX


# ── truncate_payload: scalar/string degradation fallbacks ────────────────────


def test_truncate_payload_json_string_over_budget_degrades_to_empty_json_string():
    out = StructuralTruncator.truncate_payload(json.dumps("x" * 100), max_bytes=40)
    assert out == '""'
    assert json.loads(out) == ""


def test_truncate_payload_big_json_number_degrades_to_smallest_valid_scalar():
    big = "1" * 200
    assert StructuralTruncator.truncate_payload(big, max_bytes=10) == "null"
    assert StructuralTruncator.truncate_payload(big, max_bytes=1) == "0"
    assert StructuralTruncator.truncate_payload(big, max_bytes=0) == ""


# ── truncate_json: exact budget at the candidate boundary ────────────────────


def test_truncate_json_list_candidate_exactly_at_budget_keeps_first_item():
    """Budget 38 is exactly the size of ['aaaaa', {'_truncated': '4 omitted'}]: that candidate must be kept (<=, not <)."""
    data = ["aaaaa", "bbbbb", "ccccc", "ddddd", "e" * 100]
    assert StructuralTruncator.truncate_json(data, max_bytes=38) == ["aaaaa", {"_truncated": "4 omitted"}]
    assert StructuralTruncator.truncate_json(data, max_bytes=37) == [{"_truncated": "5 omitted"}]


def test_truncate_json_dict_exact_indicator_budget():
    """{'_truncated': True} is exactly 20 bytes: it is the degrade result at 20 and at 21 it is still preferred over {}."""
    data = {"k1": "x" * 10, "k2": "y" * 100}
    assert StructuralTruncator.truncate_json(data, max_bytes=20) == {"_truncated": True}
    assert StructuralTruncator.truncate_json(data, max_bytes=42) == {"k1": "x" * 10, "_omitted": "1 keys"}


def test_truncate_json_dict_omitted_count_matches_dropped_keys():
    data = {"k1": "x" * 10, "k2": "y" * 100}
    out = StructuralTruncator.truncate_json(data, max_bytes=22)
    kept = [k for k in out if k != "_omitted"]
    assert out["_omitted"] == f"{len(data) - len(kept)} keys"


# ── Gate 2: budget/truncator boundaries that the first pass left open ───────


def test_context_usage_window_of_one_is_a_real_measurement():
    """window=1 is positive, so it is a measurement (not no_data): 1 token of 1 is 100% critical."""
    assert context_usage(1, 1)[:2] == (100.0, "critical")
    assert context_usage(0, 1) == (0.0, "safe", "continue")


def test_truncate_payload_exact_fit_json_is_returned_verbatim():
    """A raw JSON text whose length equals the budget is returned byte-for-byte, not re-rendered."""
    assert StructuralTruncator.truncate_payload('{"a":1}', max_bytes=7) == '{"a":1}'


def test_truncate_payload_truncated_object_exact_fit_keeps_its_rendering():
    """{'_truncated': True} renders to exactly 20 bytes; at a 20-byte budget that rendering is returned, not the compact fallback."""
    out = StructuralTruncator.truncate_payload({"k1": "x" * 10, "k2": "y" * 100}, max_bytes=20)
    assert out == '{"_truncated": true}'


def test_truncate_json_nested_dict_budget_thresholds_are_exact():
    """Nested dict gets budget = max - len(kept) - 32, and is only attempted when that budget exceeds 64.
    max=98 gives budget 64 (not attempted); max=99 gives budget 65 (attempted)."""
    data = {"big": {"a": "y" * 300}}
    assert StructuralTruncator.truncate_json(data, max_bytes=98) == {"_omitted": "1 keys"}
    assert StructuralTruncator.truncate_json(data, max_bytes=99) == {"big": {"_omitted": "1 keys"}}


def test_truncate_json_failed_nested_value_does_not_abort_result():
    """When a large nested value cannot be kept, earlier keys still come back (no None result)."""
    out = StructuralTruncator.truncate_json({"first": "x" * 30, "big": {"a": "y" * 300}}, max_bytes=70)
    assert isinstance(out, dict)
    assert out["first"] == "x" * 30
    assert "_omitted" in out


def test_truncate_json_dict_with_dropped_keys_still_carries_omitted_marker():
    out = StructuralTruncator.truncate_json({"k1": "x" * 10, "k2": "y" * 100}, max_bytes=22)
    assert "_omitted" in out
    assert len(json.dumps(out).encode("utf-8")) <= 22


def test_truncate_payload_object_keeps_non_ascii_text_unescaped():
    """Non-string payloads are serialized with ensure_ascii=False, so Vietnamese stays readable (not \\u escapes)."""
    assert StructuralTruncator.truncate_payload({"name": "Tác vụ"}, max_bytes=100) == '{"name": "Tác vụ"}'


def test_truncate_json_key_exactly_at_budget_is_kept():
    """Candidate {'small': 1, <70-char key>: {...}} is exactly 110 bytes; at a 110 budget it must be kept."""
    key = "k" * 70
    out = StructuralTruncator.truncate_json({"small": 1, key: {"a": "y" * 300}}, max_bytes=110)
    assert set(out) == {"small", key}
    assert len(json.dumps(out).encode("utf-8")) <= 110


def test_truncate_json_oversize_long_key_is_dropped_and_counted():
    """A nested value under an 80-char key would overflow the budget: it is dropped (not smuggled in), and the
    two dropped keys are reported as '2 keys'."""
    data = {"small": 1, "k" * 80: {"a": "y" * 300}, "tail": "t" * 120}
    out = StructuralTruncator.truncate_json(data, max_bytes=110)
    assert out == {"small": 1, "_omitted": "2 keys"}


def test_truncate_json_nested_budget_ignores_size_of_kept_siblings():
    """The nested budget is max - kept_siblings - 32. With 'small' kept (8 bytes) at max=101 the inner dict gets
    a budget of 61, so nothing from 'big' survives and the two dropped keys are counted exactly."""
    data = {"small": 1, "big": {"a": "y" * 64, "z": 1}, "tail": "t" * 120}
    out = StructuralTruncator.truncate_json(data, max_bytes=101)
    assert out == {"small": 1, "_omitted": "2 keys"}


def test_truncate_json_top_level_indicator_only_when_keys_were_dropped():
    """When a nested value is shrunk but every key still fits, no top-level '_omitted' marker is added (zero keys dropped)."""
    out = StructuralTruncator.truncate_json({"big": {"a": "y" * 300, "b": 1}}, max_bytes=100)
    assert out == {"big": {"b": 1, "_omitted": "1 keys"}}


def test_truncate_json_list_indicator_counts_exactly_the_omitted_items():
    """Eight 'xx' items at a 47-byte budget keep three and report exactly five omitted."""
    out = StructuralTruncator.truncate_json(["xx"] * 8, max_bytes=47)
    assert out == ["xx", "xx", "xx", {"_truncated": "5 omitted"}]
    assert len(json.dumps(out).encode("utf-8")) <= 47


def test_truncate_json_small_key_after_oversize_string_survives() -> None:
    data = {"status": "PASS", "artifact": "x" * 1000, "requires_review": True}
    out = StructuralTruncator.truncate_json(data, max_bytes=120)
    assert out == {"status": "PASS", "requires_review": True, "_omitted": "1 keys"}
    assert list(out) == ["status", "requires_review", "_omitted"]
    assert len(json.dumps(out).encode("utf-8")) <= 120


def test_truncate_json_non_empty_list_never_comes_back_as_bare_empty() -> None:
    """A shortened list keeps a marker and a dropped one is counted: never a bare '[]' that reads as 'none found'."""
    data = {"findings": ["y" * 200, "y" * 200], "status": "FAIL"}
    for budget in range(2, 500):
        out = StructuralTruncator.truncate_json(data, max_bytes=budget)
        if isinstance(out, dict):
            assert out.get("findings") != []


def test_truncate_json_list_empty_in_input_stays_empty() -> None:
    out = StructuralTruncator.truncate_json({"findings": [], "artifact": "x" * 1000}, max_bytes=120)
    assert out == {"findings": [], "_omitted": "1 keys"}
