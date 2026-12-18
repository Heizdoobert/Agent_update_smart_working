"""Property: _accept rejects any candidate that adds an import absent from the original.

Control: appending comments only (no structural change) is accepted, so the
rejections below are attributable to the import, not to a generic failure.
test_known_gap_* in test_llm_patcher.py are intentionally left untouched.
"""
from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from agent_system.reflection.llm_patcher import _accept

ORIGINAL_IMPORTS = ["os", "sys", "pathlib"]          # already present in the original
NEW_IMPORTS = ["json", "re", "math", "hashlib", "textwrap"]  # never present in the original


def _module(defs: list[int], imports: list[str], extra_comment: str = "") -> str:
    lines = [f"import {name}" for name in imports]
    lines += [f"def f_{i}(x):\n    return x" for i in defs]
    text = "\n".join(lines) + "\n"
    return text + (f"# {extra_comment}\n" if extra_comment else "")


def _new_import_line(kind: str, module: str) -> str:
    if kind == "plain":
        return f"import {module}\n"
    return f"from {module} import loads\n"


DEFS = st.lists(st.integers(min_value=0, max_value=5), min_size=1, max_size=4, unique=True)
ORIG_IMPORTS_ST = st.lists(st.sampled_from(ORIGINAL_IMPORTS), max_size=3, unique=True)


@settings(derandomize=True, deadline=None, max_examples=200)
@given(defs=DEFS, orig_imports=ORIG_IMPORTS_ST, new=st.sampled_from(NEW_IMPORTS),
       kind=st.sampled_from(["plain", "from"]))
def test_candidate_adding_new_import_is_rejected(defs: list[int], orig_imports: list[str], new: str, kind: str) -> None:
    original = _module(defs, orig_imports)
    candidate = _new_import_line(kind, new) + original
    assert _accept(original, candidate) is False


@settings(derandomize=True, deadline=None, max_examples=100)
@given(defs=DEFS, orig_imports=ORIG_IMPORTS_ST, note=st.text(alphabet="abc xyz", max_size=12))
def test_control_comment_only_candidate_is_accepted(defs: list[int], orig_imports: list[str], note: str) -> None:
    original = _module(defs, orig_imports)
    assert _accept(original, original + f"# {note}\n") is True
