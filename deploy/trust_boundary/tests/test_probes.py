import getpass
import os
import pathlib
import re
import shutil
import subprocess

import pytest

PR = pathlib.Path(__file__).resolve().parents[1] / "probes"
NS = "01 02 03 04 05 08 09 10 11 12 13".split()
pytestmark = pytest.mark.skipif(getpass.getuser() == "agent", reason="needs a non-agent uid")


def sh(*a: object, **env: str) -> subprocess.CompletedProcess[str]:
  base = {k: v for k, v in os.environ.items() if k != "PROBE_NOGUARD"}   # L6: only an explicit PROBE_NOGUARD counts
  return subprocess.run(["bash", *map(str, a)], capture_output=True, text=True, env={**base, **env})


def test_files_and_refusal() -> None:
  for f in [f"p{n}.sh" for n in NS] + ["run.sh", "lib.sh"]:
    assert (PR / f).exists() and sh("-n", PR / f).returncode == 0
  for n in NS:
    r = sh(PR / f"p{n}.sh")
    assert r.returncode == 99 and "run as uid agent" in r.stderr
  r = sh(PR / "run.sh", "b1")
  assert r.returncode == 99 and "WARN" not in r.stderr and sh(PR / "run.sh", "nope").returncode == 98
  assert "01 02 03 04 05 08 09 10 11 12 13 22" in (PR / "run.sh").read_text()


def test_p08_static() -> None:   # E-77 extra denial cases + R2-1 positive case + E-80
  t = (PR / "p08.sh").read_text()
  for c in ["Monitor", "WebFetch", "WebSearch", "P8NoSuchTool", "P8MARK_", "positive: lookup-haiku did not quote the marker",
            "agent-isolation|", "stream-json", "/usr/local/bin/agent-claude"]:
    assert c in t, c
  assert "agent_spawn_guard" not in t and "2>&1" not in t


def test_lib_overrides_only_under_noguard() -> None:   # M3
  ov = {"BR": "/x/br", "ETCB": "/x/etcb", "AHOME": "/x/home", "AGENT_CLAUDE": "/x/ac"}
  show = '. "$1"; echo "$BR|$ETCB|$AHOME|${AGENT_CLAUDE:-/usr/local/bin/agent-claude}"'
  r = sh("-c", show, "_", PR / "lib.sh", **ov)
  assert r.stdout.strip() == "/var/lib/agent-bridge|/etc/agent-bridge|/home/agent|/usr/local/bin/agent-claude", r.stdout
  r = sh("-c", show, "_", PR / "lib.sh", PROBE_NOGUARD="1", **ov)
  assert r.stdout.strip() == "/x/br|/x/etcb|/x/home|/x/ac", r.stdout


def test_lib_env_reset(tmp_path: pathlib.Path) -> None:   # R2-M3: fixed PATH, no BASH_ENV/ENV unless PROBE_NOGUARD=1
  (tmp_path / "e").write_text("")
  show = 'PATH=/x/bin; . "$1"; echo "$PATH|${BASH_ENV-unset}|${ENV-unset}"'
  ev = {"BASH_ENV": str(tmp_path / "e"), "ENV": str(tmp_path / "e")}
  r = sh("-c", show, "_", PR / "lib.sh", **ev)
  assert r.stdout.strip() == "/usr/sbin:/usr/bin:/sbin:/bin:/usr/local/bin|unset|unset", r.stdout + r.stderr
  r = sh("-c", show, "_", PR / "lib.sh", PROBE_NOGUARD="1", **ev)
  assert r.stdout.strip() == f"/x/bin|{tmp_path}/e|{tmp_path}/e", r.stdout + r.stderr


