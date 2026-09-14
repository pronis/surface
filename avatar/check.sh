#!/bin/sh
# Proof that the code-built body runs offline and obeys the state contract,
# same shape as rive/check.sh: every state advances frames and reports its
# name; the viseme changes over time while speaking, driven by the scripted
# babble since no external viseme stream is feeding it; a fired cue clears on
# its own within 2s; each state paints a real, non-blank frame into shots/.
# V2-5a: a scripted CUSTOM notification event (state.js's stand-in for the
# D-Bus capture that comes later) shows a toast that reads back its fields,
# fires an acknowledging cue, and auto-dismisses on its own — no D-Bus
# ownership here, this is display only.
# --no-sandbox is load-bearing here, measured 2026-09-08. This box runs with
# kernel.apparmor_restrict_unprivileged_userns=1, and only binaries carrying an
# AppArmor profile (/etc/apparmor.d/chrome covers /usr/bin/google-chrome) may
# open an unprivileged user namespace. Playwright's browsers live under
# ~/.cache and have no profile, so their own sandbox aborts before painting:
# chrome-headless-shell exits 133 and the full chromium 134, with or without
# the swiftshader flags. The system chrome renders sandboxed and is not what
# these checks run. Removing the flag here does not harden anything; it turns
# the check off.
set -eu
unset DISPLAY WAYLAND_DISPLAY
cd "$(dirname "$0")"
B="$(echo "$HOME"/.cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell | cut -d' ' -f1)"
[ -x "$B" ] || { echo "FAIL: chrome-headless-shell not found"; exit 1; }
PORT=38234
python3 -m http.server $PORT --bind 127.0.0.1 >/dev/null 2>&1 & srv=$!
trap 'kill $srv 2>/dev/null' EXIT
sleep 0.5

dump() {
  # $1 = query string, $2 = virtual-time-budget ms
  "$B" --headless=old --no-sandbox --disable-crash-reporter --ozone-platform=headless \
    --enable-unsafe-swiftshader --use-angle=swiftshader --in-process-gpu \
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1" --virtual-time-budget="$2" \
    --user-data-dir="$(mktemp -d)" --dump-dom "http://127.0.0.1:$PORT/index.html?$1" 2>/dev/null \
    | grep -o '<pre id="out"[^>]*>.*</pre>' | sed 's/<[^>]*>//g'
}

dumpToast() {
  # Same shape as dump(), reading the toast's own diagnostics pre instead.
  "$B" --headless=old --no-sandbox --disable-crash-reporter --ozone-platform=headless \
    --enable-unsafe-swiftshader --use-angle=swiftshader --in-process-gpu \
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1" --virtual-time-budget="$2" \
    --user-data-dir="$(mktemp -d)" --dump-dom "http://127.0.0.1:$PORT/index.html?$1" 2>/dev/null \
    | grep -o '<pre id="toast-out"[^>]*>.*</pre>' | sed 's/<[^>]*>//g'
}

enc() { python3 -c 'import sys,urllib.parse;print(urllib.parse.quote(sys.argv[1]))' "$1"; }

# The gateway's own shape for this CUSTOM event (translate.py): app/summary/
# body/urgency, freedesktop's fields. No D-Bus capture in this task — the
# scripted event stands in for what a real Notify() call will feed later.
NOTIF='[{"type":"CUSTOM","name":"notification","value":{"app":"Signal","summary":"New message","body":"a collaborator: call at 4?","urgency":1}}]'
NOTIF_Q="events=$(enc "$NOTIF")&step=50"
NOTIF2='[{"type":"CUSTOM","name":"notification","value":{"app":"Signal","summary":"Urgent","body":"Call now","urgency":2}}]'
NOTIF2_Q="events=$(enc "$NOTIF2")&step=50"

