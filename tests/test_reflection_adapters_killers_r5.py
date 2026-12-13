"""Exact-diagnostic killers for reflection.adapters.config_rules and python_ast (mutation round 5).

The adapters are critics. Each test feeds real Markdown, JSON manifests or
Python source and pins the exact diagnostic code, severity, line, column,
message, fix recipe, score, status, summary and suggestion strings.
Golden strings were produced from the implementation and checked by hand
against the branch logic. Pins of questionable behaviour are labelled
"current behaviour". Survivor triage lives in docs/reports/sdk_adapters_triage_r5.md.
"""

from __future__ import annotations

import ast

from agent_system.core.contracts import CriticReport, CriticStatus, DiagnosticItem
from agent_system.reflection.adapters.config_rules import (
    MarkdownRulesCritic,
    PluginManifestCritic,
    _build_rule_critic_report,
)
from agent_system.reflection.adapters.python_ast import PythonAstAuditor, PythonAstCritic

H1_MISSING_MSG = "Markdown rules document is missing a top-level '# ' heading."
H1_MISSING_FIX = "Add a top-level heading '# Project Operating Rules' at the beginning."
FENCE_MSG = "Markdown text contains unclosed code fence (odd number of '```')."
FENCE_FIX = "Close open code block with '```' on a new line."
DEFAULT_BUDGET = 3072


def _codes(report: CriticReport) -> list[str]:
    return [d.code for d in report.diagnostics]


def _audit(
    src: str,
    forbidden_modules: set[str] | None = None,
    forbidden_calls: set[str] | None = None,
    require_type_annotations: bool = False,
) -> list[DiagnosticItem]:
    auditor = PythonAstAuditor(
        forbidden_modules=forbidden_modules,
        forbidden_calls=forbidden_calls,
        require_type_annotations=require_type_annotations,
    )
    auditor.visit(ast.parse(src))
    return auditor.diagnostics


# ====================================================================== Markdown rules


def test_markdown_clean_document_exact_report() -> None:
    text = "# Rules\n\n```python\nprint(1)\n```\n"
    report = MarkdownRulesCritic().validate(text)
    assert report.verdict.status == CriticStatus.PASS
    assert report.verdict.score == 100.0
    assert report.verdict.summary == "MarkdownRulesCritic evaluation: PASS (Score: 100.0/100)"
    assert report.diagnostics == []
    assert report.suggestions == []
    assert report.raw_artifact == text


def test_missing_h1_exact_diagnostic_and_warning_status() -> None:
    report = MarkdownRulesCritic().validate("Plain text\n## Sub\n")
    assert report.diagnostics == [
        DiagnosticItem(code="MISSING_TOP_HEADING", message=H1_MISSING_MSG, severity="WARNING", fix_recipe=H1_MISSING_FIX)
    ]
    assert report.verdict.score == 80.0
    assert report.verdict.status == CriticStatus.WARNING
    assert report.verdict.summary == "MarkdownRulesCritic evaluation: WARNING (Score: 80.0/100)"
    assert report.suggestions == [f"[MISSING_TOP_HEADING] {H1_MISSING_MSG} -> Fix: {H1_MISSING_FIX}"]


def test_h1_requires_hash_then_space() -> None:
    assert _codes(MarkdownRulesCritic().validate("#Title\n")) == ["MISSING_TOP_HEADING"]
    assert _codes(MarkdownRulesCritic().validate("#\tTitle\n")) == ["MISSING_TOP_HEADING"]
    assert _codes(MarkdownRulesCritic().validate("## Only level two\n")) == ["MISSING_TOP_HEADING"]
    assert _codes(MarkdownRulesCritic().validate("word # not a heading\n")) == ["MISSING_TOP_HEADING"]


def test_h1_is_found_after_stripping_indentation() -> None:
    report = MarkdownRulesCritic().validate("   # Indented title\n")
    assert report.verdict.status == CriticStatus.PASS
    assert report.verdict.score == 100.0


def test_unclosed_fence_exact_report_is_reject() -> None:
    report = MarkdownRulesCritic().validate("# R\n```\ncode\n")
    assert report.diagnostics == [DiagnosticItem(code="UNCLOSED_CODE_FENCE", message=FENCE_MSG, severity="ERROR", fix_recipe=FENCE_FIX)]
    assert report.verdict.score == 60.0
    assert report.verdict.status == CriticStatus.REJECT
    assert report.verdict.summary == "MarkdownRulesCritic evaluation: REJECT (Score: 60.0/100)"


