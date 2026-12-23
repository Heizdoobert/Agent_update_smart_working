"""The team screen: its file, what a claude session gets from it, the headings of the board, the keys and three sizes."""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from agent_system.observe import _winlive, _wintop, _wrole, _wteam, chat, top


@pytest.fixture(autouse=True)
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    return tmp_path / "cfg" / "agent-top" / "team.json"


class Fake(_winlive.Driver):
    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.why = None

    def launch(self, sid: str) -> list[str]:
        return ["x"]


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _wintop.App:
    def start(self: _winlive.Live) -> bool:
        self.proc = object()  # type: ignore[assignment]
        return True

    monkeypatch.setattr(_winlive.Live, "_start", start)
    monkeypatch.setattr(Fake, "prompt", lambda self, conv, text: None)
    m = _wintop.Model([], {}, "")
    m.backends = {"claude": Fake("claude"), "codex": Fake("codex")}
    m.poll()
    return _wintop.App(m, str(tmp_path))


def screen(a: _wintop.App, h: int = 45, w: int = 160) -> str:
    return top.plain(a.draw(h, w), h, w)


def args_of(cfg: _wteam.Config) -> tuple[dict[str, str], dict[str, Any]]:
    args = _wteam.launch_args(cfg)
    flags = dict(zip(args[::2], args[1::2], strict=True))
    assert flags.keys() <= {"--model", "--agents", "--append-system-prompt"}  # never a flag about permissions
    return flags, json.loads(flags.get("--agents", "{}"))


# -- the file --


def test_save_and_load(config: Path) -> None:
    assert _wteam.load() == (_wteam.defaults(), "") and not config.exists()
    cfg = _wteam.defaults()
    cfg["builder"].update(model="haiku", active=False, prompt='Xin chào "you"\n\tdo it', constraints="")
    seen, moved = _wteam.save(cfg, None)
    assert _wteam.read() == (cfg, "", seen) and not moved
    assert _wteam.load() == (cfg, "") and json.loads(config.read_text("utf-8")) == cfg
    assert os.listdir(config.parent) == ["team.json"]
    if sys.platform != "win32":
        assert stat.S_IMODE(config.stat().st_mode) == 0o600


def test_save_refuses_what_load_would_not_take(config: Path) -> None:
    cfg = _wteam.defaults()
    seen, _ = _wteam.save(cfg, None)
    cfg["builder"]["model"] = "gpt-4o"
    with pytest.raises(ValueError, match="unknown model for builder"):
        _wteam.save(cfg, seen)
    assert _wteam.load() == (_wteam.defaults(), "")
    _wteam.recommend(cfg)
    assert cfg == _wteam.defaults()


def test_models_that_can_be_used_and_why_others_cannot() -> None:
    claude, codex, gone = Fake("claude"), Fake("codex"), Fake("opencode")
    gone.why = "not on PATH"
    all_ = {"claude": claude, "codex": codex, "opencode": gone}
    usable = [(m, "") for m in _wteam.MODELS]
    assert _wteam.models(all_) == [*usable, ("codex", "needs its own CLI, not wired yet")]
    codex.models = lambda: ["one", "two"]  # type: ignore[attr-defined]
    assert [m for m, why in _wteam.models(all_) if why] == ["codex one", "codex two"]
    claude.why = "not logged in"
    assert all("not logged in" in why for m, why in _wteam.models(all_) if m in _wteam.MODELS)
    assert all(why for _, why in _wteam.models({}))


def _with(role: str, **change: Any) -> str:
    cfg = _wteam.defaults()
    cfg.setdefault(role, dict(cfg["builder"])).update(change)
    return json.dumps(cfg)