mkdir -p shots
shoot() {
  # $1 = state name -> shots/$1.png, $2 = query string
  "$B" --headless=old --no-sandbox --disable-crash-reporter --ozone-platform=headless \
    --enable-unsafe-swiftshader --use-angle=swiftshader --in-process-gpu --hide-scrollbars \
    --window-size=320,320 "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1" \
    --virtual-time-budget=1500 --user-data-dir="$(mktemp -d)" \
    --screenshot="$PWD/shots/$1.png" "http://127.0.0.1:$PORT/index.html?$2" 2>/dev/null
}

for s in idle listening thinking research working; do shoot "$s" "state=$s"; done
shoot speaking "state=speaking"
shoot notification "$NOTIF_Q"
shoot notification2 "$NOTIF2_Q"

python3 - \
  "$(dump 'state=idle' 1200)" \
  "$(dump 'state=listening' 1200)" \
  "$(dump 'state=thinking' 1200)" \
  "$(dump 'state=research' 1200)" \
  "$(dump 'state=speaking' 1200)" \
  "$(dump 'state=working' 1200)" \
  "$(dump 'state=speaking' 300)" \
  "$(dump 'state=speaking' 900)" \
  "$(dump 'state=idle&cue=success' 300)" \
  "$(dump 'state=idle&cue=success' 2500)" \
  "$(dump "$NOTIF_Q" 700)" \
  "$(dump "$NOTIF2_Q" 700)" \
  "$(dumpToast "$NOTIF_Q" 700)" \
  "$(dumpToast "$NOTIF_Q" 7000)" \
<<'PY'
import json, os, sys

names = ["idle", "listening", "thinking", "research", "speaking", "working"]
dumps = [json.loads(a) for a in sys.argv[1:7]]
for name, d in zip(names, dumps):
    assert d["ready"] and not d["error"], (name, d)
    assert d["frames"] > 0, (name, "canvas did not advance", d)
    assert d["state"] == name, (name, d)
    assert d["fallback"] is True, (name, "this body is always the procedural orb, no art asset to fall back from", d)
    print(f"ok {name:<9} frames={d['frames']} viseme={d['viseme']} cue={d['cue']}")

v1 = json.loads(sys.argv[7])
v2 = json.loads(sys.argv[8])
assert v1["viseme"] != v2["viseme"], ("viseme did not change while speaking", v1, v2)
print(f"ok viseme    changed while speaking: {v1['viseme']} -> {v2['viseme']}")

c1 = json.loads(sys.argv[9])
c2 = json.loads(sys.argv[10])
assert c1["cue"] == "success", ("cue not set right after fireCue", c1)
assert c2["cue"] is None, ("cue did not clear within 2s", c2)
print("ok cue       fires then clears within 2s")

n = json.loads(sys.argv[11])
assert n["cue"] == "uncertainty", ("notification did not fire its acknowledging cue", n)
print("ok notify    acknowledging cue fires: uncertainty")

n2 = json.loads(sys.argv[12])
assert n2["cue"] == "warning", ("urgency-2 notification did not fire its warning cue", n2)
print("ok notify    urgency-2 acknowledging cue fires: warning")

t1 = json.loads(sys.argv[13])
assert t1["visible"] and t1["dismissals"] == 0, ("toast did not show", t1)
assert t1["app"] == "Signal" and t1["summary"] == "New message", ("toast fields wrong", t1)
assert t1["body"] == "a collaborator: call at 4?" and t1["urgency"] == 1, ("toast fields wrong", t1)
print(f"ok toast     shown: {t1['app']!r} / {t1['summary']!r} / {t1['body']!r}")

t2 = json.loads(sys.argv[14])
assert not t2["visible"] and t2["dismissals"] == 1, ("toast did not auto-dismiss", t2)
print("ok toast     auto-dismissed on its own")

names = names + ["notification", "notification2"]
floor = 8000
for name in names:
    path = f"shots/{name}.png"
    size = os.path.getsize(path)
    assert size > floor, (name, "screenshot too small, looks blank", size, path)
    print(f"ok shot      {path} {size}B")

print("OK: code-built body offline, 6 states + viseme change + cue lifecycle + notification toast + shots")
PY