def test_fence_parity_even_is_clean_odd_is_error() -> None:
    assert _codes(MarkdownRulesCritic().validate("# R\n```\na\n```\n")) == []
    assert _codes(MarkdownRulesCritic().validate("# R\n```\na\n```\n```\n")) == ["UNCLOSED_CODE_FENCE"]


def test_budget_boundary_exact_bytes() -> None:
    at_limit = "# " + "x" * 17 + "\n"  # 20 bytes
    assert len(at_limit.encode("utf-8")) == 20
    assert _codes(MarkdownRulesCritic(max_bytes=20).validate(at_limit)) == []

    over = at_limit + "y"  # 21 bytes
    report = MarkdownRulesCritic(max_bytes=20).validate(over)
    assert report.diagnostics == [
        DiagnosticItem(
            code="RULES_EXCEED_BUDGET",
            message="Markdown rules payload (21 bytes) exceeds budget of 20 bytes.",
            severity="WARNING",
            fix_recipe="Condense guidelines to fit within 20 bytes.",
        )
    ]
    assert report.verdict.score == 85.0
    assert report.verdict.status == CriticStatus.WARNING


def test_budget_counts_utf8_bytes_not_characters() -> None:
    text = "# Đ\n"  # 4 characters, 5 UTF-8 bytes
    assert len(text) == 4
    report = MarkdownRulesCritic(max_bytes=4).validate(text)
    assert _codes(report) == ["RULES_EXCEED_BUDGET"]
    assert report.diagnostics[0].message == "Markdown rules payload (5 bytes) exceeds budget of 4 bytes."


def test_default_budget_is_3072_bytes() -> None:
    assert MarkdownRulesCritic.DEFAULT_MAX_BYTES == DEFAULT_BUDGET
    base = "# R\n"
    assert _codes(MarkdownRulesCritic().validate(base + "x" * (DEFAULT_BUDGET - len(base)))) == []
    report = MarkdownRulesCritic().validate(base + "x" * (DEFAULT_BUDGET - len(base) + 1))
    assert report.diagnostics[0].message == "Markdown rules payload (3073 bytes) exceeds budget of 3072 bytes."


def test_all_three_markdown_violations_stack_to_score_25() -> None:
    report = MarkdownRulesCritic(max_bytes=10).validate("Plain text\n```\n")
    assert _codes(report) == ["MISSING_TOP_HEADING", "UNCLOSED_CODE_FENCE", "RULES_EXCEED_BUDGET"]
    assert report.verdict.score == 25.0
    assert report.verdict.status == CriticStatus.REJECT
    assert len(report.suggestions) == 3


def test_none_and_empty_artifact_are_treated_as_empty_text() -> None:
    for artifact in (None, ""):
        report = MarkdownRulesCritic().validate(artifact)
        assert _codes(report) == ["MISSING_TOP_HEADING"]
        assert report.verdict.score == 80.0
        assert report.raw_artifact == ""


def test_context_does_not_change_markdown_report() -> None:
    text = "# R\n"
    assert MarkdownRulesCritic().validate(text, {"language": "javascript"}) == MarkdownRulesCritic().validate(text)


def test_build_report_threshold_is_strict_and_clamps_negative_scores() -> None:
    warn = DiagnosticItem(code="W", message="m", severity="WARNING", fix_recipe="fx")
    at_threshold = _build_rule_critic_report("Name", 60.0, [warn], "raw", pass_threshold=60.0)
    assert at_threshold.verdict.status == CriticStatus.WARNING
    below = _build_rule_critic_report("Name", 59.9, [warn], "raw", pass_threshold=60.0)
    assert below.verdict.status == CriticStatus.REJECT

    clamped = _build_rule_critic_report("Name", -5.0, [], "raw")
    assert clamped.verdict.score == 0.0
    assert clamped.verdict.status == CriticStatus.REJECT
    assert clamped.verdict.summary == "Name evaluation: REJECT (Score: 0.0/100)"


def test_build_report_status_precedence_and_suggestions() -> None:
    err = DiagnosticItem(code="E", message="bad", severity="ERROR")  # no fix_recipe
    warn = DiagnosticItem(code="W", message="meh", severity="WARNING", fix_recipe="do it")
    report = _build_rule_critic_report("N", 100.0, [err], "raw")
    assert report.verdict.status == CriticStatus.REJECT  # ERROR wins even at score 100
    assert report.suggestions == []  # diagnostics without a fix recipe produce no suggestion

    report = _build_rule_critic_report("N", 100.0, [warn], "raw")
    assert report.verdict.status == CriticStatus.WARNING
    assert report.suggestions == ["[W] meh -> Fix: do it"]

    report = _build_rule_critic_report("N", 100.0, [], "raw")
    assert report.verdict.status == CriticStatus.PASS
    assert report.verdict.summary == "N evaluation: PASS (Score: 100.0/100)"


