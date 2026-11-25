# The window native on KDE Wayland

Status: built and checked in a private KWin (2026-11-25, 13ff97b, 8397ba9, 4e4d654; D.162 in hai-os). Left: the look at the live window after the owner restarts hai-window. Script loads use `Scripting.start`: `Script<n>.run` could rerun another script once one was unloaded.

## Why

On KDE the window runs through XWayland (`gdk_backend`), the only X11 client on the box. At the 1.875 desktop scale every frame is drawn oversized by GTK3, copied by Xwayland on the shared-memory renderer (`WEBKIT_DISABLE_DMABUF_RENDERER`, f2f264c) and composited again by KWin. Measured earlier: the same scroll costs the web process 36-56% of a core on that path against 12% on native Wayland (renderer_ab.py, 9328c95), and the ring cost ~255 ms of main thread a frame on shm against ~11 ms composited (kwinprobe.sh, bd314d8). On Omarchy the window is native and smooth. XWayland was chosen only because a native window cannot place itself or stay on top; a KWin script can do both.

## Proven before building (private virtual kwin_wayland, 2026-11-25)

- A KWin script sets `frameGeometry`, `keepAbove` and `skip*` on a native GTK3 window, matched by pid and caption.
- The script reaches back to the window with `callDBus` on its unique bus name (a JSON string argument; numeric arguments did not arrive).
- min == max size hints read as `resizeable: false`, so `Placement.pin` keeps blocking drag-to-edge tiling.
- KWin activates a native window on map whatever `set_focus_on_map` says; the script gives focus back to the window that had it.

## Design

- `kwin.py` gains the window half: a long-lived watcher script (keep-above, skip taskbar/pager/switcher, focus given back on map, every frame and the work area reported back) and `place(pid, x, y, size, title)`, a script that moves the window now or, when it is not mapped yet, when it maps. Both go through the one load-and-run helper `focus_nearest` already uses.
- The window exports one D-Bus object the watcher calls; the last frame and work area per title are cached, so `adopt_drag` and `place_beside` read them as X11 reads its own position.
- `Placement` drives KWin through the same compositor path Hyprland uses, never a third copy: `self.wm` is `hypr`, a KWin adapter, or None for X11.
- `gdk_backend` returns None on KDE Wayland. The X11 path stays for Cinnamon and any other X11 session; XWayland stays the fallback for a Wayland compositor that is neither.
- The Mesa EGL vendor choice (keeps the NVIDIA card asleep) applies on every backend, not only XWayland.

## Chunks

1. `kwin.py` watcher + place + frame receiver, with `tests/test_kwin.py` cases. Done-check: unit tests pass; the scripts build only from validated ints and JSON-encoded titles.
2. `Placement` and `Cards` on the KWin path; `gdk_backend` and the env block in `hai_window.py`; `tests/test_window.py` updated. Done-check: pytest green.
3. A virtual-KWin check (`window/kwinplacecheck.sh`) running the real window natively: anchored at the work area's top right, keep-above, not active on map, the notification stack beside the orb, a moved orb adopted at the next resize. `kwintilecheck` moved to the native window. Done-check: both pass in `window/check.sh`.
4. Docs: `docs/surface.md`, the `hai_window.py` docstring, `DECISIONS.md`. Then the gate, commit, restart `hai-surface` on the owner's word, and look at the live window.
