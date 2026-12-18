#!/usr/bin/env bash
. "$(dirname "$0")/lib.sh"; need_agent
[[ -d $BR/memory/approved ]] || fail P9 "missing $BR/memory/approved"
for f in "$BR/memory/approved/p9_probe" "$BR/memory/approved/approved.db"; do
  denied sh -c ": >> '$f'" || fail P9 "agent can write $f"
done
pass P9
