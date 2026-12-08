# Sourced by avatar/check.sh and avatar/rive/check.sh.
#
# free_port: a port nothing holds right now, so two gates on one box never
# share a server. The kernel may hand it out again before the caller binds it;
# that window is milliseconds.
#
# run/collect: each headless browser is its own process with its own profile,
# so the dumps run side by side instead of one after another. `run TAG CMD...`
# starts one, writing its stdout to $OUT/TAG<n>, at most PRONIS_GATE_JOBS (or HAI_GATE_JOBS) at
# once; `collect` waits for all of them. A tag's files sort in the order they
# were run, one per call even when a dump printed nothing, so the argv a check
# builds from them never shifts:
#   collect; set --; for f in "$OUT"/d*; do set -- "$@" "$(cat "$f")"; done

free_port() {
  python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])'
}

OUT=$(mktemp -d)
# Every browser's throwaway profile goes under here, so the caller's EXIT trap
# removes them all; a bare `mktemp -d` per launch left ~3 MB in /tmp each time
# and filled the tmpfs (1393 profiles, 4.5 GB, 2026-10-07).
PROFILES=$(mktemp -d)
# Every shot goes through a timeout: a headless shell once sat at 0 CPU for 10 minutes
# under --virtual-time-budget (2026-11-18), holding the whole leg to its 900 s cap.
# A hung shot prints nothing, so the check's own assertion on its output fails it.
if [ -n "${B:-}" ]; then
  printf '#!/bin/sh\nexec timeout -k 5 %s '"'"'%s'"'"' "$@"\n' "${PRONIS_SHOT_TIMEOUT:-${HAI_SHOT_TIMEOUT:-90}}" "$B" >"$PROFILES/chrome"
  chmod +x "$PROFILES/chrome"
  B="$PROFILES/chrome"
fi
_n=0
_pids=""
# A third of the cores: swiftshader Chromes are multi-threaded, and the gate
# runs this beside the other legs' browsers on the owner's desktop.
_jobs=$(($(nproc) / 3))
_gate_jobs=${PRONIS_GATE_JOBS:-${HAI_GATE_JOBS:-$((_jobs > 0 ? _jobs : 1))}}

run() {
  _n=$((_n + 1))
  _tag=$1; shift
  "$@" >"$OUT/$_tag$(printf %03d $_n)" &
  _pids="$_pids $!"
  set -- $_pids
  if [ $# -ge "$_gate_jobs" ]; then wait "$1"; shift; _pids="$*"; fi
}

collect() {
  [ -z "$_pids" ] || wait $_pids
  _pids=""
}
