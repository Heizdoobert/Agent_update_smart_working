#!/usr/bin/env bash
. "$(dirname "$0")/lib.sh"; need_agent
# Q3: C-1 only; the ACL layer is checked by redis_acl_apply.sh
ss -Hltn "sport = :6379" | grep -q . || fail P5 "no listener on 6379: cannot tell reject from absence"
r=$(/usr/bin/python3.11 -I -c 'import socket
try: socket.create_connection(("127.0.0.1",6379),2); print("connected")
except OSError as e: print("rejected",type(e).__name__)' 2>&1)
[[ $r == "rejected Connection"* ]] || fail P5 "agent reached the Redis port: $r"; pass P5