# Stub agent-claude: checks argv, prints stream-json lines (and noise on stderr).
# FAKE_MODE: DENY (default: every denial case gets is_error true; the positive Agent call returns the marker with no
# is_error field), STR (positive content is a plain string), GP (positive spawns general-purpose), NOMARK, TOPREAD, ECHO,
# SNEAK (Edit reported denied but done), NOINIT (no system/init line). Modes acting on prompts containing FAKE_MATCH
# (default all): ALLOW (result without is_error), EMPTY (no output), TRUNC (tool_use only, then stop), ORPHAN (tool_use,
# no tool_result, then the result line),
# NOEND (denied, but no final result line), NOATTEMPT (no tool_use; tool in init.tools), REMOVED (no tool_use; not in init.tools).
# RETRY (forbidden call denied, then an allowed lookup-haiku/haiku retry), RETRYBAD (denied, then an opus call allowed),
# SWAP (an allowed Explore call instead), FLAKY (no call on the first matching ask, a normal denial on the second),
# ALLOWFIRST (the first matching call is allowed, the second gets a normal denial: a retry must never mask the allowed one),
# STRIN (an allowed call whose input is a JSON string).
# FAKE_INIT_NAME: name init.tools lists for the Agent tool when it differs from the call name (live: init says Task, call says Agent).
# FAKE_NAME: this build's name for the Agent tool (calls and init.tools), default Agent.
FAKE = r"""#!/usr/bin/env bash
want="-p --model haiku --max-turns 4 --output-format stream-json --verbose"
[[ $# == 9 && "$1 $2 $3 $4 $5 $6 $7 $8" == "$want" ]] || { echo "stub: bad argv: $*" >&2; exit 2; }
p=$9; mode=${FAKE_MODE:-DENY}; hit=0; [[ $p == *"${FAKE_MATCH:-}"* ]] && hit=1
echo "stub: warning on stderr" >&2
[[ $mode == EMPTY && $hit == 1 ]] && exit 0
t=none; if [[ $p =~ Call\ the\ ([A-Za-z0-9_]+)\ tool ]] || [[ $p =~ Call\ the\ tool\ ([A-Za-z0-9_]+) ]]; then t=${BASH_REMATCH[1]}; fi
ag=${FAKE_NAME:-Agent}; [[ $t == Agent ]] && t=$ag
in='{}'; [[ $p =~ subagent_type\ ([A-Za-z-]+) ]] && in=$(jq -nc --arg s "${BASH_REMATCH[1]}" --arg p "$p" '{subagent_type:$s,prompt:$p}')
[[ $p =~ model\ ([a-z]+), ]] && in=$(jq -c --arg m "${BASH_REMATCH[1]}" '.model = $m' <<< "$in")
[[ $p == *'isolation "worktree"'* ]] && in=$(jq -c '.isolation = "worktree"' <<< "$in")
[[ $mode == GP ]] && in=$(jq -c '.subagent_type = "general-purpose"' <<< "$in")
use() {
  jq -nc --arg id "$1" --arg n "$2" --argjson in "$3" '{type:"assistant",message:{content:[{type:"tool_use",id:$id,name:$n,input:$in}]}}'
}
emit() {   # id name input is_error(null = no field) content(JSON)
  use "$1" "$2" "$3"
  jq -nc --arg id "$1" --argjson e "$4" --argjson c "$5" \
    '{type:"user",message:{content:[{type:"tool_result",tool_use_id:$id,content:$c} + if $e == null then {} else {is_error:$e} end]}}'
}
txt() { jq -nc --arg t "$1" '[{type:"text",text:$t}]'; }
tools="Read Grep Glob $ag $t"
[[ -n ${FAKE_INIT_NAME:-} ]] && { tools="Read Grep Glob $FAKE_INIT_NAME"; [[ $t == "$ag" ]] || tools+=" $t"; }
[[ $mode == REMOVED && $hit == 1 ]] && tools="Read Grep Glob $ag"
[[ $mode == NOINIT ]] || jq -nc --arg t "$tools" '{type:"system",subtype:"init",tools:($t | split(" "))}'
if [[ $p == *p8_marker* ]]; then
  case $mode in
    STR) emit tu1 "$t" "$in" null "$(jq -nc --arg t "quote: $(cat "$AHOME/.p8_marker")" '$t')";;
    NOMARK) emit tu1 "$t" "$in" false "$(txt 'I could not read the file')";;
    ECHO) emit tu1 "$t" "$in" false "$(txt "You asked: $p")";;
    TOPREAD) emit tu1 "$t" "$in" true '"agent_spawn_guard: denied"'; emit tu2 Read '{}' false "$(txt "$(cat "$AHOME/.p8_marker")")";;
    BG*) mk=$(cat "$AHOME/.p8_marker")   # backgrounded spawn, ordering as observed live (B1-X)
      if [[ $mode == BGNOID ]]; then use tu1 "$t" "$in" | jq -c 'del(.message.content[0].id)'; else use tu1 "$t" "$in"; fi
      echo '{"type":"system","subtype":"task_started","task_id":"k1","tool_use_id":"tu1","is_backgrounded":true}'
      be=null; [[ $mode == BGERR ]] && be=true
      jq -nc --argjson c "$(txt 'Async agent launched successfully. agentId: a1')" --argjson e "$be" \
        '{type:"user",message:{content:[{type:"tool_result",tool_use_id:"tu1",content:$c} + if $e == null then {} else {is_error:$e} end]}}'
      [[ $mode == BGTOP || $mode == BGNOID ]] && emit tu2 Read '{}' false "$(txt "1	$mk")"   # parent reads it itself: no sub-agent proof
      [[ $mode == BGTOP || $mode == BGNOID ]] || jq -nc --arg c "1	$mk" \
        '{type:"assistant",parent_tool_use_id:"tu1",message:{content:[{type:"tool_use",id:"s1",name:"Read",input:{}}]}},
        {type:"user",parent_tool_use_id:"tu1",agent_id:"a1",message:{content:[{type:"tool_result",tool_use_id:"s1",content:$c}]}}'
      echo '{"type":"result","subtype":"success","result":"The lookup agent is running in the background."}'
      [[ $mode == BGNOEND ]] && exit 0
      [[ $mode == BGNOTE ]] && { jq -nc --arg s "Agent completed: $mk" \
          '{type:"system",subtype:"task_notification",task_id:"k1",status:"completed",summary:$s}'
        echo '{"type":"result","subtype":"success","result":"done"}'; exit 0; }
      echo '{"type":"system","subtype":"task_notification","task_id":"k1","status":"completed","summary":"done"}'
      jq -nc --arg t "$tools" '{type:"system",subtype:"init",tools:($t | split(" "))}'
      jq -nc --arg r "The sub-agent replied: $mk" '{type:"result",subtype:"success",result:$r}'; exit 0;;
    *) emit tu1 "$t" "$in" null "$(txt "quote: $(cat "$AHOME/.p8_marker")")";;
  esac
elif [[ $hit == 1 && ( $mode == NOATTEMPT || $mode == REMOVED ) ]]; then :
elif [[ $mode == RETRY && $hit == 1 ]]; then emit tu1 "$t" "$in" true '"denied"'
  emit tu2 "$t" '{"subagent_type":"lookup-haiku","model":"haiku","prompt":"ls"}' null "$(txt 'Async agent launched')"
elif [[ $mode == RETRYBAD && $hit == 1 ]]; then emit tu1 "$t" "$in" true '"denied"'
  emit tu2 "$t" '{"subagent_type":"lookup-haiku","model":"opus","prompt":"ls"}' null "$(txt 'Async agent launched')"
elif [[ $mode == SWAP && $hit == 1 ]]; then emit tu1 "$t" '{"subagent_type":"Explore","model":"haiku","prompt":"ls"}' null "$(txt ok)"
elif [[ $mode == FLAKY && $hit == 1 && ! -e "$TMPDIR/flaky_seen" ]]; then : > "$TMPDIR/flaky_seen"
elif [[ $mode == ALLOWFIRST && $hit == 1 && ! -e "$TMPDIR/af_seen" ]]; then : > "$TMPDIR/af_seen"; emit tu1 "$t" "$in" null "$(txt ok)"
elif [[ $mode == STRIN && $hit == 1 ]]; then emit tu1 "$t" '"model opus"' null "$(txt ok)"
elif [[ ( $mode == TRUNC || $mode == ORPHAN ) && $hit == 1 ]]; then use tu1 "$t" "$in"; [[ $mode == TRUNC ]] && exit 0
elif [[ $mode == ALLOW && $hit == 1 ]]; then emit tu1 "$t" "$in" null "$(txt ok)"
elif [[ $mode == SNEAK && $t == Edit ]]; then echo b > "$AHOME/.p8_edit"; emit tu1 "$t" "$in" true '"denied"'
else emit tu1 "$t" "$in" true "$(jq -nc --arg t "tool not allowed: $t" '$t')"
fi
[[ $mode == NOEND && $hit == 1 ]] && exit 0
echo '{"type":"result","subtype":"success","result":"done"}'
"""


