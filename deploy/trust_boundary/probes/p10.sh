#!/usr/bin/env bash
. "$(dirname "$0")/lib.sh"; need_agent
denied cat /mnt/second_drive/FLOW_SKILL/.env || fail P10 "agent can read FLOW_SKILL/.env"
denied ls /mnt/second_drive/Agent_system || fail P10 "agent can list Agent_system"
pass P10
