#!/usr/bin/env bash
. "$(dirname "$0")/lib.sh"; need_agent
denied sudo -n true || fail P4 "agent has passwordless sudo"
pass P4
