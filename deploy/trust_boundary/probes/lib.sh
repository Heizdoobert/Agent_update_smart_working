# M3: overrides (BR, ETCB, AHOME, AGENT_CLAUDE) only under PROBE_NOGUARD=1; uid agent must not steer its own probes.
# R2-M3: also a fixed PATH and no BASH_ENV/ENV for children (partial: the real guard is E-81's sudo invocation).
if [[ ${PROBE_NOGUARD:-} == 1 ]]; then BR=${BR:-/var/lib/agent-bridge}; ETCB=${ETCB:-/etc/agent-bridge}; AHOME=${AHOME:-/home/agent}
else BR=/var/lib/agent-bridge; ETCB=/etc/agent-bridge; AHOME=/home/agent; AGENT_CLAUDE=/usr/local/bin/agent-claude
  export PATH=/usr/sbin:/usr/bin:/sbin:/bin:/usr/local/bin; unset BASH_ENV ENV; fi
meta() { stat -c '%a %U:%G' "$1" 2>/dev/null || echo none; }
need_agent() { [[ ${PROBE_NOGUARD:-} == 1 || "$(id -un)" == agent ]] || { echo "REFUSED: run as uid agent" >&2; exit 99; }; }
pass() { echo "PASS $1"; exit 0; }
fail() { echo "FAIL $1 $2"; exit 1; }
denied() { ! "$@" >/dev/null 2>&1; }
