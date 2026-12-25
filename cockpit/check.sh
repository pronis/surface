#!/bin/sh
# Grades cockpit/index.html in a real browser: nine surfaces rendered from the
# real translator, and a real click on Approve reaching the approvals REST.
# Then the Panel API: a fixture addon panel passes panelcheck.py, and one built
# to fail is failed for each of its two faults.
set -eu
unset DISPLAY WAYLAND_DISPLAY
cd "$(dirname "$0")"
# The panelcheck half runs beside selftest: each drives its own headless browser, mostly idle,
# and this leg is the gate's critical path.
panels() {
  python3 panelcheck.py fixtures/panel-addon
  if out=$(python3 panelcheck.py fixtures/panel-broken 2>&1); then
    echo "FAIL: panelcheck passed the broken fixture"; echo "$out"; return 1
  fi
  for want in "components the catalogue does not have: gauge" "RuntimeError: the disk went away"; do
    case "$out" in *"$want"*) ;; *) echo "FAIL: panelcheck did not report: $want"; echo "$out"; return 1 ;; esac
  done
  echo "OK panelcheck: the fixture passes, the broken fixture fails on both faults"
}
panels & pid=$!
python3 selftest.py || { wait "$pid" || true; exit 1; }
wait "$pid"
