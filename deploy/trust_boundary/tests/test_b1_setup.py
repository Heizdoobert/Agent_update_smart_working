import grp
import os
import pathlib
import pwd
import re
import shlex
import shutil
import subprocess

import pytest

SRC = pathlib.Path(__file__).resolve().parents[1]
STEPS = "users bridgew home700 bridge staging etcdirs redis-acl nft probes".split()


@pytest.fixture
def tb(tmp_path: pathlib.Path) -> pathlib.Path:
  for d in ("b1", "policy", "probes"):
    shutil.copytree(SRC / d, tmp_path / d)
  (tmp_path / "b1" / "nft_ports.txt").write_text("5037\n80\n12154\n")
  (tmp_path / "b1" / "inventory_ports.txt").write_text("53\n80\n5037\n6379\n12154\n")
  return tmp_path


FXACC = 'info: rule: meta skuid "flowexec" ct state new ip daddr 127.0.0.53 tcp dport 53 accept'   # DEC-3
FXREJ = 'info: rule: meta skuid "flowexec" ct state new fib daddr type local meta l4proto tcp reject with tcp reset'
AGU = 'info: rule: meta skuid "agent" ct state new ip daddr 127.0.0.53 udp dport 53 accept'   # F1
AGUR = 'info: rule: meta skuid "agent" ct state new fib daddr type local meta l4proto udp reject'
FXU = 'info: rule: meta skuid "flowexec" ct state new ip daddr 127.0.0.53 udp dport 53 accept'
FXUR = 'info: rule: meta skuid "flowexec" ct state new fib daddr type local meta l4proto udp reject'
AGR = 'info: rule: meta skuid "agent" ct state new fib daddr type local meta l4proto tcp reject with tcp reset'


def hermetic(tb: pathlib.Path) -> dict[str, str]:   # every host path the scripts read from the env; real ones exist since UA-4
  return {"BR": str(tb / "nobr"), "FXH": str(tb / "nofxh"), "PASSF": str(tb / "nopass"),
          "NFTCONF": str(tb / "nonft.conf"), "NFTUNIT": str(tb / "nonft.service")}


def run(tb: pathlib.Path, script: str, *a: str, **env: str) -> subprocess.CompletedProcess[str]:
  return subprocess.run(["bash", str(tb / "b1" / script), *a], capture_output=True, text=True,
                        env={**os.environ, **hermetic(tb), **env})


def test_dry_run_and_steps(tb: pathlib.Path) -> None:
  for script in ("b1_setup.sh", "b1_undo.sh"):
    r = run(tb, script)                                   # no flag = dry-run
    assert r.returncode == 0 and "mode: dry-run" in r.stdout and not re.search(r"^do:", r.stdout, re.M)
    seen = False                                          # F-10: no ok: after a would: inside one step
    for ln in r.stdout.splitlines():
      assert re.match(r"(mode: |== step |ok: |would: |info: )", ln)
      if ln.startswith(("== step", "ok: summary")):
        seen = False
      elif ln.startswith("would:"):
        seen = True
      elif ln.startswith("ok:"):
        assert not seen, ln
    for s in STEPS:
      o = run(tb, script, "--only", s)
      assert o.returncode == 0 and f"== step {s} ==" in o.stdout and o.stdout.count("== step") == 1
    assert run(tb, script, "--only", "nope").returncode == 2
    assert "## Rollback" in (tb / "b1" / script).read_text()


def test_undo_refuses_data(tb: pathlib.Path, tmp_path: pathlib.Path) -> None:
  d = tmp_path / "br"
  (d / "grants").mkdir(parents=True)
  (d / "grants" / "g1").write_text("x")
  r = run(tb, "b1_undo.sh", "--only", "bridge", BR=str(d))
  assert r.returncode == 1 and "refusing" in r.stderr


@pytest.mark.skipif(os.geteuid() == 0, reason="needs a non-root uid")
def test_apply_needs_root(tb: pathlib.Path) -> None:
  r = run(tb, "b1_setup.sh", "--apply")
  assert r.returncode == 1 and "must run as root" in r.stderr


def test_step_order(tb: pathlib.Path) -> None:           # undo runs the steps in reverse; /etc/claude-code is left to UA-2
  for script, want in (("b1_setup.sh", STEPS), ("b1_undo.sh", STEPS[::-1])):
    r = run(tb, script, "--dry-run")
    assert r.returncode == 0 and re.findall(r"^== step (\S+) ==$", r.stdout, re.M) == want
    assert r.stdout.splitlines()[-1] == "ok: summary changes=0"
  assert "/etc/claude-code" not in run(tb, "b1_undo.sh").stdout


