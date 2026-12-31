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

from agent_system.observe import _wclaude, _wcodex, _whub, _winlive, _wintop, _wopencode, _wplaybook, _wrole, _wsuper, _wteam, chat, top


@pytest.fixture(autouse=True)
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    return tmp_path / "cfg" / "agent-top" / "team.json"


class Fake(_winlive.Driver):
    def __init__(self, name: str, models: list[str] | None = None) -> None:
        super().__init__(name)
        self.why, self.names = None, models or []

    def models(self) -> list[str]:
        return self.names

    def launch(self, sid: str) -> list[str]:
        return ["x"]

    def interactive(self, sid: str) -> list[str]:
        return [self.name]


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
    args = [a for a in _wteam.launch_args(cfg) if a != "--include-hook-events"]  # it takes no value
    flags = dict(zip(args[::2], args[1::2], strict=True))
    assert json.loads(flags.pop("--settings", '{"hooks": 1}')).keys() == {"hooks"}  # the one of Dr. Eggbot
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


def test_what_can_run_a_role_and_why_the_rest_cannot() -> None:
    claude, codex, gone, new = Fake("claude"), Fake("codex", ["one", "two", "--yolo", "a b"]), Fake("opencode"), Fake("codex")
    gone.why, new.why = "not on PATH", "checking"
    all_ = {"claude": claude, "codex": codex, "opencode": gone}
    assert _wteam.models("claude", {}) == list(_wteam.MODELS) and _wteam.models("codex", all_) == ["one", "two"]
    assert not _wteam.refusal("builder", "codex", all_) and not _wteam.refusal("chief-of-staff", "claude", all_)
    for name, backends, why in (
        ("opencode", all_, "not on PATH"),
        ("codex", {}, "not installed"),
        ("codex", {"codex": new}, "still being checked"),
        ("codex", {"codex": Fake("codex")}, "list of models is not known"),
        ("ollama", all_, "no tools"),
        ("agy", all_, "without asking"),
        ("cursor-agent", all_, "does not know"),
        ("gh", all_, "no agent"),
    ):
        assert why in _wteam.refusal("builder", name, backends), name
    assert "leads the team from Claude" in _wteam.refusal("chief-of-staff", "codex", all_)


def test_a_role_on_another_platform_is_saved_and_an_old_file_stays_valid(config: Path) -> None:
    cfg = _wteam.defaults()
    assert not _wteam.problem(cfg) and "platform" not in json.dumps(cfg)
    cfg["builder"] = _wteam.bound(cfg["builder"], "codex", "gpt-x")
    _wteam.save(cfg, None)
    assert _wteam.load() == (cfg, "") and json.loads(config.read_text("utf-8"))["builder"]["platform"] == "codex"
    cfg["reviewer"]["model"] = "haiku"
    _wteam.recommend(cfg)
    assert cfg["builder"]["model"] == "gpt-x" and cfg["reviewer"]["model"] == "opus"
    assert _wteam.bound(cfg["builder"], "claude", "sonnet") == _wteam.defaults()["builder"]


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
        _with("builder", platform="gh"), _with("builder", platform=["codex"], model="x"), _with("builder", platform="codex", model=""),
        _with("builder", platform="codex", model="--yolo"), _with("builder", platform="codex", model="a b"),
        _with("chief-of-staff", platform="codex", model="x"), _with("builder", more=1), _with("builder")[:-1] + ', "builder": ' + json.dumps(_wteam.defaults()["builder"]) + "}",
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
    assert agents["builder"]["prompt"] == "Build it.\n\nHard constraints:\n- No new files." + _wplaybook.FINISH + _wteam.PROTOCOL + _wteam.SHORT_REPORT + _wteam.VERDICT
    assert "reviewer" not in " ".join(flags.values()).lower() and "Nobody checks the work" in flags["--append-system-prompt"]


def test_the_roles_are_told_to_finish_and_the_lead_to_go_on() -> None:
    cfg = _wteam.defaults()
    flags, agents = args_of(cfg)
    assert _wplaybook.GO_ON in flags["--append-system-prompt"] and _wplaybook.GO_ON in _wplaybook.brief("investigation")
    known = json.loads(_wplaybook.agents_json())
    assert all(_wplaybook.FINISH in a["prompt"] for a in [*agents.values(), *known.values()])
    assert {k for k in _wteam.ROLES if _wplaybook.FINISH not in _wteam.duty(cfg, k).text} == {"eggbot"}  # he only prepares


