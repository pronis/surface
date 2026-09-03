#!/bin/sh
# The batch's end-to-end grade: the shipped gateway against a fake OpenJarvis,
# with the cockpit, the face and an A2UI panel driven in a real browser.
set -eu
unset DISPLAY WAYLAND_DISPLAY
cd "$(dirname "$0")/.."
PY=.venv/bin/python
# The gate runs the browser checks before its own `uv sync`, and this one is the
# only browser check that needs the sidecar's deps — it runs the real gateway.
if ! [ -x "$PY" ] || ! "$PY" -c "import httpx, websockets" >/dev/null 2>&1; then
  "$HOME/.local/bin/uv" sync --locked --all-extras -q
fi
exec "$PY" integration/selftest.py