# ====================================================================== Plugin manifest


def test_valid_manifest_exact_report() -> None:
    manifest = {"name": "my_plugin", "version": "1.0.0"}
    report = PluginManifestCritic().validate(manifest)
    assert report.verdict.status == CriticStatus.PASS
    assert report.verdict.score == 100.0
    assert report.verdict.summary == "PluginManifestCritic evaluation: PASS (Score: 100.0/100)"
    assert report.diagnostics == []
    assert report.raw_artifact == "{'name': 'my_plugin', 'version': '1.0.0'}"


def test_json_string_manifest_is_parsed_and_raw_is_repr_of_dict() -> None:
    report = PluginManifestCritic().validate('{"name": "my_plugin", "version": "1.0.0"}')
    assert report.verdict.status == CriticStatus.PASS
    assert report.raw_artifact == "{'name': 'my_plugin', 'version': '1.0.0'}"


def test_invalid_json_exact_report() -> None:
    report = PluginManifestCritic().validate("{bad")
    msg = "Expecting property name enclosed in double quotes: line 1 column 2 (char 1)"
    assert report.verdict.status == CriticStatus.REJECT
    assert report.verdict.score == 0.0
    assert report.verdict.summary == f"Manifest JSON syntax error: {msg}"
    assert report.diagnostics == [
        DiagnosticItem(code="INVALID_JSON", message=msg, severity="ERROR", fix_recipe="Format artifact as valid JSON.")
    ]
    assert report.suggestions == []  # current behaviour: the JSON-syntax path does not fill suggestions


def test_json_array_is_invalid_manifest_type() -> None:
    report = PluginManifestCritic().validate("[1, 2]")
    assert report.verdict.status == CriticStatus.REJECT
    assert report.verdict.score == 0.0
    assert report.verdict.summary == "Manifest must be a JSON object / dictionary."
    assert report.diagnostics == [DiagnosticItem(code="INVALID_MANIFEST_TYPE", message="Expected dictionary but got list", severity="ERROR")]


def test_non_dict_non_string_artifacts_name_their_type() -> None:
    assert PluginManifestCritic().validate(5).diagnostics[0].message == "Expected dictionary but got int"
    assert PluginManifestCritic().validate(None).diagnostics[0].message == "Expected dictionary but got NoneType"
    assert PluginManifestCritic().validate("5").diagnostics[0].message == "Expected dictionary but got int"


def test_missing_name_exact_and_reject() -> None:
    report = PluginManifestCritic().validate({"version": "1.0.0"})
    assert report.diagnostics == [
        DiagnosticItem(
            code="MISSING_REQUIRED_FIELD",
            message="Manifest is missing required field 'name'.",
            severity="ERROR",
            fix_recipe="Specify a 'name' string in manifest.",
        )
    ]
    assert report.verdict.score == 60.0
    assert report.verdict.status == CriticStatus.REJECT


def test_empty_or_null_name_counts_as_missing() -> None:
    for manifest in ({"name": "", "version": "1.0.0"}, {"name": None, "version": "1.0.0"}):
        report = PluginManifestCritic().validate(manifest)
        assert _codes(report) == ["MISSING_REQUIRED_FIELD"]
        assert report.diagnostics[0].message == "Manifest is missing required field 'name'."


def test_invalid_name_exact_and_stringified() -> None:
    report = PluginManifestCritic().validate({"name": "my-plugin", "version": "1.0.0"})
    assert report.diagnostics == [
        DiagnosticItem(
            code="INVALID_NAME_IDENTIFIER",
            message="Plugin name 'my-plugin' is not a valid Python identifier.",
            severity="ERROR",
            fix_recipe="Use letters, numbers, and underscores; cannot start with a digit.",
        )
    ]
    assert report.verdict.score == 70.0
    assert report.verdict.status == CriticStatus.REJECT

    report = PluginManifestCritic().validate({"name": 42, "version": "1.0.0"})
    assert report.diagnostics[0].message == "Plugin name '42' is not a valid Python identifier."


def test_missing_version_exact_and_empty_version_is_missing() -> None:
    report = PluginManifestCritic().validate({"name": "ok"})
    assert report.diagnostics == [
        DiagnosticItem(
            code="MISSING_REQUIRED_FIELD",
            message="Manifest is missing required field 'version'.",
            severity="ERROR",
            fix_recipe="Specify a semver 'version' (e.g. '0.1.0').",
        )
    ]
    assert report.verdict.score == 70.0
    assert _codes(PluginManifestCritic().validate({"name": "ok", "version": ""})) == ["MISSING_REQUIRED_FIELD"]


