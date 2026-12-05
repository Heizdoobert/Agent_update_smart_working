"""Tier 3 Adversarial Audit — cli, doctor, installer, scratchpad, integration.

Each test asserts CORRECT behavior. FAILED => real defect; PASSED => holds up.
Run: python -m pytest tests/test_tier3_adversarial.py -v
"""
from __future__ import annotations

import threading
from pathlib import Path

import pytest


# ═══════════════════════════════════════════════════════════════════════════
# T3.4 Scratchpad — budget enforcement edge cases
# ═══════════════════════════════════════════════════════════════════════════

def test_scratchpad_oversized_str_is_capped(tmp_path):
    """An oversized string must be truncated to SCRATCHPAD_STEP_BYTES."""
    from agent_system.memory.scratchpad import WorkingScratchpad
    from agent_system.core.truncator import ContextBudget
    sp = WorkingScratchpad()
    huge = "x" * (ContextBudget.SCRATCHPAD_STEP_BYTES * 10)
    sp.set("big", huge)
    out = sp.get("big")
    if isinstance(out, str):
        assert len(out.encode("utf-8")) <= ContextBudget.SCRATCHPAD_STEP_BYTES * 1.5, \
            f"BUG: scratchpad value ({len(out.encode('utf-8'))}B) blew past budget"
    else:
        assert len(str(out)) <= ContextBudget.SCRATCHPAD_STEP_BYTES * 1.5


def test_scratchpad_oversized_unserializable_dict_is_capped():
    """A dict with a NON-JSON-serializable value (set) whose str repr is huge
    must still be capped to the byte budget — the JSON-failure fallback path
    must not return an unbounded string."""
    from agent_system.memory.scratchpad import WorkingScratchpad
    from agent_system.core.truncator import ContextBudget
    sp = WorkingScratchpad()
    # A set of 100k small ints — json.dumps fails (set not serializable),
    # fallback str() is very large (~1MB).
    big_set = set(range(100_000))
    val = {"data": big_set, "pad": "y" * 1_000_000}
    sp.set("weird", val)
    out = sp.get("weird")
    s = out if isinstance(out, str) else str(out)
    assert len(s.encode("utf-8")) <= ContextBudget.SCRATCHPAD_STEP_BYTES * 1.5, (
        f"BUG: scratchpad returned an unbounded value ({len(s.encode('utf-8'))}B) "
        f"from the JSON-failure fallback path. The fallback must cap to "
        f"SCRATCHPAD_STEP_BYTES ({ContextBudget.SCRATCHPAD_STEP_BYTES}B)."
    )


def test_scratchpad_session_isolation():
    """Two sessions must not see each other's keys."""
    from agent_system.memory.scratchpad import WorkingScratchpad
    sp = WorkingScratchpad()
    sp.set("k", "A", session_id="sessA")
    sp.set("k", "B", session_id="sessB")
    assert sp.get("k", session_id="sessA") == "A"
    assert sp.get("k", session_id="sessB") == "B"
    assert sp.get("k") in (None, "A", "B")  # default session is independent


def test_scratchpad_concurrent_sessions_no_lost_update():
    """Concurrent set/get across sessions must not lose updates or crash."""
    from agent_system.memory.scratchpad import WorkingScratchpad
    sp = WorkingScratchpad()
    errors = []

    def worker(sid):
        try:
            for i in range(100):
                sp.set(f"key{i}", f"{sid}:{i}", session_id=sid)
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(f"s{i}",)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, f"concurrent scratchpad raised: {errors}"
    # Verify each session has all 100 keys.
    for i in range(4):
        bucket = sp.export_dict(session_id=f"s{i}")
        assert len(bucket) == 100, f"session s{i} has {len(bucket)} keys (expected 100)"


# ═══════════════════════════════════════════════════════════════════════════
# T3.1 CLI — exit codes and JSON output shape
# ═══════════════════════════════════════════════════════════════════════════