@pytest.mark.parametrize("plant", ["approved", "fxh"])
def test_undo_refuses_other_data(tb: pathlib.Path, tmp_path: pathlib.Path, plant: str) -> None:
  br, fxh = tmp_path / "br", tmp_path / "fxh"
  (br / "memory" / "approved").mkdir(parents=True)
  fxh.mkdir()
  (br / "memory" / "approved" / "approved.db" if plant == "approved" else fxh / "f").write_text("x")
  for step in ("bridge", "users"):                       # guard_data runs in dry-run too (F-10)
    r = run(tb, "b1_undo.sh", "--only", step, BR=str(br), FXH=str(fxh))
    assert r.returncode == 1 and "refusing" in r.stderr and "would: rm" not in r.stdout


def test_etcdirs_sources_from_own_path(tb: pathlib.Path) -> None:   # G13: the staged copy, never $W or ~; E-76: explicit modes
  (tb / "b1" / "agent-claude").write_text((tb / "b1" / "agent-claude").read_text() + "# t\n")
  (tb / "policy" / "agent" / "zz_t.json").write_text("{}\n")
  r = run(tb, "b1_setup.sh", "--only", "etcdirs")
  assert r.returncode == 0, r.stderr
  assert f"would: install -D -m 755 -o root -g root {tb}/b1/agent-claude /usr/local/bin/agent-claude" in r.stdout
  assert f"would: install -D -m 755 -o root -g root {tb}/b1/claude /opt/claude-code/claude" in r.stdout
  assert f"would: install -D -m 644 -o root -g root {tb}/policy/agent/zz_t.json /etc/agent-claude-code/zz_t.json" in r.stdout
  assert str(SRC) not in r.stdout


def owner(p: pathlib.Path) -> str:
  st = p.stat()
  return f"{pwd.getpwuid(st.st_uid).pw_name}:{grp.getgrgid(st.st_gid).gr_name}"


def test_bridge_dry_run_ok_and_no_writes(tb: pathlib.Path, tmp_path: pathlib.Path) -> None:
  br = tmp_path / "br"
  (br / "memory" / "approved").mkdir(parents=True)
  (br / "memory" / "approved").chmod(0o755)
  if owner(br / "memory" / "approved") != "alexheiz:alexheiz":
    pytest.skip("needs uid alexheiz (H) so one bridge dir already matches")
  before = sorted(br.rglob("*"))
  r = run(tb, "b1_setup.sh", "--only", "bridge", BR=str(br))
  assert r.returncode == 0 and f"would: chown root:root {br}" in r.stdout
  assert [ln for ln in r.stdout.splitlines() if ln.startswith("ok:")] == ["ok: summary changes=0"]   # F-10
  assert sorted(br.rglob("*")) == before
  gone = tmp_path / "gone"
  u = run(tb, "b1_undo.sh", "--only", "bridge", BR=str(gone), FXH=str(tmp_path / "nofxh"))
  assert u.returncode == 0 and f"ok: absent {gone}" in u.stdout


def test_bridge_modes(tb: pathlib.Path, tmp_path: pathlib.Path) -> None:   # F-1/E-22 grants, G14/E-65 staging
  br = tmp_path / "nobr"
  out = run(tb, "b1_setup.sh", "--only", "bridge", BR=str(br)).stdout
  b = re.escape(str(br))
  own = {p: o for o, p in re.findall(rf"^would: chown (\S+) {b}/?(\S*)$", out, re.M)}
  mode = {p: m for m, p in re.findall(rf"^would: chmod (\d+) {b}/?(\S*)$", out, re.M)}
  want = {"": "755 root:root", "plans": "755 agent:agent", "grants": "750 alexheiz:flowexec", "staging": "750 root:bridgew",
          "checkouts": "755 flowexec:flowexec", "reports": "755 flowexec:flowexec", "memory": "755 root:root",
          "memory/inbox": "755 agent:agent", "memory/approved": "755 alexheiz:alexheiz", "probes": "755 root:root"}
  assert {p: f"{mode[p]} {own[p]}" for p in own} == want


