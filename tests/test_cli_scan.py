"""Tests for CLI scan command and init --auto in agent_system.cli.main."""
import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest


def test_cli_scan_json_output():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmppath = Path(tmpdir)
        # Create a Python repo structure
        (tmppath / "pyproject.toml").write_text('[project]\nname = "cli_demo"\ndependencies = ["fastapi"]')
        (tmppath / "README.md").write_text("# Demo Project\n\n## Rules\n- Always test before push")

        cmd = [
            sys.executable,
            "-m",
            "agent_system.cli.main",
            "scan",
            "--root",
            str(tmppath),
            "--json",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        assert res.returncode == 0
        data = json.loads(res.stdout)
        assert data["primary_language"] == "Python"
        assert "fastapi" in [s.lower() for s in data["tech_stack"]]
        assert "README.md" in data["documentation_files"]


def test_cli_scan_human_readable_output():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmppath = Path(tmpdir)
        (tmppath / "package.json").write_text('{"name": "web", "scripts": {"test": "vitest"}}')

        cmd = [
            sys.executable,
            "-m",
            "agent_system.cli.main",
            "scan",
            "--root",
            str(tmppath),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        assert res.returncode == 0
        assert "Project Scan Summary" in res.stdout
        assert "TypeScript" in res.stdout or "JavaScript" in res.stdout


def test_cli_init_auto_non_interactive(monkeypatch):
    monkeypatch.delenv("AGENT_SYSTEM_DB_DIR")  # workspace default, not the env override
    with tempfile.TemporaryDirectory() as tmpdir:
        tmppath = Path(tmpdir)
        (tmppath / "pyproject.toml").write_text('[project]\nname = "auto_svc"\n')
        (tmppath / "README.md").write_text("# Auto Service\n\n## Guide\nRun with python main.py")

        cmd = [
            sys.executable,
            "-m",
            "agent_system.cli.main",
            "init",
            "--auto",
            "--root",
            str(tmppath),
        ]
        # Run with closed stdin to guarantee no prompt blocking
        res = subprocess.run(cmd, capture_output=True, text=True, input="")
        assert res.returncode == 0
        assert (tmppath / ".agent" / "rules.md").is_file()
        assert (tmppath / "agent_plugin.json").is_file()
        assert (tmppath / "AGENTS.md").exists()
        assert (tmppath / ".agent" / "memory.db").exists()


def _unreadable_readme_project(base: Path) -> Path:
    """Project whose README.md is real but unreadable (S7), next to a readable docs/guide.md."""
    root = base / "proj"
    (root / "docs").mkdir(parents=True)
    (root / "pyproject.toml").write_text('[project]\nname = "s7_demo"\n', encoding="utf-8")
    (root / "docs" / "guide.md").write_text("# Guide\n\nHello.\n", encoding="utf-8")
    (root / "README.md").write_text("# Demo\n", encoding="utf-8")
    (root / "README.md").chmod(0)
    return root


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="chmod 000 is not enforced on Windows or for root")
def test_cli_init_auto_reports_unreadable_document_in_text_and_json(tmp_path, monkeypatch, capsys):
    from agent_system.cli.commands.project import cmd_init

    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path / "db"))
    # Separate projects: a second run in one tree would pick up the generated AGENTS.md symlink.
    text_root = _unreadable_readme_project(tmp_path / "text")
    json_root = _unreadable_readme_project(tmp_path / "json")
    try:
        assert cmd_init(argparse.Namespace(root=str(text_root), target_dir=None, auto=True,
                                           memory_only=False, force=False, json=False)) == 0
        text = capsys.readouterr().out
        assert "- WARNING: 1 doc(s) failed to index; previous index kept, retried next run" in text
        assert "- Tier 2 Memory: 1 doc sections indexed" in text

        assert cmd_init(argparse.Namespace(root=str(json_root), target_dir=None, auto=True,
                                           memory_only=False, force=False, json=True)) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["documents_failed"] == 1
        assert payload["chunks_indexed"] == 1
    finally:
        (text_root / "README.md").chmod(0o644)
        (json_root / "README.md").chmod(0o644)
