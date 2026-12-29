"""No authority gradient in a team: a pushback is answered with evidence, the lead may push back, the user settles a dispute."""

from __future__ import annotations

from pathlib import Path

from test_wpool import add, app, chief, config, got, hub, say  # noqa: F401
from test_wsupervisor import out

from agent_system.observe import _wintop, _wplaybook, _wpool, _wsuper, _wteam, chat

SKILLS = Path(__file__).resolve().parents[2] / "skill_hub"


def turn(hub: _wintop.App, said: str) -> chat.Conv:  # noqa: F811
    cos = add(hub)
    say(hub, cos, "the goal")
    cos.add(chat.Item("text", said))
    cos.turn_done("")
    return cos


def test_a_pushback_of_the_chief_of_staff_is_one(hub: _wintop.App) -> None:  # noqa: F811
    sup = add(hub)
    sup.team, sup.supervisor = False, True
    cos = turn(hub, "PUSHBACK_ALERT\nthe brief is wrong -> a.py:1 -> do b")
    (path,) = out(hub)
    (run,) = hub.m.pool.runs.values()
    assert (run.role, run.alert_id, cos.alert_id) == (_wteam.CHIEF, path.stem, path.stem)
    hub.pump()
    assert "do b" in got(hub, sup)[0]  # the Supervisor is told
    assert len(got(hub, cos)) == 1  # and it is not sent back to who said it
    hub.m.pool.save()
    assert [r.alert_id for r in _wpool.read(_wpool.where(hub.v.cwd))] == [path.stem]


def test_an_answer_of_the_chief_of_staff_is_no_job_of_the_pool(hub: _wintop.App) -> None:  # noqa: F811
    chief(hub)
    turn(hub, "all done")
    assert not hub.m.pool.runs


def test_one_rule_for_a_pushback() -> None:
    team = _wteam.brief(_wteam.defaults())
    assert _wplaybook.ON_PUSHBACK in team and _wplaybook.ON_PUSHBACK in _wplaybook.brief("investigation")
    assert _wsuper.ANSWER in _wsuper.PROMPT and _wsuper.ANSWER in _wplaybook.ON_PUSHBACK
    assert "stop and wait for the owner" not in team


def test_the_chief_of_staff_may_push_back() -> None:
    team = _wteam.brief(_wteam.defaults())
    assert _wplaybook.PROTOCOL in team and "Hold back only to push back" in team and "hand it out at once" not in team
    off = _wteam.defaults()
    off[_wteam.CHIEF]["active"] = False
    assert _wplaybook.PROTOCOL in _wteam.brief(off)


def test_work_goes_back_with_a_reason_and_can_be_turned_down() -> None:
    team = _wteam.brief(_wteam.defaults())
    assert "with the reason and the evidence" in team and "mended or turned down with a reason" in team


HARM = {"ops-guard", "release-hotfix", "git-flow", "flow-engine"}  # going on there may push, delete or change what runs


def test_no_skill_stops_a_job_on_a_detail_unless_going_on_can_harm() -> None:
    for name in HARM:
        assert "dừng, không đoán" in (SKILLS / f"{name}.md").read_text(encoding="utf-8"), name
    for path in SKILLS.glob("*.md"):
        if path.stem in HARM:
            continue
        text = path.read_text(encoding="utf-8")
        assert "dừng, không đoán" not in text and "Dừng ngay" not in text, path.name
        if "Brief sai" in text:
            assert "bỏ phần sai" in text and "Sai chi tiết: vẫn làm" in text, path.name
    assert "Sai chi tiết: vẫn làm" in (SKILLS / "pushback-protocol.md").read_text(encoding="utf-8")


def test_the_protocol_skips_only_the_wrong_part() -> None:
    assert "If only a detail is off, do the job and report it." in _wplaybook.PROTOCOL
    assert "(delete, push, release, deploy, database, settings), a wrong brief means stop and push back" in _wplaybook.PROTOCOL
    assert "never use --confirm or --force" in _wplaybook.PROTOCOL
    assert "brief sai thì dừng và pushback" in (SKILLS / "pushback-protocol.md").read_text(encoding="utf-8")
    assert "STOP" not in _wplaybook.PROTOCOL and "stop and say so" not in _wteam.ROLES["builder"].constraints
    assert _wpool._alert(f"x\n{_wsuper.ALERT}\ny") and f"put {_wsuper.ALERT} alone on its own line" in _wplaybook.PROTOCOL


def test_skills_leave_room_to_object_and_start_no_child() -> None:
    assert "bác một lỗi" in (SKILLS / "review-gate.md").read_text(encoding="utf-8")
    split = (SKILLS / "task-split.md").read_text(encoding="utf-8")
    assert "agent con" not in split and "giao agent" not in split