def test_core_lines_pinned(tb: pathlib.Path) -> None:   # M2: these steps print only live-state would: lines, so pin the text
  s = (tb / "b1" / "b1_setup.sh").read_text()
  for ln in ("run useradd --create-home --home-dir /home/agent --shell /bin/bash --user-group agent",
             "run useradd --system --no-create-home --home-dir /var/lib/flowexec --shell /usr/sbin/nologin --user-group flowexec",
             "mkd 700 agent:agent /home/agent", "mkd 700 flowexec:flowexec /var/lib/flowexec",
             '"$(id -nG agent)" == agent ]] || die', 'for u in flowexec "$H"; do', 'run chmod 700 "/home/$H"',
             '[[ -z "$(ls -A /etc/claude-code 2>/dev/null)" ]] || die', "-f $B1/claude ]] || {"):
    assert ln in s, ln
  assert "bridgew agent" not in s and not re.search(r"usermod.*\bagent\b", s)   # G14: agent never joins bridgew
  assert s.index("ls -A /etc/claude-code") < s.index("mkd 755 root:root /etc/claude-code")   # L1: check before chown/chmod
  u = (tb / "b1" / "b1_undo.sh").read_text()
  for ln in ("for p in /usr/local/bin/agent-claude /opt/claude-code /etc/agent-claude-code /etc/flowexec; do",
             'run chmod 750 "/home/$H"'):
    assert ln in u, ln


def test_root_guards_pinned(tb: pathlib.Path) -> None:   # M1, M3, L5, L8: root-only branches a uid-1000 test cannot run
  lib = (tb / "b1" / "lib.sh").read_text()
  for ln in ("(( EUID != 0 )) || [[ ${BR:-/var/lib/agent-bridge} == /var/lib/agent-bridge"
             " && ${FXH:-/var/lib/flowexec} == /var/lib/flowexec ]] || die",
             "^/root/stage-[0-9a-f]{40}/deploy/trust_boundary/b1$", 'stat -c %U:%a -- "${B1%/deploy/*}"', "== root:700",
             "rm -r --one-file-system --"):
    assert ln in lib, ln
  for script in ("b1_setup.sh", "b1_undo.sh"):
    assert 'B1=$(CDPATH= cd -P -- "$(dirname -- "$0")" >/dev/null && pwd -P)' in (tb / "b1" / script).read_text()


@pytest.mark.skipif(os.geteuid() == 0, reason="needs a non-root uid")
def test_apply_needs_stage(tb: pathlib.Path) -> None:   # M3: --apply from any path but /root/stage-<40hex> fails, next to the root check
  for script in ("b1_setup.sh", "b1_undo.sh"):
    r = run(tb, script, "--apply", "--only", "home700")
    assert r.returncode == 1 and "must run as root" in r.stderr and "not the staged copy" in r.stderr, r.stderr
    assert "mode:" not in r.stdout


def test_only_needs_value(tb: pathlib.Path) -> None:    # L7: bad usage exits 2
  for script in ("b1_setup.sh", "b1_undo.sh"):
    for a in (["--only"], ["--only", ""]):
      r = run(tb, script, *a)
      assert r.returncode == 2 and "usage:" in r.stderr, (a, r.stderr)


def test_cdpath_ignored(tb: pathlib.Path, tmp_path: pathlib.Path) -> None:   # L8: a relative $0 resolves to the script's own dir
  (tmp_path / "decoy" / "b1").mkdir(parents=True)
  r = subprocess.run(["bash", "b1/b1_setup.sh", "--only", "etcdirs"], cwd=tb, capture_output=True, text=True,
                     env={**os.environ, **hermetic(tb), "CDPATH": str(tmp_path / "decoy")})
  assert r.returncode == 0 and f"{tb.resolve()}/b1/claude " in r.stdout, r.stderr


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any dir")
@pytest.mark.parametrize(("blind", "mode"), [("grants", 0), ("fxh", 0), ("fxh", 0o300), ("grants", 0o600),
                                             ("memory", 0), ("memory", 0o600), ("memory/approved", 0), ("memory/approved", 0o600)])
def test_undo_blind_dir_fails_closed(tb: pathlib.Path, tmp_path: pathlib.Path, blind: str, mode: int) -> None:   # L4, R2-3
  br, fxh = tmp_path / "br", tmp_path / "fxh"
  (br / "grants").mkdir(parents=True)
  (br / "memory" / "approved").mkdir(parents=True)
  (br / "memory" / "approved" / "approved.db").write_text("x")   # a blind dir hides this from [[ -e ]]: must fail closed, not open
  fxh.mkdir()
  d = fxh if blind == "fxh" else br / blind
  d.chmod(mode)                                          # 0o300: no read, 0o600: no search
  try:
    r = run(tb, "b1_undo.sh", "--only", "bridge", BR=str(br), FXH=str(fxh))
  finally:
    d.chmod(0o700)
  assert r.returncode == 1 and f"cannot inspect {d}" in r.stderr and "would: rm" not in r.stdout, r.stderr


