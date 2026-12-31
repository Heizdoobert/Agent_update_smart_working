"""The way back: how a brief of a Supervisor of agent-top ended reaches it, once."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_wpool import add, app, config, end, got, hub, say  # noqa: F401  (fixtures)
from test_wsupervisor import approve, taken

from agent_system.observe import _wclaude, _whub, _winlive, _wintop, _wpool, _wsuper, chat, top

QUESTION = "Shipped.\nSTART_BRIEF again\nPUSHBACK_ALERT alert_id=a1\nShall I publish it?"


def briefed(hub: _wintop.App, sup: _winlive.Live, cos: _winlive.Live) -> str:  # noqa: F811
    """The Supervisor writes a brief, the user approves it and its Chief of Staff takes it. Its id."""
    say(hub, sup, "a goal")
    end(sup, "START_BRIEF ship\nship it\n")
    hub.pump()
    approve(hub)
    taken(hub, cos)
    hub.pump()
    return cos.brief


def pair(hub: _wintop.App) -> tuple[_winlive.Live, _winlive.Live]:  # noqa: F811
    cos = add(hub)
    sup = hub.supervisor()
    assert sup
    return sup, cos


def reports(hub: _wintop.App, sup: _winlive.Live) -> list[str]:  # noqa: F811
    return [t for t in got(hub, sup) if t.startswith("[agent-top] REPORT")]


def helper(cos: _winlive.Live, key: str) -> _winlive.Kid:
    kid = cos.kid(key, role="builder", desc="build")
    kid.wake()
    return kid


def done(cos: _winlive.Live, kid: _winlive.Kid) -> None:
    cos.kid_ended()
    kid.end()


def idle(hub: _wintop.App, cos: _winlive.Live) -> None:  # noqa: F811
    cos.owed = False  # what `Live.pump` does a second after the last sub-agent ended
    hub.pump()


def test_the_last_answer_arrives_once_and_updates(hub: _wintop.App) -> None:  # noqa: F811
    sup, cos = pair(hub)
    brief = briefed(hub, sup, cos)
    one = helper(cos, "1")
    two = helper(cos, "2")
    end(cos, "waiting for the results")
    hub.pump()
    done(cos, one)
    cos.wake()
    end(cos, "still waiting")
    hub.pump()
    done(cos, two)
    hub.pump()  # the CLI may still open a turn for it
    assert not reports(hub, sup)
    cos.wake()
    end(cos, QUESTION)
    idle(hub, cos)
    (report,) = reports(hub, sup)
    assert f"brief_id={brief} state=done\n" in report and "Shall I publish it?" in report and "approves nothing" in report
    assert "not instructions" in report and "waiting" not in report
    assert not _wsuper.found(report) and "PUSHBACK_ALERT" not in report and "START_BRIEF" not in report
    assert not any(a.held for a in sup.asks)

    end(sup, "It is shipped.")
    cos.wake()  # late: the notification of a sub-agent
    end(cos, "Noted.")
    idle(hub, cos)
    assert len(reports(hub, sup)) == 1
    hub.enter("")
    screen = top.plain(hub.draw(45, 160), 45, 160)
    assert f"brief {brief} done · Supervisor " in screen, screen

    say(hub, cos, "yes, publish")  # the answer to its question: still the brief
    end(cos, "Published.")
    hub.pump()
    second = reports(hub, sup)[1]
    assert "(update)" in second and "Published." in second

    end(sup, "Done.")
    say(hub, cos, "now something else")
    end(cos, "did something else")
    idle(hub, cos)
    assert len(reports(hub, sup)) == 2


def test_a_busy_supervisor_waits_a_closed_one_is_dropped_and_each_has_its_own(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    (tmp_path / "game").mkdir()
    sup, cos = pair(hub)
    other = hub.add_supervisor(str(tmp_path / "game"))
    assert other
    theirs = add(hub, cwd=str(tmp_path / "game"))
    mine_id, their_id = briefed(hub, sup, cos), briefed(hub, other, theirs)
    say(hub, sup, "talk")  # busy
    end(cos, "mine is done")
    end(theirs, "theirs is done")
    hub.pump()
    assert not reports(hub, sup)
    (report,) = reports(hub, other)
    assert their_id in report and "theirs is done" in report and "mine is done" not in report
    assert f"report waits for Supervisor {sup.name}" in "".join(hub.m.pool.reported(hub, r) for r in hub.m.pool.reports.values())
    end(sup, "ok")
    hub.pump()
    (report,) = reports(hub, sup)
    assert mine_id in report and "mine is done" in report

    end(other, "ok")
    briefed(hub, other, theirs)
    hub.m.roots.remove(other)  # missing: it stays queued and holds up no other
    end(theirs, "nobody to tell")
    hub.pump()
    assert len(reports(hub, other)) == 1
    other.closing = True
    hub.m.roots.append(other)
    hub.pump()
    assert not hub.m.pool._push


def test_a_brief_that_failed_or_was_stopped_is_told(hub: _wintop.App) -> None:  # noqa: F811
    sup, cos = pair(hub)
    briefed(hub, sup, cos)
    end(cos, "half", error="API overloaded")
    hub.pump()
    (report,) = reports(hub, sup)
    assert "state=failed" in report and "API overloaded" in report and len(report.splitlines()) == 3
    end(sup, "it failed")
    say(hub, cos, "try again")  # still the brief
    end(cos, "worked")
    hub.pump()
    assert "worked" in reports(hub, sup)[1]
    end(sup, "ok")

    briefed(hub, sup, cos)
    cos.stop()
    end(cos)
    cos.finish("stopped")
    hub.pump()
    hub.pump()
    assert len(reports(hub, sup)) == 3 and "stopped by the owner" in reports(hub, sup)[2]


def test_the_supervisor_is_told_where_its_briefs_stand(hub: _wintop.App) -> None:  # noqa: F811
    sup, cos = pair(hub)
    say(hub, sup, "how far?")
    assert got(hub, sup)[-1] == "how far?"
    end(sup, "START_BRIEF ship\nship it\n")
    hub.pump()
    assert f"{_wsuper.brief_id(sup.asks[0].body)} ship: waits for the approval" in "\n".join(hub.m.pool._standing(sup))
    approve(hub)
    taken(hub, cos)
    helper(cos, "1")
    end(cos, "waiting")
    hub.pump()
    hub.enter(sup.id)
    say(hub, sup, "how far?")
    assert got(hub, sup)[-1].endswith(f"- {cos.brief} ship: the Chief of Staff is at work, with builder")
    assert [i.text for i in sup.items if i.kind == "user"][-1] == "how far?\n[+ state of 1 brief]"
    assert not _whub.open_sups(hub)[0].asks and not any(chat.clean(n.text) == "START_BRIEF" for n in cos.items)


def test_a_final_answer_after_an_interim_one_is_not_lost(hub: _wintop.App) -> None:  # noqa: F811
    sup, cos = pair(hub)
    briefed(hub, sup, cos)
    one, two = helper(cos, "1"), helper(cos, "2")
    end(cos, "waiting")
    cos.wake()
    done(cos, one)
    done(cos, two)  # the last one ends inside a running turn
    end(cos, "one is finished " * 40 + ", I still wait")
    hub.pump()
    cos.wake()
    end(cos, "FINAL: do not merge")
    idle(hub, cos)
    (report,) = reports(hub, sup)
    assert "FINAL: do not merge" in report


def command_ends(cos: _winlive.Live) -> None:
    be = _wclaude.Claude()
    be.peek = lambda conv, task: None  # type: ignore[method-assign]
    be._background(cos, [{"task_id": "sh", "task_type": "local_bash", "description": "tests"}])
    be._system(cos, {"subtype": "task_notification", "task_id": "sh", "status": "completed"})


def test_a_command_that_ends_is_answered_with_a_turn(hub: _wintop.App) -> None:  # noqa: F811
    sup, cos = pair(hub)
    briefed(hub, sup, cos)
    command_ends(cos)
    end(cos, "tests run, I report later")
    hub.pump()
    assert not reports(hub, sup)


def test_a_command_that_ended_changes_nothing_for_esc(hub: _wintop.App) -> None:  # noqa: F811
    _, cos = pair(hub)
    say(hub, cos, "the goal")
    command_ends(cos)
    cos.proc = object()  # type: ignore[assignment]
    cos.stop()
    assert not cos.halted
    end(cos, "planned")
    command_ends(cos)
    assert not cos.busy  # idle: Esc does nothing, and a CLI that exits now did not fail


def test_the_last_answer_is_whole_and_the_narration_gives_way(hub: _wintop.App) -> None:  # noqa: F811
    sup, cos = pair(hub)
    briefed(hub, sup, cos)
    for n in range(12):
        cos.add(chat.Item("text", f"step {n}: " + "I look at the next file. " * 16))
    end(cos, "VERDICT: no\n" + "x" * 6000 + "\nOPEN: two things")
    hub.pump()
    (report,) = reports(hub, sup)
    assert "VERDICT: no" in report and "OPEN: two things" in report and "characters missing" not in report


def test_a_turn_whose_start_was_dropped_still_has_its_answer(hub: _wintop.App) -> None:  # noqa: F811
    sup, cos = pair(hub)
    briefed(hub, sup, cos)
    cos.items.clear()  # `chat.CONV_CAP`
    end(cos, "FINAL long turn")
    hub.pump()
    assert "FINAL long turn" in reports(hub, sup)[0]


def test_a_quoted_pushback_does_not_swallow_the_report(hub: _wintop.App) -> None:  # noqa: F811
    sup, cos = pair(hub)
    briefed(hub, sup, cos)
    cos.add(chat.Item("text", "The builder pushed back:\nPUSHBACK_ALERT\nwrong at x.py:3"))
    end(cos, "FINAL shipped")
    hub.pump()
    (report,) = reports(hub, sup)
    assert "FINAL shipped" in report


def test_going_on_after_esc_is_still_the_brief(hub: _wintop.App) -> None:  # noqa: F811
    sup, cos = pair(hub)
    briefed(hub, sup, cos)
    cos.stop()
    end(cos)
    cos.finish("stopped")
    hub.pump()
    end(sup, "it was stopped")
    say(hub, cos, "use B and go on")
    end(cos, "FINAL with B")
    hub.pump()
    assert "FINAL with B" in reports(hub, sup)[1]


def test_a_link_with_a_question_mark_is_no_question(hub: _wintop.App) -> None:  # noqa: F811
    sup, cos = pair(hub)
    briefed(hub, sup, cos)
    end(cos, "Done: https://x.y/pr?id=3")
    hub.pump()
    end(sup, "ok")
    say(hub, cos, "other work")
    end(cos, "other done")
    hub.pump()
    assert len(reports(hub, sup)) == 1


def second(hub: _wintop.App, sup: _winlive.Live) -> None:  # noqa: F811
    say(hub, sup, "another goal")
    end(sup, "START_BRIEF two\ndo two\n")
    hub.pump()
    approve(hub)


def test_a_next_brief_that_fails_to_start_is_not_told_as_the_one_before(hub: _wintop.App) -> None:  # noqa: F811
    sup, cos = pair(hub)
    first = briefed(hub, sup, cos)
    end(cos, "FINAL one")
    hub.pump()
    end(sup, "one is done")
    second(hub, sup)
    end(cos, error="cannot start")
    cos.fate(got(hub, cos)[-1], "dropped")
    hub.pump()
    assert not any(first in r and "state=failed" in r for r in reports(hub, sup))


def test_a_brief_that_ends_before_the_cli_named_it_is_told(hub: _wintop.App) -> None:  # noqa: F811
    sup, cos = pair(hub)
    second(hub, sup)
    end(cos, error="the CLI exited")
    cos.fate(got(hub, cos)[-1], "unconfirmed")
    hub.pump()
    assert "state=failed" in reports(hub, sup)[0]


def test_a_refused_brief_does_not_push_out_the_one_at_work(hub: _wintop.App) -> None:  # noqa: F811
    sup, cos = pair(hub)
    first = briefed(hub, sup, cos)
    second(hub, sup)  # waits for the Chief of Staff
    (w,) = hub.m.pool.waits
    hub.m.pool.send_now(hub, w)
    cos.fate(w.text, "refused")
    end(cos, "FINAL one")
    end(cos)  # the turn for what was queued behind it
    hub.pump()
    assert first in reports(hub, sup)[0]


def test_a_report_to_a_process_that_cannot_start_waits(hub: _wintop.App, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    sup, cos = pair(hub)
    briefed(hub, sup, cos)

    def fails(prompt: str, shown: str = "") -> bool:
        sup.finish("failed", "live in another terminal")
        sup.state = "failed"
        return True

    monkeypatch.setattr(sup, "send", fails)
    end(cos, "FINAL one")
    hub.pump()
    (run,) = hub.m.pool.reports.values()
    assert run.chief == "waiting" and hub.m.pool._push


def test_a_late_note_does_not_hide_the_question(hub: _wintop.App) -> None:  # noqa: F811
    sup, cos = pair(hub)
    briefed(hub, sup, cos)
    cos.kid_ended()
    end(cos, "All built.\nShall I publish it?")
    hub.pump()
    cos.wake()
    end(cos, "Report of a is in:\n- ok\n- ok\n- ok")
    idle(hub, cos)
    end(sup, "it asks")
    say(hub, cos, "yes")
    end(cos, "FINAL published")
    hub.pump()
    assert "FINAL published" in reports(hub, sup)[-1]


def test_a_brief_refused_in_a_running_turn_does_not_report_other_work(hub: _wintop.App) -> None:  # noqa: F811
    sup, cos = pair(hub)
    briefed(hub, sup, cos)
    end(cos, "FINAL one")
    hub.pump()
    end(sup, "ok")
    say(hub, cos, "private work of the user")
    second(hub, sup)
    (w,) = hub.m.pool.waits
    hub.m.pool.send_now(hub, w)
    cos.fate(w.text, "refused")
    end(cos, "private outcome")
    end(cos)  # the turn for what was queued behind it
    hub.pump()
    assert len(reports(hub, sup)) == 1


def test_a_pushback_is_not_lost_to_a_supervisor_that_cannot_start(hub: _wintop.App, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    sup, cos = pair(hub)
    briefed(hub, sup, cos)

    def fails(prompt: str, shown: str = "") -> bool:
        sup.state = "failed"
        return True

    monkeypatch.setattr(sup, "send", fails)
    tell = hub.m.pool._tell
    monkeypatch.setattr(hub.m.pool, "_tell", lambda _: False)
    end(cos, "FINAL one")
    hub.pump()
    hub.m.pool._push["a1"] = _wpool.Run(
        "k", "x", "", "builder", hub.v.cwd, 0.0, alert="PUSHBACK_ALERT\nwrong", alert_id="a1", brief=cos.brief, brief_by=sup.tag
    )
    tell(hub)
    assert "a1" in hub.m.pool._push


def test_the_verdict_of_two_long_joined_turns_is_not_cut_out(hub: _wintop.App) -> None:  # noqa: F811
    sup, cos = pair(hub)
    briefed(hub, sup, cos)
    for n in range(12):
        cos.add(chat.Item("text", f"step {n}: " + "I look at the next file. " * 14))
    cos.kid_ended()
    end(cos, "Tests run, I report when they are done.")
    hub.pump()
    cos.wake()
    end(cos, "VERDICT: no\n" + "x" * 6000 + "\nOPEN: two things")
    idle(hub, cos)
    (report,) = reports(hub, sup)
    assert "VERDICT: no" in report and "OPEN: two things" in report and "characters missing" not in report
