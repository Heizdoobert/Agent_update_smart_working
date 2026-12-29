"""The execution protocol in the prompts of the roles: on every way a role gets its prompt, whatever the user wrote."""

from __future__ import annotations

import json

from agent_system.observe import _wsuper, _wteam

STOP = "STOP: do not continue or guess, and never use --confirm or --force"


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
        for kind in ("builder", "researcher"):
            for text in texts(team, kind):
                assert STOP in text and f"put {_wsuper.ALERT} alone on its own line" in text
                assert f"at most {_wsuper.PUSHBACK_LINES} lines" in text and "at most 50 lines" in text
        for kind in ("engineering-lead", "reviewer"):
            for text in texts(team, kind):
                assert "at most 50 lines" in text and STOP not in text and _wsuper.ALERT not in text
    assert "at most 50 lines" in _wteam.duty(cfg, "eggbot").text
    assert _wteam.agents_json(cfg, ["builder"]) == _wteam.agents_json(cfg, ["builder"])
