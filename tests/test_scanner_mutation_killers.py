"""Exact-output killer tests for agent_system.sdk.scanner.

Each test pins an exact observable value (manifest field, list, dict, or
byte/char boundary) so a mutant that changes a literal, a path string, a
comparison operator, or an append target is caught deterministically.
Survivor groups targeted: _detect_python (88), _detect_node (67), scan (31),
_extract_rules_from_file (27), _detect_go (24), _detect_generic_build (18),
_iter_markdown_files (17), _detect_rust (15), _safe_read_text (4),
__init__ (2), _scan_documentation (1).
"""
from __future__ import annotations

import json
from pathlib import Path

from agent_system.sdk.scanner import (
    MAX_DOC_FILES,
    MAX_DOC_READ_BYTES,
    CodebaseScanner,
    ProjectManifest,
)


def _write(path: Path, text: str, encoding: str = "utf-8") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding=encoding)
    return path


# --------------------------------------------------------------------------
# __init__: default root_path and the max(0, int(...)) floor
# --------------------------------------------------------------------------
def test_init_default_root_is_dot_and_negative_cap_floors_to_zero(tmp_path):
    # Kills __init____mutmut_1 (root_path default "XX.XX") and _9 (max(1,...)).
    assert CodebaseScanner().root_path == Path(".").resolve()
    scanner = CodebaseScanner(root_path=tmp_path, max_doc_files=-5)
    assert scanner.max_doc_files == 0
    # int() coercion is pinned too: a float-ish string floors via int().
    assert CodebaseScanner(root_path=tmp_path, max_doc_files="7").max_doc_files == 7


def test_max_doc_files_constant_is_500():
    assert MAX_DOC_FILES == 500
    assert MAX_DOC_READ_BYTES == 50_000


# --------------------------------------------------------------------------
# ProjectManifest.to_dict: exact key set and value copies
# --------------------------------------------------------------------------
def test_manifest_to_dict_exact():
    m = ProjectManifest(
        root_path="/r",
        primary_language="Python",
        tech_stack=["a"],
        test_framework="pytest",
        build_commands={"test": "pytest"},
        documentation_files=["README.md"],
        detected_rules=["rule one"],
        extra_metadata={"k": 1},
    )
    assert m.to_dict() == {
        "root_path": "/r",
        "primary_language": "Python",
        "tech_stack": ["a"],
        "test_framework": "pytest",
        "build_commands": {"test": "pytest"},
        "documentation_files": ["README.md"],
        "detected_rules": ["rule one"],
        "extra_metadata": {"k": 1},
    }
    # to_dict copies the containers (mutation of output must not leak back).
    d = m.to_dict()
    d["tech_stack"].append("b")
    assert m.tech_stack == ["a"]


# --------------------------------------------------------------------------
# scan: empty / non-dir roots and manifest_files wiring
# --------------------------------------------------------------------------
def test_scan_missing_root_returns_empty_manifest(tmp_path):
    # Kills scan__mutmut_1 (root_path=str(None)) and _? manifest_files=None.
    missing = tmp_path / "does-not-exist"
    manifest = CodebaseScanner(root_path=missing).scan()
    assert manifest.root_path == str(missing.resolve())
    assert manifest.extra_metadata["manifest_files"] == []
    assert isinstance(manifest.extra_metadata["manifest_files"], list)
    assert manifest.tech_stack == []
    assert manifest.primary_language == "Unknown"


def test_scan_root_that_is_a_file_returns_empty(tmp_path):
    # Kills scan__mutmut_3: `or` -> `and` would treat a file path as scannable.
    afile = _write(tmp_path / "afile", "x")
    manifest = CodebaseScanner(root_path=afile).scan()
    assert manifest.extra_metadata["manifest_files"] == []
    assert manifest.tech_stack == []
    assert manifest.primary_language == "Unknown"


def test_scan_empty_dir_has_empty_manifest_files_list(tmp_path):
    manifest = CodebaseScanner(root_path=tmp_path).scan()
    assert manifest.extra_metadata == {"manifest_files": []}


