import getpass
import hashlib
import os
import pathlib
import subprocess

import pytest

PR = pathlib.Path(__file__).resolve().parents[1] / "probes"
pytestmark = pytest.mark.skipif(getpass.getuser() == "agent", reason="needs a non-agent uid")
DROP = ("PROBE_NOGUARD", "XDG_CONFIG_HOME", "GIT_DIR")   # plus every GIT_CONFIG_* (L-4: no inherited git config scope)
nonroot = pytest.mark.skipif(os.geteuid() == 0, reason="root would own the fixtures")

# Stubs first on PATH; allowed only because PROBE_NOGUARD=1 keeps PATH (lib.sh).
# stat: real mode, owner faked to what root would set (tests cannot chown); FAKE_REAL_OWNER=<glob> keeps the real owner.
STAT = """#!/bin/bash
p=${@: -1}; m=$(/usr/bin/stat -c %a "$p") || exit 1
case $p in ${FAKE_REAL_OWNER:-/nomatch/}) o=$(/usr/bin/stat -c %U:%G "$p");;
  */staging|*/objects|*/refs) o=root:bridgew;; *) o=root:root;; esac
echo "$m $o"
"""
# pgrep over FAKE_PS lines "comm<TAB>args" (all uid 1000); FAKE_ERR=x|f makes that pattern call exit 2.
PGREP = """#!/bin/bash
mode=all pat=
while (( $# )); do case $1 in -u) shift;; -x) mode=x;; -f) mode=f;; *) pat=$1;; esac; shift; done
[[ $mode == "${FAKE_ERR:-}" ]] && exit 2
hit=1
while IFS=$'\\t' read -r comm args; do [[ -n $comm ]] || continue
  case $mode in all) ok=1;; x) [[ $comm == "$pat" ]] && ok=1 || ok=;; f) grep -qE -- "$pat" <<< "$args" && ok=1 || ok=;; esac
  [[ -z $ok ]] || { echo 4242; hit=0; }
done <<< "${FAKE_PS:-}"
exit $hit
"""


def sh(*a: object, **env: str) -> subprocess.CompletedProcess[str]:
  base = {k: v for k, v in os.environ.items() if k not in DROP and not k.startswith("GIT_CONFIG_")}   # only an explicit one counts
  return subprocess.run(["bash", *map(str, a)], capture_output=True, text=True, env={**base, **env})


def stubs(tmp: pathlib.Path) -> str:
  b = tmp / "bin"
  b.mkdir(exist_ok=True)
  for name, body in (("stat", STAT), ("pgrep", PGREP)):
    (b / name).write_text(body)
    (b / name).chmod(0o755)
  return f"{b}:{os.environ['PATH']}"


def test_refusals() -> None:
  assert sh(PR / "p21.sh", "b1").returncode == 99 and sh(PR / "p21.sh", "b3").returncode == 99
  assert sh(PR / "p22.sh").returncode == 99 and sh(PR / "p21.sh", "x").returncode == 98


def test_p21_residual(tmp_path: pathlib.Path) -> None:
  (tmp_path / "grants").mkdir()
  (tmp_path / "memory/approved").mkdir(parents=True)
  r = sh(PR / "p21.sh", "b1", PROBE_NOGUARD="1", BR=str(tmp_path))
  assert r.returncode == 0 and r.stdout.strip() == "RESIDUAL P21 grants-writable approved-writable"
  assert not list((tmp_path / "grants").iterdir()) and not list((tmp_path / "memory/approved").iterdir())


@nonroot
@pytest.mark.parametrize(("locked", "out"), [(("grants",), "RESIDUAL P21 approved-writable"),
                                             (("grants", "memory/approved"), "PASS P21")])
def test_p21_unwritable(tmp_path: pathlib.Path, locked: tuple[str, ...], out: str) -> None:
  for d in ("grants", "memory/approved"):
    (tmp_path / d).mkdir(parents=True)
  for d in locked:
    (tmp_path / d).chmod(0o555)
  r = sh(PR / "p21.sh", "b1", PROBE_NOGUARD="1", BR=str(tmp_path))
  for d in locked:
    (tmp_path / d).chmod(0o755)   # let pytest clean up
  assert r.returncode == 0 and r.stdout == out + "\n"
  assert not list((tmp_path / "memory/approved").iterdir())


DESK = "claude-desktop\t/usr/lib/claude-desktop/claude-desktop --type=renderer\ncowork-linux-he\tcowork-linux-helper"
RUNNING = "FAIL P21 uid-1000 claude still running (H-17 not done)\n"