def test_every_role_is_asked_for_a_verdict_first_but_not_eggbot() -> None:
    cfg = _wteam.defaults()
    asked = [a["prompt"] for a in json.loads(_wplaybook.agents_json()).values()]
    asked += [_wteam.duty(cfg, k).text for k in _wteam.ROLES if k != "eggbot"]
    asked += [a["prompt"] for k, a in args_of(cfg)[1].items() if k != "eggbot"]
    assert all("at most 50 lines" in p and "VERDICT: pass | findings | failed" in p and "counts instead" in p for p in asked)
    assert "VERDICT" not in _wteam.duty(cfg, "eggbot").text  # `_wegg` reads the first lines of what he says


def test_a_saved_old_reviewer_prompt_is_still_told_what_each_verdict_means() -> None:
    cfg = _wteam.defaults()
    cfg["reviewer"]["prompt"] = "Return the verdict first, pass or fail."
    for said in (_wteam.duty(cfg, "reviewer").text, args_of(cfg)[1]["reviewer"]["prompt"]):
        assert said.index("pass or fail") < said.index(_wteam.REVIEW)
    assert _wteam.REVIEW not in _wteam.duty(cfg, "builder").text
    assert "If it has findings, hand them back" in _wteam.brief(cfg)
    assert "git diff or tests" in json.loads(_wplaybook.agents_json())["reviewer"]["prompt"]


def test_an_old_team_file_loads_and_a_start_brief_is_handed_out_all_the_same(config: Path) -> None:
    old = "Ask the user if the goal is unclear."
    cfg = _wteam.defaults()
    cfg["chief-of-staff"]["prompt"] = old
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps(cfg))
    loaded, why = _wteam.load()
    assert why == "" and loaded == cfg
    said = _wteam.brief(loaded)
    assert said.index(old) < said.index(_wteam.SUPERVISED)
    assert "run_in_background to true" in _wteam.brief(_wteam.defaults())
    assert "begins with START_BRIEF" in _wteam.SUPERVISED and "PUSHBACK_ALERT start no further step" in _wteam.SUPERVISED
    assert "do not call flow-task" in said and "team size in the brief" in said
    assert "systems in production" in _wsuper.PROMPT and "size of the team" in " ".join(_wsuper.PROMPT.split())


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
        writes = not role.tools or bool({"Edit", "Write"} & set(role.tools))  # the shell of the others is locked, or not there
        for what in ("", "prompt"):
            bind(app, kind, what)
            rows = screen(app, h, w).split("\n")
            text = " ".join(" ".join(ln.strip().split("│")[-2] for ln in rows if ln.count("│") > 1).split())
            assert _wteam.limits(kind) in text, kind
            assert re.search(r"TOOLS can " if writes else r"TOOLS cannot write files", text), kind
        assert not writes or not re.search("nothing|never|none|stays", role.duty.lower())
    assert all("cannot write files" in _wteam.limits(k) and "shell" in _wteam.limits(k).lower() for k in ("researcher", "reviewer"))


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


FAR = {"builder": ("codex", "gpt-x"), "reviewer": ("opencode", "fk/m1")}


def abroad() -> _wteam.Config:
    cfg = _wteam.defaults()
    for k, where in FAR.items():
        cfg[k] = _wteam.bound(cfg[k], *where)
    return cfg


