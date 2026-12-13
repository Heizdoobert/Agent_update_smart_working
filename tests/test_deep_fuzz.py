"""Replay-first, process-bounded fuzz checks for four untrusted inputs.

Every case has a fresh child and a hard deadline. Failed cases are written only
under pytest's temporary directory, with the seed and exact input for replay.
"""
from __future__ import annotations

import codecs
import faulthandler
import json
import os
import random
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import IO

import pytest

CORPUS = Path(__file__).parent / "fuzz_corpus" / "deep_cases.json"
SEED = 20261211


def _worker(target: str, case: dict, ready: Callable[[], None]) -> dict:
    """Run one case. ``ready`` is called once imports and init are done, so the
    parent only starts the per-case deadline after start-up (see ``_run``)."""
    if target == "mcp":
        import io

        from agent_system.mcp.server import MCPServer

        server = MCPServer(root_path=case["root"], stderr=io.StringIO())
        ready()
        response = server.handle_message(case["text"])
        if response is None:
            return {"kind": "notification"}
        parsed = json.loads(response)
        assert isinstance(parsed, dict) and parsed.get("jsonrpc") == "2.0"
        assert "result" in parsed or "error" in parsed
        return {"kind": "response", "id": parsed.get("id")}
    if target == "truncator":
        from agent_system.core.truncator import StructuralTruncator

        ready()
        result = StructuralTruncator.truncate_payload(case["payload"], max_bytes=case["budget"])
        assert len(result.encode("utf-8")) <= case["budget"]
        return {"kind": "bounded", "size": len(result.encode("utf-8"))}
    if target == "scanner":
        from agent_system.sdk.scanner import CodebaseScanner

        ready()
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

        ready()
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
        # Writes well past the 64 KB pipe buffer before READY, as a noisy import would.
        sys.stderr.write("E" * 160_000)
        sys.stderr.flush()
        ready()
        return {"kind": "flooded"}
    if target == "sleep_probe":
        ready()
        time.sleep(10)
        return {"kind": "unexpected"}
    raise ValueError(target)


def _save_failure(target: str, case: dict, tmp_path: Path, index: int, detail: str,
                  returncode: int | None = None) -> None:
    (tmp_path / f"failure_{target}_{index}.json").write_text(
        json.dumps({"target": target, "seed": SEED, "index": index,
                    "case": case, "detail": detail,
                    "returncode": returncode}, ensure_ascii=False))


STARTUP_CAP = 60.0  # interpreter start + imports + SQLite init; not a hang signal
# Wall-clock cap for one target's seeded loop, start-up included. Measured under load
# (12 to 16 CPU burners): start-up p50 about 5 s, p99 about 10 s, max 12 s, so 100
# cases take about 550 s typically. 1500 s leaves about 2.7x over that typical
# loaded total. Without it, 100 x (STARTUP_CAP + deadline) could reach about 6500 s.
TARGET_WALL_CAP = 1500.0


def _check_wall_cap(target: str, index: int, started: float, now: float | None = None) -> None:
    elapsed = (time.monotonic() if now is None else now) - started
    if elapsed > TARGET_WALL_CAP:
        pytest.fail(f"WALL_CAP {target}: {elapsed:.1f}s elapsed (cap {TARGET_WALL_CAP}s) "
                    f"before case {index}")


def _drain(stream: IO[str], sink: list[str]) -> threading.Thread:
    # Read to EOF on a thread from spawn onward, so the child never blocks on a full pipe.
    # Chunks are appended as they arrive, so a live hang still has a real stderr tail.
    def pump() -> None:
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        raw = stream.buffer  # type: ignore[attr-defined]
        while True:
            chunk = raw.read1(65536)
            if not chunk:
                break
            sink.append(decoder.decode(chunk))
        sink.append(decoder.decode(b"", final=True))

    thread = threading.Thread(target=pump, daemon=True)
    thread.start()
    return thread


def _run(target: str, case: dict, tmp_path: Path, index: int, limit: float | None = None,
         startup_log: list[float] | None = None) -> dict:
    deadline = 5 if target == "scanner" else 2
    if limit is not None:
        deadline = min(deadline, max(0.001, limit))
    env = os.environ.copy()
    env["AGENT_SYSTEM_DB_DIR"] = str(tmp_path / "db")
    env["AGENT_SYSTEM_NO_EMBED"] = "1"
    # Child arms a faulthandler dump this long after start; it is cancelled at READY.
    env["FUZZ_STARTUP_DUMP_AFTER"] = str(max(1.0, STARTUP_CAP - 5))
    ready_file = tmp_path / f"ready_{target}_{index}_{time.monotonic_ns()}"
    spawned = time.monotonic()
    proc = subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), "--worker", target, str(ready_file)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", env=env,
    )
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    out_buf: list[str] = []
    err_buf: list[str] = []
    readers: list[threading.Thread] = []
    try:
        readers = [_drain(proc.stdout, out_buf), _drain(proc.stderr, err_buf)]
        try:
            proc.stdin.write(json.dumps(case, ensure_ascii=False))
            proc.stdin.close()
        except BrokenPipeError:
            pass  # child exited before reading stdin; the CRASH path below reports it
        # Start-up phase: wait for READY under a generous cap. A child that exits early is a crash.
        startup_end = time.monotonic() + STARTUP_CAP
        while not ready_file.exists():
            if proc.poll() is not None or time.monotonic() > startup_end:
                break
            time.sleep(0.01)
        if not ready_file.exists() and proc.poll() is None:
            elapsed = time.monotonic() - spawned
            ready_now = ready_file.exists()
            polled = proc.poll()
            proc.kill()
            proc.wait()
            for thread in readers:
                thread.join()
            err_tail = "".join(err_buf)[-2048:]
            detail = (f"STARTUP_HANG reaped pid={proc.pid} after {elapsed:.1f}s elapsed "
                      f"(cap {STARTUP_CAP}s, ready={ready_now}, poll_before_kill={polled}, "
                      f"returncode={proc.returncode}); stderr_tail={err_tail!r}")
            _save_failure(target, case, tmp_path, index, detail, returncode=proc.returncode)
            pytest.fail(f"{detail}; {target} case {index}")
        if startup_log is not None and ready_file.exists():
            startup_log.append(time.monotonic() - spawned)
        # Case phase: the per-case deadline applies only after READY.
        try:
            proc.wait(timeout=deadline)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            for thread in readers:
                thread.join()
            _save_failure(target, case, tmp_path, index,
                          f"HANG reaped pid={proc.pid}", returncode=proc.poll())
            pytest.fail(f"HANG {target} case {index}; reaped pid {proc.pid}")
    finally:
        # Runs on every exit path, including a raised assertion or interrupt.
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        for thread in readers:
            thread.join()
    out, err = "".join(out_buf), "".join(err_buf)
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
def test_corpus_replay(target: str, tmp_path: Path) -> None:
    cases = json.loads(CORPUS.read_text(encoding="utf-8"))[target]
    assert cases, f"empty {target} corpus"
    for index, entry in enumerate(cases):
        case = dict(entry)
        if target == "mcp":
            case["root"] = str(tmp_path)
        if target == "scanner":
            case["root"] = str(tmp_path / f"corpus_{index}")
        _run(target, case, tmp_path, index)