def test_undo_names_unguarded_loss(tb: pathlib.Path, tmp_path: pathlib.Path) -> None:   # L5: the dry-run reader sees what goes
  br = tmp_path / "br"
  br.mkdir()
  r = run(tb, "b1_undo.sh", "--only", "bridge", BR=str(br), FXH=str(tmp_path / "nofxh"))
  info = [ln for ln in r.stdout.splitlines() if ln.startswith("info:")]
  assert r.returncode == 0 and len(info) == 1, r.stdout
  assert "memory/inbox" in info[0] and "/home/agent" not in info[0] and f"would: rm -r --one-file-system -- {br}" in r.stdout


STAGE = "/root/stage-" + "a" * 40 + "/deploy/trust_boundary/b1"


@pytest.mark.parametrize(("b1", "st", "refused"), [
  (STAGE, "root:700", False), (STAGE, "alexheiz:700", True), (STAGE, "root:755", True),
  ("/home/x/deploy/trust_boundary/b1", "root:700", True), (STAGE + "/x", "root:700", True),
  ("/root/stage-" + "a" * 39 + "/deploy/trust_boundary/b1", "root:700", True)])
def test_stage_check_logic(tb: pathlib.Path, b1: str, st: str, refused: bool) -> None:   # R2-2: run the regex/stat branch, stat stubbed
  r = subprocess.run(["bash", "-c", 'B1=$1; . "$2"; ST=$3; stat() { echo "$ST"; }; parse_args --apply', "_", b1,
                      str(tb / "b1" / "lib.sh"), st], capture_output=True, text=True)
  assert r.returncode == 1 and ("not the staged copy" in r.stderr) == refused, r.stderr


def test_lib_path_value(tb: pathlib.Path) -> None:   # R2-1/R2-4: the PATH lib.sh really sets (docker lives in /usr/local/bin)
  r = subprocess.run([shutil.which("bash") or "bash", "-c", '. "$1"; echo "$PATH"', "_", str(tb / "b1" / "lib.sh")],
                     capture_output=True, text=True, env={**os.environ, "PATH": "/nonexistent"})
  assert r.returncode == 0 and r.stdout.strip() == "/usr/sbin:/usr/bin:/sbin:/bin:/usr/local/bin", r.stderr


def test_staging_layout(tb: pathlib.Path) -> None:   # G14, UD-1 (E-58, E-65): the superseded 3770 design must be absent
  s = (tb / "b1" / "b1_setup.sh").read_text()
  assert "safe.directory" not in s and "3770" not in s
  for ln in ("receive.denyDeletes=true", "HEAD config hooks objects refs", "--initial-branch=staging-head-unused",
             "ref: refs/heads/staging-head-unused", "core.alternateRefsCommand=true"):
    assert ln in s, ln
  assert "--initial-branch=main" not in s
  assert 'TOP="HEAD config hooks objects refs"' in s   # the exact top-level set; P22 asserts the same
  assert "SHAF=/etc/agent-bridge/staging.sha256" in (tb / "b1" / "lib.sh").read_text()   # fixed, never from the env
  u = (tb / "b1" / "b1_undo.sh").read_text()
  assert 'rmx "$BR/staging/$n.git"' in u and 'rmx "$SHAF"' in u


KEYS = ("core.sharedRepository=group", "core.hooksPath=/dev/null", "receive.autogc=false", "gc.auto=0",
        "receive.denyDeletes=true", "core.alternateRefsCommand=true")


def test_staging_dry_run_fix(tb: pathlib.Path, tmp_path: pathlib.Path) -> None:   # the whole fix path, as would: lines
  br = tmp_path / "nobr"
  r = run(tb, "b1_setup.sh", "--only", "staging", BR=str(br))
  assert r.returncode == 0 and not re.search(r"^do:", r.stdout, re.M), r.stderr
  assert not br.exists()                                 # dry-run never writes
  out = r.stdout.splitlines()
  for n in ("Agent_system", "Close_workflow"):
    p = f"{br}/staging/{n}.git"
    want = [f"git init -q --bare --initial-branch=staging-head-unused --shared=group --template= {p}",
            f"chown root:root {p}", f"chmod 00755 {p}",   # 00755: a plain 755 keeps the setgid bit git init sets (2755)
            f"find {p} -mindepth 1 -maxdepth 1 -type l -exec rm -f -- {{}} +",   # L1: a link at HEAD/config/hooks/objects/refs
            f"find {p} -mindepth 1 -maxdepth 1 ! -name HEAD ! -name config ! -name hooks ! -name objects ! -name refs"
            " -exec rm -rf --one-file-system -- {} +",
            f"install -d -m 755 -o root -g root {p}/hooks", f"find {p}/hooks -mindepth 1 -delete",
            f"rebuild_config {p}",   # L2: a fresh config replaces the old one, then the sha is pinned
            f"sh -c printf 'ref: refs/heads/staging-head-unused\\n' > \"$1\" sh {p}/HEAD",
            f"chown root:root {p}/config {p}/HEAD", f"chmod 644 {p}/config {p}/HEAD",
            f"chmod -R g+rwX,o-rwx {p}/objects {p}/refs", f"find {p}/objects {p}/refs -type d -exec chmod 2770 {{}} +",
            f"chown -R root:bridgew {p}/objects {p}/refs"]   # M3: recursion while root-only, chown last
    got = [ln[len("would: "):] for ln in out if ln.startswith("would: ") and f"{p}" in ln]
    assert got == want, got
  assert "would: write /etc/agent-bridge/staging.sha256" in out
  assert [ln for ln in out if ln.startswith("ok:")] == ["ok: summary changes=0"]


