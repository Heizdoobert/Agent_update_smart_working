"""The team: its file, what a claude session gets from it, the headings of the board, BINDING and the editor."""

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

from agent_system.observe import _whub, _winlive, _wintop, _wrole, _wteam, chat, top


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


def bind(a: _wintop.App, role: str, what: str = "") -> None:
    """BINDING of a role has the keys, with one of its entries selected."""
    a.hub.show_team()
    a.hub.role = list(_wteam.ROLES).index(role)
    entries = a.hub.entries()
    at = next((i for i, e in enumerate(entries) if what and what in e[:2]), 0)
    a.hub.bind = 0
    a.feed(["DOWN"] * at)


def press(a: _wintop.App, *keys: str) -> None:
    """One after the other, as a person does."""
    for k in keys:
        a.feed([k])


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


TEAM = (*"/team", "\r")
WIPE = ("\x15",) * 99  # line by line, as in Claude Code


def row(app: _wintop.App, name: str) -> None:
    """Enter on one of the last rows of BINDING."""
    app.hub.bind = [e[1] for e in app.hub.entries()].index(_whub.ROWS[name])
    app.feed(["\r"])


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
    press(app, *TEAM)
    assert "team.json not used" in screen(app, 14, 60)
    row(app, "start")
    assert "team.json not used" in app.v.msg and "claude" not in app.choice
    press(app, "\x1b", "\x1b")
    assert app.hub.area == "input" and config.read_bytes() == raw


@pytest.mark.parametrize("text", ["{", _with("builder", model="gpt-4o"), "x" * (_wteam.MAX_FILE + 1)])
def test_saving_keeps_a_file_that_is_not_valid(config: Path, app: _wintop.App, text: str) -> None:
    config.parent.mkdir(parents=True)
    config.write_text(text)
    (config.parent / "team.json.bad").write_text("older")
    press(app, *TEAM)
    row(app, "best")
    assert "team.json.bad2" in app.v.msg and (config.parent / "team.json.bad2").read_text() == text
    assert (config.parent / "team.json.bad").read_text() == "older" and _wteam.load() == (_wteam.defaults(), "")
    bind(app, "eggbot")
    row(app, "switch")
    assert "saved" in app.v.msg and not _wteam.load()[0]["eggbot"]["active"]


@pytest.mark.skipif(sys.platform == "win32" or not getattr(os, "geteuid", int)(), reason="needs file modes that hold")
def test_saving_keeps_a_file_that_cannot_be_read(config: Path, app: _wintop.App) -> None:
    config.parent.mkdir(parents=True)
    config.write_text("mine")
    config.chmod(0)
    press(app, *TEAM)
    row(app, "best")
    bad = config.parent / "team.json.bad"
    bad.chmod(0o600)
    assert bad.read_text() == "mine" and _wteam.load() == (_wteam.defaults(), "")


@pytest.mark.parametrize("before", [None, "{", json.dumps(_wteam.defaults())])
@pytest.mark.parametrize("after", [None, "[", _with("builder", model="haiku")])
def test_saving_refuses_a_file_that_changed(config: Path, app: _wintop.App, before: str | None, after: str | None) -> None:
    config.parent.mkdir(parents=True)
    if before is not None:
        config.write_text(before)
    bind(app, "builder", "prompt")
    press(app, "\r", *"mine")
    config.unlink(missing_ok=True)
    if after is not None:
        config.write_text(after)
    if before == after:
        return
    app.feed(["\x1b"])
    assert "changed on disk" in app.v.msg and app.team and app.team.dirty and app.v.buf.endswith("mine")
    assert "Esc again drops it" in " ".join(screen(app, 14, 60).replace("│", " ").split())
    app.feed(["\x1b"])
    assert app.team is None and "without saving" in app.v.msg
    row(app, "best")
    row(app, "switch")  # nothing tries again with what was read before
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
    press(app, *TEAM)
    row(app, "switch")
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


