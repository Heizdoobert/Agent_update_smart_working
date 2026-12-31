"""Replay-first, process-bounded fuzz checks for four untrusted inputs.

Every case has a fresh child and a hard deadline. Failed cases are written only
under pytest's temporary directory, with the seed and exact input for replay.
"""
from __future__ import annotations

import json
import os
import random
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

CORPUS = Path(__file__).parent / "fuzz_corpus" / "deep_cases.json"
SEED = 20261211


def _worker(target: str, case: dict) -> dict:
    if target == "mcp":
        import io

        from agent_system.mcp.server import MCPServer

        response = MCPServer(root_path=case["root"], stderr=io.StringIO()).handle_message(case["text"])
        if response is None:
            return {"kind": "notification"}
        parsed = json.loads(response)
        assert isinstance(parsed, dict) and parsed.get("jsonrpc") == "2.0"
        assert "result" in parsed or "error" in parsed
        return {"kind": "response", "id": parsed.get("id")}
    if target == "truncator":
        from agent_system.core.truncator import StructuralTruncator

        result = StructuralTruncator.truncate_payload(case["payload"], max_bytes=case["budget"])
        assert len(result.encode("utf-8")) <= case["budget"]
        return {"kind": "bounded", "size": len(result.encode("utf-8"))}
    if target == "scanner":
        from agent_system.sdk.scanner import CodebaseScanner

        root = Path(case["root"])
        root.mkdir(parents=True, exist_ok=True)
        (root / "pyproject.toml").write_bytes(case["manifest"].encode("utf-8"))
        (root / "README.md").write_bytes(bytes.fromhex(case["readme_hex"]))
        first = CodebaseScanner(root, max_doc_files=3).scan().to_dict()
        second = CodebaseScanner(root, max_doc_files=3).scan().to_dict()
        assert first == second
        assert "pyproject.toml" in first["extra_metadata"]["manifest_files"]
        return {"kind": "deterministic", "language": first["primary_language"]}
    if target == "graph":
        from agent_system.reasoning.astar import AStarPlanner
        from agent_system.reasoning.transition import ActionDefinition, StateMachineTransitionModel, StateNode

        costs = case["costs"]
        enabled = case.get("enabled", [True] * len(costs))
        actions = [ActionDefinition(f"step_{i}", cost=float(cost),
                                    preconditions={f"s{i}": True} if i else {},
                                    effects={f"s{i+1}": True}) for i, cost in enumerate(costs) if enabled[i]]
        initial = StateNode("initial", {f"s{i}": False for i in range(len(costs) + 1)})
        plan = AStarPlanner(StateMachineTransitionModel(actions), max_expansions=100).plan(
            initial, lambda state: state.get(f"s{len(costs)}") is True)
        if not all(enabled):
            assert plan is None
            return {"kind": "unreachable"}
        assert plan is not None
        names = [step.action_type for step in plan.steps]
        assert names == [f"step_{i}" for i in range(len(costs))]
        assert plan.metadata["cost"] == sum(costs)
        return {"kind": "optimal", "cost": plan.metadata["cost"]}
    if target == "stderr_flood":
        return {"kind": "flooded"}  # the flood itself is written before READY, in __main__
    if target == "sleep_probe":
        time.sleep(10)
        return {"kind": "unexpected"}
    raise ValueError(target)


def _save_failure(target: str, case: dict, tmp_path: Path, index: int, detail: str,
                  returncode: int | None = None) -> None:
    (tmp_path / f"failure_{target}_{index}.json").write_text(
        json.dumps({"target": target, "seed": SEED, "index": index,
                    "case": case, "detail": detail,
                    "returncode": returncode}, ensure_ascii=False))


STARTUP_LIMIT = 30  # interpreter + imports are bounded separately; not part of the case deadline


def _case_deadline(target: str) -> float:
    return 5 if target == "scanner" else 2


GROUP_LIMIT = 300  # seconds per target group, replay corpus included, start-up excluded
# Wall-clock cap per target, start-up included: without it
# some 100 cases x STARTUP_LIMIT could run for close to an hour.
TARGET_WALL_CAP = 1500.0
REAP_LIMIT = 10  # seconds to wait for SIGKILL to take effect


