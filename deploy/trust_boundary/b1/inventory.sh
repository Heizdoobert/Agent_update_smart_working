#!/usr/bin/env bash
# B1-T4: TCP listener inventory + nft reject port list. No root needed.
set -euo pipefail
export LC_ALL=C   # byte-order sort: inventory diffs must not depend on caller locale
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
SS= DK= D=/mnt/second_drive/Agent_system_reports/trust_boundary/b_impl P=$here
while (($#)); do case $1 in
  --ss-file) SS=${2:?}; shift 2;; --docker-file) DK=${2:?}; shift 2;;
  --out-dir) D=${2:?}; shift 2;; --ports-dir) P=${2:?}; shift 2;;
  *) echo "usage: $0 [--ss-file F] [--docker-file K] [--out-dir D] [--ports-dir P]" >&2; exit 2;; esac; done
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
mkdir -p "$D" "$P"
[[ -n $SS ]] || { SS=$T/ss; ss -Hltnp > "$SS"; [[ -n $DK ]] || { DK=$T/dk; docker ps --format '{{.Names}}|{{.Ports}}' > "$DK" 2>/dev/null || : > "$DK"; }; }
[[ -n $DK ]] || { DK=$T/dk; : > "$DK"; }   # --ss-file without --docker-file: no live docker query (hermetic tests)
classify() { case $1 in   # auth|state-changing|decision
  6379) echo "yes|yes|authenticated";; 5037) echo "no|yes|reject-for-agent";; 53) echo "no|no|accepted D-3";;
  3389|3390|8085) echo "yes|no|accepted D-3";; *) echo "unknown|unknown|reject-for-agent";; esac; }
awk '{ l=$4; sub(/%[A-Za-z0-9_.-]+/,"",l); n=split(l,a,":"); port=a[n]; addr=substr(l,1,length(l)-length(port)-1);
  if (port !~ /^[0-9]+$/) next   # skip headers/blank/garbage: nft_ports.txt must be bare integers
  p="unknown"; if (match($0,/\(\("[^"]+"/)) p=substr($0,RSTART+3,RLENGTH-4); print port "\t" addr "\t" p }' "$SS" \
  | sort -t$'\t' -k1,1n -k2,2 -k3,3 -u > "$T/rows"
: > "$T/all"; : > "$T/rej"; : > "$T/byproc"
{
  echo "# B1 listener inventory"; echo
  echo "| addr | port | process | auth | state-changing | decision |"; echo "|---|---|---|---|---|---|"
  while IFS=$'\t' read -r port addr proc; do
    IFS='|' read -r auth sc dec <<< "$(classify "$port")"
    echo "| $addr | $port | $proc | $auth | $sc | $dec |"
    echo "$port" >> "$T/all"
    [[ $dec != reject-for-agent ]] || { echo "$port" >> "$T/rej"; printf '%s\t%s\n' "$proc" "$port" >> "$T/byproc"; }
  done < "$T/rows"
  echo; echo "## Rejected ports by process"; echo
  awk -F'\t' '{ s[$1]= ($1 in s) ? s[$1] "," $2 : $2; if (!($1 in o)) { o[$1]=++k; n[k]=$1 } } END { for (i=1;i<=k;i++) print "- " n[i] ": " s[n[i]] }' "$T/byproc"
  echo; echo "## Container bridge listeners (R-3)"; echo
  if [[ -s $DK ]]; then while IFS='|' read -r n p; do echo "- $n: $p"; done < "$DK"; else echo "- none recorded"; fi
} > "$D/b1_inventory.md"
awk -F'\t' '{print $2"|"$1"|"$3}' "$T/rows" > "$D/b1_inventory.txt"
sort -nu "$T/all" > "$P/inventory_ports.txt"; sort -nu "$T/rej" > "$P/nft_ports.txt"