M = {"top": "755 root:root", "objects": "2770 root:bridgew", "refs": "2770 root:bridgew",
     "config": "644 root:root", "HEAD": "644 root:root", "hooks": "755 root:root"}
DEFECTS = {"clean": {}, "top-setgid": {"top": "2755 root:root"}, "top-group": {"top": "755 root:bridgew"},
           "objects-2775": {"objects": "2775 root:bridgew"}, "refs-owner": {"refs": "2770 root:root"},
           "config-664": {"config": "664 root:root"}, "head-owner": {"HEAD": "644 alexheiz:root"},
           "hooks-group": {"hooks": "755 root:bridgew"}, "commondir": {}, "hook-file": {}, "head-main": {},
           "sha-missing": {}, "sha-stale": {}, "sha-extra": {}, **{f"no-{k.split('=')[0]}": {} for k in KEYS}}


@pytest.mark.parametrize("case", DEFECTS)
def test_staging_ok_logic(tb: pathlib.Path, tmp_path: pathlib.Path, case: str) -> None:   # meta stubbed (root owners)
  st = tmp_path / "staging"
  r = st / "A.git"
  subprocess.run(["git", "init", "-q", "--bare", "--initial-branch=staging-head-unused", "--shared=group", "--template=",
                  str(r)], check=True)
  (r / "hooks").mkdir()
  for k in KEYS:
    subprocess.run(["git", "config", "--file", str(r / "config"), *k.split("=")], check=True)
  shaf = tmp_path / "staging.sha256"
  if case == "sha-stale":
    shaf.write_text("0" * 64 + "  A.git/config\n")
  if case.startswith("no-"):
    subprocess.run(["git", "config", "--file", str(r / "config"), "--unset", case[3:]], check=True)
  if case == "commondir":
    (r / "commondir").write_text("/tmp\n")
  if case == "hook-file":
    (r / "hooks" / "post-update").write_text("x")
  if case == "head-main":
    (r / "HEAD").write_text("ref: refs/heads/main\n")
  if case not in ("sha-stale", "sha-missing"):
    shaf.write_text(subprocess.run(["sha256sum", "A.git/config"], cwd=st, capture_output=True, text=True).stdout)
  if case == "sha-extra":   # T5c gap: an extra line must fail the exact check
    shaf.write_text(shaf.read_text() + "0" * 64 + "  B.git/config\n")
  s = (tb / "b1" / "b1_setup.sh").read_text()
  m = re.findall(r"^(?:TOP|CFG)=.*$", s, re.M)
  f = re.search(r"^staging_ok\(\) \{.*?^\}$", s, re.M | re.S)
  assert m and f
  meta = 'meta() { local k=${1##*/}; [[ $1 == "$BR/staging/A.git" ]] && k=top; local v=M_$k; echo "${!v}"; }'
  env = {**os.environ, **{f"M_{k}": v for k, v in {**M, **DEFECTS[case]}.items()}}
  o = subprocess.run(["bash", "-c", f'set -u; BR=$1; SHAF=$2; REPOS=(A); {chr(10).join(m)}\n{meta}\n{f.group(0)}\nstaging_ok A',
                      "_", str(tmp_path), str(shaf)], capture_output=True, text=True, env=env)
  assert (o.returncode == 0) == (case == "clean"), (o.returncode, o.stdout, o.stderr)


def test_staging_undo(tb: pathlib.Path, tmp_path: pathlib.Path) -> None:   # removes the repos (re-push after re-apply), keeps staging/
  br = tmp_path / "br"
  (br / "staging" / "Agent_system.git").mkdir(parents=True)
  r = run(tb, "b1_undo.sh", "--only", "staging", BR=str(br))
  assert r.returncode == 0, r.stderr
  assert f"would: rm -r --one-file-system -- {br}/staging/Agent_system.git" in r.stdout
  assert f"{br}/staging " not in r.stdout + " " and (br / "staging" / "Agent_system.git").is_dir()
  g = run(tb, "b1_undo.sh", "--only", "staging", BR=str(tmp_path / "gone"))
  assert f"ok: absent {tmp_path}/gone/staging/Close_workflow.git" in g.stdout


