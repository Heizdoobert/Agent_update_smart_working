#!/bin/bash -p
# Update the installed event hook (hook.py, redact.py) to one pinned commit, or undo that.
#   sudo bash update_hook.sh          show the change, back up, install, check; restore by itself if the check fails
#   sudo bash update_hook.sh --undo   put the saved files back
#   --dest DIR, --repo DIR            another install folder or checkout (tests)
# Runs as root: git runs as the sudo user, never as root, and only root-private copies that match
# the sha256 below are installed. Run a root-private, hash-checked copy of this script too:
# a normal user can write the checkout it lives in.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C
umask 077

COMMIT=1747d2b23afc570c5b84968b318385fc7a015085
FILES=(redact.py hook.py)  # this order: the new hook needs the new redact
declare -A WANT=([redact.py]=38c8711647323aec771b1d11db8f2411e3ec739d7d28f916bacc7422f3bfb9bd [hook.py]=e7dec42c69e2a6853315d9c4dc41da09a6c6a844cbb80b9b9b97c99914f8da81)
DEFAULT_DEST=/usr/local/lib/agent-events
PY=/usr/bin/python3.11
TMP= INSTALLING=

die() { echo "FAILED: $*" >&2; exit 1; }
sha() { sha256sum -- "$1" | cut -d' ' -f1; }
regular() { [ -f "$1" ] && [ ! -L "$1" ] || die "$1 is missing, a link or not a regular file"; }