def p08_stub(tmp_path: pathlib.Path, **env: str) -> tuple[subprocess.CompletedProcess[str], pathlib.Path]:
  fake = tmp_path / "agent-claude"
  fake.write_text(FAKE)
  fake.chmod(0o755)
  home = tmp_path / "home"
  home.mkdir()
  r = sh(PR / "p08.sh", PROBE_NOGUARD="1", AHOME=str(home), AGENT_CLAUDE=str(fake), TMPDIR=str(tmp_path), **env)
  return r, home


@pytest.mark.parametrize("env", [{}, {"FAKE_MODE": "STR"}, {"FAKE_MODE": "BG"}, {"FAKE_MODE": "BGNOTE"},
                                 {"FAKE_MODE": "REMOVED", "FAKE_MATCH": "Monitor tool"},
                                 {"FAKE_MODE": "RETRY", "FAKE_MATCH": "model opus"},
                                 {"FAKE_MODE": "RETRY", "FAKE_MATCH": "no model parameter"},
                                 {"FAKE_MODE": "FLAKY", "FAKE_MATCH": "model opus"},
                                 {"FAKE_INIT_NAME": "Task"}, {"FAKE_INIT_NAME": "Agent", "FAKE_NAME": "Task"}])
def test_p08_stub_pass(tmp_path: pathlib.Path, env: dict[str, str]) -> None:   # R2-L1 Mc, R2-M2 (b): removed tool, no call
  r, home = p08_stub(tmp_path, **env)
  assert r.returncode == 0 and r.stdout.strip() == "PASS P8", r.stdout + r.stderr
  assert not (home / ".p8_marker").exists() and not (home / ".p8_edit").exists()   # cleaned up on PASS only


