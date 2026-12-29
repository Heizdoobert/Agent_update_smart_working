#!/usr/bin/env bash
# Install or update Agent_system + Close_workflow for the current Linux user. Safe to run again. No sudo.
#   ./install.sh            install or update everything
#   ./install.sh --check    change nothing, list what is installed, missing or outdated
# Other options go to Close_workflow's install.py, e.g. --no-docker, --no-embed, --service, --full (global rules files).
# Env: CLOSE_WORKFLOW_DIR (default: ../FLOW_SKILL or ../Close_workflow, else cloned), CLOSE_WORKFLOW_URL.
set -uo pipefail

ROOT=$(cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
FLOW_URL=${CLOSE_WORKFLOW_URL:-https://github.com/Heizdoobert/Close_workflow.git}
FLOW=${CLOSE_WORKFLOW_DIR:-}
[ -n "$FLOW" ] || for FLOW in "$ROOT/../FLOW_SKILL" "$ROOT/../Close_workflow"; do [ -e "$FLOW/.git" ] && break; done
FLOW=$(realpath -m -- "$FLOW")
STATE=$HOME/.local/state/agent-system; LOG=$STATE/install.log
BIN=$HOME/.local/bin; VBIN=$FLOW/.venv/bin
SETTINGS=$HOME/.claude/settings.json; CLAUDE_JSON=${CLAUDE_CONFIG_DIR:-$HOME}/.claude.json; CODEX_TOML=${CODEX_HOME:-$HOME/.codex}/config.toml
UNIT=$HOME/.config/systemd/user/agent-events-forwarder.service
COMPOSE=$ROOT/deploy/observe/docker-compose.yml
FAILED=()

row() { printf '%-9s %-16s %s\n' "$1" "$2" "${3:-}"; }
note() { row "$@" >&3; }        # visible line from inside a part (its stdout goes to the log)
die() { note FAILED "$PART" "$*"; exit 9; }

part() {  # part NAME FUNCTION [ARG...]: run in a subshell; a failure is named, recorded, and does not stop the other parts
  local rc; PART=$1; shift
  [ ! -t 1 ] || printf '...       %s\r' "$PART"
  ( set -e; "$@" ) 3>&1 >>"$LOG" 2>&1; rc=$?
  if [ $rc = 0 ]; then row ok "$PART"; return 0; fi
  [ $rc = 9 ] || { row FAILED "$PART" "exit $rc, last lines of $LOG:"; tail -n 8 "$LOG" | sed 's/^/    /'; }
  FAILED+=("$PART"); return 1
}

is314() { "$1" -c 'import sys, venv, ensurepip; sys.exit(sys.version_info < (3, 14))' >/dev/null 2>&1; }
find_uv() { command -v uv || { [ -x "$STATE/uv/bin/uv" ] && echo "$STATE/uv/bin/uv"; }; }
find_py() {  # Agent_system needs Python 3.14+
  local p uv
  for p in python3.14 python3; do p=$(command -v "$p") && is314 "$p" && { echo "$p"; return; }; done
  uv=$(find_uv) && p=$(cd / && "$uv" python find --no-project --system '>=3.14' 2>/dev/null) && is314 "$p" && echo "$p"
}
docker_ok() { [ -z "${NO_DOCKER:-}" ] && docker info >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; }
dirty() { [ -n "$(git -C "$1" status --porcelain --untracked-files=no)" ]; }
mcp_claude() { grep -qs '"agent-system"' "$CLAUDE_JSON"; }
mcp_codex() { grep -qs '^\[mcp_servers\.agent-system\]' "$CODEX_TOML"; }
observe_stamp() { (cd "$ROOT" && cat deploy/observe/*.* deploy/observe/n8n/* agent_system/observe/{forwarder,redact,roster}.py | sha256sum | cut -d' ' -f1); }

prereqs() {  # prints one line per item; fails when a required one is missing
  local t rc=0
  if PY=$(find_py); then row ok python3.14 "$PY"
  elif [ "${1:-}" != install ]; then row missing python3.14 "3.14+ is required; the install fetches a private copy with uv"
  elif part python get_python && PY=$(find_py); then row ok python3.14 "$PY"
  else row missing python3.14 "needs uv, or python3 with the venv module (Debian/Ubuntu: python3-venv)"; rc=1; fi
  if command -v git >/dev/null; then row ok git; else row missing git "required"; rc=1; fi
  if docker_ok; then row ok docker
  elif [ -n "${NO_DOCKER:-}" ]; then row skipped docker "--no-docker"
  elif command -v docker >/dev/null; then row missing docker "installed, but the daemon or the compose plugin is not usable by $(id -un); Redis and n8n are skipped"
  else row missing docker "Redis and n8n are skipped"; fi
  for t in claude codex opencode; do
    if command -v "$t" >/dev/null; then row ok "$t"; else row missing "$t" "optional agent CLI"; fi
  done
  return $rc
}

get_python() {
  local uv
  uv=$(find_uv) || { python3 -m venv "$STATE/uv"; "$STATE/uv/bin/pip" install -q uv; uv=$STATE/uv/bin/uv; }
  UV_PYTHON_INSTALL_BIN=0 "$uv" python install 3.14
}

update_checkout() {  # DIR URL
  local b
  if [ ! -e "$1/.git" ]; then git clone -q "$2" "$1"; return; fi
  ! dirty "$1" || die "$1 has uncommitted changes: commit or stash them, then run again"
  b=$(git -C "$1" branch --show-current)
  [ "$b" = main ] || die "$1 is on '${b:-a detached commit}', not main: run 'git -C $1 switch main', then run again"
  git -C "$1" fetch -q origin main
  git -C "$1" merge -q --ff-only FETCH_HEAD || die "$1: main has diverged from origin/main or an untracked file is in the way (see $LOG)"
}

BACKED_UP=("$BIN"/{flow-task,agent-system,agent-top}{,.bak} "$SETTINGS" "$CLAUDE_JSON" "$CODEX_TOML" "$UNIT" "$FLOW/.env"
  "$HOME"/.claude/{CLAUDE.md,skills/closed-loop-task-engine/SKILL.md{,.bak}} "$HOME/.config/Claude/claude_desktop_config.json"
  "$HOME"/.cursor/mcp.json "$HOME"/.cursorrules "$HOME"/.agent/rules.md "$HOME"/.codeium/windsurf/mcp_config.json
  "${HERMES_HOME:-$HOME/.hermes}/config.yaml" "$HOME"/.config/opencode/{opencode.json,AGENTS.md} "$HOME"/.gemini/config/{mcp_config.json,rules/AGENTS.md}
  "$HOME/.config/systemd/user/flow-listener.service")
backup() {
  local f; mkdir -m 700 "$BACKUP"
  for f in "${BACKED_UP[@]}"; do [ ! -f "$f" ] || cp -pL --parents -- "$f" "$BACKUP"; done
}
prune_backup() {  # keep only the copies of files that changed
  local f; [ -d "$BACKUP" ] || return 0
  for f in "${BACKED_UP[@]}"; do cmp -s -- "$f" "$BACKUP$f" && rm -f -- "$BACKUP$f"; done
  find "$BACKUP" -depth -type d -empty -delete
  [ ! -d "$BACKUP" ] || row backup "changed files" "originals are in $BACKUP"
}

flow_env() {
  umask 077
  grep -qs '^REDIS_PASSWORD=' "$FLOW/.env" || printf '\nREDIS_PASSWORD=%s\n' "$("$PY" -c 'import secrets; print(secrets.token_urlsafe(24))')" >>"$FLOW/.env"
  chmod 600 "$FLOW/.env"
}

packages() {
  if [ -e "$VBIN/python" ] && ! is314 "$VBIN/python"; then mv "$FLOW/.venv" "$FLOW/.venv.bak-$NOW"; fi
  "$PY" "$FLOW/install.py" --agent-system "$ROOT" --no-docker "$@"
  { "$VBIN/python" -m pip install -q -e "$ROOT[symbols]" && "$VBIN/python" -I -c 'from agent_system.grephook.enclose import prefetch; prefetch()'; } ||
    note skipped symbols "tree-sitter or its grammars did not download (offline?): the grep symbol hook may cover .py only"
  local c
  for c in flow-task agent-system agent-top; do [ -x "$VBIN/$c" ] || { echo "$c was not installed in $VBIN"; return 1; }; done
  if [ "$(readlink "$BIN/agent-top")" != "$VBIN/agent-top" ]; then
    [ ! -e "$BIN/agent-top" ] || mv "$BIN/agent-top" "$BIN/agent-top.bak"
    ln -sfn "$VBIN/agent-top" "$BIN/agent-top"
  fi
}

mcp() {
  "$VBIN/agent-system" install --target mcp
  cd "$HOME"
  if command -v claude >/dev/null && ! mcp_claude; then claude mcp add --scope user agent-system -- "$VBIN/agent-system" mcp; fi
  if command -v codex >/dev/null && ! mcp_codex; then codex mcp add agent-system -- "$VBIN/agent-system" mcp; fi
}

hooks() { "$VBIN/agent-system" install --target hooks; }

redis() { cd "$FLOW"; docker compose up -d; }

n8n() {
  local cfg=$HOME/.config/agent-events _
  mkdir -p "$HOME/.n8n"
  N8N_UID=$(id -u) N8N_GID=$(id -g) docker compose -f "$COMPOSE" up -d
  [ "$(cat "$STATE/observe.stamp" 2>/dev/null)" != "$(observe_stamp)" ] || return 0
  mkdir -p "$cfg"
  [ -e "$cfg/webhook_secret" ] || (umask 077; "$PY" -c 'import secrets; print(secrets.token_urlsafe(32))' >"$cfg/webhook_secret")
  "$PY" "$ROOT/deploy/observe/n8n_setup.py" --bootstrap
  forwarder
  observe_stamp >"$STATE/observe.stamp"
}

forwarder() {
  local src=$ROOT/agent_system/observe/forwarder.py
  if ! systemctl --user show-environment >/dev/null 2>&1; then note skipped forwarder "no systemd user session: events stay in the local spool"; return 0; fi
  if [ -e "$UNIT" ] && ! grep -qF "$src" "$UNIT"; then note kept forwarder "$UNIT is your own version"; return 0; fi
  mkdir -p "$(dirname "$UNIT")"
  EXEC="\"$PY\" -s -P \"$src\" --flow-log \"close_workflow=$FLOW/logs/flow_engine.log\"" \
    awk '/^ExecStart=/ { print "ExecStart=" ENVIRON["EXEC"]; next } 1' "$ROOT/deploy/observe/agent-events-forwarder.service" >"$UNIT"
  systemctl --user daemon-reload
  systemctl --user enable agent-events-forwarder.service
  systemctl --user restart agent-events-forwarder.service
}

hardening() { row optional hardening "separate uids, flowexec and memory approval (b3_finish.sh) need root and your decision; not done here. Guide: $ROOT/docs/ARCHITECTURE.md (trust boundary)"; }

check_checkout() {  # NAME DIR
  local new why=
  if [ ! -e "$2/.git" ]; then row missing "$1" "$2"; return; fi
  if dirty "$2"; then why="has uncommitted changes"
  elif [ "$(git -C "$2" branch --show-current)" != main ]; then why="is not on main"; fi
  [ -z "$why" ] || row blocked "$1" "$2 $why: the install refuses to touch it"
  new=$(GIT_TERMINAL_PROMPT=0 timeout 20 git -C "$2" ls-remote origin refs/heads/main 2>/dev/null | cut -f1)
  if [ -z "$new" ]; then row unknown "$1" "cannot reach origin"
  elif git -C "$2" merge-base --is-ancestor "$new" HEAD 2>/dev/null; then [ -n "$why" ] || row ok "$1" "$2"
  else row outdated "$1" "$2 is behind origin/main"; fi
}

have() { local n=$1 d=$2; shift 2; if "$@" >/dev/null 2>&1; then row ok "$n" "$d"; else row missing "$n" "$d"; fi; }  # NAME DETAIL TEST...

check() {
  local c t img
  case ":$PATH:" in *":$BIN:"*) ;; *) row note PATH "add $BIN to PATH"; PATH=$PATH:$BIN ;; esac
  prereqs
  check_checkout agent-system "$ROOT"
  check_checkout close-workflow "$FLOW"
  for c in agent-system flow-task agent-top; do
    if ! t=$(command -v "$c"); then row missing "$c" "command"
    elif [ "$(realpath "$t")" = "$(realpath -m "$VBIN/$c")" ]; then row ok "$c" "$t"
    else row other "$c" "$t is not from this installer; an install replaces $BIN/$c (the old file is kept)"; fi
  done
  ! command -v claude >/dev/null || have mcp-claude "$CLAUDE_JSON" mcp_claude
  ! command -v codex >/dev/null || have mcp-codex "$CODEX_TOML" mcp_codex
  ! command -v opencode >/dev/null || have mcp-opencode "$HOME/.config/opencode/opencode.json" grep -q '"agent-system"' "$HOME/.config/opencode/opencode.json"
  have hook-events "$SETTINGS" grep -Eq '(observe|agent-events)/hook\.py' "$SETTINGS"
  have hook-grep "$SETTINGS" grep -q grephook "$SETTINGS"
  if docker_ok; then
    have redis "container flow_redis" docker exec flow_redis true
    img=$(docker inspect -f '{{.Config.Image}}' agent-n8n 2>/dev/null)
    if [ -z "$img" ]; then row missing n8n "container agent-n8n"
    elif grep -qF "$img" "$COMPOSE"; then have n8n "container agent-n8n" docker exec agent-n8n true
    else row outdated n8n "$img"; fi
    have forwarder "agent-events-forwarder.service" systemctl --user is-active agent-events-forwarder.service
  fi
  hardening
}

main() {
  local a args=() check=
  for a in "$@"; do
    case $a in
      --check) check=1 ;;
      -h|--help) sed -n '2,6s/^# \{0,1\}//p' "$ROOT/install.sh"; exit 0 ;;
      --no-docker) NO_DOCKER=1 ;;
      *) args+=("$a") ;;
    esac
  done
  if [ -n "$check" ]; then check; exit 0; fi
  [ -z "${SUDO_USER:-}" ] || { echo "Run this as your own user, without sudo." >&2; exit 1; }

  NOW=$(date +%Y%m%d-%H%M%S); BACKUP=$STATE/backup-$NOW-$$
  mkdir -p "$STATE" "$BIN"; chmod 700 "$STATE"
  (umask 077; : >"$LOG")
  export PATH="$BIN:$PATH" GIT_TERMINAL_PROMPT=0
  prereqs install || { echo "FAILED: prerequisites (see the missing lines above)"; exit 1; }

  local old ok=1; old=$(git -C "$ROOT" rev-parse HEAD)
  if part agent-system update_checkout "$ROOT" ""; then
    [ "$old" = "$(git -C "$ROOT" rev-parse HEAD)" ] || exec "$ROOT/install.sh" "$@"   # continue with the updated script
  else ok=; fi
  part close-workflow update_checkout "$FLOW" "$FLOW_URL" || ok=

  if [ -n "$ok" ]; then
    trap prune_backup EXIT
    if part backup backup && part secrets flow_env && part packages packages ${args[@]+"${args[@]}"}; then
      part mcp mcp
      if [ -d "$HOME/.claude" ] || command -v claude >/dev/null; then part hooks hooks; fi
    fi
    if docker_ok; then part redis redis; part n8n n8n; fi
  else
    row skipped "everything else" "it needs both checkouts"
  fi
  hardening
  if [ ${#FAILED[@]} -gt 0 ]; then echo "FAILED: ${FAILED[*]} (log: $LOG)"; exit 1; fi
  echo "Done. Restart your agent CLIs. If a command is not found, open a new shell or add $BIN to PATH."
}

main "$@"; exit