def test_nft_and_redis(tb: pathlib.Path) -> None:
  out = run(tb, "b1_setup.sh", "--only", "nft").stdout
  for ln in (AGR, AGU, AGUR, FXU, FXUR,
             FXACC, FXREJ, "priority -150", "info: unit: After=nftables.service",
             "info: unit: PartOf=nftables.service", "info: unit: ReloadPropagatedFrom=nftables.service", "info: unit: ExecReload="):
    assert ln in out
  out = run(tb, "b1_setup.sh", "--only", "redis-acl").stdout
  assert "ACL SETUSER agent reset on >*** resetkeys resetchannels -@all" in out
  assert "REDIS_PASSWORD" not in out and "redis.env" not in out
  ra = (tb / "b1" / "redis_acl_apply.sh").read_text()
  assert "GETUSER" not in ra and "set -a" not in ra and "source " not in ra
  assert "^[0-9a-f]{64}$" in ra
  assert "grep -m1 '^REDIS_PASSWORD='" in ra and "ACL DRYRUN agent SET task:p5 1" in ra
  assert "ACL SETUSER agent" in ra and "## Rollback" in ra
  bs = (tb / "b1" / "b1_setup.sh").read_text()
  assert "redis.env" not in bs and "GETUSER" not in bs
  (tb / "b1" / "nft_ports.txt").write_text("")
  r = run(tb, "b1_setup.sh", "--only", "nft")
  assert r.returncode == 1 and "nft_ports.txt" in r.stderr


def test_flowexec_reject_all_local_with_allowlist(tb: pathlib.Path) -> None:   # DEC-3 (N5 spec 4b)
  rules = [ln for ln in run(tb, "b1_setup.sh", "--only", "nft").stdout.splitlines() if "meta skuid" in ln]
  assert len(rules) == 7
  agent = AGR
  assert rules == [AGR, AGU, AGUR, FXACC, FXREJ, FXU, FXUR]   # accept precedes the reject-all, per uid and protocol
  assert FXREJ == agent.replace('"agent"', '"flowexec"')
  assert not any("dport {" in r or "5037" in r or "12154" in r for r in rules)   # nft_ports.txt no longer feeds the rule
  assert "accept" not in agent


def test_udp_reject_all_local_with_dns_allow(tb: pathlib.Path) -> None:   # F1: UDP mirrors TCP, 127.0.0.53 udp/53 accepted first
  rules = [ln for ln in run(tb, "b1_setup.sh", "--only", "nft").stdout.splitlines() if "meta skuid" in ln]
  for acc, rej, tcp in ((AGU, AGUR, AGR), (FXU, FXUR, FXREJ)):
    assert acc in rules and rej in rules and rules.index(acc) < rules.index(rej)
    assert rej == tcp.replace("tcp reject with tcp reset", "udp reject") and "ip daddr 127.0.0.53 udp dport 53 accept" in acc
  assert not any("udp dport 53 accept" in r and "ip daddr 127.0.0.53 udp dport 53 accept" not in r for r in rules)


def test_redis_pass_symlink(tb: pathlib.Path, tmp_path: pathlib.Path) -> None:
  v = tmp_path / "victim"
  v.write_text("keep")
  link = tmp_path / "pass"
  link.symlink_to(v)
  r = run(tb, "b1_setup.sh", "--only", "redis-acl", PASSF=str(link))
  assert r.returncode == 1 and "symlink" in r.stderr and v.read_text() == "keep"
  r = run(tb, "redis_acl_apply.sh", "--dry-run", PASSF=str(tmp_path / "absent"))
  assert r.returncode == 0 and "would: write" in r.stdout


def test_undo_new_steps_and_passf_header(tb: pathlib.Path) -> None:
  u = (tb / "b1" / "b1_undo.sh").read_text()
  assert "STEPS=(probes nft redis-acl etcdirs" in u and "ACL DELUSER agent" in u
  assert "PASSF" in (tb / "b1" / "lib.sh").read_text() and "test override only" in (tb / "b1" / "redis_acl_apply.sh").read_text()