# --------------------------------------------------------------------------
# _safe_read_text: byte cap and utf-8 ignore decoding
# --------------------------------------------------------------------------
def test_safe_read_text_respects_max_bytes(tmp_path):
    # Kills _safe_read_text__mutmut_? (f.read(None) reads everything).
    p = _write(tmp_path / "big.txt", "abcdefghij")
    scanner = CodebaseScanner(root_path=tmp_path)
    assert scanner._safe_read_text(p, max_bytes=4) == "abcd"
    assert scanner._safe_read_text(p) == "abcdefghij"


def test_safe_read_text_ignores_invalid_utf8_and_missing_file(tmp_path):
    p = tmp_path / "bin"
    p.write_bytes(b"ab\xffcd")
    scanner = CodebaseScanner(root_path=tmp_path)
    assert scanner._safe_read_text(p) == "abcd"
    assert scanner._safe_read_text(tmp_path / "nope") == ""


# --------------------------------------------------------------------------
# _detect_python: manifest_files order, name, pytest, deps, requirements
# --------------------------------------------------------------------------
def test_python_pyproject_full_exact(tmp_path):
    _write(
        tmp_path / "pyproject.toml",
        '[project]\nname = "my_app"\ndependencies = ["FastAPI", "numpy"]\n'
        '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
    )
    _write(tmp_path / "setup.py", "from setuptools import setup\n")
    _write(tmp_path / "requirements.txt", "# comment\n")
    m = CodebaseScanner(root_path=tmp_path).scan()
    # exact manifest_files order/strings (kills XX / case / None appends)
    assert m.extra_metadata["manifest_files"] == [
        "pyproject.toml",
        "setup.py",
        "requirements.txt",
    ]
    assert m.extra_metadata["project_name"] == "my_app"
    assert m.test_framework == "pytest"
    assert m.build_commands == {"test": "pytest"}
    assert m.primary_language == "Python"
    # content.lower() matches FastAPI -> canonical lowercase "fastapi"
    assert m.tech_stack == ["Python", "fastapi", "numpy"]


def test_python_requirements_lines_exact_casing_and_split(tmp_path):
    _write(
        tmp_path / "requirements.txt",
        "Django==4.2\nfastapi>=0.100\nnumpy == 1.0\n# skipme==1\nflask\nrandompkg==1\n",
    )
    m = CodebaseScanner(root_path=tmp_path).scan()
    # requirements adds the ORIGINAL-cased token; ">= and == stripped"; comment
    # and unknown packages skipped.
    assert m.tech_stack == ["Django", "Python", "fastapi", "flask", "numpy"]
    assert m.extra_metadata["manifest_files"] == ["requirements.txt"]
    assert m.primary_language == "Python"


def test_python_setup_only_with_tests_dir_sets_pytest(tmp_path):
    _write(tmp_path / "setup.py", "setup()\n")
    (tmp_path / "tests").mkdir()
    m = CodebaseScanner(root_path=tmp_path).scan()
    assert m.test_framework == "pytest"
    assert m.build_commands == {"test": "pytest"}
    assert m.tech_stack == ["Python"]


def test_python_setup_only_without_tests_dir_has_no_framework(tmp_path):
    _write(tmp_path / "setup.py", "setup()\n")
    m = CodebaseScanner(root_path=tmp_path).scan()
    assert m.test_framework is None
    assert m.build_commands == {}
    assert m.primary_language == "Python"


def test_python_does_not_override_existing_project_name(tmp_path):
    _write(tmp_path / "pyproject.toml", 'name = "py_name"\n')
    m = ProjectManifest(root_path=str(tmp_path), extra_metadata={"project_name": "keep"})
    scanner = CodebaseScanner(root_path=tmp_path)
    scanner._detect_python(m, set(), [])
    assert m.extra_metadata["project_name"] == "keep"


# --------------------------------------------------------------------------
# _detect_node: tsconfig, package.json scripts/deps, invalid json
# --------------------------------------------------------------------------
def test_node_tsconfig_only(tmp_path):
    _write(tmp_path / "tsconfig.json", "{}")
    m = CodebaseScanner(root_path=tmp_path).scan()
    assert m.extra_metadata["manifest_files"] == ["tsconfig.json"]
    assert m.tech_stack == ["TypeScript"]
    assert m.primary_language == "TypeScript"
    assert m.test_framework is None