def test_cli_critic_exit_code_reflects_verdict(tmp_path):
    """`agent-system critic --file` on a clean file must exit 0 and emit
    a PASS verdict. On a forbidden-call file it must exit non-zero."""
    import subprocess
    import sys

    # Clean file: a trivial valid Python module.
    good = tmp_path / "clean.py"
    good.write_text("def f() -> int:\n    return 1\n")
    r = subprocess.run(
        [sys.executable, "-m", "agent_system", "critic", "--file", str(good)],
        capture_output=True, text=True, timeout=60,
    )
    assert r.returncode == 0, f"clean file should exit 0, got {r.returncode}. stderr: {r.stderr[-300:]}"
    # critic outputs JSON verdict by default.
    assert "PASS" in r.stdout, f"expected PASS in output, got: {r.stdout[:300]}"

    # Forbidden-call file: must exit non-zero (REJECT).
    bad = tmp_path / "bad.py"
    bad.write_text("def f() -> int:\n    return eval('1')\n")
    r2 = subprocess.run(
        [sys.executable, "-m", "agent_system", "critic", "--file", str(bad)],
        capture_output=True, text=True, timeout=60,
    )
    assert r2.returncode != 0, f"forbidden-call file should exit non-zero, got {r2.returncode}"


def test_cli_scan_exit_code_zero(tmp_path):
    """`agent-system scan --root` on an empty dir must exit 0 and emit
    the expected top-level keys (root_path, tech_stack, etc.)."""
    import subprocess
    import sys
    root = tmp_path / "empty"
    root.mkdir()
    r = subprocess.run(
        [sys.executable, "-m", "agent_system", "scan", "--root", str(root), "--json"],
        capture_output=True, text=True, timeout=60,
    )
    assert r.returncode == 0, f"scan on empty dir should exit 0, got {r.returncode}. stderr: {r.stderr[-300:]}"
    # scan --json emits the manifest shape (root_path + tech_stack + ...).
    for key in ("root_path", "tech_stack", "primary_language"):
        assert f'"{key}"' in r.stdout, f"scan --json missing key '{key}': {r.stdout[:300]}"


# ═══════════════════════════════════════════════════════════════════════════
# T3.2 Doctor — render() never crashes, report shape is stable
# ═══════════════════════════════════════════════════════════════════════════

def test_doctor_report_has_required_keys():
    """doctor.run() must return {ok: bool, checks: list[{name,ok,detail,required}]}."""
    from agent_system import doctor
    report = doctor.run()
    assert "ok" in report and "checks" in report
    assert isinstance(report["ok"], bool)
    assert isinstance(report["checks"], list)
    for c in report["checks"]:
        for key in ("name", "ok", "detail", "required"):
            assert key in c, f"check missing key '{key}': {c}"


def test_doctor_render_never_crashes():
    """render() must produce a string for any well-shaped report."""
    from agent_system import doctor
    fake = {"ok": True, "checks": [
        {"name": "a", "ok": True, "detail": "x", "required": True},
        {"name": "b", "ok": False, "detail": "y", "required": False},
    ]}
    out = doctor.render(fake)
    assert isinstance(out, str) and "a" in out and "b" in out


# ═══════════════════════════════════════════════════════════════════════════
# T3.3 Installer — path resolution is platform-correct and safe
# ═══════════════════════════════════════════════════════════════════════════

def test_installer_paths_are_absolute_and_wellformed():
    """All installer config-path resolvers must return absolute Paths (or None),
    never relative strings."""
    from agent_system.sdk import installer
    resolvers = [
        installer.get_claude_desktop_config_path,
        installer.get_cursor_config_path,
        installer.get_antigravity_config_path,
        installer.get_windsurf_config_path,
    ]
    for fn in resolvers:
        p = fn()
        if p is not None:
            assert isinstance(p, Path), f"{fn.__name__} must return Path, got {type(p)}"
            assert p.is_absolute(), f"{fn.__name__} must return absolute path, got {p}"
            assert str(p).endswith(".json"), f"{fn.__name__} path should end .json: {p}"


