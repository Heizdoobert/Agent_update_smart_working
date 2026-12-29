"""install.sh with a throwaway HOME, local git origins and stub tools: no network, no Docker, no real account."""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="install.sh is Linux only")

# Stands in for Close_workflow's install.py: makes the venv commands, without pip.
FLOW_INSTALLER = '''
import sys
from pathlib import Path
b = Path(__file__).resolve().parent / ".venv/bin"
b.mkdir(parents=True, exist_ok=True)
# pip and grammar downloads are recorded, never run
(b / "python").write_text(f'#!/bin/sh\\n[ "$2" != pip ] || {{ echo "$*" >"$0.pip"; exit ${{PIP_RC:-0}}; }}\\ncase "$*" in *prefetch*) echo "$*" >"$0.prefetch"; exit ${{PREFETCH_RC:-0}};; esac\\nexec "{sys.executable}" "$@"\\n')
(b / "python").chmod(0o755)
for n in ("flow-task", "agent-system", "agent-top"):
    (b / n).write_text('#!/bin/sh\\n[ "$3" != "$FAIL_TARGET" ] || { echo boom; exit 3; }\\n')
    (b / n).chmod(0o755)
for n in ("flow-task", "agent-system"):
    d = Path.home() / ".local/bin" / n
    if not d.exists():
        d.symlink_to(b / n)
'''


def sh(*cmd: object, cwd: Path | None = None) -> str:
    return subprocess.run([str(c) for c in cmd], cwd=cwd, check=True, capture_output=True, text=True).stdout


def commit(repo: Path, msg: str = "x") -> None:
    sh("git", "add", "-A", cwd=repo)
    sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", msg, cwd=repo)


