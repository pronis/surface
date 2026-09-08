#!/usr/bin/env python3
"""HAI OS always-on avatar window: GTK3 + WebKit2, X11 or Hyprland.

One undecorated, always-on-top, skip-taskbar window holding a WebKit2 view on
the avatar page, anchored to the top-right of a monitor's work area and
transparent wherever the toolkit allows it (an RGBA visual under a running
compositor, plus a transparent WebKit background).

Two placement backends, picked from the session rather than from a flag:

* **X11** — `_NET_WM_STATE_ABOVE` and `gtk_window_move`, which KDE/X11 honours.
  The hints go on the window before it is mapped, so they hold even with no
  window manager running (that is what `window/check.sh` grades under Xvfb).
* **Hyprland** (so, Omarchy) — none of that exists on Wayland: a client cannot
  position itself or ask to stay on top. `hypr.py` asks the compositor for the
  equivalent instead, `float` + `pin` + a move dispatch. Every X11 call below
  is left in place and is simply inert there.

Another Wayland compositor gets the GTK defaults: the window opens and works,
it just lands wherever that compositor puts it. `gtk-layer-shell` is the
portable answer for those and is a package to install (`extra/gtk-layer-shell`
on Arch); the hyprctl route needs nothing that is not already on an Omarchy
box, which is why it came first.

    python3 window/hai_window.py --url http://127.0.0.1:8080/avatar/index.html
"""

from __future__ import annotations

import argparse
import os
import sys

# Run as a script, `window/` is already sys.path[0]; loaded any other way
# (tests import this file by path) it is not, and the sibling import fails.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import hypr  # noqa: E402  (the path above has to be set first)

TITLE = "HAI OS avatar"
DEFAULT_URL = "http://127.0.0.1:8080/avatar/index.html"
# Long enough for the page to paint its first frames before the pixbuf grab.
SCREENSHOT_SETTLE_MS = 1200
# Hyprland only: how long to keep asking the compositor to place a window it
# has not mapped yet. 25 x 120ms is three seconds — far past the ~200ms a map
# actually takes, and short enough that a window it will never map says so.
PLACEMENT_RETRY_MS = 120
PLACEMENT_TRIES = 25
AVATAR_MARKERS = ("/avatar/index.html", "/avatar/rive/index.html")


def derive_cockpit_url(avatar_url):
    """The cockpit URL that sits beside `avatar_url` on the same server, if any."""
    for marker in AVATAR_MARKERS:
        idx = avatar_url.find(marker)
        if idx != -1:
            return avatar_url[:idx] + "/cockpit/index.html"
    return None


def top_right(workarea, size, margin):
    """Position of a `size` window in the top-right of `workarea`, `margin` in.

    `workarea` is (x, y, w, h), `size` is (w, h); the result is clamped to the
    area's own origin so an oversized window still lands on the monitor.
    """
    ax, ay, aw, ah = workarea
    w, h = size
    return ax + max(aw - w - margin, 0), ay + max(min(margin, ah - h), 0)


def parse_size(text):
    w, _, h = text.lower().partition("x")
    return int(w), int(h)


def parse_args(argv=None):
    env = os.environ.get
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--url", default=env("HAI_WINDOW_URL", DEFAULT_URL))
    p.add_argument("--size", type=parse_size, default=env("HAI_WINDOW_SIZE", "320x320"))
    p.add_argument("--margin", type=int, default=int(env("HAI_WINDOW_MARGIN", "24")))
    p.add_argument(
        "--monitor",
        type=int,
        default=int(env("HAI_WINDOW_MONITOR", "-1")),
        help="monitor index to anchor to; -1 is the primary one",
    )
    p.add_argument("--screenshot", metavar="PNG", help="write the window's pixels here once loaded")
    p.add_argument(
        "--exit-after", type=float, default=0.0, help="quit after N seconds; 0 runs until closed"
    )
    p.add_argument(
        "--cockpit-url",
        default=env("HAI_WINDOW_COCKPIT_URL"),
        help="opened on click; derived from --url (avatar -> cockpit) when unset",
    )
    p.add_argument(
        "--dashboard-size",
        type=parse_size,
        default=env("HAI_WINDOW_DASHBOARD_SIZE", "1280x800"),
        help="window size grown to on click, before loading the cockpit",
    )
    return p.parse_args(argv)  # argparse runs `type` over a string default too


