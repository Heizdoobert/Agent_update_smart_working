#!/usr/bin/env bash
# b1_undo.sh: undo b1_setup.sh, steps in reverse order.
# Usage: b1_undo.sh [--dry-run|--apply] [--only STEP]   (default dry-run; --apply needs root)
# Run only the staged, root-owned copy (G13): sudo bash /root/stage-<commit>/deploy/trust_boundary/b1/b1_undo.sh
#
# ## Rollback
# This script is the rollback of b1_setup.sh: run it with --dry-run first (read every line), then --apply.
# Undo later phases first (B2 owns /etc/flowexec/repos.list, which step etcdirs removes with /etc/flowexec).
# To undo this undo, rerun the staged b1_setup.sh (--dry-run, then --apply).
# It refuses (also in dry-run) while grants/, memory/approved/approved.db or the flowexec home hold data:
# back them up and empty them first. /etc/claude-code is left to UA-2.
B1=$(CDPATH= cd -P -- "$(dirname -- "$0")" >/dev/null && pwd -P); TB=$(dirname "$B1"); . "$B1/lib.sh"; cd /; BR=${BR:-/var/lib/agent-bridge}; H=alexheiz
FXH=${FXH:-/var/lib/flowexec}
STEPS=(probes nft redis-acl etcdirs staging bridge home700 bridgew users)

guard_data() { local d   # F-10: runs in dry-run too; L4: a dir it cannot read is not "empty"
  for d in "$BR" "$BR/grants" "$BR/memory" "$BR/memory/approved" "$FXH"; do
    [[ ! -e $d || ( -r $d && -x $d ) ]] || die "cannot inspect $d: run under sudo"; done
  [[ -z "$(ls -A "$BR/grants" 2>/dev/null)" ]] || die "refusing: $BR/grants holds data; back it up and empty it first"
  [[ ! -e $BR/memory/approved/approved.db ]] || die "refusing: $BR/memory/approved/approved.db holds data; back it up and empty it first"
  [[ -z "$(ls -A "$FXH" 2>/dev/null)" ]] || die "refusing: $FXH holds data; back it up and empty it first"
}

step_probes() { rmx "$BR/probes"; }

step_nft() { local unit=/etc/systemd/system/agent-bridge-nft.service
  if [[ -e $unit ]]; then run systemctl disable --now agent-bridge-nft.service; else ok "absent $unit"; fi
  (( EUID == 0 )) || info "cannot inspect nft as non-root"   # L7
  if nft list table inet agent_bridge >/dev/null 2>&1; then run nft delete table inet agent_bridge; else ok "absent nft table agent_bridge"; fi
  rmx "$unit"; rmx /etc/agent-bridge/nft.conf   # L7: staging.sha256 belongs to step staging
  [[ $MODE == apply ]] && run systemctl daemon-reload; return 0; }

step_redis_acl() { local pf=${PASSF:-/home/agent/.redis_agent_pass} ef=/home/alexheiz/.config/flow_redis/redis.env   # PASSF: non-root test override (lib.sh refuses it as root)
  if [[ -e $pf || -L $pf ]]; then   # L4b: no rm -r inside the agent-owned home; first, so a gone file prints ok: before any would: (N1)
    if getent passwd agent >/dev/null; then run runuser -u agent -- rm -f -- "$pf"; else run rm -f -- "$pf"; fi
  else ok "absent $pf"; fi
  if [[ $MODE != apply ]]; then echo "would: ACL DELUSER agent"; STEPW=$((STEPW+1)); return 0; fi
  if [[ -n "$(docker ps -q -f name='^flow_redis$' 2>/dev/null)" ]]; then
    REDISCLI_AUTH=$(grep -m1 '^REDIS_PASSWORD=' "$ef" | cut -d= -f2-); [[ -n $REDISCLI_AUTH ]] || die "REDIS_PASSWORD missing in $ef"; export REDISCLI_AUTH
    echo "do: ACL DELUSER agent"; o=$(docker exec -e REDISCLI_AUTH flow_redis redis-cli ACL DELUSER agent </dev/null 2>&1) || o=failed; [[ $o == [01] ]] || die "ACL DELUSER agent failed"; CHANGES=$((CHANGES+1))   # L4a
  else info "flow_redis not running"; fi; }

step_etcdirs() { local p
  for p in /usr/local/bin/agent-claude /opt/claude-code /etc/agent-claude-code /etc/flowexec; do rmx "$p"; done
}

step_staging() { local n   # the repos only (staging/ itself goes with step bridge); re-push after a re-apply
  for n in "${REPOS[@]}"; do rmx "$BR/staging/$n.git"; done
  rmx "$SHAF"
  if [[ -d /etc/agent-bridge ]]; then run rmdir --ignore-fail-on-non-empty /etc/agent-bridge; else ok "absent /etc/agent-bridge"; fi; }   # L7

step_bridge() { guard_data
  if [[ -e $BR ]]; then   # L5, R2-5: data guard_data does not cover (/home/agent is named in step users)
    info "not guarded, lost on --apply: $BR/{plans,memory/inbox,reports,checkouts}"; fi
  rmx "$BR"; }

step_home700() {
  if [[ "$(stat -c %a "/home/$H")" == 750 ]]; then ok "/home/$H 750"; else run chmod 750 "/home/$H"; fi
}

step_bridgew() {
  if getent group bridgew >/dev/null; then run groupdel bridgew; else ok "absent group bridgew"; fi
}

step_users() { local u
  guard_data
  ! getent passwd agent >/dev/null || info "not guarded, lost on --apply: /home/agent (userdel -r)"
  for u in agent flowexec; do
    if getent passwd "$u" >/dev/null; then run userdel -r "$u"; else ok "absent user $u"; fi
  done
}

parse_args "$@"; steps_main