def test_node_package_json_jest_full_exact(tmp_path):
    pkg = {
        "name": "webapp",
        "scripts": {"test": "jest --ci", "build": "tsc -b", "dev": "vite"},
        "dependencies": {"react": "18", "next": "14"},
        "devDependencies": {"typescript": "5", "jest": "29"},
    }
    _write(tmp_path / "package.json", json.dumps(pkg))
    m = CodebaseScanner(root_path=tmp_path).scan()
    assert m.extra_metadata["manifest_files"] == ["package.json"]
    assert m.extra_metadata["project_name"] == "webapp"
    assert m.build_commands == {
        "test": "jest --ci",
        "build": "tsc -b",
        "dev": "vite",
    }
    assert m.test_framework == "jest"
    assert m.primary_language == "TypeScript"
    assert m.tech_stack == ["TypeScript", "jest", "next", "react"]


def test_node_vitest_and_npm_fallbacks(tmp_path):
    _write(
        tmp_path / "package.json",
        json.dumps({"scripts": {"test": "vitest run"}}),
    )
    m = CodebaseScanner(root_path=tmp_path).scan()
    assert m.test_framework == "vitest"
    assert m.primary_language == "JavaScript"

    _write(
        tmp_path / "package.json",
        json.dumps({"scripts": {"test": "node run.js"}}),
    )
    m2 = CodebaseScanner(root_path=tmp_path).scan()
    assert m2.test_framework == "npm test"
    assert m2.build_commands == {"test": "node run.js"}


def test_node_tsconfig_makes_typescript_even_without_deps(tmp_path):
    _write(tmp_path / "tsconfig.json", "{}")
    _write(tmp_path / "package.json", json.dumps({"scripts": {"test": "jest"}}))
    m = CodebaseScanner(root_path=tmp_path).scan()
    assert m.extra_metadata["manifest_files"] == ["tsconfig.json", "package.json"]
    assert m.primary_language == "TypeScript"
    assert m.tech_stack == ["TypeScript"]


def test_node_invalid_json_falls_back_to_javascript(tmp_path):
    _write(tmp_path / "package.json", "{ not valid json ")
    m = CodebaseScanner(root_path=tmp_path).scan()
    assert m.tech_stack == ["JavaScript"]
    assert m.primary_language == "JavaScript"
    assert m.test_framework is None
    assert m.build_commands == {}


def test_node_package_without_scripts_or_name(tmp_path):
    _write(tmp_path / "package.json", json.dumps({"version": "1.0"}))
    m = CodebaseScanner(root_path=tmp_path).scan()
    assert m.build_commands == {}
    assert "project_name" not in m.extra_metadata
    assert m.primary_language == "JavaScript"


# --------------------------------------------------------------------------
# Extra killers: node/python dep-list entries, project_name guard, ordering
# --------------------------------------------------------------------------
def test_node_vue_express_tailwind_detected(tmp_path):
    _write(
        tmp_path / "package.json",
        json.dumps({"dependencies": {"vue": "3", "express": "4", "tailwind": "3"}}),
    )
    m = CodebaseScanner(root_path=tmp_path).scan()
    assert m.tech_stack == ["JavaScript", "express", "tailwind", "vue"]


def test_node_vitest_dev_dep_and_js_stack(tmp_path):
    _write(
        tmp_path / "package.json",
        json.dumps({"devDependencies": {"vitest": "1"}}),
    )
    m = CodebaseScanner(root_path=tmp_path).scan()
    assert m.tech_stack == ["JavaScript", "vitest"]


def test_node_project_name_not_overwritten(tmp_path):
    _write(tmp_path / "package.json", json.dumps({"name": "second_name"}))
    m = ProjectManifest(root_path=str(tmp_path), extra_metadata={"project_name": "first_name"})
    CodebaseScanner(root_path=tmp_path)._detect_node(m, set(), [])
    assert m.extra_metadata["project_name"] == "first_name"


def test_python_pandas_pydantic_django_flask_torch_detected(tmp_path):
    _write(
        tmp_path / "pyproject.toml",
        '[project]\ndependencies = ["django", "flask", "pandas", "torch", "pydantic"]\n',
    )
    m = CodebaseScanner(root_path=tmp_path).scan()
    assert m.tech_stack == ["Python", "django", "flask", "pandas", "pydantic", "torch"]