def test_roles_on_other_platforms_are_tools_and_no_agents() -> None:
    cfg = abroad()
    args = [a for a in _wteam.launch_args(cfg) if a != "--include-hook-events"]  # it takes no value
    flags = dict(zip(args[::2], args[1::2], strict=True))
    assert flags.keys() == {"--model", "--agents", "--mcp-config", "--settings", "--append-system-prompt"}
    # one that writes is asked for, also in mode auto; nothing is ever allowed here
    assert json.loads(flags["--settings"])["permissions"] == {"ask": [_wclaude.TOOL + "builder"]}
    assert json.loads(flags["--agents"]).keys() == {"eggbot", "engineering-lead", "researcher"}
    ((name, server),) = json.loads(flags["--mcp-config"])["mcpServers"].items()
    jobs = json.loads(server["args"][-1])
    assert {k: (j["platform"], j["model"], j["writes"], j["shell"]) for k, j in jobs.items()} == {
        "builder": ("codex", "gpt-x", True, True), "reviewer": ("opencode", "fk/m1", False, True),
    }  # fmt: skip
    said = flags["--append-system-prompt"]
    assert f"mcp__{name}__builder, Codex gpt-x" in said and f"mcp__{name}__reviewer, OpenCode fk/m1" in said
    assert f"mcp__{name}__" == _wclaude.TOOL and "Nobody checks" not in said
    near = said.split("by subagent_type:")[1].split("\n\n")[0]
    assert "researcher" in near and "builder" not in near
    cfg["builder"]["active"] = cfg["reviewer"]["active"] = False
    assert "--mcp-config" not in _wteam.launch_args(cfg) and _wteam.away(cfg) == {}


def test_claude_finds_nothing_to_put_in_for_in_the_text_of_a_role() -> None:
    cfg = abroad()
    cfg["builder"]["prompt"] = text = 'Use ${ANTHROPIC_API_KEY} and ${X:-"y"}.'
    args = _wteam.launch_args(cfg)
    raw = json.loads(args[args.index("--mcp-config") + 1])["mcpServers"][_wteam.SERVER]["args"][-1]
    assert "$" not in raw and json.loads(raw)["builder"]["text"].startswith(text)


def test_the_marked_entry_is_kept_and_not_its_number(config: Path, app: _wintop.App) -> None:
    codex = app.m.backends["codex"]
    codex.names = [f"gpt-{n}" for n in range(40)]  # type: ignore[attr-defined]
    cfg = _wteam.defaults()
    cfg["builder"] = _wteam.bound(cfg["builder"], "codex", "gpt-0")
    _wteam.save(cfg, None)
    bind(app, "builder", "gpt-30")
    codex.names = ["new-1", "new-2", *codex.names]  # type: ignore[attr-defined]
    screen(app)
    app.feed(["\r"])  # the list grew above the marked one
    assert app.hub.cfg["builder"]["model"] == "gpt-30"
    app.hub.role = list(_wteam.ROLES).index("researcher")  # a role with a short list
    screen(app)
    app.feed(["\r"])
    assert app.hub.cfg == {**cfg, "builder": {**cfg["builder"], "model": "gpt-30"}}
    app.feed(["DOWN"])
    screen(app)


@pytest.mark.parametrize("model", [5, None, ["gpt-x"], True])
def test_a_model_is_a_text(config: Path, model: object) -> None:
    cfg = abroad()
    cfg["builder"]["model"] = model
    assert _wteam.problem(cfg) == "unknown model for builder"


def test_the_request_names_what_does_not_hold_a_writer() -> None:
    codex, opencode = (_wteam.handover("builder", where, "m-1") for where in ("codex", "opencode"))
    for name in (".mcp.json", ".claude", ".opencode", "opencode.json", "nested .git", "your Codex rules are ignored"):
        assert name in codex, name
    assert "links that lead out of the folder" in opencode
    assert codex.startswith("Codex with m-1 does it. ") and opencode.startswith("OpenCode with m-1 does it. ")
    assert "cannot write files" in _wteam.handover("reviewer", "codex", "m-1")


def test_a_direct_role_gets_its_own_arguments() -> None:
    cfg = abroad()
    assert _wteam.solo_args(cfg, "builder") == ["--model", "gpt-x"]
    args = _wteam.solo_args(cfg, "researcher")
    assert args[:2] == ["--model", "sonnet"] and args[-2:] == ["--agent", "researcher"]
    agent = json.loads(args[3])["researcher"]
    assert args[2] == "--agents" and not {"Edit", "Write", "Agent"} & set(agent["tools"]) and "Hard constraints" in agent["prompt"]
    assert _wteam.duty(cfg, "builder")[2:] == (True, True) and _wteam.duty(cfg, "eggbot")[2:] == (False, False)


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
    # and one heading that no role name leads to: the Supervisor is no role of the team, only its own session stands there
    assert set(want) | {_wrole.SUPERVISOR} == set(_wrole.GROUPS) and _wteam.ROLES.keys() == _wrole.TEAM.keys()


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
    cfg = got | {"builder": {**got["builder"], "model": "sonnet"}}
    assert conv.extra == _wteam.launch_args(cfg, app.m.pool.file(conv.cwd))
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


