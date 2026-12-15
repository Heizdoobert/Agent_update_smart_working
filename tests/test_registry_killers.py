"""Exact-output killers for sdk.registry.PluginRegistry (round-2 survivors).

Real plugin directories under tmp_path: manifest discovery, entrypoint forms,
rules loading and bounding, lifecycle warnings, and directory scanning. Each
assertion pins an exact return value, stderr line, or loaded name.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_system.sdk.registry import PluginRegistry

PLUGIN_SRC = '''
from agent_system.sdk.contracts import BasePlugin

class Good(BasePlugin):
    pass

class BadInit(BasePlugin):
    def __init__(self, manifest, context=None):
        raise RuntimeError("init boom")

class NotPlugin:
    pass

class Unloader(BasePlugin):
    def on_unload(self):
        raise ValueError("unload boom")
'''


def _plugin(root: Path, name: str, entrypoint: str | None = None, rules: str | None = None) -> Path:
    d = root / name
    d.mkdir(parents=True)
    manifest: dict = {"name": name}
    if entrypoint is not None:
        manifest["entrypoint"] = entrypoint
    if rules is not None:
        manifest["rules_path"] = ".agent/rules.md"
        (d / ".agent").mkdir()
        (d / ".agent" / "rules.md").write_text(rules, encoding="utf-8")
    (d / "agent_plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    (d / "plugin.py").write_text(PLUGIN_SRC, encoding="utf-8")
    return d


@pytest.fixture
def reg(tmp_path: Path) -> PluginRegistry:
    return PluginRegistry(allowed_roots=[tmp_path])


def test_outside_root_discovery_raises_exact_message(tmp_path: Path, reg: PluginRegistry) -> None:
    outside = tmp_path.parent
    with pytest.raises(PermissionError) as info:
        reg.discover_manifest(outside)
    assert str(info.value) == (
        f"Security violation: path '{outside.resolve()}' is outside whitelisted directories: {reg.allowed_roots}"
    )


def test_fallback_manifest_location_is_discovered(tmp_path: Path, reg: PluginRegistry) -> None:
    d = tmp_path / "fallback"
    (d / ".agent").mkdir(parents=True)
    (d / ".agent" / "plugin.json").write_text(json.dumps({"name": "fb"}), encoding="utf-8")
    assert reg.discover_manifest(d).name == "fb"


def test_corrupt_manifest_warns_and_returns_none(tmp_path: Path, reg: PluginRegistry, capsys) -> None:
    d = tmp_path / "broken"
    d.mkdir()
    (d / "agent_plugin.json").write_text("{not json", encoding="utf-8")
    assert reg.discover_manifest(d) is None
    err = capsys.readouterr().err
    assert err.startswith(f"Warning: Failed to parse plugin manifest '{(d / 'agent_plugin.json').resolve()}': ")


def test_load_from_manifest_file_uses_parent_as_project_root(tmp_path: Path, reg: PluginRegistry) -> None:
    d = _plugin(tmp_path, "filebased")
    plugin = reg.load_plugin(d / "agent_plugin.json")
    assert plugin is not None
    assert plugin.context.project_root == d.resolve()


def test_corrupt_manifest_file_warns_exactly(tmp_path: Path, reg: PluginRegistry, capsys) -> None:
    f = tmp_path / "bad_manifest.json"
    f.write_text("{oops", encoding="utf-8")
    assert reg.load_plugin(f) is None
    assert capsys.readouterr().err.startswith(f"Warning: Corrupted manifest file '{f.resolve()}': ")


def test_rules_file_content_is_loaded_exactly(tmp_path: Path, reg: PluginRegistry) -> None:
    d = _plugin(tmp_path, "withrules", rules="Use typed code.\n")
    plugin = reg.load_plugin(d)
    assert plugin.context.rules_content == "Use typed code.\n"
    assert plugin.get_rules() == "Use typed code.\n"


def test_missing_rules_content_is_empty_string(tmp_path: Path, reg: PluginRegistry) -> None:
    d = _plugin(tmp_path, "norules")
    assert reg.load_plugin(d).context.rules_content == ""


def test_rules_outside_root_are_not_read(tmp_path: Path, reg: PluginRegistry) -> None:
    d = _plugin(tmp_path, "escape")
    (d / "agent_plugin.json").write_text(
        json.dumps({"name": "escape", "rules_path": "../../secret.md"}), encoding="utf-8"
    )
    outside = tmp_path.parent / "secret_rules_killer.md"
    outside.write_text("SECRET", encoding="utf-8")
    try:
        assert reg.load_plugin(d).context.rules_content == ""
    finally:
        outside.unlink()


def test_rules_are_bounded_to_3072_bytes(tmp_path: Path, reg: PluginRegistry) -> None:
    d = _plugin(tmp_path, "bigrules", rules="a" * 5000)
    content = reg.load_plugin(d).context.rules_content
    assert len(content.encode("utf-8")) <= 3072
    assert content.startswith("a" * 3000)


def test_entrypoint_with_py_suffix_loads_class(tmp_path: Path, reg: PluginRegistry) -> None:
    d = _plugin(tmp_path, "suffix", entrypoint="plugin.py:Good")
    assert type(reg.load_plugin(d)).__name__ == "Good"


def test_dotted_entrypoint_resolves_to_module_path(tmp_path: Path, reg: PluginRegistry) -> None:
    d = _plugin(tmp_path, "dotted", entrypoint="plugin:Good")
    (d / "pkgmod").mkdir()
    (d / "pkgmod" / "impl.py").write_text(PLUGIN_SRC, encoding="utf-8")
    d2 = tmp_path / "dotted2"
    d2.mkdir()
    (d2 / "agent_plugin.json").write_text(json.dumps({"name": "dotted2", "entrypoint": "pkgmod.impl:Good"}), encoding="utf-8")
    (d2 / "pkgmod").mkdir()
    (d2 / "pkgmod" / "impl.py").write_text(PLUGIN_SRC, encoding="utf-8")
    assert type(reg.load_plugin(d2)).__name__ == "Good"


def test_missing_entrypoint_file_warns_exactly(tmp_path: Path, reg: PluginRegistry, capsys) -> None:
    d = _plugin(tmp_path, "nofile", entrypoint="absent:Good")
    assert reg.load_plugin(d) is None
    expected = f"Warning: Plugin entrypoint file '{(d / 'absent.py').resolve()}' not found or not whitelisted.\n"
    assert capsys.readouterr().err == expected


def test_non_plugin_class_warns_exactly(tmp_path: Path, reg: PluginRegistry, capsys) -> None:
    d = _plugin(tmp_path, "notplug", entrypoint="plugin:NotPlugin")
    assert reg.load_plugin(d) is None
    assert capsys.readouterr().err == "Warning: Class 'NotPlugin' does not inherit from BasePlugin.\n"


def test_entrypoint_constructor_failure_warns_exactly(tmp_path: Path, reg: PluginRegistry, capsys) -> None:
    d = _plugin(tmp_path, "badinit", entrypoint="plugin:BadInit")
    assert reg.load_plugin(d) is None
    assert capsys.readouterr().err == "Warning: Failed to load plugin entrypoint 'plugin:BadInit': init boom\n"


def test_no_entrypoint_yields_default_base_plugin(tmp_path: Path, reg: PluginRegistry) -> None:
    d = _plugin(tmp_path, "default")
    plugin = reg.load_plugin(d)
    assert type(plugin).__name__ == "BasePlugin"
    assert plugin.context.project_root == d.resolve()
    assert reg.get_plugin("default") is plugin


def test_unload_failure_warns_and_still_removes_plugin(tmp_path: Path, reg: PluginRegistry, capsys) -> None:
    d = _plugin(tmp_path, "unl", entrypoint="plugin:Unloader")
    reg.load_plugin(d)
    reg.unload_plugin("unl")
    assert reg.get_plugin("unl") is None
    assert capsys.readouterr().err == "Warning: Error during plugin 'unl' on_unload(): unload boom\n"


def test_discover_and_load_all_skips_dot_dirs_and_files(tmp_path: Path, reg: PluginRegistry) -> None:
    _plugin(tmp_path, "alpha")
    _plugin(tmp_path, "beta")
    hidden = tmp_path / ".hidden"
    hidden.mkdir()
    (hidden / "agent_plugin.json").write_text(json.dumps({"name": "hidden"}), encoding="utf-8")
    (tmp_path / "stray.txt").write_text("x", encoding="utf-8")
    loaded = reg.discover_and_load_all(tmp_path)
    assert sorted(p.manifest.name for p in loaded) == ["alpha", "beta"]


def test_root_itself_with_manifest_is_loaded_once(tmp_path: Path, reg: PluginRegistry) -> None:
    (tmp_path / "agent_plugin.json").write_text(json.dumps({"name": "rootplug"}), encoding="utf-8")
    loaded = reg.discover_and_load_all(tmp_path)
    assert [p.manifest.name for p in loaded] == ["rootplug"]


def test_project_rules_joined_with_blank_line(tmp_path: Path, reg: PluginRegistry) -> None:
    _plugin(tmp_path, "r1", rules="RULE-ONE")
    _plugin(tmp_path, "r2", rules="RULE-TWO")
    reg.discover_and_load_all(tmp_path)
    assert reg.get_project_rules() == "RULE-ONE\n\nRULE-TWO"


def test_critic_report_hook_failure_is_contained_with_hook_name(tmp_path: Path, reg: PluginRegistry, capsys) -> None:
    d = tmp_path / "crit"
    d.mkdir()
    (d / "plugin.py").write_text(
        "from agent_system.sdk.contracts import BasePlugin\n"
        "class C(BasePlugin):\n"
        "    def on_critic_report(self, report):\n"
        "        raise KeyError('k')\n",
        encoding="utf-8",
    )
    (d / "agent_plugin.json").write_text(json.dumps({"name": "crit", "entrypoint": "plugin:C"}), encoding="utf-8")
    reg.load_plugin(d)
    assert reg.trigger_critic_report("REPORT") == "REPORT"
    assert "Exception in plugin 'crit' on_critic_report:" in capsys.readouterr().err