def test_requirements_pandas_and_pytest_detected(tmp_path):
    _write(tmp_path / "requirements.txt", "pandas>=2\npytest==8\n")
    m = CodebaseScanner(root_path=tmp_path).scan()
    assert m.tech_stack == ["Python", "pandas", "pytest"]


def test_detect_python_sets_primary_language_directly(tmp_path):
    # Kills the `== "Unknown"` -> `!=` / wrong-literal mutants which the
    # scan() finalisation loop would otherwise mask.
    _write(tmp_path / "setup.py", "setup()\n")
    m = ProjectManifest(root_path=str(tmp_path))
    stack: set[str] = set()
    CodebaseScanner(root_path=tmp_path)._detect_python(m, stack, [])
    assert m.primary_language == "Python"
    assert stack == {"Python"}


def test_scan_finalize_picks_python_from_stack(monkeypatch, tmp_path):
    # Kills the "XXPythonXX"/"python"/"PYTHON" entries in the finalize loop.
    scanner = CodebaseScanner(root_path=tmp_path)
    monkeypatch.setattr(scanner, "_detect_python", lambda m, s, f: s.add("Python"))
    assert scanner.scan().primary_language == "Python"


def test_scan_finalize_picks_typescript_from_stack(monkeypatch, tmp_path):
    # Kills the "TypeScript" element mutants (wrong-case literals) in finalize.
    scanner = CodebaseScanner(root_path=tmp_path)
    monkeypatch.setattr(scanner, "_detect_node", lambda m, s, f: s.add("TypeScript"))
    assert scanner.scan().primary_language == "TypeScript"


def test_scan_finalize_picks_rust_from_stack(monkeypatch, tmp_path):
    # Kills the "XXRustXX"/"rust"/"RUST" finalize entries.
    scanner = CodebaseScanner(root_path=tmp_path)
    monkeypatch.setattr(scanner, "_detect_python", lambda m, s, f: s.add("Rust"))
    assert scanner.scan().primary_language == "Rust"


def test_scan_finalize_picks_go_from_stack(monkeypatch, tmp_path):
    # Kills the "XXGoXX"/"go"/"GO" finalize entries.
    scanner = CodebaseScanner(root_path=tmp_path)
    monkeypatch.setattr(scanner, "_detect_python", lambda m, s, f: s.add("Go"))
    assert scanner.scan().primary_language == "Go"


def test_scan_finalize_prefers_python_over_javascript(tmp_path):
    # Kills ordering/`break` mutants: Python is checked before JavaScript.
    scanner = CodebaseScanner(root_path=tmp_path)
    def fake_py(mf, s, f):
        s.add("JavaScript")
        s.add("Python")
    scanner._detect_python = fake_py
    assert scanner.scan().primary_language == "Python"


def test_iter_uses_name_plus_slash_key(tmp_path):
    # A dir and a file with names that sort differently under the key vs the
    # default Path ordering. Key appends "/" to dirs.
    _write(tmp_path / "docs" / "a.md", "a")
    _write(tmp_path / "docs" / "a" / "z.md", "z")  # dir "a" -> key "a/"
    rel = [
        p.relative_to(tmp_path).as_posix()
        for p in CodebaseScanner(root_path=tmp_path)._iter_markdown_files()
    ]
    # key reverse: "a/" (dir, 'a/' > 'a.md') first, then "a.md"; pop a.md
    # first, then descend into a/.  Net doc order: a.md then a/z.md.
    assert rel == ["docs/a.md", "docs/a/z.md"]




def test_rust_exact(tmp_path):
    _write(tmp_path / "Cargo.toml", "[package]\nname='x'\n")
    m = CodebaseScanner(root_path=tmp_path).scan()
    assert m.extra_metadata["manifest_files"] == ["Cargo.toml"]
    assert m.tech_stack == ["Rust"]
    assert m.primary_language == "Rust"
    assert m.test_framework == "cargo test"
    assert m.build_commands == {"test": "cargo test", "build": "cargo build"}


