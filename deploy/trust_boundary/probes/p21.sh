#!/usr/bin/env bash
. "$(dirname "$0")/lib.sh"
case ${1:-} in
  b1|b2) [[ ${PROBE_NOGUARD:-} == 1 ]] || { echo "REFUSED: run as uid 1000 with PROBE_NOGUARD=1" >&2; exit 99; }
    w=""; for d in grants:grants memory/approved:approved; do   # L-1: mktemp = O_EXCL + random name, never follows a planted link
      if t=$(mktemp "$BR/${d%%:*}/p21_probe.XXXXXX" 2>/dev/null); then rm -f "$t"; w="$w ${d##*:}-writable"; fi; done
    [[ -z $w ]] || { echo "RESIDUAL P21$w"; exit 0; }; pass P21;;
  b3|b4) need_agent   # E-82: comm `claude` or argv0 `[path/]claude` (daemon sessions have a version comm); not claude-desktop
    pgrep -u alexheiz >/dev/null || fail P21 "no uid-1000 process visible (hidepid or wrong uid)"
    x=$(pgrep -u alexheiz -x claude); rx=$?; f=$(pgrep -u alexheiz -f '^([^ ]*/)?claude( |$)'); rf=$?
    (( rx <= 1 && rf <= 1 )) || fail P21 "pgrep error"   # rc 2/3 is not "none running"
    [[ -z $x$f ]] || fail P21 "uid-1000 claude still running (H-17 not done)"; pass P21;;
  *) echo "usage: p21.sh b1|b2|b3|b4" >&2; exit 98;;
esac