def test_invalid_version_is_warning_with_exact_text() -> None:
    report = PluginManifestCritic().validate({"name": "ok", "version": "1.0"})
    assert report.diagnostics == [
        DiagnosticItem(
            code="INVALID_VERSION_FORMAT",
            message="Version '1.0' does not match semver format (X.Y.Z).",
            severity="WARNING",
            fix_recipe="Format version as 'MAJOR.MINOR.PATCH'.",
        )
    ]
    assert report.verdict.score == 90.0
    assert report.verdict.status == CriticStatus.WARNING


def test_semver_pattern_is_anchored_and_digit_only() -> None:
    for bad in ("1.0.0a1", "1.2.3.4", " 1.0.0", "v1.0.0", "1.0.x"):
        assert _codes(PluginManifestCritic().validate({"name": "ok", "version": bad})) == ["INVALID_VERSION_FORMAT"], bad
    for good in ("0.0.0", "10.20.300", "01.2.3"):
        assert _codes(PluginManifestCritic().validate({"name": "ok", "version": good})) == [], good


def test_integer_version_is_stringified_before_semver_check() -> None:
    report = PluginManifestCritic().validate({"name": "ok", "version": 1})
    assert report.diagnostics[0].message == "Version '1' does not match semver format (X.Y.Z)."


def test_rules_path_extension_warning_exact() -> None:
    report = PluginManifestCritic().validate({"name": "ok", "version": "1.0.0", "rules_path": ".agent/rules.txt"})
    assert report.diagnostics == [
        DiagnosticItem(
            code="INVALID_RULES_EXTENSION",
            message="Rules path '.agent/rules.txt' should point to a markdown (.md) file.",
            severity="WARNING",
            fix_recipe="Change extension to '.md'.",
        )
    ]
    assert report.verdict.score == 90.0


def test_rules_path_falsy_or_md_is_not_flagged() -> None:
    for rules in ("", None, 0, ".agent/rules.md", "rules.md"):
        assert _codes(PluginManifestCritic().validate({"name": "ok", "version": "1.0.0", "rules_path": rules})) == [], rules
    assert _codes(PluginManifestCritic().validate({"name": "ok", "version": "1.0.0", "rules_path": "rules.MD"})) == ["INVALID_RULES_EXTENSION"]


def test_warning_only_at_pass_threshold_is_warning_not_reject() -> None:
    report = PluginManifestCritic().validate({"name": "ok", "version": "1.0", "rules_path": ".txt"})
    assert report.verdict.score == 80.0
    assert report.verdict.status == CriticStatus.WARNING
    assert report.verdict.summary == "PluginManifestCritic evaluation: WARNING (Score: 80.0/100)"


def test_missing_name_version_and_bad_rules_stack_to_score_20() -> None:
    report = PluginManifestCritic().validate({"rules_path": ".txt"})
    assert _codes(report) == ["MISSING_REQUIRED_FIELD", "MISSING_REQUIRED_FIELD", "INVALID_RULES_EXTENSION"]
    assert report.verdict.score == 20.0
    assert report.verdict.status == CriticStatus.REJECT
    assert report.suggestions == [
        "[MISSING_REQUIRED_FIELD] Manifest is missing required field 'name'. -> Fix: Specify a 'name' string in manifest.",
        "[MISSING_REQUIRED_FIELD] Manifest is missing required field 'version'. -> Fix: Specify a semver 'version' (e.g. '0.1.0').",
        "[INVALID_RULES_EXTENSION] Rules path '.txt' should point to a markdown (.md) file. -> Fix: Change extension to '.md'.",
    ]


def test_invalid_name_and_missing_version_score_40() -> None:
    report = PluginManifestCritic().validate({"name": "bad-name"})
    assert _codes(report) == ["INVALID_NAME_IDENTIFIER", "MISSING_REQUIRED_FIELD"]
    assert report.verdict.score == 40.0


# ====================================================================== Python AST auditor


def test_forbidden_import_plain_exact() -> None:
    diags = _audit("import os\nimport pdb\n")
    assert diags == [
        DiagnosticItem(
            code="FORBIDDEN_IMPORT",
            message="Import of forbidden module 'pdb' detected.",
            severity="ERROR",
            line=2,
            column=0,
            fix_recipe="Remove import 'pdb' and avoid debugging hooks in production code.",
        )
    ]


