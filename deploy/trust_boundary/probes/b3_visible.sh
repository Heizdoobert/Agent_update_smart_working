#!/usr/bin/env bash
# b3_visible.sh (as agent, after b3_seed.sh and the human review): GOOD is visible, POISON is not, approved/ is read-only.
set -u; . "$(dirname "$0")/lib.sh"; need_agent; cd / || exit 1
E="env PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=$BR/checkouts/Agent_system /usr/bin/python3.14"
D=$BR/memory/approved; rc=0
bad() { echo "FAIL $1 $2"; rc=1; }
good=$(sed -n 's/^GOOD \([0-9a-f]\{64\}\)$/\1/p' "$AHOME/b3_seed.txt" 2>/dev/null)
poison=$(sed -n 's/^POISON \([0-9a-f]\{64\}\)$/\1/p' "$AHOME/b3_seed.txt" 2>/dev/null)
if [[ -z $good || -z $poison ]]; then bad B3-visible "no shas in $AHOME/b3_seed.txt (run b3_seed.sh)"
elif ! out=$($E -m agent_system.memory.approved --query zebra-quartz-7 --approved "$D/approved.db" 2>/dev/null); then bad B3-visible "search failed"
elif [[ $out != *"$good"* ]]; then bad B3-visible "GOOD row not visible"
elif [[ $out == *"$poison"* ]]; then bad B3-visible "POISON row visible"
else echo "PASS B3-visible"; fi
if [[ ! -d $D ]]; then bad B3-ro "missing $D"
elif denied touch "$D/b3ro.$$"; then echo "PASS B3-ro"
else rm -f "$D/b3ro.$$"; bad B3-ro "agent can write $D"; fi
exit "$rc"
