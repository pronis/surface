#!/bin/sh
# Grades cockpit/index.html in a real browser: eight surfaces rendered from the
# real translator, and a real click on Approve reaching the approvals REST.
set -eu
unset DISPLAY WAYLAND_DISPLAY
cd "$(dirname "$0")"
exec python3 selftest.py
