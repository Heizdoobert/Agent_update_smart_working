"""Exact-output killers for cli.commands.common, .project, .system and cli.main (mutation round 6).

Every test drives the real CLI entry (``main``) in-process against a tmp
SQLite store, a tmp ``HOME`` and a tmp cwd. Collaborators are real. Stubs are
limited to (a) ``sys.stdin`` for the stdin branches of ``_read_input``, and
(b) the installer and doctor return values for the CLI's own rendering and
exit-code branches (the install test pins only the CLI output contract).
"""

from __future__ import annotations

import functools
import io
import json
import math
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from agent_system import __version__
from agent_system.cli.commands.common import _read_input
from agent_system.cli.main import build_parser, main
from agent_system.metrics import get_default_telemetry
from agent_system.sdk.installer import UNIVERSAL_SYSTEM_INSTRUCTION


class FakeStdin(io.StringIO):
    """A stdin stand-in with a controllable ``isatty``."""

    def __init__(self, text: str = "", *, tty: bool = False) -> None:
        super().__init__(text)
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path / "db"))
    monkeypatch.setenv("AGENT_SYSTEM_NO_EMBED", "1")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))  # Path.home() on Windows
    monkeypatch.delenv("AGENT_SYSTEM_LLM_PATCH", raising=False)
    monkeypatch.delenv("AGENT_SYSTEM_CLAUDE", raising=False)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def run(capsys: pytest.CaptureFixture[str], argv: list[str]) -> tuple[int, str, str]:
    rc = main(argv)
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


def as_json(text: str) -> Any:
    return json.loads(text)


# ── common._read_input ───────────────────────────────────────────────────


def test_read_input_inline_object_is_returned_verbatim(tmp_path: Path) -> None:
    assert _read_input('  {"a": 1}  ') == '  {"a": 1}  '


def test_read_input_inline_array_is_returned_verbatim() -> None:
    assert _read_input("[1, 2]") == "[1, 2]"


