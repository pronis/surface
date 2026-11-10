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
. ../gpu-quiet.sh
# The mapping itself first, in node: it needs no browser, and a body that
# paints every state perfectly while showing the wrong one is the bug this
# whole file would otherwise miss.
node state.check.mjs || { echo "FAIL: state.js mapping"; exit 1; }

B="$(echo "$HOME"/.cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell | cut -d' ' -f1)"
[ -x "$B" ] || { echo "FAIL: chrome-headless-shell not found"; exit 1; }
. ./checklib.sh
# Served from cockpit/ like production: link.js imports ../gateway.js, one level above avatar/.
PORT=$(free_port)
python3 -m http.server $PORT --bind 127.0.0.1 --directory ../cockpit >/dev/null 2>&1 & srv=$!
trap 'kill $srv 2>/dev/null; rm -rf "$OUT" "$PROFILES"' EXIT
sleep 0.5
# The line under the orb, pressed: the dumps below read the DOM and never click.
timeout 120 node click.check.mjs "$B" "http://127.0.0.1:$PORT" || { echo "FAIL: notice line click"; exit 1; }
# One headless run, bounded. A --dump-dom run with a virtual-time budget can
# hang for good when the box is busy (seen beside the cockpit leg in the full
# gate, 2026-10-15), and an unbounded one held the gate for 40 minutes: each
# run gets two minutes and one retry, so a hang is at worst a failure.
chrome() {
  timeout 120 "$B" "$@" && return 0
  rc=$?
  [ "$rc" -eq 124 ] || return "$rc"
  timeout 120 "$B" "$@"
}


dump() {
  # $1 = query string, $2 = virtual-time-budget ms
  chrome --headless=old --no-sandbox --disable-crash-reporter --ozone-platform=headless \
    --enable-unsafe-swiftshader --use-angle=swiftshader --in-process-gpu \
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1" --virtual-time-budget="$2" \
    --user-data-dir="$(mktemp -d -p "$PROFILES")" --dump-dom "http://127.0.0.1:$PORT/avatar/index.html?$1" 2>/dev/null \
    | grep -o '<pre id="out"[^>]*>.*</pre>' | sed 's/<[^>]*>//g'
}

dumpAsk() {
  # Same shape again, reading what the page hands the window as its question.
  chrome --headless=old --no-sandbox --disable-crash-reporter --ozone-platform=headless \
    --enable-unsafe-swiftshader --use-angle=swiftshader --in-process-gpu \
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1" --virtual-time-budget="$2" \
    --user-data-dir="$(mktemp -d -p "$PROFILES")" --dump-dom "http://127.0.0.1:$PORT/avatar/index.html?$1" 2>/dev/null \
    | grep -o '<pre id="ask-out"[^>]*>.*</pre>' | sed 's/<[^>]*>//g'
}

dumpToast() {
  # Same shape as dump(), reading the toast's own diagnostics pre instead.
  chrome --headless=old --no-sandbox --disable-crash-reporter --ozone-platform=headless \
    --enable-unsafe-swiftshader --use-angle=swiftshader --in-process-gpu \
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1" --virtual-time-budget="$2" \
    --user-data-dir="$(mktemp -d -p "$PROFILES")" --dump-dom "http://127.0.0.1:$PORT/avatar/index.html?$1" 2>/dev/null \
    | grep -o '<pre id="toast-out"[^>]*>.*</pre>' | sed 's/<[^>]*>//g'
}

dumpNotice() {
  # The orange line under the orb: the notice he has not seen yet.
  chrome --headless=old --no-sandbox --disable-crash-reporter --ozone-platform=headless \
    --enable-unsafe-swiftshader --use-angle=swiftshader --in-process-gpu \
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1" --virtual-time-budget="$2" \
    --user-data-dir="$(mktemp -d -p "$PROFILES")" --dump-dom "http://127.0.0.1:$PORT/avatar/index.html?$1" 2>/dev/null \
    | grep -o '<p id="notice"[^>]*>[^<]*</p>' | sed 's/<[^>]*>//g'
}

enc() { python3 -c 'import sys,urllib.parse;print(urllib.parse.quote(sys.argv[1]))' "$1"; }

# The gateway's own shape for this CUSTOM event (translate.py): app/summary/
# body/urgency, freedesktop's fields. No D-Bus capture in this task — the
# scripted event stands in for what a real Notify() call will feed later.
NOTIF='[{"type":"CUSTOM","name":"notification","value":{"app":"Signal","summary":"New message","body":"Ana: call at 4?","urgency":1}}]'
NOTIF_Q="events=$(enc "$NOTIF")&step=50"
NOTIF2='[{"type":"CUSTOM","name":"notification","value":{"app":"Signal","summary":"Urgent","body":"Call now","urgency":2}}]'
NOTIF2_Q="events=$(enc "$NOTIF2")&step=50"