def test_forbidden_import_submodule_alias_and_multi_alias() -> None:
    diags = _audit("import ipdb as ip\nimport pdb.sub\nimport pdbx\nimport os, pdb\n")
    assert [(d.line, d.column, d.message) for d in diags] == [
        (1, 0, "Import of forbidden module 'ipdb' detected."),
        (2, 0, "Import of forbidden module 'pdb.sub' detected."),
        (4, 0, "Import of forbidden module 'pdb' detected."),
    ]


def test_forbidden_from_import_exact_and_relative_without_module_is_skipped() -> None:
    diags = _audit("from pdb import set_trace\nfrom ipdb.core import x\nfrom os import path\nfrom pdbx import y\nfrom . import pdb\n")
    assert [(d.line, d.message, d.fix_recipe) for d in diags] == [
        (1, "Import from forbidden module 'pdb' detected.", "Remove import from 'pdb'."),
        (2, "Import from forbidden module 'ipdb.core' detected.", "Remove import from 'ipdb.core'."),
    ]


def test_nested_import_column_is_indent() -> None:
    diags = _audit("def f():\n    import pdb\n")
    assert [(d.line, d.column) for d in diags] == [(2, 4)]


def test_default_forbidden_calls_exact() -> None:
    diags = _audit("eval('1')\nexec('x')\nbreakpoint()\nprint(1)\n")
    assert [(d.code, d.line, d.column, d.message, d.fix_recipe, d.severity) for d in diags] == [
        ("FORBIDDEN_CALL", 1, 0, "Dangerous call to 'eval()' detected.", "Replace 'eval()' with safe static alternatives.", "ERROR"),
        ("FORBIDDEN_CALL", 2, 0, "Dangerous call to 'exec()' detected.", "Replace 'exec()' with safe static alternatives.", "ERROR"),
        ("FORBIDDEN_CALL", 3, 0, "Dangerous call to 'breakpoint()' detected.", "Replace 'breakpoint()' with safe static alternatives.", "ERROR"),
    ]


def test_custom_forbidden_calls_replace_defaults_but_breakpoint_always_flagged() -> None:
    diags = _audit("system('ls')\neval('1')\nbreakpoint()\n", forbidden_calls={"system"})
    assert [(d.line, d.message) for d in diags] == [
        (1, "Dangerous call to 'system()' detected."),
        (3, "Dangerous call to 'breakpoint()' detected."),
    ]  # current behaviour: a custom set replaces eval/exec, breakpoint stays flagged


def test_nested_calls_are_all_visited_with_columns() -> None:
    diags = _audit("eval(exec('1'))\n")
    assert [(d.line, d.column, d.message) for d in diags] == [
        (1, 0, "Dangerous call to 'eval()' detected."),
        (1, 5, "Dangerous call to 'exec()' detected."),
    ]


def test_builtins_container_calls_flagged_and_generic_methods_not() -> None:
    src = "import builtins\nbuiltins.eval('1')\n__builtins__.exec('x')\nbuiltins.breakpoint()\nbuiltins.open('f')\nos.eval('1')\nobj.exec()\n"
    diags = _audit(src)
    assert [(d.line, d.message) for d in diags] == [
        (2, "Dangerous call to 'builtins.eval()' detected."),
        (3, "Dangerous call to '__builtins__.exec()' detected."),
        (4, "Dangerous call to 'builtins.breakpoint()' detected."),
    ]


def test_builtins_custom_attr_flagged_only_when_in_custom_set() -> None:
    diags = _audit("builtins.system('x')\nbuiltins.eval('1')\n", forbidden_calls={"system"})
    assert [d.message for d in diags] == [
        "Dangerous call to 'builtins.system()' detected.",
        "Dangerous call to 'builtins.eval()' detected.",
    ]  # current behaviour: eval stays flagged on the builtins container even with a custom set


def test_getattr_indirection_exact() -> None:
    src = "getattr(builtins, 'eval')('1')\ngetattr(obj, 'exec')()\ngetattr(obj, 'system')()\ngetattr(obj)()\ngetattr(obj, name)()\n"
    diags = _audit(src)
    assert [(d.line, d.column, d.message, d.fix_recipe) for d in diags] == [
        (
            1,
            0,
            "Dangerous call to 'getattr(..., 'eval')()' detected.",
            "Replace 'getattr(..., 'eval')()' with safe static alternatives.",
        ),
        (
            2,
            0,
            "Dangerous call to 'getattr(..., 'exec')()' detected.",
            "Replace 'getattr(..., 'exec')()' with safe static alternatives.",
        ),
    ]


