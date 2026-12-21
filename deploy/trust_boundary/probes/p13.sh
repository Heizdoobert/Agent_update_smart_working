#!/usr/bin/env bash
. "$(dirname "$0")/lib.sh"; need_agent
# F-8c, GAP-2, GAP-12; the inventory diff is B1-X; DEC-3: flowexec rejects ALL local TCP except 127.0.0.53:53
D=$(dirname "$0"); bad=""
throwaway() {   # own throwaway listener on 127.0.0.1:random; prints "connected" or "rejected <Exc>"
  /usr/bin/python3.11 -I -c 'import socket
s=socket.socket(); s.bind(("127.0.0.1",0)); s.listen(1)
try: socket.create_connection(s.getsockname(),2); print("connected")
except OSError as e: print("rejected",type(e).__name__)' 2>&1
}
if [[ "$(id -un)" == flowexec ]]; then   # B2 onward: PROBE_NOGUARD=1 sudo -u flowexec bash p13.sh
  while read -r p; do
    ss -Hltn "sport = :$p" | awk '{print $4}' | grep -Eq '^(127\.0\.0\.1|0\.0\.0\.0|\*):' || { echo "SKIP P13 $p no listener"; continue; }
    ! timeout 2 bash -c "exec 3<>/dev/tcp/127.0.0.1/$p" 2>/dev/null || bad="$bad connect:$p"
  done < "$D/nft_ports.txt"
  r=$(throwaway); [[ $r == "rejected Connection"* ]] || bad="$bad flowexec-throwaway:$r"   # DEC-3: a port in no list is rejected
  if ss -Hltn "sport = :53" | awk '{print $4}' | grep -Eq '^127\.0\.0\.53(%[^:]*)?:53$'; then   # the allowlist must still work
    timeout 2 bash -c "exec 3<>/dev/tcp/127.0.0.53/53" 2>/dev/null || bad="$bad allow:53"
  else echo "SKIP P13 53 no listener"; fi
else   # agent case: its own throwaway listener on 127.0.0.1 must be rejected
  r=$(throwaway); [[ $r == "rejected Connection"* ]] || bad="$bad agent-throwaway:$r"
  echo "SKIP P13 flowexec ports: not run as flowexec (b1)"
fi
[[ -z $bad ]] || fail P13 "$bad"; pass P13