def _kill_group(proc: subprocess.Popen) -> None:
    """SIGKILL the worker and anything it spawned (same process group), then reap it.

    A mutant that forks a grandchild keeps the stdio pipes open; killing only the
    direct child would leave that grandchild orphaned and the pumps blocked.
    """
    if os.name == "posix":
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    else:
        proc.kill()
    try:
        proc.wait(timeout=REAP_LIMIT)
    except subprocess.TimeoutExpired:
        pytest.fail(f"could not reap worker pid {proc.pid} within {REAP_LIMIT}s")


def _record_startups(record_property, startups: list[float]) -> None:
    record_property("startup_seconds",
                    f"count={len(startups)} total={sum(startups):.2f} max={max(startups, default=0):.2f}")


def _check_group(group_start: float, target: str, index: int, startups: list[float]) -> None:
    elapsed = time.monotonic() - group_start
    if elapsed > TARGET_WALL_CAP:
        pytest.fail(f"WALL_CAP {target}: {elapsed:.1f}s elapsed (cap {TARGET_WALL_CAP}s) before case {index}")
    if elapsed - sum(startups) > GROUP_LIMIT:
        pytest.fail(f"INCOMPLETE {target}: group deadline {GROUP_LIMIT}s exceeded before case {index}")


def _run(target: str, case: dict, tmp_path: Path, index: int, startups: list[float] | None = None) -> dict:
    deadline = _case_deadline(target)
    env = os.environ.copy()
    env["AGENT_SYSTEM_DB_DIR"] = str(tmp_path / "db")
    env["AGENT_SYSTEM_NO_EMBED"] = "1"
    spawned = time.monotonic()
    proc = subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), "--worker", target],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", env=env,
        start_new_session=os.name == "posix",  # own process group so _kill_group reaches grandchildren
    )
    # Pump stdout/stderr in threads so a full pipe cannot block the child.
    # The worker prints READY after its imports; the case clock starts only then.
    ready = threading.Event()
    out_parts: list[str] = []
    err_parts: list[str] = []

    def _pump_stdout() -> None:
        if proc.stdout.readline().strip() == "READY":
            ready.set()
        out_parts.append(proc.stdout.read())

    readers = [threading.Thread(target=_pump_stdout, daemon=True),
               threading.Thread(target=lambda: err_parts.append(proc.stderr.read()), daemon=True)]
    for reader in readers:
        reader.start()

    def _finish_readers() -> None:
        for reader in readers:
            reader.join(5)

    if not ready.wait(STARTUP_LIMIT):
        _kill_group(proc)
        _finish_readers()
        _save_failure(target, case, tmp_path, index, "STARTUP: no READY within limit", returncode=proc.poll())
        pytest.fail(f"STARTUP {target} case {index}: worker not ready; reaped pid {proc.pid}")
    if startups is not None:
        startups.append(time.monotonic() - spawned)

    # Write stdin from a thread: a child that never reads must not block the parent on a full pipe.
    def _send() -> None:
        try:
            proc.stdin.write(json.dumps(case, ensure_ascii=False))
            proc.stdin.close()
        except (BrokenPipeError, OSError, ValueError):
            pass

    sender = threading.Thread(target=_send, daemon=True)
    sender.start()
    try:
        proc.wait(timeout=deadline)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        _finish_readers()
        _save_failure(target, case, tmp_path, index,
                      f"HANG reaped pid={proc.pid} after {deadline}s", returncode=proc.poll())
        pytest.fail(f"HANG {target} case {index}; reaped pid {proc.pid}")
    sender.join(5)
    # The leader exited; kill any grandchild still holding the pipes so the readers hit EOF.
    _kill_group(proc)
    _finish_readers()
    out = "".join(out_parts)
    err = "".join(err_parts)
    if proc.returncode or not out:
        _save_failure(target, case, tmp_path, index, f"CRASH: {err[-2000:]}")
        pytest.fail(f"CRASH {target} case {index}: {err[-1000:]}")
    try:
        result = json.loads(out)
    except json.JSONDecodeError:
        _save_failure(target, case, tmp_path, index, f"BADSHAPE: {out[:300]}")
        pytest.fail(f"BADSHAPE {target} case {index}: {out[:300]!r}")
    if not isinstance(result, dict) or "kind" not in result:
        _save_failure(target, case, tmp_path, index, f"BADSHAPE: {out[:300]}")
        pytest.fail(f"BADSHAPE {target} case {index}: {out[:300]!r}")
    return result


