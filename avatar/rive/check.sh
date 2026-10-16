#!/bin/sh
# Proof that the Rive body runs offline and obeys the state contract: every state
# in body.json sets its inputs and the artboard advances; the mouth instance
# composited over it takes numViseme; a scripted AG-UI sequence through
# avatar/state.js walks the body from thinking to idle and fires a cue; a missing
# file falls back to the blob face, which then paints for real.
set -eu
unset DISPLAY WAYLAND_DISPLAY
cd "$(dirname "$0")"
. ../../gpu-quiet.sh
B="$(echo "$HOME"/.cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell | cut -d' ' -f1)"
[ -x "$B" ] || { echo "FAIL: chrome-headless-shell not found"; exit 1; }
. ../checklib.sh
PORT=$(free_port)
# Served from avatar/, not rive/: the page imports the shared state.js and the
# blob face from the parent directory, and a static server refuses paths above
# its root. Page URLs carry the /rive/ prefix; cwd stays here for the asserts.
python3 -m http.server $PORT --bind 127.0.0.1 --directory .. >/dev/null 2>&1 & srv=$!
trap 'kill $srv 2>/dev/null; rm -rf "$OUT" "$PROFILES"' EXIT
sleep 0.5
shot() { "$B" --headless=old --no-sandbox --disable-crash-reporter --ozone-platform=headless \
  --enable-unsafe-swiftshader --use-angle=swiftshader --in-process-gpu \
  "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1" --virtual-time-budget=6000 \
  --user-data-dir="$(mktemp -d -p "$PROFILES")" --dump-dom "http://127.0.0.1:$PORT/rive/index.html?$1" 2>/dev/null \
  | grep -o '<pre id="out"[^>]*>.*</pre>' | sed 's/<[^>]*>//g'; }

# One run, one transcript: the page logs every state, viseme and cue it was
# given, so a single dump proves the whole sequence without racing the clock.
# Speaking is the box's own voice (CUSTOM voice.speaking), not the text stream:
# TEXT_MESSAGE_* only carries the visemes.
SEQ='[{"type":"RUN_STARTED"},{"type":"TOOL_CALL_START"},{"type":"CUSTOM","name":"voice.speaking","value":{"on":true}},{"type":"TEXT_MESSAGE_START"},{"type":"TEXT_MESSAGE_CONTENT","viseme":2},{"type":"TEXT_MESSAGE_CONTENT","viseme":5},{"type":"TEXT_MESSAGE_CONTENT","viseme":11},{"type":"TEXT_MESSAGE_END"},{"type":"CUSTOM","name":"voice.speaking","value":{"on":false}},{"type":"TOOL_CALL_RESULT"},{"type":"RUN_FINISHED","result":{"status":"ok"}}]'
SPEAK='[{"type":"TEXT_MESSAGE_START"},{"type":"TEXT_MESSAGE_CONTENT","viseme":2},{"type":"TEXT_MESSAGE_CONTENT","viseme":6},{"type":"TEXT_MESSAGE_CONTENT","viseme":13}]'
enc() { python3 -c 'import sys,urllib.parse;print(urllib.parse.quote(sys.argv[1]))' "$1"; }

for q in state=idle state=listening state=thinking state=speaking state=working \
         file=missing.riv "events=$(enc "$SEQ")&step=120" "events=$(enc "$SPEAK")&step=120"; do
  run d shot "$q"
done
collect
set --; for f in "$OUT"/d*; do set -- "$@" "$(cat "$f")"; done
python3 - "$@" <<'PY'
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
blob = f.get("blob") or {}
assert blob.get("ready") and blob.get("frames", 0) > 0, ("fallback body did not paint", blob)
print(f"ok fallback  blob face painting, frames={blob['frames']} <- {f['error'][:40]}")

# The mapping in state.js, same module the cockpit feeds its socket into.
s = json.loads(sys.argv[7])
assert not s["error"], s
# Back to working, not idle, when speech ends with the tool call still open —
# the priority order in createAvatarBridge, read off the body.
assert s["states"] == ["idle", "thinking", "working", "speaking", "working", "idle"], s["states"]
assert s["visemes"] == [2, 5, 11], s["visemes"]
assert s["lastCue"] == "success" and s["cues"] == ["success"], (s["lastCue"], s["cues"])
assert s["cue"] is None, ("cue did not clear within its 1.2s", s)
print(f"ok events    {' -> '.join(s['states'])}, cue={s['lastCue']}")

# The viseme half of the contract, on the composited mouth artboard.
v = json.loads(sys.argv[8])
m = v["mouth"]
assert m["ready"] and not m["error"], ("mouth instance", m)
assert m["frames"] > 0, ("mouth artboard did not advance", m)
assert v["visemes"] == [2, 6, 13], v["visemes"]
assert m["input"] == v["viseme"] == 13, ("numViseme not tracking setViseme", m, v["viseme"])
print(f"ok speaking  numViseme {' -> '.join(str(n) for n in v['visemes'])}, "
      f"mouth input={m['input']} frames={m['frames']}")
print("OK: rive body offline, 5 states + fallback")
PY
