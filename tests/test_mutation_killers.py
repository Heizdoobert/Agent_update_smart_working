"""Deterministic boundary/marker tests that kill truncator mutation survivors.

The property suite asserts relations over generated inputs but rarely lands on
*exact* byte/char boundaries (equality) or on the code-fence / newline branches.
These hand-pinned cases target those decisions one-by-one so a mutmut survivor
that flips ``<=``↔``<``, a ratio, a parity check, or a marker key is observed.

Each test is deterministic (no Hypothesis) so mutation runs stay fast and stable.
"""

from __future__ import annotations

import json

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
    assert out == {"a": 1, "_omitted": "1 keys"}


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
