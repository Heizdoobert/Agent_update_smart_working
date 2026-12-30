"""The Supervisors that come back after a restart: `supervisors.json`. Runs on Linux and on Windows."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, cast

from test_wpool import app, config, hub, press  # noqa: F401

from agent_system.observe import _wclaude, _whub, _wintop, _wsupers, _wteam


def window(hub: _wintop.App, cwd: str) -> _wintop.App:  # noqa: F811
    """agent-top opened again, started in that folder."""
    again = _wintop.App(hub.m.__class__([], {}, ""), cwd)
    again.m.backends = hub.m.backends
    again.restore_sups()
    return again


def stored() -> list[tuple[str, str]]:
    return [(e["name"], os.path.basename(e["folder"])) for e in _wsupers.load()[0]]


def folder(tmp_path: Path, name: str) -> str:
    (tmp_path / name).mkdir()
    return str(tmp_path / name)


def test_name_folder_model_and_effort_come_back_not_started(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    shop, game = folder(tmp_path, "shop"), folder(tmp_path, "game")
    _wteam.keep(model="sonnet", effort="high")
    one = hub.add_supervisor(shop)
    _wteam.keep(model="", effort="")
    two = hub.add_supervisor(game, "levels")
    assert one and two and hub.rename_sup(one, "store")
    _wclaude.Claude._keep(cast(Any, two.backend), two, model="haiku")
    again = window(hub, game)
    sups = _whub.open_sups(again)
    assert [(s.name, s.project, s.extra[s.extra.index("--system-prompt") + 2 :]) for s in sups] == [
        ("store", shop, ["--model", "sonnet", "--effort", "high"]),
        ("levels", game, ["--model", "haiku"]),
    ]
    assert all(s.proc is None and s.state == "new" and not s.items for s in sups)
    assert again.last_sup == sups[1].tag == again.hub.sup_marked().tag  # of the folder of the window


def test_two_windows_keep_each_others_entries_and_a_closed_one_stays_closed(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    other = window(hub, hub.v.cwd)
    one, two = hub.add_supervisor(folder(tmp_path, "shop")), other.add_supervisor(folder(tmp_path, "game"))
    assert one and two and hub.rename_sup(one, "store")
    assert stored() == [("store", "shop"), ("game", "game")]
    hub.v.cwd = one.project
    hub.enter(one.id)
    one.state = "done"
    hub._cd(f"/cd {folder(tmp_path, 'web')}")
    assert stored() == [("store", "web"), ("game", "game")]  # it moved, and left nothing behind
    hub.close_sup(one)
    assert stored() == [("game", "game")]


def test_a_broken_entry_is_left_out_and_a_foreign_file_is_not_written(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    shop = folder(tmp_path, "shop")
    bad = [{"name": "x", "folder": "not/absolute"}, "junk", {"name": "y", "folder": "/a\0b"}]
    good = {"name": "he\x1b[31mlp", "folder": shop, "model": "no such model", "effort": "low"}
    os.makedirs(os.path.dirname(_wsupers.path()), exist_ok=True)
    Path(_wsupers.path()).write_text(json.dumps({"supervisors": [*bad, good]}), encoding="utf-8")
    again = window(hub, shop)
    (sup,) = _whub.open_sups(again)
    assert sup.name == "help 2" and sup.extra[-2:] == ["--effort", "low"]  # cleaned as a typed one
    assert "entry 1 is broken" in again.v.msg and "unknown model" in again.v.msg
    assert again.rename_sup(sup, "store")
    assert json.loads(Path(_wsupers.path()).read_text(encoding="utf-8"))["supervisors"][:3] == bad  # not thrown away
    for foreign in ("not json", "[1]", "[" * 40000, "x" * (_wsupers.MAX_BYTES + 1)):
        Path(_wsupers.path()).write_text(foreign, encoding="utf-8")
        again = window(hub, shop)
        assert not _whub.open_sups(again) and "supervisors.json not used" in again.v.msg
        assert again.add_supervisor(shop) and "not written" in again.v.msg
        assert Path(_wsupers.path()).read_text(encoding="utf-8") == foreign


def test_a_missing_folder_is_shown_and_is_not_started_until_it_is_back(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    shop = folder(tmp_path, "shop")
    assert hub.add_supervisor(shop)
    os.rmdir(shop)
    again = window(hub, str(tmp_path))
    (sup,) = _whub.open_sups(again)
    assert _whub._standing(again, sup, [], True)[2] == "not found"
    again.enter(sup.id)
    press(again, *"hello", "\r")
    assert not sup.proc and "folder not found" in again.v.msg and not sup.send("hello")
    os.mkdir(shop)
    assert _whub._standing(again, sup, [], True)[2] == "not started" and sup.send("hello")
    again.close_sup(sup)
    assert stored() == []
