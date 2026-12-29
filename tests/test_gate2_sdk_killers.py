"""Observable-behavior tests that kill surviving mutants in the SDK group (Gate 2).

Scope: ``sdk/installer.py``, ``sdk/ingestion.py``, ``sdk/registry.py``,
``sdk/wizard.py`` and ``sdk/contracts.py``. Every test writes only under
``tmp_path``: HOME, HERMES_HOME, AGENT_SYSTEM_DB_DIR and the embedding switch
are overridden per test. Assertions pin exact text, exact dict results and exact
SQL-visible rows so that literal, default-argument and branch mutants show up.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

import pytest

from agent_system.core.truncator import ContextBudget, StructuralTruncator
from agent_system.memory import embedder
from agent_system.sdk import installer as inst
from agent_system.sdk import wizard as wiz
from agent_system.sdk.contracts import BasePlugin, PluginManifest
from agent_system.sdk.ingestion import KnowledgeIngester
from agent_system.sdk.registry import PluginRegistry
from agent_system.sdk.scanner import MAX_DOC_READ_BYTES, ProjectManifest

FAKE_CMD = "/fake/bin/agent-system"

# ───────────────────────────── installer ─────────────────────────────

CLIENTS = {
    "agy": ("Antigravity (AGY CLI)", ".gemini/config/mcp_config.json"),
    "claude": ("Claude Desktop", ".config/Claude/claude_desktop_config.json"),
    "cursor": ("Cursor", ".cursor/mcp.json"),
    "windsurf": ("Windsurf", ".codeium/windsurf/mcp_config.json"),
    "hermes": ("Hermes Agent", ".hermes/config.yaml"),
    "opencode": ("OpenCode", ".config/opencode/opencode.json"),
}
RULE_FILES = [
    ".gemini/config/rules/AGENTS.md",
    ".claude/CLAUDE.md",
    ".cursorrules",
    ".agent/rules.md",
    ".config/opencode/AGENTS.md",
]
ALL_CLIENTS = ["agy", "claude", "cursor", "windsurf", "hermes", "opencode"]
TARGET_CLIENTS = {
    "all": ALL_CLIENTS,
    "mcp": ALL_CLIENTS,
    "agy": ["agy"],
    "antigravity": ["agy"],
    "claude": ["claude"],
    "cursor": ["cursor"],
    "windsurf": ["windsurf"],
    "hermes": ["hermes"],
    "opencode": ["opencode"],
}
RULE_TARGETS = {"all", "rules", "agy", "antigravity"}
INSTR_BYTES = len((inst.UNIVERSAL_SYSTEM_INSTRUCTION.strip() + "\n").encode("utf-8"))
BEGIN = "<!-- agent-system:begin -->"
END = "<!-- agent-system:end -->"


@pytest.fixture
def home_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))  # Windows Path.home() reads USERPROFILE
    monkeypatch.delenv("HERMES_HOME", raising=False)
    monkeypatch.delenv("APPDATA", raising=False)
    return h


@pytest.fixture
def home(home_env: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(inst, "resolve_command", lambda: FAKE_CMD)
    monkeypatch.setenv("APPDATA", str(home_env / "AppData" / "Roaming"))  # Claude Desktop path on Windows
    return home_env


def _client_path(home: Path, key: str) -> Path:
    """Config path the installer writes for a client, resolved per platform."""
    if key == "claude":
        path = inst.get_claude_desktop_config_path()
        assert path is not None
        return path
    return home / CLIENTS[key][1]


def _expected_result(home: Path, target: str, status: str, dry: bool) -> dict[str, Any]:
    rules = [{"path": str(home / r), "bytes": INSTR_BYTES, "status": status} for r in RULE_FILES] if target in RULE_TARGETS else []
    return {
        "mcp_installed": [
            {"client": CLIENTS[k][0], "path": str(_client_path(home, k)), "status": status} for k in TARGET_CLIENTS.get(target, [])
        ],
        "rules_installed": rules,
        "dry_run": dry,
    }


@pytest.mark.parametrize("target", list(TARGET_CLIENTS) + ["rules", "bogus", "ALL", "MCP"])
def test_dry_run_reports_plan_and_writes_nothing(home: Path, target: str) -> None:
    res = inst.install_agent_environment(target=target, dry_run=True)
    assert res == _expected_result(home, target, "PENDING", True)
    assert list(home.iterdir()) == []


def test_default_call_is_real_all_install(home: Path) -> None:
    res = inst.install_agent_environment()
    assert res == _expected_result(home, "all", "SUCCESS", False)
    for key in ALL_CLIENTS:
        assert _client_path(home, key).is_file()
    for rel in RULE_FILES:
        assert (home / rel).is_file()


def test_real_install_file_contents(home: Path) -> None:
    inst.install_agent_environment(target="all")
    mcp_obj = {"mcpServers": {"agent-system": {"command": FAKE_CMD, "args": ["mcp"]}}}
    mcp_text = json.dumps(mcp_obj, indent=2, ensure_ascii=False) + "\n"
    for key in ("agy", "claude", "cursor", "windsurf"):
        assert _client_path(home, key).read_text(encoding="utf-8") == mcp_text
    assert (_client_path(home, "hermes")).read_text(encoding="utf-8") == (
        f'mcp_servers:\n  agent-system:\n    command: {FAKE_CMD}\n    args: ["mcp"]\n'
    )
    oc = {"mcp": {"servers": {"agent-system": {"type": "local", "command": [FAKE_CMD, "mcp"]}}}}
    assert (_client_path(home, "opencode")).read_text(encoding="utf-8") == json.dumps(oc, indent=2, ensure_ascii=False) + "\n"
    block = f"{BEGIN}\n{inst.UNIVERSAL_SYSTEM_INSTRUCTION.strip()}\n{END}\n"
    for rel in RULE_FILES:
        assert (home / rel).read_text(encoding="utf-8") == block


def test_real_install_is_idempotent(home: Path) -> None:
    inst.install_agent_environment(target="all")
    paths = [_client_path(home, k) for k in ALL_CLIENTS] + [home / r for r in RULE_FILES]
    first = {p: p.read_bytes() for p in paths}
    res = inst.install_agent_environment(target="all")
    assert res == _expected_result(home, "all", "SUCCESS", False)
    assert {p: p.read_bytes() for p in paths} == first
    for rel in RULE_FILES:
        assert (home / rel).read_text(encoding="utf-8").count(BEGIN) == 1


def test_rules_keep_user_content_around_managed_block(home: Path) -> None:
    user = home / ".claude" / "CLAUDE.md"
    user.parent.mkdir(parents=True)
    user.write_text("# Mine\n", encoding="utf-8")
    inst.install_agent_environment(target="rules")
    block = f"{BEGIN}\n{inst.UNIVERSAL_SYSTEM_INSTRUCTION.strip()}\n{END}\n"
    assert user.read_text(encoding="utf-8") == "# Mine\n\n" + block


def test_override_instruction_is_used_verbatim(home: Path) -> None:
    res = inst.install_agent_environment(target="rules", override_instruction="  CUSTOM RULE  ")
    assert res["rules_installed"][0]["bytes"] == len(b"CUSTOM RULE\n")
    assert (home / ".claude" / "CLAUDE.md").read_text(encoding="utf-8") == f"{BEGIN}\nCUSTOM RULE\n{END}\n"


def test_hermes_home_env_redirects_config(home_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(inst, "resolve_command", lambda: FAKE_CMD)
    custom = home_env / "deep" / "hermes"
    monkeypatch.setenv("HERMES_HOME", str(custom))
    res = inst.install_agent_environment(target="hermes")
    assert res["mcp_installed"][0]["path"] == str(custom / "config.yaml")
    assert (custom / "config.yaml").is_file()
    assert not (home_env / ".hermes").exists()


def test_hermes_config_path_resolution(home_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert inst.get_hermes_config_path() == home_env / ".hermes" / "config.yaml"
    monkeypatch.setenv("HERMES_HOME", "")
    assert inst.get_hermes_config_path() == home_env / ".hermes" / "config.yaml"
    monkeypatch.setenv("HERMES_HOME", "/opt/h")
    assert inst.get_hermes_config_path() == Path("/opt/h") / "config.yaml"


def test_static_config_paths_exact(home_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert inst.get_antigravity_config_path() == home_env / ".gemini" / "config" / "mcp_config.json"
    assert inst.get_windsurf_config_path() == home_env / ".codeium" / "windsurf" / "mcp_config.json"
    assert inst.get_cursor_config_path() == home_env / ".cursor" / "mcp.json"
    assert inst.get_opencode_config_path() == home_env / ".config" / "opencode" / "opencode.json"
    if sys.platform == "linux":  # desktop path is OS-specific; per-platform cases are in test_claude_desktop_path_per_platform
        assert inst.get_claude_desktop_config_path() == home_env / ".config" / "Claude" / "claude_desktop_config.json"


def test_claude_desktop_path_per_platform(home_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(inst.sys, "platform", "darwin")
    assert inst.get_claude_desktop_config_path() == home_env / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    monkeypatch.setattr(inst.sys, "platform", "win32")
    assert inst.get_claude_desktop_config_path() is None
    appdata = home_env / "appdata"
    monkeypatch.setenv("APPDATA", str(appdata))
    assert inst.get_claude_desktop_config_path() == appdata / "Claude" / "claude_desktop_config.json"


def test_resolve_command_prefers_sibling_of_interpreter(home_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bin_dir = home_env / "bin"
    bin_dir.mkdir()
    exe = "agent-system.exe" if os.name == "nt" else "agent-system"
    (bin_dir / exe).write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(inst.sys, "executable", str(bin_dir / "python"))
    assert inst.resolve_command() == str(bin_dir / exe)


def test_resolve_command_falls_back_to_path_lookup(home_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(inst.sys, "executable", str(home_env / "nobin" / "python"))
    found = home_env / "which" / "agent-system"
    found.parent.mkdir()
    found.write_text("x", encoding="utf-8")
    monkeypatch.setattr(inst.shutil, "which", lambda name: str(found) if name == "agent-system" else None)
    assert inst.resolve_command() == str(found)


def test_resolve_command_default_when_nothing_found(home_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(inst.sys, "executable", str(home_env / "nobin" / "python"))
    monkeypatch.setattr(inst.shutil, "which", lambda name: None)
    assert inst.resolve_command() == "agent-system"


def test_resolve_command_windows_suffix(home_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bin_dir = home_env / "bin"
    bin_dir.mkdir()
    (bin_dir / "agent-system.exe").write_text("x", encoding="utf-8")
    monkeypatch.setattr(inst.shutil, "which", lambda name: None)
    monkeypatch.setattr(inst.sys, "platform", "win32")
    monkeypatch.setattr(inst.sys, "executable", str(bin_dir / "python.exe"))
    assert inst.resolve_command() == str(bin_dir / "agent-system.exe")


def test_mcp_server_entry_shape(home: Path) -> None:
    assert inst.get_mcp_server_entry() == {"command": FAKE_CMD, "args": ["mcp"]}
    assert inst.get_mcp_server_entry("/x") == {"command": "/x", "args": ["mcp"]}


def test_inject_mcp_config_preserves_other_servers(home: Path) -> None:
    cfg = home / "cfg" / "mcp.json"
    cfg.parent.mkdir()
    cfg.write_text(json.dumps({"mcpServers": {"jina": {"url": "u"}}, "theme": "x"}), encoding="utf-8")
    assert inst.inject_mcp_config(cfg, "agent-system") is True
    data = json.loads(cfg.read_text(encoding="utf-8"))
    assert data == {
        "mcpServers": {"jina": {"url": "u"}, "agent-system": {"command": FAKE_CMD, "args": ["mcp"]}},
        "theme": "x",
    }


def test_write_managed_block_new_file_nested_and_stripped(tmp_path: Path) -> None:
    target = tmp_path / "a" / "b.md"
    inst.write_managed_block(target, "X  \n")
    assert target.read_text(encoding="utf-8") == f"{BEGIN}\nX\n{END}\n"


def test_write_managed_block_second_write_into_existing_dir(tmp_path: Path) -> None:
    inst.write_managed_block(tmp_path / "d" / "x.md", "one")
    inst.write_managed_block(tmp_path / "d" / "y.md", "two")
    assert (tmp_path / "d" / "y.md").read_text(encoding="utf-8") == f"{BEGIN}\ntwo\n{END}\n"


def test_write_managed_block_appends_after_user_text(tmp_path: Path) -> None:
    p = tmp_path / "u.md"
    p.write_text("# U", encoding="utf-8")
    inst.write_managed_block(p, "T")
    assert p.read_text(encoding="utf-8") == f"# U\n\n{BEGIN}\nT\n{END}\n"


def test_write_managed_block_whitespace_only_file_is_replaced_not_padded(tmp_path: Path) -> None:
    p = tmp_path / "w.md"
    p.write_text("  \n", encoding="utf-8")
    inst.write_managed_block(p, "T")
    assert p.read_text(encoding="utf-8") == f"{BEGIN}\nT\n{END}\n"


def test_write_managed_block_replaces_in_place_and_keeps_tail(tmp_path: Path) -> None:
    p = tmp_path / "r.md"
    p.write_text(f"BEFORE\n{BEGIN}\nOLD\n{END}\n\n\nAFTER\n", encoding="utf-8")
    inst.write_managed_block(p, "NEW")
    assert p.read_text(encoding="utf-8") == f"BEFORE\n{BEGIN}\nNEW\n{END}\nAFTER\n"


def test_write_managed_block_end_marker_without_begin_is_appended(tmp_path: Path) -> None:
    p = tmp_path / "e.md"
    p.write_text(f"X\n{END}\n", encoding="utf-8")
    inst.write_managed_block(p, "NEW")
    assert p.read_text(encoding="utf-8") == f"X\n{END}\n\n{BEGIN}\nNEW\n{END}\n"


def test_write_managed_block_replaces_first_of_two_blocks(tmp_path: Path) -> None:
    p = tmp_path / "two.md"
    p.write_text(f"{BEGIN}\nA\n{END}\nMID\n{BEGIN}\nC\n{END}\n", encoding="utf-8")
    inst.write_managed_block(p, "NEW")
    assert p.read_text(encoding="utf-8") == f"{BEGIN}\nNEW\n{END}\nMID\n{BEGIN}\nC\n{END}\n"


def test_write_hermes_new_file_nested_dir(tmp_path: Path) -> None:
    cfg = tmp_path / "n1" / "n2" / "config.yaml"
    inst.write_hermes_mcp_yaml(cfg, "/abs/agent-system", ["mcp"])
    assert cfg.read_text(encoding="utf-8") == 'mcp_servers:\n  agent-system:\n    command: /abs/agent-system\n    args: ["mcp"]\n'


def test_write_hermes_appends_to_existing_servers(tmp_path: Path) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text("mcp_servers:\n  jina:\n    url: x   \n", encoding="utf-8")
    inst.write_hermes_mcp_yaml(cfg, "/abs/agent-system", ["mcp"])
    assert cfg.read_text(encoding="utf-8") == (
        'mcp_servers:\n  jina:\n    url: x   \n  agent-system:\n    command: /abs/agent-system\n    args: ["mcp"]\n'
    )


def test_write_hermes_replaces_single_entry_keeps_following_key(tmp_path: Path) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text("mcp_servers:\n  agent-system:\n    command: /old\n    args: []\n  jina:\n    url: y\n", encoding="utf-8")
    inst.write_hermes_mcp_yaml(cfg, "/new", ["mcp"])
    assert cfg.read_text(encoding="utf-8") == 'mcp_servers:\n  agent-system:\n    command: /new\n    args: ["mcp"]\n  jina:\n    url: y\n'


def test_write_hermes_replaces_only_first_duplicate_entry(tmp_path: Path) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text("mcp_servers:\n  agent-system:\n    command: /a\n  agent-system:\n    command: /b\n", encoding="utf-8")
    inst.write_hermes_mcp_yaml(cfg, "/new", ["mcp"])
    assert cfg.read_text(encoding="utf-8") == (
        'mcp_servers:\n  agent-system:\n    command: /new\n    args: ["mcp"]\n  agent-system:\n    command: /b\n'
    )


def test_write_hermes_adds_section_after_unrelated_yaml(tmp_path: Path) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text("model: x\n", encoding="utf-8")
    inst.write_hermes_mcp_yaml(cfg, "/c", ["mcp"])
    assert cfg.read_text(encoding="utf-8") == 'model: x\n\nmcp_servers:\n  agent-system:\n    command: /c\n    args: ["mcp"]\n'


def test_write_hermes_empty_file_has_no_leading_blank_line(tmp_path: Path) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text("", encoding="utf-8")
    inst.write_hermes_mcp_yaml(cfg, "/c", ["mcp"])
    assert cfg.read_text(encoding="utf-8") == 'mcp_servers:\n  agent-system:\n    command: /c\n    args: ["mcp"]\n'


def test_inject_opencode_new_file_nested_dir(tmp_path: Path) -> None:
    p = tmp_path / "x" / "y" / "opencode.json"
    inst.inject_opencode_mcp_json(p, "/abs/agent-system", ["mcp"])
    expected = {"mcp": {"servers": {"agent-system": {"type": "local", "command": ["/abs/agent-system", "mcp"]}}}}
    assert p.read_text(encoding="utf-8") == json.dumps(expected, indent=2, ensure_ascii=False) + "\n"


def test_inject_opencode_preserves_other_keys_and_servers(tmp_path: Path) -> None:
    p = tmp_path / "oc.json"
    p.write_text(json.dumps({"theme": "dark", "mcp": {"servers": {"jina": {"type": "remote"}}}}), encoding="utf-8")
    inst.inject_opencode_mcp_json(p, "/c", ["mcp"])
    assert json.loads(p.read_text(encoding="utf-8")) == {
        "theme": "dark",
        "mcp": {"servers": {"jina": {"type": "remote"}, "agent-system": {"type": "local", "command": ["/c", "mcp"]}}},
    }


def test_inject_opencode_keeps_v1_servers(tmp_path: Path) -> None:
    p = tmp_path / "oc.json"
    p.write_text(json.dumps({"mcp": {"foo": {"type": "remote"}}}), encoding="utf-8")
    inst.inject_opencode_mcp_json(p, "/c", ["mcp"])
    assert json.loads(p.read_text(encoding="utf-8")) == {
        "mcp": {"foo": {"type": "remote"}, "servers": {"agent-system": {"type": "local", "command": ["/c", "mcp"]}}}
    }


def test_inject_opencode_invalid_file_is_refused_and_untouched(tmp_path: Path) -> None:
    # fix/r6-installer-writes: an unparseable client config is never overwritten (data-loss guard).
    p = tmp_path / "bad.json"
    p.write_text("{not json", encoding="utf-8")
    with pytest.raises(inst.ConfigParseError):
        inst.inject_opencode_mcp_json(p, "/c", ["mcp"])
    assert p.read_text(encoding="utf-8") == "{not json"
    q = tmp_path / "blank.json"
    q.write_text("   \n", encoding="utf-8")
    inst.inject_opencode_mcp_json(q, "/c", ["mcp"])
    assert json.loads(q.read_text(encoding="utf-8"))["mcp"]["servers"]["agent-system"]["command"] == ["/c", "mcp"]


def test_inject_opencode_keeps_non_ascii_verbatim(tmp_path: Path) -> None:
    p = tmp_path / "uni.json"
    p.write_text(json.dumps({"name": "Tiếng Việt"}, ensure_ascii=False), encoding="utf-8")
    inst.inject_opencode_mcp_json(p, "/c", ["mcp"])
    expected = {"name": "Tiếng Việt", "mcp": {"servers": {"agent-system": {"type": "local", "command": ["/c", "mcp"]}}}}
    assert p.read_text(encoding="utf-8") == json.dumps(expected, indent=2, ensure_ascii=False) + "\n"


# ───────────────────────────── ingestion ─────────────────────────────


def _manifest(root: Path, **kw: Any) -> ProjectManifest:
    fields: dict[str, Any] = dict(
        root_path=str(root),
        primary_language="Python",
        tech_stack=["Python"],
        test_framework=None,
        build_commands={},
        documentation_files=[],
        detected_rules=[],
        extra_metadata={},
    )
    fields.update(kw)
    return ProjectManifest(**fields)


DEFAULT_RULES_PY = (
    "# Project Rules: Python\n"
    "\n"
    "## 1. Environment & Tech Stack\n"
    "- **Primary Language:** Python\n"
    "- **Core Stack:** Python\n"
    "\n"
    "## 2. Standard Commands\n"
    "```bash\n"
    "# No custom build/test commands detected\n"
    "```\n"
    "\n"
    "## 3. Core Coding Conventions\n"
    "- Maintain clean architecture and modular separation.\n"
    "- Ensure all unit and integration tests pass before handoff.\n"
    "- Adhere to official language conventions and safe error handling.\n"
)


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("AGENT_SYSTEM_NO_EMBED", "1")
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path / "dbdir"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return tmp_path


def _q(db: Path, sql: str, args: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    con = sqlite3.connect(db)
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


def _exec(db: Path, sql: str, args: tuple[Any, ...] = ()) -> None:
    con = sqlite3.connect(db)
    try:
        con.execute(sql, args)
        con.commit()
    finally:
        con.close()


def _checkout(root: Path) -> str:
    return os.path.normcase(str(root.resolve()))


def _prefix(root: Path) -> str:
    return hashlib.sha256(os.fsencode(_checkout(root))).hexdigest() + ":"


def _spy_read(monkeypatch: pytest.MonkeyPatch, hook: Any = None) -> dict[str, int]:
    original = KnowledgeIngester._read_document
    count = {"n": 0}

    def wrapper(path: Path) -> tuple[bytes, str | None]:
        count["n"] += 1
        if count["n"] > 60:
            raise AssertionError("ingestion loop did not converge")
        if hook is not None:
            hook(count["n"], path)
        return original(path)

    monkeypatch.setattr(KnowledgeIngester, "_read_document", staticmethod(wrapper))
    return count


def test_chunk_markdown_exact_boundaries(tmp_path: Path) -> None:
    ing = KnowledgeIngester(root_path=tmp_path, db_path=tmp_path / "m.db")
    content = "intro line\n# Title\nbody1\n## Sub A\nbody2\n### Not a heading\nbody3\n#Tight\n##  Spaced  \nbody4\n"
    assert ing._chunk_markdown(content) == [
        ("Overview", "intro line"),
        ("Title", "body1"),
        ("Sub A", "body2\n### Not a heading\nbody3\n#Tight"),
        ("Spaced", "body4"),
    ]


def test_chunk_markdown_skips_blank_sections_and_handles_empty(tmp_path: Path) -> None:
    ing = KnowledgeIngester(root_path=tmp_path, db_path=tmp_path / "m.db")
    assert ing._chunk_markdown("# Empty\n\n# Full\nx\n") == [("Full", "x")]
    assert ing._chunk_markdown("") == []
    assert ing._chunk_markdown("no heading here") == [("Overview", "no heading here")]


def test_synthesize_rules_full_manifest_exact(tmp_path: Path) -> None:
    ing = KnowledgeIngester(root_path=tmp_path, db_path=tmp_path / "m.db")
    m = _manifest(
        tmp_path,
        tech_stack=["Python", "FastAPI", "pytest", "Docker"],
        test_framework="pytest",
        build_commands={"test": "pytest tests/ -v", "run": "uvicorn app:main"},
        detected_rules=["- Always write type hints", "* Keep functions short", "- Always write type hints", "Never log secrets"],
    )
    expected = "\n".join(
        [
            "# Project Rules: Python",
            "",
            "## 1. Environment & Tech Stack",
            "- **Primary Language:** Python",
            "- **Core Stack:** Python, FastAPI, pytest, Docker",
            "- **Test Framework:** pytest",
            "",
            "## 2. Standard Commands",
            "```bash",
            "# test",
            "pytest tests/ -v",
            "# run",
            "uvicorn app:main",
            "```",
            "",
            "## 3. Core Coding Conventions",
            "- Always write type hints",
            "- Keep functions short",
            "- Never log secrets",
            "",
        ]
    )
    assert ing._synthesize_rules(m) == expected


def test_synthesize_rules_defaults_exact(tmp_path: Path) -> None:
    ing = KnowledgeIngester(root_path=tmp_path, db_path=tmp_path / "m.db")
    m = _manifest(tmp_path, primary_language="Unknown", tech_stack=[])
    assert ing._synthesize_rules(m) == DEFAULT_RULES_PY.replace("Python", "Repository").replace("Core Stack:** Repository", "Core Stack:** Standard")


def test_synthesize_rules_caps_stack_and_rules(tmp_path: Path) -> None:
    ing = KnowledgeIngester(root_path=tmp_path, db_path=tmp_path / "m.db")
    m = _manifest(
        tmp_path,
        tech_stack=[f"T{i}" for i in range(1, 12)],
        detected_rules=[f"- R{i}" for i in range(1, 11)],
    )
    text = ing._synthesize_rules(m)
    assert "- **Core Stack:** " + ", ".join(f"T{i}" for i in range(1, 11)) + "\n" in text
    assert "T11" not in text
    assert [ln for ln in text.splitlines() if ln.startswith("- R")] == [f"- R{i}" for i in range(1, 9)]


def test_read_document_fingerprint_and_bounds(tmp_path: Path) -> None:
    missing = tmp_path / "nope.md"
    assert KnowledgeIngester._read_document(missing) == (b"", None)
    small = tmp_path / "s.md"
    small.write_bytes(b"hello")
    data, fp = KnowledgeIngester._read_document(small)
    assert data == b"hello"
    assert fp == f"{hashlib.sha256(b'hello').hexdigest()}:5"
    big = tmp_path / "big.md"
    big.write_bytes(b"a" * (MAX_DOC_READ_BYTES + 10))
    data, fp = KnowledgeIngester._read_document(big)
    assert len(data) == MAX_DOC_READ_BYTES
    assert fp == f"{hashlib.sha256(b'a' * MAX_DOC_READ_BYTES).hexdigest()}:{MAX_DOC_READ_BYTES + 10}"


def test_constructor_defaults_and_db_resolution(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = env / "repo"
    root.mkdir()
    monkeypatch.chdir(root)
    monkeypatch.delenv("AGENT_SYSTEM_DB_DIR")  # workspace default, not the env override
    assert KnowledgeIngester().root_path == root.resolve()
    legacy = KnowledgeIngester(root_path=root)
    assert legacy.db_path is None  # resolved at ingest time
    assert KnowledgeIngester(root_path=root, memory_only=True).db_path is None
    explicit = KnowledgeIngester(root_path=root, db_path=env / "x.db", memory_only=True)
    assert explicit.db_path == (env / "x.db").resolve()
    assert KnowledgeIngester(root_path=root, max_doc_files=-5).max_doc_files == 0
    assert KnowledgeIngester(root_path=root, max_doc_files="3").max_doc_files == 3  # type: ignore[arg-type]
    assert legacy.max_rules_bytes == 3072 and legacy.force is False and legacy.memory_only is False
    legacy.ingest(_manifest(root))
    assert (root / ".agent" / "memory.db").is_file()


def test_full_ingest_tier1_and_tier2_exact(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENT_SYSTEM_DB_DIR")  # workspace default, not the env override
    root = env / "repo"
    (root / "docs").mkdir(parents=True)
    raw = "# Intro\nHello world\n## Setup\nRun it.\n"
    (root / "docs" / "guide.md").write_bytes(raw.encode("utf-8"))
    manifest = _manifest(root, documentation_files=["docs/guide.md"], extra_metadata={"project_name": "My-App Name"})
    res = KnowledgeIngester(root_path=root).ingest(manifest)

    assert res.rules_path == root / ".agent" / "rules.md"
    assert res.plugin_path == root / "agent_plugin.json"
    rules_text = (root / ".agent" / "rules.md").read_text(encoding="utf-8")
    assert rules_text == DEFAULT_RULES_PY
    assert res.rules_bytes == len(rules_text.encode("utf-8"))
    assert (res.chunks_indexed, res.success, res.memory_only, res.files_skipped, res.chunks_skipped) == (2, True, False, 0, 0)
    assert Path(os.readlink(root / "AGENTS.md")) == Path(".agent/rules.md")

    plugin = {
        "name": "my_app_name",
        "version": "0.1.0",
        "description": "Domain rules and actions for Python project.",
        "rules_path": ".agent/rules.md",
        "entrypoint": "plugin.py",
        "actions": [],
        "critics": [],
    }
    assert (root / "agent_plugin.json").read_text(encoding="utf-8") == json.dumps(plugin, indent=2)

    db = root / ".agent" / "memory.db"
    checkout = _checkout(root)
    mem = _q(db, "SELECT item_id, category, content, score FROM memories ORDER BY item_id")
    assert mem == [
        ("doc:docs/guide.md:0", "brownfield_doc", "[docs/guide.md > Intro]\nHello world", 1),
        ("doc:docs/guide.md:1", "brownfield_doc", "[docs/guide.md > Setup]\nRun it.", 1),
    ]
    metas = [json.loads(r[0]) for r in _q(db, "SELECT metadata_json FROM semantic_memories ORDER BY item_id")]
    parent = "doc_parent:docs/guide.md"
    assert metas == [
        {"category": "brownfield_doc", "source": "docs/guide.md", "heading": "Intro", "source_task_id": parent, "checkout": checkout},
        {"category": "brownfield_doc", "source": "docs/guide.md", "heading": "Setup", "source_task_id": parent, "checkout": checkout},
    ]
    assert _q(db, "SELECT embedding FROM semantic_memories") == [(None,), (None,)]
    traces = _q(db, "SELECT task_id, step_index, action, observation, reward, done, metadata_json FROM traces")
    assert traces == [(parent, 0, "ingest_doc", raw, 1, 1, '{"kind":"brownfield_doc_parent"}')]
    size = len(raw.encode("utf-8"))
    assert _q(db, "SELECT checkout, rel_doc, fingerprint FROM checkout_documents") == [
        (checkout, "docs/guide.md", f"{hashlib.sha256(raw.encode()).hexdigest()}:{size}")
    ]


def test_non_private_db_uses_checkout_prefixed_ids(env: Path) -> None:
    root = env / "repo"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "g.md").write_text("# T\nbody\n", encoding="utf-8")
    db = env / "shared.db"
    KnowledgeIngester(root_path=root, db_path=db).ingest(_manifest(root, documentation_files=["docs/g.md"]))
    prefix = _prefix(root)
    assert _q(db, "SELECT item_id FROM memories") == [(f"doc:{prefix}docs/g.md:0",)]
    meta = json.loads(_q(db, "SELECT metadata_json FROM memories")[0][0])
    assert meta["source_task_id"] == f"doc_parent:{prefix}docs/g.md"
    assert _q(db, "SELECT task_id FROM traces") == [(f"doc_parent:{prefix}docs/g.md",)]


def test_memory_only_run_touches_no_tier1_files(env: Path) -> None:
    root = env / "repo"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "g.md").write_text("# T\nbody\n", encoding="utf-8")
    ing = KnowledgeIngester(root_path=root, memory_only=True)
    res = ing.ingest(_manifest(root, documentation_files=["docs/g.md"]))
    assert res.rules_path == Path("<memory-only>")
    assert res.plugin_path == Path("<memory-only>")
    assert res.rules_bytes == 0 and res.memory_only is True and res.chunks_indexed == 1
    assert sorted(p.name for p in root.iterdir()) == ["docs"]
    assert _q(env / "dbdir" / "agent_system.db", "SELECT count(*) FROM memories") == [(1,)]


def test_tier1_respects_max_rules_bytes(env: Path) -> None:
    root = env / "repo"
    root.mkdir()
    KnowledgeIngester(root_path=root, max_rules_bytes=120).ingest(_manifest(root))
    # Windows writes CRLF via text mode; normalise so the byte bound is checked on LF content.
    text = (root / ".agent" / "rules.md").read_bytes().decode("utf-8").replace("\r\n", "\n").encode("utf-8")
    assert len(text) <= 120
    assert text.decode("utf-8") == StructuralTruncator.truncate_text(DEFAULT_RULES_PY, max_bytes=120)


def test_nonexistent_root_is_created(env: Path) -> None:
    root = env / "new" / "repo"
    res = KnowledgeIngester(root_path=root).ingest(_manifest(root))
    assert res.rules_path.is_file() and res.plugin_path.is_file()


def test_existing_agents_md_and_plugin_are_not_overwritten(env: Path) -> None:
    root = env / "repo"
    root.mkdir()
    (root / "AGENTS.md").write_text("mine\n", encoding="utf-8")
    (root / "agent_plugin.json").write_text("{}", encoding="utf-8")
    KnowledgeIngester(root_path=root).ingest(_manifest(root))
    assert (root / "AGENTS.md").read_text(encoding="utf-8") == "mine\n"
    assert (root / "agent_plugin.json").read_text(encoding="utf-8") == "{}"


def test_agents_md_falls_back_to_copy_when_symlink_fails(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = env / "repo"
    root.mkdir()

    def no_symlinks(self: Path, target: Any, target_is_directory: bool = False) -> None:
        raise OSError("symlinks disabled")

    monkeypatch.setattr(Path, "symlink_to", no_symlinks)
    KnowledgeIngester(root_path=root).ingest(_manifest(root))
    agents = root / "AGENTS.md"
    assert not agents.is_symlink()
    assert agents.read_text(encoding="utf-8") == (root / ".agent" / "rules.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("project_name", "root_name", "expected"),
    [
        ("My-App Name", "repo", "my_app_name"),
        ("Hello", "repo", "hello"),
        ("", "Cool-Repo", "cool_repo"),
        ("123-bad", "repo", "project_plugin"),
    ],
)
def test_plugin_manifest_name_derivation(env: Path, project_name: str, root_name: str, expected: str) -> None:
    root = env / root_name
    root.mkdir()
    KnowledgeIngester(root_path=root).ingest(_manifest(root, extra_metadata={"project_name": project_name} if project_name else {}))
    data = json.loads((root / "agent_plugin.json").read_text(encoding="utf-8"))
    assert data["name"] == expected
    assert data["version"] == "0.1.0" and data["entrypoint"] == "plugin.py"


def test_plugin_manifest_text_is_indented_json(env: Path) -> None:
    root = env / "repo"
    root.mkdir()
    KnowledgeIngester(root_path=root).ingest(_manifest(root, extra_metadata={"project_name": "123-bad"}))
    expected = {
        "name": "project_plugin",
        "version": "0.1.0",
        "description": "Domain rules and actions for Python project.",
        "rules_path": ".agent/rules.md",
        "entrypoint": "plugin.py",
        "actions": [],
        "critics": [],
    }
    assert (root / "agent_plugin.json").read_text(encoding="utf-8") == json.dumps(expected, indent=2)


def test_doc_read_error_on_reread_skips_document(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = env / "repo"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "g.md").write_text("# T\nbody\n", encoding="utf-8")

    def hook(n: int, path: Path) -> None:
        if n == 2:
            raise OSError("vanished between reads")

    _spy_read(monkeypatch, hook)
    res = KnowledgeIngester(root_path=root, db_path=env / "m.db").ingest(_manifest(root, documentation_files=["docs/g.md"]))
    assert res.chunks_indexed == 0
    assert _q(env / "m.db", "SELECT count(*) FROM memories") == [(0,)]


def test_file_changed_between_reads_is_reindexed(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = env / "repo"
    (root / "docs").mkdir(parents=True)
    doc = root / "docs" / "g.md"
    doc.write_text("# Old\nold body\n", encoding="utf-8")

    def hook(n: int, path: Path) -> None:
        if n == 2:
            doc.write_text("# New\nnew body\n", encoding="utf-8")

    _spy_read(monkeypatch, hook)
    res = KnowledgeIngester(root_path=root, db_path=env / "m.db").ingest(_manifest(root, documentation_files=["docs/g.md"]))
    assert res.chunks_indexed == 1
    assert _q(env / "m.db", "SELECT content FROM memories") == [("[docs/g.md > New]\nnew body",)]


def test_concurrent_checkout_row_change_is_retried(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = env / "repo"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "g.md").write_text("# T\nbody\n", encoding="utf-8")
    db = env / "m.db"
    checkout = _checkout(root)

    def hook(n: int, path: Path) -> None:
        if n == 1:
            _exec(db, "INSERT OR REPLACE INTO checkout_documents VALUES(?,?,?)", (checkout, "docs/g.md", "stale:0"))

    _spy_read(monkeypatch, hook)
    res = KnowledgeIngester(root_path=root, db_path=db).ingest(_manifest(root, documentation_files=["docs/g.md"]))
    assert res.chunks_indexed == 1
    assert _q(db, "SELECT count(*) FROM memories") == [(1,)]


@pytest.mark.skipif(os.name == "nt", reason="Windows env vars are case-insensitive; POSIX unreadable-stat semantics")
def test_document_replaced_by_regular_file_is_kept_on_unreadable_stat(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = env / "repo"
    (root / "blocker").mkdir(parents=True)
    (root / "blocker" / "b.md").write_text("# B\nbody b\n", encoding="utf-8")
    (root / "z.md").write_text("# Z\nbody z\n", encoding="utf-8")
    db = env / "m.db"
    ing = KnowledgeIngester(root_path=root, db_path=db)
    ing.ingest(_manifest(root, documentation_files=["blocker/b.md", "z.md"]))
    assert _q(db, "SELECT count(*) FROM memories") == [(2,)]

    (root / "blocker" / "b.md").unlink()
    (root / "blocker").rmdir()
    (root / "blocker").write_text("now a file", encoding="utf-8")
    (root / "z.md").unlink()
    KnowledgeIngester(root_path=root, db_path=db).ingest(_manifest(root, documentation_files=[]))
    assert _q(db, "SELECT source FROM (SELECT json_extract(metadata_json, '$.source') AS source FROM memories)") == [("blocker/b.md",)]


def test_unselected_existing_doc_is_kept_and_later_stale_doc_cleared(env: Path) -> None:
    root = env / "repo"
    (root / "docs").mkdir(parents=True)
    (root / "a_keep.md").write_text("# K\nkeep\n", encoding="utf-8")
    (root / "z_gone.md").write_text("# G\ngone\n", encoding="utf-8")
    db = env / "m.db"
    KnowledgeIngester(root_path=root, db_path=db).ingest(_manifest(root, documentation_files=["a_keep.md", "z_gone.md"]))
    (root / "z_gone.md").unlink()
    KnowledgeIngester(root_path=root, db_path=db).ingest(_manifest(root, documentation_files=[]))
    sources = [r[0] for r in _q(db, "SELECT json_extract(metadata_json, '$.source') FROM memories")]
    assert sources == ["a_keep.md"]
    assert _q(db, "SELECT rel_doc FROM checkout_documents") == [("a_keep.md",)]


def test_removed_documents_are_cleared_and_unchanged_skipped(env: Path) -> None:
    root = env / "repo"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "g.md").write_text("# A\na\n## B\nb\n", encoding="utf-8")
    db = env / "m.db"
    ing = KnowledgeIngester(root_path=root, db_path=db)
    first = ing.ingest(_manifest(root, documentation_files=["docs/g.md"]))
    assert first.chunks_indexed == 2 and first.files_skipped == 0
    second = KnowledgeIngester(root_path=root, db_path=db).ingest(_manifest(root, documentation_files=["docs/g.md"]))
    assert (second.chunks_indexed, second.files_skipped) == (0, 1)
    assert _q(db, "SELECT count(*) FROM memories") == [(2,)]
    (root / "docs" / "g.md").unlink()
    gone = KnowledgeIngester(root_path=root, db_path=db).ingest(_manifest(root, documentation_files=[]))
    assert (gone.chunks_indexed, gone.files_skipped) == (0, 0)
    assert _q(db, "SELECT count(*) FROM memories") == [(0,)]
    assert _q(db, "SELECT count(*) FROM checkout_documents") == [(0,)]
    assert _q(db, "SELECT count(*) FROM traces") == [(0,)]


def test_changed_document_replaces_old_chunks(env: Path) -> None:
    root = env / "repo"
    (root / "docs").mkdir(parents=True)
    doc = root / "docs" / "g.md"
    doc.write_text("# A\na\n## B\nb\n", encoding="utf-8")
    db = env / "m.db"
    KnowledgeIngester(root_path=root, db_path=db).ingest(_manifest(root, documentation_files=["docs/g.md"]))
    doc.write_text("# Only\nnew\n", encoding="utf-8")
    res = KnowledgeIngester(root_path=root, db_path=db).ingest(_manifest(root, documentation_files=["docs/g.md"]))
    assert (res.chunks_indexed, res.files_skipped) == (1, 0)
    assert _q(db, "SELECT content FROM memories") == [("[docs/g.md > Only]\nnew",)]


def test_force_reindexes_unchanged_document(env: Path) -> None:
    root = env / "repo"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "g.md").write_text("# A\na\n", encoding="utf-8")
    db = env / "m.db"
    m = _manifest(root, documentation_files=["docs/g.md"])
    KnowledgeIngester(root_path=root, db_path=db).ingest(m)
    res = KnowledgeIngester(root_path=root, db_path=db, force=True).ingest(m)
    assert (res.chunks_indexed, res.files_skipped) == (1, 0)
    assert _q(db, "SELECT count(*) FROM memories") == [(1,)]


def test_max_doc_files_caps_indexed_documents(env: Path) -> None:
    root = env / "repo"
    root.mkdir()
    (root / "a.md").write_text("# A\na\n", encoding="utf-8")
    (root / "b.md").write_text("# B\nb\n", encoding="utf-8")
    db = env / "m.db"
    m = _manifest(root, documentation_files=["a.md", "b.md"])
    assert KnowledgeIngester(root_path=root, db_path=db, max_doc_files=1).ingest(m).chunks_indexed == 1
    assert _q(db, "SELECT item_id FROM memories") == [(f"doc:{_prefix(root)}a.md:0",)]
    assert KnowledgeIngester(root_path=root, db_path=env / "n.db", max_doc_files=-5).ingest(m).chunks_indexed == 0


def test_invalid_utf8_bytes_are_ignored_not_fatal(env: Path) -> None:
    root = env / "repo"
    root.mkdir()
    (root / "bad.md").write_bytes(b"\xff# Bad\nbody \xfe\n")
    db = env / "m.db"
    res = KnowledgeIngester(root_path=root, db_path=db).ingest(_manifest(root, documentation_files=["bad.md"]))
    assert res.chunks_indexed == 1
    assert _q(db, "SELECT content FROM memories") == [("[bad.md > Bad]\nbody",)]


def test_empty_document_never_calls_embedder(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = env / "repo"
    root.mkdir()
    (root / "empty.md").write_text("", encoding="utf-8")
    calls: list[list[str]] = []

    def fake_embed(texts: list[str], query: bool = False) -> list[list[float]]:
        calls.append(list(texts))
        return [[0.0] for _ in texts]

    monkeypatch.setattr(embedder, "embed", fake_embed)
    res = KnowledgeIngester(root_path=root, db_path=env / "m.db").ingest(_manifest(root, documentation_files=["empty.md"]))
    assert res.chunks_indexed == 0
    assert calls == []


def test_embedded_vectors_are_packed_per_chunk(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = env / "repo"
    root.mkdir()
    (root / "v.md").write_text("# A\na\n## B\nb\n", encoding="utf-8")
    db = env / "m.db"

    def fake_embed(texts: list[str], query: bool = False) -> list[list[float]]:
        return [[float(i), 0.5] for i, _ in enumerate(texts)]

    monkeypatch.setattr(embedder, "embed", fake_embed)
    KnowledgeIngester(root_path=root, db_path=db).ingest(_manifest(root, documentation_files=["v.md"]))
    rows = _q(db, "SELECT item_id, vec FROM memory_vectors ORDER BY item_id")
    assert rows == [
        (f"doc:{_prefix(root)}v.md:0", embedder.pack([0.0, 0.5])),
        (f"doc:{_prefix(root)}v.md:1", embedder.pack([1.0, 0.5])),
    ]
    emb = _q(db, "SELECT embedding FROM semantic_memories ORDER BY item_id")
    assert emb == [(embedder.pack([0.0, 0.5]),), (embedder.pack([1.0, 0.5]),)]


def test_large_document_observation_is_bounded_to_parent_budget(env: Path) -> None:
    root = env / "repo"
    root.mkdir()
    raw = "# Big\n" + "line of text\n" * 3000
    (root / "big.md").write_text(raw, encoding="utf-8", newline="\n")
    db = env / "m.db"
    KnowledgeIngester(root_path=root, db_path=db).ingest(_manifest(root, documentation_files=["big.md"]))
    obs = _q(db, "SELECT observation FROM traces")[0][0]
    assert obs == StructuralTruncator.truncate_text(raw, max_bytes=ContextBudget.EPISODIC_PARENT_BYTES)
    assert len(obs.encode("utf-8")) <= ContextBudget.EPISODIC_PARENT_BYTES


# ───────────────────────────── registry ─────────────────────────────

PLUGIN_OK = "from agent_system.sdk.contracts import BasePlugin\n\n\nclass DemoPlugin(BasePlugin):\n    def on_load(self):\n        self.loaded = True\n"
PIPE_SRC = '''
from agent_system.sdk.contracts import BasePlugin


class PipePlugin(BasePlugin):
    def __init__(self, manifest, context=None):
        super().__init__(manifest, context)
        self.seen = []

    def on_before_plan(self, initial_state, goal):
        if initial_state == "boom":
            raise RuntimeError("before-bad")
        self.seen.append(("before", initial_state, goal))

    def on_after_plan(self, plan):
        if plan == "boom":
            raise RuntimeError("after-bad")
        if plan == "skip":
            return None
        return ("decorated", plan)

    def on_critic_report(self, report):
        if report == "boom":
            raise RuntimeError("critic-bad")
        return ("critic", report)
'''


def _project(root: Path, manifest: dict[str, Any], files: dict[str, str] | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "agent_plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    for rel, text in (files or {}).items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return root


def test_whitelist_checks_every_root(tmp_path: Path) -> None:
    reg = PluginRegistry(allowed_roots=[tmp_path / "a", tmp_path / "b"])
    assert reg._is_path_whitelisted(tmp_path / "b" / "x") is True
    assert reg._is_path_whitelisted(tmp_path / "c") is False


def test_discover_manifest_rejects_outside_root_with_message(tmp_path: Path) -> None:
    reg = PluginRegistry(allowed_roots=[tmp_path / "allowed"])
    with pytest.raises(PermissionError, match="Security violation: path .* outside whitelisted directories"):
        reg.discover_manifest(tmp_path / "elsewhere")


def test_discover_manifest_fallback_filename_and_parse_warning(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    reg = PluginRegistry(allowed_roots=[tmp_path])
    d = tmp_path / "dot"
    (d / ".agent").mkdir(parents=True)
    (d / ".agent" / "plugin.json").write_text(json.dumps({"name": "fallback", "priority": 7}), encoding="utf-8")
    m = reg.discover_manifest(d)
    assert m is not None and m.name == "fallback" and m.priority == 7
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "agent_plugin.json").write_text("{nope", encoding="utf-8")
    assert reg.discover_manifest(bad) is None
    assert "Warning: Failed to parse plugin manifest" in capsys.readouterr().err


def test_load_plugin_from_directory_builds_context(tmp_path: Path) -> None:
    root = _project(
        tmp_path / "rules-only",
        {"name": "rules-only", "rules_path": ".agent/rules.md", "metadata": {"k": "v"}},
        {".agent/rules.md": "RULE ONE\n"},
    )
    reg = PluginRegistry(allowed_roots=[tmp_path])
    plugin = reg.load_plugin(root)
    assert type(plugin) is BasePlugin
    assert plugin.context is not None
    assert plugin.context.project_root == root.resolve()
    assert plugin.context.rules_content == "RULE ONE\n"
    assert plugin.context.metadata == {"k": "v"}
    assert plugin.get_rules() == "RULE ONE\n"
    assert reg.get_plugin("rules-only") is plugin


def test_load_plugin_from_manifest_file_uses_parent_as_root(tmp_path: Path) -> None:
    root = _project(tmp_path / "file-load", {"name": "fl", "rules_path": "r.md"}, {"r.md": "FILE RULES"})
    reg = PluginRegistry(allowed_roots=[tmp_path])
    plugin = reg.load_plugin(root / "agent_plugin.json")
    assert plugin is not None and plugin.manifest.name == "fl"
    assert plugin.context is not None and plugin.context.project_root == root.resolve()
    assert plugin.context.rules_content == "FILE RULES"


def test_corrupted_manifest_file_warns_and_returns_none(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = tmp_path / "agent_plugin.json"
    f.write_text("{broken", encoding="utf-8")
    reg = PluginRegistry(allowed_roots=[tmp_path])
    assert reg.load_plugin(f) is None
    assert f"Warning: Corrupted manifest file '{f.resolve()}'" in capsys.readouterr().err


def test_load_plugin_none_for_missing_or_manifestless_paths(tmp_path: Path) -> None:
    reg = PluginRegistry(allowed_roots=[tmp_path])
    empty = tmp_path / "empty"
    empty.mkdir()
    assert reg.load_plugin(empty) is None
    assert reg.load_plugin(tmp_path / "nothing-here") is None


def test_missing_rules_file_yields_empty_rules(tmp_path: Path) -> None:
    root = _project(tmp_path / "norules", {"name": "nr", "rules_path": "missing.md"})
    plugin = PluginRegistry(allowed_roots=[tmp_path]).load_plugin(root)
    assert plugin is not None and plugin.context is not None
    assert plugin.context.rules_content == ""
    assert plugin.get_rules() == ""


def test_rules_are_truncated_to_budget(tmp_path: Path) -> None:
    raw = "".join(f"rule line number {i:05d}\n" for i in range(400))
    root = _project(tmp_path / "big", {"name": "big", "rules_path": "r.md"}, {"r.md": raw})
    plugin = PluginRegistry(allowed_roots=[tmp_path]).load_plugin(root)
    assert plugin is not None and plugin.context is not None
    assert plugin.context.rules_content == StructuralTruncator.truncate_text(raw, max_bytes=3072)
    assert len(plugin.context.rules_content.encode("utf-8")) <= 3072


def test_dotted_module_entrypoint_loads_package_file(tmp_path: Path) -> None:
    root = _project(tmp_path / "dotted", {"name": "dm", "entrypoint": "pkg.mod:DemoPlugin"}, {"pkg/mod.py": PLUGIN_OK})
    plugin = PluginRegistry(allowed_roots=[tmp_path]).load_plugin(root)
    assert plugin is not None and isinstance(plugin, BasePlugin) and getattr(plugin, "loaded", False) is True


def test_explicit_py_entrypoint_loads(tmp_path: Path) -> None:
    root = _project(tmp_path / "pyext", {"name": "pe", "entrypoint": "plugin.py:DemoPlugin"}, {"plugin.py": PLUGIN_OK})
    plugin = PluginRegistry(allowed_roots=[tmp_path]).load_plugin(root)
    assert plugin is not None and getattr(plugin, "loaded", False) is True


def test_missing_entrypoint_file_warns(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _project(tmp_path / "noep", {"name": "ne", "entrypoint": "absent.py:DemoPlugin"})
    assert PluginRegistry(allowed_roots=[tmp_path]).load_plugin(root) is None
    err = capsys.readouterr().err
    assert "Warning: Plugin entrypoint file" in err and "not found or not whitelisted." in err


def test_entrypoint_escaping_project_root_is_refused_even_if_present(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "outside.py").write_text(PLUGIN_OK, encoding="utf-8")
    root = _project(tmp_path / "proj", {"name": "esc", "entrypoint": "../outside.py:DemoPlugin"})
    reg = PluginRegistry(allowed_roots=[root])
    assert reg.load_plugin(root) is None
    assert "not found or not whitelisted." in capsys.readouterr().err


def test_spec_build_failure_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    root = _project(tmp_path / "spec", {"name": "sp", "entrypoint": "plugin:DemoPlugin"}, {"plugin.py": PLUGIN_OK})
    monkeypatch.setattr(importlib.util, "spec_from_file_location", lambda *a, **k: None)
    assert PluginRegistry(allowed_roots=[tmp_path]).load_plugin(root) is None
    assert "Warning: Cannot build import spec for" in capsys.readouterr().err


def test_module_exception_is_reported_with_entrypoint(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _project(tmp_path / "boom", {"name": "bm", "entrypoint": "plugin:DemoPlugin"}, {"plugin.py": "raise RuntimeError('boom')\n"})
    assert PluginRegistry(allowed_roots=[tmp_path]).load_plugin(root) is None
    assert "Warning: Failed to load plugin entrypoint 'plugin:DemoPlugin': boom" in capsys.readouterr().err


def test_missing_class_is_reported_as_not_inheriting(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _project(tmp_path / "miss", {"name": "ms", "entrypoint": "plugin:DemoPlugin"}, {"plugin.py": "x = 1\n"})
    assert PluginRegistry(allowed_roots=[tmp_path]).load_plugin(root) is None
    assert "Warning: Class 'DemoPlugin' does not inherit from BasePlugin." in capsys.readouterr().err


def test_plain_class_is_reported_as_not_inheriting(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _project(tmp_path / "plain", {"name": "pl", "entrypoint": "plugin:DemoPlugin"}, {"plugin.py": "class DemoPlugin:\n    pass\n"})
    assert PluginRegistry(allowed_roots=[tmp_path]).load_plugin(root) is None
    assert "Warning: Class 'DemoPlugin' does not inherit from BasePlugin." in capsys.readouterr().err


def test_class_name_with_extra_colon_is_not_found(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _project(tmp_path / "colon", {"name": "co", "entrypoint": "plugin:DemoPlugin:extra"}, {"plugin.py": PLUGIN_OK})
    assert PluginRegistry(allowed_roots=[tmp_path]).load_plugin(root) is None
    assert "Warning: Class 'DemoPlugin:extra' does not inherit from BasePlugin." in capsys.readouterr().err


def test_plugin_receives_context_and_manifest(tmp_path: Path) -> None:
    root = _project(tmp_path / "ctx", {"name": "cx", "entrypoint": "plugin:DemoPlugin", "rules_path": "r.md"}, {"plugin.py": PLUGIN_OK, "r.md": "R"})
    plugin = PluginRegistry(allowed_roots=[tmp_path]).load_plugin(root)
    assert plugin is not None and plugin.context is not None
    assert plugin.context.project_root == root.resolve()
    assert plugin.context.rules_content == "R"
    assert plugin.manifest.name == "cx"


def test_unload_unknown_is_noop_and_failing_hook_warns(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    reg = PluginRegistry(allowed_roots=[tmp_path])
    reg.unload_plugin("missing")
    root = _project(tmp_path / "unl", {"name": "unl", "entrypoint": "plugin:UnloadPlugin"}, {"plugin.py": (
        "from agent_system.sdk.contracts import BasePlugin\n\n\nclass UnloadPlugin(BasePlugin):\n    def on_unload(self):\n        raise RuntimeError('boom')\n"
    )})
    assert reg.load_plugin(root) is not None
    reg.unload_plugin("unl")
    assert "Warning: Error during plugin 'unl' on_unload(): boom" in capsys.readouterr().err
    assert reg.get_plugin("unl") is None


def test_discover_and_load_all_order_and_filters(tmp_path: Path) -> None:
    ws = _project(tmp_path / "ws", {"name": "ws"})
    _project(ws / "b_proj", {"name": "b_proj"})
    _project(ws / "a_proj", {"name": "a_proj"})
    _project(ws / ".hidden", {"name": "hidden"})
    (ws / "stray").mkdir()
    reg = PluginRegistry(allowed_roots=[tmp_path])
    loaded = reg.discover_and_load_all(ws)
    assert [p.manifest.name for p in loaded] == ["ws", "a_proj", "b_proj"]


def test_discover_and_load_all_refuses_outside_root(tmp_path: Path) -> None:
    reg = PluginRegistry(allowed_roots=[tmp_path / "other"])
    with pytest.raises(PermissionError, match="Security violation: path"):
        reg.discover_and_load_all(tmp_path / "ws")


def test_project_rules_join_and_budget(tmp_path: Path) -> None:
    a = _project(tmp_path / "pa", {"name": "pa", "rules_path": "r.md"}, {"r.md": "A rules"})
    b = _project(tmp_path / "pb", {"name": "pb", "rules_path": "r.md"}, {"r.md": "B rules"})
    reg = PluginRegistry(allowed_roots=[tmp_path])
    reg.load_plugin(a)
    reg.load_plugin(b)
    assert reg.get_project_rules() == "A rules\n\nB rules"
    assert reg.get_project_rules(max_bytes=5) == StructuralTruncator.truncate_text("A rules\n\nB rules", max_bytes=5)


def test_pipe_hooks_pass_values_and_replace_only_non_none(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _project(tmp_path / "pipe", {"name": "pipe", "entrypoint": "plugin:PipePlugin"}, {"plugin.py": PIPE_SRC})
    reg = PluginRegistry(allowed_roots=[tmp_path])
    plugin = reg.load_plugin(root)
    assert plugin is not None

    reg.trigger_before_plan("init", "goal")
    assert getattr(plugin, "seen") == [("before", "init", "goal")]  # noqa: B009

    assert reg.trigger_after_plan("p") == ("decorated", "p")
    assert reg.trigger_after_plan("skip") == "skip"
    assert reg.trigger_critic_report("r") == ("critic", "r")  # type: ignore[comparison-overlap]


def test_pipe_hook_exceptions_are_contained_and_named(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _project(tmp_path / "pipe2", {"name": "pipe", "entrypoint": "plugin:PipePlugin"}, {"plugin.py": PIPE_SRC})
    reg = PluginRegistry(allowed_roots=[tmp_path])
    reg.load_plugin(root)
    assert reg.trigger_before_plan("boom", "g") is None
    assert "Warning: Exception in plugin 'pipe' on_before_plan: before-bad" in capsys.readouterr().err
    assert reg.trigger_after_plan("boom") == "boom"
    assert "Warning: Exception in plugin 'pipe' on_after_plan: after-bad" in capsys.readouterr().err
    assert reg.trigger_critic_report("boom") == "boom"  # type: ignore[comparison-overlap]
    assert "Warning: Exception in plugin 'pipe' on_critic_report: critic-bad" in capsys.readouterr().err


# ───────────────────────────── contracts ─────────────────────────────


def test_manifest_from_dict_keeps_all_known_fields_and_drops_unknown() -> None:
    m = PluginManifest.from_dict({"name": "x", "priority": 5, "critics": ["c"], "actions": ["a"], "junk": 1})
    assert (m.name, m.priority, m.critics, m.actions) == ("x", 5, ["c"], ["a"])
    assert not hasattr(m, "junk")


def test_base_plugin_rules_without_context_are_empty() -> None:
    assert BasePlugin(PluginManifest(name="x")).get_rules() == ""
    from agent_system.sdk.contracts import ProjectContext

    plugin = BasePlugin(PluginManifest(name="x"), ProjectContext(project_root=Path("."), rules_content="R"))
    assert plugin.get_rules() == "R"


# ───────────────────────────── wizard ─────────────────────────────

HEADER = "=" * 60 + "\n🚀 Agent System Project Setup Wizard\n" + "=" * 60 + "\n"
DEFAULT_PROMPTS = (
    "1. Project Name (valid Python identifier) [my_proj]: "
    "2. Operating Prompt Rules summary (guidelines for the AI Agent) "
    "[Follow clean architecture, enforce type annotations, and maintain test coverage.]: "
    "3. Custom domain action names (comma-separated, optional) [init_step, execute_step]: "
    "4. Domain critic criteria (e.g. strict_types, clean_code) [strict_types]: "
)
SUCCESS_TAIL = (
    "\n📦 Scaffolding project SDK files...\n"
    "✅ Successfully configured project SDK!\n"
    "   Created: .agent/rules.md\n"
    "   Created: agent_plugin.json\n"
    "   Created: plugin.py\n\n"
)
DEFAULT_RULES_MD = (
    "# Project Operating Rules: my_proj\n\n"
    "## Core Guidelines\n"
    "- Follow clean architecture, enforce type annotations, and maintain test coverage.\n\n"
    "## Critic Expectations\n"
    "- Enforce compliance with `strict_types` criteria before handoff.\n"
)
DEFAULT_PLUGIN_PY = '''"""Project Plugin for my_proj."""

from __future__ import annotations

from typing import List
from agent_system.core.contracts import CriticProtocol
from agent_system.reasoning.transition import ActionDefinition
from agent_system.sdk.contracts import BasePlugin


class MyProjPlugin(BasePlugin):
    def on_load(self) -> None:
        """Hook called when plugin loads."""
        pass

    def on_unload(self) -> None:
        """Hook called when plugin unloads."""
        pass

    def get_actions(self) -> List[ActionDefinition]:
        return [
            ActionDefinition(
                name="init_step",
                cost=1.0,
                preconditions={"ready": True},
                effects={"init_step_done": True},
            ),
            ActionDefinition(
                name="execute_step",
                cost=1.0,
                preconditions={"ready": True},
                effects={"execute_step_done": True},
            ),
        ]

    def get_critics(self) -> List[CriticProtocol]:
        return []
'''
DEFAULT_MANIFEST = {
    "name": "my_proj",
    "version": "0.1.0",
    "description": "Domain SDK plugin for my_proj",
    "entrypoint": "plugin:MyProjPlugin",
    "rules_path": ".agent/rules.md",
    "actions": ["init_step", "execute_step"],
    "critics": ["strict_types"],
    "metadata": {"scaffolded_by": "agent-system-wizard"},
}


def _wizard(target: Path, answers: str) -> tuple[wiz.OnboardingWizard, io.StringIO]:
    out = io.StringIO()
    return wiz.OnboardingWizard(target_dir=target, stdin=io.StringIO(answers), stdout=out), out


def test_wizard_default_run_exact_transcript_and_files(tmp_path: Path) -> None:
    target = tmp_path / "my-proj"
    w, out = _wizard(target, "\n\n\n\n")
    assert w.run() is True
    # Native separators on Windows (".agent\\rules.md"); compare with forward slashes.
    assert out.getvalue().replace("\\", "/") == HEADER + DEFAULT_PROMPTS + SUCCESS_TAIL
    assert (target / ".agent" / "rules.md").read_text(encoding="utf-8") == DEFAULT_RULES_MD
    assert (target / "agent_plugin.json").read_text(encoding="utf-8") == json.dumps(DEFAULT_MANIFEST, indent=2)
    assert (target / "plugin.py").read_text(encoding="utf-8") == DEFAULT_PLUGIN_PY


def test_wizard_custom_answers_drive_outputs(tmp_path: Path) -> None:
    target = tmp_path / "work"
    w, _ = _wizard(target, "My_App\nCustom rule text\nrun, 9bad, ok_name\nclean_code\n")
    assert w.run() is True
    manifest = json.loads((target / "agent_plugin.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "My_App"
    assert manifest["entrypoint"] == "plugin:MyAppPlugin"
    assert manifest["actions"] == ["run", "ok_name"]
    assert manifest["critics"] == ["clean_code"]
    assert (target / ".agent" / "rules.md").read_text(encoding="utf-8") == (
        "# Project Operating Rules: My_App\n\n## Core Guidelines\n- Custom rule text\n\n## Critic Expectations\n"
        "- Enforce compliance with `clean_code` criteria before handoff.\n"
    )
    code = (target / "plugin.py").read_text(encoding="utf-8")
    assert "class MyAppPlugin(BasePlugin):" in code
    assert '                name="run",\n' in code and '                effects={"run_done": True},\n' in code
    assert '                name="ok_name",\n' in code


def test_wizard_empty_valid_actions_render_empty_list(tmp_path: Path) -> None:
    target = tmp_path / "noact"
    w, _ = _wizard(target, "\n\n9x, 1\n\n")
    assert w.run() is True
    assert json.loads((target / "agent_plugin.json").read_text(encoding="utf-8"))["actions"] == []
    assert "        return [\n        ]\n" in (target / "plugin.py").read_text(encoding="utf-8")


def test_wizard_invalid_identifier_prints_error_then_retries(tmp_path: Path) -> None:
    w, out = _wizard(tmp_path / "retry", "bad-name\nValid_one\n\n\n\n")
    assert w.run() is True
    text = out.getvalue()
    assert (
        "1. Project Name (valid Python identifier) [retry]: Error: Name must be a valid Python identifier "
        "(letters, digits, underscores, no leading digit).\n1. Project Name (valid Python identifier) [retry]: "
    ) in text
    assert json.loads((tmp_path / "retry" / "agent_plugin.json").read_text(encoding="utf-8"))["name"] == "Valid_one"


@pytest.mark.parametrize(
    ("dirname", "default"),
    [("my-proj", "my_proj"), ("Hello", "hello"), ("9-x", "my_project"), ("ok_name", "ok_name")],
)
def test_wizard_default_project_name_from_directory(tmp_path: Path, dirname: str, default: str) -> None:
    target = tmp_path / dirname
    w, out = _wizard(target, "\n\n\n\n")
    assert w.run() is True
    assert f"1. Project Name (valid Python identifier) [{default}]: " in out.getvalue()


def test_wizard_creates_missing_target_directories(tmp_path: Path) -> None:
    target = tmp_path / "new" / "proj"
    w, _ = _wizard(target, "\n\n\n\n")
    assert w.run() is True
    assert (target / "plugin.py").is_file()


def test_wizard_failure_rolls_back_created_files(tmp_path: Path) -> None:
    target = tmp_path / "proj"
    target.mkdir()
    (target / "plugin.py").mkdir()
    w, out = _wizard(target, "\n\n\n\n")
    assert w.run() is False
    text = out.getvalue()
    assert "\n❌ Error during setup: " in text and "Cleaning up..." in text
    assert not (target / ".agent").exists()
    assert not (target / "agent_plugin.json").exists()
    assert (target / "plugin.py").is_dir()


def test_wizard_eof_aborts_with_message_and_no_files(tmp_path: Path) -> None:
    target = tmp_path / "eof"
    w, out = _wizard(target, "\n")
    assert w.run() is False
    assert out.getvalue().endswith("\n⚠️  Setup aborted by user. Cleaning up...\n")
    assert not (target / ".agent").exists()


def test_wizard_print_defaults_and_writes_to_given_stream() -> None:
    out = io.StringIO()
    w = wiz.OnboardingWizard(target_dir=Path("."), stdin=io.StringIO(), stdout=out)
    w._print()
    w._print("x")
    assert out.getvalue() == "\nx\n"


def test_wizard_ask_prompt_default_and_strip(tmp_path: Path) -> None:
    out = io.StringIO()
    w = wiz.OnboardingWizard(target_dir=tmp_path, stdin=io.StringIO("  hi  \n\n"), stdout=out)
    assert w._ask("Q") == "hi"
    assert out.getvalue() == "Q: "
    out2 = io.StringIO()
    w2 = wiz.OnboardingWizard(target_dir=tmp_path, stdin=io.StringIO("\n"), stdout=out2)
    assert w2._ask("Q", default="D") == "D"
    assert out2.getvalue() == "Q [D]: "


def test_wizard_ask_validator_error_default_message(tmp_path: Path) -> None:
    out = io.StringIO()
    w = wiz.OnboardingWizard(target_dir=tmp_path, stdin=io.StringIO("bad\ngood\n"), stdout=out)
    assert w._ask("Q", validator=lambda s: s == "good") == "good"
    assert out.getvalue() == "Q: Error: Invalid input. Please try again.\nQ: "


def test_wizard_ask_eof_raises_with_exact_message(tmp_path: Path) -> None:
    w = wiz.OnboardingWizard(target_dir=tmp_path, stdin=io.StringIO(""), stdout=io.StringIO())
    with pytest.raises(EOFError) as info:
        w._ask("Q")
    assert str(info.value) == "Input stream closed prematurely."


def test_pascal_case_handles_dashes_and_underscores() -> None:
    assert wiz._pascal_case("my_app") == "MyApp"
    assert wiz._pascal_case("my-app") == "MyApp"
    assert wiz._pascal_case("a__b") == "AB"
    assert wiz._pascal_case("ALREADY_upper") == "AlreadyUpper"


def test_is_needed_detects_manifest_or_agent_dir(tmp_path: Path) -> None:
    assert wiz.OnboardingWizard(target_dir=tmp_path, stdin=io.StringIO(), stdout=io.StringIO()).is_needed() is True
    (tmp_path / ".agent").mkdir()
    assert wiz.OnboardingWizard(target_dir=tmp_path, stdin=io.StringIO(), stdout=io.StringIO()).is_needed() is False
    (tmp_path / ".agent").rmdir()
    (tmp_path / "agent_plugin.json").write_text("{}", encoding="utf-8")
    assert wiz.OnboardingWizard(target_dir=tmp_path, stdin=io.StringIO(), stdout=io.StringIO()).is_needed() is False


class _Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


class _Bare:
    def write(self, text: str) -> int:
        return len(text)

    def flush(self) -> None:
        return None


class _FlakyOut:
    """Accepts output until the success line, then fails once (simulates a broken pipe)."""

    def __init__(self) -> None:
        self.failed = False

    def write(self, text: str) -> int:
        if not self.failed and "Successfully" in text:
            self.failed = True
            raise OSError("stdout closed")
        return len(text)

    def flush(self) -> None:
        return None


def test_is_interactive_requires_tty_on_both_streams(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENT_SYSTEM_NO_WIZARD", raising=False)
    assert wiz.OnboardingWizard(target_dir=tmp_path, stdin=_Tty(), stdout=_Tty()).is_interactive() is True
    assert wiz.OnboardingWizard(target_dir=tmp_path, stdin=_Tty(), stdout=io.StringIO()).is_interactive() is False
    assert wiz.OnboardingWizard(target_dir=tmp_path, stdin=io.StringIO(), stdout=_Tty()).is_interactive() is False
    assert wiz.OnboardingWizard(target_dir=tmp_path, stdin=_Bare(), stdout=_Tty()).is_interactive() is False
    assert wiz.OnboardingWizard(target_dir=tmp_path, stdin=_Tty(), stdout=_Bare()).is_interactive() is False
    assert wiz.OnboardingWizard(target_dir=tmp_path, stdin=_Bare(), stdout=_Bare()).is_interactive() is False


@pytest.mark.parametrize("value", ["1", "true", "yes", "TRUE", "Yes"])
def test_is_interactive_env_opt_out_values(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("AGENT_SYSTEM_NO_WIZARD", value)
    assert wiz.OnboardingWizard(target_dir=tmp_path, stdin=_Tty(), stdout=_Tty()).is_interactive() is False


@pytest.mark.skipif(os.name == "nt", reason="Windows env vars are case-insensitive, so the lowercase name is the same variable")
def test_is_interactive_ignores_other_values_and_lowercase_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_SYSTEM_NO_WIZARD", "0")
    assert wiz.OnboardingWizard(target_dir=tmp_path, stdin=_Tty(), stdout=_Tty()).is_interactive() is True
    monkeypatch.delenv("AGENT_SYSTEM_NO_WIZARD")
    monkeypatch.setenv("agent_system_no_wizard", "1")
    assert wiz.OnboardingWizard(target_dir=tmp_path, stdin=_Tty(), stdout=_Tty()).is_interactive() is True


def test_rollback_removes_plugin_file_even_when_later_print_fails(tmp_path: Path) -> None:
    target = tmp_path / "proj"
    w = wiz.OnboardingWizard(target_dir=target, stdin=io.StringIO("\n\n\n\n"), stdout=_FlakyOut())
    assert w.run() is False
    assert not (target / ".agent").exists()
    assert not (target / "agent_plugin.json").exists()
    assert not (target / "plugin.py").exists()


# ───────────────────── ingestion: OS-independent CRLF witness ─────────────────────


def _windows_text_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    # Windows text mode: newline=None translates "\n" to "\r\n" on write. Simulated on any OS.
    real_open = Path.open

    def fake_open(self: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if "w" in mode and kwargs.get("newline") is None:
            kwargs["newline"] = "\r\n"
        return real_open(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fake_open)


def test_ingest_rules_on_disk_are_lf_and_rules_bytes_match_size_under_crlf_translation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _windows_text_mode(monkeypatch)
    res = KnowledgeIngester(root_path=tmp_path, db_path=tmp_path / "m.db").ingest(_manifest(tmp_path))
    raw = (tmp_path / ".agent" / "rules.md").read_bytes()
    assert b"\r" not in raw
    assert res.rules_bytes == len(raw) == (tmp_path / ".agent" / "rules.md").stat().st_size


def test_agents_md_fallback_is_lf_under_crlf_translation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _windows_text_mode(monkeypatch)

    def no_symlink(self: Path, target: Any, target_is_directory: bool = False) -> None:
        raise OSError("symlinks unavailable")

    monkeypatch.setattr(Path, "symlink_to", no_symlink)
    KnowledgeIngester(root_path=tmp_path, db_path=tmp_path / "m.db").ingest(_manifest(tmp_path))
    agents = tmp_path / "AGENTS.md"
    assert not agents.is_symlink()
    assert b"\r" not in agents.read_bytes()
    assert agents.read_bytes() == (tmp_path / ".agent" / "rules.md").read_bytes()
