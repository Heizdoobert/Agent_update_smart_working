"""Exact-output killers for llm_patcher._accept (mutation campaign survivors).

Each rejection reason is asserted with its exact stderr note, so message and
branch mutants are killed; acceptance cases prove the forbidden-name, dunder
and rooted-mutation rules compare against the original (pre-existing items are
not new capability).
"""
from __future__ import annotations

import pytest

from agent_system.reflection.llm_patcher import _accept


def _note_of(capsys: pytest.CaptureFixture[str]) -> str:
    return capsys.readouterr().err


def test_unparseable_original_is_rejected_with_note(capsys: pytest.CaptureFixture[str]) -> None:
    assert _accept("def (:\n", "x = 1\n") is False
    assert _note_of(capsys) == (
        "[llm-patcher] original does not parse; LLM output cannot be validated, keeping original\n"
    )


def test_unparseable_candidate_is_rejected_with_note(capsys: pytest.CaptureFixture[str]) -> None:
    assert _accept("x = 1\n", "def (:\n") is False
    assert _note_of(capsys) == "[llm-patcher] candidate does not parse; keeping original\n"


def test_non_dotted_callee_is_rejected_with_note(capsys: pytest.CaptureFixture[str]) -> None:
    assert _accept("x = 1\n", "(lambda: 1)()\n") is False
    assert _note_of(capsys) == "[llm-patcher] candidate calls a non-dotted callee; keeping original\n"


def test_added_call_is_rejected_with_count_note(capsys: pytest.CaptureFixture[str]) -> None:
    assert _accept("x = 1\n", "x = 1\nprint(x)\n") is False
    assert _note_of(capsys) == "[llm-patcher] candidate adds, changes, or duplicates 1 call(s); keeping original\n"


def test_added_import_is_rejected_with_sorted_note(capsys: pytest.CaptureFixture[str]) -> None:
    assert _accept("x = 1\n", "import json\nimport re\nx = 1\n") is False
    assert _note_of(capsys) == "[llm-patcher] candidate adds imports ['json', 're']; keeping original\n"


def test_introduced_forbidden_name_is_rejected_with_note(capsys: pytest.CaptureFixture[str]) -> None:
    assert _accept("x = 1\n", "y = open\nx = 1\n") is False
    assert _note_of(capsys) == "[llm-patcher] candidate introduces ['open']; keeping original\n"


def test_introduced_dunder_attribute_is_rejected_with_note(capsys: pytest.CaptureFixture[str]) -> None:
    assert _accept("x = 1\n", "y = x.__class__\n") is False
    assert _note_of(capsys) == "[llm-patcher] candidate introduces dunder attributes ['__class__']; keeping original\n"


def test_rebinding_attribute_of_imported_name_is_rejected(capsys: pytest.CaptureFixture[str]) -> None:
    original = "import os\nx = 1\n"
    candidate = "import os\nos.environ = {}\nx = 1\n"
    assert _accept(original, candidate) is False
    assert _note_of(capsys) == "[llm-patcher] candidate rebinds attributes of an imported name; keeping original\n"


def test_dropped_top_level_definition_is_rejected_with_note(capsys: pytest.CaptureFixture[str]) -> None:
    assert _accept("def f():\n    return 1\n", "x = 1\n") is False
    assert _note_of(capsys) == "[llm-patcher] candidate drops top-level definitions ['f']; keeping original\n"


def test_drastically_shorter_candidate_is_rejected_with_note(capsys: pytest.CaptureFixture[str]) -> None:
    original = "def f():\n    return 1\n# " + "a" * 100 + "\n"
    candidate = "def f():\n    return 1\n"
    assert len(candidate) < 0.5 * len(original)
    assert _accept(original, candidate) is False
    assert _note_of(capsys) == "[llm-patcher] candidate is drastically shorter than the original; keeping original\n"


def test_same_structure_change_is_accepted_silently(capsys: pytest.CaptureFixture[str]) -> None:
    assert _accept("def f():\n    return 1\n", "def f():\n    return 2\n") is True
    assert _note_of(capsys) == ""


def test_forbidden_name_already_in_original_is_not_new(capsys: pytest.CaptureFixture[str]) -> None:
    original = "def f():\n    return open\n"
    assert _accept(original, original + "# note\n") is True
    assert _note_of(capsys) == ""


def test_dunder_already_in_original_is_not_new(capsys: pytest.CaptureFixture[str]) -> None:
    original = "def f(x):\n    return x.__class__\n"
    assert _accept(original, original + "# note\n") is True
    assert _note_of(capsys) == ""


@pytest.mark.parametrize("candidate", ["x['a'] = 1\n", "x.attr = 2\n"])
def test_mutation_rooted_in_non_import_name_is_accepted(candidate: str, capsys: pytest.CaptureFixture[str]) -> None:
    original = "x = {}\n"
    assert _accept(original, candidate) is True
    assert _note_of(capsys) == ""