class Box:
    def __init__(self, tmp: Path) -> None:
        self.home, self.src, self.shims = tmp / "home", tmp / "src", tmp / "shims"
        for d in (self.home / ".claude", self.src, self.shims):
            d.mkdir(parents=True)
        self.origin = tmp / "origin-agent"
        shutil.copytree(ROOT / "deploy" / "observe", self.origin / "deploy" / "observe", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy2(ROOT / "install.sh", self.origin / "install.sh")
        flow = tmp / "origin-flow"
        flow.mkdir()
        (flow / "install.py").write_text(FLOW_INSTALLER, encoding="utf-8")
        (flow / ".gitignore").write_text(".env\n.venv\n", encoding="utf-8")
        for repo in (self.origin, flow):
            sh("git", "init", "-qb", "main", cwd=repo)
            commit(repo)
        self.agent, self.flow = self.src / "Agent_system", self.src / "Close_workflow"
        sh("git", "clone", "-q", self.origin, self.agent)
        (self.shims / "python3.14").symlink_to(getattr(sys, "_base_executable", sys.executable))
        self.stub("docker", "exit 1")
        self.stub("systemctl", "exit 1")
        self.env = {"HOME": str(self.home), "PATH": f"{self.shims}:/usr/bin:/bin", "CLOSE_WORKFLOW_URL": str(flow), "FAIL_TARGET": "-"}
        if "LD_LIBRARY_PATH" in os.environ:  # setup-python on CI needs it to start
            self.env["LD_LIBRARY_PATH"] = os.environ["LD_LIBRARY_PATH"]

    def stub(self, name: str, body: str) -> None:
        (self.shims / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (self.shims / name).chmod(0o755)

    def run(self, *args: str, **env: str) -> tuple[int, str]:
        p = subprocess.run([str(self.agent / "install.sh"), *args], env={**self.env, **env}, capture_output=True, text=True, timeout=120)
        return p.returncode, p.stdout + p.stderr

    def snapshot(self) -> dict[str, object]:
        out: dict[str, object] = {}
        for base in (self.home, self.src):
            for p in base.rglob("*"):
                if ".git" in p.parts or p.name == "install.log" or p.is_dir():
                    continue
                out[str(p)] = os.readlink(p) if p.is_symlink() else (p.read_bytes(), stat.S_IMODE(p.stat().st_mode))
        return out


@pytest.fixture
def box(tmp_path: Path) -> Box:
    b = Box(tmp_path)
    if subprocess.run([b.shims / "python3.14", "-c", "import venv, ensurepip"], capture_output=True).returncode:
        pytest.skip("this Python has no ensurepip")
    return b


def test_fresh_install_then_second_run_changes_nothing(box: Box) -> None:
    rc, out = box.run()
    assert rc == 0, out
    for c in ("flow-task", "agent-system", "agent-top"):
        assert (box.home / ".local/bin" / c).resolve() == box.flow / ".venv/bin" / c
    assert "missing   docker" in out and "Redis and n8n are skipped" in out
    env = box.flow / ".env"
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    secret = env.read_text(encoding="utf-8").split("REDIS_PASSWORD=")[1].strip()
    assert len(secret) >= 24 and secret not in out + (box.home / ".local/state/agent-system/install.log").read_text(encoding="utf-8")
    before = box.snapshot()
    rc, out = box.run()
    assert rc == 0, out
    assert box.snapshot() == before and "originals are in" not in out


@pytest.mark.parametrize(("pip_rc", "prefetch_rc"), [("0", "0"), ("1", "0"), ("0", "1")])
def test_symbols_extra_is_installed_and_optional(box: Box, pip_rc: str, prefetch_rc: str) -> None:
    rc, out = box.run(PIP_RC=pip_rc, PREFETCH_RC=prefetch_rc)
    assert rc == 0, out
    bin_ = box.flow / ".venv/bin"
    assert (bin_ / "python.pip").read_text(encoding="utf-8") == f"-m pip install -q -e {box.agent}[symbols]\n"
    assert (bin_ / "python.prefetch").exists() == (pip_rc == "0")  # no download without the package
    assert ("skipped   symbols" in out) == ("1" in (pip_rc, prefetch_rc))


def test_check_changes_nothing(box: Box) -> None:
    before = box.snapshot()
    rc, out = box.run("--check")
    assert rc == 0 and "missing   close-workflow" in out and "missing   flow-task" in out and "optional  hardening" in out
    assert box.snapshot() == before and not (box.home / ".local").exists()


@pytest.mark.parametrize("state", ["dirty", "branch"])
def test_checkout_with_local_work_is_refused(box: Box, state: str) -> None:
    assert box.run()[0] == 0
    if state == "dirty":
        (box.flow / "install.py").write_text("# my edit\n", encoding="utf-8")
    else:
        sh("git", "switch", "-qc", "mine", cwd=box.flow)
    before = box.snapshot()
    rc, out = box.run()
    assert rc == 1 and "FAILED: close-workflow" in out and ("uncommitted changes" if state == "dirty" else "not main") in out
    assert box.snapshot() == before
    assert "blocked   close-workflow" in box.run("--check")[1]


def test_failing_part_is_named_and_the_others_still_run(box: Box) -> None:
    rc, out = box.run(FAIL_TARGET="mcp")
    assert rc == 1 and "FAILED: mcp (" in out and "boom" in out and "ok        hooks" in out


def test_update_pulls_and_continues_with_the_new_script(box: Box) -> None:
    assert box.run()[0] == 0
    script = box.origin / "install.sh"
    script.write_text(script.read_text(encoding="utf-8").replace('echo "Done.', 'echo "NEW Done.'), encoding="utf-8")
    commit(box.origin)
    assert "outdated  agent-system" in box.run("--check")[1]
    rc, out = box.run()
    assert rc == 0 and "NEW Done." in out


def test_existing_user_file_is_backed_up(box: Box) -> None:
    mine = box.home / ".local/bin/agent-top"
    mine.parent.mkdir(parents=True)
    mine.write_text("mine\n", encoding="utf-8")
    assert box.run()[0] == 0
    copies = list((box.home / ".local/state/agent-system").glob("backup-*/**/agent-top"))
    assert [c.read_text(encoding="utf-8") for c in copies] == ["mine\n"]
