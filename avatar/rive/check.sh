#!/bin/sh
# Proof that the Rive body runs offline and obeys the state contract: every state
# in body.json sets its inputs and the artboard advances; a missing file falls back.
set -eu
unset DISPLAY WAYLAND_DISPLAY
cd "$(dirname "$0")"
B="$(echo "$HOME"/.cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell | cut -d' ' -f1)"
[ -x "$B" ] || { echo "FAIL: chrome-headless-shell not found"; exit 1; }
PORT=38233
python3 -m http.server $PORT --bind 127.0.0.1 >/dev/null 2>&1 & srv=$!
trap 'kill $srv 2>/dev/null' EXIT
sleep 0.5
shot() { "$B" --headless=old --no-sandbox --disable-crash-reporter --ozone-platform=headless \
  --enable-unsafe-swiftshader --use-angle=swiftshader --in-process-gpu \
  "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1" --virtual-time-budget=6000 \
  --user-data-dir="$(mktemp -d)" --dump-dom "http://127.0.0.1:$PORT/index.html?$1" 2>/dev/null \
  | grep -o '<pre id="out"[^>]*>.*</pre>' | sed 's/<[^>]*>//g'; }
python3 - "$(shot state=idle)" "$(shot state=listening)" "$(shot state=thinking)" "$(shot state=speaking)" "$(shot state=working)" "$(shot file=missing.riv)" <<'PY'
import json, sys
cfg = json.load(open("body.json"))
names = list(cfg["states"])
for name, raw in zip(names, sys.argv[1:6]):
    d = json.loads(raw)
    assert d["ready"] and not d["error"], (name, d)
    assert d["frames"] > 0, (name, "artboard did not advance", d)
    assert d["state"] == name and d["inputs"] == cfg["states"][name], (name, d["inputs"], cfg["states"][name])
    print(f"ok {name:<9} frames={d['frames']} inputs={d['inputs']}")
f = json.loads(sys.argv[6])
assert f["fallback"] and not f["ready"], ("fallback", f)
print("ok fallback   ->", f["error"][:60])
print("OK: rive body offline, 5 states + fallback")
PY
