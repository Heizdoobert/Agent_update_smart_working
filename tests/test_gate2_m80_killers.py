"""Gate 2 80%-group mutation killers: cli/main.py, doctor.py, flow.py (in-process only).

Rules: no real FLOW_SKILL service, no fastembed (embeddings branches that need
fastembed are NOT faked here; see report), subprocess only against local stub
scripts under tmp_path. All state under tmp_path via AGENT_SYSTEM_DB_DIR.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_system import doctor, flow
from agent_system.cli.main import main
from agent_system.memory import embedder
from agent_system.reasoning import priors as priors_mod
from agent_system.sdk import installer
from agent_system.storage.sqlite_store import SQLiteStore


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    db = tmp_path / "db"
    db.mkdir()
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(db))
    monkeypatch.setenv("AGENT_SYSTEM_NO_EMBED", "1")
    monkeypatch.delenv("AGENT_SYSTEM_LLM_PATCH", raising=False)
    monkeypatch.delenv("FLOW_TASK_BIN", raising=False)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _by_name(rep):
    return {c["name"]: c for c in rep["checks"]}


def _fake_flow_bin(path: Path) -> Path:
    path.write_text(f"#!{sys.executable}\nimport sys\nprint('out:' + ' '.join(sys.argv[1:]))\nprint('err', file=sys.stderr)\n")
    path.chmod(0o755)
    return path


# ---------------------------------------------------------------- flow.py


def test_flow_find_prefers_env_override(isolated, monkeypatch):
    fake = _fake_flow_bin(isolated / "flow-task")
    monkeypatch.setenv("FLOW_TASK_BIN", str(fake))
    assert flow.find() == str(fake)


def test_flow_find_env_pointing_at_directory_is_ignored(isolated, monkeypatch):
    monkeypatch.setenv("FLOW_TASK_BIN", str(isolated))  # a dir, not a file
    monkeypatch.setattr(flow.shutil, "which", lambda name: None)
    monkeypatch.setattr(flow.sys, "executable", str(isolated / "bin" / "python"))
    assert flow.find() is None


def test_flow_find_falls_back_to_path_lookup(isolated, monkeypatch):
    fake = _fake_flow_bin(isolated / "on-path-flow-task")
    monkeypatch.setattr(flow.shutil, "which", lambda name: str(fake) if name == "flow-task" else None)
    monkeypatch.setattr(flow.sys, "executable", str(isolated / "bin" / "python"))
    assert flow.find() == str(fake)


def test_flow_find_none_when_absent_everywhere(isolated, monkeypatch):
    monkeypatch.setattr(flow.shutil, "which", lambda name: None)
    monkeypatch.setattr(flow.sys, "executable", str(isolated / "bin" / "python"))
    assert flow.find() is None


def test_flow_run_unavailable_returns_exact_error(isolated, monkeypatch):
    monkeypatch.setattr(flow.shutil, "which", lambda name: None)
    monkeypatch.setattr(flow.sys, "executable", str(isolated / "bin" / "python"))
    assert flow.run("status", "T1") == "error: flow-task not installed (install FLOW_SKILL, or set FLOW_TASK_BIN)"


@pytest.mark.skipif(os.name == "nt", reason="fake flow-task is a POSIX shell-style script; WinError 193 on Windows")
def test_flow_run_executes_binary_and_merges_streams(isolated, monkeypatch):
    fake = _fake_flow_bin(isolated / "flow-task")
    monkeypatch.setenv("FLOW_TASK_BIN", str(fake))
    assert flow.run("status", "T1") == "out:status T1\nerr"


def test_flow_run_passes_timeout_and_capture_options(isolated, monkeypatch):
    calls = {}

    def stub(argv, **kwargs):
        calls["argv"] = argv
        calls.update(kwargs)
        return SimpleNamespace(stdout="  ok \n", stderr="")

    monkeypatch.setenv("FLOW_TASK_BIN", str(_fake_flow_bin(isolated / "flow-task")))
    monkeypatch.setattr(flow.subprocess, "run", stub)
    assert flow.run("plan", "goal", timeout=400) == "ok"
    assert calls["argv"][1:] == ["plan", "goal"]
    assert calls["timeout"] == 400
    assert calls["capture_output"] is True and calls["text"] is True


def test_flow_run_default_timeout_is_60(isolated, monkeypatch):
    calls = {}

    def stub(argv, **kwargs):
        calls.update(kwargs)
        return SimpleNamespace(stdout="", stderr="")

    monkeypatch.setenv("FLOW_TASK_BIN", str(_fake_flow_bin(isolated / "flow-task")))
    monkeypatch.setattr(flow.subprocess, "run", stub)
    assert flow.run("status") == ""
    assert calls["timeout"] == 60


# ---------------------------------------------------------------- doctor.py


def test_registered_detects_agent_system_server(isolated):
    cfg = isolated / "mcp.json"
    cfg.write_text(json.dumps({"mcpServers": {"agent-system": {}}}))
    assert doctor._registered(cfg) is True
    cfg.write_text(json.dumps({"mcpServers": {"other": {}}}))
    assert doctor._registered(cfg) is False


def test_registered_false_on_bad_or_missing_file(isolated):
    bad = isolated / "bad.json"
    bad.write_text("{not json")
    assert doctor._registered(bad) is False
    assert doctor._registered(isolated / "absent.json") is False


def test_run_reports_version_python_and_flow_absent(isolated, monkeypatch):
    monkeypatch.setattr(flow, "find", lambda: None)
    rep = doctor.run()
    checks = _by_name(rep)
    assert checks["python"]["ok"] is True
    assert checks["python"]["detail"].endswith("(requires >=3.14)")
    assert checks["version"]["ok"] is True and checks["version"]["detail"]
    assert checks["flow-task"] == {
        "name": "flow-task",
        "ok": False,
        "detail": "not found: agent -> task engine bridge disabled",
        "required": False,
    }
    assert rep["ok"] is True  # optional checks never fail the gate


def test_run_flow_found_reports_path(isolated, monkeypatch):
    monkeypatch.setattr(flow, "find", lambda: "/opt/flow-task")
    chk = _by_name(doctor.run())["flow-task"]
    assert chk["ok"] is True and chk["detail"] == "/opt/flow-task"


def test_run_embeddings_disabled_by_env_is_optional_warning(isolated):
    chk = _by_name(doctor.run())["embeddings"]
    assert chk["ok"] is False
    assert chk["required"] is False
    assert chk["detail"] == "BM25 only (pip install 'agent-system[embed]')"


def test_run_llm_patcher_toggle(isolated, monkeypatch):
    assert _by_name(doctor.run())["llm-patcher"]["detail"].startswith("off (")
    monkeypatch.setenv("AGENT_SYSTEM_LLM_PATCH", "1")
    chk = _by_name(doctor.run())["llm-patcher"]
    assert chk["ok"] is True and chk["detail"] == "on" and chk["required"] is False


def test_run_mcp_clients_lists_registered_clients(isolated, monkeypatch):
    registered = isolated / "cursor.json"
    registered.write_text(json.dumps({"mcpServers": {"agent-system": {}}}))
    missing = isolated / "none.json"
    monkeypatch.setattr(installer, "get_claude_desktop_config_path", lambda: None)
    monkeypatch.setattr(installer, "get_cursor_config_path", lambda: registered)
    monkeypatch.setattr(installer, "get_antigravity_config_path", lambda: missing)
    monkeypatch.setattr(installer, "get_windsurf_config_path", lambda: missing)
    chk = _by_name(doctor.run())["mcp-clients"]
    assert chk["ok"] is True and chk["detail"] == "cursor" and chk["required"] is False


def test_run_mcp_clients_none_registered(isolated, monkeypatch):
    absent = isolated / "none.json"
    monkeypatch.setattr(installer, "get_claude_desktop_config_path", lambda: absent)
    monkeypatch.setattr(installer, "get_cursor_config_path", lambda: absent)
    monkeypatch.setattr(installer, "get_antigravity_config_path", lambda: absent)
    monkeypatch.setattr(installer, "get_windsurf_config_path", lambda: absent)
    chk = _by_name(doctor.run())["mcp-clients"]
    assert chk["ok"] is False
    assert chk["detail"] == "none registered (agent-system install)"


def test_run_memory_db_connection_failure_is_reported(isolated, monkeypatch):
    def boom(*a, **k):
        raise sqlite3.OperationalError("disk on fire")

    monkeypatch.setattr(doctor.sqlite3, "connect", boom)
    rep = doctor.run()
    chk = _by_name(rep)
    assert chk["memory-db"]["ok"] is False
    # EpisodicMemory(store) opens a connection before the inner probe, so the outer handler reports it.
    assert chk["memory-db"]["detail"] == "disk on fire"
    assert chk["schema-v2"]["detail"].startswith("could not initialize/inspect schema: disk on fire")
    assert rep["ok"] is False


def test_run_store_init_exception_fails_both_db_checks(isolated, monkeypatch):
    def broken_store(*a, **k):
        raise RuntimeError("store init exploded")

    monkeypatch.setattr(doctor, "SQLiteStore", broken_store)
    rep = doctor.run()
    chk = _by_name(rep)
    assert chk["memory-db"] == {
        "name": "memory-db",
        "ok": False,
        "detail": "store init exploded",
        "required": True,
    }
    assert chk["schema-v2"]["ok"] is False
    assert chk["schema-v2"]["detail"].startswith("could not initialize/inspect schema: store init exploded")
    assert chk["priors-smoke"]["ok"] is False
    assert chk["priors-smoke"]["detail"] == "priors path raised: store init exploded"
    assert rep["ok"] is False


def test_run_healthy_store_reports_counts(isolated):
    SQLiteStore()  # materialize schema in AGENT_SYSTEM_DB_DIR
    chk = _by_name(doctor.run())["memory-db"]
    assert chk["ok"] is True
    assert "semantic_memories=0" in chk["detail"]
    assert "recovery_recipes=0" in chk["detail"]
    assert "sessions=0" in chk["detail"]


def test_priors_detail_neutral_on_empty_estimate(isolated, monkeypatch):
    monkeypatch.setattr(
        priors_mod.MemoryPriorEstimator,
        "estimate",
        lambda self, actions, goal_context="": priors_mod.PriorEstimationResult(),
    )
    detail = doctor._priors_smoke_detail(SQLiteStore())
    assert detail == "MemoryPriorEstimator.estimate() ran clean (neutral prior on empty store)"


def test_priors_detail_non_neutral_when_bonus_present(isolated, monkeypatch):
    monkeypatch.setattr(
        priors_mod.MemoryPriorEstimator,
        "estimate",
        lambda self, actions, goal_context="": priors_mod.PriorEstimationResult(action_bonuses={"doctor_smoke": 0.5}),
    )
    detail = doctor._priors_smoke_detail(SQLiteStore())
    assert detail == "MemoryPriorEstimator.estimate() ran clean (non-neutral prior observed)"


def test_priors_detail_propagates_exceptions(isolated, monkeypatch):
    def raise_it(self, actions, goal_context=""):
        raise ValueError("bad prior")

    monkeypatch.setattr(priors_mod.MemoryPriorEstimator, "estimate", raise_it)
    with pytest.raises(ValueError, match="bad prior"):
        doctor._priors_smoke_detail(SQLiteStore())


def test_render_exact_layout():
    report = {"ok": True, "checks": [{"name": "python", "ok": True, "detail": "3.14", "required": True}]}
    out = doctor.render(report)
    assert out == f"OK   {'python':<12} 3.14\n"
    report["checks"][0]["ok"] = False
    assert doctor.render(report) == f"FAIL  {'python':<12} 3.14\n"
    report["checks"][0]["required"] = False
    assert doctor.render(report) == f"warn  {'python':<12} 3.14\n"


# ---------------------------------------------------------------- cli/main.py


def test_cli_doctor_text_and_json_exit_codes(isolated, monkeypatch, capsys):
    monkeypatch.setattr(flow, "find", lambda: None)
    assert main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("OK   python")
    assert main(["doctor", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert {c["name"] for c in payload["checks"]} >= {"python", "memory-db", "flow-task"}


def test_cli_doctor_exits_one_when_required_check_fails(isolated, monkeypatch, capsys):
    monkeypatch.setattr(doctor, "SQLiteStore", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("nope")))
    assert main(["doctor"]) == 1
    assert "FAIL  memory-db" in capsys.readouterr().out


# ---------------------------------------------------------------- core/contracts.py (90% group)


def _report(status, score):
    from agent_system.core.contracts import CriticReport, CriticStatus, CriticVerdict

    return CriticReport(verdict=CriticVerdict(status=CriticStatus(status), score=score, summary="s"))


def test_contracts_is_passed_requires_pass_and_score_at_least_80():
    assert _report("PASS", 80.0).is_passed is True  # boundary is inclusive
    assert _report("PASS", 100.0).is_passed is True
    assert _report("PASS", 79.999).is_passed is False  # just under the bar
    assert _report("REJECT", 100.0).is_passed is False
    assert _report("WARNING", 100.0).is_passed is False


# ---------------------------------------------------------------- memory/embedder.py (90% group)

def _fastembed_present() -> bool:
    import importlib.util

    return importlib.util.find_spec("fastembed") is not None


@pytest.fixture
def embedder_state(monkeypatch):
    monkeypatch.setattr(embedder, "_model", None)
    monkeypatch.setattr(embedder, "_unavailable", False)
    return embedder


def test_pack_unpack_roundtrip_is_little_endian_float32():
    vec = [1.0, -0.5, 0.25]
    blob = embedder.pack(vec)
    assert blob == b"\x00\x00\x80\x3f\x00\x00\x00\xbf\x00\x00\x80\x3e"  # '<3f' layout
    assert len(blob) == 12
    assert embedder.unpack(blob) == vec
    assert embedder.unpack(b"") == []


def test_cosine_identity_orthogonal_opposite_and_scale_invariant():
    assert embedder.cosine([1.0, 2.0], [1.0, 2.0]) == pytest.approx(1.0)
    assert embedder.cosine([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)
    assert embedder.cosine([1.0, 0.0], [-1.0, 0.0]) == pytest.approx(-1.0)
    # unnormalized input must still yield a true cosine, not a raw dot product
    assert embedder.cosine([3.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert embedder.cosine([3.0, 4.0], [4.0, 3.0]) == pytest.approx(24.0 / 25.0)


def test_cosine_zero_vector_returns_zero():
    assert embedder.cosine([0.0, 0.0], [1.0, 2.0]) == 0.0
    assert embedder.cosine([1.0, 2.0], [0.0, 0.0]) == 0.0


def test_cosine_pure_python_fallback_matches_numpy_path(monkeypatch):
    pairs = [([3.0, 4.0], [4.0, 3.0]), ([1.0, 0.0], [-1.0, 0.0]), ([0.0, 0.0], [1.0, 1.0])]
    numpy_vals = [embedder.cosine(a, b) for a, b in pairs]
    monkeypatch.setattr(embedder, "_np", None)
    fallback_vals = [embedder.cosine(a, b) for a, b in pairs]
    assert fallback_vals == pytest.approx(numpy_vals)
    assert fallback_vals[2] == 0.0


def test_embed_disabled_by_env_returns_none(monkeypatch, embedder_state):
    monkeypatch.setenv("AGENT_SYSTEM_NO_EMBED", "1")
    assert embedder.embed(["hello"]) is None
    assert embedder._unavailable is False  # env short-circuit does not poison the memo


@pytest.mark.skipif(_fastembed_present(), reason="only meaningful where fastembed is absent")
def test_embed_without_fastembed_marks_unavailable(monkeypatch, embedder_state):
    monkeypatch.delenv("AGENT_SYSTEM_NO_EMBED", raising=False)
    assert embedder.embed(["hello"]) is None
    assert embedder._unavailable is True
    assert embedder._model is None
    # memoized: a second call must not retry the import
    assert embedder.embed(["again"], query=True) is None


# ---------------------------------------------------------------- cli/main.py: parser, input, commands (in-process)

import io  # noqa: E402

from agent_system import __version__  # noqa: E402
from agent_system.cli import main as cli_main  # noqa: E402
from agent_system.sdk import installer as installer_mod  # noqa: E402


def _run(argv, capsys):
    rc = main(argv)
    out, err = capsys.readouterr()
    return rc, out, err


def test_parser_defaults_and_choices_match_documented_surface():
    parser = cli_main.build_parser()
    ns = parser.parse_args(["plan", "--goal-key", "done"])
    assert (ns.method, ns.simulations, ns.max_depth, ns.no_memory_priors, ns.actions, ns.goal_value, ns.initial) == (
        "astar",
        50,
        15,
        False,
        None,
        None,
        None,
    )
    assert parser.parse_args(["install"]).target == "all"
    assert parser.parse_args(["install", "--target", "cursor", "--dry-run"]).dry_run is True
    critic = parser.parse_args(["critic"])
    assert (critic.file, critic.language, critic.strict) == ("-", "auto", False)
    reflect = parser.parse_args(["reflect"])
    assert (reflect.max_iterations, reflect.output_code, reflect.task_id, reflect.issue_key) == (3, False, None, None)
    assert parser.parse_args(["memory", "search", "--query", "q"]).top_k == 3
    assert parser.parse_args(["memory", "search", "--query", "q"]).expand_parents is False
    inject = parser.parse_args(["skill", "inject", "--names", "a"])
    assert inject.max_bytes == 3072 and inject.root_dir is None
    assert parser.parse_args(["scan"]).root == "."
    assert parser.parse_args(["mcp"]).root == "."
    assert parser.parse_args(["metrics"]).context_pct is None
    assert parser.parse_args(["init"]).auto is False
    with pytest.raises(SystemExit):
        parser.parse_args(["plan", "--goal-key", "x", "--method", "bogus"])


def test_version_flag_prints_package_version(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == f"agent-system {__version__}"


def test_no_args_prints_help_when_not_interactive(isolated, capsys):
    assert main([]) == 0
    assert "usage: agent-system" in capsys.readouterr().out


def test_read_input_missing_file_exits_one(isolated, capsys):
    with pytest.raises(SystemExit) as exc:
        main(["critic", "--file", "nope.py"])
    assert exc.value.code == 1
    assert capsys.readouterr().err == "Error: File 'nope.py' not found.\n"


def test_read_input_stdin_dash_is_consumed(isolated, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("def f() -> int:\n    return 1\n"))
    rc, out, _ = _run(["critic"], capsys)
    assert rc == 0
    assert json.loads(out)["status"] == "PASS"


def test_read_input_inline_json_is_passed_through(isolated, capsys):
    rc, out, _ = _run(["critic", "--file", '{"a": 1}', "--language", "json"], capsys)
    payload = json.loads(out)
    assert set(payload) == {"status", "score", "summary", "diagnostics", "suggestions"}
    assert rc == (0 if payload["status"] == "PASS" else 1)


def test_plan_requires_initial_state(isolated, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))  # empty --initial falls back to stdin
    rc, _, err = _run(["plan", "--goal-key", "done", "--initial", "", "--actions", "[]"], capsys)
    assert rc == 1
    assert err == "Error: Missing initial state JSON (--initial or stdin).\n"


def test_plan_no_actions_and_no_plugin_errors(isolated, capsys):
    rc, _, err = _run(["plan", "--initial", '{"done": false}', "--goal-key", "done", "--goal-value", "true"], capsys)
    assert rc == 1
    assert err.endswith("Error: No action definitions found via --actions or project plugin.\n")


_FINISH = '[{"name": "finish", "cost": 2.0, "preconditions": {}, "effects": {"done": true}}]'


def test_plan_astar_finds_single_step_plan(isolated, capsys):
    rc, out, _ = _run(
        ["plan", "--initial", '{"done": false}', "--actions", _FINISH, "--goal-key", "done", "--goal-value", "true", "--no-memory-priors"],
        capsys,
    )
    assert rc == 0
    plan = json.loads(out)
    assert [s["action"] for s in plan["steps"]] == ["finish"]
    assert plan["steps"][0]["step"] and plan["score"] is not None
    assert "memory_warnings" not in plan


def test_plan_mcts_path_and_default_memory_priors(isolated, capsys):
    rc, out, _ = _run(
        [
            "plan",
            "--initial",
            '{"done": false}',
            "--actions",
            _FINISH,
            "--goal-key",
            "done",
            "--method",
            "mcts",
            "--simulations",
            "20",
            "--max-depth",
            "3",
        ],
        capsys,
    )
    assert rc == 0
    assert [s["action"] for s in json.loads(out)["steps"]] == ["finish"]


def test_plan_unreachable_goal_reports_failure(isolated, capsys):
    rc, out, err = _run(
        ["plan", "--initial", '{"done": false}', "--actions", _FINISH, "--goal-key", "missing", "--goal-value", "true", "--no-memory-priors"],
        capsys,
    )
    assert rc == 1
    assert out == ""
    assert err == "Planning failed: No valid path found to goal.\n"


def test_plan_non_json_goal_value_is_treated_as_string(isolated, capsys):
    actions = '[{"name": "tag", "cost": 1.0, "preconditions": {}, "effects": {"label": "ready"}}]'
    rc, out, _ = _run(
        ["plan", "--initial", '{"label": "idle"}', "--actions", actions, "--goal-key", "label", "--goal-value", "ready", "--no-memory-priors"],
        capsys,
    )
    assert rc == 0 and [s["action"] for s in json.loads(out)["steps"]] == ["tag"]


def test_critic_empty_artifact_errors(isolated, capsys):
    empty = isolated / "empty.py"
    empty.write_text("", encoding="utf-8")
    rc, _, err = _run(["critic", "--file", str(empty)], capsys)
    assert rc == 1
    assert err == "Error: No artifact content provided to evaluate.\n"


def test_critic_strict_flag_adds_annotation_diagnostics(isolated, capsys):
    src = isolated / "mod.py"
    src.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    rc_lax, out_lax, _ = _run(["critic", "--file", str(src)], capsys)
    rc_strict, out_strict, _ = _run(["critic", "--file", str(src), "--strict"], capsys)
    lax, strict = json.loads(out_lax), json.loads(out_strict)
    assert rc_lax == 0 and lax["diagnostics"] == []
    codes = [d["code"] for d in strict["diagnostics"]]
    assert "MISSING_RETURN_TYPE" in codes
    assert strict["diagnostics"][0]["severity"] == "WARNING" and strict["diagnostics"][0]["line"] == 1
    assert strict["diagnostics"][0]["fix"].startswith("Add return type annotation")
    assert set(strict) == {"status", "score", "summary", "diagnostics", "suggestions"}
    assert rc_strict == (0 if strict["status"] == "PASS" else 1)


def test_critic_language_detection_by_extension(isolated, capsys):
    md = isolated / "notes.md"
    md.write_text("# Title\n\nbody\n", encoding="utf-8")
    rc, out, _ = _run(["critic", "--file", str(md)], capsys)
    assert rc in (0, 1) and "status" in json.loads(out)
    manifest = isolated / "agent_plugin.json"
    manifest.write_text('{"name": "x"}', encoding="utf-8")
    rc2, out2, _ = _run(["critic", "--file", str(manifest)], capsys)
    assert rc2 in (0, 1) and "status" in json.loads(out2)


def test_critic_explicit_language_overrides_extension(isolated, capsys):
    txt = isolated / "data.txt"
    txt.write_text("def f() -> int:\n    return 1\n", encoding="utf-8")
    rc, out, _ = _run(["critic", "--file", str(txt), "--language", "python"], capsys)
    assert rc == 0 and json.loads(out)["status"] == "PASS"


def test_reflect_empty_input_errors(isolated, capsys):
    empty = isolated / "empty.py"
    empty.write_text("", encoding="utf-8")
    rc, _, err = _run(["reflect", "--file", str(empty)], capsys)
    assert rc == 1
    assert err == "Error: No artifact provided to reflect and patch.\n"


def test_reflect_output_code_prints_artifact(isolated, capsys):
    src = isolated / "ok.py"
    src.write_text("def f() -> int:\n    return 1\n", encoding="utf-8")
    rc, out, _ = _run(["reflect", "--file", str(src), "--output-code"], capsys)
    assert rc == 0
    assert out == "def f() -> int:\n    return 1\n\n"


def test_reflect_json_report_for_unfixable_code(isolated, capsys):
    src = isolated / "broken.py"
    src.write_text("def f(:\n", encoding="utf-8")
    rc, out, _ = _run(["reflect", "--file", str(src), "--max-iterations", "1"], capsys)
    report = json.loads(out)
    assert set(report) == {"success", "iterations", "patched", "message", "final_artifact", "llm_patched", "requires_review"}
    assert report["success"] is False and report["iterations"] == 1
    assert rc == 1


def test_memory_index_search_and_recipe_roundtrip(isolated, capsys):
    rc, out, _ = _run(["memory", "index", "--id", "doc-1", "--content", "zebra stripes are bold", "--category", "animals"], capsys)
    assert rc == 0 and out == "Indexed document 'doc-1' into category 'animals'.\n"
    rc, out, _ = _run(["memory", "search", "--query", "zebra", "--category", "animals", "--top-k", "1"], capsys)
    hits = json.loads(out)
    assert rc == 0 and len(hits) == 1
    assert hits[0]["id"] == "doc-1" and hits[0]["category"] == "animals" and "zebra" in hits[0]["content"]
    assert isinstance(hits[0]["score"], float)

    rc, out, _ = _run(["memory", "recipe-record", "--key", "E-42", "--recipe", "restart the worker"], capsys)
    assert rc == 0 and out == "Recorded recovery recipe for 'E-42'.\n"
    rc, out, _ = _run(["memory", "recipe-get", "--key", "E-42"], capsys)
    assert rc == 0 and "restart the worker" in out
    rc, out, err = _run(["memory", "recipe-get", "--key", "nope"], capsys)
    assert rc == 1 and out == "" and err == "No recipe found for 'nope'.\n"


def test_session_set_get_list_delete(isolated, capsys):
    rc, out, _ = _run(["session", "set", "--id", "s1", "--key", "active_goal", "--value", "ship"], capsys)
    assert rc == 0 and out == "Updated session 's1': active_goal = ship\n"
    rc, out, _ = _run(["session", "get", "--id", "s1"], capsys)
    assert rc == 0 and json.loads(out)["active_goal"] == "ship"
    rc, out, _ = _run(["session", "list"], capsys)
    assert rc == 0 and "s1" in json.loads(out) or "s1" in str(json.loads(out))
    rc, out, err = _run(["session", "get", "--id", "ghost"], capsys)
    assert rc == 1 and err == "Session 'ghost' not found.\n"
    rc, out, _ = _run(["session", "delete", "--id", "s1"], capsys)
    assert rc == 0 and out == "Deleted session 's1': True\n"
    rc, out, _ = _run(["session", "delete", "--id", "s1"], capsys)
    assert out == "Deleted session 's1': False\n"


def test_skill_list_get_inject_and_unknown(isolated, capsys):
    root = isolated / "skills"
    (root / "alpha").mkdir(parents=True)
    (root / "alpha" / "SKILL.md").write_text("---\nname: alpha\ndescription: first skill\n---\nAlpha body text.\n", encoding="utf-8")
    base = ["--root-dir", str(root)]

    rc, out, _ = _run(["skill", "list", *base], capsys)
    assert rc == 0 and json.loads(out) == ["alpha"]

    rc, out, _ = _run(["skill", "get", "--name", "alpha", *base], capsys)
    info = json.loads(out)
    assert rc == 0 and info["name"] == "alpha" and info["description"] == "first skill"
    assert "Alpha body text." in info["instructions"] and len(info["sha256"]) == 64

    rc, out, err = _run(["skill", "get", "--name", "ghost", *base], capsys)
    assert rc == 1 and err == "Skill 'ghost' not found.\n"

    rc, out, _ = _run(["skill", "inject", "--names", "alpha, ,", "--max-bytes", "3072", *base], capsys)
    assert rc == 0 and "Alpha body text." in out


def _mini_project(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text('[project]\nname = "mini"\nversion = "0.0.1"\n', encoding="utf-8")
    (root / "README.md").write_text("# Mini\n\nA tiny project for scanning.\n", encoding="utf-8")
    (root / "app.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
    return root


def test_scan_text_summary_and_json(isolated, capsys):
    proj = _mini_project(isolated / "mini")
    rc, out, _ = _run(["scan", "--root", str(proj)], capsys)
    assert rc == 0
    lines = out.splitlines()
    assert lines[0] == "=== Project Scan Summary ==="
    assert lines[1].startswith("Root Path:") and str(proj.resolve()) in lines[1]
    assert any(line.startswith("Primary Language: ") for line in lines)
    assert any(line.startswith("Tech Stack:") for line in lines)
    assert any(line.startswith("Docs Found:") for line in lines)
    assert any(line.startswith("Rules Extracted:") for line in lines)

    rc, out, _ = _run(["scan", "--root", str(proj), "--json"], capsys)
    manifest = json.loads(out)
    assert rc == 0 and manifest["root_path"] == str(proj.resolve())


def test_init_auto_memory_only_json_and_text(isolated, capsys):
    proj = _mini_project(isolated / "brown")
    rc, out, _ = _run(["init", "--root", str(proj), "--auto", "--memory-only", "--json"], capsys)
    payload = json.loads(out)
    assert rc == 0 and payload["status"] == "SUCCESS"
    assert payload["memory_only"] is True and payload["rules_path"] is None
    assert payload["chunks_indexed"] >= 0 and "manifest" in payload
    assert not (proj / "AGENTS.md").exists() and not (proj / "agent_plugin.json").exists()

    text_proj = _mini_project(isolated / "brown2")
    rc, out, _ = _run(["init", "--root", str(text_proj), "--auto", "--memory-only"], capsys)
    assert rc == 0
    lines = out.splitlines()
    assert lines[0] == f"Successfully initialized project in '{text_proj}':"
    assert lines[1].startswith("- Tier 2 Memory: ") and lines[1].endswith(" doc sections indexed")
    assert "- Memory-only mode (no AGENTS.md / agent_plugin.json written)" in lines


def test_install_print_instruction_and_summary(isolated, monkeypatch, capsys):
    rc, out, _ = _run(["install", "--print-instruction"], capsys)
    assert rc == 0 and out == installer_mod.UNIVERSAL_SYSTEM_INSTRUCTION

    seen = {}

    def fake_install(target="all", dry_run=False, override_instruction=None):
        seen.update(target=target, dry_run=dry_run)
        return {
            "mcp_installed": [{"client": "cursor", "path": "/x/mcp.json", "status": "added"}],
            "rules_installed": [{"path": "/x/rules.md", "bytes": 12, "status": "written"}],
        }

    monkeypatch.setattr(installer_mod, "install_agent_environment", fake_install)
    rc, out, _ = _run(["install", "--target", "cursor", "--dry-run"], capsys)
    assert rc == 0 and seen == {"target": "cursor", "dry_run": True}
    assert out.startswith("[DRY-RUN] Agent Environment Installation Summary:\n")
    assert "  - cursor: /x/mcp.json (added)\n" in out
    assert "  - /x/rules.md [12 bytes] (written)\n" in out
    assert out.endswith("Restart your AI client (Claude Desktop / Cursor) to activate.\n")

    rc, out, _ = _run(["install", "--json"], capsys)
    assert json.loads(out)["mcp_installed"][0]["client"] == "cursor"
    assert seen["dry_run"] is False and seen["target"] == "all"


def test_mcp_command_builds_server_and_runs_stdio(isolated, monkeypatch, capsys):
    built = {}

    class FakeServer:
        def __init__(self, root_path):
            built["root"] = root_path

        def run_stdio(self):
            built["ran"] = True

    monkeypatch.setattr("agent_system.cli.commands.project.MCPServer", FakeServer)
    assert main(["mcp"]) == 0
    assert built == {"root": ".", "ran": True}
    assert main(["mcp", "--root", "/tmp/x"]) == 0
    assert built["root"] == "/tmp/x"


def test_metrics_dashboard_text_json_and_context_override(isolated, monkeypatch, capsys):
    (isolated / "claude-progress.txt").write_text("session notes: context at 55% now\n", encoding="utf-8")
    (isolated / "features.json").write_text(
        json.dumps({"features": [{"status": "done"}, {"status": "todo"}, {"status": "done"}]}), encoding="utf-8"
    )
    rc, out, _ = _run(["metrics"], capsys)
    assert rc == 0
    assert out.startswith("=== Agent System — KPI Dashboard ===\n")
    assert "=== Runtime Telemetry (MCP in-process) ===" in out
    assert "=== flow retry ceiling ===" in out
    assert "  parallel  FLOW loop: max 2 failed rounds -> Human Gate\n" in out
    assert "  single-agent loop  : max 3 failed rounds (reflect ceiling)\n" in out
    assert "handoff after 2 parallel fails? True" in out
    assert "flow_retry_ceiling" in out

    rc, out, _ = _run(["metrics", "--json"], capsys)
    names = [m["name"] for m in json.loads(out)]
    assert "flow_retry_ceiling" in names
    assert rc == 0

    rc, out, _ = _run(["metrics", "--json", "--context-pct", "250"], capsys)
    ctx = [m for m in json.loads(out) if m["name"] == "context_usage_pct"][0]
    assert ctx["value"] == 99.0  # clamped to 99 by the override path

    # The process-wide telemetry collector is shared across the test session, so stub it.
    class _EmptyTelemetry:
        def snapshot(self):
            return {"by_tool": {}}

    class _OneTool:
        def snapshot(self):
            return {"by_tool": {"agent_plan": {"calls": 3, "avg_bytes": 120, "utilization_avg": 0.5}}}

    monkeypatch.setattr("agent_system.cli.commands.system.get_default_telemetry", lambda: _EmptyTelemetry())
    rc, out, _ = _run(["metrics", "--by-tool"], capsys)
    assert out.startswith("=== Per-Tool Telemetry (v0.5) ===\n")
    assert "(no MCP dispatches recorded in this process)" in out

    rc, out, _ = _run(["metrics", "--by-tool", "--json"], capsys)
    assert json.loads(out) == {}

    monkeypatch.setattr("agent_system.cli.commands.system.get_default_telemetry", lambda: _OneTool())
    rc, out, _ = _run(["metrics", "--by-tool"], capsys)
    assert "  agent_plan                   calls=3  avg_bytes=120  utilization_avg=0.5\n" in out
    rc, out, _ = _run(["metrics", "--by-tool", "--json"], capsys)
    assert json.loads(out)["agent_plan"]["calls"] == 3


def test_metrics_without_handoff_data_reports_no_data(isolated, capsys):
    rc, out, _ = _run(["metrics", "--json"], capsys)
    rows = json.loads(out)
    assert rc == 0 and any(m.get("level") == "no_data" for m in rows)


# ---------------------------------------------------------------- round 2 (2026-12-13): survivor killers

import subprocess  # noqa: E402
import types  # noqa: E402

import agent_system  # noqa: E402


@pytest.mark.skipif(os.name == "nt", reason="POSIX bin/ layout; Windows looks in Scripts/")
def test_flow_find_sibling_of_interpreter_on_posix(isolated, monkeypatch):
    bindir = isolated / "venv" / "bin"
    bindir.mkdir(parents=True)
    sibling = _fake_flow_bin(bindir / "flow-task")
    monkeypatch.delenv("FLOW_TASK_BIN", raising=False)
    monkeypatch.setattr(flow.shutil, "which", lambda name: None)
    monkeypatch.setattr(flow.sys, "executable", str(bindir / "python"))
    assert flow.find() == str(sibling)


def test_flow_find_uses_exe_suffix_on_windows(isolated, monkeypatch):
    scripts = isolated / "venv" / "Scripts"
    scripts.mkdir(parents=True)
    sibling = scripts / "flow-task.exe"
    sibling.write_text("stub")
    monkeypatch.delenv("FLOW_TASK_BIN", raising=False)
    monkeypatch.setattr(flow.shutil, "which", lambda name: None)
    monkeypatch.setattr(flow.sys, "platform", "win32")
    monkeypatch.setattr(flow.sys, "executable", str(scripts / "python.exe"))
    assert flow.find() == str(sibling)


def test_run_python_detail_is_exact(isolated):
    chk = _by_name(doctor.run())["python"]
    assert chk == {"name": "python", "ok": True, "detail": f"{sys.version.split()[0]} (requires >=3.14)", "required": True}


def test_run_embeddings_present_when_fastembed_importable(isolated, monkeypatch):
    monkeypatch.delenv("AGENT_SYSTEM_NO_EMBED", raising=False)
    monkeypatch.setattr(doctor.importlib.util, "find_spec", lambda name: object() if name == "fastembed" else None)
    monkeypatch.setattr(embedder, "embed", lambda texts, query=False: None)  # never touch the real model
    chk = _by_name(doctor.run())["embeddings"]
    assert chk == {"name": "embeddings", "ok": True, "detail": "fastembed", "required": False}


def test_run_mcp_clients_lists_every_client_in_order(isolated, monkeypatch):
    paths = {}
    for name in ("claude-desktop", "cursor", "antigravity", "windsurf"):
        p = isolated / f"{name}.json"
        p.write_text(json.dumps({"mcpServers": {"agent-system": {}}}))
        paths[name] = p
    monkeypatch.setattr(installer, "get_claude_desktop_config_path", lambda: paths["claude-desktop"])
    monkeypatch.setattr(installer, "get_cursor_config_path", lambda: paths["cursor"])
    monkeypatch.setattr(installer, "get_antigravity_config_path", lambda: paths["antigravity"])
    monkeypatch.setattr(installer, "get_windsurf_config_path", lambda: paths["windsurf"])
    chk = _by_name(doctor.run())["mcp-clients"]
    assert chk == {"name": "mcp-clients", "ok": True, "detail": "claude-desktop, cursor, antigravity, windsurf", "required": False}


def test_run_llm_patcher_off_detail_is_exact(isolated, monkeypatch):
    monkeypatch.delenv("AGENT_SYSTEM_LLM_PATCH", raising=False)
    chk = _by_name(doctor.run())["llm-patcher"]
    assert chk == {"name": "llm-patcher", "ok": True, "detail": "off (AGENT_SYSTEM_LLM_PATCH=1 to enable)", "required": False}


def test_run_inner_probe_connection_failure_fails_memory_db(isolated, monkeypatch):
    from agent_system.memory import episodic as episodic_mod

    real_ctor = episodic_mod.EpisodicMemory
    real_connect = sqlite3.connect
    armed: list[bool] = []

    def ctor_then_arm(store):
        mem = real_ctor(store)  # outer schema init succeeds ...
        armed.append(True)  # ... then the inner probe's own connection is refused
        return mem

    def refuse_after_arm(*a, **k):
        if armed:
            raise sqlite3.OperationalError("probe refused")
        return real_connect(*a, **k)

    monkeypatch.setattr(episodic_mod, "EpisodicMemory", ctor_then_arm)
    monkeypatch.setattr(doctor.sqlite3, "connect", refuse_after_arm)
    rep = doctor.run()
    chk = _by_name(rep)
    assert chk["memory-db"] == {"name": "memory-db", "ok": False, "detail": "Connection failed: probe refused", "required": True}
    assert chk["schema-v2"] == {
        "name": "schema-v2",
        "ok": False,
        "detail": "semantic_memories missing schema-v2 columns: embedding, reinforcement_count, source_issue_key, source_task_id",
        "required": True,
    }
    assert rep["ok"] is False


class _CorruptOnQuickCheck(sqlite3.Connection):
    def execute(self, sql, *args):
        if "quick_check" in sql.lower():
            return super().execute("SELECT 'corrupt'")
        return super().execute(sql, *args)


def test_run_quick_check_failure_reports_integrity_detail(isolated, monkeypatch):
    real_connect = sqlite3.connect
    monkeypatch.setattr(doctor.sqlite3, "connect", lambda *a, **k: real_connect(*a, factory=_CorruptOnQuickCheck, **k))
    chk = _by_name(doctor.run())["memory-db"]
    assert chk == {
        "name": "memory-db",
        "ok": False,
        "detail": "DB integrity check failed (PRAGMA quick_check)",
        "required": True,
    }


def test_run_healthy_store_exact_checks(isolated):
    store = SQLiteStore()
    chk = _by_name(doctor.run())
    assert chk["memory-db"]["detail"] == f"{store.db_path} (semantic_memories=0, recovery_recipes=0, sessions=0)"
    assert chk["schema-v2"] == {
        "name": "schema-v2",
        "ok": True,
        "detail": "semantic_memories schema-v2 OK (embedding, source_task_id, source_issue_key, reinforcement_count)",
        "required": True,
    }
    assert chk["priors-smoke"] == {
        "name": "priors-smoke",
        "ok": True,
        "detail": "MemoryPriorEstimator.estimate() ran clean (neutral prior on empty store)",
        "required": True,
    }


def test_run_error_details_are_truncated_at_exact_lengths(isolated, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("e" * 250)

    monkeypatch.setattr(doctor, "SQLiteStore", broken)
    chk = _by_name(doctor.run())
    assert chk["memory-db"]["detail"] == "e" * 200
    assert chk["schema-v2"]["detail"] == "could not initialize/inspect schema: " + "e" * 120
    assert chk["priors-smoke"]["detail"] == "priors path raised: " + "e" * 160


def test_priors_detail_real_estimator_on_empty_store(isolated):
    detail = doctor._priors_smoke_detail(SQLiteStore())
    assert detail == "MemoryPriorEstimator.estimate() ran clean (neutral prior on empty store)"


def test_render_joins_checks_with_newlines_and_pads_names():
    report = {
        "ok": True,
        "checks": [
            {"name": "a", "ok": True, "detail": "x", "required": True},
            {"name": "b", "ok": False, "detail": "y", "required": False},
        ],
    }
    assert doctor.render(report) == f"OK   {'a':<12} x\nwarn  {'b':<12} y\n"


# ---- memory/embedder.py: fastembed stubbed in sys.modules so the real model is never fetched


class _Vec:
    def __init__(self, values):
        self._values = values

    def tolist(self):
        return list(self._values)


@pytest.fixture
def fake_fastembed(monkeypatch, embedder_state):
    rec = SimpleNamespace(models=[], texts=[], created=0, fail=False)

    class TextEmbedding:
        def __init__(self, model_name):
            rec.created += 1
            if rec.fail:
                raise RuntimeError("model download refused")
            rec.models.append(model_name)

        def embed(self, texts):
            batch = list(texts)
            rec.texts.extend(batch)
            return [_Vec([1.0, 0.0]) for _ in batch]

    mod = types.ModuleType("fastembed")
    mod.TextEmbedding = TextEmbedding
    monkeypatch.setitem(sys.modules, "fastembed", mod)
    monkeypatch.delenv("AGENT_SYSTEM_NO_EMBED", raising=False)
    return rec


def test_embed_loads_named_model_once_and_returns_vectors(fake_fastembed):
    assert embedder.embed(["a", "b"]) == [[1.0, 0.0], [1.0, 0.0]]
    assert embedder.embed(["c"]) == [[1.0, 0.0]]
    assert fake_fastembed.models == [embedder.MODEL]
    assert fake_fastembed.created == 1  # memoized, not rebuilt per call
    assert fake_fastembed.texts == ["a", "b", "c"]


def test_embed_query_prefix_only_for_queries_and_stringifies(fake_fastembed):
    embedder.embed(["doc", 42], query=False)
    embedder.embed(["q"], query=True)
    assert fake_fastembed.texts == ["doc", "42", embedder.QUERY_PREFIX + "q"]


def test_embed_failed_model_load_is_memoized_as_unavailable(fake_fastembed):
    fake_fastembed.fail = True
    assert embedder.embed(["x"]) is None
    assert embedder.embed(["y"], query=True) is None
    assert fake_fastembed.created == 1  # no retry after a failed load
    assert embedder._unavailable is True


class _SpyNumpy:
    """Real numpy, but strict about the arguments it receives and counting dot() calls.

    A mutated numpy branch raises here and silently falls back to pure Python, so
    `dots` stays 0 and the test fails.
    """

    def __init__(self, np):
        self._np = np
        self.float32 = np.float32
        self.linalg = np.linalg
        self.dots = 0

    def asarray(self, x, dtype):
        if not isinstance(x, list) or dtype is not self.float32:
            raise TypeError("spy: expected list and float32 dtype")
        return self._np.asarray(x, dtype=dtype)

    def dot(self, x, y):
        if not (isinstance(x, self._np.ndarray) and isinstance(y, self._np.ndarray)):
            raise TypeError("spy: expected two arrays")
        self.dots += 1
        return self._np.dot(x, y)


def test_cosine_uses_numpy_backend_when_available(monkeypatch):
    np = pytest.importorskip("numpy")
    spy = _SpyNumpy(np)
    monkeypatch.setattr(embedder, "_np", spy)
    assert embedder.cosine([3.0, 4.0], [4.0, 3.0]) == pytest.approx(24.0 / 25.0, rel=1e-6)
    assert spy.dots == 1
    assert embedder.cosine([0.0, 0.0], [4.0, 3.0]) == 0.0  # zero norm short-circuits before dot
    assert spy.dots == 1


# ---- cli/__init__.py: lazy `main` attribute


def test_cli_package_unknown_attribute_raises_with_exact_message():
    import agent_system.cli as cli_pkg

    with pytest.raises(AttributeError) as exc:
        getattr(cli_pkg, "nope")
    assert str(exc.value) == "module 'agent_system.cli' has no attribute 'nope'"


def test_cli_package_main_resolves_lazily_in_fresh_interpreter():
    repo_root = str(Path(agent_system.__file__).resolve().parents[1])
    code = "import agent_system.cli as c; f = c.main; print(type(f).__name__, f.__name__)"
    out = subprocess.run([sys.executable, "-c", code], cwd=repo_root, capture_output=True, text=True, timeout=120, check=True)
    assert out.stdout.split() == ["function", "main"]


def test_cli_package_main_loads_lazily_in_process(monkeypatch):
    import agent_system.cli as cli_pkg

    monkeypatch.delattr(cli_pkg, "main", raising=False)
    monkeypatch.delitem(sys.modules, "agent_system.cli.main", raising=False)
    resolved = getattr(cli_pkg, "main")
    assert callable(resolved) and resolved.__name__ == "main"