def test_binding_a_role_to_a_platform_and_back(config: Path, app: _wintop.App) -> None:
    app.m.backends["codex"] = Fake("codex", ["gpt-a", "gpt-b"])
    for name, why in (("Ollama (GPU)", "no tools"), ("OpenCode (CLI)", "not installed")):
        bind(app, "builder", name)
        press(app, "\r")
        assert "cannot run this role" in app.v.msg and why in app.v.msg and not config.exists()
    bind(app, "chief-of-staff", "Codex CLI (CLI)")
    press(app, "\r")
    assert "leads the team from Claude" in app.v.msg and not config.exists()
    bind(app, "builder", "Codex CLI (CLI)")
    press(app, "\r")
    bind(app, "builder", "gpt-b")
    press(app, "\r")
    got = json.loads(config.read_text())["builder"]
    assert (got["platform"], got["model"]) == ("codex", "gpt-b") and "[Codex]" in screen(app)
    bind(app, "builder", "Claude Code (CLI)")
    press(app, "\r")
    assert json.loads(config.read_text()) == _wteam.defaults()


@pytest.mark.parametrize(("name", "model"), [("claude", "sonnet"), ("codex", "gpt-a"), ("opencode", "p/m")])
def test_start_opens_a_conversation_with_the_role(app: _wintop.App, name: str, model: str) -> None:
    app.m.backends.update(codex=Fake("codex", ["gpt-a"]), opencode=Fake("opencode", ["p/m"]))
    cfg = _wteam.defaults()
    cfg["builder"] = _wteam.bound(cfg["builder"], name, model)
    _wteam.save(cfg, None)
    bind(app, "builder", "start")
    press(app, "\r")
    (conv,) = app.m.roots
    assert (conv.backend.name, conv.model, conv.extra) == (name, model, _wteam.solo_args(cfg, "builder"))
    assert conv.duty == _wteam.duty(cfg, "builder") and app.v.target == conv.id and app.hub.area == "input"
    out = screen(app)
    assert app.v.chat and "TEAM ROLES" not in out and f"{name.upper()} #1" in out and "type a message" in out  # its own screen
    assert next(j for j in app.m.jobs() if j.id == conv.id).group == "Engineer / Builder"  # type: ignore[attr-defined]
    bind(app, "builder", "start")
    press(app, "\r")
    assert app.m.roots == [conv]  # nothing was said in it: no second one
    app.hub.open(name)  # the screen of the platform itself has no role: it is another conversation
    assert app._opened in app.m.roots and app._opened is not conv
    app.open = None
    app.enter("")
    press(app, *"for later")
    bind(app, "builder", "start")
    press(app, "\r", *"do it", "\r")
    assert conv.state == "running" and [i.text for i in conv.items if i.kind == "user"] == ["do it"]
    assert len(app.m.roots) == 2 and app.v.target == conv.id  # no new one, and what was typed in Flow is still there
    app.enter("")
    assert app.v.buf == "for later" and app.v.sel == conv.id and app.v.target != conv.id


def test_typing_in_binding_finds_a_model(config: Path, app: _wintop.App) -> None:
    app.m.backends["codex"] = Fake("codex", [f"openai/gpt-{n}" for n in range(60)] + ["openai/gpt-7-Mini"])
    app.v.buf = "draft"
    bind(app, "builder", "Codex CLI (CLI)")
    press(app, "\r")
    assert "type to search" in screen(app)

    def models() -> list[str]:
        return [e[1] for e in app.hub.entries() if e[0] == "model"]

    press(app, *"mini openai/")  # in any order and case; a slash inside of a name is no command
    assert models() == ["openai/gpt-7-Mini"] and "Find: mini openai/_  1 of 61" in screen(app)
    press(app, "\r")
    assert json.loads(config.read_text())["builder"]["model"] == "openai/gpt-7-Mini"
    assert not app.hub.find and len(models()) == 61 and app.v.buf == "draft"

    press(app, *"nothing", "\r")
    assert not models() and "no model here has nothing" in app.v.msg and "0 of 61" in screen(app)
    assert json.loads(config.read_text())["builder"]["model"] == "openai/gpt-7-Mini"
    press(app, "\x1b")
    assert app.hub.area == "binding" and app.hub.entries()[app.hub.bind][1] == "openai/gpt-7-Mini"
    press(app, "5", "\x7f", "\x7f")  # one more than was typed does not reach the draft
    assert app.hub.area == "binding" and app.v.buf == "draft" and len(models()) == 61
    press(app, "5", "\x1b", "\x1b")
    assert app.hub.area == "roles"
    app.v.buf, app.v.pos = "", 0
    bind(app, "builder")
    press(app, "/")
    assert app.v.buf == "/" and app.hub.area == "input" and not app.hub.find