def main(argv=None):
    args = parse_args(argv)

    import gi

    gi.require_version("Gdk", "3.0")
    gi.require_version("GdkPixbuf", "2.0")
    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, WebKit2  # noqa: F401

    if Gdk.Display.get_default() is None:
        print(
            "hai-window: no display — set DISPLAY (X11) or WAYLAND_DISPLAY and retry",
            file=sys.stderr,
        )
        return 2

    GLib.set_prgname("hai-window")  # the WM_CLASS a KDE window rule would match
    width, height = args.size

    win = Gtk.Window(title=TITLE)
    win.set_decorated(False)
    win.set_resizable(False)
    win.set_skip_taskbar_hint(True)
    win.set_skip_pager_hint(True)
    # Both hints must be set before the window is mapped: with a WM, GTK sends
    # the client message either way; with none (xvfb) it only writes
    # _NET_WM_STATE itself, from the pre-map state, as the window is mapped.
    win.set_keep_above(True)
    win.set_app_paintable(True)  # skips the theme's opaque background
    win.set_size_request(width, height)
    win.set_default_size(width, height)
    win.connect("destroy", Gtk.main_quit)

    screen = win.get_screen()
    visual = screen.get_rgba_visual()
    if visual is not None and screen.is_composited():
        win.set_visual(visual)

    view = WebKit2.WebView()
    view.set_background_color(Gdk.RGBA(0, 0, 0, 0))
    win.add(view)

    on_hyprland = hypr.active()

    def anchor_x11(*_):
        display = Gdk.Display.get_default()
        monitor = display.get_monitor(args.monitor) if args.monitor >= 0 else None
        monitor = monitor or display.get_primary_monitor() or display.get_monitor(0)
        area = monitor.get_workarea()
        x, y = top_right(
            (area.x, area.y, area.width, area.height), win.get_size(), args.margin
        )
        win.move(x, y)
        return False

    def anchor_hyprland(size):
        """Ask the compositor to float, pin and corner the window at `size`.

        Hyprland maps a window a beat after the client shows it, and refuses to
        place one it has not mapped, so this retries on its own timer instead of
        hanging off `map-event` — GTK considers the window mapped first.
        """
        tries = [PLACEMENT_TRIES]

        def attempt():
            tries[0] -= 1
            try:
                x, y = top_right(hypr.workarea(args.monitor), size, args.margin)
                if hypr.place(os.getpid(), x, y, size):
                    return False
            except hypr.HyprError as exc:
                print(f"hai-window: hyprland placement failed: {exc}", file=sys.stderr)
                return False
            if tries[0] <= 0:
                print("hai-window: hyprland never mapped the window", file=sys.stderr)
                return False
            return True

        GLib.timeout_add(PLACEMENT_RETRY_MS, attempt)

    def anchor(*_):
        # `args.size`, not `win.get_size()`: this only ever runs on the map,
        # which is before any switch to the dashboard, and the dispatch has to
        # carry a size the compositor can act on rather than one GTK has not
        # settled yet. The dashboard does its own call, with its own size.
        if on_hyprland:
            anchor_hyprland(args.size)
        else:
            anchor_x11()
        return False

    if not on_hyprland:
        anchor()  # a position asked for before the map, so there is no jump
    win.connect("map-event", anchor)  # a WM that ignored the initial position

    # Click transitions the small chromeless avatar into the full cockpit
    # dashboard: grow the window first, then load the dashboard page into the
    # same view, rather than navigating in place at the idle size — the
    # cockpit is a multi-panel layout that a 320x320 avatar window cannot show.
    cockpit_url = args.cockpit_url or derive_cockpit_url(args.url)
    ui = {"dashboard": False}

    def show_dashboard():
        if ui["dashboard"] or not cockpit_url:
            return
        ui["dashboard"] = True
        width, height = args.dashboard_size
        win.set_size_request(width, height)
        win.resize(width, height)
        # The new size, not `win.get_size()`: GTK still reports the old one
        # until the resize has been through the compositor, and on Hyprland the
        # dispatch carries the size itself.
        if on_hyprland:
            anchor_hyprland(args.dashboard_size)
        else:
            anchor_x11()
        view.load_uri(cockpit_url)

    def on_click(_widget, event):
        if event.button == 1:
            show_dashboard()
        return False

    view.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
    view.connect("button-press-event", on_click)

    def screenshot_path():
        if not args.screenshot:
            return None
        if not ui["dashboard"]:
            return args.screenshot
        stem, dot, ext = args.screenshot.rpartition(".")
        return f"{stem}-dashboard.{ext}" if dot else args.screenshot + "-dashboard"

    def grab():
        gdk_window = win.get_window()
        path = screenshot_path()
        if gdk_window is None or path is None:
            return False
        pixbuf = Gdk.pixbuf_get_from_window(
            gdk_window, 0, 0, gdk_window.get_width(), gdk_window.get_height()
        )
        if pixbuf is not None:
            pixbuf.savev(path, "png", [], [])
        return False

    def on_load(_view, event):
        # Only a finished load earns a screenshot, so a missing file is a failed
        # page and not a slow one.
        if args.screenshot and event == WebKit2.LoadEvent.FINISHED:
            GLib.timeout_add(SCREENSHOT_SETTLE_MS, grab)

    view.connect("load-changed", on_load)

    if args.exit_after > 0:
        GLib.timeout_add(int(args.exit_after * 1000), lambda: (Gtk.main_quit(), False)[1])

    view.load_uri(args.url)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
