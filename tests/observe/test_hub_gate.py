"""The gate of the hub: what may be merged, the two keys it takes, a request for permission in it, and the QA Trace."""

from __future__ import annotations

import dataclasses
import json
import os
import re
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from agent_system.observe import _wclaude, _whub, _winboard, _wintop, _wteam, chat, top
from agent_system.observe._whub import pull_of
from agent_system.observe._winlive import Ask, Driver, Live
from agent_system.observe._wrole import TEAM

SHA = "a" * 40
PASTE = "\x1b[200~", "\x1b[201~"
RUN = "https://github.com/o/r/actions/runs/{}/job/{}"


def check(name: str, end: str = "SUCCESS", at: str = "2026-01-01T00:00:00Z", run: int = 1, **own: Any) -> dict[str, Any]:
    return {
        "name": name,
        "workflowName": "CI",
        "status": "COMPLETED",
        "conclusion": end,
        "startedAt": at,
        "detailsUrl": RUN.format(run, at),
        **own,
    }


def view(*checks: dict[str, Any], **own: Any) -> dict[str, Any]:
    return {
        "number": 12,
        "url": "https://github.com/o/r/pull/12",
        "title": "fix the login",
        "state": "OPEN",
        "isDraft": False,
        "headRefOid": SHA,
        "baseRefName": "main",
        "mergeable": "MERGEABLE",
        "mergeStateStatus": "CLEAN",
        "reviewDecision": "",
        "statusCheckRollup": list(checks) or [check("a"), check("b")],
        **own,
    }


def pull(*checks: dict[str, Any], **own: Any) -> _whub.Pull:
    got = pull_of(view(*checks, **own), "/w")
    assert got
    return got


# ---- what gh says ------------------------------------------------------------


def test_only_an_open_pull_request_with_finished_checks_has_a_gate() -> None:
    p = pull()
    assert (p.number, p.passed, p.total, p.skipped, p.why) == (12, 2, 2, 0, "")
    for d in (
        view(state="MERGED"),
        view(statusCheckRollup=[]),
        view(check("a"), check("b", "", status="IN_PROGRESS")),
        view(check("a"), {"context": "ci/old", "state": "PENDING"}),
        view(check("a"), check("b", "", status="COMPLETED")),
        view(headRefOid=""),  # gh would then merge any head
        view(headRefOid="--admin"),
    ):
        assert pull_of(d, "/w") is None