def test_install_tree_removes_stale(tb: pathlib.Path, tmp_path: pathlib.Path) -> None:   # M4
  src, dst = tmp_path / "src", tmp_path / "dst"
  (src / "d").mkdir(parents=True)
  (src / "d" / "keep").write_text("k")
  (dst / "d").mkdir(parents=True)
  (dst / "d" / "stale").write_text("s")
  code = f'B1={tb / "b1"}; . {tb / "b1" / "lib.sh"}; install_tree {src} {dst} 644'
  r = subprocess.run(["bash", "-c", code], capture_output=True, text=True)
  assert r.returncode == 0 and f"would: rm -f -- {dst}/d/stale" in r.stdout, r.stdout + r.stderr
  assert f"rm -f -- {dst}/d/keep" not in r.stdout


def test_only_rejects_multiword_and_claude_hint(tb: pathlib.Path) -> None:   # R2-7, L3
  assert run(tb, "b1_setup.sh", "--only", "users bridgew").returncode == 2
  r = run(tb, "b1_setup.sh", "--only", "etcdirs")
  assert "info: " in r.stdout and "claude missing: UA-4 stages it" in r.stdout


def test_undo_split_info(tb: pathlib.Path) -> None:   # R2-5, L6
  assert "Undo later phases first" in (tb / "b1" / "b1_undo.sh").read_text()
  assert "/home/agent (userdel -r)" in (tb / "b1" / "b1_undo.sh").read_text()


def test_staging_existing_repo_no_recursion(tb: pathlib.Path, tmp_path: pathlib.Path) -> None:   # M3: no root recursion on an old repo
  br = tmp_path / "br"
  (br / "staging" / "Agent_system.git").mkdir(parents=True)
  out = run(tb, "b1_setup.sh", "--only", "staging", BR=str(br)).stdout
  p = f"{br}/staging/Agent_system.git"
  assert f"would: chown root:bridgew {p}/objects {p}/refs" in out and f"would: chmod 2770 {p}/objects {p}/refs" in out
  assert f"{p}/objects {p}/refs -type d" not in out and f"chown -R root:bridgew {p}" not in out


def test_probes_keeps_port_files(tb: pathlib.Path, tmp_path: pathlib.Path) -> None:   # M1: no rm/install churn on a converged tree
  br = tmp_path / "br"
  (br / "probes").mkdir(parents=True)
  for n in ("nft_ports.txt", "inventory_ports.txt"):
    (br / "probes" / n).write_text("1\n")
  (br / "probes" / "stale.sh").write_text("x")
  out = run(tb, "b1_setup.sh", "--only", "probes", BR=str(br)).stdout
  assert f"would: rm -f -- {br}/probes/stale.sh" in out
  assert "rm -f" not in out.replace(f"rm -f -- {br}/probes/stale.sh", "")


def test_secret_and_rule_pins(tb: pathlib.Path) -> None:   # review M2: the secret-handling and rule-shape lines
  def code(f: str) -> str:   # R2-1: pins must hit code, not a trailing comment
    return "\n".join(re.sub(r"(^|\s)#.*$", "", ln) for ln in (tb / "b1" / f).read_text().splitlines())
  ra, bs, bu = code("redis_acl_apply.sh"), code("b1_setup.sh"), code("b1_undo.sh")
  assert "printf 'ACL SETUSER agent reset on >%s resetkeys resetchannels -@all\\n' \"$pw\" | rc" in ra
  assert 'rc() { docker exec -i -e REDISCLI_AUTH flow_redis redis-cli "$@"; }' in ra
  assert ra.count('"$pw"') == 1 and "[[ $pw =~ ^[0-9a-f]{64}$ ]] || die" in ra
  assert "pw=$(runuser -u agent -- cat -- \"$pf\")" in ra   # L3
  for text in (ra, bs, bu):
    assert not re.search(r'REDISCLI_AUTH=["$]|>\$pw', text.replace('REDISCLI_AUTH=$(grep', ''))
  assert "runuser -u agent -- sh -c 'umask 077; n=$(mktemp \"$1.XXXXXX\") && cat > \"$n\" && mv -f -T \"$n\" \"$1\"'" in bs
  assert "[[ -s $pf ]] || run write_pass" in bs and 'run nft -c -f "$conf"' in bs and 'run nft -c -f "$t"' in bs
  assert "run nft delete table inet agent_bridge" in bu and "WantedBy=multi-user.target nftables.service" in bs
  out = run(tb, "b1_setup.sh", "--only", "nft").stdout
  assert FXACC in out and FXREJ in out and AGU in out and AGUR in out and FXU in out and FXUR in out


def code(tb: pathlib.Path, f: str) -> str:   # comment-aware: a trailing # comment before ; disables the rest of a shell line
  return "\n".join(re.sub(r"(^|\s)#.*$", "", ln) for ln in (tb / "b1" / f).read_text().splitlines())