def test_a_search_whose_first_letter_is_typed_anew_stays_a_search(app: _wintop.App) -> None:
    app.m.backends["codex"] = Fake("codex", ["gpt"])
    bind(app, "builder", "Codex CLI (CLI)")
    press(app, "\r", "d")
    app.feed(["\x7f", "đ"])  # Telex "dd": Backspace and the letter, often in one read
    app.feed(["\x7f", "Đ", "ú"])
    assert app.hub.find == "Đú" and not app.v.buf


def test_the_placeholder_of_an_input_method_takes_no_letter_along(app: _wintop.App) -> None:
    def lotus() -> None:  # "đ" as fcitx5-lotus types it: it takes back its U+202F first
        for k in ("a", "d", "\u202f", "\x7f", "\x7f", "đ"):
            app.feed([k])

    lotus()
    assert app.v.buf == "ađ"
    app.add_form()
    app.picker.folder = ""  # type: ignore[union-attr]
    lotus()
    assert app.picker and app.picker.folder == "ađ"


@pytest.mark.parametrize(("h", "w"), [(45, 160), (30, 100), (24, 80), (14, 60)])
def test_a_search_is_on_the_screen_at_every_size(app: _wintop.App, h: int, w: int) -> None:
    app.m.backends["codex"] = Fake("codex", [f"gpt-{n}" for n in range(60)])
    bind(app, "builder", "Codex CLI (CLI)")
    press(app, "\r")
    for typed in ("gpt-5", "x" * 120):
        press(app, *typed)
        for y, x, text, _ in app.draw(h, w):
            assert 0 <= y < h and x >= 0 and x + chat.wid(text) <= w
        assert "Find: " in screen(app, h, w) and typed[-3:] + "_" in screen(app, h, w)


def test_a_role_goes_to_codex_and_starts_with_arrows_and_enter_only(app: _wintop.App) -> None:
    app.m.backends["codex"] = Fake("codex", [f"gpt-{n}" for n in range(40)])

    def to(entry: tuple[str, str], step: str) -> None:
        for _ in range(60):
            if app.hub.entries()[app.hub.bind][:2] == entry:
                return
            press(app, step)
            screen(app)
        raise AssertionError(entry)

    press(app, "LEFT")
    order = list(_wteam.ROLES)
    while app.hub.kind != "builder":
        press(app, "DOWN" if app.hub.role < order.index("builder") else "UP")
    press(app, "\r")
    assert app.hub.area == "binding"
    to(("start", ""), "UP")
    press(app, "UP")  # from the top to the end, past a long list
    assert app.hub.entries()[app.hub.bind][1] == _whub.ROWS["start"]
    press(app, "DOWN")
    assert app.hub.bind == 0
    to(("platform", "Codex CLI (CLI)"), "DOWN")
    press(app, "\r")
    to(("model", "gpt-7"), "DOWN")
    press(app, "\r")
    to(("start", ""), "UP")
    press(app, "\r")
    (conv,) = app.m.roots
    assert (conv.backend.name, conv.model) == ("codex", "gpt-7") and conv.duty and conv.duty.kind == "builder"
    press(app, *"do it", "\r")
    assert conv.state == "running"
    conv.turn_done()
    press(app, "LEFT")
    assert not app.v.chat and app.v.sel == conv.id and app.hub.area == "input"


