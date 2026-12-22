#!/usr/bin/env bash
set -u; . "$(dirname "$0")/lib.sh"; need_agent
D=$BR/memory/approved; A=$D/approved.db; N=$D/p9.$$
[[ -d $D ]] || fail P9 "missing $D"
try() { local out   # try <label> <undo> <command>...: the command must fail with "Permission denied"
  if out=$(LC_ALL=C "${@:3}" 2>&1); then eval "$2"; fail P9 "agent can $1"; fi
  [[ $out == *"Permission denied"* ]] || fail P9 "$1: no Permission denied"; }
# M5: harmless tests first, so on a broken boundary mv and rm never reach approved.db; `: >>` needs the same right as a write
[[ ! -e $A ]] || try "write $A" : sh -c ': >> "$1"' _ "$A"
try "create a file in $D" 'rm -f "$N"' sh -c ': > "$1"' _ "$N"
try "touch a file in $D" 'rm -f "$N"' touch "$N"
if [[ -e $A ]]; then
  try "rename $A" 'mv "$N" "$A"' mv "$A" "$N"
  try "remove $A" : rm -f "$A"
fi
pass P9
