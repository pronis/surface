# Sourced by .conductor-check. The gate runs at nice 19 so it never slows the owner's window, and
# so a box whose cores are taken by other work (other sessions' builds and tests) starves its
# browsers: whichever check was waiting failed, a different one each run (2026-11-12, load 23-38
# on 20 cores, and a longer wait inside the checks failed as often). So the gate waits for free
# cores before its legs, and a browser leg that fails while the gate was starved is BUSY, never OK.
n=$(nproc)
: "${GATE_MIN_FREE_CORES:=$((n / 2 < 6 ? n / 2 : 6))}"
: "${GATE_BUSY_WAIT:=900}"
# Share of the legs' wall time the gate's tasks may spend waiting for a core before a failure
# says nothing about the code.
: "${GATE_MAX_STALL:=0.25}"

# "busy total" CPU ticks since boot. Busy is everything but idle and iowait: niced work counts,
# since a nice-5 job (every `&` job under zsh's BG_NICE) still runs before a nice-19 one.
cpu_now() { awk '/^cpu /{print $2+$3+$4+$7+$8+$9, $2+$3+$4+$5+$6+$7+$8+$9; exit}' "${1:-/proc/stat}"; }

# Cores free between two cpu_now samples, one decimal. Every awk that prints or reads a decimal runs
# under LC_ALL=C: a comma-decimal locale (nl_BE) printed "15,6", which the next awk read as 15 or 0.
free_between() {
  echo "$1 $2" | LC_ALL=C awk -v n="$n" '{d = $4 - $2; printf "%.1f\n", (d > 0 ? n * (1 - ($3 - $1) / d) : n)}'
}

free_cores() {
  a=$(cpu_now)
  sleep 5
  free_between "$a" "$(cpu_now)"
}

enough() { LC_ALL=C awk -v f="$1" -v m="$GATE_MIN_FREE_CORES" 'BEGIN { exit !(f >= m) }'; }

# 0 once GATE_MIN_FREE_CORES are free; 1 after GATE_BUSY_WAIT seconds without. Leaves the last
# reading in $free for the caller's message.
wait_for_cpu() {
  waited=0
  while :; do
    free=$(free_cores)
    if enough "$free"; then return 0; fi
    [ "$waited" -lt "$GATE_BUSY_WAIT" ] || return 1
    [ $((waited % 300)) != 0 ] ||
      echo "--- waiting for CPU: $free of $n cores free, the legs want $GATE_MIN_FREE_CORES"
    sleep 25
    waited=$((waited + 30))
  done
}

# Microseconds the gate's tasks have spent waiting for a core: its cgroup's "some" CPU pressure
# (a kernel count, so a 30 s burst of someone's build shows even in a 3-minute run). Empty unless
# the gate runs in a scope of its own (GATE_SCOPE), since a shared cgroup counts its neighbours.
stall_us() {
  [ -n "${GATE_SCOPE:-}" ] || return 0
  awk '/^some/ { sub("total=", "", $5); print $5 }' \
    "${1:-/sys/fs/cgroup$(sed -n 's/^0:://p' /proc/self/cgroup)/cpu.pressure}" 2>/dev/null || true
}

# Percent of $3 seconds the gate waited for a core, between two stall_us readings.
stall_percent() { echo "$1 $2 $3" | LC_ALL=C awk '{ printf "%.0f\n", ($3 > 0 ? ($2 - $1) / ($3 * 10000) : 0) }'; }

starved() { LC_ALL=C awk -v p="$1" -v m="$GATE_MAX_STALL" 'BEGIN { exit !(p >= m * 100) }'; }
