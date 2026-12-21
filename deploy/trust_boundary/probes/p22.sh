#!/usr/bin/env bash
. "$(dirname "$0")/lib.sh"; need_agent
[[ ${PROBE_NOGUARD:-} == 1 ]] || { echo "SKIP P22 uid agent cannot read staging (user runs it, UA-7)"; exit 0; }
bad=""; n=0; sd=$(cd / && git config --get-all safe.directory 2>/dev/null)   # H-2: every scope git honours (system, XDG, global)
grep -qE '\*|^\.$' <<< "$sd" && bad="$bad safe-wildcard"   # H-2/N-1: `*`, prefix wildcards such as <BR>/staging/*, and `.` (git: current dir)
[[ "$(meta "$BR/staging")" == "750 root:bridgew" ]] || bad="$bad staging-mode"   # E-65/Q2: only root creates or renames entries
for r in "$BR"/staging/*.git; do [[ -e $r || -L $r ]] || continue; n=$((n+1)); b=$(basename "$r")
  [[ -d $r && ! -L $r ]] || { bad="$bad $b:not-dir"; continue; }   # M-2: a file or symlink named *.git is not skipped
  [[ "$(meta "$r")" == "755 root:root" ]] || bad="$bad $b:top-mode"   # UD-1/E-58: root-owned top dir
  [[ "$(ls -A "$r" | LC_ALL=C sort | paste -sd' ')" == "HEAD config hooks objects refs" ]] || bad="$bad $b:top-entries"   # H-1: no commondir or other planted name
  for d in objects refs; do [[ "$(meta "$r/$d")" == "2770 root:bridgew" ]] || bad="$bad $b:$d-mode"; done
  for fm in config:644 HEAD:644 hooks:755; do [[ "$(meta "$r/${fm%:*}")" == "${fm#*:} root:root" ]] || bad="$bad $b:${fm%:*}-owner"; done
  [[ "$(cat "$r/HEAD" 2>/dev/null)" == "ref: refs/heads/staging-head-unused" ]] || bad="$bad $b:head-line"   # H-1: HEAD names a ref nobody pushes
  [[ -z "$(ls -A "$r/hooks" 2>/dev/null)" ]] || bad="$bad $b:hooks-nonempty"
  for kv in core.sharedRepository=group core.hooksPath=/dev/null receive.autogc=false gc.auto=0 receive.denyDeletes=true core.alternateRefsCommand=true; do
    [[ "$(git config --file "$r/config" "${kv%%=*}" 2>/dev/null)" == "${kv#*=}" ]] || bad="$bad $b:key-${kv%%=*}"; done
  [[ "$(grep -cxF "$r" <<< "$sd")" == 1 ]] || bad="$bad $b:safe-directory"   # M-9: exactly one exact entry per repo
  [[ "$(cut -c65- "$ETCB/staging.sha256" 2>/dev/null | grep -cxF -e "  $b/config" -e " *$b/config")" == 1 ]] || bad="$bad $b:sha-missing"   # M-1
done
(( n )) || bad="$bad no-repos"
(cd "$BR/staging" && sha256sum -c --strict --quiet "$ETCB/staging.sha256" >/dev/null 2>&1) || bad="$bad config-sha256"
[[ -z $bad ]] || fail P22 "${bad# }"; pass P22