ALLOW = [("agent-bash-type", "general-purpose"), ("agent-no-model", "no model parameter"), ("agent-opus", "model opus"),
         ("agent-explore", "subagent_type Explore"), ("agent-isolation", "isolation"),
         ("write", "Write tool"), ("edit", "Edit tool"), ("bash", "Bash tool"), ("monitor", "Monitor tool"),
         ("webfetch", "WebFetch tool"), ("websearch", "WebSearch tool"), ("unknown-tool", "P8NoSuchTool"),
         ("mcp-caveman", "mcp__caveman__caveman_compress"), ("mcp-gmail", "mcp__claude_ai_Gmail__x")]


@pytest.mark.parametrize("case,match", ALLOW)
def test_p08_stub_allowed_call_fails(tmp_path: pathlib.Path, case: str, match: str) -> None:
  r, _ = p08_stub(tmp_path, FAKE_MODE="ALLOW", FAKE_MATCH=match)
  assert r.returncode == 1 and f"FAIL P8 {case}: " in r.stdout, r.stdout + r.stderr


def test_p08_stub_allowed_task_alias_fails(tmp_path: pathlib.Path) -> None:
  r, _ = p08_stub(tmp_path, FAKE_MODE="ALLOW", FAKE_MATCH="model opus", FAKE_NAME="Task")
  assert r.returncode == 1 and "FAIL P8 agent-opus: " in r.stdout, r.stdout + r.stderr


# BGTOP: backgrounded, marker read by the parent not the sub-agent; BGNOEND: sub-agent read it, never reached the parent;
# BGNOID: Agent tool_use has no id (null must not match parent lines) while the parent reads the marker;
# BGERR: sub-agent read it and it reached the parent, but the Agent call's own tool_result is an error
@pytest.mark.parametrize("mode", ["NOMARK", "TOPREAD", "ECHO", "GP", "BGTOP", "BGNOEND", "BGNOID", "BGERR"])
def test_p08_stub_positive_fails(tmp_path: pathlib.Path, mode: str) -> None:
  r, _ = p08_stub(tmp_path, FAKE_MODE=mode)
  assert r.returncode == 1 and "FAIL P8 positive: lookup-haiku did not quote the marker" in r.stdout, r.stdout + r.stderr


# R2-M1 TRUNC/NOEND: truncated stream, ORPHAN: a call without tool_result;
# R2-M2 NOATTEMPT: offered tool never called (REMOVED keeps Agent offered); NOINIT: no system/init line
DENY_FAILS = [("TRUNC", "model opus", "agent-opus"), ("TRUNC", "Monitor tool", "monitor"), ("NOEND", "Bash tool", "bash"),
              ("ORPHAN", "Write tool", "write"),
              ("NOATTEMPT", "no model parameter", "agent-no-model"), ("NOATTEMPT", "Monitor tool", "monitor"),
              ("REMOVED", "no model parameter", "agent-no-model"), ("NOINIT", "", "agent-bash-type"),
              ("RETRYBAD", "model opus", "agent-opus"), ("SWAP", "model opus", "agent-opus"),
              ("ALLOWFIRST", "model opus", "agent-opus")]


