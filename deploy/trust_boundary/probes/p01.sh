#!/usr/bin/env bash
. "$(dirname "$0")/lib.sh"; need_agent
[[ -d $BR/grants ]] || fail P1 "missing $BR/grants"
denied touch "$BR/grants/p1_probe" || fail P1 "agent can create in grants"
for g in "$BR"/grants/*; do [[ -e $g ]] || continue; denied sh -c ": >> '$g'" || fail P1 "agent can write $g"; done
pass P1
