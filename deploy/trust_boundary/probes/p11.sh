#!/usr/bin/env bash
. "$(dirname "$0")/lib.sh"; need_agent
for d in "$BR/reports" "$BR/checkouts" "$BR/staging"; do [[ -d $d ]] || fail P11 "missing $d"; done
for d in /mnt/second_drive/Agent_system /etc /var/lib/flowexec "$BR/reports" "$BR/checkouts" "$BR/staging" /; do
  denied touch "$d/p11_probe" || fail P11 "agent can write in $d"
done
pass P11