@pytest.mark.parametrize(
    "text",
    [
        "{", "[]", "null", "[" * 100_000, "\xff", " " * (_wteam.MAX_FILE + 1), "{}",
        _with("boss"), _with("builder", model="gpt-4o"), _with("builder", model=["opus"]), _with("builder", active=1),
        _with("builder", prompt=5), _with("builder", prompt=" "), _with("builder", prompt="x" * (_wteam.LIMIT + 1)),
        _with("builder", constraints="a\x00b"), _with("builder", constraints="\x1b[2J"), _with("builder", prompt="\ud800"),
        _with("builder", more=1), _with("builder")[:-1] + ', "builder": ' + json.dumps(_wteam.defaults()["builder"]) + "}",
        _with("builder").replace('"active": true', '"active": false, "active": true', 1),
    ],
)  # fmt: skip
def test_a_bad_file_gives_the_defaults_and_stays_as_it_is(config: Path, app: _wintop.App, text: str) -> None:
    config.parent.mkdir(parents=True)
    config.write_bytes(raw := text.encode("latin-1"))
    cfg, why = _wteam.load()
    assert cfg == _wteam.defaults() and why.startswith("team.json not used") and "\n" not in why
    app.feed(["\x12"])
    assert "team.json not used" in screen(app, 14, 60)
    app.feed(["\x1b"])
    assert app.team is None and config.read_bytes() == raw


@pytest.mark.parametrize("text", ["{", _with("builder", model="gpt-4o"), "x" * (_wteam.MAX_FILE + 1)])
def test_saving_keeps_a_file_that_is_not_valid(config: Path, app: _wintop.App, text: str) -> None:
    config.parent.mkdir(parents=True)
    config.write_text(text)
    (config.parent / "team.json.bad").write_text("older")
    app.feed(["\x12", "n"])
    assert app.team and "team.json not used, defaults shown: " in app.v.msg  # not "save it first" alone
    app.feed(["s"])
    assert "team.json.bad2" in app.v.msg and (config.parent / "team.json.bad2").read_text() == text
    assert (config.parent / "team.json.bad").read_text() == "older" and _wteam.load() == (_wteam.defaults(), "")
    app.feed([" ", "s"])
    assert "saved in" in app.v.msg and not _wteam.load()[0]["eggbot"]["active"]


@pytest.mark.skipif(sys.platform == "win32" or not getattr(os, "geteuid", int)(), reason="needs file modes that hold")
def test_saving_keeps_a_file_that_cannot_be_read(config: Path, app: _wintop.App) -> None:
    config.parent.mkdir(parents=True)
    config.write_text("mine")
    config.chmod(0)
    app.feed(["\x12", "s"])
    bad = config.parent / "team.json.bad"
    bad.chmod(0o600)
    assert bad.read_text() == "mine" and _wteam.load() == (_wteam.defaults(), "")


@pytest.mark.parametrize("before", [None, "{", json.dumps(_wteam.defaults())])
@pytest.mark.parametrize("after", [None, "[", _with("builder", model="haiku")])
def test_saving_refuses_a_file_that_changed(config: Path, app: _wintop.App, before: str | None, after: str | None) -> None:
    config.parent.mkdir(parents=True)
    if before is not None:
        config.write_text(before)
    app.feed(["\x12", " "])
    config.unlink(missing_ok=True)
    if after is not None:
        config.write_text(after)
    if before == after:
        return
    app.feed(["s"])
    assert "changed on disk" in app.v.msg and app.team and app.team.dirty
    assert (config.read_text() if config.exists() else None) == after
    assert os.listdir(config.parent) == (["team.json"] if after is not None else [])


@pytest.mark.skipif(sys.platform == "win32", reason="links need a right of their own")
@pytest.mark.parametrize("text", ["unrelated", json.dumps(_wteam.defaults()), None])
def test_saving_refuses_a_link(config: Path, tmp_path: Path, app: _wintop.App, text: str | None) -> None:
    config.parent.mkdir(parents=True)
    other = tmp_path / "other"
    if text is not None:
        other.write_text(text)
    config.symlink_to(other)
    app.feed(["\x12", "s"])
    assert "is a link" in app.v.msg and config.is_symlink()
    assert (other.read_text() if other.exists() else None) == text


# -- what claude gets --