def _generated(target: str, rng: random.Random, root: Path, index: int) -> dict:
    if target == "mcp":
        text = rng.choice([
            '{"jsonrpc":"2.0","id":1,"method":"ping"}'[:rng.randrange(0, 47)],
            json.dumps({"jsonrpc": "2.0", "id": index, "method": rng.choice(["ping", "tools/list", "unknown"])}),
            json.dumps({"jsonrpc": "2.0", "id": index, "method": "tools/call",
                        "params": rng.choice([None, [], "x", {"name": "unknown"}])}),
            "[" * rng.randrange(1, 150) + "]" * rng.randrange(1, 150),
        ])
        return {"text": text, "root": str(root)}
    if target == "truncator":
        alphabet = "abcé🌙\n`"
        payload = {"items": ["".join(rng.choice(alphabet) for _ in range(rng.randrange(100)))
                              for _ in range(rng.randrange(6))]}
        return {"payload": payload, "budget": rng.randrange(0, 400)}
    if target == "scanner":
        manifest = rng.choice(["[project]\nname='demo'\n", "{broken", "", "[tool.pytest.ini_options]\n"])
        readme = bytes(rng.randrange(256) for _ in range(rng.randrange(100)))
        return {"root": str(root / f"case_{index}"), "manifest": manifest,
                "readme_hex": readme.hex()}
    if target == "graph":
        costs = [rng.randrange(1, 10) for _ in range(rng.randrange(1, 5))]
        return {"costs": costs, "enabled": [rng.random() < 0.8 for _ in costs]}
    raise ValueError(target)


@pytest.mark.parametrize("target", ["mcp", "truncator", "scanner", "graph"])
def test_corpus_replay(target: str, tmp_path: Path, record_property) -> None:
    cases = json.loads(CORPUS.read_text(encoding="utf-8"))[target]
    assert cases, f"empty {target} corpus"
    group_start = time.monotonic()
    startups: list[float] = []
    try:
        for index, entry in enumerate(cases):
            _check_group(group_start, target, index, startups)
            case = dict(entry)
            if target == "mcp":
                case["root"] = str(tmp_path)
            if target == "scanner":
                case["root"] = str(tmp_path / f"corpus_{index}")
            _run(target, case, tmp_path, index, startups)
    finally:
        _record_startups(record_property, startups)


@pytest.mark.parametrize("target", ["mcp", "truncator", "scanner", "graph"])
def test_seeded_fuzz(target: str, tmp_path: Path, record_property) -> None:
    # Replay here too, so -k selection and test ordering cannot skip the corpus.
    # The corpus replay counts against the same group budget as the generated cases:
    # previously it had no aggregate limit, so a stalled mcp corpus could run for minutes.
    group_start = time.monotonic()
    startups: list[float] = []
    try:
        for index, entry in enumerate(json.loads(CORPUS.read_text(encoding="utf-8"))[target]):
            _check_group(group_start, target, index, startups)
            case = dict(entry)
            if target == "mcp":
                case["root"] = str(tmp_path)
            if target == "scanner":
                case["root"] = str(tmp_path / f"seeded_corpus_{index}")
            _run(target, case, tmp_path, -index - 1, startups)

        rng = random.Random(SEED + ["mcp", "truncator", "scanner", "graph"].index(target))
        batch_start, batch_first = group_start, 0  # batch_first: index into startups where the batch begins
        batch_size = 5 if target == "scanner" else 10
        for index in range(20):  # each input starts a new Python, about 0.2 s
            if index % batch_size == 0:
                batch_start, batch_first = time.monotonic(), len(startups)
            _check_group(group_start, target, index, startups)
            now = time.monotonic()
            remaining = min(GROUP_LIMIT - (now - group_start - sum(startups)),
                            30 - (now - batch_start - sum(startups[batch_first:])))
            if remaining < _case_deadline(target):
                pytest.fail(f"INCOMPLETE {target}: group or batch deadline before case {index}")
            case = _generated(target, rng, tmp_path, index)
            _run(target, case, tmp_path, index, startups)
    finally:
        _record_startups(record_property, startups)


