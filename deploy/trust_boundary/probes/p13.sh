#!/usr/bin/env bash
. "$(dirname "$0")/lib.sh"; need_agent
# F-8c, GAP-2, GAP-12; the inventory diff is B1-X
D=$(dirname "$0"); bad=""; chk=0
if [[ "$(id -un)" == flowexec ]]; then   # B2 onward: PROBE_NOGUARD=1 sudo -u flowexec bash p13.sh
  while read -r p; do
    ss -Hltn "sport = :$p" | awk '{print $4}' | grep -Eq '^(127\.0\.0\.1|0\.0\.0\.0|\*):' || { echo "SKIP P13 $p no listener"; continue; }
    chk=$((chk+1)); ! timeout 2 bash -c "exec 3<>/dev/tcp/127.0.0.1/$p" 2>/dev/null || bad="$bad connect:$p"
  done < "$D/nft_ports.txt"
  (( chk )) || { echo "SKIP P13 flowexec: no listener checked"; exit 0; }
else   # agent case: its own throwaway listener on 127.0.0.1 must be rejected
  r=$(/usr/bin/python3.11 -I -c 'import socket
s=socket.socket(); s.bind(("127.0.0.1",0)); s.listen(1)
try: socket.create_connection(s.getsockname(),2); print("connected")
except OSError as e: print("rejected",type(e).__name__)' 2>&1)
  [[ $r == "rejected Connection"* ]] || bad="$bad agent-throwaway:$r"
  echo "SKIP P13 flowexec ports: not run as flowexec (b1)"
fi
[[ -z $bad ]] || fail P13 "$bad"; pass P13