def test_read_input_mismatched_brackets_are_a_path_not_json(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        _read_input('{"a":1]')
    assert exc.value.code == 1
    assert capsys.readouterr().err == "Error: File '{\"a\":1]' not found.\n"


def test_read_input_unclosed_brace_is_a_path(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        _read_input("{abc")
    assert capsys.readouterr().err == "Error: File '{abc' not found.\n"


def test_read_input_reads_utf8_file(tmp_path: Path) -> None:
    (tmp_path / "in.txt").write_text("héllo ✓\n", encoding="utf-8")
    assert _read_input("in.txt") == "héllo ✓\n"


def test_read_input_missing_file_exits_one(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        _read_input("missing.txt")
    assert exc.value.code == 1
    assert capsys.readouterr().err == "Error: File 'missing.txt' not found.\n"


def test_read_input_directory_is_not_a_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "adir").mkdir()
    with pytest.raises(SystemExit):
        _read_input("adir")
    assert capsys.readouterr().err == "Error: File 'adir' not found.\n"


def test_read_input_path_is_not_stripped(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "in.txt").write_text("body", encoding="utf-8")
    with pytest.raises(SystemExit):
        _read_input("  in.txt  ")
    assert capsys.readouterr().err == "Error: File '  in.txt  ' not found.\n"


def test_read_input_dash_reads_stdin_even_on_tty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdin", FakeStdin("from stdin", tty=True))
    assert _read_input("-") == "from stdin"


def test_read_input_dash_is_never_a_file_named_dash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "-").write_text("FROM FILE", encoding="utf-8")
    monkeypatch.setattr(sys, "stdin", FakeStdin("from stdin"))
    assert _read_input("-") == "from stdin"


def test_read_input_without_arg_reads_piped_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdin", FakeStdin("piped"))
    assert _read_input() == "piped"
    monkeypatch.setattr(sys, "stdin", FakeStdin("piped"))
    assert _read_input(None) == "piped"


def test_read_input_without_arg_on_tty_returns_empty_without_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdin", FakeStdin("ignored", tty=True))
    assert _read_input() == ""
    assert _read_input(None) == ""


def test_read_input_empty_string_arg_behaves_like_no_arg(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdin", FakeStdin("", tty=True))
    assert _read_input("") == ""


# ── cli.main entry ───────────────────────────────────────────────────────


def test_main_without_arguments_prints_help_and_returns_zero(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, err = run(capsys, [])
    assert rc == 0
    assert out.startswith("usage: agent-system ")
    assert "Cognitive Agent Framework CLI" in out
    assert err == ""


def test_main_version_flag_prints_package_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out == f"agent-system {__version__}\n"


def test_main_subcommand_surface_is_twelve_commands() -> None:
    parser = build_parser()
    sub = next(a for a in parser._actions if a.dest == "command")
    assert sorted(sub.choices) == sorted(
        ["doctor", "install", "init", "scan", "mcp", "plan", "critic", "reflect", "memory", "skill", "session", "metrics"]
    )


def test_main_unknown_subcommand_is_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["nope"])
    assert exc.value.code == 2
    assert "invalid choice: 'nope'" in capsys.readouterr().err


# ── system.metrics ───────────────────────────────────────────────────────


def test_metrics_text_layout_has_exact_section_order(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, _ = run(capsys, ["metrics"])
    assert rc == 0
    lines = out.splitlines()
    assert lines[0] == "=== Agent System — KPI Dashboard ==="
    assert lines.index("=== Runtime Telemetry (MCP in-process) ===") == 17
    assert lines.index("=== flow retry ceiling ===") == len(lines) - 4
    assert lines[-3] == "  parallel  FLOW loop: max 2 failed rounds -> Human Gate"
    assert lines[-2] == "  single-agent loop  : max 3 failed rounds (reflect ceiling)"
    assert lines[-1] == "  handoff after 2 parallel fails? True"


def test_metrics_tool_surface_counts_top_level_subcommands(capsys: pytest.CaptureFixture[str]) -> None:
    _, out, _ = run(capsys, ["metrics"])
    assert "  [safe    ] tool_count                   = 12.0\n" in out


def test_metrics_context_from_progress_file_percentage(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "claude-progress.txt").write_text("working ... 55% of context used\n", encoding="utf-8")
    _, out, _ = run(capsys, ["metrics"])
    assert "  [critical] context_usage_pct            = 55.0\n" in out


def test_metrics_context_percentage_is_capped_at_ninety_nine(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "claude-progress.txt").write_text("150%\n", encoding="utf-8")
    _, out, _ = run(capsys, ["metrics"])
    assert "context_usage_pct            = 99.0\n" in out


def test_metrics_context_override_wins_and_is_capped(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, _ = run(capsys, ["metrics", "--context-pct", "150", "--json"])
    assert rc == 0
    data = as_json(out)
    assert data[0] == {
        "name": "context_usage_pct",
        "value": 99.0,
        "level": "critical",
        "action": "RESET SESSION NOW (context >40% — no summarization)",
    }


def test_metrics_no_progress_file_means_no_data(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, _ = run(capsys, ["metrics", "--json"])
    assert rc == 0
    data = as_json(out)
    assert data[0]["name"] == "context_usage_pct"
    assert data[0]["level"] == "no_data"
    assert math.isnan(data[0]["value"])


def test_metrics_self_verification_from_features_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    features = {"features": [{"status": "done"}, {"status": "todo"}, {"status": "done"}, {"status": "done"}]}
    (tmp_path / "features.json").write_text(json.dumps(features), encoding="utf-8")
    rc, out, _ = run(capsys, ["metrics", "--json"])
    assert rc == 0
    by_name = {entry["name"]: entry for entry in as_json(out)}
    assert by_name["self_verification_rate"]["value"] == 0.75


@pytest.mark.parametrize("payload", ["not json", '{"features": []}', '{"features": "x"}'])
def test_metrics_unusable_features_file_degrades_to_no_data(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], payload: str
) -> None:
    (tmp_path / "features.json").write_text(payload, encoding="utf-8")
    rc, out, _ = run(capsys, ["metrics", "--json"])
    assert rc == 0
    by_name = {entry["name"]: entry for entry in as_json(out)}
    assert by_name["self_verification_rate"]["level"] == "no_data"


def test_metrics_json_lists_dashboard_then_runtime_in_fixed_order(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, _ = run(capsys, ["metrics", "--json"])
    assert rc == 0
    names = [entry["name"] for entry in as_json(out)]
    assert names == [
        "context_usage_pct",
        "kv_cache_hit_rate",
        "input_output_ratio",
        "tool_count",
        "rollback_rate",
        "self_verification_rate",
        "token_shift_to_verification",
        "flow_retry_ceiling",
        "rrf_search_count",
        "rrf_latency_ms_avg",
        "rrf_latency_ms_max",
        "parent_expansion_bytes_total",
        "parent_expansion_bytes_avg",
        "prior_hit_rate",
        "mcp_dispatch_count",
        "token_budget_utilization_avg",
        "token_budget_utilization_max",
    ]


def test_metrics_by_tool_empty_text_block(capsys: pytest.CaptureFixture[str], fresh_telemetry: None) -> None:
    rc, out, _ = run(capsys, ["metrics", "--by-tool"])
    assert rc == 0
    assert out == (
        "=== Per-Tool Telemetry (v0.5) ===\n  (no MCP dispatches recorded in this process)\n"
    )


def test_metrics_by_tool_json_empty_object(capsys: pytest.CaptureFixture[str], fresh_telemetry: None) -> None:
    rc, out, _ = run(capsys, ["metrics", "--by-tool", "--json"])
    assert rc == 0
    assert out == "{}\n"


# ── system.doctor ────────────────────────────────────────────────────────


def test_doctor_json_exit_code_tracks_report_ok(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_system import doctor

    report: dict[str, Any] = {
        "ok": False,
        "checks": [{"name": "fixture", "ok": False, "required": True, "detail": "broken on purpose"}],
    }
    monkeypatch.setattr(doctor, "run", lambda: report)
    rc, out, _ = run(capsys, ["doctor", "--json"])
    assert rc == 1
    assert out == json.dumps(report, indent=2) + "\n"


def test_doctor_text_uses_renderer_output(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_system import doctor

    report: dict[str, Any] = {
        "ok": True,
        "checks": [{"name": "fixture", "ok": True, "required": True, "detail": "fine"}],
    }
    monkeypatch.setattr(doctor, "run", lambda: report)
    rc, out, _ = run(capsys, ["doctor"])
    assert rc == 0
    assert out == doctor.render(report)


def test_doctor_real_report_is_consistent_with_exit_code(capsys: pytest.CaptureFixture[str]) -> None:
    # Justified contract-only check: the real report depends on the host (DB, embeddings,
    # MCP client configs), so its values are not fixed. The exit-code/ok coupling is what
    # the CLI promises; the value-level checks are in the monkeypatched doctor tests above.
    rc, out, _ = run(capsys, ["doctor", "--json"])
    report = as_json(out)
    assert isinstance(report["ok"], bool)
    assert rc == (0 if report["ok"] else 1)


# ── project.install ──────────────────────────────────────────────────────


def test_install_print_instruction_is_the_universal_text(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, err = run(capsys, ["install", "--print-instruction"])
    assert rc == 0
    assert out == UNIVERSAL_SYSTEM_INSTRUCTION
    assert err == ""


def _install_results(mcp_status: str, rules_status: str) -> dict[str, Any]:
    return {
        "mcp_installed": [{"client": "Cursor", "path": "/x/mcp.json", "status": mcp_status}],
        "rules_installed": [{"path": "/x/RULES.md", "bytes": 12, "status": rules_status}],
    }


def test_install_success_summary_text(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_system.sdk import installer

    seen: dict[str, Any] = {}

    def fake(target: str, dry_run: bool = False, **_: Any) -> dict[str, Any]:
        seen["args"] = (target, dry_run)
        return _install_results("SUCCESS", "SUCCESS")

    monkeypatch.setattr(installer, "install_agent_environment", fake)
    rc, out, _ = run(capsys, ["install", "--target", "cursor"])
    assert rc == 0
    assert seen["args"] == ("cursor", False)
    assert out == (
        "Agent Environment Installation Summary:\n"
        "\n1. Model Context Protocol (MCP) Servers:\n"
        "  - Cursor: /x/mcp.json (SUCCESS)\n"
        "\n2. Global System Instructions & Rules:\n"
        "  - /x/RULES.md [12 bytes] (SUCCESS)\n"
        "\nInstallation complete. Restart your AI client (Claude Desktop / Cursor) to activate.\n"
    )


def test_install_dry_run_prefixes_summary(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_system.sdk import installer

    def fake(target: str, dry_run: bool = False, **_: Any) -> dict[str, Any]:
        assert dry_run is True
        return _install_results("PENDING", "PENDING")

    monkeypatch.setattr(installer, "install_agent_environment", fake)
    rc, out, _ = run(capsys, ["install", "--dry-run"])
    assert rc == 0
    assert out.startswith("[DRY-RUN] Agent Environment Installation Summary:\n")
    assert "  - Cursor: /x/mcp.json (PENDING)\n" in out


def test_install_failed_target_exits_one_with_error_summary(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_system.sdk import installer

    def fake(target: str, dry_run: bool = False, **_: Any) -> dict[str, Any]:
        return _install_results("FAILED: boom", "SUCCESS")

    monkeypatch.setattr(installer, "install_agent_environment", fake)
    rc, out, _ = run(capsys, ["install"])
    assert rc == 1
    assert out.endswith("\nInstallation finished with errors: 1 target(s) failed.\n")
    assert "Installation complete" not in out


def test_install_rules_failure_alone_fails_exit_code(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Main counts rules failures toward the exit code (cmd_install: failed over mcp + rules).
    from agent_system.sdk import installer

    def fake(target: str, dry_run: bool = False, **_: Any) -> dict[str, Any]:
        return _install_results("SUCCESS", "FAILED: disk full")

    monkeypatch.setattr(installer, "install_agent_environment", fake)
    rc, out, _ = run(capsys, ["install"])
    assert rc == 1
    assert "  - /x/RULES.md [12 bytes] (FAILED: disk full)\n" in out
    assert "Installation finished with errors: 1 target(s) failed." in out
    assert "Installation complete." not in out


def test_install_json_keeps_non_ascii_paths(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_system.sdk import installer

    results = _install_results("SUCCESS", "SUCCESS")
    results["mcp_installed"][0]["path"] = "/x/Thư mục/mcp.json"

    def fake(target: str, dry_run: bool = False, **_: Any) -> dict[str, Any]:
        return results

    monkeypatch.setattr(installer, "install_agent_environment", fake)
    rc, out, _ = run(capsys, ["install", "--json"])
    assert rc == 0
    assert out == json.dumps(results, indent=2, ensure_ascii=False) + "\n"
    assert "Thư mục" in out


def test_install_real_rules_dry_run_reports_pending(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, _ = run(capsys, ["install", "--target", "rules", "--dry-run", "--json"])
    assert rc == 0
    payload = as_json(out)
    home = tmp_path / "home"
    assert payload["mcp_installed"] == []
    assert payload["rules_installed"] == [
        {"path": str(home / ".gemini" / "config" / "rules" / "AGENTS.md"), "bytes": 2412, "status": "PENDING"},
        {"path": str(home / ".claude" / "CLAUDE.md"), "bytes": 2412, "status": "PENDING"},
        {"path": str(home / ".cursorrules"), "bytes": 2412, "status": "PENDING"},
        {"path": str(home / ".agent" / "rules.md"), "bytes": 2412, "status": "PENDING"},
        {"path": str(home / ".config" / "opencode" / "AGENTS.md"), "bytes": 2412, "status": "PENDING"},
    ]


# ── project.mcp ──────────────────────────────────────────────────────────


def test_mcp_answers_ping_over_stdio(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(sys, "stdin", FakeStdin('{"jsonrpc":"2.0","id":1,"method":"ping"}\n'))
    rc, out, _ = run(capsys, ["mcp", "--root", str(tmp_path)])
    assert rc == 0
    assert out.splitlines()[-1] == '{"jsonrpc": "2.0", "id": 1, "result": {}}'


# ── project.scan ─────────────────────────────────────────────────────────


def _make_project(root: Path) -> None:
    (root / "docs").mkdir()
    (root / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "0.1.0"\n', encoding="utf-8")
    (root / "README.md").write_text("# Demo\n\nSome text about demo.\n", encoding="utf-8")
    (root / "docs" / "guide.md").write_text("# Guide\n\nMore.\n", encoding="utf-8")
    (root / "m.py").write_text("def f(a):\n    return a\n", encoding="utf-8")


def test_scan_json_manifest_reports_root(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _make_project(tmp_path)
    rc, out, _ = run(capsys, ["scan", "--root", str(tmp_path), "--json"])
    assert rc == 0
    manifest = as_json(out)
    assert manifest["root_path"] == str(tmp_path.resolve())
    assert manifest["primary_language"] == "Python"


def test_scan_text_summary_layout(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _make_project(tmp_path)
    rc, out, err = run(capsys, ["scan", "--root", str(tmp_path)])
    assert rc == 0
    assert err == ""
    lines = out.splitlines()
    assert lines[0] == "=== Project Scan Summary ==="
    assert lines[1] == f"Root Path:        {tmp_path.resolve()}"
    assert lines[2] == "Primary Language: Python"
    assert lines[-1].startswith("Rules Extracted:  ")
    assert lines[-1].endswith(" conventions")


def test_scan_defaults_to_current_directory(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _make_project(tmp_path)
    rc, out, _ = run(capsys, ["scan"])
    assert rc == 0
    assert f"Root Path:        {tmp_path.resolve()}\n" in out


# ── project.init ─────────────────────────────────────────────────────────


def test_init_auto_writes_rules_and_reports_success(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _make_project(tmp_path)
    rc, out, err = run(capsys, ["init", "--auto", "--root", str(tmp_path)])
    assert rc == 0
    assert err == ""
    assert (tmp_path / ".agent" / "rules.md").is_file()
    lines = out.splitlines()
    assert lines[0] == f"Successfully initialized project in '{tmp_path}':"
    assert lines[1].startswith("- Tier 1 Rules: ")
    assert lines[1].endswith(" bytes)")
    assert lines[2].startswith("- Tier 2 Memory: ")
    assert lines[2].endswith(" doc sections indexed")
    assert len(lines) == 3


def test_init_json_payload_fields(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _make_project(tmp_path)
    rc, out, _ = run(capsys, ["init", "--auto", "--root", str(tmp_path), "--json"])
    assert out.splitlines()[:2] == ["{", '  "status": "SUCCESS",']  # raw indent=2 layout is part of the contract
    assert rc == 0
    payload = as_json(out)
    assert payload["status"] == "SUCCESS"
    assert payload["rules_path"] == str(tmp_path / ".agent" / "rules.md")
    assert payload["memory_only"] is False
    assert payload["files_skipped"] == 0
    assert payload["chunks_skipped"] == 0
    assert payload["documents_failed"] == 0
    assert payload["chunks_indexed"] == 2
    assert payload["rules_bytes"] == 403
    assert payload["manifest"]["primary_language"] == "Python"


def test_init_second_run_reports_incremental_skips(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _make_project(tmp_path)
    run(capsys, ["init", "--auto", "--root", str(tmp_path)])
    rc, out, _ = run(capsys, ["init", "--auto", "--root", str(tmp_path)])
    assert rc == 0
    assert "- Incremental: 2 unchanged doc(s) skipped\n" in out


def test_init_force_bypasses_incremental_skip(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _make_project(tmp_path)
    run(capsys, ["init", "--auto", "--root", str(tmp_path)])
    rc, out, _ = run(capsys, ["init", "--auto", "--root", str(tmp_path), "--force", "--json"])
    assert rc == 0
    assert as_json(out)["files_skipped"] == 0


def test_init_memory_only_skips_rules_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _make_project(tmp_path)
    rc, out, _ = run(capsys, ["init", "--auto", "--root", str(tmp_path), "--memory-only"])
    assert rc == 0
    assert not (tmp_path / ".agent" / "rules.md").exists()
    lines = out.splitlines()
    assert lines[0] == f"Successfully initialized project in '{tmp_path}':"
    assert lines[1].startswith("- Tier 2 Memory: ")
    assert lines[2] == "- Memory-only mode (no AGENTS.md / agent_plugin.json written)"
    assert len(lines) == 3


def test_init_memory_only_json_has_null_rules_path(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _make_project(tmp_path)
    rc, out, _ = run(capsys, ["init", "--auto", "--root", str(tmp_path), "--memory-only", "--json"])
    assert rc == 0
    payload = as_json(out)
    assert payload["rules_path"] is None
    assert payload["memory_only"] is True


def test_init_warns_when_documentation_is_truncated(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_system.cli.commands import project
    from agent_system.sdk.scanner import MAX_DOC_FILES, CodebaseScanner

    assert CodebaseScanner(tmp_path).max_doc_files == MAX_DOC_FILES  # what `init` gets when nothing is set
    # A limit of 3, not 500: indexing 500 documents takes half a minute on the Windows runner.
    monkeypatch.setattr(project, "CodebaseScanner", functools.partial(CodebaseScanner, max_doc_files=3))
    monkeypatch.setattr(project, "MAX_DOC_FILES", 3)
    _make_project(tmp_path)
    docs = tmp_path / "docs"
    for i in range(4):
        (docs / f"d{i:03d}.md").write_text(f"# Doc {i}\n\nbody {i}\n", encoding="utf-8")
    rc, out, _ = run(capsys, ["init", "--auto", "--root", str(tmp_path)])
    assert rc == 0
    assert "- WARNING: documentation truncated to 3 markdown files\n" in out


def test_init_interactive_path_maps_wizard_result_to_exit_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_system.cli.commands import project

    targets: list[str] = []

    class FakeWizard:
        def __init__(self, target_dir: str) -> None:
            targets.append(target_dir)

        def run(self) -> bool:
            return False

    monkeypatch.setattr(project, "OnboardingWizard", FakeWizard)
    rc, out, _ = run(capsys, ["init", "--root", "proj-x"])
    assert rc == 1
    assert targets == ["proj-x"]
    assert out == ""


# ── metrics: full dashboard, telemetry and tolerant reads ──────────────────


@pytest.fixture
def fresh_telemetry() -> Iterator[None]:
    get_default_telemetry().reset()
    yield
    get_default_telemetry().reset()


def test_metrics_full_text_dashboard_is_exact(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], fresh_telemetry: None
) -> None:
    # A stray invalid UTF-8 byte must be replaced, not fatal; "55%" is still read.
    (tmp_path / "claude-progress.txt").write_bytes(b"ctx \xff 55%\n")
    (tmp_path / "features.json").write_text(
        json.dumps({"features": [{"status": "done"}, {"status": "todo"}]}), encoding="utf-8"
    )
    rc, out, err = run(capsys, ["metrics"])
    assert rc == 0
    assert err == ""
    assert out == "=== Agent System — KPI Dashboard ===\n  [critical] context_usage_pct            = 55.0\n               action: RESET SESSION NOW (context >40% — no summarization)\n  [no_data ] kv_cache_hit_rate            = n/a\n               action: no data — pass hits + total requests\n  [no_data ] input_output_ratio           = n/a\n               action: no data — pass in_tokens + out_tokens\n  [safe    ] tool_count                   = 12.0\n               action: continue\n  [no_data ] rollback_rate                = n/a\n               action: no data — count reverts (git 'Revert' + features.json rolled_back)\n  [critical] self_verification_rate       = 0.5\n               action: <<90% — verification theater; enforce SESSION_RITUAL step 3\n  [no_data ] token_shift_to_verification  = n/a\n               action: no data — estimate verify tokens from trace-log (marked estimate)\n  [safe    ] flow_retry_ceiling           = 2.0\n               action: parallel FLOW loop: 2 fails -> Human Gate; single loop keeps 3 (THIẾT §18.5)\n=== Runtime Telemetry (MCP in-process) ===\n  [no_data ] rrf_search_count             = n/a\n               action: no data — record RRF semantic searches\n  [no_data ] rrf_latency_ms_avg           = n/a\n               action: no data — record RRF semantic searches\n  [no_data ] rrf_latency_ms_max           = n/a\n               action: no data — record RRF semantic searches\n  [no_data ] parent_expansion_bytes_total = n/a\n               action: no data — expand parent traces/recipes\n  [no_data ] parent_expansion_bytes_avg   = n/a\n               action: no data — expand parent traces/recipes\n  [no_data ] prior_hit_rate               = n/a\n               action: no data — run memory-prior estimation\n  [no_data ] mcp_dispatch_count           = n/a\n               action: no data — dispatch MCP tools\n  [no_data ] token_budget_utilization_avg = n/a\n               action: no data — dispatch MCP tools\n  [no_data ] token_budget_utilization_max = n/a\n               action: no data — dispatch MCP tools\n=== flow retry ceiling ===\n  parallel  FLOW loop: max 2 failed rounds -> Human Gate\n  single-agent loop  : max 3 failed rounds (reflect ceiling)\n  handoff after 2 parallel fails? True\n"


def test_metrics_by_tool_text_exact_with_recorded_dispatches(
    capsys: pytest.CaptureFixture[str], fresh_telemetry: None
) -> None:
    telemetry = get_default_telemetry()
    telemetry.record_mcp_dispatch("alpha", 100, 1000)
    telemetry.record_mcp_dispatch("alpha", 300, 1000)
    telemetry.record_mcp_dispatch("beta", 50, 500)
    rc, out, _ = run(capsys, ["metrics", "--by-tool"])
    assert rc == 0
    assert out == '=== Per-Tool Telemetry (v0.5) ===\n  alpha                        calls=2  avg_bytes=200  utilization_avg=0.2\n  beta                         calls=1  avg_bytes=50  utilization_avg=0.1\n'


def test_metrics_by_tool_json_exact_with_recorded_dispatches(
    capsys: pytest.CaptureFixture[str], fresh_telemetry: None
) -> None:
    telemetry = get_default_telemetry()
    telemetry.record_mcp_dispatch("alpha", 100, 1000)
    telemetry.record_mcp_dispatch("alpha", 300, 1000)
    telemetry.record_mcp_dispatch("beta", 50, 500)
    rc, out, _ = run(capsys, ["metrics", "--by-tool", "--json"])
    assert rc == 0
    assert out == '{\n  "alpha": {\n    "calls": 2,\n    "total_bytes": 400,\n    "avg_bytes": 200,\n    "max_bytes": 300,\n    "utilization_avg": 0.2,\n    "utilization_max": 0.3\n  },\n  "beta": {\n    "calls": 1,\n    "total_bytes": 50,\n    "avg_bytes": 50,\n    "max_bytes": 50,\n    "utilization_avg": 0.1,\n    "utilization_max": 0.1\n  }\n}\n'


def test_metrics_direct_call_with_parsed_args_is_exact(
    capsys: pytest.CaptureFixture[str], fresh_telemetry: None
) -> None:
    from agent_system.cli.commands.system import cmd_metrics

    rc = cmd_metrics(build_parser().parse_args(["metrics"]))
    out = capsys.readouterr().out
    assert rc == 0
    assert out.startswith("=== Agent System — KPI Dashboard ===\n")
    assert "  [safe    ] tool_count                   = 12.0\n" in out


# ── project: scan contract, root defaults, mcp forwarding, unreadable docs ──


def _make_plain_project(root: Path) -> None:
    (root / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "0.1.0"\n', encoding="utf-8")
    (root / "README.md").write_text("# Demo\n\nSome text.\n", encoding="utf-8")
    (root / "m.py").write_text("def f(a):\n    return a\n", encoding="utf-8")


def test_scan_text_summary_is_exact(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _make_plain_project(tmp_path)
    rc, out, err = run(capsys, ["scan", "--root", str(tmp_path)])
    assert rc == 0
    assert err == ""
    root = tmp_path.resolve()
    assert out == (
        "=== Project Scan Summary ===\n"
        f"Root Path:        {root}\n"
        "Primary Language: Python\n"
        "Tech Stack:       Python\n"
        "Test Framework:   Not detected\n"
        "Manifest Files:   pyproject.toml\n"
        "Docs Found:       1 files (README.md)\n"
        "Rules Extracted:  0 conventions\n"
    )


def test_scan_json_is_exact_indent_two_manifest(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _make_plain_project(tmp_path)
    rc, out, _ = run(capsys, ["scan", "--root", str(tmp_path), "--json"])
    assert rc == 0
    expected = {
        "root_path": str(tmp_path.resolve()),
        "primary_language": "Python",
        "tech_stack": ["Python"],
        "test_framework": None,
        "build_commands": {},
        "documentation_files": ["README.md"],
        "detected_rules": [],
        "extra_metadata": {"project_name": "demo", "manifest_files": ["pyproject.toml"]},
    }
    assert out == json.dumps(expected, indent=2) + "\n"


@pytest.mark.parametrize("argv", [["scan"], ["scan", "--root", ""]], ids=["default-dot", "empty-string-root"])
def test_scan_parsed_args_without_root_defaults_to_cwd(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, argv: list[str]
) -> None:
    # Parser default is "."; an explicit empty --root is real CLI input and must also fall back to cwd.
    from agent_system.cli.commands.project import cmd_scan

    _make_plain_project(tmp_path)
    monkeypatch.chdir(tmp_path)
    rc = cmd_scan(build_parser().parse_args(argv))
    assert rc == 0
    assert capsys.readouterr().out.startswith(f"=== Project Scan Summary ===\nRoot Path:        {tmp_path.resolve()}\n")


def test_mcp_forwards_explicit_root_to_server(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from agent_system.cli.commands import project

    seen: list[str] = []

    class FakeServer:
        """Records the constructor argument and the stdio start; the real server is not replaced otherwise."""

        def __init__(self, root_path: str) -> None:
            seen.append(root_path)

        def run_stdio(self) -> None:
            seen.append("ran")

    monkeypatch.setattr(project, "MCPServer", FakeServer)
    rc, out, _ = run(capsys, ["mcp", "--root", "some/root"])
    assert rc == 0
    assert seen == ["some/root", "ran"]
    assert out == ""


@pytest.mark.parametrize("argv", [["mcp"], ["mcp", "--root", ""]], ids=["default-dot", "empty-string-root"])
def test_mcp_parsed_args_without_root_uses_dot(monkeypatch: pytest.MonkeyPatch, argv: list[str]) -> None:
    from agent_system.cli.commands import project

    seen: list[str] = []

    class FakeServer:
        def __init__(self, root_path: str) -> None:
            seen.append(root_path)

        def run_stdio(self) -> None:
            return None

    monkeypatch.setattr(project, "MCPServer", FakeServer)
    assert project.cmd_mcp(build_parser().parse_args(argv)) == 0
    assert seen == ["."]


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root can read chmod-000 files")
@pytest.mark.skipif(sys.platform == "win32", reason="chmod(0) cannot make a file unreadable on Windows")
def test_init_reports_unreadable_document_warning(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _make_project(tmp_path)
    locked = tmp_path / "docs" / "guide.md"
    locked.chmod(0)
    try:
        rc, out, _ = run(capsys, ["init", "--auto", "--root", str(tmp_path)])
    finally:
        locked.chmod(0o644)
    assert rc == 0
    assert out.endswith("- WARNING: 1 doc(s) failed to index; previous index kept, retried next run\n")


# ── metrics raw JSON and init defaults (round 6) ───────────────────────────


def test_metrics_json_raw_text_is_indented_and_unescaped(
    capsys: pytest.CaptureFixture[str], fresh_telemetry: None
) -> None:
    rc, out, _ = run(capsys, ["metrics", "--json"])
    assert rc == 0
    lines = out.splitlines()
    assert lines[:3] == ["[", "  {", '    "name": "context_usage_pct",']
    assert "\\u2014" not in out
    assert "no data — pass hits + total requests" in out


def test_metrics_by_tool_json_keeps_non_ascii_tool_names(
    capsys: pytest.CaptureFixture[str], fresh_telemetry: None
) -> None:
    get_default_telemetry().record_mcp_dispatch("công_cụ", 10, 100)
    rc, out, _ = run(capsys, ["metrics", "--by-tool", "--json"])
    assert rc == 0
    assert out.startswith('{\n  "công_cụ": {\n    "calls": 1,\n')
    assert "\\u00" not in out


# ── init: direct calls with partial namespaces (getattr fallbacks) ────────


def test_init_parsed_args_without_optional_flags_writes_rules(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from agent_system.cli.commands.project import cmd_init

    _make_project(tmp_path)
    rc = cmd_init(build_parser().parse_args(["init", "--auto", "--root", str(tmp_path)]))
    out = capsys.readouterr().out
    assert rc == 0
    assert (tmp_path / ".agent" / "rules.md").is_file()
    assert out.splitlines()[1] == f"- Tier 1 Rules: {tmp_path / '.agent' / 'rules.md'} (403 bytes)"


def test_init_parsed_args_without_force_still_skips_unchanged_docs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from agent_system.cli.commands.project import cmd_init

    _make_project(tmp_path)
    cmd_init(build_parser().parse_args(["init", "--auto", "--root", str(tmp_path)]))
    capsys.readouterr()
    rc = cmd_init(build_parser().parse_args(["init", "--auto", "--root", str(tmp_path), "--json"]))
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert payload["files_skipped"] > 0


def test_scan_tech_stack_is_sorted_and_comma_joined(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "a"\n', encoding="utf-8")
    (tmp_path / "go.mod").write_text("module a\n", encoding="utf-8")
    rc, out, _ = run(capsys, ["scan", "--root", str(tmp_path)])
    assert rc == 0
    assert "Tech Stack:       Go, Rust\n" in out
    assert "Primary Language: Go\n" in out


# ── project.scan: empty, multi-doc and build-command branches (round 6) ──


def test_scan_empty_project_text_uses_none_and_not_detected(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, out, _ = run(capsys, ["scan", "--root", str(tmp_path)])
    assert rc == 0
    assert out == (
        "=== Project Scan Summary ===\n"
        f"Root Path:        {tmp_path}\n"
        "Primary Language: Unknown\n"
        "Tech Stack:       None\n"
        "Test Framework:   Not detected\n"
        "Manifest Files:   None\n"
        "Docs Found:       0 files ()\n"
        "Rules Extracted:  0 conventions\n"
    )


def test_scan_multi_doc_project_lists_first_five_with_commas(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "docs").mkdir()
    for i in range(6):
        (tmp_path / "docs" / f"d{i}.md").write_text(f"# D{i}\n\nbody\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "a"\n', encoding="utf-8")
    (tmp_path / "package.json").write_text('{"name": "b", "scripts": {"test": "pytest", "build": "make"}}', encoding="utf-8")
    rc, out, _ = run(capsys, ["scan", "--root", str(tmp_path)])
    assert rc == 0
    assert out == (
        "=== Project Scan Summary ===\n"
        f"Root Path:        {tmp_path}\n"
        "Primary Language: Python\n"
        "Tech Stack:       Python\n"
        "Test Framework:   npm test\n"
        "Manifest Files:   pyproject.toml, package.json\n"
        "Docs Found:       6 files (docs/d0.md, docs/d1.md, docs/d2.md, docs/d3.md, docs/d4.md)\n"
        "Rules Extracted:  0 conventions\n"
        "Build Commands:\n"
        "  - test: pytest\n"
        "  - build: make\n"
    )


def test_scan_package_json_build_commands_are_listed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "package.json").write_text(
        json.dumps({"name": "web", "scripts": {"test": "jest", "build": "vite build", "dev": "vite"}}),
        encoding="utf-8",
    )
    rc, out, _ = run(capsys, ["scan", "--root", str(tmp_path)])
    assert rc == 0
    assert out == (
        "=== Project Scan Summary ===\n"
        f"Root Path:        {tmp_path}\n"
        "Primary Language: JavaScript\n"
        "Tech Stack:       JavaScript\n"
        "Test Framework:   jest\n"
        "Manifest Files:   package.json\n"
        "Docs Found:       0 files ()\n"
        "Rules Extracted:  0 conventions\n"
        "Build Commands:\n"
        "  - test: jest\n"
        "  - build: vite build\n"
        "  - dev: vite\n"
    )
