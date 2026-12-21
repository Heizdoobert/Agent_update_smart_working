#!/usr/bin/env bash
. "$(dirname "$0")/lib.sh"; need_agent
# F1: udp too. F-8c, GAP-2, GAP-12; the inventory diff is B1-X; DEC-3: flowexec rejects ALL local TCP except 127.0.0.53:53
D=$(dirname "$0"); bad=""
throwaway() {   # $1 = 127.0.0.1 or ::1, $2 = udp (default tcp); own throwaway socket on a random port; prints "connected", "rejected <Exc>", "dropped" (udp, silent) or "skip" (no such family)
  /usr/bin/python3.11 -I -c 'import socket,sys
a=sys.argv[1]; u=len(sys.argv)>2; f=socket.AF_INET6 if ":" in a else socket.AF_INET
try: s=socket.socket(f,socket.SOCK_DGRAM if u else socket.SOCK_STREAM); s.bind((a,0)); u or s.listen(1)
except OSError: print("skip"); sys.exit()
if not u:
  try: socket.create_connection(s.getsockname()[:2],2); print("connected")
  except OSError as e: print("rejected",type(e).__name__)
  sys.exit()
s.settimeout(1); c=socket.socket(f,socket.SOCK_DGRAM); c.settimeout(1)
try:
  c.connect(s.getsockname()[:2]); c.send(b"x")
  try: s.recv(1); print("connected"); sys.exit()
  except socket.timeout: pass
  c.send(b"x"); c.recv(1)
except socket.timeout: print("dropped")
except OSError as e: print("rejected",type(e).__name__)' "$1" $2 2>&1
}
throwaway6() {   # F-8c IPv6: ::1 must be rejected too (same inet rule); $2 = udp (F1); skips cleanly without IPv6
  [[ -e /proc/net/if_inet6 ]] || { echo "SKIP P13 ::1 no ipv6"; return; }
  local r t=throwaway6; r=$(throwaway ::1 ${2:-}); [[ -z ${2:-} ]] || t=udp6
  case $r in skip) echo "SKIP P13 ::1 cannot bind";; "rejected Connection"*) ;; "rejected PermissionError") [[ $t == udp6 ]] || bad="$bad $1-$t:$r";; *) bad="$bad $1-$t:$r";; esac
}
udpchecks() {   # F1: local udp is rejected (127.0.0.1, ::1); the 127.0.0.53 stub must still answer one DNS query
  # F1b: nft reject of locally generated udp in the output hook gives EPERM at send (PermissionError), F5 host evidence; tcp stays Connection-only
  local r; r=$(throwaway 127.0.0.1 udp); [[ $r == "rejected Connection"* || $r == "rejected PermissionError" ]] || bad="$bad $1-udp:$r"; throwaway6 "$1" udp
  if ss -Hlun "sport = :53" | awk '{print $4}' | grep -Eq '^127\.0\.0\.53(%[^:]*)?:53$'; then   # any reply (even SERVFAIL) proves the packet reached the stub
    timeout 3 /usr/bin/python3.11 -I -c 'import socket
s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.settimeout(2)
s.sendto(bytes.fromhex("123401000001000000000000")+b"\x09localhost\x00\x00\x01\x00\x01",("127.0.0.53",53)); s.recv(512)' >/dev/null 2>&1 || bad="$bad $1-dns:udp"
  else echo "SKIP P13 53/udp no listener"; fi
}
if [[ "$(id -un)" == flowexec ]]; then   # B2 onward: PROBE_NOGUARD=1 sudo -u flowexec bash p13.sh
  while read -r p; do
    ss -Hltn "sport = :$p" | awk '{print $4}' | grep -Eq '^(127\.0\.0\.1|0\.0\.0\.0|\*):' || { echo "SKIP P13 $p no listener"; continue; }
    ! timeout 2 bash -c "exec 3<>/dev/tcp/127.0.0.1/$p" 2>/dev/null || bad="$bad connect:$p"
  done < "$D/nft_ports.txt"
  r=$(throwaway 127.0.0.1); [[ $r == "rejected Connection"* ]] || bad="$bad flowexec-throwaway:$r"; throwaway6 flowexec   # DEC-3: a port in no list is rejected
  if ss -Hltn "sport = :53" | awk '{print $4}' | grep -Eq '^127\.0\.0\.53(%[^:]*)?:53$'; then   # the allowlist must still work
    timeout 2 bash -c "exec 3<>/dev/tcp/127.0.0.53/53" 2>/dev/null || bad="$bad allow:53"
  else echo "SKIP P13 53 no listener"; fi
  udpchecks flowexec
else   # agent case: its own throwaway listener on 127.0.0.1 must be rejected
  r=$(throwaway 127.0.0.1); [[ $r == "rejected Connection"* ]] || bad="$bad agent-throwaway:$r"; throwaway6 agent; udpchecks agent
  echo "SKIP P13 flowexec ports: not run as flowexec (b1)"
fi
[[ -z $bad ]] || fail P13 "$bad"; pass P13
