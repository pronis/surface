#!/usr/bin/env python3
"""The composition's always-on avatar window: GTK3 + WebKit2, X11 or Hyprland.

One undecorated, always-on-top, skip-taskbar window holding two WebKit2 views
(the avatar page and, once first opened, the cockpit), anchored to the top-right
of a monitor's work area and transparent wherever the toolkit allows it (an RGBA
visual under a running compositor, plus a transparent WebKit background).

Three placement backends, picked from the session rather than from a flag:

* **X11** — `_NET_WM_STATE_ABOVE` and `gtk_window_move`, which KDE/X11 honours.
  The hints go on the window before it is mapped, so they hold even with no
  window manager running (that is what `window/check.sh` grades under Xvfb).
* **Hyprland** (so, Omarchy) — none of that exists on Wayland: a client cannot
  position itself or ask to stay on top. `hypr.py` asks the compositor for the
  equivalent instead, `float` + `pin` + a move dispatch. Every X11 call below
  is left in place and is simply inert there.
* **KWin** (KDE Plasma 6, Wayland only) — the same, asked of KWin through
  scripts (`kwin.Session`): it keeps the window above and borderless, moves it,
  and reports back where it is. Through XWayland, as it ran until 2026-11-25,
  every frame took a CPU copy at the desktop's fractional scale.

Any other Wayland compositor is given the X11 backend through XWayland, where
the window manager honours the same calls as on a real X server (`gdk_backend`).

    python3 window/window.py --url http://127.0.0.1:18704/avatar/index.html
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import signal
import socket
import sys
import threading

# Run as a script, `window/` is already sys.path[0]; loaded any other way
# (tests import this file by path) it is not, and the sibling import fails.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cinnamon  # noqa: E402  (the path above has to be set first)
import hypr  # noqa: E402
import kde  # noqa: E402
import kwin  # noqa: E402
import tray  # noqa: E402
from pronis_env import env as read_env  # noqa: E402
from shared import (  # noqa: E402,F401  (re-exported: the tests and checks read these off this module)
    ASK_TITLE,
    AVATAR_MARKERS,
    COCKPIT,
    DASHBOARD_MAX_ZOOM,
    DASHBOARD_TARGET_WIDTH,
    DEFAULT_PORTS,
    DEFAULT_TOKEN_DIR,
    DEFAULT_TOKEN_FILE,
    DEFAULT_URL,
    DOCK_MAX,
    DOCK_STRIP,
    FACE_NAMES,
    FACE_RATIO,
    IDLE_DIVISOR,
    IDLE_MAX,
    IDLE_MIN,
    JSC_GC_SIGNAL,
    MIN_DASHBOARD,
    MINI_CSS,
    MINIMISE_MINUTES,
    OPTION_NAMES,
    ORB_CENTRE,
    PLACEMENT_RETRY_MS,
    PLACEMENT_TRIES,
    PROJECT_MAX,
    REVEAL_MS,
    SCREENSHOT_SETTLE_MS,
    STALE_CHECK_S,
    STATE_SAVE_DEBOUNCE_MS,
    SUMMON_TOGGLE,
    SWAP_BLANK_MS,
    TITLE,
    TOAST_CSS,
    TOAST_GAP,
    TOAST_MS,
    TOAST_STACK_MAX,
    TOAST_TITLE,
    TOAST_WIDTH,
    VOICE_TOGGLE,
    WEB_MEMORY_LIMIT_MB,
    WINDOW_STATE_FILE,
    WindowState,
    adopt_version,
    anchored,
    beside,
    cinny_base,
    coalesced,
    comfortable_zoom,
    default_dashboard_size,
    default_token_file,
    derive_cockpit_url,
    dock_height,
    external_url,
    face_script,
    fitted_size,
    guarded,
    head_moved,
    idle_size,
    loopback_base,
    mini_size,
    navigation_verdict,
    own_origin,
    own_pages,
    own_scope,
    page_version,
    parse_size,
    read_token,
    read_window_options,
    read_window_scale,
    read_window_share,
    read_window_size,
    token_script,
    top_right,
    window_title,
    write_window_options,
    write_window_size,
)

#: A talk's id as `talks.py` mints it: all a page may hand the cockpit's JS.
TALK_ID = re.compile(r"^[0-9a-f]{12}$")


SCREEN_SETTLE_MS = 1500  # monitor hotplug to the dpi change that follows it
# Closed by Plasma's logout: `Restart=on-failure` brings this back, so a cancelled logout keeps the orb.
LOGOUT_EXIT = 75


def parse_args(argv=None):
    env = read_env
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--url", default=env("PRONIS_WINDOW_URL", DEFAULT_URL))
    # 256, not the avatar body's own 320: the orb and its label only fill the
    # middle ~64% of the raster, so a 320 window puts 60px of nothing down each
    # side. The canvas scales to whatever this is (avatar/index.html).
    p.add_argument("--size", type=parse_size, default=env("PRONIS_WINDOW_SIZE", "auto"))
    p.add_argument("--margin", type=int, default=int(env("PRONIS_WINDOW_MARGIN", "24")))
    p.add_argument(
        "--monitor",
        type=int,
        default=int(env("PRONIS_WINDOW_MONITOR", "-1")),
        help="monitor index to anchor to; -1 is the primary one",
    )
    p.add_argument("--screenshot", metavar="PNG", help="write the window's pixels here once loaded")
    p.add_argument("--mute", action="store_true", help="play no sound (the checks)")
    p.add_argument(
        "--exit-after", type=float, default=0.0, help="quit after N seconds; 0 runs until closed"
    )
    p.add_argument(
        "--cockpit-url",
        default=env("PRONIS_WINDOW_COCKPIT_URL"),
        help="opened on click; derived from --url (avatar -> cockpit) when unset",
    )
    p.add_argument(
        "--token-file",
        default=env("PRONIS_TOKEN_FILE") or default_token_file(),
        help="the cockpit's own token, handed to its pages as window.pronisToken",
    )
    p.add_argument(
        "--dashboard-size",
        type=parse_size,
        default=default_dashboard_size(env),
        help="window size grown to on click, before loading the cockpit",
    )
    p.add_argument(
        "--voice-key",
        default=env("PRONIS_VOICE_KEY", "F10"),
        help="bound in Hyprland or KDE to toggle the microphone from anywhere; empty binds nothing",
    )
    p.add_argument(
        "--summon-key",
        default=env("PRONIS_SUMMON_KEY", "SUPER + F10"),
        help="bound in Hyprland, KDE or Cinnamon to hide the window or bring it back; empty binds nothing",
    )
    p.add_argument(
        "--minimise-minutes",
        type=float,
        default=float(env("PRONIS_WINDOW_MINIMISE_MINUTES", str(MINIMISE_MINUTES))),
        help="a minimised window returns after this long; 0 never",
    )
    return p.parse_args(argv)  # argparse runs `type` over a string default too


def gdk_backend(env):
    """The GDK backend to ask for, or None to leave GTK's own choice alone.

    A Wayland session that is neither Hyprland nor KDE goes through XWayland: a
    native Wayland client cannot position itself or stay on top, and only
    Hyprland (`hypr.py`) and KWin (`kwin.py`) are asked to instead. `wayland`
    stays as the fallback for a session with no XWayland; an explicit
    `GDK_BACKEND` always wins.

    A Wayland session with no `DISPLAY` yet (the unit started before Plasma
    exported it) asks for x11 alone: GTK would otherwise find `wayland-0` by
    itself and open the native window, while a failed start is retried by
    systemd with the full environment.
    """
    wayland = env.get("WAYLAND_DISPLAY") or env.get("XDG_SESSION_TYPE") == "wayland"
    if env.get("GDK_BACKEND") or not wayland or hypr.active(env) or kwin.active(env):
        return None
    return "x11,wayland" if env.get("DISPLAY") else "x11"


def mesa_egl_vendor(sys_root, glvnd_dirs):
    """The Mesa EGL vendor file, when an NVIDIA card sits beside a display GPU Mesa drives.

    glvnd hands WebKit's EGL to NVIDIA's library whenever it is installed, so the web
    processes held the discrete GPU awake while the display ran on the integrated
    one; `WEBKIT_WEB_RENDER_DEVICE_FILE` did not move them. None when the boot
    display is NVIDIA's, or there is no NVIDIA card, or no Mesa vendor file.
    """
    drivers, display = set(), None
    for card in pathlib.Path(sys_root, "class/drm").glob("card[0-9]*"):
        driver = card / "device/driver"
        if not driver.exists():
            continue
        drivers.add(driver.resolve().name)
        vga = card / "device/boot_vga"
        if vga.is_file() and vga.read_text().strip() == "1":
            display = driver.resolve().name
    if "nvidia" not in drivers or display in (None, "nvidia"):
        return None
    for d in glvnd_dirs:
        found = sorted(pathlib.Path(d).glob("*mesa*.json"))
        if found:
            return str(found[0])
    return None


def feed_watchdog(glib, env=os.environ):
    """Tell systemd the GTK main loop is alive, at half its `WatchdogSec`.

    A wedged main loop leaves the window taking no input while the unit still
    reads as running (JavaScriptCore's GC deadlocked it twice on 2026-10-22,
    see `JSC_GC_SIGNAL`). The ping runs on the main loop, so a wedged loop stops
    it and systemd restarts the window. Without the unit's watchdog (a check,
    a terminal) this does nothing.
    Returns the source id, or None when there is no watchdog to feed."""
    addr, usec = env.get("NOTIFY_SOCKET"), env.get("WATCHDOG_USEC")
    if not addr or not usec:
        return None
    if addr.startswith("@"):  # an abstract socket
        addr = "\0" + addr[1:]
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)

    def ping():
        try:
            sock.sendto(b"WATCHDOG=1", addr)
        except OSError as exc:
            print(f"window: watchdog ping failed: {exc}", file=sys.stderr)
        return True

    ping()
    return glib.timeout_add(max(1, int(usec) // 2000), ping)


def script_path(name):
    """A script beside this file, as the path a key is bound to."""
    return str(pathlib.Path(__file__).resolve().parent / name)


def kde_bind(key, toggle):
    """Bind `key` to a toggle on KDE, taking it from the component an older window bound (kde.bind, `legacy`)."""
    kde.bind(key, script_path(toggle.script), toggle.name, toggle.desktop_id,
             legacy=kde.Retired(toggle.old_desktop_id, script_path(toggle.old_script), toggle.old_name))


def main(argv=None):
    args = parse_args(argv)
    # Only the saved size carries the dpi it was dragged at; a `--dashboard-size` or env one is taken as given.
    saved = args.dashboard_size == read_window_size()
    args.dashboard_scale = read_window_scale() if saved else None
    args.dashboard_share = read_window_share() if saved else None

    backend = gdk_backend(os.environ)
    if backend:  # before gi opens the display
        os.environ["GDK_BACKEND"] = backend
        # Under XWayland the DMA-BUF renderer kept Xwayland at 80-100% of a core
        # while typing in Messages and the keys queued behind it; shared memory
        # measured 5-30%. Inherited by the web processes; an explicit value wins.
        os.environ.setdefault("WEBKIT_DISABLE_DMABUF_RENDERER", "1")
    if backend or kwin.active():
        mesa = mesa_egl_vendor("/sys", ("/etc/glvnd/egl_vendor.d", "/usr/share/glvnd/egl_vendor.d"))
        if mesa:
            os.environ.setdefault("__EGL_VENDOR_LIBRARY_FILENAMES", mesa)

    # JavaScriptCore pauses threads for its GC with SIGUSR1 unless told otherwise,
    # and the toggle below takes SIGUSR1 after WebKit has installed it: the GC's
    # pause then reached the toggle, never acked, and the main loop deadlocked
    # waiting on the collector. Read once when WebKit first loads; each web
    # process still logs "invalid option" for it (JSC's option parser), harmless.
    os.environ.setdefault("JSC_SIGNAL_FOR_GC", str(int(JSC_GC_SIGNAL)))

    import gi
    from gi.repository import GLib
    from pick_path import program_name, window_dirs

    # Before Gtk is imported: its init freezes the X11 res_class from the
    # prgname, and the class is what a KDE window rule matches.
    GLib.set_prgname(program_name())

    gi.require_version("Gdk", "3.0")
    gi.require_version("GdkPixbuf", "2.0")
    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    # The window's parts import gi at their top, so they load here, after the
    # environment above is set, and not at the top of this file.
    from cards import Cards
    from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk, WebKit2  # noqa: F401
    from messages import Messages
    from pages import Pages
    from placement import Placement

    if Gdk.Display.get_default() is None:
        print(
            "window: no display — set DISPLAY (X11) or WAYLAND_DISPLAY and retry",
            file=sys.stderr,
        )
        return 2

    auto_size = args.size is None
    if auto_size:
        display = Gdk.Display.get_default()
        monitor = display.get_monitor(args.monitor) if args.monitor >= 0 else None
        monitor = monitor or display.get_primary_monitor() or display.get_monitor(0)
        args.size = idle_size(monitor.get_geometry().width)
    width, height = args.size

    win = Gtk.Window(title=TITLE)
    win.set_decorated(False)
    # Resizable, even though every ordinary size change is this file's own
    # `win.resize()` call: `set_resizable(False)` makes GTK pin the WM size
    # hints' min and max to the current size, and a WM honours those hints
    # over a `begin_resize_drag` request — the edit-mode grip would ask and
    # be silently clamped straight back. `Placement.pin` pins them itself at
    # rest, so KWin never snaps the window into a tile, and `unpin` lifts the
    # pin for the grip's own gesture alone.
    win.set_resizable(True)
    win.set_skip_taskbar_hint(True)
    win.set_skip_pager_hint(True)
    # Both hints must be set before the window is mapped: with a WM, GTK sends
    # the client message either way; with none (xvfb) it only writes
    # _NET_WM_STATE itself, from the pre-map state, as the window is mapped.
    win.set_keep_above(True)
    # KWin activates a window that maps with no user time, and an activated
    # keep-above window drops a fullscreen video under it: every restart
    # (git_sync's included) put the avatar over the owner's film. The
    # Hyprland twin of this is `hypr.no_initial_focus`.
    win.set_focus_on_map(False)
    win.set_app_paintable(True)  # skips the theme's opaque background
    win.set_size_request(width, height)
    win.set_default_size(width, height)
    win.connect("destroy", Gtk.main_quit)

    screen = win.get_screen()

    def css_scale():
        """Window pixels per CSS pixel: Xft.dpi/96 under XWayland, where GTK lengths are
        device pixels and CSS `px` is not dpi-scaled; 1 on Hyprland, where GTK scales for us.
        Read at every use, never once: the dpi is not yet set when the window starts at login."""
        if (not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
                and "X11" in type(screen.get_display()).__name__):
            return max(1.0, Gtk.Settings.get_default().props.gtk_xft_dpi / 1024 / 96)
        return 1.0

    # The closed window's size is `args.size` from here on; `normal_size` is the owner's
    # `--size`, or None when the orb follows the monitor (`Placement.closed_size`).
    options = read_window_options()
    normal_size = None if auto_size else args.size
    if options["mini"]:
        args.size = mini_size(css_scale())
        win.set_size_request(*args.size)
        win.set_default_size(*args.size)

    # What the window's parts share (`shared.WindowState`); the dicts are named here
    # as well, so the code still in `main()` reads them as it always did.
    wstate = WindowState(args, options)
    minimised = wstate.minimised
    ui = wstate.ui
    keyboard = wstate.keyboard
    cinny = wstate.cinny
    loaded_at = wstate.loaded_at
    cover = wstate.cover
    press = wstate.press
    # While minimised the tray icon is the one thing on screen: a click calls `summon`.
    tray_icon = tray.Tray(lambda: summon())

    visual = screen.get_rgba_visual()
    # No `is_composited()` gate: this window starts with the session, and KWin
    # answers False until its compositor is up, which left the window on a
    # depth-24 visual for the rest of its life — an opaque black slab behind a
    # page that is transparent everywhere but the orb. An RGBA visual with no
    # compositor running costs nothing: the alpha is composited against black,
    # which is what a depth-24 window shows there anyway.
    if visual is not None:
        win.set_visual(visual)

    page_origins = {own_origin(u) for u in (
        args.url, args.cockpit_url or derive_cockpit_url(args.url))} - {None}

    # One context for both views, so storage, cookies and the cockpit token in
    # localStorage are shared exactly as they were when one view held both pages.
    # A new context, not the default, because memory pressure is set only at construction;
    # it keeps the storage folders the window always had (`window_dirs`: ~/.local/share/hai-window
    # until setup moves it), so the token and the logins stay whatever the class is called.
    # glibc raises its mmap threshold each time a big block is freed, so the orb's per-frame
    # canvas buffers end up carved from the brk heap, which never shrinks: its web process held
    # 7.2 GB of heap, 6.6 GB of it in swap, after 9 hours (2026-11-29). A fixed threshold keeps
    # blocks of 128 KB and up in mmap, returned on free. Set before the web processes spawn,
    # which inherit it; this process read its own malloc settings at start.
    os.environ.setdefault("MALLOC_MMAP_THRESHOLD_", "131072")
    # Painted on the GPU, a page keeps a graphics cache per painting thread that WebKit 2.52 never
    # empties, hidden or under memory pressure: the cockpit held 1.5 GB of it and a Messages view
    # 0.6 GB (2026-12-30, Intel, where that is system RAM). The CPU paints; the GPU still composites.
    os.environ.setdefault("WEBKIT_SKIA_ENABLE_CPU_RENDERING", "1")
    pressure = WebKit2.MemoryPressureSettings.new()
    pressure.set_memory_limit(WEB_MEMORY_LIMIT_MB)
    data_dir, cache_dir = window_dirs()
    manager = WebKit2.WebsiteDataManager(
        base_data_directory=str(data_dir), base_cache_directory=str(cache_dir))
    context = WebKit2.WebContext(memory_pressure_settings=pressure, website_data_manager=manager)
    # No HTTP cache. `python3 -m http.server` (what pronis-cockpit.service runs)
    # sends Last-Modified and no Cache-Control, so WebKit caches heuristically
    # and keeps serving the avatar page it read the first time — an edit to
    # avatar/index.html then does nothing here until that expires, however
    # many times the window is restarted.
    context.set_cache_model(WebKit2.CacheModel.DOCUMENT_VIEWER)
    messages_base = cinny_base(args.cockpit_url or derive_cockpit_url(args.url))

    # The script runs only in the top frame and only where `location.origin` is one of
    # this window's own, so neither a frame inside the cockpit nor a page on another
    # port of the same host (the pattern below ignores ports) can read the token.
    hand_token = token_script(read_token(args.token_file), sorted(page_origins))
    token_pages = own_pages(args.url, args.cockpit_url or derive_cockpit_url(args.url))

    # Two views, one shown at a time: the orb's page and the cockpit's. Closing
    # to the orb hides the cockpit's view instead of loading the orb into it, so
    # the cockpit document (its terminals, its sockets, the Messages iframe)
    # survives the close. A hidden view is unmapped, which WebKit reports to the
    # page as `visibilityState: "hidden"`: that is how the cockpit knows nobody
    # is looking (notifications dim only when seen).
    on_hyprland = hypr.active()
    # KDE's native window: placed and kept above by KWin scripts, which report its frame back.
    kwin_session = None
    if not on_hyprland and kwin.active() and "Wayland" in type(screen.get_display()).__name__:
        kwin_session = kwin.Session((TITLE, TOAST_TITLE, ASK_TITLE),
                                    on_change=lambda report: on_kwin_report(report))
        try:
            kwin_session.start()
        except kwin.KWinError as exc:
            # Unplaced, the window opens mid-screen under other windows: a failed start
            # is retried by systemd (`Restart=on-failure`) once KWin answers.
            print(f"window: KWin did not take the window's scripts: {exc}", file=sys.stderr)
            return 1
    pages = Pages(win, wstate, context, page_origins, hand_token, token_pages, on_hyprland)
    orb_view = pages.make_view()
    cockpit_view = pages.make_view()
    holder = Gtk.Stack()
    holder.add(orb_view)
    holder.add(cockpit_view)
    # An overlay so Messages can be a second view over the cockpit (see `on_cinny`).
    overlay = Gtk.Overlay()
    overlay.add(holder)
    win.add(overlay)

    placement = Placement(win, wstate, on_hyprland, normal_size, kwin_session)
    messages = Messages(win, wstate, context, overlay)

    if on_hyprland:
        pages.set_rules()

    def bind_voice():
        """The page's own keydown only hears the key while this window has
        focus; the compositor's binding is what makes it work from anywhere."""
        if not args.voice_key:
            return
        try:
            if on_hyprland:
                hypr.bind(args.voice_key, script_path(VOICE_TOGGLE.script), VOICE_TOGGLE.description)
            else:
                kde_bind(args.voice_key, VOICE_TOGGLE)
        except (hypr.HyprError, kde.KdeError) as exc:
            print(f"window: could not bind {args.voice_key}: {exc}", file=sys.stderr)

    def bind_summon():
        """The compositor's key that hides the window and brings it back: the one
        way to the window that needs nothing on screen, as the window is hidden."""
        if not args.summon_key:
            return
        toggle = script_path(SUMMON_TOGGLE.script)
        try:
            if on_hyprland:
                hypr.bind(args.summon_key, toggle, SUMMON_TOGGLE.description)
            elif on_kde:
                kde_bind(args.summon_key, SUMMON_TOGGLE)
            else:
                cinnamon.bind(args.summon_key, toggle, SUMMON_TOGGLE.description)
        except (hypr.HyprError, cinnamon.CinnamonError, kde.KdeError) as exc:
            print(f"window: could not bind {args.summon_key}: {exc}", file=sys.stderr)
            return
        pages.summon = args.summon_key
        # The timer is the way back for a desktop with no key: with one, a hidden
        # window stays hidden until the person brings it back.
        args.minimise_minutes = 0

    # Plasma 6 has no khotkeys to run a hand-made entry, so the window binds there too.
    on_kde = not on_hyprland and kde.active()
    if on_hyprland or on_kde:
        bind_voice()
        bind_summon()
    elif cinnamon.active():
        bind_summon()

    def shown():
        """The view on screen: the cockpit's at level 1, the orb's otherwise."""
        return cockpit_view if ui["level"] == 1 else orb_view

    def tell_active():
        """Tell the cockpit whether the owner is in it, which its clipboard rule asks
        (keyboard.js, `pronisInWindow`). Only KWin's word; elsewhere the page judges alone."""
        if kwin_session is not None:
            inside = json.dumps(ui["level"] == 1 and kwin_session.is_in(TITLE))
            cockpit_view.run_javascript(
                f"window.pronisActive && window.pronisActive({inside})", None, None, None)

    def name_project(project):
        """Put the focused terminal's "<dir> : <launcher>" in front of the title.

        ActivityWatch records the focused window's title, and this window is where
        the terminals live, so the title is what lets per-project time be counted
        (batman-time reads "<dir> : <cmd> — <app>"). Empty puts the plain title back.
        """
        title = window_title(project)
        if win.get_title() != title:
            win.set_title(title)

    if not on_hyprland:
        placement.anchor()  # a position asked for before the map, so there is no jump
    win.connect("map-event", placement.anchor)  # a WM that ignored the initial position

    cards = Cards(win, wstate, orb_view, visual, screen, on_hyprland)

    # Phase 5: the owner drags the cockpit's own resize grip and the new size
    # outlives this run. `configure-event` carries it directly — never
    # `win.get_size()`, which answers with the size the window just *left*
    # until the resize has been through the compositor, the same gotcha
    # `anchor()` above is built around.

    win.connect("configure-event", placement.on_configure)
    # A lock screen takes the focus: what the compositor does to the window after is not a drag.
    win.connect("focus-out-event", lambda *_: ui.update(resizing=False) or False)

    # Click transitions the small chromeless avatar into the full cockpit
    # dashboard: grow the window first, then show the cockpit's view (loading it
    # on the first open), rather than laying the cockpit out at the idle size —
    # it is a multi-panel layout that a 320x320 avatar window cannot show.
    cockpit_url = args.cockpit_url or derive_cockpit_url(args.url)
    # Two states, and only the second loads another page: the closed window —
    # an orb over its dock, which is where a notification lands and where a
    # sentence is typed or spoken — and the cockpit. There is no step in
    # between: growing to chat would be growing to what is already on screen.
    LEVELS = 2

    # A page swap and a resize land together, and WebKit keeps painting the
    # document it already has while the window changes size under it: growing
    # left the orb stranded against the left edge of a cockpit-wide window for
    # a beat, and shrinking drew the cockpit into the orb's window. Neither is
    # a better thing to show than nothing — the window is transparent, so a
    # hidden view is simply not there — so the view goes away for the swap and
    # comes back when the new page has loaded (the cockpit: placed its panels
    # — see `on_load`).

    # Both pages are loaded once and stay loaded: same document, same socket,
    # same conversation — growing must not drop the reply you were reading, and
    # closing must not drop the cockpit's terminals and Messages.

    def show(level, terminal=None, route=None):
        """Switch to `level`. The cockpit is loaded by its first open only
        (with `?terminal=` when `terminal` names a tab to select, `?messages=`
        when `route` is a Cinny route to open); later opens show the
        document that is already there."""
        level = max(0, min(LEVELS - 1, level))
        if level == 1 and not cockpit_url:
            return
        if level == ui["level"]:
            # Already open, but a tab or a Messages route was asked for of a cockpit that
            # is not loaded (or is stale): load it with the ask, or the click does nothing.
            if level == 1 and (terminal or route) and pages.cockpit_stale():
                pages.load_cockpit(terminal, route)
            return
        placement.set_full(False)
        ui["level"] = level
        tell_active()
        # The stack belongs beside the orb, and the orb is changing size. The
        # question goes with it: the cockpit has its own approval bars, and the
        # orb page that posts this one is hidden (its messages are dropped).
        cards.hide_ask()
        cards.clear_toasts()
        # A claim belongs to the page on screen: the view that just left cannot
        # report the blur it gets from being hidden (its messages are dropped).
        keyboard["claimed"] = False
        if level == 1:
            # The cockpit never reports an orb, and a stale one from the avatar
            # page would turn the dashboard's top strip into a drag handle.
            ui["orb"] = None
            fresh = pages.cockpit_stale()
            placement.resize_to(placement.dashboard_target(), SWAP_BLANK_MS if fresh else REVEAL_MS)
            holder.set_visible_child(cockpit_view)
            if options["full"]:
                placement.set_full(True)
            if fresh:
                pages.load_cockpit(terminal, route)
            else:
                # The page may still hold a dialog or a focused terminal.
                cockpit_view.run_javascript(
                    "window.pronisKeyboard && window.pronisKeyboard.refresh()", None, None, None)
                if args.screenshot:
                    GLib.timeout_add(SCREENSHOT_SETTLE_MS, grab)
        else:
            name_project("")  # the orb shows no terminal
            ui["orb"] = wstate.orb_edge()
            stale = head_moved(page_version(), loaded_at["orb"])
            args.size = placement.closed_size()  # this screen's, not the one the window started on
            placement.resize_to(args.size, SWAP_BLANK_MS if stale else REVEAL_MS)
            holder.set_visible_child(orb_view)
            # The cockpit stays loaded, so its load never takes Messages away:
            # the view over it goes now and returns when messages.js posts a rect.
            messages.cinny_hide()
            # Nothing in the hidden cockpit keeps the keyboard: a terminal left
            # focused would claim Escape again on return, and Escape closes.
            cockpit_view.run_javascript(
                "document.activeElement && document.activeElement.blur()", None, None, None)
            # What the orb page told the window while it was hidden was dropped:
            # it says it again (the dock's height, its button, a waiting question).
            if stale:
                loaded_at["orb"] = page_version()
                orb_view.load_uri(args.url)
            else:
                orb_view.run_javascript(
                    "window.pronisShown && window.pronisShown()", None, None, None)
            if args.screenshot and not stale:
                GLib.timeout_add(SCREENSHOT_SETTLE_MS, grab)

    def open_terminal(name):
        """Open the cockpit on the terminal a notification came from.

        The name is the tmux session the surface traced the sender to
        (`dbus_daemon.session_of`). A cockpit not loaded yet is loaded with
        `?terminal=`, which `cockpit/terminal.js` reads; a loaded one is told
        through the page's own `window.openTerminal`, which switches to the
        mode carrying the terminal panel and selects the tab.
        """
        # A cockpit session name, either spelling (`claude-1`, an older `hai-claude-1`; surface's SESSION_RE).
        if not (isinstance(name, str) and re.fullmatch(r"[a-z0-9_-]+-\d+", name) and cockpit_url):
            return
        if pages.cockpit_stale():
            show(1, terminal=name)
            return
        show(1)
        cockpit_view.run_javascript(
            f"window.openTerminal && window.openTerminal({json.dumps(name)})", None, None, None)

    def open_messages(path):
        """Open the cockpit's Messages on a message, as `open_terminal` does a tab.

        `path` is a Messages notice's Cinny route (the messages addon's `matrix_notify.route`);
        the page's `window.openMessages` opens the dialog and hands it to `on_cinny`."""
        if not (isinstance(path, str) and path.startswith("/") and cockpit_url):
            return
        if pages.cockpit_stale():
            show(1, route=path)
            return
        show(1)
        cockpit_view.run_javascript(
            f"window.openMessages && window.openMessages({json.dumps(path)})", None, None, None)

    def open_talk(talk_id):
        """Open the cockpit's Talk on the talk an answer's notice came from, through the
        page's `window.openTalk`. shortcut: a cockpit not loaded yet opens on the gateway's
        live talk, which is the answer's unless the owner switched since; pass `?talk=` if
        that matters."""
        if not (isinstance(talk_id, str) and TALK_ID.fullmatch(talk_id) and cockpit_url):
            return
        stale = pages.cockpit_stale()
        show(1)
        if not stale:
            cockpit_view.run_javascript(
                f"window.openTalk && window.openTalk({json.dumps(talk_id)})", None, None, None)

    def set_options(new):
        was = wstate.small()
        for name in OPTION_NAMES:
            if name in new:
                options[name] = new[name] is True
        # F11 and the cockpit's fullscreen button both come through here.
        if "full" in new and ui["level"] == 1:
            placement.set_full(options["full"])
        try:
            write_window_options(options)
        except OSError as exc:
            print(f"window: could not save the window options: {exc}", file=sys.stderr)
        placement.fit_orb(was)

    def summon():
        if not minimised["on"]:
            return
        minimised["on"] = False
        tray_icon.hide()
        if minimised["timer"] is not None:
            GLib.source_remove(minimised["timer"])
            minimised["timer"] = None
        cover["hidden"] = False  # summoned wins over a fullscreen's hide
        win.show()  # its map-event places it again

    def minimise():
        """Hide the whole window until `summon`: the key, a SIGUSR1, a question an
        agent is blocked on, or `args.minimise_minutes` — never only a click on the
        window, which is gone. It comes back as the orb, not the cockpit."""
        if minimised["on"] or cards.ask["card"] is not None:  # a waiting question stays on screen
            return
        show(0)
        cards.clear_toasts()
        minimised["on"] = True
        win.hide()
        tray_icon.show()
        if args.minimise_minutes > 0:
            def back():
                minimised["timer"] = None
                summon()
            minimised["timer"] = GLib.timeout_add(
                round(args.minimise_minutes * 60000), guarded(back, False))

    def on_window_message(asked):
        if not isinstance(asked, dict):
            return
        if isinstance(asked.get("options"), dict):
            set_options(asked["options"])
        if asked.get("minimise") is True:
            minimise()
        # The orb's close button, pressed twice. Exit 0, which `Restart=on-failure` leaves
        # ended: the summon key, `window-toggle` or `pronis up` starts the unit again.
        if asked.get("close") is True:
            Gtk.main_quit()
        if asked.get("face") in FACE_NAMES:
            pages.set_face(asked["face"])
        # The cockpit's module script can run after the load's FINISHED, whose
        # tell_pages then found no handler: the page asks again once it has one.
        if asked.get("state") is True:
            pages.tell_pages()

    # `window-toggle` sends this, from the compositor's key or a terminal: the
    # same on every desktop, since it needs neither a compositor nor xdotool.
    GLib.unix_signal_add(
        GLib.PRIORITY_HIGH, signal.SIGUSR1,
        guarded(lambda: summon() if minimised["on"] else minimise(), True))

    def show_dashboard():
        show(1)

    def show_avatar():
        show(0)

    # Left click on the orb opens the dashboard; right click closes it again.
    # It cannot be the same button in both directions: past the orb every left
    # click belongs to the page — the compose box, the microphone, the cockpit's
    # own controls — and a left-click toggle would collapse the window out from
    # under whatever the owner was actually clicking.
    #
    # The orb is also the drag handle, which is why growing moved to the button
    # coming *up*: a press that turns into a drag must not also grow the window.
    #
    # What else drags is the page's own answer, not a guess from here. This
    # window is undecorated at every size, so each page has to say which of its
    # pixels are its title bar — the cockpit's header, the dock's status line —
    # and which belong to a control that a drag would ruin (a text box being
    # selected in, a button being pressed). `{"drag": true}` on mousedown is
    # that answer, and it only arms the gesture: the slop below still decides
    # whether the press was a move or a click.
    DRAG_SLOP = 6  # px of travel before a press is a move, not a click

    def on_orb(event):
        # The page's buttons over the orb take the left button only.
        if event.button != 3 and any(x <= event.x < x + w and y <= event.y < y + h for x, y, w, h in ui["hole"]):
            return False
        return ui["orb"] is not None and event.y <= ui["orb"]

    def on_press(_widget, event):
        if event.button == 1:
            # The orb is a handle without being told; anything else has to ask.
            # `resize` always starts False here too: it is armed only by the
            # grip's own message (below), never by where the press landed.
            press.update(x=event.x_root, y=event.y_root, armed=True,
                         drag=on_orb(event), resize=False)
            ui["resizing"] = False
            # Pinned again after the grip's gesture left it unpinned, before
            # anything else (KWin's own Meta+drag included) can move it.
            placement.pin(ui["size"])
        elif event.button == 3:
            # On the closed orb a right click switches the small and the normal orb;
            # anywhere in the cockpit it closes back to the orb.
            if ui["level"] == 0 and on_orb(event):
                set_options({"mini": not options["mini"]})
            else:
                show_avatar()
            # Swallowed, not passed on: an open terminal's app has mouse
            # reporting on (Claude Code sets SGR any-event), so a right click
            # that reaches the page is forwarded into the pane as a button-2
            # press — which the agent reads as "paste", and the owner's
            # clipboard lands in its prompt box. Nothing else here wants a
            # right click.
            return True
        return False

    def on_motion(_widget, event):
        if not (press["armed"] and (press["drag"] or press["resize"])):
            return False
        if abs(event.x_root - press["x"]) + abs(event.y_root - press["y"]) < DRAG_SLOP:
            return False
        # Hand the gesture to the window manager: it owns the pointer grab,
        # the snapping and the multi-monitor edges, and on Wayland it is the
        # only thing that may move or resize a window at all.
        press["armed"] = False
        if press["resize"]:
            press["resize"] = False
            ui["resizing"] = True
            placement.unpin()
            # SOUTH_WEST: the grip sits at the bottom-left, and the corner
            # this window is anchored from — the top-right — must not move
            # under a resize the way it would if the WM picked any other edge.
            # After the frame that carries the lifted hints to KWin.
            x, y, time_ = int(event.x_root), int(event.y_root), event.time
            placement.after_commit(lambda: win.begin_resize_drag(
                Gdk.WindowEdge.SOUTH_WEST, 1, x, y, time_))
        else:
            ui["dragged"] = True
            win.begin_move_drag(1, int(event.x_root), int(event.y_root), event.time)
        return True

    def on_release(_widget, event):
        if event.button == 3:
            return True  # its press was swallowed; the release goes with it
        if event.button == 1 and press["armed"]:
            press["armed"] = False
            if ui["level"] == 0 and on_orb(event):
                show_dashboard()
        return False

    overlay.connect("size-allocate", messages.cinny_place)

    music = None
    # A muted window (the checks) gets no player: `set_is_muted` reaches only the page.
    if not args.mute:
        try:
            import music as music_module
            music = music_module.Music(pathlib.Path(__file__).resolve().parent.parent / "cockpit",
                                       pages.to_page)
        except (ImportError, ValueError) as exc:  # no GStreamer typelib: the page plays it itself
            print(f"window: no music player: {exc}", file=sys.stderr)

    # Escape shrinks too, and is the gesture that matters: the cockpit has no
    # close button, so there is nothing on screen to tell anyone which mouse button
    # closes it, and Escape is what a person presses when a panel has taken
    # over the screen. It is not consumed — the cockpit still sees the key, so
    # an open palette closes on the same press.
    # Escape only, deliberately: there is no keyboard way *in*. The window
    # takes focus when it maps, so a key that grows it would turn a stray
    # keystroke after launch into a screen-filling dashboard. Growing stays a
    # click, which nobody does by accident.
    # WebKitGTK hands a key the page did not use *back* to the toplevel, so one
    # Escape arrives here twice carrying the same timestamp — which shrank two
    # levels at once and took the cockpit straight past the dock to the orb.
    # The timestamp is the whole guard: no two real presses share one.
    handled = {"escape": 0}
    # Shift or the keypad give `plus`; a plain Ctrl = is the same key on most layouts.
    # Ctrl _ is left to the terminal: both it and Ctrl - send ^_, a TUI's undo.
    zoom_keys = {Gdk.KEY_plus: 1, Gdk.KEY_equal: 1, Gdk.KEY_KP_Add: 1,
                 Gdk.KEY_minus: -1, Gdk.KEY_KP_Subtract: -1,
                 Gdk.KEY_0: 0, Gdk.KEY_KP_0: 0}

    def on_key(_widget, event):
        # F11 toggles the cockpit fullscreen, focused terminal or not, and is
        # consumed so the page never sees it and WebKit never hands it back.
        # Saved like the size, so the next open (a restart included) is fullscreen too.
        if event.keyval == Gdk.KEY_F11 and ui["level"] == 1:
            set_options({"full": not ui["full"]})
            return True
        # Ctrl + / Ctrl - / Ctrl 0 zoom the cockpit as in a browser, over a terminal too.
        mods = event.state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.MOD1_MASK
                              | Gdk.ModifierType.SUPER_MASK)
        if ui["level"] == 1 and mods == Gdk.ModifierType.CONTROL_MASK:
            direction = zoom_keys.get(event.keyval)
            if direction is not None:
                placement.zoom_by(direction)
                return True
        # A page that has claimed the keyboard gets Escape untouched. This
        # handler is on the toplevel and runs *before* GTK's default handler
        # propagates the key to the focused child, so the page cannot decline
        # it after the fact: preventDefault() in the document is downstream of
        # this decision and never reaches it. The claim is the only way a
        # terminal — where Escape leaves an editor's insert mode or cancels a
        # prompt — can keep a keystroke the window would otherwise spend.
        # Messages' Cinny view holds the focus while it is up, so Escape goes to
        # Cinny and never reaches the cockpit's dialog, which keeps its claim:
        # the window could not be closed from the keyboard. Cinny gets first
        # use (its own menus); handed back unused, Escape closes Messages.
        v = cinny["view"]
        if event.keyval == Gdk.KEY_Escape and v is not None and v.get_visible() and v.has_focus():
            if event.time == handled["escape"]:
                cockpit_view.run_javascript(
                    "document.getElementById('chat')?.close()", None, None, None)
            handled["escape"] = event.time
            return False
        if keyboard["claimed"]:
            return False
        if event.keyval == Gdk.KEY_Escape and event.time != handled["escape"]:
            handled["escape"] = event.time
            show_avatar()
        return False

    win.connect("key-press-event", on_key)

    # The compositor's close collapses to the orb; it must never end the process. GTK3 destroys
    # the window on the default `delete-event`, the `destroy` handler above then
    # quits the main loop, and the unit's `Restart=on-failure` does not bring an
    # exit 0 back — which is how the window went away on 2026-09-11 and stayed
    # away. Collapsing rather than hiding is what keeps the orb on screen, which
    # is the only handle this window has: it is skip-taskbar and skip-pager by
    # design, and the avatar and the cockpit are one window, so anything that
    # takes the window off screen takes the avatar with it. The one close let
    # through is Plasma's at logout: refusing it held the shutdown two minutes.
    # That exit is non-zero, so a logout the owner cancels gets the orb back.
    closed_for_logout = []

    def on_delete(_w, _e):
        if kde.logging_out():
            closed_for_logout.append(True)
            return False
        show_avatar()
        return True

    win.connect("delete-event", on_delete)

    #: One file per state, because the states look different and a check that
    #: overwrote one with the next could only ever grade the last of them.
    SHOT_SUFFIX = {1: "-dashboard"}

    def screenshot_path():
        if not args.screenshot:
            return None
        suffix = SHOT_SUFFIX.get(ui["level"])
        if suffix is None:
            return args.screenshot
        stem, dot, ext = args.screenshot.rpartition(".")
        return f"{stem}{suffix}.{ext}" if dot else args.screenshot + suffix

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

    pages.orb_view = orb_view
    pages.cockpit_view = cockpit_view
    pages.cockpit_url = cockpit_url
    pages.placement = placement
    pages.shown = shown
    pages.music = music
    pages.show_dashboard = show_dashboard
    pages.show_ask = cards.show_ask
    pages.show_toast = cards.show_toast
    pages.focus_source = cards.focus_source
    pages.cinny_hide = messages.cinny_hide
    pages.on_cinny = messages.on_cinny
    pages.open_terminal = open_terminal
    pages.open_messages = open_messages
    pages.open_talk = open_talk
    pages.name_project = name_project
    pages.on_window_message = on_window_message
    pages.grab = grab
    pages.on_press = on_press
    pages.on_motion = on_motion
    pages.on_release = on_release
    placement.holder = holder
    placement.cockpit_view = cockpit_view
    placement.css_scale = css_scale
    placement.zoom(placement.dashboard_target()[0])
    placement.shown = shown
    placement.tell_pages = pages.tell_pages
    placement.set_rules = pages.set_rules
    placement.bind_voice = bind_voice
    placement.bind_summon = bind_summon
    placement.stack = cards.stack
    placement.restack = cards.restack
    cards.placement = placement
    cards.open_terminal = open_terminal
    cards.open_messages = open_messages
    cards.open_talk = open_talk
    cards.open_link = pages.launch_external
    cards.show = show
    cards.summon = summon
    cards.css_scale = css_scale
    cards.rescale()
    messages.cockpit_view = cockpit_view
    messages.shown = shown
    messages.pages = pages
    messages.cards = cards
    if on_hyprland:
        threading.Thread(target=placement.watch_fullscreen, daemon=True).start()

    restack_soon = coalesced(GLib.idle_add, cards.restack)
    pages.tell_active = tell_active

    def on_kwin_report(report):
        """KWin's word on where the window is. A work area known or changed puts the
        window back at its anchor (the first one arrives after the map, which was
        placed against the whole monitor); the orb moving, as under a drag, carries
        the notification stack with it, as `on_configure` does on X11."""
        if report[0] == "active":
            tell_active()
        elif report[0] == "areas":
            if not ui["full"]:
                placement.anchor()
        elif report[1] == TITLE and report[2] is not None and cards.stack.get_children():
            restack_soon()

    cockpit_view.connect("load-failed", pages.on_load_failed)
    pages.wire(orb_view)
    pages.wire(cockpit_view)

    # Each page draws its own stale mark (the orb's dot, the cockpit's refresh button);
    # the window is the one that knows which page version each was loaded at.
    def tell_stale():
        now = page_version()
        adopt_version(loaded_at, now)
        for view, name in ((orb_view, "orb"), (cockpit_view, "cockpit")):
            stale = "true" if head_moved(now, loaded_at[name]) else "false"
            view.run_javascript(f"window.pronisStale && window.pronisStale({stale})", None, None, None)
    GLib.timeout_add_seconds(STALE_CHECK_S, guarded(tell_stale, True))

    if args.exit_after > 0:
        GLib.timeout_add(int(args.exit_after * 1000), lambda: (Gtk.main_quit(), False)[1])

    # A TV plugged in or out changes the monitor and, under XWayland, the dpi a moment
    # later: the closed orb is refitted once both have settled.
    refit_soon = coalesced(
        lambda run: GLib.timeout_add(SCREEN_SETTLE_MS, run),
        guarded(placement.refit_closed, False))
    for source, signal_name in ((win.get_display(), "monitor-added"),
                                (win.get_display(), "monitor-removed"),
                                (screen, "size-changed"),
                                (Gtk.Settings.get_default(), "notify::gtk-xft-dpi")):
        source.connect(signal_name, lambda *_: refit_soon())

    loaded_at["orb"] = page_version()
    orb_view.load_uri(args.url)
    win.show_all()
    # Messages starts syncing now, not on its first open: a first catch-up over
    # hundreds of bridged rooms took long enough to be noticed (MESSAGING.md B13).
    messages.watch_dnd()
    if messages_base:
        messages.make_cinny(messages_base)
    feed_watchdog(GLib)
    Gtk.main()
    return LOGOUT_EXIT if closed_for_logout else 0


if __name__ == "__main__":
    sys.exit(main())
