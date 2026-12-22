#!/usr/bin/env bash
# b3_setup.sh: install the agent-memory MCP server, its managed-mcp.json entry and the B3 probes, all root-owned.
# Usage: b3_setup.sh [--dry-run|--apply] [--only server|mcp|probes]   (default dry-run; --apply needs root)
# Run only the staged, root-owned copy (G13): sudo bash /root/stage-<commit>/deploy/trust_boundary/b3/b3_setup.sh
#
# ## Rollback
# sudo bash /root/stage-<commit>/deploy/trust_boundary/b3/b3_undo.sh --dry-run (read every line), then --apply
#
# Test only, refused as root: B3_ROOT=<dir> prefixes every target and drops the owner; B3_ASSUME_YES=1 answers the prompt.
# b3_undo.sh sources this file for everything above "steps".
set -euo pipefail
unset TMPDIR; PATH=/usr/sbin:/usr/bin:/sbin:/bin
S=$(CDPATH='' cd -- "$(dirname -- "$0")/../../.." && pwd -P)
R=${B3_ROOT:-}; MODE=dry; ONLY=""
AM=$R/opt/agent-bridge/agent_memory; MJ=$R/etc/agent-claude-code/managed-mcp.json; PB=$R/var/lib/agent-bridge/probes
ENTRY='{"command": "/usr/bin/python3.14", "args": ["-m", "agent_system.memory.mcp_server"], "env": {"PYTHONPATH": "/opt/agent-bridge/agent_memory", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONSAFEPATH": "1"}}'
if [[ -n $R ]]; then OWN=(); else OWN=(-o root -g root); fi

die() { echo "error: $*" >&2; exit 2; }
run() { local step=$1; shift; if [[ $MODE == apply ]]; then echo "do: $step: $*"; "$@"; else echo "would: $step: $*"; fi; }
same() { [[ "$(stat -c %a -- "$2" 2>/dev/null)" == "$1" && ( -n $R || "$(stat -c %U:%G -- "$2")" == root:root ) ]]; }   # same <mode> <path>
mkd() { if [[ -d $2 ]] && same 755 "$2"; then echo "ok: $2"; else run "$1" install -d "${OWN[@]}" -m 755 "$2"; fi; }   # mkd <step> <dir>
putf() { if cmp -s "$3" "$4" && same "$2" "$4"; then echo "ok: $4"; else run "$1" install "${OWN[@]}" -m "$2" "$3" "$4"; fi; }   # putf <step> <mode> <src> <dst>

mcp_edit() { local D ans=""   # mcp_edit <json entry, or null to remove>: G15, change only the agent-memory key, after a human read the diff
  [[ -f $MJ ]] || { echo "FAIL: managed-mcp.json missing"; exit 1; }
  D=$(mktemp -d)
  /usr/bin/python3 -I - "$MJ" "$D/managed-mcp.json.new" "$1" <<'PY'
import json, sys
raw = open(sys.argv[1], encoding="utf-8").read()
data, entry = json.loads(raw), json.loads(sys.argv[3])
servers = data.setdefault("mcpServers", {})
if servers.get("agent-memory") != entry:
    servers.pop("agent-memory", None)
    if entry is not None:
        servers["agent-memory"] = entry
    raw = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
open(sys.argv[2], "w", encoding="utf-8").write(raw)
PY
  if diff -u "$MJ" "$D/managed-mcp.json.new" > "$D/managed-mcp.json.diff"; then echo "ok: $MJ"; rm -r -- "$D"; return; fi
  if [[ $MODE == dry ]]; then echo "would: mcp: read $D/managed-mcp.json.diff"; return; fi
  echo "do: mcp: read $D/managed-mcp.json.diff"
  if [[ -n $R ]]; then [[ ${B3_ASSUME_YES:-} != 1 ]] || ans=yes
  else read -r -p "type yes after reading $D/*.diff: " ans </dev/tty || true; fi
  [[ $ans == yes ]] || { echo "not confirmed: $MJ unchanged" >&2; exit 3; }
  [[ -e $MJ.b3bak ]] || cp -p -- "$MJ" "$MJ.b3bak"
  install "${OWN[@]}" -m 644 "$D/managed-mcp.json.new" "$MJ"
  rm -r -- "$D"
}

main() { local s   # main <step order> <args>
  local steps=$1; shift
  while (( $# )); do case $1 in
    --dry-run) MODE=dry;; --apply) MODE=apply;; --only) ONLY=${2:-none}; shift $(( $# > 1 ));;
    *) die "usage: $0 [--dry-run|--apply] [--only server|mcp|probes]";; esac; shift; done
  case $ONLY in ""|server|mcp|probes) ;; *) die "unknown step: $ONLY";; esac
  if [[ -n $R ]]; then (( EUID != 0 )) || die "B3_ROOT is for non-root tests only"
  else
    [[ $S =~ ^/root/stage-[^/]+$ ]] || die "not the staged copy (G13): $S"
    [[ $MODE == dry ]] || (( EUID == 0 )) || die "--apply needs root"
  fi
  echo "mode: $MODE"
  for s in $steps; do [[ -z $ONLY || $ONLY == "$s" ]] || continue; echo "== step $s"; "step_$s"; done
}
[[ ${BASH_SOURCE[0]} == "$0" ]] || return 0

# steps
step_server() { local d f
  for d in "$AM" "$AM/agent_system" "$AM/agent_system/memory"; do mkd server "$d"; done
  for f in agent_system/__init__.py agent_system/memory/__init__.py; do putf server 644 /dev/null "$AM/$f"; done   # empty: the repo's own are not installed
  for f in learn_gate inbox approved mcp_server; do putf server 644 "$S/agent_system/memory/$f.py" "$AM/agent_system/memory/$f.py"; done
}
step_mcp() { mcp_edit "$ENTRY"; }
step_probes() { local f; for f in p09 p21 run b3_seed b3_visible; do putf probes 755 "$S/deploy/trust_boundary/probes/$f.sh" "$PB/$f.sh"; done; }

main "server mcp probes" "$@"
