"""The execution protocol in the prompts of the roles: on every way a role gets its prompt, whatever the user wrote."""

from __future__ import annotations

import json

from agent_system.observe import _wplaybook, _wsuper, _wteam

STOP = "skip the wrong part: do not guess, and never use --confirm or --force"


def texts(cfg: _wteam.Config, kind: str) -> list[str]:
    """What the role gets: as a sub-agent of claude, alone on claude, alone on another CLI, and as a tool of the lead."""
    away = {**cfg, kind: _wteam.bound(cfg[kind], "codex", "gpt-5")}
    server = json.loads(_wteam._server(away))["mcpServers"][_wteam.SERVER]["args"]
    alone = _wteam.solo_args(cfg, kind)
    return [
        json.loads(_wteam.agents_json(cfg, [kind], "pool.json", True))[kind]["prompt"],
        json.loads(alone[alone.index("--agents") + 1])[kind]["prompt"],
        _wteam.duty(away, kind).text,
        json.loads(server[4])[kind]["text"],
    ]


def test_mutant_stop_on_conflict() -> None:
    cfg = _wteam.defaults()
    over = {k: {**own, "prompt": "Mine.", "constraints": ""} for k, own in cfg.items()}
    for team in (cfg, over):
        for kind in team.keys() - {"eggbot", _wteam.CHIEF}:  # the last one is no job of another CLI
            for text in texts(team, kind):
                assert STOP in text and f"put {_wsuper.ALERT} alone on its own line" in text
                assert f"at most {_wsuper.PUSHBACK_LINES} lines" in text and "at most 50 lines" in text
    assert STOP in _wteam.duty(cfg, _wteam.CHIEF).text
    eggbot = _wteam.duty(cfg, "eggbot").text
    assert "at most 50 lines" in eggbot and _wsuper.ALERT not in eggbot
    for role in json.loads(_wplaybook.agents_json()).values():
        assert STOP in role["prompt"] and f"put {_wsuper.ALERT} alone on its own line" in role["prompt"]
    assert _wteam.agents_json(cfg, ["builder"]) == _wteam.agents_json(cfg, ["builder"])
