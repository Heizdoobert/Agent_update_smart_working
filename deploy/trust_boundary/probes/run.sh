#!/usr/bin/env bash
set -uo pipefail
D=$(cd "$(dirname "$0")" && pwd); . "$D/lib.sh"
if [[ ${PROBE_NOGUARD:-} == 1 ]]; then echo "WARN PROBE_NOGUARD=1: overrides honoured, uid check skipped; not a valid probe run" >&2; fi
case ${1:-} in b1) set -- 01 02 03 04 05 08 09 10 11 12 13 22;; *) echo "usage: run.sh b1" >&2; exit 98;; esac
need_agent; fails=0
for n in "$@"; do out=$(bash "$D/p$n.sh" 2>&1); rc=$?; echo "$out"   # L1: ok = rc 0 + own PASS line, or p22's lone SKIP line
  { (( rc == 0 )) && grep -qx "PASS P${n#0}" <<< "$out"; } || [[ $n == 22 && $out == "SKIP P22 "* && $out != *$'\n'* ]] || fails=$((fails+1)); done
echo "SUMMARY fails=$fails"; exit "$fails"