# An approval waiting on the owner: the page holds the question until it is
# answered (unlike the toast, which says a thing once) and hands it to the
# window, which draws it beside the orb; a second one queues behind the first
# rather than overwriting it, and a resolution anywhere — the cockpit, the
# agent's own terminal, the card beside the orb — takes it down again.
# The row's real shape, as `/v1/approvals/pending` serializes it: what the card
# needs is inside `payload`, and reading only the top level names no tool.
ASK='[{"type":"CUSTOM","name":"approval.requested","value":{"id":"r1","description":"claude-code asks to run Bash","tier":"high","payload":{"agent":"claude-code","tool":"Bash","arguments":{"command":"touch hello.txt"},"preview":"To Ana:\nhello there"}}}]'
ASK_Q="events=$(enc "$ASK")&step=50"

# Three notices, the direct message first: the line keeps it over the group
# message and the build that came after it, then lets all go once seen.
NOW=$(date +%s)
NOTICES='[{"type":"CUSTOM","name":"notification","timestamp":'$((NOW-30))',"value":{"app":"Signal","summary":"Ana","body":"call me","urgency":1,"importance":3}},
          {"type":"CUSTOM","name":"notification","timestamp":'$((NOW-20))',"value":{"app":"Signal","summary":"Team","body":"Ana: hi all","urgency":1,"importance":2}},
          {"type":"CUSTOM","name":"notification","timestamp":'$((NOW-10))',"value":{"app":"CI","summary":"Build done","body":"","urgency":1,"importance":1}}]'
NOTICES_Q="events=$(enc "$NOTICES")&step=50"
SEEN=$(printf '%s' "$NOTICES" | sed 's/}]$/},{"type":"CUSTOM","name":"notification.seen","value":{"before":'$((NOW-15))'}}]/')
SEEN_Q="events=$(enc "$SEEN")&step=50"
# Signal taking Ana's card back once she was read there (dbus_daemon's
# CloseNotification): that notice alone goes, by the daemon's id for it.
CLOSED=$(printf '%s' "$NOTICES" | sed 's/"importance":3}}/"importance":3,"id":5}}/; s/}]$/},{"type":"CUSTOM","name":"notification.seen","value":{"id":5}}]/')
CLOSED_Q="events=$(enc "$CLOSED")&step=50"
# The cockpit's "mark all read": the keys of Ana's message and the build at once.
ALLREAD=$(printf '%s' "$NOTICES" | sed 's/}]$/},{"type":"CUSTOM","name":"notification.seen","value":{"keys":['$((NOW-30))','$((NOW-10))']}}]/')
ALLREAD_Q="events=$(enc "$ALLREAD")&step=50"
ASK2='[{"type":"CUSTOM","name":"approval.requested","value":{"id":"r1","payload":{"tool":"Bash"}}},
       {"type":"CUSTOM","name":"approval.requested","value":{"id":"r2","payload":{"tool":"Write"}}},
       {"type":"CUSTOM","name":"approval.resolved","value":{"id":"r1"}}]'
ASK2_Q="events=$(enc "$ASK2")&step=50"

mkdir -p shots
shoot() {
  # $1 = state name -> shots/$1.png, $2 = query string
  chrome --headless=old --no-sandbox --disable-crash-reporter --ozone-platform=headless \
    --enable-unsafe-swiftshader --use-angle=swiftshader --in-process-gpu --hide-scrollbars \
    --window-size=320,320 "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1" \
    --virtual-time-budget=1500 --user-data-dir="$(mktemp -d -p "$PROFILES")" \
    --screenshot="$PWD/shots/$1.png" "http://127.0.0.1:$PORT/avatar/index.html?$2" 2>/dev/null
}

# At the height the window grows to for a card (hai_window.py's `grow_dock`),
# so the shot shows what the owner sees: a question with its buttons under it,
# not the top of one cut off by the closed window's own strip.
shoot_tall() {
  chrome --headless=old --no-sandbox --disable-crash-reporter --ozone-platform=headless \
    --enable-unsafe-swiftshader --use-angle=swiftshader --in-process-gpu --hide-scrollbars \
    --window-size=320,460 "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1" \
    --virtual-time-budget=1500 --user-data-dir="$(mktemp -d -p "$PROFILES")" \
    --screenshot="$PWD/shots/$1.png" "http://127.0.0.1:$PORT/avatar/index.html?$2" 2>/dev/null
}

