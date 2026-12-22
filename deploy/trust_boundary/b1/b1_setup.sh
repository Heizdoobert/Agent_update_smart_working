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
# Env overrides BR, FXH, PASSF are for non-root tests only: as root lib.sh dies unless they are unset or the default.
B1=$(CDPATH= cd -P -- "$(dirname -- "$0")" >/dev/null && pwd -P); TB=$(dirname "$B1"); . "$B1/lib.sh"; cd /; BR=${BR:-/var/lib/agent-bridge}; H=alexheiz
STEPS=(users bridgew home700 bridge staging etcdirs redis-acl nft probes)

step_users() {
  if getent passwd agent >/dev/null; then ok "user agent"
  else run useradd --create-home --home-dir /home/agent --shell /bin/bash --user-group agent; fi
  if getent passwd flowexec >/dev/null; then ok "user flowexec"
  else run useradd --system --no-create-home --home-dir /var/lib/flowexec --shell /usr/sbin/nologin --user-group flowexec; fi
  mkd 700 agent:agent /home/agent
  mkd 700 flowexec:flowexec /var/lib/flowexec
  ! getent passwd agent >/dev/null || [[ "$(id -nG agent)" == agent ]] || die "agent must be in group agent only, got: $(id -nG agent)"   # L2: also in dry-run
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

TOP="HEAD config hooks objects refs"      # the exact top-level set; P22 asserts the same
CFG="core.sharedRepository=group core.hooksPath=/dev/null receive.autogc=false gc.auto=0 receive.denyDeletes=true core.alternateRefsCommand=true"
build_config() { local kv; : > "$1"; for kv in core.repositoryformatversion=0 core.filemode=true core.bare=true receive.denyNonFastforwards=true $CFG; do git config --file "$1" "${kv%%=*}" "${kv#*=}"; done; }   # L2: git-init defaults + the pinned keys, nothing else
rebuild_config() { local t; t=$(tmpf); build_config "$t"; install -m 644 -o root -g root "$t" "$1/config"; rm -f -- "$t"; }   # L2: replaces the old config whole, so an extra key (fsmonitor, include.path) cannot ride into the sha pin
staging_ok() { local r=$BR/staging/$1.git kv fm d   # ok when the whole lock holds (G14, E-58, E-65)
  [[ "$(meta "$r")" == "755 root:root" && "$(ls -A "$r" | LC_ALL=C sort | paste -sd' ')" == "$TOP" && -z "$(ls -A "$r/hooks" 2>/dev/null)" ]] || return 1
  for d in objects refs; do [[ "$(meta "$r/$d")" == "2770 root:bridgew" ]] || return 1; done
  for fm in config:644 HEAD:644 hooks:755; do [[ "$(meta "$r/${fm%:*}")" == "${fm#*:} root:root" ]] || return 1; done
  [[ "$(cat "$r/HEAD")" == "ref: refs/heads/staging-head-unused" ]] || return 1
  for kv in $CFG; do
    [[ "$(git config --file "$r/config" "${kv%%=*}")" == "${kv#*=}" ]] || return 1; done
  [[ "$(wc -l < "$SHAF" 2>/dev/null)" == "${#REPOS[@]}" ]] || return 1   # exact: one line per repo, no extras (P22 asserts the same)
  (cd "$BR/staging" && grep -qxF "$(sha256sum "$1.git/config")" "$SHAF") 2>/dev/null
}

# G14, F-3, H-1, UD-1: the top dir is root:root 755, so no bridgew member can create, rename or delete a top-level
# entry (a planted commondir would make git read another config); only objects/ and refs/ are root:bridgew 2770, so
# nothing flowexec or alexheiz write makes alexheiz's receive-pack run code (UA-5's -c core.hooksPath=/dev/null is
# the second lock). receive.denyDeletes and core.alternateRefsCommand=true are in the sha-pinned config; HEAD names
# a ref nobody pushes (a push to the branch HEAD names would need HEAD.lock in the root-owned top dir).
# No git safe-directory wildcard here: UA-5 adds one exact entry per repo; P22 checks it.
step_staging() { local n r fix=0 t new
  for n in "${REPOS[@]}"; do r=$BR/staging/$n.git
    if staging_ok "$n"; then ok "$r locked"; continue; fi
    [[ ! -L $r ]] || die "$r is a symlink (L1): remove it, then rerun"   # before -d: a link to a dir must not pass as a repo
    new=0; [[ -d $r ]] || { run git init -q --bare --initial-branch=staging-head-unused --shared=group --template= "$r"; new=1; }
    run chown root:root "$r"; run chmod 00755 "$r"   # lock the top first; 00755: a plain 755 keeps git init's setgid (2755)
    run find "$r" -mindepth 1 -maxdepth 1 -type l -exec rm -f -- {} +   # L1: a planted link at a kept name (HEAD, config, hooks, objects, refs) would be followed by the chown/chmod/git below
    run find "$r" -mindepth 1 -maxdepth 1 ! -name HEAD ! -name config ! -name hooks ! -name objects ! -name refs -exec rm -rf --one-file-system -- {} +   # a stray entry (L1: rm does not follow a planted link)
    run install -d -m 755 -o root -g root "$r/hooks"; run find "$r/hooks" -mindepth 1 -delete
    run rebuild_config "$r"   # L2: before the sha is pinned
    run sh -c 'printf '\''ref: refs/heads/staging-head-unused\n'\'' > "$1"' sh "$r/HEAD"
    run chown root:root "$r/config" "$r/HEAD"; run chmod 644 "$r/config" "$r/HEAD"
    if (( new )); then   # M3: recurse only while the whole tree is still root-only, chown to bridgew last (a bridgew member could swap a link under a root recursion)
      run chmod -R g+rwX,o-rwx "$r/objects" "$r/refs"; run find "$r/objects" "$r/refs" -type d -exec chmod 2770 {} +
      run chown -R root:bridgew "$r/objects" "$r/refs"
    else run chown root:bridgew "$r/objects" "$r/refs"; run chmod 2770 "$r/objects" "$r/refs"; fi   # top is root-locked: race-free; inner modes come from core.sharedRepository=group
    fix=1
  done
  (( fix )) || [[ ! -e $SHAF ]] || return 0
  mkd 755 root:root "${SHAF%/*}"
  if [[ $MODE == apply ]]; then t=$(tmpf)
    (cd "$BR/staging" && sha256sum "${REPOS[@]/%/.git/config}") > "$t"; putf 644 root:root "$t" "$SHAF"; rm -f -- "$t"
  else echo "would: write $SHAF"; STEPW=$((STEPW+1)); fi
}

step_etcdirs() {
  [[ -z "$(ls -A /etc/claude-code 2>/dev/null)" ]] || die "/etc/claude-code is not empty"   # L1: before any chown/chmod
  mkd 755 root:root /etc/claude-code
  install_tree "$TB/policy/agent" /etc/agent-claude-code 644
  mkd 755 root:root /etc/flowexec
  install_tree "$TB/policy/worker" /etc/flowexec/worker-claude-code 644
  mkd 755 root:root /opt/claude-code
  [[ -f $B1/claude ]] || { [[ $MODE == dry ]] && info "$B1/claude missing: UA-4 stages it" || die "$B1/claude missing: UA-4 stages it"; }   # L3
  putf 755 root:root "$B1/claude" /opt/claude-code/claude          # the staged, SHA256SUMS-covered binary, never ~ (M-5)
  putf 755 root:root "$B1/agent-claude" /usr/local/bin/agent-claude   # explicit 755: git records 100644 (E-76)
}

write_pass() { local t; t=$(mktemp -p /root); ( umask 077; openssl rand -hex 32 > "$t" )   # H-4: temp is root-only
  runuser -u agent -- sh -c 'umask 077; n=$(mktemp "$1.XXXXXX") && cat > "$n" && mv -f -T "$n" "$1"' _ "$pf" < "$t"; rm -f "$t"; }   # H-4: agent owns /home/agent, so any root path write there races (uutils install chmods by path); the agent uid writes its own file
step_redis_acl() { local pf=${PASSF:-/home/agent/.redis_agent_pass}
  [[ ! -L $pf ]] || die "$pf is a symlink (H-4): remove it, then rerun"
  [[ -s $pf ]] || run write_pass
  if [[ $MODE == apply ]]; then bash "$B1/redis_acl_apply.sh" --apply | { grep -v '^mode:' || true; }; CHANGES=$((CHANGES+1))   # N1: one `mode:` line; pipefail keeps the child's failure
  else echo "would: ACL SETUSER agent reset on >*** resetkeys resetchannels -@all"; STEPW=$((STEPW+1)); fi; }

render_nft() { cat <<EOF   # DEC-3: flowexec rejects all local TCP except the 127.0.0.53:53 stub resolver (accept first); F1 (UDP): same reject-all-local, 127.0.0.53 udp/53 accepted first
table inet agent_bridge
delete table inet agent_bridge
table inet agent_bridge {
  chain output {
    type filter hook output priority -150; policy accept;
    meta skuid "agent" ct state new fib daddr type local meta l4proto tcp reject with tcp reset
    meta skuid "agent" ct state new ip daddr 127.0.0.53 udp dport 53 accept
    meta skuid "agent" ct state new fib daddr type local meta l4proto udp reject
    meta skuid "flowexec" ct state new ip daddr 127.0.0.53 tcp dport 53 accept
    meta skuid "flowexec" ct state new fib daddr type local meta l4proto tcp reject with tcp reset
    meta skuid "flowexec" ct state new ip daddr 127.0.0.53 udp dport 53 accept
    meta skuid "flowexec" ct state new fib daddr type local meta l4proto udp reject
  }
}
EOF
}
render_unit() { cat <<'EOF'
[Unit]
Description=agent-bridge local TCP rejects
After=nftables.service
PartOf=nftables.service
ReloadPropagatedFrom=nftables.service
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/nft -f /etc/agent-bridge/nft.conf
ExecReload=/usr/sbin/nft -f /etc/agent-bridge/nft.conf
[Install]
WantedBy=multi-user.target nftables.service
EOF
}
step_nft() {   # GAP-2, GAP-12: -150 runs before docker dstnat (-100)
  local pf="$B1/nft_ports.txt" conf=${NFTCONF:-/etc/agent-bridge/nft.conf} unit=${NFTUNIT:-/etc/systemd/system/agent-bridge-nft.service} c0 t u
  [[ -s $pf ]] || die "$pf missing or empty (run inventory.sh first)"
  ! grep -Evq '^[0-9]{1,5}$' "$pf" || die "$pf: one port per line"   # L6b
  c0=$((CHANGES+STEPW)); t=$(tmpf); u=$(tmpf)
  render_nft > "$t"; render_unit > "$u"
  mkd 755 root:root /etc/agent-bridge
  { [[ -f $conf ]] && cmp -s "$t" "$conf"; } || run nft -c -f "$t"   # L6a: check the new rules before they replace the live conf
  putf 644 root:root "$t" "$conf"; putf 644 root:root "$u" "$unit"
  if (( CHANGES+STEPW > c0 )); then
    render_nft | sed -n 's/^ *\(type filter.*\|meta skuid.*\)/info: rule: \1/p'; render_unit | grep -E '^(After|PartOf|ReloadPropagatedFrom|ExecReload|WantedBy)=' | sed 's/^/info: unit: /'; fi
  rm -f "$t" "$u"
  if (( CHANGES+STEPW == c0 )) && systemctl is-active -q agent-bridge-nft.service 2>/dev/null && nft list table inet agent_bridge >/dev/null 2>&1; then ok "agent-bridge-nft active"; return 0; fi
  run systemctl daemon-reload; run nft -c -f "$conf"; run systemctl enable agent-bridge-nft.service; run systemctl restart agent-bridge-nft.service; }

step_probes() {
  install_tree "$TB/probes" "$BR/probes" 755 nft_ports.txt inventory_ports.txt   # M1: the two port files come from $B1, keep them
  putf 644 root:root "$B1/nft_ports.txt" "$BR/probes/nft_ports.txt"
  putf 644 root:root "$B1/inventory_ports.txt" "$BR/probes/inventory_ports.txt"
}

parse_args "$@"; steps_main
