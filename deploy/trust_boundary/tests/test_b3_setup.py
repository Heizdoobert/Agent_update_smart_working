import json
import os
import pathlib
import re
import shutil
import subprocess

import pytest

REPO = pathlib.Path(__file__).resolve().parents[3]
B3 = "deploy/trust_boundary/b3"
MJ = "etc/agent-claude-code/managed-mcp.json"
PB = "var/lib/agent-bridge/probes"
AM = "opt/agent-bridge/agent_memory"
pytestmark = pytest.mark.skipif(os.geteuid() == 0, reason="B3_ROOT is refused as root")


@pytest.fixture
def root(tmp_path: pathlib.Path) -> pathlib.Path:   # tmp/s = staged tree, tmp/r = B3_ROOT with a B2-like host
  for d in ("deploy/trust_boundary/b3", "deploy/trust_boundary/probes", "agent_system/memory"):
    shutil.copytree(REPO / d, tmp_path / "s" / d)
  r = tmp_path / "r"
  (r / MJ).parent.mkdir(parents=True)
  (r / MJ).write_text(json.dumps({"mcpServers": {"agent-bridge": {"command": "x"}}}, indent=2) + "\n")
  (r / PB).mkdir(parents=True)
  (r / PB / "lib.sh").write_text("keep")
  return r


def run(root: pathlib.Path, script: str, *a: str, yes: str = "1", **env: str) -> subprocess.CompletedProcess[str]:
  return subprocess.run(["bash", str(root.parent / "s" / B3 / f"{script}.sh"), *a], capture_output=True, text=True,
                        env={"PATH": os.environ["PATH"], "B3_ROOT": str(root), "B3_ASSUME_YES": yes, **env})


def files(root: pathlib.Path) -> set[str]:
  return {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()}


def servers(root: pathlib.Path) -> dict[str, object]:
  out: dict[str, object] = json.loads((root / MJ).read_text())["mcpServers"]
  return out


def test_syntax_and_rollback_header() -> None:
  for s in ("b3_setup", "b3_undo"):
    p = REPO / B3 / f"{s}.sh"
    assert subprocess.run(["bash", "-n", str(p)]).returncode == 0
    assert len(re.findall(r"^# ## Rollback", p.read_text(), re.M)) == 1


def test_default_is_dry_run(root: pathlib.Path) -> None:
  before = files(root)
  r = run(root, "b3_setup")
  assert r.returncode == 0, r.stderr
  for step in ("server", "mcp", "probes"):
    assert f"\nwould: {step}: " in r.stdout
  assert files(root) == before and not (root / "opt").exists()
  m = re.search(r"^would: mcp: read (.*)$", r.stdout, re.M)
  assert m
  lines = pathlib.Path(m[1]).read_text().splitlines()[3:]
  removed, added = [x for x in lines if x[0] == "-"], [x for x in lines if x[0] == "+"]
  shutil.rmtree(pathlib.Path(m[1]).parent)
  assert not removed and '+    "agent-memory": {' in added


def test_apply_twice_then_undo(root: pathlib.Path) -> None:
  before = files(root)
  r = run(root, "b3_setup", "--apply")
  assert r.returncode == 0, r.stderr
  assert set(servers(root)) == {"agent-bridge", "agent-memory"}
  mem = root / AM / "agent_system/memory"
  assert {p.name for p in mem.iterdir()} == {"__init__.py", "learn_gate.py", "inbox.py", "approved.py", "mcp_server.py"}
  assert (mem / "__init__.py").read_text() == "" == (mem.parent / "__init__.py").read_text()
  installed = files(root) - before - {f"{MJ}.b3bak"}
  assert installed and not [f for f in installed if (root / f).stat().st_mode & 0o022]
  assert (root / PB / "run.sh").stat().st_mode & 0o777 == 0o755
  r = run(root, "b3_setup", "--apply")
  assert r.returncode == 0 and not [x for x in r.stdout.splitlines() if not re.match(r"ok:|mode:|== step", x)], r.stdout
  r = run(root, "b3_undo")
  assert r.returncode == 0 and set(servers(root)) == {"agent-bridge", "agent-memory"}
  shutil.rmtree(pathlib.Path(r.stdout.split("would: mcp: read ")[1].split("\n")[0]).parent)
  r = run(root, "b3_undo", "--apply")
  assert r.returncode == 0, r.stderr
  assert set(servers(root)) == {"agent-bridge"} and not (root / AM).exists()
  assert files(root) - before == {f"{MJ}.b3bak", f"{PB}/p09.sh", f"{PB}/p21.sh", f"{PB}/run.sh"}


def test_refused_diff_changes_nothing(root: pathlib.Path) -> None:
  before = (root / MJ).read_text()
  r = run(root, "b3_setup", "--apply", "--only", "mcp", yes="0")
  assert r.returncode == 3 and (root / MJ).read_text() == before
  shutil.rmtree(pathlib.Path(r.stdout.split("do: mcp: read ")[1].split("\n")[0]).parent)


def test_refusals(root: pathlib.Path) -> None:
  assert run(root, "b3_setup", "--only", "x").returncode == 2
  for script in ("b3_setup", "b3_undo"):   # no B3_ROOT: not a /root/stage-* copy, not root
    assert run(root, script, "--apply", B3_ROOT="").returncode == 2
  (root / MJ).unlink()
  r = run(root, "b3_setup", "--only", "mcp")
  assert r.returncode == 1 and "FAIL: managed-mcp.json missing" in r.stdout