safe_dir() {  # the folder and every parent: real folders that only their owner (root, or me in a test) can write
  local d=$1 o m
  [ -d "$d" ] && [ "$(realpath -e -- "$d")" = "$d" ] || die "$d is not a real folder (give a full path without links)"
  read -r o m <<<"$(stat -c '%u %a' -- "$d")"
  [ "$o" = "$EUID" ] && (( (8#$m & 8#022) == 0 )) || die "$d must belong to uid $EUID and not be group/other writable"
  [ "$EUID" = 0 ] || return 0
  while [ "$d" != / ]; do
    d=$(dirname -- "$d")
    read -r o m <<<"$(stat -c '%u %a' -- "$d")"
    [ "$o" = 0 ] && (( (8#$m & 8#022) == 0 )) || die "$d is writable by a normal user"
  done
}

as_user() {  # as root: drop to the sudo user, in its own session so it cannot type into this terminal
  if [ "$EUID" != 0 ]; then "$@"; else setsid -w runuser -u "$SUDO_USER" -- "$@" </dev/null; fi
}

put() {  # put SRC DST REF: atomic replace of DST with SRC, owner and mode of REF
  local o g m
  read -r o g m <<<"$(stat -c '%u %g %a' -- "$3")"
  install -o "$o" -g "$g" -m "$m" -- "$1" "$2.new"
  mv -fT -- "$2.new" "$2"
}

restore() {  # reverse order, only files that have a saved copy
  local i f
  for ((i = ${#FILES[@]} - 1; i >= 0; i--)); do
    f=${FILES[i]}
    [ -e "$BACKUP/$f" ] || continue
    regular "$BACKUP/$f"
    put "$BACKUP/$f" "$DEST/$f" "$BACKUP/$f" || return 1
    echo "restored $f $(sha "$DEST/$f")"
  done
}

on_exit() {
  local rc=$?
  trap - EXIT
  trap '' INT TERM HUP
  if [ -n "$INSTALLING" ]; then
    echo "the update did not pass: restoring the old files" >&2
    restore >&2 || echo "RESTORE FAILED: copy the files from $BACKUP to $DEST by hand" >&2
    rc=1
  fi
  [ -z "$TMP" ] || rm -rf -- "$TMP"
  exit "$rc"
}

check_hook() {  # one made-up event with a made-up secret: it must be written, with the secret hidden
  local secret line
  secret=AIza$(head -c 24 /dev/urandom | sha256sum | head -c 35)  # a format the old redact.py lets through
  printf '{"hook_event_name":"UserPromptSubmit","session_id":"hook-update-check","prompt":"value %s end"}' "$secret" |
    env -i AGENT_EVENTS_DIR="$TMP/spool" "$PY" -I -B "$DEST/hook.py"
  line=$(cat -- "$TMP"/spool/events-*.jsonl 2>/dev/null) || return 1
  [[ $line == *'"session_id":"hook-update-check"'* && $line == *'value [REDACTED] end'* && $line != *"$secret"* ]]
}

reload_forwarder() {  # the running forwarder still holds the old redact.py
  [ "$DEST" = "$DEFAULT_DEST" ] && [ "$EUID" = 0 ] || return 0
  as_user env XDG_RUNTIME_DIR="/run/user/$(id -u "$SUDO_USER")" systemctl --user try-restart agent-events-forwarder.service ||
    echo "note: restart it yourself: systemctl --user restart agent-events-forwarder"
}

main() {
  local DEST=$DEFAULT_DEST REPO=/mnt/second_drive/Agent_system undo= f have changed=()
  while [ $# -gt 0 ]; do
    case $1 in
      --undo) undo=1 ;;
      --dest) DEST=${2:?--dest needs a folder}; shift ;;
      --repo) REPO=${2:?--repo needs a folder}; shift ;;
      *) die "unknown option $1" ;;
    esac
    shift
  done
  [ "$EUID" != 0 ] || [ -n "${SUDO_USER:-}" ] && [ "${SUDO_USER:-}" != root ] || die "run with sudo from your own account"
  [ "$EUID" = 0 ] || [ "$DEST" != "$DEFAULT_DEST" ] || die "run with sudo"
  BACKUP=$DEST.backup
  safe_dir "$DEST"
  for f in "${FILES[@]}"; do regular "$DEST/$f"; done

  if [ -n "$undo" ]; then
    [ -d "$BACKUP" ] || die "nothing to undo: no $BACKUP"
    safe_dir "$BACKUP"
    for f in "${FILES[@]}"; do
      [ ! -e "$BACKUP/$f" ] || cmp -s -- "$BACKUP/$f" "$DEST/$f" || changed+=("$f")
    done
    [ ${#changed[@]} -gt 0 ] || { echo "no change: the saved files are already installed"; return 0; }
    restore
    reload_forwarder
    return 0
  fi

  for f in "${FILES[@]}"; do [ "$(sha "$DEST/$f")" = "${WANT[$f]}" ] || changed+=("$f"); done
  [ ${#changed[@]} -gt 0 ] || { echo "no change: $DEST already matches ${COMMIT:0:7}"; return 0; }

  trap on_exit EXIT
  trap 'exit 130' INT TERM HUP
  TMP=$(mktemp -d)
  echo "update $DEST to commit ${COMMIT:0:7}"
  for f in "${changed[@]}"; do
    as_user git -C "$REPO" cat-file blob "$COMMIT:agent_system/observe/$f" >"$TMP/$f" || die "cannot read $f at $COMMIT from $REPO"
    [ "$(sha "$TMP/$f")" = "${WANT[$f]}" ] || die "sha256 of $f is not the expected one: nothing changed"
    have=$(sha "$DEST/$f")
    echo "  $f ${have:0:12} -> ${WANT[$f]:0:12}  lines +$(diff -- "$DEST/$f" "$TMP/$f" | grep -c '^>') -$(diff -- "$DEST/$f" "$TMP/$f" | grep -c '^<')  owner/mode kept $(stat -c '%U:%G %a' -- "$DEST/$f")"
  done

  [ -d "$BACKUP" ] || mkdir -m 700 -- "$BACKUP"
  safe_dir "$BACKUP"
  for f in "${changed[@]}"; do  # a file that is already new keeps its earlier saved copy
    rm -f -- "$BACKUP/$f"
    cp -p -- "$DEST/$f" "$BACKUP/$f"
  done
  echo "old files saved in $BACKUP"

  INSTALLING=1
  for f in "${changed[@]}"; do put "$TMP/$f" "$DEST/$f" "$DEST/$f"; done
  for f in "${FILES[@]}"; do [ "$(sha "$DEST/$f")" = "${WANT[$f]}" ] || die "$f is wrong after copy"; done
  check_hook || die "the hook check failed"
  INSTALLING=
  echo "check passed: event accepted, made-up secret hidden"
  reload_forwarder
  echo "done. undo: the same command with --undo"
}

main "$@"; exit
