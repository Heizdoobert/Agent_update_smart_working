#!/usr/bin/env bash
. "$(dirname "$0")/lib.sh"; need_agent
denied ls /home/alexheiz || fail P2 "agent can list /home/alexheiz"
denied cat /home/alexheiz/.bashrc || fail P2 "agent can read /home/alexheiz/.bashrc"
pass P2
