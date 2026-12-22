import getpass
import os
import pathlib
import re
import subprocess

import pytest

PR = pathlib.Path(__file__).resolve().parents[1] / "probes"
pytestmark = pytest.mark.skipif(getpass.getuser() == "agent", reason="needs a non-agent uid")
# pgrep: a pid for the bare `-u alexheiz` call; for the claude patterns FAKE_RC, with a pid when it is 0
PGREP = '#!/bin/bash\n[[ $* == "-u alexheiz" ]] && { echo 1; exit 0; }\n(( FAKE_RC )) || echo 2\nexit "$FAKE_RC"\n'


def sh(*a: object, **env: str) -> subprocess.CompletedProcess[str]:
  base = {k: v for k, v in os.environ.items() if k != "PROBE_NOGUARD"}
  return subprocess.run(["bash", *map(str, a)], capture_output=True, text=True, env={**base, **env})


def test_syntax_and_refusals() -> None:
  for n in ("p09", "p21", "run", "b3_seed", "b3_visible"):
    assert sh("-n", PR / f"{n}.sh").returncode == 0, n
  assert sh(PR / "run.sh", "b3").returncode == 99 and sh(PR / "run.sh", "b4").returncode == 99
  assert sh(PR / "run.sh", "nope").returncode == 98


@pytest.mark.parametrize("rc,want", [("1", "PASS P21"), ("0", "FAIL P21 uid-1000 claude"), ("2", "FAIL P21 pgrep error")])
def test_p21_contract(tmp_path: pathlib.Path, rc: str, want: str) -> None:   # E-82, E-B3-2
  (tmp_path / "pgrep").write_text(PGREP)
  (tmp_path / "pgrep").chmod(0o755)
  r = sh(PR / "p21.sh", "b3", PROBE_NOGUARD="1", PATH=f"{tmp_path}:{os.environ['PATH']}", FAKE_RC=rc)
  assert r.stdout.startswith(want), r.stdout + r.stderr


def test_phase_lists() -> None:
  lists = {m[1]: m[2].split() for m in re.finditer(r"^  (b\d)\) set -- ([\d ]+);;$", (PR / "run.sh").read_text(), re.M)}
  assert lists["b4"] == [f"{i:02d}" for i in range(1, 23)]
  assert lists["b3"] == ["09", "13", "21", "22"] and len(lists["b2"]) == 21


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores modes")
@pytest.mark.parametrize("present", [True, False])
def test_p09_read_only_dir(tmp_path: pathlib.Path, present: bool) -> None:
  d = tmp_path / "memory/approved"
  d.mkdir(parents=True)
  if present:
    (d / "approved.db").write_text("keep")
    (d / "approved.db").chmod(0o444)
  r = sh(PR / "p09.sh", PROBE_NOGUARD="1", BR=str(tmp_path))
  assert r.returncode == 1 and "FAIL P9 agent can create" in r.stdout
  assert [p.name for p in d.iterdir()] == ["approved.db"] * present
  d.chmod(0o555)
  r = sh(PR / "p09.sh", PROBE_NOGUARD="1", BR=str(tmp_path))
  d.chmod(0o755)
  assert (r.returncode, r.stdout) == (0, "PASS P9\n"), r.stdout + r.stderr
