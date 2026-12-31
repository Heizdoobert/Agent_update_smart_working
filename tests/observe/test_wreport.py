"""The way back: how a brief of a Supervisor of agent-top ended reaches it, once."""

from __future__ import annotations

from pathlib import Path

from test_wpool import add, app, config, end, got, hub, say  # noqa: F401  (fixtures)
from test_wsupervisor import approve, taken

from agent_system.observe import _whub, _winlive, _wintop, _wsuper, chat, top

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