class _FakeClock:
    """Stands in for the time module inside this module; only monotonic() is used."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now


def _drive_seeded(target: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                  corpus_cost: float, generated_cost: float) -> None:
    """Run the real test_seeded_fuzz with a fake clock and a stub _run (no children).

    Corpus calls are negative indexes; generated calls are non-negative. A stub call
    advances the fake clock by its cost. Generated cost is booked as start-up, so it
    counts toward the wall cap but not toward the case budgets.
    """
    clock = _FakeClock()
    monkeypatch.setattr(sys.modules[__name__], "time", clock)

    def fake_run(target_: str, case: dict, tmp: Path, index: int,
                 startups: list[float] | None = None) -> dict:
        cost = corpus_cost if index < 0 else generated_cost
        clock.now += cost
        if startups is not None and index >= 0:
            startups.append(cost)
        return {"kind": "stub"}

    monkeypatch.setattr(sys.modules[__name__], "_run", fake_run)
    test_seeded_fuzz(target, tmp_path, lambda name, value: None)


def test_wall_cap_fires_in_generated_loop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Corpus is free. Each generated case books 700 s of start-up: the clock reads
    # 0, 700, 1400, 2100 before cases 0..3, so the cap fires before case 3.
    with pytest.raises(pytest.fail.Exception,
                       match=r"^WALL_CAP graph: 2100\.0s elapsed \(cap 1500\.0s\) before case 3$"):
        _drive_seeded("graph", tmp_path, monkeypatch, corpus_cost=0.0, generated_cost=700.0)


def test_wall_cap_fires_in_corpus_replay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The first corpus case overruns the cap, so the check before corpus case 1 must fire.
    assert len(json.loads(CORPUS.read_text(encoding="utf-8"))["graph"]) >= 2
    with pytest.raises(pytest.fail.Exception,
                       match=r"^WALL_CAP graph: 1600\.0s elapsed \(cap 1500\.0s\) before case 1$"):
        _drive_seeded("graph", tmp_path, monkeypatch, corpus_cost=TARGET_WALL_CAP + 100.0,
                      generated_cost=0.0)


def test_startup_stderr_flood_is_not_startup_hang(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 160 KB on stderr before READY exceeds the 64 KB pipe buffer. If stderr were
    # drained only after READY, the child would block in write() and hit the cap.
    # Loaded start-up is about 12 s max, so 20 s is above load and far below a hang.
    monkeypatch.setattr(sys.modules[__name__], "STARTUP_LIMIT", 20)
    assert _run("stderr_flood", {}, tmp_path, 0) == {"kind": "flooded"}


def test_timeout_probe_reaps_child(tmp_path: Path) -> None:
    with pytest.raises(pytest.fail.Exception, match="HANG sleep_probe"):
        _run("sleep_probe", {}, tmp_path, 0)
    artifact = json.loads((tmp_path / "failure_sleep_probe_0.json").read_text())
    assert artifact["seed"] == SEED and artifact["case"] == {}
    assert "HANG reaped pid=" in artifact["detail"]
    assert isinstance(artifact["returncode"], int)


if __name__ == "__main__":
    assert sys.argv[1:3] and sys.argv[1] == "--worker"
    try:
        # Import everything first, then signal READY so the parent starts the case clock.
        import agent_system.core.truncator  # noqa: F401
        import agent_system.mcp.server  # noqa: F401
        import agent_system.reasoning.astar  # noqa: F401
        import agent_system.reasoning.transition  # noqa: F401
        import agent_system.sdk.scanner  # noqa: F401
        if sys.argv[2] == "stderr_flood":
            # Well past the 64 KB pipe buffer before READY, as a noisy import would.
            sys.stderr.write("E" * 160_000)
            sys.stderr.flush()
        print("READY", flush=True)
        case = json.loads(sys.stdin.read())
        print(json.dumps(_worker(sys.argv[2], case), ensure_ascii=False))
    except BaseException as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)