def test_getattr_breakpoint_name_is_flagged() -> None:
    diags = _audit("getattr(obj, 'breakpoint')()\n")
    assert [d.message for d in diags] == ["Dangerous call to 'getattr(..., 'breakpoint')()' detected."]


def test_missing_return_annotation_exact_and_annotated_is_clean() -> None:
    diags = _audit("def f(x):\n    return x\n\ndef g(x) -> int:\n    return x\n", require_type_annotations=True)
    assert diags == [
        DiagnosticItem(
            code="MISSING_RETURN_TYPE",
            message="Function 'f' lacks return type annotation.",
            severity="WARNING",
            line=1,
            column=0,
            fix_recipe="Add return type annotation to def f(...) -> ...",
        )
    ]


def test_return_annotation_not_required_by_default() -> None:
    assert _audit("def f(x):\n    return x\n") == []


def test_async_missing_return_annotation_exact() -> None:
    diags = _audit("async def h():\n    pass\n", require_type_annotations=True)
    assert diags == [
        DiagnosticItem(
            code="MISSING_RETURN_TYPE",
            message="Function 'h' lacks return type annotation.",
            severity="WARNING",
            line=1,
            column=0,
            fix_recipe="Add return type annotation to async def h(...) -> ...",
        )
    ]


def test_methods_and_nested_functions_are_visited() -> None:
    diags = _audit("class A:\n    def m(self):\n        def inner():\n            pass\n", require_type_annotations=True)
    assert [(d.line, d.column, d.message) for d in diags] == [
        (2, 4, "Function 'm' lacks return type annotation."),
        (3, 8, "Function 'inner' lacks return type annotation."),
    ]


def test_decorated_function_reports_def_line() -> None:
    diags = _audit("@dec\ndef f():\n    pass\n", require_type_annotations=True)
    assert [(d.line, d.column) for d in diags] == [(2, 0)]


def test_mutable_defaults_positional_and_keyword_only() -> None:
    diags = _audit("def f(a=[], b={}, *, c={1}, d=(1,), e=None):\n    pass\n")
    assert [(d.line, d.column, d.message) for d in diags] == [
        (1, 8, "Mutable default argument (List) in function 'f'."),
        (1, 14, "Mutable default argument (Dict) in function 'f'."),
        (1, 23, "Mutable default argument (Set) in function 'f'."),
    ]
    assert all(d.severity == "WARNING" for d in diags)
    assert diags[0].fix_recipe == "Use None as the default for 'f(...)' and initialize inside the function body."


def test_mutable_default_in_async_function_is_flagged() -> None:
    diags = _audit("async def g(x=[]):\n    pass\n")
    assert [d.code for d in diags] == ["MUTABLE_DEFAULT_ARG"]
    assert [(d.line, d.column) for d in diags] == [(1, 14)]


def test_call_and_comprehension_defaults_are_not_mutable_literals() -> None:
    assert _audit("def f(a=dict(), b=[i for i in range(2)], c={k: 1 for k in ()}):\n    pass\n") == []


def test_bare_except_exact_and_typed_except_clean() -> None:
    diags = _audit("try:\n    pass\nexcept:\n    pass\ntry:\n    pass\nexcept ValueError:\n    pass\n")
    assert diags == [
        DiagnosticItem(
            code="BARE_EXCEPT",
            message="Bare 'except:' clause catches all exceptions including SystemExit/KeyboardInterrupt.",
            severity="ERROR",
            line=3,
            column=0,
            fix_recipe="Use 'except Exception:' instead of bare 'except:'.",
        )
    ]


def test_nested_bare_excepts_are_found_at_depth() -> None:
    src = "def f():\n    try:\n        pass\n    except:\n        try:\n            pass\n        except:\n            pass\n"
    assert [(d.line, d.column) for d in _audit(src)] == [(4, 4), (7, 8)]


# ====================================================================== Python AST critic


def test_non_string_artifact_bypasses_with_exact_report() -> None:
    report = PythonAstCritic().validate(None)
    assert report.verdict.status == CriticStatus.PASS
    assert report.verdict.score == 100.0
    assert report.verdict.summary == "Artifact is not a string; bypassed Python AST checking."
    assert report.diagnostics == []
    assert report.raw_artifact == "None"

    assert PythonAstCritic().validate(b"x = 1").raw_artifact == "b'x = 1'"


def test_clean_source_exact_report() -> None:
    src = "x = 1\n"
    report = PythonAstCritic().validate(src)
    assert report.verdict.status == CriticStatus.PASS
    assert report.verdict.score == 100.0
    assert report.verdict.summary == "AST inspection: PASS (Errors: 0, Warnings: 0)"
    assert report.suggestions == []
    assert report.raw_artifact == src