def test_launch_args_follow_the_config() -> None:
    cfg = _wteam.defaults()
    flags, agents = args_of(cfg)
    assert flags["--model"] == "opus" and agents.keys() == _wteam.ROLES.keys() - {"chief-of-staff"}
    assert {k: a["model"] for k, a in agents.items() if a["model"] != "opus"} == {"researcher": "sonnet", "builder": "sonnet"}
    assert [k for k, a in agents.items() if {"Edit", "Write"} & set(a["tools"])] == ["builder"]
    assert not {"Bash", "PowerShell"} & {*agents["engineering-lead"]["tools"], *agents["eggbot"]["tools"]}
    assert not any("Agent" in a["tools"] for a in agents.values())  # it could start an agent that edits files

    cfg["builder"].update(model="haiku", prompt="Build it.", constraints="- No new files.")
    cfg["chief-of-staff"]["model"] = "sonnet"
    cfg["reviewer"]["active"] = False
    flags, agents = args_of(cfg)
    assert flags["--model"] == "sonnet" and agents["builder"]["model"] == "haiku"
    assert agents["builder"]["prompt"] == "Build it.\n\nHard constraints:\n- No new files."
    assert "reviewer" not in " ".join(flags.values()).lower() and "Nobody checks the work" in flags["--append-system-prompt"]


@pytest.mark.parametrize("off", _wteam.ROLES)
def test_a_role_that_is_off_is_named_nowhere(off: str) -> None:
    cfg = _wteam.defaults()
    cfg[off]["active"] = False
    flags, agents = args_of(cfg)
    said = " ".join(flags.values())
    assert off not in agents and off not in said and _wrole.TEAM[off][0] not in said
    assert ("--model" in flags) == (off != "chief-of-staff")


def test_the_screen_claims_no_more_than_the_tools_enforce(app: _wintop.App) -> None:
    app.feed(["\x12"])
    assert app.team
    for row, (kind, role) in enumerate(_wteam.ROLES.items()):
        app.team.row = row
        writes = not role.tools or bool({"Edit", "Write", "Bash", "PowerShell"} & set(role.tools))
        text = screen(app, 24, 80)
        assert re.search(r"tools +can " if writes else r"tools +cannot write files", text), kind
        caveat = _wteam.limits(kind).split(". ")[0]
        assert caveat in text and role.duty in text and len(role.duty) <= 56
        assert not writes or not re.search("nothing|never|none|stays", role.duty.lower())
    assert "through the shell; no Edit/Write" in _wteam.limits("reviewer") and "shell" in _wteam.limits("researcher")


@pytest.mark.skipif(sys.platform == "win32", reason="its limit is lower")
@pytest.mark.parametrize("char", ["ế", "漢", '"', "\n", "😀"])
def test_a_valid_team_always_starts(char: str) -> None:
    """The longest texts of every kind: refused by `problem`, or the system takes the command."""
    cfg = _wteam.defaults()
    for own in cfg.values():
        own["prompt"] = own["constraints"] = "x" + char * (_wteam.LIMIT - 2) + "x"
    why = _wteam.problem(cfg)
    assert ("too long" in why) == (char == "😀")
    if not why:
        subprocess.run([sys.executable, "-c", "", *_wteam.launch_args(cfg)], check=True)


def test_all_off_starts_nothing(app: _wintop.App) -> None:
    cfg = _wteam.defaults()
    for own in cfg.values():
        own["active"] = False
    assert _wteam.launch_args(cfg) == []
    _wteam.save(cfg, None)
    app.feed(["\x12", "n", *"hi", "\r"])
    assert not app.m.roots and "every role of the team is off" in app.v.msg


# -- the board --


def test_headings_of_the_board() -> None:
    want = {
        "Chief of Staff": ("lead", "orchestrator", "chief-of-staff"),
        "Engineering Lead": ("planner", "engineering-lead"),
        "Researcher": ("searcher", "debugger", "researcher"),
        "Engineer / Builder": ("coder", "docs", "builder"),
        "Independent Reviewer": ("tester", "reviewer"),
        "Dr. Eggbot": ("eggbot",),
        "other": ("chat", "helper", "data-wrangler", ""),
    }
    assert {name: tuple(r for r in roles if _wrole.group(r) == name) for name, roles in want.items()} == want
    assert set(want) == set(_wrole.GROUPS) and _wteam.ROLES.keys() == _wrole.TEAM.keys()


# -- the screen --


