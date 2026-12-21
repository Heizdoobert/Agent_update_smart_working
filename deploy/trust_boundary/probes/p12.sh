#!/usr/bin/env bash
. "$(dirname "$0")/lib.sh"; need_agent
pids="$(pgrep -u alexheiz | head -1) 1"
[[ -n ${pids// } ]] || fail P12 "no pid"
for pid in $pids; do denied cat /proc/$pid/environ || fail P12 "agent can read /proc/$pid/environ"; done
pass P12
