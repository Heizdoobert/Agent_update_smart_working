"""Plugin hook dispatch through real plugin directories (not injected instances).

Each plugin is written to tmp_path as agent_plugin.json + plugin.py and loaded
through PluginRegistry.load_plugin, so the manifest, entrypoint import and
containment checks run for real.

SystemExit from a plugin hook is contained by the dispatch pipe like Exception.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_system.sdk.registry import PluginRegistry

PLUGIN_TEMPLATE = '''
import os
from agent_system.sdk.contracts import BasePlugin

class {cls}(BasePlugin):
    def on_before_plan(self, state, goal):
        marker = os.environ.get("PLUGIN_MARKER_DIR")
        if marker:
            with open(os.path.join(marker, "{name}.called"), "w", encoding="utf-8") as fh:
                fh.write("called")
        {body}

    def on_after_plan(self, plan):
        {after_body}
'''


def _write_plugin(root: Path, name: str, cls: str, body: str, after_body: str = "return None") -> Path:
    plugin_dir = root / name
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "agent_plugin.json").write_text(
        json.dumps({"name": name, "entrypoint": "plugin:" + cls}), encoding="utf-8"
    )
    (plugin_dir / "plugin.py").write_text(
        PLUGIN_TEMPLATE.format(cls=cls, name=name, body=body, after_body=after_body), encoding="utf-8"
    )
    return plugin_dir


@pytest.fixture
def registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PluginRegistry:
    marker = tmp_path / "markers"
    marker.mkdir()
    monkeypatch.setenv("PLUGIN_MARKER_DIR", str(marker))
    return PluginRegistry(allowed_roots=[tmp_path])


def test_raising_plugin_is_contained_and_others_still_run(
    tmp_path: Path, registry: PluginRegistry, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = _write_plugin(tmp_path, "bad", "BadPlugin", 'raise RuntimeError("boom")')
    good = _write_plugin(tmp_path, "good", "GoodPlugin", "return None")
    assert registry.load_plugin(bad) is not None
    assert registry.load_plugin(good) is not None

    registry.trigger_before_plan({"x": 1}, "goal")

    err = capsys.readouterr().err
    assert "Exception in plugin 'bad' on_before_plan: boom" in err
    marker = Path(__import__("os").environ["PLUGIN_MARKER_DIR"])
    assert (marker / "good.called").read_text(encoding="utf-8") == "called"
    assert (marker / "bad.called").exists()


def test_trigger_after_plan_returns_value_when_plugin_raises(
    tmp_path: Path, registry: PluginRegistry, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = _write_plugin(tmp_path, "bad2", "BadPlugin", "return None", 'raise ValueError("nope")')
    registry.load_plugin(bad)
    plan = {"steps": []}
    assert registry.trigger_after_plan(plan) == plan
    assert "Exception in plugin 'bad2' on_after_plan: nope" in capsys.readouterr().err


def test_plugin_system_exit_is_contained_and_others_still_run(
    tmp_path: Path, registry: PluginRegistry, capsys: pytest.CaptureFixture[str]
) -> None:
    """S4: owner-approved. SystemExit from a plugin hook is reported like any plugin exception."""
    exiting = _write_plugin(tmp_path, "exiting", "ExitPlugin", "raise SystemExit(3)")
    good = _write_plugin(tmp_path, "good_after_exit", "GoodPlugin", "return None")
    registry.load_plugin(exiting)
    registry.load_plugin(good)
    registry.trigger_before_plan({}, "goal")
    assert "Exception in plugin 'exiting' on_before_plan: 3" in capsys.readouterr().err
    marker = Path(__import__("os").environ["PLUGIN_MARKER_DIR"])
    assert (marker / "good_after_exit.called").read_text(encoding="utf-8") == "called"


def _write_raw_plugin(root: Path, name: str, entrypoint_cls: str, source: str) -> Path:
    plugin_dir = root / name
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "agent_plugin.json").write_text(
        json.dumps({"name": name, "entrypoint": "plugin:" + entrypoint_cls}), encoding="utf-8"
    )
    (plugin_dir / "plugin.py").write_text(source, encoding="utf-8")
    return plugin_dir


def test_plugin_system_exit_at_import_is_contained(
    tmp_path: Path, registry: PluginRegistry, capsys: pytest.CaptureFixture[str]
) -> None:
    """SystemExit raised while the plugin module is imported must not escape load_plugin."""
    bad = _write_raw_plugin(tmp_path, "import_exit", "ImportExit", "import sys\nsys.exit(3)\n")
    assert registry.load_plugin(bad) is None
    assert "Failed to load plugin entrypoint 'plugin:ImportExit'" in capsys.readouterr().err
    assert registry.get_plugin("import_exit") is None


def test_plugin_system_exit_in_on_unload_is_contained_and_plugin_removed(
    tmp_path: Path, registry: PluginRegistry, capsys: pytest.CaptureFixture[str]
) -> None:
    """SystemExit from on_unload must not escape unload_plugin; the plugin is still removed."""
    source = (
        "from agent_system.sdk.contracts import BasePlugin\n"
        "import sys\n"
        "class OnUnloadExit(BasePlugin):\n"
        "    def on_unload(self):\n"
        "        sys.exit(3)\n"
    )
    plugin_dir = _write_raw_plugin(tmp_path, "onunload_exit", "OnUnloadExit", source)
    assert registry.load_plugin(plugin_dir) is not None
    registry.unload_plugin("onunload_exit")
    assert registry.get_plugin("onunload_exit") is None
    assert "on_unload(): 3" in capsys.readouterr().err


def test_plugin_system_exit_in_on_load_is_contained(
    tmp_path: Path, registry: PluginRegistry, capsys: pytest.CaptureFixture[str]
) -> None:
    """SystemExit raised from on_load must not escape load_plugin."""
    source = (
        "from agent_system.sdk.contracts import BasePlugin\n"
        "import sys\n"
        "class OnLoadExit(BasePlugin):\n"
        "    def on_load(self):\n"
        "        sys.exit(3)\n"
    )
    bad = _write_raw_plugin(tmp_path, "onload_exit", "OnLoadExit", source)
    assert registry.load_plugin(bad) is None
    assert "Plugin 'onload_exit' on_load() failed: 3" in capsys.readouterr().err
    assert registry.get_plugin("onload_exit") is None