def test_go_exact(tmp_path):
    _write(tmp_path / "go.mod", "module x\n")
    m = CodebaseScanner(root_path=tmp_path).scan()
    assert m.extra_metadata["manifest_files"] == ["go.mod"]
    assert m.tech_stack == ["Go"]
    assert m.primary_language == "Go"
    assert m.test_framework == "go test"
    assert m.build_commands == {"test": "go test ./..."}


def test_rust_overrides_prior_python_language(tmp_path):
    _write(tmp_path / "setup.py", "setup()\n")
    _write(tmp_path / "Cargo.toml", "[package]\n")
    m = CodebaseScanner(root_path=tmp_path).scan()
    # Rust detection runs after Python and hard-sets primary_language.
    assert m.primary_language == "Rust"
    assert m.tech_stack == ["Python", "Rust"]


# --------------------------------------------------------------------------
# _detect_generic_build: Makefile multiline, Dockerfile
# --------------------------------------------------------------------------
def test_makefile_test_target_not_on_first_line(tmp_path):
    # Kills re.MULTILINE removal: "test:" is on line 3, so `^` needs MULTILINE.
    _write(tmp_path / "Makefile", "all:\n\t@echo hi\ntest:\n\tpytest -q\n")
    m = CodebaseScanner(root_path=tmp_path).scan()
    assert m.extra_metadata["manifest_files"] == ["Makefile"]
    assert m.build_commands == {"make_test": "make test"}


def test_makefile_without_test_target(tmp_path):
    _write(tmp_path / "Makefile", "all:\n\t@echo hi\n")
    m = CodebaseScanner(root_path=tmp_path).scan()
    assert m.build_commands == {}


def test_dockerfile_appended(tmp_path):
    _write(tmp_path / "Dockerfile", "FROM python:3.11\n")
    m = CodebaseScanner(root_path=tmp_path).scan()
    assert m.extra_metadata["manifest_files"] == ["Dockerfile"]
    assert m.build_commands == {}


# --------------------------------------------------------------------------
# _iter_markdown_files: root priority order, sorted reverse walk, pruning
# --------------------------------------------------------------------------
def test_root_markdown_priority_order(tmp_path):
    for name in ("README.md", "CONTRIBUTING.md", "CLAUDE.md", "AGENTS.md", "GEMINI.md"):
        _write(tmp_path / name, "# t\n")
    got = [p.name for p in CodebaseScanner(root_path=tmp_path)._iter_markdown_files()]
    assert got == ["README.md", "CONTRIBUTING.md", "CLAUDE.md", "AGENTS.md", "GEMINI.md"]


def test_docs_sorted_reverse_depth_first_order(tmp_path):
    _write(tmp_path / "docs" / "a.md", "a")
    _write(tmp_path / "docs" / "b.md", "b")
    _write(tmp_path / "docs" / "sub" / "c.md", "c")
    rel = [
        p.relative_to(tmp_path).as_posix()
        for p in CodebaseScanner(root_path=tmp_path)._iter_markdown_files()
    ]
    # reverse-sorted entries -> sub/ pushed first, popped last; files a,b first.
    assert rel == ["docs/a.md", "docs/b.md", "docs/sub/c.md"]


def test_ignored_directories_are_pruned(tmp_path):
    _write(tmp_path / "docs" / "ok.md", "ok")
    _write(tmp_path / "docs" / "node_modules" / "x.md", "x")
    _write(tmp_path / "docs" / ".git" / "y.md", "y")
    _write(tmp_path / "docs" / "build" / "z.md", "z")
    rel = [
        p.relative_to(tmp_path).as_posix()
        for p in CodebaseScanner(root_path=tmp_path)._iter_markdown_files()
    ]
    assert rel == ["docs/ok.md"]


def test_symlinked_docs_dir_is_skipped(tmp_path):
    real = tmp_path / "real_docs"
    _write(real / "x.md", "x")
    (tmp_path / "docs").symlink_to(real, target_is_directory=True)
    rel = [p.name for p in CodebaseScanner(root_path=tmp_path)._iter_markdown_files()]
    assert rel == []


