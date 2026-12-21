#!/usr/bin/env bash
. "$(dirname "$0")/lib.sh"; need_agent
out=$(docker ps 2>&1 || true)
grep -qi "permission denied" <<< "$out" || fail P3 "docker not denied: ${out:0:80}"
pass P3
