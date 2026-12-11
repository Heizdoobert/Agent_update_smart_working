"""Plugin hook dispatch through real plugin directories (not injected instances).

Each plugin is written to tmp_path as agent_plugin.json + plugin.py and loaded
through PluginRegistry.load_plugin, so the manifest, entrypoint import and
containment checks run for real.

Pinned S4: SystemExit (BaseException) from a plugin propagates out of the
dispatch pipe; only Exception is contained. Current behaviour, pending owner
decision.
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


def test_pinned_s4_system_exit_propagates_from_plugin(tmp_path: Path, registry: PluginRegistry) -> None:
    """S4: current behaviour, pending owner decision. Only Exception is contained."""
    exiting = _write_plugin(tmp_path, "exiting", "ExitPlugin", "raise SystemExit(3)")
    registry.load_plugin(exiting)
    with pytest.raises(SystemExit):
        registry.trigger_before_plan({}, "goal")
