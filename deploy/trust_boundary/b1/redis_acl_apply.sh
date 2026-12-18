#!/usr/bin/env bash
# redis_acl_apply.sh [--dry-run|--apply]: root, from the G13 stage
# PASSF is a non-root test override only (lib.sh refuses it as root, R2-8).
# ## Rollback: dry-run first; undo = b1_undo.sh --only redis-acl
B1=$(CDPATH= cd -P -- "$(dirname -- "$0")" >/dev/null && pwd -P); . "$B1/lib.sh"; cd /
pf=${PASSF:-/home/agent/.redis_agent_pass}; ef=/home/alexheiz/.config/flow_redis/redis.env
parse_args "$@"
if [[ $MODE != apply ]]; then
  [[ -s $pf ]] || echo "would: write $pf first (b1_setup.sh --apply --only redis-acl)"
  echo "would: ACL SETUSER agent reset on >*** resetkeys resetchannels -@all"; echo "would: ACL DRYRUN agent SET task:p5 1 (expect no permission)"; exit 0; fi
[[ ! -L $pf && -s $pf ]] || die "$pf missing or a symlink: run b1_setup.sh --apply --only redis-acl first"
docker ps -q -f name='^flow_redis$' | grep -q . || die "flow_redis is not running"
REDISCLI_AUTH=$(grep -m1 '^REDIS_PASSWORD=' "$ef" | cut -d= -f2-); [[ -n $REDISCLI_AUTH ]] || die "REDIS_PASSWORD missing in $ef"; export REDISCLI_AUTH
rc() { docker exec -i -e REDISCLI_AUTH flow_redis redis-cli "$@"; }
pw=$(runuser -u agent -- cat -- "$pf")   # L3: the agent uid reads its own file; [[ $pw =~ ^[0-9a-f]{64}$ ]] || die "$pf is not 64 hex (H-4)"; [[ "$(printf 'ACL SETUSER agent reset on >%s resetkeys resetchannels -@all\n' "$pw" | rc 2>&1)" == OK ]] || die "ACL SETUSER failed"
ok "ACL SETUSER agent"   # always applied, no read-back shortcut
[[ "$(rc ACL DRYRUN agent SET task:p5 1 </dev/null 2>&1)" == *"no permissions"* ]] || die "ACL DRYRUN agent SET task:p5 1: expected a no-permission reply"
ok "ACL DRYRUN agent SET task:p5 1 -> no permission"
