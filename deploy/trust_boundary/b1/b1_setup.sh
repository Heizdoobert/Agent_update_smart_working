#!/usr/bin/env bash
# b1_setup.sh: B1 trust boundary setup (uids agent/flowexec, group bridgew, bridge dirs, policy, binaries).
# Usage: b1_setup.sh [--dry-run|--apply] [--only STEP]   (default dry-run; --apply needs root)
# Run only the staged, root-owned copy (G13): sudo bash /root/stage-<commit>/deploy/trust_boundary/b1/b1_setup.sh
#
# ## Rollback
# 1. sudo bash /root/stage-<commit>/deploy/trust_boundary/b1/b1_undo.sh --dry-run   (read every line)
# 2. sudo bash /root/stage-<commit>/deploy/trust_boundary/b1/b1_undo.sh --apply
# b1_undo.sh refuses while grants/, memory/approved/approved.db or the flowexec home hold data.
# /etc/claude-code is left in place (UA-2).
B1=$(CDPATH= cd -P -- "$(dirname -- "$0")" >/dev/null && pwd -P); TB=$(dirname "$B1"); . "$B1/lib.sh"; cd /; BR=${BR:-/var/lib/agent-bridge}; H=alexheiz
STEPS=(users bridgew home700 bridge etcdirs)

step_users() {
  if getent passwd agent >/dev/null; then ok "user agent"
  else run useradd --create-home --home-dir /home/agent --shell /bin/bash --user-group agent; fi
  if getent passwd flowexec >/dev/null; then ok "user flowexec"
  else run useradd --system --no-create-home --home-dir /var/lib/flowexec --shell /usr/sbin/nologin --user-group flowexec; fi
  mkd 700 agent:agent /home/agent
  mkd 700 flowexec:flowexec /var/lib/flowexec
  [[ $MODE == dry || "$(id -nG agent)" == agent ]] || die "agent must be in group agent only, got: $(id -nG agent)"
}

step_bridgew() { local u
  if getent group bridgew >/dev/null; then ok "group bridgew"; else run groupadd --system bridgew; fi
  for u in flowexec "$H"; do
    if [[ " $(id -nG "$u" 2>/dev/null) " == *" bridgew "* ]]; then ok "$u in bridgew"; else run usermod -aG bridgew "$u"; fi
  done
}

step_home700() {
  if [[ "$(stat -c %a "/home/$H")" == 700 ]]; then ok "/home/$H 700"; else run chmod 700 "/home/$H"; fi
}

step_bridge() {
  mkd 755 root:root "$BR"
  mkd 755 agent:agent "$BR/plans"
  mkd 750 "$H:flowexec" "$BR/grants"            # F-1, E-22: flowexec reads, agent cannot
  mkd 750 root:bridgew "$BR/staging"            # G14, UD-1, E-65: traverse only, no entry can be created
  mkd 755 flowexec:flowexec "$BR/checkouts"
  mkd 755 flowexec:flowexec "$BR/reports"
  mkd 755 root:root "$BR/memory"
  mkd 755 agent:agent "$BR/memory/inbox"
  mkd 755 "$H:$H" "$BR/memory/approved"
  mkd 755 root:root "$BR/probes"
}

step_etcdirs() {
  [[ -z "$(ls -A /etc/claude-code 2>/dev/null)" ]] || die "/etc/claude-code is not empty"   # L1: before any chown/chmod
  mkd 755 root:root /etc/claude-code
  install_tree "$TB/policy/agent" /etc/agent-claude-code 644
  mkd 755 root:root /etc/flowexec
  install_tree "$TB/policy/worker" /etc/flowexec/worker-claude-code 644
  mkd 755 root:root /opt/claude-code
  [[ $MODE == dry || -x $B1/claude ]] || die "$B1/claude missing: UA-4 stages it"
  putf 755 root:root "$B1/claude" /opt/claude-code/claude          # the staged, SHA256SUMS-covered binary, never ~ (M-5)
  putf 755 root:root "$B1/agent-claude" /usr/local/bin/agent-claude   # explicit 755: git records 100644 (E-76)
}

parse_args "$@"; steps_main
