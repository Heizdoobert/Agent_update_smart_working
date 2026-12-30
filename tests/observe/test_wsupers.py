"""The Supervisors that come back after a restart: `supervisors.json`. Runs on Linux and on Windows."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any, cast

import pytest
from test_wpool import Said, app, config, hub, press  # noqa: F401

from agent_system.observe import _wclaude, _whub, _wintop, _wpool, _wsupers, _wteam, top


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
    assert [s.renamed for s in sups] == [True, True]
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
    again.m.aside()
    assert _whub._standing(again, sup, [], True)[2] == "not found"
    again.enter(sup.id)
    press(again, *"hello", "\r")
    assert not sup.proc and "folder not found" in again.v.msg and not sup.send("hello")
    os.mkdir(shop)
    again.m.aside()
    assert _whub._standing(again, sup, [], True)[2] == "not started" and sup.send("hello")
    again.close_sup(sup)
    assert stored() == []


def pushback(of: str) -> _wpool.Run:
    """One that a session outside agent-top left in the pool of that folder."""
    return _wpool.Run(
        _wpool.ALONE + "1", "x", "", "tester", of, 0.0, state="done", alert="PUSHBACK_ALERT", alert_id="a1"
    )


def test_a_kept_one_is_not_started_by_a_pushback_which_stays(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    shop = folder(tmp_path, "shop")
    assert hub.add_supervisor(shop)
    again = window(hub, shop)
    (sup,) = _whub.open_sups(again)
    again.m.pool._queue(pushback(shop))
    assert not again.m.pool._tell(again) and sup.state == "new" and not sup.items and again.m.pool._push
    sup.state = "done"  # it had its first message
    os.rmdir(shop)
    assert not again.m.pool._tell(again) and again.m.pool._push  # not taken, so not lost
    os.mkdir(shop)
    again.m.aside()
    assert again.m.pool._tell(again) and not again.m.pool._push


def test_a_kept_one_of_another_folder_is_never_fallen_back_to(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    shop, game = folder(tmp_path, "shop"), folder(tmp_path, "game")
    assert hub.add_supervisor(shop)
    again = window(hub, game)
    (kept,) = _whub.open_sups(again)
    again.last_sup = kept.tag  # also when it was looked at
    sup = again.supervisor()
    assert sup and sup.project == game and again.supervisor(str(tmp_path)) is sup and again.supervisor(shop) is kept


def test_a_blank_name_and_keys_of_a_newer_version(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    shop = folder(tmp_path, "shop")
    os.makedirs(os.path.dirname(_wsupers.path()), exist_ok=True)
    d = {"v": 2, "supervisors": [{"name": "  ", "folder": shop, "renamed": True, "pinned": 1}]}
    Path(_wsupers.path()).write_text(json.dumps(d), encoding="utf-8")
    again = window(hub, shop)
    (sup,) = _whub.open_sups(again)
    assert sup.name == "shop" and not sup.renamed
    again._cancel("CANCEL")
    assert "quit" in again.v.msg and "started here" not in again.v.msg
    assert again.rename_sup(sup, "store")
    d = json.loads(Path(_wsupers.path()).read_text(encoding="utf-8"))
    assert d["v"] == 2 and d["supervisors"][0]["pinned"] == 1 and d["supervisors"][0]["name"] == "store"


def test_the_file_is_changed_under_its_lock_only(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    assert hub.add_supervisor(folder(tmp_path, "shop"))
    with _wsupers._locked(_wsupers.path()):
        assert hub.add_supervisor(folder(tmp_path, "game")) and "not written" in hub.v.msg
    assert stored() == [("shop", "shop")]


def test_a_replace_that_is_refused_for_a_moment_is_tried_again(
    hub: _wintop.App, tmp_path: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    real, refused = os.replace, [True]

    def busy(a: str, b: str) -> None:  # Windows, while another window reads the file
        if refused.pop() if refused else False:
            raise PermissionError(13, "in use")
        real(a, b)

    monkeypatch.setattr(os, "replace", busy)
    assert hub.add_supervisor(folder(tmp_path, "shop"))
    assert stored() == [("shop", "shop")]


def test_a_link_is_not_used(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    assert hub.add_supervisor(folder(tmp_path, "shop"))
    os.replace(_wsupers.path(), tmp_path / "real.json")
    try:
        os.symlink(tmp_path / "real.json", _wsupers.path())
    except OSError:
        pytest.skip("no links here")
    assert _wsupers.load() == ([], ["supervisors.json not used: it is a link"])


def test_the_start_of_agent_top_lists_them(hub: _wintop.App, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    assert hub.add_supervisor(folder(tmp_path, "shop"))
    args = argparse.Namespace(spool=[], flow_logs={}, bridge="", model=[], cwd=str(tmp_path), no_bell=True)
    seen: list[str] = []
    monkeypatch.setattr(top, "build_model", lambda a: argparse.Namespace(args=a))
    monkeypatch.setattr(top, "run_tui", lambda a: seen.extend(s.name for s in _whub.open_sups(a)))
    monkeypatch.setattr(_wintop, "drivers", lambda: {"claude": Said("claude")})
    monkeypatch.setattr(_whub.Hub, "start", lambda self: None)
    monkeypatch.setattr(_wintop._wusage.Usage, "start", lambda self: None)
    monkeypatch.setattr(_wintop._wtele, "start", lambda: (None, ""))
    _wintop.run(args)
    assert seen == ["shop"]