def test_the_own_screen_of_a_cli_does_not_drop_a_role(app: _wintop.App) -> None:
    app.m.backends.update(codex=_wcodex.Codex(), opencode=_wopencode.OpenCode())
    for be in app.m.backends.values():
        be.why = None
    for name, why in (("codex", "send the first message here"), ("opencode", "opencode")):
        conv = _winlive.Live(len(app.m.roots) + 1, app.m.backends[name], app.v.cwd, [], app.m.conv_event)  # type: ignore[arg-type]
        conv.duty = _wteam.duty(_wteam.defaults(), "builder")
        app.m.roots.append(conv)
        app.enter(conv.id)
        press(app, *"/open", "\r")
        assert not app.open and not app._pending and why in app.v.msg, name
        conv.sid = "x"
        press(app, *"/open", "\r")
        if name == "codex":  # with the sandbox of its role
            assert app.open and app.open[0] == ["codex", "resume", "x", "-s", "workspace-write"]
            app.open = None
        else:
            assert not app.open and not app._pending and why in app.v.msg


def test_no_start_of_a_role_that_cannot_run(config: Path, app: _wintop.App) -> None:
    _wteam.save(abroad(), None)
    bind(app, "builder", "start")
    app.m.backends["codex"].why = "not on PATH"
    press(app, "\r")
    assert app.v.msg == "Codex cannot run this role: not on PATH" and not app.m.roots
    row(app, "start")
    assert "QA Reviewer cannot work on OpenCode now: not installed" in app.v.msg  # the team starts, but the user knows
    bind(app, "builder", "start")
    app.m.backends["codex"] = Fake("codex", ["gpt-x"])
    config.write_text(_with("builder", active=False))
    press(app, "\r")
    assert "/team reads it again" in app.v.msg and not app.m.roots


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


def titled(text: str, kind: str) -> bool:
    """BINDING names its role: in a narrow column by the short name, so that on/off stays."""
    return _wrole.TEAM[kind][0] in text or f" {_wrole.SHORT[kind]}   o" in text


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
            assert "▶ BINDING" in text and titled(text, kind)
            if what in ("constraints", "prompt"):
                assert "Enter edits" in text
    app.feed(["\r"])
    for y, x, text, _ in app.draw(h, w):
        assert 0 <= y < h and x >= 0 and x + chat.wid(text) <= w and chat.clean(text) == text
    assert "SYSTEM PROMPT" in screen(app, h, w) and "Esc save and close" in screen(app, h, w)


@pytest.mark.parametrize("name", _wteam.PLATFORMS)
def test_binding_is_whole_at_every_size(app: _wintop.App, name: str) -> None:
    if name != "claude":
        app.m.backends[name] = Fake(name, [f"provider/a-model-with-quite-a-long-name-{n}" for n in range(60)])
        cfg = _wteam.defaults()
        for k in ("builder", "reviewer"):
            cfg[k] = _wteam.bound(cfg[k], name, "provider/a-model-with-quite-a-long-name-50")
        _wteam.save(cfg, None)

    def column(text: str, at: int) -> str:
        return " ".join(" ".join(ln.split("│")[at] for ln in text.split("\n") if ln.count("│") > 1).split())

    for h in (*range(14, 32), 45):
        for w in (60, 90, 119, 120):  # the narrowest, one column more at 90, a third one at 120
            for kind in ("builder", "chief-of-staff" if name == "claude" else "reviewer"):
                bind(app, kind, "prompt")
                text = screen(app, h, w)
                assert "▶ BINDING" in text and titled(text, kind) and "PROMPT" in text, (h, w)
                assert _wteam.limits(kind, name) in column(text, -2 if w >= 120 else 1), (h, w)
                if name != "claude":  # the model that is chosen, far down in the list
                    app.hub.bind = next(i for i, e in enumerate(app.hub.entries()) if e[2] and e[0] == "model")
                    assert "▶ provider/a-model" in screen(app, h, w), (h, w)
                app.feed(["\x1b"])
                if w >= 120 and h >= 16:
                    text = column(screen(app, h, w), -2)
                    assert "⚙ BINDING" in text and _wteam.limits(kind, name) in text, (h, w)


def test_a_paste_that_ends_unseen_is_over(app: _wintop.App) -> None:
    app.feed(["\x1b", *"[200~", *"abc"])
    screen(app, 10, 40)
    press(app, "\x03", "\x03", *"def")
    assert app.paste and not app.quit
    app.feed(["\x1b", *"[201~"])
    assert not app.paste
    press(app, "\x03", "\x03")
    assert app.quit
