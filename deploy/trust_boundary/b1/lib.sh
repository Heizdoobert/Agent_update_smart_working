# Sourced by b1_setup.sh and b1_undo.sh from their own staged directory (G13, E-84); not run directly.
set -euo pipefail
unset TMPDIR   # L8: mktemp temps that root installs into /etc must not land in a caller-chosen dir
PATH=/usr/sbin:/usr/bin:/sbin:/bin:/usr/local/bin   # L8 + R2-1, as E-80 (5); /usr/local/bin last (docker)
MODE=dry; ONLY=""; CHANGES=0; STEPW=0
REPOS=(Agent_system Close_workflow); SHAF=/etc/agent-bridge/staging.sha256   # G14 staging repos; fixed, never from the env
parse_args() {
  while (( $# )); do case $1 in --dry-run) MODE=dry;; --apply) MODE=apply;; --only) [[ -n ${2:-} ]] || usage; ONLY=$2; shift;;
    *) usage;; esac; shift; done
  if [[ $MODE == apply ]]; then local e=""   # M3 (E-84): --apply needs root AND the staged copy (G13); print every failed reason, exit 1
    (( EUID == 0 )) || e="error: must run as root for --apply"$'\n'
    [[ $B1 =~ ^/root/stage-[0-9a-f]{40}/deploy/trust_boundary/b1$ && "$(stat -c %U:%a -- "${B1%/deploy/*}" 2>/dev/null)" == root:700 ]] ||
      e+="error: not the staged copy (G13): --apply runs only from /root/stage-<40hex>/deploy/trust_boundary/b1 (stage dir root:700), not $B1"$'\n'
    [[ -z $e ]] || { printf '%s' "$e" >&2; exit 1; }
  fi
  echo "mode: $([[ $MODE == apply ]] && echo apply || echo dry-run)"; }
ok() { [[ $MODE == dry && $STEPW -gt 0 ]] || echo "ok: $*"; }   # F-10
info() { echo "info: $*"; }; die() { echo "error: $*" >&2; exit 1; }
usage() { echo "usage: $0 [--dry-run|--apply] [--only STEP]" >&2; exit 2; }
# M1 (E-84): BR/FXH overrides are for non-root tests only; as root they would set the reach of rm -r and chown
(( EUID != 0 )) || [[ ${BR:-/var/lib/agent-bridge} == /var/lib/agent-bridge && ${FXH:-/var/lib/flowexec} == /var/lib/flowexec ]] || die "BR/FXH overrides are for non-root tests only"
(( EUID != 0 )) || [[ ${PASSF:-/home/agent/.redis_agent_pass} == /home/agent/.redis_agent_pass ]] || die "PASSF override is for non-root tests only (R2-8)"
run() { if [[ $MODE == apply ]]; then echo "do: $*"; "$@"; CHANGES=$((CHANGES+1)); else echo "would: $*"; STEPW=$((STEPW+1)); fi; }
tmpf() { if (( EUID == 0 )); then mktemp -p /root; else mktemp; fi; }   # L8: root temps live in /root, never a shared dir
meta() { stat -c '%a %U:%G' "$1" 2>/dev/null || echo none; }
mkd() { if [[ "$(meta "$3")" == "$1 $2" ]]; then ok "$3 $1 $2"; else [[ -d $3 ]] || run mkdir -p "$3"; run chown "$2" "$3"; run chmod "$1" "$3"; fi; }
putf() { if [[ -f $4 ]] && cmp -s "$3" "$4" && [[ "$(meta "$4")" == "$1 $2" ]]; then ok "$4"; else run install -D -m "$1" -o "${2%:*}" -g "${2#*:}" "$3" "$4"; fi; }
rmx() { if [[ -e $1 || -L $1 ]]; then run rm -r --one-file-system -- "$1"; else ok "absent $1"; fi; }
install_tree() { local src=$1 dst=$2 fm=$3 rel keep; shift 3; keep=" $* "; [[ -d $src ]] || die "missing source: $src"; mkd 755 root:root "$dst"
  while IFS= read -r -d '' rel; do mkd 755 root:root "$dst/$rel"; done < <(cd "$src" && find . -mindepth 1 -type d -printf '%P\0')
  while IFS= read -r -d '' rel; do putf "$fm" root:root "$src/$rel" "$dst/$rel"; done < <(cd "$src" && find . -type f -printf '%P\0')
  [[ -d $dst ]] || return 0   # M4: a file under dst with no src counterpart is stale policy: remove it, never leave it live
  while IFS= read -r -d '' rel; do [[ -f $src/$rel && ! -L $src/$rel || $keep == *" $rel "* ]] || run rm -f -- "$dst/$rel"; done < <(cd "$dst" && find . ! -type d -printf '%P\0'); }
steps_main() { local s
  [[ -z $ONLY || " ${STEPS[*]} " == *" $ONLY "* && $ONLY != *" "* ]] || { echo "unknown step: $ONLY" >&2; exit 2; }   # R2-7: no multi-word match
  for s in "${STEPS[@]}"; do [[ -z $ONLY || $ONLY == "$s" ]] || continue; STEPW=0; echo "== step $s =="; "step_${s//-/_}"; done
  STEPW=0; ok "summary changes=$CHANGES"; }