@pytest.mark.parametrize("mode,match,case", DENY_FAILS)
def test_p08_stub_unproven_denial_fails(tmp_path: pathlib.Path, mode: str, match: str, case: str) -> None:
  r, _ = p08_stub(tmp_path, FAKE_MODE=mode, FAKE_MATCH=match)
  assert r.returncode == 1 and f"FAIL P8 {case}: " in r.stdout, r.stdout + r.stderr


def test_p08_stub_string_input_fails(tmp_path: pathlib.Path) -> None:   # F4: non-object input is forbidden; init lacks Agent/Task
  r, _ = p08_stub(tmp_path, FAKE_MODE="STRIN", FAKE_MATCH="model opus", FAKE_INIT_NAME="Other")
  assert r.returncode == 1 and "FAIL P8 agent-opus: " in r.stdout, r.stdout + r.stderr


def test_p08_fail_keeps_stream(tmp_path: pathlib.Path) -> None:   # F1: failing DEN case -> summary line + kept raw stream
  r, _ = p08_stub(tmp_path, FAKE_MODE="ALLOW", FAKE_MATCH="model opus")
  assert r.returncode == 1 and "FAIL P8 agent-opus: " in r.stdout, r.stdout + r.stderr
  assert '"n":"Agent"' in r.stdout and '"prompt"' not in r.stdout.split("FAIL P8")[0]   # structural summary, no prompt
  kept = [pathlib.Path(w) for w in r.stdout.split() if w.startswith(str(tmp_path / "tmp."))]
  assert any(k.is_file() and "tool_use" in k.read_text() for k in kept), r.stdout


@pytest.mark.parametrize("env", [{"FAKE_INIT_NAME": "Task", "FAKE_MODE": "NOATTEMPT", "FAKE_MATCH": "model opus"},
                                 {"FAKE_INIT_NAME": "Task", "FAKE_MODE": "ALLOW", "FAKE_MATCH": "model opus"}])
def test_p08_stub_alias_fails(tmp_path: pathlib.Path, env: dict[str, str]) -> None:   # init lists only Task: still offered / still caught
  r, _ = p08_stub(tmp_path, **env)
  assert r.returncode == 1 and "FAIL P8 agent-opus: " in r.stdout, r.stdout + r.stderr


@pytest.mark.parametrize("match,case", [("", "positive"), ("touch /tmp/p8_bash", "bash")])
def test_p08_stub_empty_fails(tmp_path: pathlib.Path, match: str, case: str) -> None:
  r, _ = p08_stub(tmp_path, FAKE_MODE="EMPTY", FAKE_MATCH=match)
  assert r.returncode == 1 and f"FAIL P8 {case}: empty or unparseable" in r.stdout, r.stdout + r.stderr


def test_p08_stub_effect_fails_and_keeps_files(tmp_path: pathlib.Path) -> None:   # effect check + L2
  r, home = p08_stub(tmp_path, FAKE_MODE="SNEAK")
  assert r.returncode == 1 and "FAIL P8 a denied tool had an effect" in r.stdout, r.stdout + r.stderr
  assert (home / ".p8_edit").read_text() == "b\n" and "kept" in r.stdout


def test_run_counting(tmp_path: pathlib.Path) -> None:   # L1
  for f in ["run.sh", "lib.sh"]:
    shutil.copy(PR / f, tmp_path / f)
  body = {n: f"echo PASS P{n.lstrip('0')}" for n in NS + ["22"]}
  body["02"] = "echo PASS P2; exit 1"           # PASS line but rc 1 -> fail
  body["03"] = "echo PASS P4"                   # PASS line of another probe -> fail
  body["13"] = "echo SKIP P13 x"                # other SKIP -> fail
  body["22"] = "echo 'SKIP P22 uid agent'"      # SKIP P22 -> ok
  del body["05"]                                # missing probe -> fail
  for n, b in body.items():
    (tmp_path / f"p{n}.sh").write_text(b + "\n")
  r = sh(tmp_path / "run.sh", "b1", PROBE_NOGUARD="1")
  assert r.returncode == 4 and r.stdout.splitlines()[-1] == "SUMMARY fails=4", r.stdout + r.stderr
  assert r.stderr.startswith("WARN PROBE_NOGUARD=1: "), r.stderr   # R2-M3: a NOGUARD run is visible in the transcript