@pytest.mark.parametrize(("h", "w"), [(45, 160), (24, 80), (14, 60)])
def test_binding_claims_no_more_than_the_tools_enforce(app: _wintop.App, h: int, w: int) -> None:
    for kind, role in _wteam.ROLES.items():
        writes = not role.tools or bool({"Edit", "Write", "Bash", "PowerShell"} & set(role.tools))
        for what in ("", "prompt"):
            bind(app, kind, what)
            rows = screen(app, h, w).split("\n")
            text = " ".join(" ".join(ln.strip().split("│")[-2] for ln in rows if ln.count("│") > 1).split())
            assert _wteam.limits(kind) in text, kind
            assert re.search(r"TOOLS can " if writes else r"TOOLS cannot write files", text), kind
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
    press(app, *TEAM)
    row(app, "start")
    assert "every role of the team is off" in app.v.msg and "claude" not in app.choice
    app.choice["claude"] = "", _wteam.NAME
    press(app, "\x1b", "\x1b", *"hi", "\r")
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
    bind(app, "builder", "haiku")
    press(app, "\r")
    row(app, "switch")
    bind(app, "builder", "prompt")
    press(app, "\r", *WIPE, *"Build ok.", "\r", *"Line 2", "DOWN", *["DOWN"] * 9, "\x05", *WIPE, *"- none")
    assert json.loads(config.read_text())["builder"]["prompt"] == _wteam.ROLES["builder"].prompt
    app.feed(["\x1b"])
    assert app.v.buf == "draft" and app.team is None and app.hub.area == "binding"
    got = json.loads(config.read_text())
    assert got["builder"] == {"model": "haiku", "active": False, "prompt": "Build ok.\nLine 2", "constraints": "- none"}
    row(app, "best")
    assert json.loads(config.read_text())["builder"]["model"] == "sonnet" and "Builder sonnet" in app.v.msg

    row(app, "start")
    press(app, "\x15", *"do it", "\r")
    conv = app.m.roots[0]
    assert conv.extra == _wteam.launch_args(got | {"builder": {**got["builder"], "model": "sonnet"}})
    kid = conv.kid("k1", role="engineering-lead", desc="cut the work")
    conv.todos["1"] = ("pending", "a task")
    jobs = {j.id: j for j in app.m.jobs()}
    assert [jobs[c.id].group for c in (conv, kid)] == ["Chief of Staff", "Engineering Lead"]  # type: ignore[attr-defined]
    app.feed(["LEFT"])
    assert "0% 0/1" in screen(app) and "ENGINEERING LEAD" in screen(app)
    assert app.v.target == "claude"
    press(app, *"next", "\r")
    assert not app.m.roots[1].team and "--agents" not in app.m.roots[1].extra  # one conversation per start


def test_no_start_with_another_team_than_shown(config: Path, app: _wintop.App) -> None:
    bind(app, "eggbot")
    row(app, "switch")
    config.write_text(_with("builder", active=False))
    row(app, "start")
    assert "changed on disk" in app.v.msg and "claude" not in app.choice
    press(app, *TEAM)
    row(app, "start")
    assert app.hub.area == "input" and app.choice["claude"][1] == "team"


def test_a_draft_survives_a_file_that_changed(config: Path, app: _wintop.App) -> None:
    bind(app, "builder", "prompt")
    press(app, "\r", *WIPE, *"mine")
    config.parent.mkdir(parents=True)
    config.write_text(_with("reviewer", model="haiku"))
    press(app, "\x1b", "\r")
    assert app.team and app.v.buf == "mine" and "kept" in app.v.msg
    app.feed(["\x1b"])
    got = _wteam.load()[0]
    assert app.team is None and got["builder"]["prompt"] == "mine" and got["reviewer"]["model"] == "haiku"


def test_nothing_is_sent_with_another_team_than_shown(config: Path, app: _wintop.App) -> None:
    press(app, *TEAM)
    row(app, "start")
    press(app, *"my goal")
    config.parent.mkdir(parents=True)
    config.write_text(_with("builder", active=False))
    app.feed(["\r"])
    assert not app.m.roots and app.v.buf == "my goal" and "changed on disk" in app.v.msg
    app.feed(["\x15"])
    press(app, *TEAM)
    press(app, "\x1b", "\x1b", *"my goal", "\r")
    assert len(app.m.roots) == 1 and '"builder"' not in " ".join(app.m.roots[0].extra)


def test_ctrl_c_warns_once_about_unsaved_texts_and_too_small_takes_only_ctrl_c(config: Path, app: _wintop.App) -> None:
    bind(app, "builder", "prompt")
    press(app, "\r", *"mine", "\x03")
    assert not app.quit and "Press Ctrl+C again to close this without saving" in app.v.msg
    screen(app, 10, 40)
    press(app, "\x1b", "x", "\r")
    assert app.team and app.v.buf.endswith("mine") and not config.exists() and not app.quit
    assert "Ctrl+C twice quits" in screen(app, 10, 60)
    app.feed(["\x03"])
    assert not app.quit
    app.feed(["\x03"])
    assert app.quit