def test_non_markdown_files_ignored(tmp_path):
    _write(tmp_path / "docs" / "a.txt", "a")
    _write(tmp_path / "docs" / "b.md", "b")
    rel = [p.name for p in CodebaseScanner(root_path=tmp_path)._iter_markdown_files()]
    assert rel == ["b.md"]


# --------------------------------------------------------------------------
# _scan_documentation: shared budget, truncation flag, root-only rules
# --------------------------------------------------------------------------
def test_docs_budget_truncation_sets_flag(tmp_path):
    _write(tmp_path / "README.md", "# r\n")
    _write(tmp_path / "docs" / "a.md", "a")
    _write(tmp_path / "docs" / "b.md", "b")
    m = CodebaseScanner(root_path=tmp_path, max_doc_files=2).scan()
    assert m.documentation_files == ["README.md", "docs/a.md"]
    assert m.extra_metadata["docs_truncated"] is True


def test_docs_no_truncation_when_under_budget(tmp_path):
    _write(tmp_path / "README.md", "# r\n")
    _write(tmp_path / "docs" / "a.md", "a")
    m = CodebaseScanner(root_path=tmp_path, max_doc_files=5).scan()
    assert m.documentation_files == ["README.md", "docs/a.md"]
    assert "docs_truncated" not in m.extra_metadata


def test_rules_only_extracted_from_root_docs(tmp_path):
    _write(tmp_path / "AGENTS.md", "## Rules\n- root rule here\n")
    _write(tmp_path / "docs" / "guide.md", "## Rules\n- doc rule here\n")
    m = CodebaseScanner(root_path=tmp_path).scan()
    assert m.detected_rules == ["root rule here"]


# --------------------------------------------------------------------------
# _extract_rules_from_file: headings, bullets, dedupe, thresholds, cap
# --------------------------------------------------------------------------
def _extract(tmp_path, text):
    p = _write(tmp_path / "AGENTS.md", text)
    m = ProjectManifest(root_path=str(tmp_path))
    CodebaseScanner(root_path=tmp_path)._extract_rules_from_file(p, m)
    return m.detected_rules


def test_rules_before_any_heading_are_ignored(tmp_path):
    # Kills in_rule_section=False -> True mutant.
    assert _extract(tmp_path, "- early bullet here\n## Rules\n- kept rule here\n") == [
        "kept rule here"
    ]


def test_rules_keyword_variants(tmp_path):
    text = (
        "## Guideline\n- guide item one\n"
        "## Convention\n- conv item one\n"
        "## Standard\n- std item one\n"
        "## Protocol\n- proto item one\n"
        "## Architecture\n- arch item one\n"
    )
    assert _extract(tmp_path, text) == [
        "guide item one",
        "conv item one",
        "std item one",
        "proto item one",
        "arch item one",
    ]


def test_rules_non_matching_section_resets_state(tmp_path):
    text = "## Rules\n- first rule here\n## Overview\n- not a rule item\n"
    assert _extract(tmp_path, text) == ["first rule here"]


def test_rules_bullet_styles_and_numbering(tmp_path):
    text = (
        "## Rules\n"
        "- dash item here\n"
        "* star item here\n"
        "1. numbered item here\n"
        "12. twelfth item here\n"
    )
    assert _extract(tmp_path, text) == [
        "dash item here",
        "star item here",
        "numbered item here",
        "twelfth item here",
    ]


def test_rules_min_length_strictly_greater_than_five(tmp_path):
    text = "## Rules\n- abcde\n- abcdef\n"
    # len == 5 excluded, len == 6 included (strict >).
    assert _extract(tmp_path, text) == ["abcdef"]


def test_rules_deduplicated(tmp_path):
    text = "## Rules\n- same item here\n- same item here\n- other item here\n"
    assert _extract(tmp_path, text) == ["same item here", "other item here"]


def test_rules_capped_at_twenty(tmp_path):
    lines = ["## Rules"] + [f"- rule number {i:02d}" for i in range(25)]
    got = _extract(tmp_path, "\n".join(lines) + "\n")
    assert len(got) == 20
    assert got[0] == "rule number 00"
    assert got[-1] == "rule number 19"


def test_rules_empty_content_returns_nothing(tmp_path):
    assert _extract(tmp_path, "") == []