@pytest.mark.parametrize("target", ["mcp", "truncator", "scanner", "graph"])
def test_seeded_fuzz(target: str, tmp_path: Path) -> None:
    # One wall clock for the whole target, corpus replay included.
    started = time.monotonic()
    # Replay here too, so -k selection and test ordering cannot skip the corpus.
    for index, entry in enumerate(json.loads(CORPUS.read_text(encoding="utf-8"))[target]):
        _check_wall_cap(target, index, started)
        case = dict(entry)
        if target == "mcp":
            case["root"] = str(tmp_path)
        if target == "scanner":
            case["root"] = str(tmp_path / f"seeded_corpus_{index}")
        _run(target, case, tmp_path, -index - 1)

    rng = random.Random(SEED + ["mcp", "truncator", "scanner", "graph"].index(target))
    # Group and batch budgets bound case execution only. Child start-up is bounded
    # per case by STARTUP_CAP and is excluded here, since it is slow under load.
    startup: list[float] = []
    group_start = time.monotonic()
    batch_start = group_start
    batch_startup = 0.0
    batch_size = 5 if target == "scanner" else 10
    for index in range(100):
        _check_wall_cap(target, index, started)
        if index % batch_size == 0:
            batch_start = time.monotonic()
            batch_startup = sum(startup)
        spent_group = time.monotonic() - group_start - sum(startup)
        spent_batch = time.monotonic() - batch_start - (sum(startup) - batch_startup)
        remaining = min(300 - spent_group, 30 - spent_batch)
        if remaining <= 0:
            pytest.fail(f"INCOMPLETE {target}: group or batch deadline before case {index}")
        case = _generated(target, rng, tmp_path, index)
        _run(target, case, tmp_path, index, limit=remaining, startup_log=startup)


class _FakeClock:
    """Stands in for the time module inside test_deep_fuzz; only monotonic() is used."""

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

    def fake_run(target_: str, case: dict, tmp: Path, index: int, limit: float | None = None,
                 startup_log: list[float] | None = None) -> dict:
        cost = corpus_cost if index < 0 else generated_cost
        clock.now += cost
        if startup_log is not None:
            startup_log.append(cost)
        return {"kind": "stub"}

    monkeypatch.setattr(sys.modules[__name__], "_run", fake_run)
    test_seeded_fuzz(target, tmp_path)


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
    # 160 KB on stderr before READY exceeds the 64 KB pipe buffer. With the old
    # post-READY drain the child blocks in write() and hits the cap. Loaded start-up
    # is about 5 s p50 and about 12 s max, so 20 s is well above normal load and far
    # below a real hang.
    monkeypatch.setattr(sys.modules[__name__], "STARTUP_CAP", 20.0)
    result = _run("stderr_flood", {}, tmp_path, 0)
    assert result == {"kind": "flooded"}


def test_timeout_probe_reaps_child(tmp_path: Path) -> None:
    with pytest.raises(pytest.fail.Exception, match="HANG sleep_probe"):
        _run("sleep_probe", {}, tmp_path, 0)
    artifact = json.loads((tmp_path / "failure_sleep_probe_0.json").read_text())
    assert artifact["seed"] == SEED and artifact["case"] == {}
    assert "HANG reaped pid=" in artifact["detail"]
    assert isinstance(artifact["returncode"], int)


if __name__ == "__main__":
    assert sys.argv[1:2] == ["--worker"] and len(sys.argv) == 4
    try:
        case = json.loads(sys.stdin.read())
        ready_path = Path(sys.argv[3])
        # Dump all thread stacks to stderr if start-up stalls; the parent keeps it as stderr_tail.
        faulthandler.dump_traceback_later(float(os.environ["FUZZ_STARTUP_DUMP_AFTER"]),
                                          repeat=False, file=sys.stderr, exit=False)

        def ready() -> None:
            faulthandler.cancel_dump_traceback_later()
            ready_path.write_text("ready", encoding="utf-8")

        result = _worker(sys.argv[2], case, ready)
        print(json.dumps(result, ensure_ascii=False))
    except BaseException as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)