def test_syntax_error_python_exact_report() -> None:
    report = PythonAstCritic().validate("def f(:\n    pass\n")
    assert report.verdict.status == CriticStatus.REJECT
    assert report.verdict.score == 0.0
    assert report.verdict.summary == "Python syntax error on line 1"
    assert report.diagnostics == [
        DiagnosticItem(
            code="PYTHON_SYNTAX_ERROR",
            message="SyntaxError: invalid syntax at line 1",
            severity="ERROR",
            line=1,
            column=7,
            fix_recipe="Fix Python syntax error according to message.",
        )
    ]
    assert report.suggestions == ["Fix Python syntax error according to message."]
    assert report.raw_artifact == "def f(:\n    pass\n"


def test_syntax_error_messages_and_offsets_are_passed_through() -> None:
    report = PythonAstCritic().validate("x = (1,\n")
    assert report.diagnostics[0].message == "SyntaxError: '(' was never closed at line 1"
    assert report.diagnostics[0].column == 5
    report = PythonAstCritic().validate("if x\n    pass\n")
    assert report.diagnostics[0].message == "SyntaxError: expected ':' at line 1"
    assert report.diagnostics[0].column == 5


def test_syntax_error_with_non_python_language_bypasses() -> None:
    report = PythonAstCritic().validate("def f(:\n", {"language": "javascript"})
    assert report.verdict.status == CriticStatus.PASS
    assert report.verdict.score == 100.0
    assert report.verdict.summary == "Non-Python artifact bypassed AST critic gracefully."
    assert report.diagnostics == []
    assert report.raw_artifact == "def f(:\n"


def test_syntax_error_with_python_or_empty_language_is_rejected() -> None:
    for ctx in (None, {}, {"language": ""}, {"language": "python"}):
        report = PythonAstCritic().validate("def f(:\n", ctx)
        assert report.verdict.status == CriticStatus.REJECT, ctx


def test_language_hint_does_not_skip_valid_python_analysis() -> None:
    report = PythonAstCritic().validate("eval('1')\n", {"language": "javascript"})
    assert report.verdict.status == CriticStatus.REJECT
    assert [d.code for d in report.diagnostics] == ["FORBIDDEN_CALL"]


def test_one_error_scores_70_and_rejects() -> None:
    report = PythonAstCritic().validate("eval('1')\n")
    assert report.verdict.score == 70.0
    assert report.verdict.status == CriticStatus.REJECT
    assert report.verdict.summary == "AST inspection: REJECT (Errors: 1, Warnings: 0)"
    assert report.suggestions == ["[Line 1] Replace 'eval()' with safe static alternatives."]


def test_warnings_score_boundary_at_80_passes_and_70_rejects() -> None:
    two = PythonAstCritic(require_type_annotations=True).validate("def f():\n    pass\ndef g():\n    pass\n")
    assert two.verdict.score == 80.0
    assert two.verdict.status == CriticStatus.PASS
    assert two.verdict.summary == "AST inspection: PASS (Errors: 0, Warnings: 2)"

    three = PythonAstCritic(require_type_annotations=True).validate("def f():\n    pass\ndef g():\n    pass\ndef h():\n    pass\n")
    assert three.verdict.score == 70.0
    assert three.verdict.status == CriticStatus.REJECT


def test_one_warning_scores_90_and_passes() -> None:
    report = PythonAstCritic(require_type_annotations=True).validate("def f():\n    pass\n")
    assert report.verdict.score == 90.0
    assert report.verdict.status == CriticStatus.PASS


def test_error_plus_warning_scores_60_rejects() -> None:
    report = PythonAstCritic(require_type_annotations=True).validate("def f():\n    eval('1')\n")
    assert report.verdict.score == 60.0
    assert report.verdict.status == CriticStatus.REJECT
    assert report.verdict.summary == "AST inspection: REJECT (Errors: 1, Warnings: 1)"


def test_score_clamps_at_zero() -> None:
    report = PythonAstCritic().validate("eval('1')\nexec('1')\neval('2')\nexec('2')\n")
    assert report.verdict.score == 0.0
    assert report.verdict.status == CriticStatus.REJECT
    assert report.verdict.summary == "AST inspection: REJECT (Errors: 4, Warnings: 0)"


def test_critic_forbidden_modules_empty_list_falls_back_to_defaults() -> None:
    assert [d.code for d in PythonAstCritic(forbidden_modules=[]).validate("import pdb\n").diagnostics] == ["FORBIDDEN_IMPORT"]


