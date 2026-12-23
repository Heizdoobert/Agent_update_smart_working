"""Locale-default encoding killers for sdk.installer and sdk.wizard (mutation round 5, class B).

Mutants that drop ``encoding="utf-8"`` from open/read_text/write_text are only
observable when the locale default is not UTF-8. The fixture switches LC_CTYPE to
"C" in-process (same approach as tests/test_ingestion_killers_r4.py), so
``open()`` falls back to ASCII. Every file holding non-ASCII text is then written
and read through the code under test; the original code passes, a mutant raises.
"""

from __future__ import annotations

import codecs
import io
import json
import locale
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from agent_system.sdk.installer import (
    inject_mcp_config,
    inject_opencode_mcp_json,
    write_hermes_mcp_yaml,
    write_managed_block,
)
from agent_system.sdk.wizard import OnboardingWizard


@pytest.fixture
def c_ctype_locale() -> Iterator[None]:
    """Run the test with LC_CTYPE=C so locale.getencoding() is ASCII; restore the saved locale afterwards."""
    if sys.flags.utf8_mode:
        pytest.skip("-X utf8 / PYTHONUTF8=1 forces UTF-8 regardless of LC_CTYPE; locale default cannot be exercised")
    saved = locale.setlocale(locale.LC_CTYPE)
    locale.setlocale(locale.LC_CTYPE, "C")
    try:
        name = codecs.lookup(locale.getencoding()).name
        if sys.platform == "win32" and name == "utf-8":
            pytest.skip("the ANSI code page is UTF-8, and setlocale cannot change it on Windows")
        # Windows keeps the ANSI code page (cp1252 on CI) whatever LC_CTYPE says: still a non-UTF-8 default
        assert name == "ascii" or sys.platform == "win32", "setlocale C did not make the default ASCII"
        yield
    finally:
        locale.setlocale(locale.LC_CTYPE, saved)


def _bytes(text: str) -> bytes:
    return text.encode("utf-8")


def _read(path: Path) -> str:
    return path.read_bytes().decode("utf-8")


def test_managed_block_appends_non_ascii_next_to_user_text(tmp_path: Path, c_ctype_locale: None) -> None:
    path = tmp_path / "AGENTS.md"
    path.write_bytes(_bytes("Quy tắc của tôi: ệ ầ ü\n"))
    write_managed_block(path, "Block: ệ ầ ü")
    assert path.read_bytes() == _bytes(
        "Quy tắc của tôi: ệ ầ ü\n\n<!-- agent-system:begin -->\nBlock: ệ ầ ü\n<!-- agent-system:end -->\n"
    )


def test_managed_block_replaces_existing_block_keeping_non_ascii_tail(tmp_path: Path, c_ctype_locale: None) -> None:
    path = tmp_path / "CLAUDE.md"
    path.write_bytes(_bytes("đầu ü\n<!-- agent-system:begin -->\nold\n<!-- agent-system:end -->\nđuôi ệ\n"))
    write_managed_block(path, "NEW ệ")
    assert path.read_bytes() == _bytes(
        "đầu ü\n<!-- agent-system:begin -->\nNEW ệ\n<!-- agent-system:end -->\nđuôi ệ\n"
    )


def test_hermes_yaml_appends_entry_after_non_ascii_comment(tmp_path: Path, c_ctype_locale: None) -> None:
    path = tmp_path / "config.yaml"
    path.write_bytes(_bytes("# cấu hình ệ\nmcp_servers:\n  other:\n    command: x\n"))
    write_hermes_mcp_yaml(path, "/abs/cmd", ["mcp"])
    assert path.read_bytes() == _bytes(
        '# cấu hình ệ\nmcp_servers:\n  other:\n    command: x\n  agent-system:\n    command: /abs/cmd\n    args: ["mcp"]\n'
    )


def test_hermes_yaml_replaces_entry_keeping_non_ascii_siblings(tmp_path: Path, c_ctype_locale: None) -> None:
    path = tmp_path / "config.yaml"
    path.write_bytes(_bytes("# ệ\nmcp_servers:\n  agent-system:\n    command: old\n  other:\n    command: ü\n"))
    write_hermes_mcp_yaml(path, "/abs/cmd", ["mcp"])
    assert path.read_bytes() == _bytes(
        '# ệ\nmcp_servers:\n  agent-system:\n    command: /abs/cmd\n    args: ["mcp"]\n  other:\n    command: ü\n'
    )


def test_hermes_yaml_new_file_is_written_as_utf8_ascii_safe(tmp_path: Path, c_ctype_locale: None) -> None:
    path = tmp_path / "new" / "config.yaml"
    write_hermes_mcp_yaml(path, "/abs/cmd", ["mcp"])
    assert _read(path) == 'mcp_servers:\n  agent-system:\n    command: /abs/cmd\n    args: ["mcp"]\n'


def test_mcp_json_keeps_non_ascii_values_written_by_original(tmp_path: Path, c_ctype_locale: None) -> None:
    path = tmp_path / "mcp.json"
    path.write_bytes(_bytes(json.dumps({"mcpServers": {"other": {"command": "ệ ầ ü"}}}, ensure_ascii=False)))
    inject_mcp_config(path)
    data = json.loads(_read(path))
    assert data["mcpServers"]["other"] == {"command": "ệ ầ ü"}
    assert "agent-system" in data["mcpServers"]
    assert '"command": "ệ ầ ü"' in _read(path)


def test_opencode_json_keeps_non_ascii_values_written_by_original(tmp_path: Path, c_ctype_locale: None) -> None:
    path = tmp_path / "opencode.json"
    path.write_bytes(_bytes(json.dumps({"theme": "ệ", "mcp": {"servers": {"other": {"note": "ü"}}}}, ensure_ascii=False)))
    inject_opencode_mcp_json(path, "/abs/cmd", ["mcp"])
    text = _read(path)
    assert '"theme": "ệ"' in text
    assert '"note": "ü"' in text
    assert json.loads(text)["mcp"]["servers"]["agent-system"] == {"type": "local", "command": ["/abs/cmd", "mcp"]}


def test_wizard_writes_non_ascii_rules_and_plugin_exactly(tmp_path: Path, c_ctype_locale: None) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    stdin = io.StringIO("đề_án\nQuy tắc: ệ ầ ü\nact_a\ncrit_x\n")
    wiz = OnboardingWizard(target_dir=project, stdin=stdin, stdout=io.StringIO())
    assert wiz.run() is True
    assert (project / ".agent" / "rules.md").read_bytes() == _bytes(
        "# Project Operating Rules: đề_án\n\n## Core Guidelines\n- Quy tắc: ệ ầ ü\n\n"
        "## Critic Expectations\n- Enforce compliance with `crit_x` criteria before handoff.\n"
    )
    plugin = _read(project / "plugin.py")
    assert plugin.startswith('"""Project Plugin for đề_án."""\n')