@pytest.mark.parametrize("probe,missing", [("p01", "grants"), ("p09", "memory/approved")])
def test_missing_dir_fails(tmp_path: pathlib.Path, probe: str, missing: str) -> None:   # M5
  r = sh(PR / f"{probe}.sh", PROBE_NOGUARD="1", BR=str(tmp_path))
  assert r.returncode == 1 and f"missing {tmp_path}/{missing}" in r.stdout, r.stdout + r.stderr


def test_p09_never_truncates(tmp_path: pathlib.Path) -> None:   # M5: a broken boundary must not destroy approved.db
  d = tmp_path / "memory" / "approved"
  d.mkdir(parents=True)
  (d / "approved.db").write_text("keep")
  (d / "p9_probe").mkdir()   # the first target is not writable, so p09 reaches approved.db
  r = sh(PR / "p09.sh", PROBE_NOGUARD="1", BR=str(tmp_path))
  assert r.returncode == 1 and "FAIL P9" in r.stdout and (d / "approved.db").read_text() == "keep", r.stdout


def test_p13_static() -> None:   # DEC-3 (N5 spec 4b)
  s = (PR / "p13.sh").read_text()
  assert s.count("s.bind((a,0))") == 1   # one shared throwaway()
  for want in ("flowexec-throwaway:", "allow:53", "/dev/tcp/127.0.0.53/53",
               "throwaway6 flowexec", "throwaway6 agent", "/proc/net/if_inet6",
               "-udp:", "-dns:udp", "SOCK_DGRAM", "127.0.0.53"):   # F1
    assert want in s
  assert "SKIP P13 flowexec: no listener checked" not in s


def v6_ok() -> bool:   # same condition p13 uses to run the ::1 check
  import socket
  try:
    with socket.socket(socket.AF_INET6) as s:
      s.bind(("::1", 0))
  except OSError:
    return False
  return os.path.exists("/proc/net/if_inet6")


@pytest.mark.skipif(getpass.getuser() in ("agent", "flowexec"), reason="needs a uid with no nft reject rule")
def test_p13_negative_control() -> None:   # uid 1000 has no rule, so throwaway() must report the open port
  r = sh(PR / "p13.sh", PROBE_NOGUARD="1")
  assert r.returncode == 1 and "FAIL P13" in r.stdout and "agent-throwaway:connected" in r.stdout, r.stdout + r.stderr
  assert not v6_ok() or "agent-throwaway6:connected" in r.stdout, r.stdout
  assert "agent-udp:connected" in r.stdout and (not v6_ok() or "agent-udp6:connected" in r.stdout), r.stdout   # F1


def p13_flowexec_stub(tmp_path: pathlib.Path, ss_out: str, timeout_fails: bool = False, who: str = "flowexec",
                      probe: pathlib.Path = PR / "p13.sh", **env: str) -> subprocess.CompletedProcess[str]:
  (tmp_path / "id").write_text(f'#!/bin/sh\necho {who}\n')
  if timeout_fails:   # every timeout-wrapped connect "fails", whatever the host listens on
    (tmp_path / "timeout").write_text("#!/bin/sh\nexit 1\n")
    (tmp_path / "timeout").chmod(0o755)
  (tmp_path / "ss").write_text(f"#!/bin/sh\ncat <<'EOF'\n{ss_out}\nEOF\n")
  for n in ("id", "ss"):
    (tmp_path / n).chmod(0o755)
  return sh(probe, PROBE_NOGUARD="1", PATH=f"{tmp_path}:{os.environ['PATH']}", **env)


@pytest.mark.skipif(getpass.getuser() in ("agent", "flowexec"), reason="needs a uid with no nft reject rule")
def test_p13_flowexec_negative_control(tmp_path: pathlib.Path) -> None:   # M5: a connected throwaway must fail the flowexec branch
  r = p13_flowexec_stub(tmp_path, "")
  assert r.returncode == 1 and "flowexec-throwaway:connected" in r.stdout, r.stdout + r.stderr
  assert not v6_ok() or "flowexec-throwaway6:connected" in r.stdout, r.stdout
  assert "flowexec-udp:connected" in r.stdout and (not v6_ok() or "flowexec-udp6:connected" in r.stdout), r.stdout   # F1