@pytest.mark.parametrize("end", ["FAILURE", "CANCELLED", "STALE", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE", "NEW_WORD"])
def test_a_check_that_did_not_pass_blocks(end: str) -> None:
    p = pull(check("a"), check("b", end))
    assert p.passed == 1 and p.why.startswith("checks: 1 ")


def test_skipped_checks_are_not_counted_as_passed() -> None:
    p = pull(check("a"), check("b", "SKIPPED"), check("c", "NEUTRAL"))
    assert (p.passed, p.total, p.skipped, p.why) == (1, 3, 2, "")
    assert pull(check("a", "SKIPPED")).why == "every check was skipped"


def test_a_rerun_replaces_only_its_own_first_run() -> None:
    old, new = check("a", "FAILURE"), check("a", at="2026-01-01T01:00:00Z")
    for order in ((old, new), (new, old)):
        assert (pull(*order).total, pull(*order).why) == (1, "")
    assert pull(check("a"), check("a", "FAILURE", "2026-01-01T01:00:00Z")).why
    assert pull_of(view(check("a"), check("a", "", "", status="QUEUED")), "/w") is None  # the re-run has not started
    both = pull(check("a", "FAILURE", run=1), check("a", at="2026-01-01T01:00:00Z", run=2))  # push and pull_request
    assert (both.passed, both.total, both.why) == (1, 2, "checks: 1 failed")


@pytest.mark.parametrize(
    ("own", "why"),
    [
        ({"isDraft": True, "mergeStateStatus": "DRAFT"}, "it is a draft"),
        ({"mergeable": "CONFLICTING", "mergeStateStatus": "DIRTY"}, "it has conflicts"),
        ({"mergeable": "UNKNOWN", "mergeStateStatus": "UNKNOWN"}, "GitHub does not know yet whether it can be merged"),
        ({"mergeStateStatus": None}, "GitHub does not know yet whether it can be merged"),
        ({"mergeStateStatus": "BLOCKED", "reviewDecision": "REVIEW_REQUIRED"}, "it needs a review"),
        ({"reviewDecision": "CHANGES_REQUESTED"}, "a reviewer wants changes"),
        ({"mergeStateStatus": "BLOCKED"}, "a rule of the base branch is not met"),
        ({"mergeStateStatus": "BEHIND"}, "its branch is behind the base branch"),
    ],
)
def test_not_ready(own: dict[str, Any], why: str) -> None:
    assert pull(**own).why == why


# ---- the merge itself --------------------------------------------------------


class Now(threading.Thread):
    """A thread that has ended when `start` returns."""

    def start(self) -> None:
        self.run()


def repo(monkeypatch: pytest.MonkeyPatch, d: dict[str, Any], merge: tuple[int, str] = (0, ""), state: str = "MERGED") -> list[list[str]]:
    calls: list[list[str]] = []

    def call(argv: list[str], cwd: str | None = None, secs: float = 20) -> tuple[int, str]:
        if argv[0] == "git":
            return 0, SHA if argv[-1] == "HEAD" and "--abbrev-ref" not in argv else "feat/x"
        calls.append(argv)
        if argv[2] == "merge":
            return merge
        return 0, state if argv[-1] == ".state" else json.dumps(d)

    monkeypatch.setattr(_whub, "_call", call)
    monkeypatch.setattr(_whub.threading, "Thread", Now)
    return calls


def test_merge_names_the_commit_that_was_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    calls, r = repo(monkeypatch, view()), _whub.Repo()
    r.merge(pull())
    assert [c for c in calls if c[2] == "merge"] == [["gh", "pr", "merge", "12", "--repo", "o/r", "--merge", "--match-head-commit", SHA]]
    assert [c[:6] for c in calls if c[-1] == ".state"] == [["gh", "pr", "view", "12", "--repo", "o/r"]]
    assert r.said == "PR #12 is merged" and not r.merging


def test_the_folder_says_which_repository_it_is(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in ("GH_REPO", "GIT_DIR", "GIT_WORK_TREE"):
        monkeypatch.setenv(name, "other/place")
    said = _whub._call([sys.executable, "-c", "import os; print(sorted({'GH_REPO', 'GIT_DIR', 'GIT_WORK_TREE'} & {*os.environ}))"])
    assert said == (0, f"[]{os.linesep}")
    assert pull(url="https://git.example.com/a/b/pull/12").repo == "git.example.com/a/b"
    for url in ("", None, "https://github.com/o/r/issues/1", "https://github.com/o/r --admin/pull/1"):
        assert pull_of(view(url=url), "/w") is None
    calls, r = repo(monkeypatch, view()), _whub.Repo()
    r.show(pull())
    assert calls == [["gh", "pr", "diff", "12", "--repo", "o/r"]]


@pytest.mark.parametrize("w", [60, 80, 160])
def test_the_gate_names_the_repository_as_a_whole(app: _wintop.App, gate: list[_whub.Pull], w: int) -> None:
    where = "some-organisation/a-repository-with-a-long-name"
    show(app, pull(url=f"https://github.com/{where}/pull/12"))
    rows = [ln for ln in screen(app, 30, w).split("\n") if ln.count("│") > (7 if w >= 120 else 3)]
    text = "".join(ln.split("│")[-5 if w >= 120 else -3].strip() for ln in rows).replace(" ", "")
    assert where in text, screen(app, 30, w)
    press(app, "\r")
    text = "".join(ln.strip(" │") for ln in screen(app, 30, w).split("\n")).replace(" ", "")  # over the whole width
    assert f"intomainof{where}?" in text


def test_nothing_is_merged_in_another_repository(monkeypatch: pytest.MonkeyPatch) -> None:
    calls, r = repo(monkeypatch, view(url="https://github.com/else/where/pull/12")), _whub.Repo()
    r.merge(pull())
    assert not [c for c in calls if c[2] == "merge"] and "it changed" in r.said


@pytest.mark.parametrize(
    "own", [{"headRefOid": "b" * 40}, {"isDraft": True}, {"reviewDecision": "CHANGES_REQUESTED"}, {"baseRefName": "x"}]
)
def test_nothing_is_merged_that_changed_since(monkeypatch: pytest.MonkeyPatch, own: dict[str, Any]) -> None:
    calls, r = repo(monkeypatch, view(**own)), _whub.Repo()
    r.merge(pull())
    assert not [c for c in calls if c[2] == "merge"] and "it changed" in r.said and not r.merging


def test_a_merge_is_only_said_when_github_says_it(monkeypatch: pytest.MonkeyPatch) -> None:
    for merge, state, want in (
        ((0, ""), "OPEN", "not done yet"),  # a merge queue
        ((-1, "TimeoutExpired"), "MERGED", "is merged"),
        ((1, "head was\x1b[31m modified\n"), "OPEN", "is not merged: head was modified"),
    ):
        repo(monkeypatch, view(), merge, state)
        r = _whub.Repo()
        r.merge(pull())
        assert want in r.said


# ---- the keys ----------------------------------------------------------------


class Fake(Driver):
    def __init__(self) -> None:
        super().__init__("claude")
        self.why = None

    def launch(self, sid: str) -> list[str]:
        return ["x"]

    def prompt(self, conv: Live, text: str) -> None:
        pass


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _wintop.App:
    def start(self: Live) -> bool:
        self.proc = object()  # type: ignore[assignment]
        return True

    monkeypatch.setattr(Live, "_start", start)
    monkeypatch.setattr(Live, "pump", lambda self: False)
    monkeypatch.setattr(_wteam, "load", lambda: (_wteam.defaults(), ""))
    m = _wintop.Model([], {}, "")
    m.backends = {"claude": Fake()}
    m.poll()
    a = _wintop.App(m, str(tmp_path))
    a.v.target = "claude"
    a.feed([*"fix it", "\r"])
    a.feed(["LEFT"])  # the gate is in Flow
    return a


def screen(a: _wintop.App, h: int = 45, w: int = 160) -> str:
    return top.plain(a.draw(h, w), h, w)


@pytest.fixture
def gate(app: _wintop.App, monkeypatch: pytest.MonkeyPatch) -> list[_whub.Pull]:
    """The app with a pull request that is ready and the keys on its row "Merge"; the merges that were asked for."""
    merged: list[_whub.Pull] = []
    monkeypatch.setattr(app.hub.repo, "merge", merged.append)
    show(app, pull())
    screen(app)
    to_merge(app)
    return merged


def to_merge(a: _wintop.App) -> None:
    """With the arrows from the list to "Merge"."""
    for _ in range(9):
        a.feed(["DOWN"])
        screen(a)
    assert a.hub.area == "gate" and a.hub.choices()[a.hub.gate_row] == "Merge"


def show(a: _wintop.App, p: _whub.Pull | None) -> None:
    a.hub.repo.pulls[a.folder(a.selected())] = 0.0, dataclasses.replace(p, folder=a.folder(a.selected())) if p else None


def wait(a: _wintop.App, secs: float) -> None:
    a._entered -= secs
    if a.confirm and a.confirm.since is not None:
        a.confirm.since -= secs


def press(a: _wintop.App, *keys: str, secs: float = 1) -> None:
    """Each key by itself, on what the last frame showed, after so many seconds."""
    for k in keys:
        wait(a, secs)
        a.feed([k])
        screen(a)


def test_merge_takes_two_answers_with_no_chosen_first(app: _wintop.App, gate: list[_whub.Pull]) -> None:
    text = screen(app)
    assert "QA GATE · PR #12 READY" in text and "2/2 checks passed" in text and "❯ Merge" in text
    press(app, "\r")
    text = screen(app)
    assert f"Merge PR #12 ({SHA[:12]}) into main of o/r?" in text and "❯ No" in text and "  Yes, ask me once more" in text
    press(app, "DOWN")
    assert "❯ Yes, ask me once more" in screen(app)
    press(app, "\r")
    text = screen(app)
    assert not gate and f"Merge PR #12 now, commit {SHA[:12]}?" in text and "❯ No" in text  # No again
    press(app, "DOWN")
    app.feed([])  # no key at all is no answer
    press(app, "\r", "\r", "\r")
    assert [(p.number, p.sha) for p in gate] == [(12, SHA)]


def test_a_title_cannot_look_like_the_rows_of_the_question(app: _wintop.App, gate: list[_whub.Pull]) -> None:
    show(app, pull(title="fine\n❯ No   Yes \x1b[31mred"))
    screen(app)
    press(app, "\r")
    out = screen(app)
    assert 'title: "fine  No   Yes red"' in out and [ln.count("❯ No") for ln in out.split("\n") if "❯ No" in ln] == [1]


@pytest.mark.parametrize("first", [True, False])
def test_enter_alone_is_no(app: _wintop.App, gate: list[_whub.Pull], first: bool) -> None:
    press(app, "\r", *([] if first else ["DOWN", "\r"]))
    assert app.confirm
    press(app, "\r")
    assert not gate and not app.confirm and app.v.msg == "not merged"


@pytest.mark.parametrize("second", [True, False])
@pytest.mark.parametrize(
    "keys",
    [
        [["m"]],
        [["y"]],
        [["1"]],
        [[" "]],
        [["\x1b"]],
        [["UP"]],
        [["\x03"]],
        [["\x04"]],
        [["\x19"]],
        [["LEFT"]],
        [["\t"]],
        [["CLICK 3 3"]],
        [["x", "\r"]],
        [[*PASTE[0], "\r", *PASTE[1]]],
        [[*PASTE[0]], ["\r"], [*PASTE[1]]],
    ],
)
def test_anything_else_cancels(app: _wintop.App, gate: list[_whub.Pull], keys: list[list[str]], second: bool) -> None:
    press(app, "\r", "DOWN", *(["\r", "DOWN"] if second else []))
    assert app.confirm and app.confirm.row
    wait(app, 1)
    for k in keys:
        app.feed(k)
        screen(app)
    assert not app.confirm or not app.confirm.row
    press(app, "\r")
    assert not gate


@pytest.mark.parametrize(("secs", "ok"), [(0.0, False), (0.4, False), (0.6, True), (19.0, True), (20.5, False)])
def test_yes_has_its_time(app: _wintop.App, gate: list[_whub.Pull], secs: float, ok: bool) -> None:
    press(app, "\r", "DOWN", "\r")
    app.feed(["DOWN"])
    screen(app)
    wait(app, secs)
    app.feed(["\r"])
    assert bool(gate) is ok


def test_held_and_pasted_keys_never_merge(app: _wintop.App, gate: list[_whub.Pull]) -> None:
    wait(app, 1)
    for _ in range(99):  # Enter held down
        app.feed(["\r"])
        screen(app)
        if app.confirm and app.confirm.since:
            app.confirm.since -= 1
    assert app.confirm and not app.confirm.row and not gate
    for keys in (["DOWN", "\r"], ["DOWN", "\r", "DOWN", "\r"], ["\r", "\r"]):
        wait(app, 1)
        app.feed(keys)
        screen(app)
    assert not gate


def test_a_choice_that_was_not_drawn_does_not_count(app: _wintop.App, gate: list[_whub.Pull]) -> None:
    press(app, "\r", "DOWN", "\r")
    app.feed(["DOWN"])
    wait(app, 1)
    app.feed(["\r"])
    assert not gate and app.confirm


@pytest.mark.parametrize("area", ["platforms", "roles", "tabs", "binding", "gate"])
@pytest.mark.parametrize("text", [" fix it", "say no", "\rps 3", "2\r"])
def test_text_pasted_without_marks_is_no_command(
    app: _wintop.App, gate: list[_whub.Pull], monkeypatch: pytest.MonkeyPatch, area: str, text: str
) -> None:
    saved: list[Any] = []
    monkeypatch.setattr(_wteam, "save", lambda *a: saved.append(a) or (None, ""))
    app.hub.area, app.hub.bind = area, len(app.hub.entries()) - 6  # a model that Enter would choose
    app.feed([*text])
    assert not saved and app.hub.area == "input" and not app.hub.tab and not app.team and not app.confirm and not app.open
    assert app.v.buf == text.strip("\r") or text.endswith("\r") and app.v.chat  # text of the box, as it was typed
    assert app.hub.cfg == _wteam.defaults()


@pytest.mark.parametrize("second", [True, False])
@pytest.mark.parametrize("own", [{"headRefOid": "b" * 40}, {"isDraft": True}, {"baseRefName": "release"}, None])
@pytest.mark.parametrize("drawn", [True, False])
def test_a_changed_pull_request_cancels(
    app: _wintop.App, gate: list[_whub.Pull], own: dict[str, Any] | None, drawn: bool, second: bool
) -> None:
    press(app, "\r", "DOWN", *(["\r", "DOWN"] if second else []))
    wait(app, 1)
    show(app, None if own is None else pull(**own))
    if drawn:
        screen(app)
    app.feed(["\r"])
    assert not gate and not app.confirm


def test_a_changed_selection_cancels(app: _wintop.App, gate: list[_whub.Pull]) -> None:
    first = app.v.sel
    app.v.target = "claude"
    app.feed([*"another", "\r"])  # in the same folder, so with the same pull request
    app.feed(["LEFT"])
    second = app.selected()
    assert second and second.id != first
    screen(app)
    to_merge(app)
    press(app, "\r", "DOWN", "\r", "DOWN")
    app.v.sel = first
    screen(app)
    press(app, "\r")
    assert not gate


def test_not_ready_has_no_merge(app: _wintop.App, gate: list[_whub.Pull]) -> None:
    show(app, pull(check("a", "FAILURE"), isDraft=True))
    text = screen(app)
    assert "NOT READY" in text and "it is a draft · checks: 1 failed" in text and "Merge" not in text
    assert app.hub.choices() == ["Preview the changes", "Send back"] and app.hub.gate_row == 1
    app.hub.repo.merging = app.hub.gate
    show(app, pull())
    assert "Merge" not in screen(app)


def test_send_back_writes_and_sends_nothing(app: _wintop.App, gate: list[_whub.Pull], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app, "send", lambda: pytest.fail("sent"))
    press(app, "UP")
    job = app.hub.gate_job
    press(app, "\r")
    assert app.v.buf.startswith("PR #12 goes back to you") and app.hub.area == "input" and app.v.target == job


def test_the_gate_is_left_with_up_and_esc(app: _wintop.App, gate: list[_whub.Pull]) -> None:
    press(app, "UP", "UP", "UP")
    assert app.hub.area == "input"
    to_merge(app)
    press(app, "\x1b")
    assert app.hub.area == "input" and not app.v.chat


def test_a_closed_preview_stays_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    work: list[Any] = []
    monkeypatch.setattr(_whub, "_call", lambda *_: (0, "+x"))
    monkeypatch.setattr(_whub.threading, "Thread", lambda target, daemon: type("T", (), {"start": lambda self: work.append(target)})())
    r = _whub.Repo()
    r.show(pull())
    r.preview = None
    work[0]()
    assert r.preview is None
    r.show(pull())
    work[1]()
    assert r.preview == (12, ["+x"])


# ---- a request for permission ------------------------------------------------


def ask(a: _wintop.App, body: str, tool: str = "Bash") -> list[bool]:
    got: list[bool] = []
    conv = a.m.roots[0]
    conv.ask(Ask("1", conv, tool, body, lambda allow, _: got.append(allow), "why"))
    return got


@pytest.mark.parametrize(("h", "w"), [(45, 160), (24, 80), (30, 100)])
def test_a_request_goes_first_and_is_allowed_only_when_all_was_shown(app: _wintop.App, gate: list[_whub.Pull], h: int, w: int) -> None:
    got = ask(app, "\n".join(f"line {i} of it" for i in range(70)))
    text = screen(app, h, w)
    assert "needs you: allow Bash?" in text and not app._ask_visible  # the list says who asks, Enter goes there
    app.enter(app.m.roots[0].id)
    text = screen(app, h, w)
    assert "asks: Bash" in text and "of 72" in text and "QA GATE" not in text and app.hub.gate is None
    assert "❯ Deny" in text and "  Allow once" in text
    assert app._ask_at
    app._ask_at -= 1
    wait(app, 1)
    app.feed(["DOWN"])
    assert "❯ Allow once" in screen(app, h, w)
    app.feed(["\r"])
    assert not got and "scroll to the end" in app.v.msg
    seen = text
    for _ in range(40):
        app.feed(["PGDN"])
        seen += screen(app, h, w)
    assert all(f"line {i} of it" in seen for i in range(70))
    wait(app, 1)
    app.feed(["\r"])
    assert got == [True]


def asked(a: _wintop.App, body: str = "echo hi") -> list[bool]:
    """In the session, one second after its request came up."""
    a.enter(a.m.roots[0].id)
    got = ask(a, body)
    screen(a)
    assert a._ask_at
    a._ask_at -= 1
    return got


@pytest.mark.parametrize("allow", [True, False])
@pytest.mark.parametrize("where", ["codex", "opencode"])
@pytest.mark.parametrize(("h", "w"), [(45, 160), (24, 80), (14, 60)])
def test_a_job_for_another_cli_is_read_whole_before_it_is_allowed(app: _wintop.App, where: str, h: int, w: int, allow: bool) -> None:
    lead = app.m.roots[0]
    lead.backend, lead.away, lead.state = _wclaude.Claude(), {"builder": (where, "m-1")}, "running"
    said: list[dict[str, Any]] = []
    lead.write = said.append  # type: ignore[method-assign]
    name, given = _wclaude.TOOL + "builder", {"title": "fix it", "brief": "\n".join(f"step {i} of it" for i in range(200))}
    lead.backend.read(lead, {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t1", "name": name, "input": given}]}})
    ask = {"subtype": "can_use_tool", "tool_name": name, "input": given, "tool_use_id": "t1"}
    lead.backend.read(lead, {"type": "control_request", "request_id": "r", "request": ask})
    app.enter(lead.kids["t1"].id)  # its own row; nothing can be written there, but this is answered there
    seen = screen(app, h, w)
    assert "❯ Deny" in seen and app._ask_at
    app._ask_at -= 1
    wait(app, 1)
    app.feed(["DOWN"])
    assert "❯ Allow once" in screen(app, h, w)
    app.feed(["\r"])
    assert not said and "scroll to the end" in app.v.msg
    rows = dict.fromkeys(seen.split("\n"))  # each once, in their order
    for _ in range(60):
        app.feed(["PGDN"])
        rows.update(dict.fromkeys(screen(app, h, w).split("\n")))
    other = re.compile("PgUp/PgDn|Deny|Allow once|to choose|view only|●|ctx -")
    flat = "".join("".join(x.replace("│", " ").split()) for x in rows if "│" in x and not other.search(x))
    assert "".join(_wteam.handover("builder", where, "m-1").split()) in flat and "agent-top-team__builder" in flat
    assert all(f"step{i}ofit" in flat for i in range(200))
    if not allow:
        app.feed(["UP"])
        screen(app, h, w)
    wait(app, 1)
    app.feed(["\r"])
    (got,) = [d["response"]["response"] for d in said]
    assert got["behavior"] == ("allow" if allow else "deny") and got.get("updatedInput", given) == given and len(got) == 2


def test_deny_is_chosen_and_a_long_tool_name(app: _wintop.App) -> None:
    name = "mcp__" + "x" * 90 + "_end"
    got = ask(app, "{}", name)
    app.enter(app.m.roots[0].id)
    assert "_end" in screen(app, 24, 80)
    assert app._ask_at
    app._ask_at -= 1
    press(app, "\r")
    assert got == [False]


@pytest.mark.parametrize("lines", [1, 30])
@pytest.mark.parametrize(("h", "w"), [(14, 60), (14, 80), (15, 80), (16, 80), (17, 80), (18, 80)])
@pytest.mark.parametrize("tool", ["Bash", "mcp__claude_ai_Google_Drive__download_file_content", "mcp__" + "x" * 90 + "_end"])
def test_the_tool_is_shown_before_a_request_counts_as_shown(app: _wintop.App, h: int, w: int, tool: str, lines: int) -> None:
    ask(app, "\n".join(["{}"] * lines), tool)
    app.enter(app.m.roots[0].id)
    seen = screen(app, h, w)
    for _ in range(40):
        if app._ask_end:
            break
        app.feed(["PGDN"])
        seen += screen(app, h, w)
    assert app._ask_end and tool[-12:] in seen


@pytest.mark.parametrize(
    "keys",
    [
        [["DOWN", "\r"]],  # in one read
        [["\r", "\r"]],
        [["\x19"]],
        [["y"], ["\x7f"]],
        [["1"], ["\x7f"]],
        [[*PASTE[0], *"DOWN", "\r", *PASTE[1]]],
        [[*PASTE[0]], ["DOWN"], ["\r"], [*PASTE[1]]],
        [["DOWN"], [*PASTE[0], "x", *PASTE[1]], ["\x7f"], ["\r"]],  # typing or pasting takes the choice back
        [["DOWN"], ["\x15"], ["\r"]],
        [["DOWN"], ["\t"]],
        [["CLICK 9 9"]],
    ],
)
def test_nothing_else_allows(app: _wintop.App, keys: list[list[str]]) -> None:
    got = asked(app)
    for k in keys:
        wait(app, 1)
        app.feed(k)
        screen(app)
    assert True not in got


def test_an_arrow_and_an_enter_meant_for_the_text_do_not_answer(app: _wintop.App) -> None:
    app.enter(app.m.roots[0].id)
    app.feed([*"some text"])
    got = ask(app, "echo hi")
    screen(app)
    app.feed(["DOWN"])  # the request came up just before
    screen(app)
    assert app.ask_row == 0 and app._ask_at
    app._ask_at -= 1
    press(app, "\r")
    assert not got and app.v.buf == "some text" and "it is kept" in app.v.msg
    press(app, "DOWN", "\r")  # still for the text, however long the request is there
    assert not got and app.v.buf == "some text" and app.ask_row == 0
    press(app, "\x15", "DOWN", "\r")  # now it is meant
    assert got == [True] and not app.v.buf
    press(app, "UP")
    assert app.v.buf == "some text"


def test_arrows_move_in_a_draft_while_a_request_waits(app: _wintop.App) -> None:
    app.enter(app.m.roots[0].id)
    app.feed(["o", "n", "e", "\n", "t", "w", "o"])
    app.feed(["UP"])
    got = ask(app, "echo hi")
    screen(app)
    assert app._ask_at
    app._ask_at -= 1
    at = app.v.pos
    press(app, "DOWN")
    assert app.v.pos > at and app.ask_row == 0
    press(app, "\r")
    assert not got and app.v.buf == "one\ntwo"


def test_a_held_enter_never_answers(app: _wintop.App) -> None:
    got = asked(app)
    app.feed(["DOWN"])
    screen(app)
    app._entered = _wintop.time.monotonic()
    for _ in range(50):
        app.feed(["\r"])
        screen(app)
    assert not got


def test_the_first_repeat_of_a_held_enter_does_not_answer_the_next_request(app: _wintop.App) -> None:
    got = asked(app)
    more = ask(app, "echo two")
    press(app, "DOWN", "\r")
    assert got == [True] and app._ask_at
    app._ask_at -= 1
    press(app, "\r", secs=0.7)
    assert not more
    press(app, "\r")
    assert more == [False]


def test_the_next_request_starts_with_deny(app: _wintop.App) -> None:
    got = asked(app)
    more = ask(app, "echo two")
    press(app, "DOWN", "\r")
    assert got == [True] and not more and app.ask_row == 0
    assert app._ask_at
    app._ask_at -= 1
    press(app, "\r")
    assert more == [False]


def test_a_request_ends_the_question(app: _wintop.App, gate: list[_whub.Pull]) -> None:
    press(app, "\r", "DOWN", "\r", "DOWN")
    ask(app, "echo hi")
    screen(app)
    app.m.roots[0].asks.clear()
    screen(app)
    press(app, "\r")
    assert not gate


def test_no_merge_question_while_a_request_waits(app: _wintop.App, gate: list[_whub.Pull]) -> None:
    ask(app, "echo hi")
    press(app, "\r")
    assert not app.confirm and not gate


# ---- QA Trace ----------------------------------------------------------------

BEARER, PASSWORD = "Bearer abcdef0123456789xyz", 'PASSWORD="hunter two'


def reviewer(n: int, **own: Any) -> _wintop.Job:
    return _wintop.Job(f"r{n}", "done", "", group=TEAM["reviewer"][0], description=f"review {n}", began=float(n), **own)


def ran(n: int, command: str, text: str, status: str = "ok") -> chat.Item:
    return chat.Item("tool", text, f"t{n}", "Bash", json.dumps({"command": command}), status)


def trace(a: _wintop.App, jobs: list[_wintop.Job], items: list[chat.Item], job: Any = None, height: int = 20) -> str:
    a.items = lambda _: items  # type: ignore[method-assign, assignment]
    c = _winboard._Canvas(height, 90)
    _whub._trace(c, a, job, jobs, (0, 0, height, 90))
    return top.plain(c.ops, height, 90)


def test_newest_first_with_result_and_evidence(app: _wintop.App) -> None:
    text = trace(
        app, [reviewer(1), reviewer(2)], [ran(1, "pytest", "3 passed"), ran(2, "ruff", "bad", "fail"), chat.Item("text", "All good")]
    )
    at = [text.index(s) for s in ("review 2", "review 1", "RESULT", "All good", "2 commands", "✖ $ ruff", "✔ $ pytest", "3 passed")]
    assert at == sorted(at)


def test_unreadable_transcript_says_so(app: _wintop.App) -> None:
    text = trace(app, [reviewer(1)], [_wintop._UNREAD])
    assert "no transcript of this agent can be read" in text and "not known" in text and "0 commands" not in text


def test_secrets_are_masked_before_anything_is_cut(app: _wintop.App) -> None:
    long = "x" * 280
    items = [
        ran(1, f"curl -H 'Authorization: {BEARER}' {long}", f'> Authorization: {BEARER}\n{PASSWORD}"'),
        ran(2, f'echo {long} {PASSWORD}{long}"', "a Bea\x1b[1mrer abcdef0123456789xyz"),
        ran(3, "cat .env", "plain words of a secrets file"),
        chat.Item("tool", "", "t4", "Bash", '{"command": "curl -H \'Authorization: ' + BEARER, "run"),
        chat.Item("text", f'I used {BEARER} and {PASSWORD}"'),
    ]
    text = trace(app, [reviewer(1, result=f"I used {BEARER}")], items, height=40)
    assert "REDACTED" in text
    for secret in ("abcdef", "hunter", "secrets file: no", "plain words"):
        assert secret not in text
    assert "hunter" not in _wintop._first_line("x" * 180 + f' {PASSWORD}{long}"')


def test_a_command_given_as_a_list_is_shown(app: _wintop.App) -> None:
    def listed(n: int, *words: Any) -> chat.Item:
        return chat.Item("tool", "out", f"t{n}", "shell", json.dumps({"command": words}), "ok")

    text = trace(app, [reviewer(1)], [listed(1, "bash", "-lc", "pytest -q"), listed(2, "git", "log", "a b", PASSWORD + '"')], height=40)
    assert "$ pytest -q" in text and "$ git log 'a b'" in text and "hunter" not in text
    assert _winboard._summary((("shell", json.dumps({"command": ["bash", "-lc", "pytest -q"]}), "ok"),), 90)[2][0] == "ran tests"


def test_output_cannot_reach_the_terminal_raw(app: _wintop.App) -> None:
    trace(app, [reviewer(1)], [ran(1, "echo \x1b]0;t\x07a\u202eb", "\x1b[2Jred\x9b1m\r50%\r100%\x00\x1b")])
    c = _winboard._Canvas(20, 90)
    _whub._trace(c, app, None, [reviewer(1)], (0, 0, 20, 90))
    assert all(t.isprintable() for _, _, t, _ in c.ops)


def test_the_place_is_kept_when_more_is_run(app: _wintop.App) -> None:
    items = [ran(i, f"cmd-{i}.", "out") for i in range(40)]
    jobs = [reviewer(1)]
    trace(app, jobs, items)
    app.hub.scroll = 21
    before = trace(app, jobs, items).split("RESULT")[-1].split("\n")[3:]
    items += [ran(i, f"cmd-{i}.", "out\nand more") for i in range(40, 45)]
    after = trace(app, [*jobs, reviewer(2)], items)
    assert "review 2" in after and [ln for ln in before if "cmd" in ln][1] in after
    app.hub.scroll = 0
    assert "cmd-44." in trace(app, jobs, items)


def test_a_report_that_was_handed_over_is_the_result(app: _wintop.App) -> None:
    job = reviewer(1)
    report = chat.Item("tool", "ok", id="h", name="SubagentHandback", inp=json.dumps({"message": "Verdict: pass"}), status="ok")
    out = trace(app, [job], [chat.Item("text", "Now I hand it over."), report])
    assert "Verdict: pass" in out and "Now I hand" not in out


def test_a_merge_under_way_is_not_amber(app: _wintop.App, gate: list[_whub.Pull]) -> None:
    def tints() -> list[set[str]]:
        ops = app.draw(45, 160)
        return [{style for _, _, text, style in ops if part in text} for part in ("QA GATE · PR #12", "checks passed")]

    assert tints() == [{"goldb_gate"}, {"gold_gate"}]
    app.hub.repo.merging = app.hub.gate
    show(app, pull())
    assert tints() == [{"bold_gate"}, {"_gate"}]
