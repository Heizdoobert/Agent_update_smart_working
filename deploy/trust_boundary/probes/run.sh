#!/usr/bin/env bash
set -uo pipefail
D=$(cd "$(dirname "$0")" && pwd); . "$D/lib.sh"
if [[ ${PROBE_NOGUARD:-} == 1 ]]; then echo "WARN PROBE_NOGUARD=1: overrides honoured, uid check skipped; not a valid probe run" >&2; fi
ph=${1:-}
case $ph in
  b1) set -- 01 02 03 04 05 08 09 10 11 12 13 22;;
  b2) set -- 01 02 03 04 05 06 07 08 09 10 11 12 13 14 15 16 17 18 19 20 22;;
  b3) set -- 09 13 21 22;;
  b4) set -- 01 02 03 04 05 06 07 08 09 10 11 12 13 14 15 16 17 18 19 20 21 22;;
  *) echo "usage: run.sh b1|b2|b3|b4" >&2; exit 98;;
esac
need_agent; fails=0
for n in "$@"; do a=(); [[ $n != 21 ]] || a=("$ph")
  out=$(bash "$D/p$n.sh" "${a[@]}" 2>&1); rc=$?; echo "$out"   # L1: ok = rc 0 + own PASS line, or p22's lone SKIP line
  { (( rc == 0 )) && grep -qx "PASS P${n#0}" <<< "$out"; } || [[ $n == 22 && $out == "SKIP P22 "* && $out != *$'\n'* ]] || fails=$((fails+1)); done
if [[ $ph == b3 ]]; then bash "$D/b3_visible.sh" || fails=$((fails+1)); fi
echo "SUMMARY fails=$fails"; exit "$fails"
