"""Exact-output killers for sdk.installer and sdk.wizard (mutation round 5).

Every test runs against a tmp HOME (HOME, XDG_CONFIG_HOME, AGENT_SYSTEM_DB_DIR
are monkeypatched) and a tmp project directory. Nothing touches the real home,
~/.agent_system or the checkout. The launcher path is pinned through
``resolve_command`` so exact MCP entries do not depend on the machine. The
wizard is driven through its own ``stdin``/``stdout`` seam.

Golden strings were produced from the implementation and checked by hand
against the branch logic. Pins of questionable behaviour are labelled
"current behaviour". Survivor triage lives in docs/reports/sdk_adapters_triage_r5.md.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from agent_system.cli.commands.project import cmd_install
from agent_system.sdk import installer
from agent_system.sdk.installer import (
    UNIVERSAL_SYSTEM_INSTRUCTION,
    get_antigravity_config_path,
    get_claude_desktop_config_path,
    get_cursor_config_path,
    get_hermes_config_path,
    get_mcp_server_entry,
    get_opencode_config_path,
    get_windsurf_config_path,
    inject_mcp_config,
    inject_opencode_mcp_json,
    install_agent_environment,
    resolve_command,
    write_hermes_mcp_yaml,
    write_managed_block,
)
from agent_system.sdk.wizard import OnboardingWizard, _pascal_case

FAKE_CMD = "/abs/agent-system"
RULES_BEGIN_LINE = "<!-- agent-system:begin -->"
RULES_END_LINE = "<!-- agent-system:end -->"
INSTRUCTION_BYTES = 2292  # current behaviour: len((UNIVERSAL.strip() + "\n").encode("utf-8"))

MCP_FILES = {
    "agy": ".gemini/config/mcp_config.json",
    "claude": (
        "Library/Application Support/Claude/claude_desktop_config.json" if sys.platform == "darwin"
        else "AppData/Roaming/Claude/claude_desktop_config.json" if sys.platform == "win32"
        else ".config/Claude/claude_desktop_config.json"
    ),  # fmt: skip
    "cursor": ".cursor/mcp.json",
    "windsurf": ".codeium/windsurf/mcp_config.json",
    "hermes": ".hermes/config.yaml",
    "opencode": ".config/opencode/opencode.json",
}
RULES_FILES = [
    ".gemini/config/rules/AGENTS.md",
    ".claude/CLAUDE.md",
    ".cursorrules",
    ".agent/rules.md",
    ".config/opencode/AGENTS.md",
]


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    fake = tmp_path / "home"
    fake.mkdir()
    monkeypatch.setenv("HOME", str(fake))
    monkeypatch.setenv("USERPROFILE", str(fake))  # Windows Path.home() reads USERPROFILE
    monkeypatch.setenv("XDG_CONFIG_HOME", str(fake / ".config"))
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path / "db"))
    monkeypatch.delenv("HERMES_HOME", raising=False)
    monkeypatch.setenv("APPDATA", str(fake / "AppData" / "Roaming"))
    monkeypatch.delenv("AGENT_SYSTEM_NO_WIZARD", raising=False)
    return fake


@pytest.fixture
def fixed_cmd(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(installer, "resolve_command", lambda: FAKE_CMD)
    return FAKE_CMD


def _files_under(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


# ---------------------------------------------------------------- path resolvers


def test_config_path_literals_are_exact(home: Path) -> None:
    assert get_cursor_config_path() == home / ".cursor" / "mcp.json"
    assert get_antigravity_config_path() == home / ".gemini" / "config" / "mcp_config.json"
    assert get_windsurf_config_path() == home / ".codeium" / "windsurf" / "mcp_config.json"
    assert get_opencode_config_path() == home / ".config" / "opencode" / "opencode.json"


def test_claude_desktop_path_per_platform(monkeypatch: pytest.MonkeyPatch, home: Path, tmp_path: Path) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    assert get_claude_desktop_config_path() == home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"

    monkeypatch.setattr(sys, "platform", "linux")
    assert get_claude_desktop_config_path() == home / ".config" / "Claude" / "claude_desktop_config.json"

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("APPDATA")
    assert get_claude_desktop_config_path() is None

    appdata = tmp_path / "appdata"
    monkeypatch.setenv("APPDATA", str(appdata))
    assert get_claude_desktop_config_path() == appdata / "Claude" / "claude_desktop_config.json"


def test_hermes_path_honours_env_and_falls_back(monkeypatch: pytest.MonkeyPatch, home: Path, tmp_path: Path) -> None:
    assert get_hermes_config_path() == home / ".hermes" / "config.yaml"

    monkeypatch.setenv("HERMES_HOME", "")  # empty value counts as unset
    assert get_hermes_config_path() == home / ".hermes" / "config.yaml"

    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hx"))
    assert get_hermes_config_path() == tmp_path / "hx" / "config.yaml"


def test_resolve_command_prefers_sys_executable_sibling(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    launcher = bin_dir / "agent-system"
    launcher.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(sys, "executable", str(bin_dir / "python"))
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(installer.shutil, "which", lambda name: "/usr/elsewhere/agent-system")
    assert resolve_command() == str(launcher)


def test_resolve_command_skips_directory_candidate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    (bin_dir / "agent-system").mkdir(parents=True)  # a directory, not a launcher file
    elsewhere = tmp_path / "elsewhere" / "agent-system"
    elsewhere.parent.mkdir()
    elsewhere.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(sys, "executable", str(bin_dir / "python"))
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(installer.shutil, "which", lambda name: str(elsewhere) if name == "agent-system" else None)
    assert resolve_command() == str(elsewhere)


def test_resolve_command_ignores_which_result_that_is_not_a_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(sys, "executable", str(tmp_path / "nowhere" / "python"))
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(installer.shutil, "which", lambda name: "/does/not/exist/agent-system")
    assert resolve_command() == "agent-system"


def test_resolve_command_windows_uses_exe_suffix(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    bin_dir = tmp_path / "Scripts"
    bin_dir.mkdir()
    (bin_dir / "agent-system.exe").write_bytes(b"MZ")
    (bin_dir / "agent-system").write_text("posix shim", encoding="utf-8")
    monkeypatch.setattr(sys, "executable", str(bin_dir / "python.exe"))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(installer.shutil, "which", lambda name: None)
    assert resolve_command() == str(bin_dir / "agent-system.exe")


def test_resolve_command_bare_fallback(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(sys, "executable", str(tmp_path / "nowhere" / "python"))
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(installer.shutil, "which", lambda name: None)
    assert resolve_command() == "agent-system"


def test_get_mcp_server_entry_explicit_and_default(monkeypatch: pytest.MonkeyPatch) -> None:
    assert get_mcp_server_entry("/x/agent-system") == {"command": "/x/agent-system", "args": ["mcp"]}
    monkeypatch.setattr(installer, "resolve_command", lambda: "/resolved/agent-system")
    assert get_mcp_server_entry() == {"command": "/resolved/agent-system", "args": ["mcp"]}
    assert get_mcp_server_entry("") == {"command": "/resolved/agent-system", "args": ["mcp"]}


# ---------------------------------------------------------------- Hermes YAML


def test_hermes_new_file_exact_text(tmp_path: Path) -> None:
    cfg = tmp_path / "deep" / "nested" / "config.yaml"
    write_hermes_mcp_yaml(cfg, "/abs/agent-system", ["mcp"])
    assert cfg.read_text(encoding="utf-8") == ('mcp_servers:\n  agent-system:\n    command: /abs/agent-system\n    args: ["mcp"]\n')


def test_hermes_appends_into_existing_mcp_servers_block(tmp_path: Path) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text("mcp_servers:\n  jina:\n    url: u\n", encoding="utf-8")
    write_hermes_mcp_yaml(cfg, "/abs/agent-system", ["mcp"])
    assert cfg.read_text(encoding="utf-8") == (
        'mcp_servers:\n  jina:\n    url: u\n  agent-system:\n    command: /abs/agent-system\n    args: ["mcp"]\n'
    )


def test_hermes_adds_block_with_blank_separator_when_no_mcp_servers(tmp_path: Path) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text("model: gpt-x\n\n\n", encoding="utf-8")
    write_hermes_mcp_yaml(cfg, "/abs/agent-system", ["mcp"])
    assert cfg.read_text(encoding="utf-8") == (
        'model: gpt-x\n\nmcp_servers:\n  agent-system:\n    command: /abs/agent-system\n    args: ["mcp"]\n'
    )


def test_hermes_whitespace_only_file_gets_no_leading_blank_line(tmp_path: Path) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text("   \n", encoding="utf-8")
    write_hermes_mcp_yaml(cfg, "/abs/agent-system", ["mcp"])
    assert cfg.read_text(encoding="utf-8") == ('mcp_servers:\n  agent-system:\n    command: /abs/agent-system\n    args: ["mcp"]\n')


def test_hermes_replace_keeps_following_top_level_key(tmp_path: Path) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text("mcp_servers:\n  agent-system:\n    command: /old\n    args: []\nother: 1\n", encoding="utf-8")
    write_hermes_mcp_yaml(cfg, "/new/agent-system", ["mcp"])
    assert cfg.read_text(encoding="utf-8") == (
        'mcp_servers:\n  agent-system:\n    command: /new/agent-system\n    args: ["mcp"]\nother: 1\n'
    )


def test_hermes_replace_does_not_consume_sibling_server(tmp_path: Path) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text("mcp_servers:\n  agent-system:\n    command: /old\n  jina:\n    url: u\n", encoding="utf-8")
    write_hermes_mcp_yaml(cfg, "/new/agent-system", ["mcp"])
    assert cfg.read_text(encoding="utf-8") == (
        'mcp_servers:\n  agent-system:\n    command: /new/agent-system\n    args: ["mcp"]\n  jina:\n    url: u\n'
    )


def test_hermes_preserves_comments_and_unrelated_text(tmp_path: Path) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text("# my hermes config\nmodel: x  # keep\n", encoding="utf-8")
    write_hermes_mcp_yaml(cfg, "/abs/agent-system", ["mcp"])
    assert cfg.read_text(encoding="utf-8") == (
        '# my hermes config\nmodel: x  # keep\n\nmcp_servers:\n  agent-system:\n    command: /abs/agent-system\n    args: ["mcp"]\n'
    )


# ---------------------------------------------------------------- OpenCode JSON


def test_opencode_new_file_exact_text(tmp_path: Path) -> None:
    cfg = tmp_path / "opencode.json"
    inject_opencode_mcp_json(cfg, "/abs/agent-system", ["mcp"])
    assert cfg.read_text(encoding="utf-8") == (
        '{\n  "mcp": {\n    "servers": {\n      "agent-system": {\n        "type": "local",\n'
        '        "command": [\n          "/abs/agent-system",\n          "mcp"\n        ]\n      }\n    }\n  }\n}\n'
    )


def test_opencode_invalid_json_refused_file_byte_identical(tmp_path: Path) -> None:
    cfg = tmp_path / "opencode.json"
    original = b'{"keep": 1,}'  # trailing comma: unparseable, must not be replaced
    cfg.write_bytes(original)
    with pytest.raises(installer.ConfigParseError) as err:
        inject_opencode_mcp_json(cfg, "/abs/agent-system", ["mcp"])
    assert str(cfg) in str(err.value)
    assert "cannot parse JSON" in str(err.value)
    assert cfg.read_bytes() == original


@pytest.mark.parametrize("content", [b"[1, 2]", b"null", b'"text"'])
def test_opencode_non_object_top_level_refused(tmp_path: Path, content: bytes) -> None:
    cfg = tmp_path / "opencode.json"
    cfg.write_bytes(content)
    with pytest.raises(installer.ConfigParseError, match="not an object"):
        inject_opencode_mcp_json(cfg, "/abs/agent-system", ["mcp"])
    assert cfg.read_bytes() == content


def test_opencode_blank_file_treated_as_empty(tmp_path: Path) -> None:
    cfg = tmp_path / "opencode.json"
    cfg.write_text("  \n", encoding="utf-8")
    inject_opencode_mcp_json(cfg, "/abs/agent-system", ["mcp"])
    assert json.loads(cfg.read_text(encoding="utf-8")) == {
        "mcp": {"servers": {"agent-system": {"type": "local", "command": ["/abs/agent-system", "mcp"]}}}
    }


def test_opencode_non_dict_mcp_is_replaced_and_siblings_kept(tmp_path: Path) -> None:
    cfg = tmp_path / "opencode.json"
    cfg.write_text('{"mcp": ["legacy"], "keep": 1}', encoding="utf-8")
    inject_opencode_mcp_json(cfg, "/abs/agent-system", ["mcp"])
    assert json.loads(cfg.read_text(encoding="utf-8")) == {
        "mcp": {"servers": {"agent-system": {"type": "local", "command": ["/abs/agent-system", "mcp"]}}},
        "keep": 1,
    }


def test_opencode_non_dict_servers_keeps_sibling_mcp_keys(tmp_path: Path) -> None:
    cfg = tmp_path / "opencode.json"
    cfg.write_text('{"mcp": {"servers": [], "other": 1}}', encoding="utf-8")
    inject_opencode_mcp_json(cfg, "/abs/agent-system", ["mcp"])
    assert json.loads(cfg.read_text(encoding="utf-8")) == {
        "mcp": {"servers": {"agent-system": {"type": "local", "command": ["/abs/agent-system", "mcp"]}}, "other": 1}
    }


def test_opencode_keeps_other_servers_and_writes_utf8_unescaped(tmp_path: Path) -> None:
    cfg = tmp_path / "opencode.json"
    cfg.write_text('{"mcp": {"servers": {"jina": {"type": "remote"}}}, "note": "Đây"}', encoding="utf-8")
    inject_opencode_mcp_json(cfg, "/abs/agent-system", ["mcp"])
    raw = cfg.read_text(encoding="utf-8")
    assert '"note": "Đây"' in raw  # ensure_ascii=False keeps the literal characters
    data = json.loads(raw)
    assert data["mcp"]["servers"]["jina"] == {"type": "remote"}
    assert data["mcp"]["servers"]["agent-system"] == {"type": "local", "command": ["/abs/agent-system", "mcp"]}
    assert data["note"] == "Đây"


# ---------------------------------------------------------------- JSON MCP config


def test_inject_mcp_config_new_file_exact_text(tmp_path: Path, fixed_cmd: str) -> None:
    cfg = tmp_path / "sub" / "mcp.json"
    assert inject_mcp_config(cfg) is True
    assert cfg.read_text(encoding="utf-8") == (
        '{\n  "mcpServers": {\n    "agent-system": {\n      "command": "/abs/agent-system",\n      "args": [\n        "mcp"\n      ]\n    }\n  }\n}\n'
    )


def test_inject_mcp_config_keeps_non_ascii_unescaped(tmp_path: Path, fixed_cmd: str) -> None:
    cfg = tmp_path / "mcp.json"
    cfg.write_text('{"theme": "Đêm"}', encoding="utf-8")
    inject_mcp_config(cfg)
    raw = cfg.read_text(encoding="utf-8")
    assert '"theme": "Đêm"' in raw
    assert "\\u" not in raw


def test_inject_mcp_config_custom_server_name(tmp_path: Path, fixed_cmd: str) -> None:
    cfg = tmp_path / "mcp.json"
    inject_mcp_config(cfg, server_name="custom")
    data = json.loads(cfg.read_text(encoding="utf-8"))
    assert list(data["mcpServers"]) == ["custom"]


def test_inject_mcp_config_invalid_json_refused_file_byte_identical(tmp_path: Path, fixed_cmd: str) -> None:
    cfg = tmp_path / "claude_desktop_config.json"
    original = b'{\n  "theme": "dark",\n}\n'  # trailing comma: must not be wiped to {mcpServers only}
    cfg.write_bytes(original)
    with pytest.raises(installer.ConfigParseError) as err:
        inject_mcp_config(cfg)
    assert str(cfg) in str(err.value)
    assert "cannot parse JSON" in str(err.value)
    assert cfg.read_bytes() == original


@pytest.mark.parametrize("content", [b"[1, 2]", b"null", b'"text"'])
def test_inject_mcp_config_non_object_top_level_refused(tmp_path: Path, fixed_cmd: str, content: bytes) -> None:
    cfg = tmp_path / "mcp.json"
    cfg.write_bytes(content)
    with pytest.raises(installer.ConfigParseError, match="not an object"):
        inject_mcp_config(cfg)
    assert cfg.read_bytes() == content


def test_install_refuses_broken_config_but_other_targets_still_install(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fixed_cmd: str
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    monkeypatch.setenv("HERMES_HOME", str(fake_home / ".hermes"))
    broken = fake_home / ".cursor" / "mcp.json"
    broken.parent.mkdir(parents=True)
    original = b'{"mcpServers": {},}'
    broken.write_bytes(original)

    res = installer.install_agent_environment(target="mcp")

    status = {item["client"]: item["status"] for item in res["mcp_installed"]}
    assert status["Cursor"].startswith("FAILED: ") and str(broken) in status["Cursor"]
    assert broken.read_bytes() == original
    assert status["OpenCode"] == "SUCCESS"
    assert status["Hermes Agent"] == "SUCCESS"
    assert status["Windsurf"] == "SUCCESS"
    assert (fake_home / ".config" / "opencode" / "opencode.json").is_file()
    assert (fake_home / ".hermes" / "config.yaml").is_file()


def test_cli_install_exit_code_is_one_when_config_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], fixed_cmd: str
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    broken = fake_home / ".cursor" / "mcp.json"
    broken.parent.mkdir(parents=True)
    original = b'{"mcpServers": {},}'
    broken.write_bytes(original)
    args = argparse.Namespace(print_instruction=False, target="cursor", dry_run=False, json=False)

    assert cmd_install(args) == 1
    out = capsys.readouterr().out
    assert f"Cursor: {broken} (FAILED: " in out
    assert out.endswith("\nInstallation finished with errors: 1 target(s) failed.\n")
    assert "Installation complete" not in out
    assert broken.read_bytes() == original


def test_cli_install_success_prints_complete_line_and_returns_zero(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], fixed_cmd: str
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    args = argparse.Namespace(print_instruction=False, target="cursor", dry_run=False, json=False)

    assert cmd_install(args) == 0
    out = capsys.readouterr().out
    assert out.endswith(
        "\nInstallation complete. Restart your AI client (Claude Desktop / Cursor) to activate.\n"
    )
    assert "finished with errors" not in out


def test_inject_mcp_config_non_dict_servers_replaced_and_top_level_kept(tmp_path: Path, fixed_cmd: str) -> None:
    cfg = tmp_path / "mcp.json"
    cfg.write_text('{"mcpServers": [1, 2], "theme": "dark"}', encoding="utf-8")
    inject_mcp_config(cfg)
    assert json.loads(cfg.read_text(encoding="utf-8")) == {
        "mcpServers": {"agent-system": {"command": FAKE_CMD, "args": ["mcp"]}},
        "theme": "dark",
    }


def test_inject_mcp_config_keeps_file_mode(tmp_path: Path, fixed_cmd: str) -> None:
    cfg = tmp_path / "mcp.json"
    cfg.write_text("{}", encoding="utf-8")
    os.chmod(cfg, 0o600)
    inject_mcp_config(cfg)
    if sys.platform != "win32":  # no POSIX permission bits there
        assert stat.S_IMODE(cfg.stat().st_mode) == 0o600  # current behaviour: existing mode is not changed


# ---------------------------------------------------------------- managed rules block


def test_managed_block_new_file_exact_text(tmp_path: Path) -> None:
    rules = tmp_path / "d" / "e" / "AGENTS.md"
    write_managed_block(rules, "  hello  \n")
    assert rules.read_text(encoding="utf-8") == f"{RULES_BEGIN_LINE}\nhello\n{RULES_END_LINE}\n"


def test_managed_block_appended_after_user_text_with_blank_line(tmp_path: Path) -> None:
    rules = tmp_path / "CLAUDE.md"
    rules.write_text("# My rules\n", encoding="utf-8")
    write_managed_block(rules, "BODY")
    assert rules.read_text(encoding="utf-8") == f"# My rules\n\n{RULES_BEGIN_LINE}\nBODY\n{RULES_END_LINE}\n"


def test_managed_block_whitespace_only_file_gets_block_only(tmp_path: Path) -> None:
    rules = tmp_path / "r.md"
    rules.write_text("\n  \n", encoding="utf-8")
    write_managed_block(rules, "BODY")
    assert rules.read_text(encoding="utf-8") == f"{RULES_BEGIN_LINE}\nBODY\n{RULES_END_LINE}\n"


def test_managed_block_replaced_in_place_and_tail_left_stripped(tmp_path: Path) -> None:
    rules = tmp_path / "r.md"
    rules.write_text(f"# Mine\n\n{RULES_BEGIN_LINE}\nOLD\n{RULES_END_LINE}\n\n\nTail line\n", encoding="utf-8")
    write_managed_block(rules, "NEW")
    assert rules.read_text(encoding="utf-8") == f"# Mine\n\n{RULES_BEGIN_LINE}\nNEW\n{RULES_END_LINE}\nTail line\n"


def test_managed_block_end_before_begin_is_appended_current_behaviour(tmp_path: Path) -> None:
    rules = tmp_path / "r.md"
    text = f"{RULES_END_LINE}\nX\n{RULES_BEGIN_LINE}\n"
    rules.write_text(text, encoding="utf-8")
    write_managed_block(rules, "BODY")
    assert rules.read_text(encoding="utf-8") == f"{text.rstrip(chr(10))}\n\n{RULES_BEGIN_LINE}\nBODY\n{RULES_END_LINE}\n"


def test_managed_block_begin_without_end_is_appended_current_behaviour(tmp_path: Path) -> None:
    rules = tmp_path / "r.md"
    rules.write_text(f"{RULES_BEGIN_LINE}\nstale\n", encoding="utf-8")
    write_managed_block(rules, "BODY")
    assert rules.read_text(encoding="utf-8") == f"{RULES_BEGIN_LINE}\nstale\n\n{RULES_BEGIN_LINE}\nBODY\n{RULES_END_LINE}\n"


def test_managed_block_keeps_existing_file_mode(tmp_path: Path) -> None:
    rules = tmp_path / "r.md"
    rules.write_text("x\n", encoding="utf-8")
    os.chmod(rules, 0o640)
    write_managed_block(rules, "BODY")
    if sys.platform != "win32":  # no POSIX permission bits there
        assert stat.S_IMODE(rules.stat().st_mode) == 0o640


# ---------------------------------------------------------------- install_agent_environment


def test_install_all_exact_result_structure(home: Path, fixed_cmd: str) -> None:
    res = install_agent_environment(target="all", dry_run=False)
    assert res == {
        "mcp_installed": [
            {"client": "Antigravity (AGY CLI)", "path": str(home / MCP_FILES["agy"]), "status": "SUCCESS"},
            {"client": "Claude Desktop", "path": str(home / MCP_FILES["claude"]), "status": "SUCCESS"},
            {"client": "Cursor", "path": str(home / MCP_FILES["cursor"]), "status": "SUCCESS"},
            {"client": "Windsurf", "path": str(home / MCP_FILES["windsurf"]), "status": "SUCCESS"},
            {"client": "Hermes Agent", "path": str(home / MCP_FILES["hermes"]), "status": "SUCCESS"},
            {"client": "OpenCode", "path": str(home / MCP_FILES["opencode"]), "status": "SUCCESS"},
        ],
        "rules_installed": [
            {"path": str(home / rel), "bytes": INSTRUCTION_BYTES, "status": "SUCCESS"} for rel in RULES_FILES
        ],
        "dry_run": False,
    }


def test_install_all_writes_expected_mcp_contents(home: Path, fixed_cmd: str) -> None:
    install_agent_environment(target="all", dry_run=False)
    for key in ("agy", "claude", "cursor", "windsurf"):
        data = json.loads((home / MCP_FILES[key]).read_text(encoding="utf-8"))
        assert data == {"mcpServers": {"agent-system": {"command": FAKE_CMD, "args": ["mcp"]}}}, key
    assert (home / MCP_FILES["hermes"]).read_text(encoding="utf-8") == (
        f'mcp_servers:\n  agent-system:\n    command: {FAKE_CMD}\n    args: ["mcp"]\n'
    )
    assert json.loads((home / MCP_FILES["opencode"]).read_text(encoding="utf-8")) == {
        "mcp": {"servers": {"agent-system": {"type": "local", "command": [FAKE_CMD, "mcp"]}}}
    }


@pytest.mark.parametrize(
    ("target", "clients", "files"),
    [
        ("all", list(MCP_FILES), RULES_FILES),
        ("mcp", list(MCP_FILES), []),
        ("rules", [], RULES_FILES),
        ("agy", ["agy"], RULES_FILES),
        ("antigravity", ["agy"], RULES_FILES),
        ("claude", ["claude"], []),
        ("cursor", ["cursor"], []),
        ("windsurf", ["windsurf"], []),
        ("hermes", ["hermes"], []),
        ("opencode", ["opencode"], []),
        ("unknown-target", [], []),
    ],
)
def test_install_target_selection_writes_exact_file_set(
    home: Path, fixed_cmd: str, target: str, clients: list[str], files: list[str]
) -> None:
    res = install_agent_environment(target=target, dry_run=False)
    expected_mcp = sorted(MCP_FILES[c] for c in clients)
    assert sorted(_files_under(home)) == sorted(expected_mcp + files)
    assert sorted(str(Path(e["path"]).relative_to(home).as_posix()) for e in res["mcp_installed"]) == expected_mcp
    assert [e["path"] for e in res["rules_installed"]] == [str(home / rel) for rel in files]


def test_install_claude_desktop_skipped_when_no_platform_path(
    monkeypatch: pytest.MonkeyPatch, home: Path, fixed_cmd: str
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("APPDATA")
    res = install_agent_environment(target="all", dry_run=False)
    clients = [e["client"] for e in res["mcp_installed"]]
    assert "Claude Desktop" not in clients
    assert clients == ["Antigravity (AGY CLI)", "Cursor", "Windsurf", "Hermes Agent", "OpenCode"]
    assert not (home / ".config" / "Claude").exists()


def test_install_dry_run_reports_pending_and_writes_nothing(home: Path, fixed_cmd: str) -> None:
    res = install_agent_environment(target="all", dry_run=True)
    assert res["dry_run"] is True
    assert {e["status"] for e in res["mcp_installed"]} == {"PENDING"}
    assert {e["status"] for e in res["rules_installed"]} == {"PENDING"}
    assert [e["bytes"] for e in res["rules_installed"]] == [INSTRUCTION_BYTES] * 5
    assert _files_under(home) == set()
    assert not (home / ".hermes").exists()


def test_install_uses_hermes_home_env(monkeypatch: pytest.MonkeyPatch, home: Path, tmp_path: Path, fixed_cmd: str) -> None:
    hermes = tmp_path / "custom-hermes"
    monkeypatch.setenv("HERMES_HOME", str(hermes))
    res = install_agent_environment(target="hermes", dry_run=False)
    assert res["mcp_installed"][0]["path"] == str(hermes / "config.yaml")
    assert (hermes / "config.yaml").is_file()
    assert _files_under(home) == set()


def test_install_override_instruction_is_stripped_and_counted(home: Path, fixed_cmd: str) -> None:
    res = install_agent_environment(target="cursor", dry_run=False, override_instruction="  # Custom\nbody  ")
    res = install_agent_environment(target="rules", dry_run=False, override_instruction="  # Custom\nbody  ")
    assert res["rules_installed"][0]["bytes"] == 14  # len(b"# Custom\\nbody\\n")
    assert (home / ".cursorrules").read_text(encoding="utf-8") == f"{RULES_BEGIN_LINE}\n# Custom\nbody\n{RULES_END_LINE}\n"


def test_install_rules_preserve_user_text_and_mode(home: Path, fixed_cmd: str) -> None:
    user_rules = home / ".cursorrules"
    user_rules.write_text("my own rule\n", encoding="utf-8")
    os.chmod(user_rules, 0o640)
    install_agent_environment(target="rules", dry_run=False)
    text = user_rules.read_text(encoding="utf-8")
    assert text.startswith("my own rule\n\n" + RULES_BEGIN_LINE + "\n# Universal Agent Cognitive Operating Protocol\n")
    assert text.endswith(
        "include clickable links (`file:///...`).\n" + RULES_END_LINE + "\n"
    )
    if sys.platform != "win32":  # no POSIX permission bits there
        assert stat.S_IMODE(user_rules.stat().st_mode) == 0o640


def test_universal_instruction_is_pinned_length(home: Path) -> None:
    assert len((UNIVERSAL_SYSTEM_INSTRUCTION.strip() + "\n").encode("utf-8")) == INSTRUCTION_BYTES
    assert UNIVERSAL_SYSTEM_INSTRUCTION.startswith("# Universal Agent Cognitive Operating Protocol\n")


# ---------------------------------------------------------------- wizard helpers


class _Stream:
    def __init__(self, tty: bool) -> None:
        self._tty = tty
        self.flushes = 0
        self.buf: list[str] = []

    def isatty(self) -> bool:
        return self._tty

    def write(self, s: str) -> int:
        self.buf.append(s)
        return len(s)

    def flush(self) -> None:
        self.flushes += 1


class _NoTty:
    def write(self, s: str) -> int:
        return len(s)

    def flush(self) -> None:
        return None


@pytest.mark.parametrize(
    ("name", "expected"),
    [("my_game", "MyGame"), ("a-b_c", "ABC"), ("__x__", "X"), ("", ""), ("ABC_def", "AbcDef"), ("one", "One")],
)
def test_pascal_case_exact(name: str, expected: str) -> None:
    assert _pascal_case(name) == expected


def test_is_needed_detects_manifest_and_agent_dir(tmp_path: Path) -> None:
    assert OnboardingWizard(target_dir=tmp_path).is_needed() is True

    (tmp_path / "agent_plugin.json").write_text("{}", encoding="utf-8")
    assert OnboardingWizard(target_dir=tmp_path).is_needed() is False


def test_is_needed_directory_named_manifest_does_not_count(tmp_path: Path) -> None:
    (tmp_path / "agent_plugin.json").mkdir()
    assert OnboardingWizard(target_dir=tmp_path).is_needed() is True


def test_is_needed_agent_file_does_not_count(tmp_path: Path) -> None:
    (tmp_path / ".agent").write_text("not a dir", encoding="utf-8")
    assert OnboardingWizard(target_dir=tmp_path).is_needed() is True
    (tmp_path / ".agent").unlink()
    (tmp_path / ".agent").mkdir()
    assert OnboardingWizard(target_dir=tmp_path).is_needed() is False


@pytest.mark.parametrize("value", ["1", "true", "YES", "Yes"])
def test_is_interactive_env_opt_out_is_case_insensitive(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, value: str) -> None:
    monkeypatch.setenv("AGENT_SYSTEM_NO_WIZARD", value)
    wiz = OnboardingWizard(target_dir=tmp_path, stdin=_Stream(True), stdout=_Stream(True))
    assert wiz.is_interactive() is False


@pytest.mark.parametrize("value", ["0", "false", "no", ""])
def test_is_interactive_other_env_values_do_not_opt_out(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, value: str) -> None:
    monkeypatch.setenv("AGENT_SYSTEM_NO_WIZARD", value)
    wiz = OnboardingWizard(target_dir=tmp_path, stdin=_Stream(True), stdout=_Stream(True))
    assert wiz.is_interactive() is True


@pytest.mark.parametrize(
    ("stdin_tty", "stdout_tty", "expected"),
    [(True, True, True), (True, False, False), (False, True, False), (False, False, False)],
)
def test_is_interactive_requires_both_tty(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stdin_tty: bool, stdout_tty: bool, expected: bool
) -> None:
    monkeypatch.delenv("AGENT_SYSTEM_NO_WIZARD", raising=False)
    wiz = OnboardingWizard(target_dir=tmp_path, stdin=_Stream(stdin_tty), stdout=_Stream(stdout_tty))
    assert wiz.is_interactive() is expected


def test_is_interactive_stream_without_isatty_is_not_tty(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("AGENT_SYSTEM_NO_WIZARD", raising=False)
    wiz = OnboardingWizard(target_dir=tmp_path, stdin=_NoTty(), stdout=_Stream(True))
    assert wiz.is_interactive() is False
    wiz = OnboardingWizard(target_dir=tmp_path, stdin=_Stream(True), stdout=_NoTty())
    assert wiz.is_interactive() is False  # stdout without isatty: no exception, not a TTY


def test_print_appends_newline_and_flushes(tmp_path: Path) -> None:
    out = _Stream(False)
    wiz = OnboardingWizard(target_dir=tmp_path, stdin=io.StringIO(), stdout=out)
    wiz._print("abc")
    wiz._print()
    assert "".join(out.buf) == "abc\n\n"
    assert out.flushes == 2


def test_ask_prompt_and_default_formatting(tmp_path: Path) -> None:
    out = io.StringIO()
    wiz = OnboardingWizard(target_dir=tmp_path, stdin=io.StringIO("\n"), stdout=out)
    assert wiz._ask("Q", default="D") == "D"
    assert out.getvalue() == "Q [D]: "

    out = io.StringIO()
    wiz = OnboardingWizard(target_dir=tmp_path, stdin=io.StringIO("  hi  \n"), stdout=out)
    assert wiz._ask("Q") == "hi"
    assert out.getvalue() == "Q: "


def test_ask_validator_retry_message_and_prompt(tmp_path: Path) -> None:
    out = io.StringIO()
    wiz = OnboardingWizard(target_dir=tmp_path, stdin=io.StringIO("bad\ngood\n"), stdout=out)
    assert wiz._ask("Q", validator=lambda s: s == "good", error_msg="nope") == "good"
    assert out.getvalue() == "Q: Error: nope\nQ: "


def test_ask_default_error_message(tmp_path: Path) -> None:
    out = io.StringIO()
    wiz = OnboardingWizard(target_dir=tmp_path, stdin=io.StringIO("x\n"), stdout=out)
    with pytest.raises(EOFError, match="Input stream closed prematurely."):
        wiz._ask("Q", validator=lambda s: False)
    assert out.getvalue() == "Q: Error: Invalid input. Please try again.\nQ: "


def test_ask_empty_input_with_default_skips_validator(tmp_path: Path) -> None:
    wiz = OnboardingWizard(target_dir=tmp_path, stdin=io.StringIO("\n"), stdout=io.StringIO())
    assert wiz._ask("Q", default="D", validator=lambda s: False) == "D"


def test_ask_empty_input_without_default_is_validated(tmp_path: Path) -> None:
    out = io.StringIO()
    wiz = OnboardingWizard(target_dir=tmp_path, stdin=io.StringIO("\nok\n"), stdout=out)
    assert wiz._ask("Q", validator=lambda s: s == "ok", error_msg="E") == "ok"
    assert out.getvalue() == "Q: Error: E\nQ: "


def test_ask_empty_input_without_default_no_validator_returns_empty(tmp_path: Path) -> None:
    wiz = OnboardingWizard(target_dir=tmp_path, stdin=io.StringIO("\n"), stdout=io.StringIO())
    assert wiz._ask("Q") == ""


def test_ask_eof_raises(tmp_path: Path) -> None:
    wiz = OnboardingWizard(target_dir=tmp_path, stdin=io.StringIO(""), stdout=io.StringIO())
    with pytest.raises(EOFError) as excinfo:
        wiz._ask("Q")
    assert str(excinfo.value) == "Input stream closed prematurely."


# ---------------------------------------------------------------- wizard run


def _io(*lines: str) -> io.StringIO:
    return io.StringIO("".join(line + "\n" for line in lines))


FULL_RUN_OUT = (
    "============================================================\n"
    "🚀 Agent System Project Setup Wizard\n"
    "============================================================\n"
    "1. Project Name (valid Python identifier) [my_dir]: "
    "2. Operating Prompt Rules summary (guidelines for the AI Agent) "
    "[Follow clean architecture, enforce type annotations, and maintain test coverage.]: "
    "3. Custom domain action names (comma-separated, optional) [init_step, execute_step]: "
    "4. Domain critic criteria (e.g. strict_types, clean_code) [strict_types]: "
    "\n📦 Scaffolding project SDK files...\n"
    "✅ Successfully configured project SDK!\n"
    "   Created: .agent/rules.md\n"
    "   Created: agent_plugin.json\n"
    "   Created: plugin.py\n\n"
)

MANIFEST_MY_PROJ = (
    "{\n"
    '  "name": "my_proj",\n'
    '  "version": "0.1.0",\n'
    '  "description": "Domain SDK plugin for my_proj",\n'
    '  "entrypoint": "plugin:MyProjPlugin",\n'
    '  "rules_path": ".agent/rules.md",\n'
    '  "actions": [\n'
    '    "act_a",\n'
    '    "b_2"\n'
    "  ],\n"
    '  "critics": [\n'
    '    "crit_x"\n'
    "  ],\n"
    '  "metadata": {\n'
    '    "scaffolded_by": "agent-system-wizard"\n'
    "  }\n"
    "}"
)

PLUGIN_MY_PROJ = (
    '"""Project Plugin for my_proj."""\n'
    "\n"
    "from __future__ import annotations\n"
    "\n"
    "from typing import List\n"
    "from agent_system.core.contracts import CriticProtocol\n"
    "from agent_system.reasoning.transition import ActionDefinition\n"
    "from agent_system.sdk.contracts import BasePlugin\n"
    "\n"
    "\n"
    "class MyProjPlugin(BasePlugin):\n"
    "    def on_load(self) -> None:\n"
    '        """Hook called when plugin loads."""\n'
    "        pass\n"
    "\n"
    "    def on_unload(self) -> None:\n"
    '        """Hook called when plugin unloads."""\n'
    "        pass\n"
    "\n"
    "    def get_actions(self) -> List[ActionDefinition]:\n"
    "        return [\n"
    "            ActionDefinition(\n"
    '                name="act_a",\n'
    "                cost=1.0,\n"
    '                preconditions={"ready": True},\n'
    '                effects={"act_a_done": True},\n'
    "            ),\n"
    "            ActionDefinition(\n"
    '                name="b_2",\n'
    "                cost=1.0,\n"
    '                preconditions={"ready": True},\n'
    '                effects={"b_2_done": True},\n'
    "            ),\n"
    "        ]\n"
    "\n"
    "    def get_critics(self) -> List[CriticProtocol]:\n"
    "        return []\n"
)


def test_wizard_full_run_exact_stdout_and_files(tmp_path: Path) -> None:
    project = tmp_path / "my-dir"
    project.mkdir()
    out = io.StringIO()
    wiz = OnboardingWizard(target_dir=project, stdin=_io("my_proj", "Rules here", "act_a, 1bad, b_2", "crit_x"), stdout=out)
    assert wiz.run() is True
    assert out.getvalue() == FULL_RUN_OUT.replace("Created: .agent/", f"Created: .agent{os.sep}")

    assert (project / ".agent" / "rules.md").read_text(encoding="utf-8") == (
        "# Project Operating Rules: my_proj\n\n## Core Guidelines\n- Rules here\n\n"
        "## Critic Expectations\n- Enforce compliance with `crit_x` criteria before handoff.\n"
    )
    assert (project / "agent_plugin.json").read_text(encoding="utf-8") == MANIFEST_MY_PROJ
    assert (project / "plugin.py").read_text(encoding="utf-8") == PLUGIN_MY_PROJ
    assert sorted(p.name for p in project.iterdir()) == [".agent", "agent_plugin.json", "plugin.py"]


def test_wizard_all_defaults_exact_files(tmp_path: Path) -> None:
    project = tmp_path / "Default-Proj"
    project.mkdir()
    out = io.StringIO()
    wiz = OnboardingWizard(target_dir=project, stdin=_io("", "", "", ""), stdout=out)
    assert wiz.run() is True
    assert (project / ".agent" / "rules.md").read_text(encoding="utf-8") == (
        "# Project Operating Rules: default_proj\n\n## Core Guidelines\n"
        "- Follow clean architecture, enforce type annotations, and maintain test coverage.\n\n"
        "## Critic Expectations\n- Enforce compliance with `strict_types` criteria before handoff.\n"
    )
    manifest = json.loads((project / "agent_plugin.json").read_text(encoding="utf-8"))
    assert manifest == {
        "name": "default_proj",
        "version": "0.1.0",
        "description": "Domain SDK plugin for default_proj",
        "entrypoint": "plugin:DefaultProjPlugin",
        "rules_path": ".agent/rules.md",
        "actions": ["init_step", "execute_step"],
        "critics": ["strict_types"],
        "metadata": {"scaffolded_by": "agent-system-wizard"},
    }


@pytest.mark.parametrize(("dir_name", "expected_default"), [("my-proj", "my_proj"), ("Foo-Bar", "foo_bar"), ("123-bad", "my_project")])
def test_wizard_default_project_name_from_directory(tmp_path: Path, dir_name: str, expected_default: str) -> None:
    project = tmp_path / dir_name
    project.mkdir()
    out = io.StringIO()
    wiz = OnboardingWizard(target_dir=project, stdin=_io("", "", "", ""), stdout=out)
    assert wiz.run() is True
    assert f"1. Project Name (valid Python identifier) [{expected_default}]: " in out.getvalue()
    assert json.loads((project / "agent_plugin.json").read_text(encoding="utf-8"))["name"] == expected_default


def test_wizard_rejects_invalid_name_with_exact_message(tmp_path: Path) -> None:
    project = tmp_path / "p"
    project.mkdir()
    out = io.StringIO()
    wiz = OnboardingWizard(target_dir=project, stdin=_io("9bad", "valid_name", "", "", ""), stdout=out)
    assert wiz.run() is True
    assert out.getvalue().count("Error: Name must be a valid Python identifier (letters, digits, underscores, no leading digit).\n") == 1
    assert json.loads((project / "agent_plugin.json").read_text(encoding="utf-8"))["name"] == "valid_name"


def test_wizard_action_filter_keeps_only_identifiers(tmp_path: Path) -> None:
    project = tmp_path / "p"
    project.mkdir()
    wiz = OnboardingWizard(target_dir=project, stdin=_io("pj", "r", "a1, 1bad, b_2 ,c-d,", "crit"), stdout=io.StringIO())
    assert wiz.run() is True
    manifest = json.loads((project / "agent_plugin.json").read_text(encoding="utf-8"))
    assert manifest["actions"] == ["a1", "b_2"]
    assert (project / "plugin.py").read_text(encoding="utf-8").count("ActionDefinition(\n") == 2


def test_wizard_no_actions_renders_empty_list(tmp_path: Path) -> None:
    project = tmp_path / "p"
    project.mkdir()
    wiz = OnboardingWizard(target_dir=project, stdin=_io("pj", "r", "  , , ", "crit"), stdout=io.StringIO())
    assert wiz.run() is True
    assert json.loads((project / "agent_plugin.json").read_text(encoding="utf-8"))["actions"] == []
    plugin = (project / "plugin.py").read_text(encoding="utf-8")
    assert "    def get_actions(self) -> List[ActionDefinition]:\n        return [\n        ]\n\n" in plugin


def test_wizard_critic_criteria_flow_into_manifest(tmp_path: Path) -> None:
    project = tmp_path / "p"
    project.mkdir()
    wiz = OnboardingWizard(target_dir=project, stdin=_io("pj", "r", "", "clean_code"), stdout=io.StringIO())
    assert wiz.run() is True
    manifest = json.loads((project / "agent_plugin.json").read_text(encoding="utf-8"))
    assert manifest["critics"] == ["clean_code"]
    assert "Enforce compliance with `clean_code` criteria before handoff." in (project / ".agent" / "rules.md").read_text(encoding="utf-8")


def test_wizard_keyboard_interrupt_message_and_no_files(tmp_path: Path) -> None:
    class _Interrupt:
        def __init__(self) -> None:
            self.calls = 0

        def readline(self) -> str:
            self.calls += 1
            if self.calls == 1:
                return "pj\n"
            raise KeyboardInterrupt

    out = io.StringIO()
    wiz = OnboardingWizard(target_dir=tmp_path, stdin=_Interrupt(), stdout=out)
    assert wiz.run() is False
    assert out.getvalue().endswith("\n⚠️  Setup aborted by user. Cleaning up...\n")
    assert list(tmp_path.iterdir()) == []


def test_wizard_eof_mid_questions_aborts_cleanly(tmp_path: Path) -> None:
    out = io.StringIO()
    wiz = OnboardingWizard(target_dir=tmp_path, stdin=_io("pj"), stdout=out)
    assert wiz.run() is False
    assert "\n⚠️  Setup aborted by user. Cleaning up...\n" in out.getvalue()
    assert list(tmp_path.iterdir()) == []


def test_wizard_unexpected_error_reports_and_returns_false(tmp_path: Path) -> None:
    class _Boom:
        def readline(self) -> str:
            raise RuntimeError("boom")

    out = io.StringIO()
    wiz = OnboardingWizard(target_dir=tmp_path, stdin=_Boom(), stdout=out)
    assert wiz.run() is False
    assert out.getvalue().endswith("\n❌ Error during setup: boom. Cleaning up...\n")


def test_wizard_failure_during_scaffold_rolls_back_created_files(tmp_path: Path) -> None:
    project = tmp_path / "p"
    project.mkdir()
    (project / "plugin.py").mkdir()  # writing plugin.py fails with IsADirectoryError
    out = io.StringIO()
    wiz = OnboardingWizard(target_dir=project, stdin=_io("pj", "r", "", "c"), stdout=out)
    assert wiz.run() is False
    error = "[Errno 13] Permission denied:" if sys.platform == "win32" else "[Errno 21] Is a directory:"
    assert f"❌ Error during setup: {error}" in out.getvalue()
    assert out.getvalue().endswith("Cleaning up...\n")
    assert not (project / ".agent").exists()
    assert not (project / "agent_plugin.json").exists()
    assert (project / "plugin.py").is_dir()  # not created by the wizard, so not removed


def test_wizard_rollback_keeps_preexisting_agent_dir(tmp_path: Path) -> None:
    project = tmp_path / "p"
    (project / ".agent").mkdir(parents=True)
    (project / ".agent" / "keep.txt").write_text("keep", encoding="utf-8")
    (project / "plugin.py").mkdir()
    wiz = OnboardingWizard(target_dir=project, stdin=_io("pj", "r", "", "c"), stdout=io.StringIO())
    assert wiz.run() is False
    assert (project / ".agent" / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert not (project / ".agent" / "rules.md").exists()
    assert not (project / "agent_plugin.json").exists()


def test_rollback_removes_children_before_parent_dir(tmp_path: Path) -> None:
    wiz = OnboardingWizard(target_dir=tmp_path, stdin=io.StringIO(), stdout=io.StringIO())
    parent = tmp_path / "d"
    parent.mkdir()
    child = parent / "c.txt"
    child.write_text("x", encoding="utf-8")
    wiz._created_paths = [parent, child]
    wiz._rollback()
    assert not parent.exists()
    assert wiz._created_paths == []


def test_rollback_keeps_non_empty_dir_and_tolerates_missing(tmp_path: Path) -> None:
    wiz = OnboardingWizard(target_dir=tmp_path, stdin=io.StringIO(), stdout=io.StringIO())
    full = tmp_path / "full"
    full.mkdir()
    (full / "other.txt").write_text("y", encoding="utf-8")
    missing = tmp_path / "never-existed.txt"
    wiz._created_paths = [full, missing]
    wiz._rollback()  # must not raise
    assert (full / "other.txt").read_text(encoding="utf-8") == "y"
    assert wiz._created_paths == []


def test_wizard_default_target_dir_is_cwd(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    wiz = OnboardingWizard(stdin=io.StringIO(), stdout=io.StringIO())
    assert wiz.target_dir == tmp_path.resolve()


def test_install_default_arguments_are_all_targets_live(home: Path, fixed_cmd: str) -> None:
    res = install_agent_environment()
    assert res["dry_run"] is False
    assert [e["client"] for e in res["mcp_installed"]] == [
        "Antigravity (AGY CLI)",
        "Claude Desktop",
        "Cursor",
        "Windsurf",
        "Hermes Agent",
        "OpenCode",
    ]
    assert _files_under(home) == {*MCP_FILES.values(), *RULES_FILES}


def test_install_single_target_default_is_live_not_dry_run(home: Path, fixed_cmd: str) -> None:
    res = install_agent_environment(target="cursor")
    assert res["dry_run"] is False
    assert res["mcp_installed"] == [{"client": "Cursor", "path": str(home / MCP_FILES["cursor"]), "status": "SUCCESS"}]
    assert _files_under(home) == {MCP_FILES["cursor"]}


# ---------------------------------------------------------------- Hermes / managed block edge cases


def test_hermes_replaces_only_first_of_duplicate_blocks_current_behaviour(tmp_path: Path) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "mcp_servers:\n  agent-system:\n    command: /one\n  agent-system:\n    command: /two\n  agent-system:\n    command: /three\n",
        encoding="utf-8",
    )
    write_hermes_mcp_yaml(cfg, "/new", ["mcp"])
    assert cfg.read_text(encoding="utf-8") == (
        'mcp_servers:\n  agent-system:\n    command: /new\n    args: ["mcp"]\n'
        "  agent-system:\n    command: /two\n  agent-system:\n    command: /three\n"
    )  # current behaviour: re.sub(count=1); later duplicates are left in place


def test_hermes_append_keeps_trailing_spaces_and_x_characters(tmp_path: Path) -> None:
    cfg = tmp_path / "a.yaml"
    cfg.write_text("mcp_servers:\n  jina:\n    url: u   \n", encoding="utf-8")
    write_hermes_mcp_yaml(cfg, "/abs/agent-system", ["mcp"])
    assert cfg.read_text(encoding="utf-8") == (
        'mcp_servers:\n  jina:\n    url: u   \n  agent-system:\n    command: /abs/agent-system\n    args: ["mcp"]\n'
    )

    cfg2 = tmp_path / "b.yaml"
    cfg2.write_text("model: X\n", encoding="utf-8")
    write_hermes_mcp_yaml(cfg2, "/abs/agent-system", ["mcp"])
    assert cfg2.read_text(encoding="utf-8") == (
        'model: X\n\nmcp_servers:\n  agent-system:\n    command: /abs/agent-system\n    args: ["mcp"]\n'
    )


def test_hermes_append_into_servers_block_keeps_trailing_x(tmp_path: Path) -> None:
    cfg = tmp_path / "x.yaml"
    cfg.write_text("mcp_servers:\n  jina:\n    url: X\n", encoding="utf-8")
    write_hermes_mcp_yaml(cfg, "/abs/agent-system", ["mcp"])
    assert cfg.read_text(encoding="utf-8") == (
        'mcp_servers:\n  jina:\n    url: X\n  agent-system:\n    command: /abs/agent-system\n    args: ["mcp"]\n'
    )


def test_hermes_new_block_after_trailing_spaces_keeps_them(tmp_path: Path) -> None:
    cfg = tmp_path / "c.yaml"
    cfg.write_text("model: x   \n", encoding="utf-8")
    write_hermes_mcp_yaml(cfg, "/abs/agent-system", ["mcp"])
    assert cfg.read_text(encoding="utf-8") == (
        'model: x   \n\nmcp_servers:\n  agent-system:\n    command: /abs/agent-system\n    args: ["mcp"]\n'
    )


def test_managed_block_keeps_trailing_spaces_and_x_before_block(tmp_path: Path) -> None:
    rules = tmp_path / "spaces.md"
    rules.write_text("# Mine   \n", encoding="utf-8")
    write_managed_block(rules, "BODY")
    assert rules.read_text(encoding="utf-8") == f"# Mine   \n\n{RULES_BEGIN_LINE}\nBODY\n{RULES_END_LINE}\n"

    rules_x = tmp_path / "x.md"
    rules_x.write_text("# Notes X\n", encoding="utf-8")
    write_managed_block(rules_x, "BODY")
    assert rules_x.read_text(encoding="utf-8") == f"# Notes X\n\n{RULES_BEGIN_LINE}\nBODY\n{RULES_END_LINE}\n"


def test_managed_block_tail_keeps_leading_spaces_and_x(tmp_path: Path) -> None:
    rules = tmp_path / "tail_spaces.md"
    rules.write_text(f"{RULES_BEGIN_LINE}\nOLD\n{RULES_END_LINE}\n\n  indented tail\n", encoding="utf-8")
    write_managed_block(rules, "NEW")
    assert rules.read_text(encoding="utf-8") == f"{RULES_BEGIN_LINE}\nNEW\n{RULES_END_LINE}\n  indented tail\n"

    rules_x = tmp_path / "tail_x.md"
    rules_x.write_text(f"{RULES_BEGIN_LINE}\nOLD\n{RULES_END_LINE}\n\nXTail\n", encoding="utf-8")
    write_managed_block(rules_x, "NEW")
    assert rules_x.read_text(encoding="utf-8") == f"{RULES_BEGIN_LINE}\nNEW\n{RULES_END_LINE}\nXTail\n"


def test_managed_block_uses_first_begin_and_first_end_current_behaviour(tmp_path: Path) -> None:
    rules = tmp_path / "first.md"
    rules.write_text(f"{RULES_BEGIN_LINE}\nA\n{RULES_BEGIN_LINE}\nB\n{RULES_END_LINE}\nTAIL\n", encoding="utf-8")
    write_managed_block(rules, "NEW")
    assert rules.read_text(encoding="utf-8") == f"{RULES_BEGIN_LINE}\nNEW\n{RULES_END_LINE}\nTAIL\n"

    rules_end = tmp_path / "end.md"
    rules_end.write_text(f"{RULES_BEGIN_LINE}\nA\n{RULES_END_LINE}\nMID\n{RULES_END_LINE}\nTAIL\n", encoding="utf-8")
    write_managed_block(rules_end, "NEW")
    assert rules_end.read_text(encoding="utf-8") == f"{RULES_BEGIN_LINE}\nNEW\n{RULES_END_LINE}\nMID\n{RULES_END_LINE}\nTAIL\n"


def test_managed_block_end_marker_without_begin_is_appended_current_behaviour(tmp_path: Path) -> None:
    rules = tmp_path / "only_end.md"
    rules.write_text(f"Head\n{RULES_END_LINE}\nTAIL\n", encoding="utf-8")
    write_managed_block(rules, "BODY")
    assert rules.read_text(encoding="utf-8") == f"Head\n{RULES_END_LINE}\nTAIL\n\n{RULES_BEGIN_LINE}\nBODY\n{RULES_END_LINE}\n"


# ---------------------------------------------------------------- wizard edge cases


def test_wizard_creates_missing_target_tree(tmp_path: Path) -> None:
    project = tmp_path / "missing" / "nested" / "proj"
    out = io.StringIO()
    wiz = OnboardingWizard(target_dir=project, stdin=_io("pj", "r", "", "c"), stdout=out)
    assert wiz.run() is True
    assert (project / ".agent" / "rules.md").is_file()
    assert json.loads((project / "agent_plugin.json").read_text(encoding="utf-8"))["name"] == "pj"


def test_wizard_rolls_back_plugin_file_when_success_message_fails(tmp_path: Path) -> None:
    class _FailOnSuccess:
        def write(self, text: str) -> int:
            if "Successfully" in text:
                raise OSError("stdout closed")
            return len(text)

        def flush(self) -> None:
            return None

    project = tmp_path / "p"
    project.mkdir()
    wiz = OnboardingWizard(target_dir=project, stdin=_io("pj", "r", "", "c"), stdout=_FailOnSuccess())
    assert wiz.run() is False
    assert not (project / ".agent").exists()
    assert not (project / "agent_plugin.json").exists()
    assert not (project / "plugin.py").exists()


def test_wizard_critic_criteria_never_empty_so_critics_list_is_always_filled(tmp_path: Path) -> None:
    project = tmp_path / "p"
    project.mkdir()
    wiz = OnboardingWizard(target_dir=project, stdin=_io("pj", "r", "", "   "), stdout=io.StringIO())
    assert wiz.run() is True
    assert json.loads((project / "agent_plugin.json").read_text(encoding="utf-8"))["critics"] == ["strict_types"]


BROKEN_JSON = b'{"mcpServers": {},}'


@pytest.mark.parametrize(
    ("client", "rel"),
    [
        ("Antigravity (AGY CLI)", ".gemini/config/mcp_config.json"),
        ("Claude Desktop", MCP_FILES["claude"]),
        ("Cursor", ".cursor/mcp.json"),
        ("Windsurf", ".codeium/windsurf/mcp_config.json"),
        ("OpenCode", ".config/opencode/opencode.json"),
    ],
)
def test_install_refuses_each_broken_json_target_exact_status_and_others_install(
    home: Path, fixed_cmd: str, client: str, rel: str
) -> None:
    broken = home / rel
    broken.parent.mkdir(parents=True)
    broken.write_bytes(BROKEN_JSON)
    with pytest.raises(json.JSONDecodeError) as excinfo:
        json.loads(BROKEN_JSON.decode("utf-8"))

    res = install_agent_environment(target="mcp")

    status = {item["client"]: item["status"] for item in res["mcp_installed"]}
    assert status[client] == f"FAILED: refusing to overwrite {broken}: cannot parse JSON ({excinfo.value})"
    assert broken.read_bytes() == BROKEN_JSON
    others = {c: s for c, s in status.items() if c != client}
    assert others and all(s == "SUCCESS" for s in others.values())
    assert (home / ".hermes" / "config.yaml").is_file()


# ------------------------------------------------ BOM + unreadable config (follow-up to 63865f2)

_ROOT = getattr(os, "geteuid", lambda: 1)() == 0


def test_bom_prefixed_valid_json_merges_and_keeps_user_keys(home: Path, fixed_cmd: str) -> None:
    cfg = home / ".cursor" / "mcp.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_bytes(b"\xef\xbb\xbf" + b'{"mcpServers": {"other": {"command": "x", "args": []}}, "theme": "dark"}')

    assert inject_mcp_config(cfg) is True

    expected = {
        "mcpServers": {
            "other": {"command": "x", "args": []},
            "agent-system": {"command": FAKE_CMD, "args": ["mcp"]},
        },
        "theme": "dark",
    }
    # current behaviour: the rewrite is plain UTF-8 (BOM dropped)
    assert cfg.read_bytes() == (json.dumps(expected, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


@pytest.mark.skipif(_ROOT or sys.platform == "win32", reason="chmod 000 is not enforced for root or on Windows")
def test_unreadable_config_fails_only_its_target_and_is_byte_identical(
    home: Path, fixed_cmd: str, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = home / ".cursor" / "mcp.json"
    cfg.parent.mkdir(parents=True)
    original = b'{"mcpServers": {}}'
    cfg.write_bytes(original)
    os.chmod(cfg, 0o000)
    try:
        res = install_agent_environment(target="mcp")
        status = {item["client"]: item["status"] for item in res["mcp_installed"]}
        assert status["Cursor"] == f"FAILED: cannot access {cfg}: [Errno 13] Permission denied: '{cfg}'"
        others = {c: s for c, s in status.items() if c != "Cursor"}
        assert others and all(s == "SUCCESS" for s in others.values())
        assert (home / ".config" / "opencode" / "opencode.json").is_file()

        os.chmod(cfg, 0o600)
        assert cfg.read_bytes() == original

        os.chmod(cfg, 0o000)
        args = argparse.Namespace(print_instruction=False, target="cursor", dry_run=False, json=False)
        assert cmd_install(args) == 1
        out = capsys.readouterr().out
        assert f"Cursor: {cfg} (FAILED: cannot access {cfg}" in out
        assert out.endswith("\nInstallation finished with errors: 1 target(s) failed.\n")
    finally:
        os.chmod(cfg, 0o600)
    assert cfg.read_bytes() == original


# ------------------------------------------------ Hermes + rules writes share the per-target failure path (r6)


@pytest.mark.skipif(_ROOT or sys.platform == "win32", reason="chmod 000 is not enforced for root or on Windows")
def test_unreadable_hermes_and_claude_md_fail_only_their_target(
    home: Path, fixed_cmd: str, capsys: pytest.CaptureFixture[str]
) -> None:
    hermes = home / ".hermes" / "config.yaml"
    hermes.parent.mkdir(parents=True)
    hermes_original = b"model: x\n"
    hermes.write_bytes(hermes_original)
    claude_md = home / ".claude" / "CLAUDE.md"
    claude_md.parent.mkdir(parents=True)
    claude_original = b"# mine\n"
    claude_md.write_bytes(claude_original)
    os.chmod(hermes, 0o000)
    os.chmod(claude_md, 0o000)
    try:
        res = install_agent_environment(target="all", dry_run=False)

        mcp = {item["client"]: item["status"] for item in res["mcp_installed"]}
        assert mcp["Hermes Agent"] == f"FAILED: cannot access {hermes}: [Errno 13] Permission denied: '{hermes}'"
        assert {c: s for c, s in mcp.items() if c != "Hermes Agent"} == {
            "Antigravity (AGY CLI)": "SUCCESS",
            "Claude Desktop": "SUCCESS",
            "Cursor": "SUCCESS",
            "Windsurf": "SUCCESS",
            "OpenCode": "SUCCESS",
        }
        rules = {item["path"]: item["status"] for item in res["rules_installed"]}
        assert rules[str(claude_md)] == f"FAILED: cannot access {claude_md}: [Errno 13] Permission denied: '{claude_md}'"
        assert [s for p, s in rules.items() if p != str(claude_md)] == ["SUCCESS"] * 4
        assert (home / ".agent" / "rules.md").is_file()
        assert (home / ".cursorrules").is_file()

        os.chmod(hermes, 0o600)
        os.chmod(claude_md, 0o600)
        assert hermes.read_bytes() == hermes_original
        assert claude_md.read_bytes() == claude_original

        os.chmod(hermes, 0o000)
        os.chmod(claude_md, 0o000)
        args = argparse.Namespace(print_instruction=False, target="all", dry_run=False, json=False)
        assert cmd_install(args) == 1
        out = capsys.readouterr().out
        assert f"  - {claude_md} [{INSTRUCTION_BYTES} bytes] (FAILED: cannot access {claude_md}" in out
        assert out.endswith("\nInstallation finished with errors: 2 target(s) failed.\n")
        assert "Installation complete" not in out
    finally:
        os.chmod(hermes, 0o600)
        os.chmod(claude_md, 0o600)
    assert hermes.read_bytes() == hermes_original
    assert claude_md.read_bytes() == claude_original