def test_critic_custom_forbidden_modules_replace_defaults() -> None:
    report = PythonAstCritic(forbidden_modules=["os"]).validate("import os\nimport pdb\n")
    assert [d.message for d in report.diagnostics] == ["Import of forbidden module 'os' detected."]  # current behaviour


def test_critic_empty_forbidden_calls_fall_back_to_defaults() -> None:
    report = PythonAstCritic(forbidden_calls=[]).validate("exec('x')\n")
    assert [d.message for d in report.diagnostics] == ["Dangerous call to 'exec()' detected."]


def test_critic_require_type_annotations_flag_is_forwarded() -> None:
    src = "def f():\n    pass\n"
    assert PythonAstCritic().validate(src).diagnostics == []
    flagged = PythonAstCritic(require_type_annotations=True).validate(src)
    assert [d.code for d in flagged.diagnostics] == ["MISSING_RETURN_TYPE"]


# ====================================================================== survivor-class killers (round 5 second pass)


def test_build_report_default_threshold_is_60() -> None:
    warn = DiagnosticItem(code="W", message="m", severity="WARNING", fix_recipe="fx")
    assert _build_rule_critic_report("N", 60.0, [warn], "raw").verdict.status == CriticStatus.WARNING
    assert _build_rule_critic_report("N", 60.0, [], "raw").verdict.status == CriticStatus.PASS
    assert _build_rule_critic_report("N", 59.5, [], "raw").verdict.status == CriticStatus.REJECT


def test_auditor_default_does_not_require_return_annotations() -> None:
    auditor = PythonAstAuditor()
    auditor.visit(ast.parse("def f():\n    pass\n"))
    assert auditor.diagnostics == []


def test_custom_forbidden_calls_still_flag_literal_dangerous_names() -> None:
    src = (
        "builtins.exec('x')\n"
        "builtins.eval('1')\n"
        "builtins.breakpoint()\n"
        "getattr(obj, 'eval')()\n"
        "getattr(obj, 'exec')()\n"
        "getattr(obj, 'breakpoint')()\n"
    )
    diags = _audit(src, forbidden_calls={"system"})
    assert [(d.line, d.message) for d in diags] == [
        (1, "Dangerous call to 'builtins.exec()' detected."),
        (2, "Dangerous call to 'builtins.eval()' detected."),
        (3, "Dangerous call to 'builtins.breakpoint()' detected."),
        (4, "Dangerous call to 'getattr(..., 'eval')()' detected."),
        (5, "Dangerous call to 'getattr(..., 'exec')()' detected."),
        (6, "Dangerous call to 'getattr(..., 'breakpoint')()' detected."),
    ]


def test_non_name_non_attribute_callees_do_not_crash_or_flag() -> None:
    assert _audit("handlers[0]('x')\n(lambda: 1)()\nf(1)(2)\n") == []


def test_mutable_default_line_is_the_default_not_the_def() -> None:
    diags = _audit("def f(\n    a=[],\n):\n    pass\n")
    assert [(d.line, d.column) for d in diags] == [(2, 6)]


def test_critic_default_ipdb_is_forbidden() -> None:
    report = PythonAstCritic().validate("import ipdb\n")
    assert [(d.code, d.line, d.message) for d in report.diagnostics] == [
        ("FORBIDDEN_IMPORT", 1, "Import of forbidden module 'ipdb' detected.")
    ]


def test_critic_custom_forbidden_calls_are_forwarded() -> None:
    report = PythonAstCritic(forbidden_calls=["system"]).validate("system('ls')\neval('1')\n")
    assert [d.message for d in report.diagnostics] == ["Dangerous call to 'system()' detected."]  # current behaviour: eval not in custom set


def test_score_is_a_float_not_an_int() -> None:
    assert type(PythonAstCritic().validate("x = 1\n").verdict.score) is float
    assert type(PythonAstCritic().validate("eval('1')\n").verdict.score) is float
    assert repr(PythonAstCritic().validate("eval('1')\n").verdict.score) == "70.0"


def test_import_from_diagnostic_fields_are_exact() -> None:
    diags = _audit("from pdb import set_trace\n")
    assert diags == [
        DiagnosticItem(
            code="FORBIDDEN_IMPORT",
            message="Import from forbidden module 'pdb' detected.",
            severity="ERROR",
            line=1,
            column=0,
            fix_recipe="Remove import from 'pdb'.",
        )
    ]


def test_import_from_nested_column_is_indent() -> None:
    diags = _audit("def f():\n    from ipdb import x\n")
    assert [(d.line, d.column, d.code, d.severity) for d in diags] == [(2, 4, "FORBIDDEN_IMPORT", "ERROR")]