def test_a_second_ctrl_c_drops_the_text_and_does_not_quit(config: Path, app: _wintop.App) -> None:
    app.feed([*"draft"])
    bind(app, "builder", "prompt")
    press(app, "\r", *"mine", "\x03", "\x03")
    assert app.team is None and not app.quit and app.v.buf == "draft" and not config.exists()


def test_only_claude_runs_a_role(config: Path, app: _wintop.App) -> None:
    for name in ("Codex CLI (CLI)", "Ollama (GPU)", "Claude Code (CLI)"):
        bind(app, "builder", name)
        app.feed(["\r"])
        assert ("cannot run a role yet" in app.v.msg) == ("Claude" not in name) and not config.exists()


def test_paste_is_no_command_and_an_empty_prompt_is_the_built_in_one(config: Path, app: _wintop.App) -> None:
    bind(app, "builder", "haiku")
    app.feed(["\x1b", *"[200~", *" psY\r", "\x1b", *"[201~"])
    assert not config.exists() and "claude" not in app.choice and not app.m.roots
    bind(app, "builder", "prompt")
    press(app, "\r", *WIPE, "\x1b")
    assert app.team is None and "built-in" in app.v.msg and _wteam.load() == (_wteam.defaults(), "")
    app.feed(["\r"])
    app.feed(["\x1b", *"[200~", *"x" * 5000, "\x1b", *"[201~"])
    assert len(app.v.buf) == _wteam.LIMIT


def test_the_picker_offers_the_team(app: _wintop.App) -> None:
    press(app, *"/start", "\r", "DOWN", "DOWN", "DOWN", "LEFT", "\r")
    assert app.choice["claude"][1] == "team" and "team" in app.header()
    press(app, *TEAM)
    assert app.hub.area == "binding" and app.picker is None


@pytest.mark.parametrize(("h", "w"), [(45, 160), (30, 100), (24, 80), (14, 60)])
def test_drawing(app: _wintop.App, h: int, w: int) -> None:
    app.hub.cfg["eggbot"]["prompt"] = "a\u202eb\x1b[31mred\x07"
    for kind in _wteam.ROLES:
        for what in ("platform", "model", "constraints", "prompt"):
            app.hub.area, app.hub.role = "binding", list(_wteam.ROLES).index(kind)
            app.hub.bind = next(i for i, e in enumerate(app.hub.entries()) if e[0] == what)
            for y, x, text, _ in app.draw(h, w):
                assert 0 <= y < h and x >= 0 and x + chat.wid(text) <= w and chat.clean(text) == text
            text = screen(app, h, w)
            assert "▶ BINDING" in text and _wrole.TEAM[kind][0] in text
            if what in ("constraints", "prompt"):
                assert "Enter edits" in text
    app.feed(["\r"])
    for y, x, text, _ in app.draw(h, w):
        assert 0 <= y < h and x >= 0 and x + chat.wid(text) <= w and chat.clean(text) == text
    assert "SYSTEM PROMPT" in screen(app, h, w) and "Esc save and close" in screen(app, h, w)


def test_binding_is_whole_at_every_size(app: _wintop.App) -> None:
    def column(text: str, at: int) -> str:
        return " ".join(" ".join(ln.split("│")[at] for ln in text.split("\n") if ln.count("│") > 1).split())

    for h in (*range(14, 32), 45):
        for w in (60, 89, 90, 100, 119, 120, 160):
            for kind in ("builder", "chief-of-staff"):
                bind(app, kind, "prompt")
                text = screen(app, h, w)
                assert "▶ BINDING" in text and _wrole.TEAM[kind][0] in text and "PROMPT" in text, (h, w)
                assert _wteam.limits(kind) in column(text, -2 if w >= 120 else 1), (h, w)
                app.feed(["\x1b"])
                if w >= 120 and h >= 16:
                    text = column(screen(app, h, w), -2)
                    assert "⚙ BINDING" in text and _wteam.limits(kind) in text, (h, w)


def test_a_paste_that_ends_unseen_is_over(app: _wintop.App) -> None:
    app.feed(["\x1b", *"[200~", *"abc"])
    screen(app, 10, 40)
    press(app, "\x03", "\x03", *"def")
    assert app.paste and not app.quit
    app.feed(["\x1b", *"[201~"])
    assert not app.paste
    press(app, "\x03", "\x03")
    assert app.quit
