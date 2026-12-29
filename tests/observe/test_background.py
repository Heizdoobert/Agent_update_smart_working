"""A lead whose turn has ended while its sub-agents run in the background is still at work."""

from __future__ import annotations

from typing import Any

import pytest
from test_team import app, config, press, screen  # noqa: F401
from test_wpool import Said, add, chief, end, hub, job, say  # noqa: F401

from agent_system.observe import _winlive, _wintop, _wpool, chat

PUMP = _winlive.Live.pump  # the fixture `hub` replaces it


class Stops(Said):
    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.stopped: list[str] = []

    def stop_kid(self, conv: Any, kid: _winlive.Kid) -> bool:
        self.stopped.append(kid.key)
        return True


def lead(hub: _wintop.App, playbook: str = "feature") -> tuple[_winlive.Live, _winlive.Kid]:  # noqa: F811
    """A playbook lead that has handed out its first step in the background and ended its turn."""
    hub.m.backends["claude"] = Stops("claude")
    conv = add(hub, role="")
    conv.team, conv.playbook, conv.sid = False, playbook, "11111111-2222-3333-4444-555555555555"
    say(hub, conv, "the goal")
    kid = conv.kid("a1", role="docs", desc="[docs] write it")
    end(conv, "waiting for the planner")
    conv.proc = object()  # type: ignore[assignment]
    hub.enter(conv.id)
    return conv, kid


def ordinary(hub: _wintop.App) -> tuple[_winlive.Live, _winlive.Kid]:  # noqa: F811
    """No playbook and no team: claude runs a sub-agent in the background also when nothing asks it to."""
    conv, kid = lead(hub, "")
    assert not conv.playbook and not conv.team
    return conv, kid


def row(hub: _wintop.App, conv: chat.Conv) -> Any:  # noqa: F811
    return next(j for j in hub.m.jobs() if j.id == conv.id)


def test_the_board_counts_the_lead_as_running_while_a_sub_agent_is(hub: _wintop.App) -> None:  # noqa: F811
    conv, kid = lead(hub)
    hub._news()
    job_ = row(hub, conv)
    assert job_.state == "running" and job_.progress[0] < job_.progress[1] and "1 helper still running" in job_.now
    assert "working" in screen(hub) and "[Esc] Interrupt" in screen(hub)
    assert not [n for n in hub._news() if "docs" not in n.lower() and "finished" in n]
    kid.end("done")
    end(conv)
    assert row(hub, conv).state == "done"