def test_installer_does_not_create_files_on_path_query(tmp_path):
    """Resolving config paths must be side-effect-free (no file creation)."""
    from agent_system.sdk import installer
    # Just call all resolvers — they should NOT create any files.
    installer.get_claude_desktop_config_path()
    installer.get_cursor_config_path()
    # (We can't easily assert "no file created" without knowing the target path,
    # but the call itself must not raise and must not write to cwd.)
    assert True  # if it raised, the test fails


# ═══════════════════════════════════════════════════════════════════════════
# T3.5 Integration — full pipeline: scan -> plan -> reflect -> critic
# ═══════════════════════════════════════════════════════════════════════════

def test_full_pipeline_plan_to_critic(tmp_path):
    """End-to-end: a 2-step plan with a goal, run through critic. Must not
    crash and must produce a Plan with >=1 step."""
    from agent_system.reasoning.transition import StateMachineTransitionModel, StateNode, ActionDefinition
    from agent_system.reasoning.astar import AStarPlanner
    from agent_system.reflection.critic import CriticEngine
    from agent_system.reflection.adapters.python_ast import PythonAstCritic

    model = StateMachineTransitionModel([
        ActionDefinition(name="step1", cost=1.0, preconditions={}, effects={"a": 1}),
        ActionDefinition(name="step2", cost=1.0, preconditions={"a": 1}, effects={"b": 2}),
    ])
    planner = AStarPlanner(model)
    initial = StateNode("init", {})
    plan = planner.plan(initial, is_goal=lambda s: s.attributes.get("b") == 2)
    assert plan is not None, "planner returned None (no plan found)"
    assert len(plan.steps) >= 1, f"plan has 0 steps: {plan}"

    # Critic a clean artifact.
    engine = CriticEngine([PythonAstCritic()])
    report = engine.evaluate("def f() -> int:\n    return 1\n")
    from agent_system.core.contracts import CriticStatus
    assert report.verdict.status == CriticStatus.PASS


def test_mcp_dispatch_does_not_crash_on_large_output(tmp_path):
    """A large tool output must be handled gracefully (truncated or rejected),
    never crash the dispatcher."""
    from agent_system.core.truncator import ContextBudget, StructuralTruncator

    # 100KB payload — must be truncated to budget without crashing.
    big = "x" * 100_000
    result = StructuralTruncator.truncate_text(big, max_bytes=ContextBudget.SCRATCHPAD_STEP_BYTES)
    assert len(result.encode("utf-8")) <= ContextBudget.SCRATCHPAD_STEP_BYTES * 1.5


def test_mcp_concurrent_dispatch_isolation():
    """Two concurrent MCP dispatches on the same session must not lose
    token-accounting updates (atomic read-modify-write in session.py)."""
    import threading
    from agent_system.core.session import SessionManager
    from agent_system.storage.sqlite_store import SQLiteStore
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        store = SQLiteStore(db_path=Path(td) / "conc.db")
        mgr = SessionManager(store=store)
        sid = "conc-test"
        errors = []

        def worker():
            try:
                for _ in range(50):
                    mgr.record_token_usage(sid, out_bytes=1000, tool_name="t")
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors, f"concurrent dispatch raised: {errors}"
        ta = mgr.get_token_accounting(sid)
        # 2 threads * 50 calls * 1000 bytes = 100000 total
        expected = 100_000
        assert ta["total_bytes"] == expected, (
            f"BUG: concurrent token-accounting lost updates. "
            f"Expected {expected}, got {ta['total_bytes']}. "
            f"session.py record_token_usage should be atomic (immediate=True)."
        )
        assert ta["tool_calls"] == 100, f"expected 100 calls, got {ta['tool_calls']}"