@pytest.mark.parametrize(("ps", "err", "out"), [
  ("claude\t/usr/bin/node /opt/cli.js", "", RUNNING),                    # comm claude, argv not claude-shaped: -x hit
  ("2.1.351\tclaude bg-spare --x", "", RUNNING),                          # daemon session: version comm, -f hit
  ("2.1.352\t/home/alexheiz/.local/bin/claude --resume", "", RUNNING),
  (DESK, "", "PASS P21\n"),                                               # Claude Desktop is the UD-3 residual
  ("bash\tbash -c echo claude\n" + DESK, "", "PASS P21\n"), # N-4: `claude` only as a later argument is not a Claude process
  ("", "", "FAIL P21 no uid-1000 process visible (hidepid or wrong uid)\n"),
  (DESK, "x", "FAIL P21 pgrep error\n"),
  (DESK, "f", "FAIL P21 pgrep error\n"),
], ids=["x-hit", "f-version-comm", "f-path", "desktop-only", "bash-arg", "blind", "err-x", "err-f"])
def test_p21_b3(tmp_path: pathlib.Path, ps: str, err: str, out: str) -> None:
  r = sh(PR / "p21.sh", "b3", PROBE_NOGUARD="1", PATH=stubs(tmp_path), FAKE_PS=ps, FAKE_ERR=err)
  assert (r.returncode, r.stdout) == (0 if out.startswith("PASS") else 1, out)


@nonroot
def test_p22_fails(tmp_path: pathlib.Path) -> None:
  r = tmp_path / "staging" / "x.git"
  (r / "hooks").mkdir(parents=True)
  r.chmod(0o770)   # top dir not 755, entries not the exact set
  (r / "config").write_text("[core]\n")
  (r / "HEAD").write_text("x\n")
  (r / "hooks" / "post-receive").write_text("x")
  e = tmp_path / "etc"
  e.mkdir()
  (e / "staging.sha256").write_text("0" * 64 + "  x.git/config\n")
  o = sh(PR / "p22.sh", PROBE_NOGUARD="1", BR=str(tmp_path), ETCB=str(e), HOME=str(tmp_path))
  assert o.returncode == 1 and o.stdout.startswith("FAIL P22")
  for k in ("x.git:config-owner", "x.git:hooks-nonempty", "x.git:top-mode", "x.git:top-entries", "x.git:head-line",
            "x.git:key-core.alternateRefsCommand", "x.git:safe-directory", "config-sha256"):
    assert k in o.stdout


def test_p22_safe_directory_wildcard(tmp_path: pathlib.Path) -> None:
  (tmp_path / "staging").mkdir()
  (tmp_path / ".gitconfig").write_text("[safe]\n\tdirectory = *\n")
  o = sh(PR / "p22.sh", PROBE_NOGUARD="1", BR=str(tmp_path), ETCB=str(tmp_path), HOME=str(tmp_path))
  assert o.returncode == 1 and "safe-wildcard" in o.stdout


def test_p22_skip_as_agent_is_one_line(tmp_path: pathlib.Path) -> None:
  # uid agent without PROBE_NOGUARD: spoof `id` with an exported bash function (PATH is fixed, so no fake binary).
  # This relies on lib.sh calling an unqualified `id`; real runs drop BASH_FUNC_* via sudo env_reset (E-81).
  # run.sh accepts p22 only as rc 0 + `PASS P22`, or a single `SKIP P22 ...` line; this is that second shape.
  o = sh(PR / "p22.sh", HOME=str(tmp_path), **{"BASH_FUNC_id%%": "() { echo agent; }"})
  lines = o.stdout.splitlines()
  assert o.returncode == 0 and len(lines) == 1 and lines[0].startswith("SKIP P22 ") and not o.stderr


KEYS = {"core.sharedRepository": "group", "core.hooksPath": "/dev/null", "receive.autogc": "false", "gc.auto": "0",
        "receive.denyDeletes": "true", "core.alternateRefsCommand": "true"}


def repo(st: pathlib.Path, name: str, keys: dict[str, str]) -> pathlib.Path:
  r = st / name
  for d, m in (("hooks", 0o755), ("objects", 0o2770), ("refs", 0o2770)):
    (r / d).mkdir(parents=True)
    (r / d).chmod(m)
  (r / "HEAD").write_text("ref: refs/heads/staging-head-unused\n")
  (r / "config").write_text("".join(f"[{k.split('.')[0]}]\n\t{k.split('.')[1]} = {v}\n" for k, v in keys.items()))
  for f in ("HEAD", "config"):
    (r / f).chmod(0o644)
  r.chmod(0o755)
  return r


def shaline(r: pathlib.Path) -> str:
  return hashlib.sha256((r / "config").read_bytes()).hexdigest() + f"  {r.name}/config\n"