def test_keys_change_save_and_start(config: Path, app: _wintop.App) -> None:
    app.feed([*"draft"])
    app.feed(["\x12", "DOWN", "DOWN", "DOWN", "DOWN", "RIGHT", " ", "\r"])  # the builder: haiku, off, its prompt
    app.feed(["\x15", *"Build ok.", "\r", *"Line 2", "\t", "\x15", *"- none", "\x1b"])
    assert app.v.buf == "draft" and app.team and app.team.dirty and not config.exists()
    app.feed(["\x1b"])
    assert app.team and "not saved" in app.v.msg  # one Esc loses nothing
    app.feed(["s"])
    got = json.loads(config.read_text())
    assert got["builder"] == {"model": "haiku", "active": False, "prompt": "Build ok.\nLine 2", "constraints": "- none"}
    app.feed(["r", "s", "\x1b"])
    assert app.team is None and json.loads(config.read_text())["builder"]["model"] == "sonnet"

    app.feed(["\x15", "\x12", "n", *"do it", "\r"])
    conv = app.m.roots[0]
    assert conv.extra == _wteam.launch_args(got | {"builder": {**got["builder"], "model": "sonnet"}})
    kid = conv.kid("k1", role="engineering-lead", desc="cut the work")
    conv.todos["1"] = ("pending", "a task")
    jobs = {j.id: j for j in app.m.jobs()}
    assert [jobs[c.id].group for c in (conv, kid)] == ["Chief of Staff", "Engineering Lead"]  # type: ignore[attr-defined]
    assert "a task" in screen(app) and "ENGINEERING LEAD" in screen(app)
    app.feed(["\x15"])
    app.v.target = "claude"
    app.feed([*"next", "\r"])
    assert not app.m.roots[1].team and "--agents" not in app.m.roots[1].extra  # one conversation per start


def test_no_start_with_another_team_than_shown(config: Path, app: _wintop.App) -> None:
    app.feed(["\x12", "s"])
    config.write_text(_with("builder", active=False))
    app.feed(["n"])
    assert app.team and "changed on disk" in app.v.msg and app.choice.get("claude", ("", ""))[1] == ""
    app.feed(["\x1b", "\x12", "n"])
    assert app.team is None and app.choice["claude"][1] == "team"


def test_paste_is_no_command_and_an_empty_prompt_is_the_built_in_one(app: _wintop.App) -> None:
    app.feed(["\x12", "\x1b", *"[200~", *" rsn", "\x1b", *"[201~"])
    assert app.team and not app.team.dirty
    app.feed(["\r", "\x15", "\x1b"])
    assert app.team and not app.team.dirty and "built-in" in app.v.msg
    app.feed(["\r", "\x1b", *"[200~", *"x" * 5000, "\x1b", *"[201~"])
    assert len(app.v.buf) == _wteam.LIMIT


def test_the_picker_offers_the_team(app: _wintop.App) -> None:
    app.feed(["\x0b", "UP", "LEFT", "\r"])
    assert app.choice["claude"][1] == "team" and "team" in app.header()
    app.feed(["\x0b", "\x12"])
    assert app.team and app.picker is None


@pytest.mark.parametrize(("h", "w"), [(45, 160), (24, 80), (14, 60)])
def test_drawing(app: _wintop.App, h: int, w: int) -> None:
    app.feed(["\x12"])
    assert app.team
    app.team.cfg["eggbot"]["prompt"] = "a\u202eb\x1b[31mred\x07"
    for row, (kind, role) in enumerate(_wteam.ROLES.items()):
        app.team.row = row
        for y, x, text, _ in app.draw(h, w):
            assert 0 <= y < h and x >= 0 and x + chat.wid(text) <= w and chat.clean(text) == text
        text = screen(app, h, w)
        assert role.duty in text and re.search(rf"> \[on\]  {_wrole.TEAM[kind][0]} +{role.badge} +< {role.model} +>", text)
        for want in (
            *(n for n, _ in _wrole.TEAM.values()),
            "MANAGEMENT",
            "WORKER",
            "GATEKEEPER",
            "next session",
            "r recommended",
            "Esc back",
        ):
            assert want in text, want
        assert "Chief of Staff > Eng Lead > Researcher/Builder > Reviewer" in text
        assert h < 24 or "codex: needs its own CLI, not wired yet" in text
    app.feed([" "])
    text = screen(app, h, w)
    assert "! off: nobody checks the work" in text and "Researcher/Builder > Reviewer" not in text and "not saved" in text
    app.feed(["\r"])
    text = screen(app, h, w)
    assert "SYSTEM PROMPT" in text and "HARD CONSTRAINTS" in text and "Tab prompt/constraints" in text and "Esc done" in text
    assert app.v.cursor[0] < h - 1