def test_staging_planted_links_removed(tb: pathlib.Path, tmp_path: pathlib.Path) -> None:   # L1: links at the five kept names
  br = tmp_path / "br"
  p = br / "staging" / "Agent_system.git"
  p.mkdir(parents=True)
  v = tmp_path / "victim"
  v.mkdir()
  for n in ("HEAD", "config", "hooks", "objects", "refs"):
    (p / n).symlink_to(v)
  out = run(tb, "b1_setup.sh", "--only", "staging", BR=str(br)).stdout.splitlines()
  want = f"would: find {p} -mindepth 1 -maxdepth 1 -type l -exec rm -f -- {{}} +"
  assert want in out
  assert out.index(f"would: chmod 00755 {p}") < out.index(want) < out.index(f"would: install -d -m 755 -o root -g root {p}/hooks")
  assert out.index(want) < next(i for i, ln in enumerate(out) if ln.startswith(f"would: chown root:bridgew {p}/objects"))
  subprocess.run(shlex.split(want[len("would: "):]), check=True)   # the printed command itself removes every link, leaves the target
  assert not any((p / n).is_symlink() for n in ("HEAD", "config", "hooks", "objects", "refs")) and v.is_dir()


def test_staging_config_rebuilt(tb: pathlib.Path, tmp_path: pathlib.Path) -> None:   # L2: no old key survives into the sha pin
  bs = code(tb, "b1_setup.sh")
  assert 'run rebuild_config "$r"' in bs and "run git config --file" not in bs
  assert bs.index('run rebuild_config "$r"') < bs.index('sha256sum "${REPOS[@]/%/.git/config}"')
  assert re.search(r'^rebuild_config\(\) \{ local t; t=\$\(tmpf\); build_config "\$t"; '
                   r'install -m 644 -o root -g root "\$t" "\$1/config";', bs, re.M)
  m = re.findall(r"^(?:CFG=|build_config\(\)|rebuild_config\(\)).*$", bs, re.M)
  assert len(m) == 3
  d = tmp_path / "repo"
  d.mkdir()
  f = d / "config"
  f.write_text("[core]\n\tfsmonitor = /evil\n[include]\n\tpath = /evil\n")
  stubs = 'tmpf() { mktemp; }\ninstall() { cp -- "${@: -2:1}" "${@: -1}"; }'   # non-root: install -o root cannot run
  subprocess.run(["bash", "-c", stubs + "\n" + "\n".join(m) + '\nrebuild_config "$1"', "_", str(d)], check=True)
  got = subprocess.run(["git", "config", "--file", str(f), "--list"], capture_output=True, text=True, check=True).stdout.split()
  assert sorted(got) == sorted(["core.repositoryformatversion=0", "core.filemode=true", "core.bare=true",
                                "receive.denynonfastforwards=true", *(k.lower() for k in KEYS)])   # git lowercases key names


def test_redis_acl_child_output_and_count(tb: pathlib.Path) -> None:   # N1: no second `mode:` line, the child's change is counted
  bs = code(tb, "b1_setup.sh")
  assert "redis_acl_apply.sh\" --apply | { grep -v '^mode:' || true; }" in bs
  assert re.search(r"--apply \| \{ grep -v '\^mode:' \|\| true; \}; CHANGES=\$\(\(CHANGES\+1\)\)", bs)


def test_undo_redis_acl_dry_run_ok(tb: pathlib.Path, tmp_path: pathlib.Path) -> None:   # N1: ok: when the pass file is already gone
  pf = tmp_path / "pass"
  out = run(tb, "b1_undo.sh", "--only", "redis-acl", PASSF=str(pf)).stdout.splitlines()
  assert f"ok: absent {pf}" in out and "would: ACL DELUSER agent" in out
  pf.write_text("x")
  txt = run(tb, "b1_undo.sh", "--only", "redis-acl", PASSF=str(pf)).stdout
  assert f"rm -f -- {pf}" in txt and "ok: absent" not in txt


def test_pipefail_and_top_link(tb: pathlib.Path, tmp_path: pathlib.Path) -> None:   # review r1: N1 pipe needs pipefail; L1 top-dir link
  assert "set -euo pipefail" in code(tb, "lib.sh")
  r = subprocess.run(["bash", "-c", f'. {tb}/b1/lib.sh; false | {{ grep -v x || true; }}; echo alive'], capture_output=True, text=True)
  assert r.returncode != 0 and "alive" not in r.stdout
  br = tmp_path / "br"
  (br / "staging").mkdir(parents=True)
  (br / "staging" / "Agent_system.git").symlink_to(tmp_path)
  r = run(tb, "b1_setup.sh", "--only", "staging", BR=str(br))
  assert r.returncode == 1 and "is a symlink (L1)" in r.stderr