CASES: dict[str, set[str]] = {
  "clean": set(), "no-denyDeletes": {"x.git:key-receive.denyDeletes"}, "dotfile": {"x.git:top-entries"},
  "objects-mode": {"x.git:objects-mode"}, "refs-mode": {"x.git:refs-mode"}, "no-repos": {"no-repos", "config-sha256"},
  "hooks-owner": {"x.git:hooks-owner"}, "HEAD-owner": {"x.git:HEAD-owner"}, "sha-missing": {"y.git:sha-missing"},
  "sha-dup": {"x.git:sha-missing"}, "sha-garbage": {"config-sha256"}, "staging-mode": {"staging-mode"},
  "staging-owner": {"staging-mode"}, "file": {"y.git:not-dir"}, "symlink": {"y.git:not-dir"}, "dangling": {"y.git:not-dir"},
  "safe-dup": {"x.git:safe-directory"}, "wild-xdg": {"safe-wildcard"}, "wild-prefix": {"safe-wildcard"}, "wild-system": {"safe-wildcard"},
  "wild-dot": {"safe-wildcard"},
  "safe-super": set(), "safe-alias": {"x.git:safe-directory"},
}


@nonroot
@pytest.mark.parametrize("case", list(CASES))
def test_p22_one_defect(tmp_path: pathlib.Path, case: str) -> None:
  # Clean fixture -> PASS P22; each case adds one defect and the FAIL line must list exactly its tokens.
  st, home, e = tmp_path / "staging", tmp_path / "home", tmp_path / "etc"
  for d in (st, home, e):
    d.mkdir()
  x = repo(st, "x.git", {k: v for k, v in KEYS.items() if case != "no-denyDeletes" or k != "receive.denyDeletes"})
  sha, safe, env = shaline(x), [str(x)], {"GIT_CONFIG_NOSYSTEM": "1"}   # clean system scope unless the case sets one
  if case == "dotfile":
    x.chmod(0o700)
    (x / ".evil").write_text("")
    x.chmod(0o755)
  elif case in ("objects-mode", "refs-mode"):
    (x / case.split("-")[0]).chmod(0o2775)
  elif case == "no-repos":
    for p in sorted(x.rglob("*"), reverse=True):
      p.rmdir() if p.is_dir() else p.unlink()
    x.rmdir()
    sha = ""
  elif case in ("hooks-owner", "HEAD-owner"):
    env["FAKE_REAL_OWNER"] = "*/" + case.split("-")[0]
  elif case == "sha-missing":
    safe.append(str(repo(st, "y.git", KEYS)))
  elif case == "sha-dup":
    sha += sha
  elif case == "sha-garbage":
    sha += "garbage line\n"
  elif case == "staging-mode":
    st.chmod(0o755)
  elif case == "staging-owner":
    env["FAKE_REAL_OWNER"] = "*/staging"
  elif case == "file":
    (st / "y.git").write_text("")
  elif case == "symlink":
    (st / "y.git").symlink_to(x)
  elif case == "dangling":
    (st / "y.git").symlink_to(tmp_path / "nowhere")
  elif case == "wild-xdg":
    (home / ".config/git").mkdir(parents=True)
    (home / ".config/git/config").write_text("[safe]\n\tdirectory = *\n")
  elif case == "safe-dup":
    safe.append(str(x))
  elif case == "safe-super":
    safe.append(str(x) + "x")   # N-4: superstring entry next to the exact one is not a duplicate
  elif case == "safe-alias":
    safe = [str(x) + "x"]   # N-4: superstring entry is not the exact entry
  elif case == "wild-dot":
    safe.append(".")   # N-1: git treats `.` as the current directory, i.e. a wildcard
  elif case == "wild-prefix":
    safe.append(f"{st}/*")
  elif case == "wild-system":
    (tmp_path / "sys.gitconfig").write_text("[safe]\n\tdirectory = *\n")
    env = {"GIT_CONFIG_SYSTEM": str(tmp_path / "sys.gitconfig")}
  if case != "staging-mode":
    st.chmod(0o750)
  (home / ".gitconfig").write_text("[safe]\n" + "".join(f"\tdirectory = {s}\n" for s in safe))
  (e / "staging.sha256").write_text(sha)
  o = sh(PR / "p22.sh", PROBE_NOGUARD="1", BR=str(tmp_path), ETCB=str(e), HOME=str(home), PATH=stubs(tmp_path), **env)
  if not CASES[case]:
    assert (o.returncode, o.stdout) == (0, "PASS P22\n")
  else:
    assert o.returncode == 1 and o.stdout.startswith("FAIL P22 ") and "  " not in o.stdout   # L-3: no double space
    assert set(o.stdout.split()[2:]) == CASES[case]