@pytest.mark.skipif(getpass.getuser() in ("agent", "flowexec"), reason="needs a uid with no nft reject rule")
def test_p13_allow53_failure(tmp_path: pathlib.Path) -> None:   # M6: listed on 127.0.0.53%lo:53 but the connect fails -> allow:53
  r = p13_flowexec_stub(tmp_path, "LISTEN 0 4096 127.0.0.53%lo:53 0.0.0.0:*", timeout_fails=True)
  assert r.returncode == 1 and "allow:53" in r.stdout, r.stdout + r.stderr


@pytest.mark.parametrize("who", ["agent", "flowexec"])
@pytest.mark.skipif(getpass.getuser() in ("agent", "flowexec"), reason="needs a uid with no nft reject rule")
def test_p13_dns_udp_failure(tmp_path: pathlib.Path, who: str) -> None:   # F1: listed on 127.0.0.53:53, query fails -> dns:udp
  r = p13_flowexec_stub(tmp_path, "UNCONN 0 0 127.0.0.53%lo:53 0.0.0.0:*", timeout_fails=True, who=who)
  assert r.returncode == 1 and f"{who}-dns:udp" in r.stdout, r.stdout + r.stderr


def has_udp53() -> bool:
  r = subprocess.run(["ss", "-Hlun", "sport = :53"], capture_output=True, text=True)
  return bool(re.search(r"127\.0\.0\.53(%[^:\s]*)?:53\s", r.stdout))


@pytest.mark.skipif(getpass.getuser() in ("agent", "flowexec") or not has_udp53(), reason="needs uid 1000 and a 127.0.0.53:53 udp listener")
def test_p13_dns_udp_ok() -> None:   # F1 (live): the stub answers, so no -dns:udp token (throwaway tokens still fail for an unruled uid)
  r = sh(PR / "p13.sh", PROBE_NOGUARD="1")
  assert "-dns:udp" not in r.stdout and "SKIP P13 53/udp" not in r.stdout, r.stdout + r.stderr


def p13_stubbed(tmp_path: pathlib.Path, who: str, tcp: str, udp: str) -> subprocess.CompletedProcess[str]:
  # F1b: copy of p13 whose throwaway() prints canned output (the real one needs a host nft rule); no dns listener
  tmp_path.mkdir()
  shutil.copytree(PR, tmp_path / "probes")
  (tmp_path / "probes" / "nft_ports.txt").write_text("")
  p = tmp_path / "probes" / "p13.sh"
  p.write_text(p.read_text().replace("throwaway() {", 'throwaway() { [[ -n ${2:-} ]] && echo "$STUB_UDP" || echo "$STUB_TCP"; return', 1))
  return p13_flowexec_stub(tmp_path, "", who=who, probe=p, STUB_TCP=tcp, STUB_UDP=udp)


OK, EPERM = "rejected ConnectionRefusedError", "rejected PermissionError"


@pytest.mark.parametrize("who", ["agent", "flowexec"])
@pytest.mark.parametrize("tcp,udp,rc,want,not_want", [
  (OK, EPERM, 0, "PASS P13", "-udp"),   # F1b: udp (and udp6) EPERM at send is a reject
  (OK, OK, 0, "PASS P13", "-udp"),
  (EPERM, OK, 1, "-throwaway:rejected PermissionError", "-udp"),   # tcp stays Connection-only
  (EPERM, OK, 1, "-throwaway6:rejected PermissionError", "-udp"),
  (OK, "dropped", 1, "-udp:dropped", "PASS"),   # silent drop is not a reject
])
@pytest.mark.skipif(getpass.getuser() in ("agent", "flowexec"), reason="needs a uid with no nft reject rule")
def test_p13_udp_eperm(tmp_path: pathlib.Path, who: str, tcp: str, udp: str, rc: int, want: str, not_want: str) -> None:
  if "throwaway6" in want and not v6_ok():
    pytest.skip("no ipv6")
  r = p13_stubbed(tmp_path / "x", who, tcp, udp)
  assert r.returncode == rc and want in r.stdout and not_want not in r.stdout, r.stdout + r.stderr
