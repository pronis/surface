#!/bin/sh
# Run window/typeprobe.py natively on Wayland, inside a private virtual KWin that draws
# nowhere: its own HOME, config, runtime dir and session bus, so it cannot reach the
# desktop session (a nested KWin on the real HOME once rewrote the desktop's scaling).
#
#     PROBE=base,ring,ring-flat sh window/kwinprobe.sh dmabuf shm
#
# Each argument is a run: dmabuf (WebKit's GPU compositing) or shm
# (WEBKIT_DISABLE_DMABUF_RENDERER=1, what hai_window.py sets under XWayland). The web
# process uses the real GPU here (it lists its render-node fds and driver), unlike Xvfb.
# Found on 2026-10-22: the ring cost ~11 ms of main thread a frame composited, ~255 shm.
set -u
HS=$(cd "$(dirname "$0")/.." && pwd)
ISO=$(mktemp -d)
mkdir -p "$ISO/home" "$ISO/config" "$ISO/cache" "$ISO/data" "$ISO/run"
chmod 700 "$ISO/run"
SITE=$(ls -d "$HS"/.venv/lib/python3*/site-packages)
cd "$HS" || exit 1
. ./gpu-quiet.sh
env -i PATH="$PATH" HOME="$ISO/home" XDG_CONFIG_HOME="$ISO/config" XDG_CACHE_HOME="$ISO/cache" \
  XDG_DATA_HOME="$ISO/data" XDG_RUNTIME_DIR="$ISO/run" LANG=C.UTF-8 \
  VK_LOADER_DRIVERS_DISABLE="$VK_LOADER_DRIVERS_DISABLE" \
  __EGL_VENDOR_LIBRARY_FILENAMES="${__EGL_VENDOR_LIBRARY_FILENAMES:-}" \
  RUNS="$*" HS="$HS" SITE="$SITE" PROBE="${PROBE:-base,ring}" \
  dbus-run-session --config-file="$HS/window/private-bus.conf" -- sh -c '
    kwin_wayland --virtual --width 2880 --height 1800 --socket probe-0 >"$XDG_RUNTIME_DIR/kwin.log" 2>&1 &
    K=$!
    for i in $(seq 50); do [ -S "$XDG_RUNTIME_DIR/probe-0" ] && break; sleep 0.2; done
    [ -S "$XDG_RUNTIME_DIR/probe-0" ] || { echo "kwin did not start"; cat "$XDG_RUNTIME_DIR/kwin.log"; kill $K; exit 1; }
    for m in $RUNS; do
      echo "== $m"
      if [ "$m" = shm ]; then export WEBKIT_DISABLE_DMABUF_RENDERER=1; else unset WEBKIT_DISABLE_DMABUF_RENDERER; fi
      WAYLAND_DISPLAY=probe-0 GDK_BACKEND=wayland PYTHONPATH="$HS/src:$SITE" \
        timeout 300 python3 "$HS/window/typeprobe.py" "$HS/cockpit" 2880 1800 >"$XDG_RUNTIME_DIR/out" 2>&1 &
      P=$!
      sleep 14
      for w in $(pgrep -x -P $P python3 | xargs -r -n1 pgrep -x WebKitWebProces -P); do
        echo "web $w render-node fds $(ls -l /proc/$w/fd 2>/dev/null | grep -c renderD)," \
          "llvmpipe threads $(cat /proc/$w/task/*/comm | grep -c llvmpipe)"
      done
      wait $P
      grep -E "latency|rror" "$XDG_RUNTIME_DIR/out"
    done
    kill $K; wait $K 2>/dev/null
  '
rm -rf "$ISO"