# Dumps first: the 14000ms one is the long pole, the shots fill in beside it.
run d dump 'state=idle' 1200
run d dump 'state=listening' 1200
run d dump 'state=thinking' 1200
run d dump 'state=research' 1200
run d dump 'state=speaking' 1200
run d dump 'state=working' 1200
run d dump 'state=speaking' 300
run d dump 'state=speaking' 900
run d dump 'state=idle&cue=success' 300
run d dump 'state=idle&cue=success' 2500
run d dump "$NOTIF_Q" 700
run d dump "$NOTIF2_Q" 700
run d dumpToast "$NOTIF_Q" 700
run d dumpToast "$NOTIF_Q" 13000
run d dumpAsk "$ASK_Q" 700
run d dumpAsk "$ASK_Q" 14000
run d dumpToast "$ASK_Q" 700
run d dumpAsk "$ASK2_Q" 900
run d dumpNotice "$NOTICES_Q" 900
run d dumpNotice "$SEEN_Q" 900
run d dumpNotice "$CLOSED_Q" 900
run d dumpNotice "$ALLREAD_Q" 900
for s in idle listening thinking research working speaking; do run s shoot "$s" "state=$s"; done
run s shoot notification "$NOTIF_Q"
run s shoot notification2 "$NOTIF2_Q"
run s shoot_tall approval "$ASK_Q"
collect
set --; for f in "$OUT"/d*; do set -- "$@" "$(cat "$f")"; done

python3 - "$@" <<'PY'
import json, os, sys

names = ["idle", "listening", "thinking", "research", "speaking", "working"]
dumps = [json.loads(a) for a in sys.argv[1:7]]
for name, d in zip(names, dumps):
    assert d["ready"] and not d["error"], (name, d)
    assert d["frames"] > 0, (name, "canvas did not advance", d)
    assert d["state"] == name, (name, d)
    assert d["fallback"] is True, (name, "this body is always the procedural orb, no art asset to fall back from", d)
    print(f"ok {name:<9} frames={d['frames']} viseme={d['viseme']} cue={d['cue']}")

assert dumps[0]["frames"] < dumps[1]["frames"] * 0.6, ("idle redraws as often as an active state", dumps[0], dumps[1])
print("ok idle      redraws at a lower rate than an active state")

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
assert t1["body"] == "Ana: call at 4?" and t1["urgency"] == 1, ("toast fields wrong", t1)
print(f"ok toast     shown: {t1['app']!r} / {t1['summary']!r} / {t1['body']!r}")

t2 = json.loads(sys.argv[14])
assert not t2["visible"] and t2["dismissals"] == 1, ("toast did not auto-dismiss", t2)
print("ok toast     auto-dismissed on its own")

a1 = json.loads(sys.argv[15])
assert a1["waiting"] == 1 and a1["id"] == "r1", ("approval card did not show", a1)
assert a1["what"] == "claude-code: Bash", ("card names neither the agent nor the tool", a1)
assert "touch hello.txt" in a1["detail"], ("card does not show what would run", a1)
assert a1["message"] == "To Ana:\nhello there", ("card does not show the message a send sends", a1)
print(f"ok ask       card shown: {a1['what']!r} / {a1['detail']!r}")

a2 = json.loads(sys.argv[16])
assert a2["waiting"] == 1 and a2["id"] == "r1", ("card left before it was answered", a2)
print("ok ask       card stays up past the toast's own lifetime")

# Empty, not a JSON object: `showToast` never ran, so the diagnostics pre was
# never written at all — which is the whole assertion.
at = sys.argv[17].strip()
assert at == "", ("an approval toasted as well as raising its question", at)
print("ok ask       raises no toast of its own: the question is the notification")

a3 = json.loads(sys.argv[18])
assert a3["waiting"] == 1 and a3["id"] == "r2", ("a queued approval was lost or not promoted", a3)
print("ok ask       second queues behind the first, resolving the first promotes it")

notice = sys.argv[19].strip()
assert notice == "Signal: Ana — call me", ("the line did not keep the direct message", notice)
print(f"ok notice    keeps the most personal unseen one: {notice!r}")
notice = sys.argv[20].strip()
assert notice == "CI: Build done", ("seen notices stayed, or a later one went", notice)
print("ok notice    seen ones go, the one after stays")
notice = sys.argv[21].strip()
assert notice == "Signal: Team — Ana: hi all", ("a notice its app closed stayed", notice)
print("ok notice    one its app closed goes by id, the next most personal takes the line")
notice = sys.argv[22].strip()
assert notice == "Signal: Team — Ana: hi all", ("a notice marked read with the rest stayed", notice)
print("ok notice    mark all read lets go of every key it names, the rest stays")

names = names + ["notification", "notification2", "approval"]
floor = 8000
for name in names:
    path = f"shots/{name}.png"
    size = os.path.getsize(path)
    assert size > floor, (name, "screenshot too small, looks blank", size, path)
    print(f"ok shot      {path} {size}B")

print("OK: code-built body offline, 6 states + viseme change + cue lifecycle + notification toast + shots")
PY