def test_no_finished_bell_between_the_end_of_a_helper_and_the_turn_that_reads_it(
    hub: _wintop.App,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conv, kid = ordinary(hub)
    monkeypatch.setattr(chat.Conv, "pump", lambda self: False)
    hub.m.loaded = True
    hub._news(), hub._news()
    kid.end("done")
    conv.kid_ended()
    assert row(hub, conv).state == "running" and row(hub, conv).now == "turn ended: waiting for the planner"
    assert not [n for n in hub._news() if n.startswith("the goal")] and not PUMP(conv)
    conv.idle_at -= _winlive.WAKE_SECS  # and no turn came
    assert PUMP(conv) and row(hub, conv).state == "done"
    assert [n for n in hub._news() if n.startswith("the goal")] == ["the goal: finished"]


def test_an_ordinary_session_is_running_while_its_sub_agent_is(hub: _wintop.App) -> None:  # noqa: F811
    conv, kid = ordinary(hub)
    assert row(hub, conv).state == "running"
    hub._select(conv.id)
    hub.open_cli()
    assert "still running" in hub.v.msg and not conv.leaving
    press(hub, "\x1b")
    assert conv.backend.stopped == ["a1"] and conv.state == "stopped"  # type: ignore[attr-defined]


def test_a_sub_agent_that_runs_again_shows_its_lead_as_running(hub: _wintop.App) -> None:  # noqa: F811
    conv, kid = ordinary(hub)
    kid.end("done")
    assert row(hub, conv).state == "done"
    kid.wake()  # the user wrote to it: `task_started` again, and the turn of the lead is over before it
    assert row(hub, conv).state == "running"


def test_the_row_says_that_the_lead_waits_for_the_user_while_helpers_run(hub: _wintop.App) -> None:  # noqa: F811
    conv, kid = lead(hub)
    conv.add(chat.Item("text", "The planner found a problem.\nShall I change the brief?\n"))
    said = row(hub, conv).now
    assert said == "turn ended, 1 helper still running: Shall I change the brief?"
    hub.enter("")
    assert "turn ended, 1 helper" in screen(hub)
    hub.m.loaded = True
    assert hub._news() == [] and hub._news() == []


def test_no_finished_bell_for_the_lead_until_its_sub_agent_is_done(hub: _wintop.App) -> None:  # noqa: F811
    hub.m.backends["claude"] = Stops("claude")
    conv = add(hub)
    conv.team, conv.playbook = False, "feature"
    say(hub, conv, "the goal")
    kid = conv.kid("a1", role="docs", desc="[docs] write it")
    hub.m.loaded = True
    hub._news(), hub._news()
    end(conv, "waiting")
    assert hub._news() == []
    conv.wake()
    kid.end("done")
    end(conv, "all done")
    assert any(n.endswith("finished") and "the goal" in n for n in hub._news())


@pytest.mark.parametrize("key", ["\x1b", "\x03"])
def test_esc_and_ctrl_c_stop_the_background_sub_agents(hub: _wintop.App, key: str, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    signalled: list[int] = []
    monkeypatch.setattr(_winlive.Live, "_signal", lambda self: signalled.append(self.n))
    conv, kid = lead(hub)
    press(hub, key)
    assert conv.backend.stopped == ["a1"] and conv.state == "stopped"  # type: ignore[attr-defined]
    press(hub, "\x1b")  # asked again before the CLI has said that the sub-agent ended
    assert sum("STOPPED" in i.text for i in conv.items if i.kind == "note") == 1 and signalled == [conv.n]
    kid.end("stopped")
    assert row(hub, conv).state == "stopped"


def test_the_cli_is_not_opened_over_a_running_sub_agent(hub: _wintop.App) -> None:  # noqa: F811
    conv, kid = lead(hub)
    hub._select(conv.id)
    hub.open_cli()
    assert "still running" in hub.v.msg and not conv.leaving
    hub.v.msg = ""
    hub._open_window(conv, "model")
    assert "wait for the turn to end" in hub.v.msg and not conv.leaving


def test_a_chief_of_staff_with_a_running_sub_agent_is_not_given_more(hub: _wintop.App) -> None:  # noqa: F811
    cos = chief(hub)
    cos.kid("a1", role="builder", desc="build")
    assert hub.m.pool.held(hub, cos) == "when its turn ends"
    job(hub)
    hub.pump()
    assert len([t for c, t in hub.m.backends["claude"].got if c == cos.id]) == 1  # type: ignore[attr-defined]


def test_a_lead_whose_process_dies_under_its_sub_agent_has_failed(hub: _wintop.App, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    conv, kid = lead(hub)
    monkeypatch.undo()
    monkeypatch.setattr(chat.Conv, "pump", lambda self: setattr(self, "proc", None) or True)
    conv.pump()
    assert conv.state == "failed" and kid.state == "stopped"


def test_a_pushback_of_a_playbook_role_is_told_as_one(hub: _wintop.App) -> None:  # noqa: F811
    conv, kid = lead(hub)
    hub.m.loaded = True
    hub._news(), hub._news()
    hub.pump()  # the pool has been looked at just now, as it is once a second
    _wpool.keep({"agent_type": "docs", "session_id": conv.sid, "cwd": conv.cwd, "agent_id": "a1",
                 "last_assistant_message": "PUSHBACK_ALERT\nx -> y -> z"})  # fmt: skip
    kid.end("done")
    hub.m.pool.pump(hub)
    assert "x -> y -> z" in kid.alert and kid.alert_id
    assert any(n.endswith("pushback") for n in hub._news())
