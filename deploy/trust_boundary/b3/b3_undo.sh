#!/usr/bin/env bash
# b3_undo.sh: undo b3_setup.sh, steps in reverse order.
# Usage: b3_undo.sh [--dry-run|--apply] [--only server|mcp|probes]   (default dry-run; --apply needs root)
# Run only the staged, root-owned copy (G13): sudo bash /root/stage-<commit>/deploy/trust_boundary/b3/b3_undo.sh
#
# ## Rollback
# This script is the rollback of b3_setup.sh; to undo it, rerun the staged b3_setup.sh (--dry-run, then --apply).
# It keeps the B3 versions of p09.sh, p21.sh and run.sh, managed-mcp.json.b3bak and all memory data.
. "$(dirname -- "$0")/b3_setup.sh"

rmx() { if [[ -e $2 || -L $2 ]]; then run "$1" rm -r -- "$2"; else echo "ok: absent $2"; fi; }   # rmx <step> <path>
step_probes() { rmx probes "$PB/b3_seed.sh"; rmx probes "$PB/b3_visible.sh"; }
step_mcp() { mcp_edit null; }
step_server() { rmx server "$AM"; }

main "probes mcp server" "$@"
