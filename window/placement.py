"""Where the window sits: anchoring it to the work area, following its size, and
stepping aside for a fullscreen window.

One class, `Placement`, built by `window.main()` with the window and the shared
`WindowState`. It owns the size-save debounce, the blank-across-a-swap timer and the
fullscreen follower; everything it needs from the parts built after it is a hook
attribute `main()` assigns before the window is shown.
"""

from __future__ import annotations

import os
import sys

import hypr
import kwin
from gi.repository import Gdk, GLib
from shared import (
    MIN_DASHBOARD,
    PLACEMENT_RETRY_MS,
    PLACEMENT_TRIES,
    STATE_SAVE_DEBOUNCE_MS,
    SWAP_BLANK_MS,
    TITLE,
    anchored,
    beside,
    coalesced,
    comfortable_zoom,
    dock_height,
    fitted_size,
    idle_size,
    level_with,
    mini_size,
    read_window_zoom,
    shared_inset,
    shared_size,
    step_zoom,
    write_window_size,
    write_window_zoom,
)


class Placement:
    """Hooks, set by `main()` before the window is shown: `holder`, `cockpit_view`,
    `css_scale`, `shown`, `tell_pages`, `set_rules`, `bind_voice`, `bind_summon`,
    `stack`, `restack`."""

    def __init__(self, win, state, on_hyprland, normal_size, kwin_session=None):
        self.win = win
        self.state = state
        self.on_hyprland = on_hyprland
        # KDE's native Wayland window, placed by KWin scripts (`kwin.Session`); None elsewhere.
        self.kwin = kwin_session
        self.normal_size = normal_size
        self.args = state.args
        self.ui = state.ui
        self.cover = state.cover
        self.minimised = state.minimised
        self.cinny = state.cinny
        self.card_metrics = state.card_metrics
        self.swap = {"timer": None}
        self.state_save = {"timer": None}
        self.follow_soon = coalesced(GLib.idle_add, self.follow_fullscreen)
        self.pinned = None  # the size `pin` last published, None while unpinned
        self.set_zoom = read_window_zoom()  # Ctrl +/-'s level, None for the default

    def anchor_monitor(self):
        """The monitor the window anchors to: `--monitor`, else the primary one."""
        display = Gdk.Display.get_default()
        monitor = display.get_monitor(self.args.monitor) if self.args.monitor >= 0 else None
        return monitor or display.get_primary_monitor() or display.get_monitor(0)

    def workarea_x11(self):
        area = self.anchor_monitor().get_workarea()
        return area.x, area.y, area.width, area.height

    def compositor(self):
        """Who places the window: `hypr` or the KWin session, both answering `place` and
        `geometry`; None on X11, where the window places itself."""
        return hypr if self.on_hyprland else self.kwin

    def workarea(self):
        """The anchor monitor's usable area as KWin last reported it, else GDK's: a native
        Wayland client is told only the monitor's whole geometry, panels included."""
        if self.kwin is not None:
            g = self.anchor_monitor().get_geometry()
            area = self.kwin.workarea((g.x, g.y, g.width, g.height))
            if area is not None:
                return area
        return self.workarea_x11()

    def compositor_workarea(self):
        return hypr.workarea(self.args.monitor) if self.on_hyprland else self.workarea()

    def adopt_drag(self):
        """Make wherever the owner dropped the window the new anchor.

        Read before anything resizes, so both numbers are settled: after a drag
        the window has been standing still since the button came up. Not on
        Hyprland, where a dragged window returns to the anchor at the next
        resize; on KDE the frame is the one KWin last reported.
        """
        if not self.ui["dragged"] or self.on_hyprland:
            self.ui["dragged"] = False
            return
        self.ui["dragged"] = False
        if self.kwin is not None:
            frame = self.kwin.geometry(os.getpid(), TITLE)
            if frame is None:
                return
            x, y, w, _h = frame
        else:
            x, y = self.win.get_position()
            w, _h = self.win.get_size()
        ax, ay, aw, ah = self.workarea()
        self.ui["inset"] = (ax + aw - (x + w), y - ay)
        # The same corner on a screen of another size (the TV, the laptop) is the same share of it.
        self.ui["inset_share"] = (self.ui["inset"][0] / aw, self.ui["inset"][1] / ah)

    def inset(self, area):
        """The (right, top) inset on `area` = (x, y, w, h): `shared_inset` of the last drop."""
        return shared_inset(self.ui["inset"], self.ui.get("inset_share"), area[2:])

    def anchor_x11(self, size):
        area = self.workarea_x11()
        where = anchored(area, size, self.inset(area))
        # One request carrying both the position and the size, not `win.move()`
        # after `win.resize()`. A window manager clamps a move so the window
        # stays on screen, and it clamps against the size it currently knows:
        # asking a 1280-wide cockpit to move to the orb's own x put its left
        # edge at screen width minus 1280 — and the shrink that followed left
        # the orb sitting at that clamped position instead of the top right
        # corner. Measured under KWin originally; the check now runs openbox,
        # which clamps the same way.
        gdk_win = self.win.get_window()
        if gdk_win is None:
            self.win.move(*where)
            return False
        # The minimum-size hint is clamped against too, and GTK only writes a
        # new one on its own idle: asking for the orb's position while the
        # cockpit's 480px floor was still the published minimum put the window
        # at screen width minus 480. `pin` publishes the hints for the size
        # being asked for first, in the same call stack.
        self.pin(size)
        gdk_win.move_resize(where[0], where[1], size[0], size[1])
        return False

    def pin(self, size):
        """Publish `size` as both the minimum and the maximum size (X11 only).

        KWin snaps a window dragged to a screen edge or corner into a tile (or
        maximises it at the top edge) only when it reads the window as
        resizable, and for an X11 window that means a minimum below the maximum
        (`X11Window::isResizable`, KWin 6.6). A tile once took the window over a
        quarter of the screen and saved that tile's size as the cockpit's own.
        Set on GTK's side too, which otherwise rewrites the hints without a
        maximum on its next resize; `unpin` lifts it for the grip alone.
        """
        size = tuple(size)
        if self.on_hyprland or self.ui["full"] or self.pinned == size:
            return
        hints = Gdk.Geometry()
        hints.min_width, hints.min_height = size
        hints.max_width, hints.max_height = size
        mask = Gdk.WindowHints.MIN_SIZE | Gdk.WindowHints.MAX_SIZE
        self.win.set_geometry_hints(None, hints, mask)
        gdk_win = self.win.get_window()
        if gdk_win is not None:
            gdk_win.set_geometry_hints(hints, mask)
            self.pinned = size
        self.commit_hints()

    def unpin(self):
        """Let the WM resize the window again, down to the cockpit's floor: called
        right before the grip hands its gesture over, so the hints reach KWin ahead
        of the resize request: through the X server, or natively with the frame
        the grip waits for (`after_commit`)."""
        if self.on_hyprland:
            return
        self.pinned = None
        self.win.set_geometry_hints(None, None, 0)
        gdk_win = self.win.get_window()
        if gdk_win is not None:
            hints = Gdk.Geometry()
            hints.min_width, hints.min_height = MIN_DASHBOARD
            gdk_win.set_geometry_hints(hints, Gdk.WindowHints.MIN_SIZE)
        self.commit_hints()

    def commit_hints(self):
        """A native Wayland window's size hints reach KWin only with its next frame, and a
        window at rest draws none: unpinned, KWin still read it as not resizable."""
        if self.kwin is not None:
            self.win.queue_draw()

    def after_commit(self, then):
        """Run `then` once the window's next frame has reached the compositor, at once
        where hints are not held back (X11, Hyprland, which ignores them)."""
        clock = self.win.get_frame_clock() if self.kwin is not None else None
        if clock is None:
            then()
            return
        handler = []

        def painted(_clock):
            # After GDK's own after-paint handler, connected at realize, which commits.
            clock.disconnect(handler[0])
            then()

        handler.append(clock.connect("after-paint", painted))
        self.win.queue_draw()

    def anchor_compositor(self, size):
        """Ask the compositor to corner the window at `size` (Hyprland also floats and pins it).

        Hyprland maps a window a beat after the client shows it, and refuses to
        place one it has not mapped, so this retries on its own timer instead of
        hanging off `map-event` — GTK considers the window mapped first. KWin's
        script waits for the map itself and answers True at once.
        """
        tries = [PLACEMENT_TRIES]
        self.pin(size)  # KWin holds a native window to its size hints: the new size's first

        def attempt():
            tries[0] -= 1
            try:
                if self.ui["full"]:
                    # A placement would re-pin the window and leave fullscreen. Mapped again
                    # after a takeover hid it, Hyprland's popup rule pinned it and GTK had
                    # dropped the fullscreen the takeover took: it stayed at the 480x320 floor.
                    if not self.on_hyprland:
                        return False
                    if hypr.unpin(os.getpid(), TITLE):
                        self.win.fullscreen()
                        return False
                else:
                    area = self.compositor_workarea()
                    x, y = anchored(area, size, self.inset(area))
                    if self.compositor().place(os.getpid(), x, y, size, title=TITLE):
                        return False
            except (hypr.HyprError, kwin.KWinError) as exc:
                print(f"window: placement failed: {exc}", file=sys.stderr)
                return isinstance(exc, hypr.HyprTimeout) and tries[0] > 0  # busy, not refused
            if tries[0] <= 0:
                print("window: hyprland never mapped the window", file=sys.stderr)
                return False
            return True

        GLib.timeout_add(PLACEMENT_RETRY_MS, attempt)

    def anchor(self, *_):
        # `ui["size"]`, never `win.get_size()`: the size this window means to
        # be is state it keeps, and the toolkit's answer lags a resize.
        if self.compositor() is not None:
            self.anchor_compositor(self.ui["size"])
        else:
            self.anchor_x11(self.ui["size"])
        return False

    def follow_fullscreen(self):
        try:
            mine, covered = hypr.fullscreen_state(os.getpid(), TITLE)
        except hypr.HyprError as exc:
            print(f"window: fullscreen check failed: {exc}", file=sys.stderr)
            return False
        if mine is not None:
            self.cover["monitor"] = mine
        if self.cover["monitor"] in covered and not self.cover["hidden"]:
            self.cover["hidden"] = True
            self.win.hide()
        elif self.cover["monitor"] not in covered and self.cover["hidden"]:
            self.cover["hidden"] = False
            if not self.minimised["on"]:  # a minimised window stays away until summoned
                self.win.show()
        return False

    def uncover(self):
        """Out of the way of a card's click: the fullscreen window steps down,
        and its `fullscreen` event shows the avatar again (`follow_fullscreen`)."""
        if not (self.on_hyprland and self.cover["hidden"]):
            return
        try:
            hypr.leave_fullscreen(os.getpid(), self.cover["monitor"])
        except hypr.HyprError as exc:
            print(f"window: leaving fullscreen failed: {exc}", file=sys.stderr)

    def watch_fullscreen(self):
        try:
            for name in hypr.events():
                if name in hypr.FULLSCREEN_EVENTS:
                    self.follow_soon()
                elif name == "configreloaded":
                    # A reload rebuilds the bindings from the config files and
                    # drops every one asked for at runtime — and Hyprland
                    # reloads on its own whenever one of those files is saved.
                    # The window rules go with them: a card mapped after a
                    # reload filled half the screen tiled, then shrank.
                    self.set_rules()
                    self.bind_voice()
                    self.bind_summon()
        except OSError as exc:
            print(f"window: hyprland event socket lost: {exc}", file=sys.stderr)

    def spot_beside(self, popup, area, frame):
        """(x, y, height) putting `popup` on the orb's free side, its middle on
        the ring's centre, for the orb's window at `frame` = (x, y, w, h).

        The height is asked for after the caller has filled the card, so it is
        this card's.
        """
        width = self.card_metrics["width"]
        x = beside(area, frame, width, self.card_metrics["gap"])
        # At the cards' own width: `get_preferred_size` measured a wrapped answer at its
        # one-line width (2360px, 66px tall where 320px wide is 88), and the stack sized
        # to that was cut off (2026-11-19).
        _minimum, height = popup.get_preferred_height_for_width(width)
        return x, level_with(area, frame, height), height

    def place_beside(self, popup):
        """X11: the frame's own position, not `ui["inset"]` — a dragged window
        only becomes the new anchor at the next resize (`adopt_drag`)."""
        frame = self.win.get_window().get_frame_extents()
        x, y, _height = self.spot_beside(
            popup, self.workarea_x11(), (frame.x, frame.y, frame.width, frame.height))
        popup.resize(1, 1)  # down to the cards' own height
        popup.move(x, y)

    def place_beside_compositor(self, popup):
        """Wayland: the same spot, asked of the compositor, which alone knows
        where the orb is. On Hyprland the popup maps floating and pinned by
        `popup_rule`; this moves it, retrying like `anchor_compositor` until it has mapped.
        """
        tries = [PLACEMENT_TRIES]

        def attempt():
            if not popup.get_visible():
                return False  # emptied and hidden before it ever mapped
            tries[0] -= 1
            try:
                wm = self.compositor()
                frame = wm.geometry(os.getpid(), TITLE)
                if frame is None and self.cover["hidden"]:
                    # Hidden under a fullscreen window, the orb has no frame to
                    # ask for; unplaced, Hyprland centres the stack on screen.
                    area = self.compositor_workarea()
                    x, y = anchored(area, self.ui["size"], self.inset(area))
                    frame = (x, y, *self.ui["size"])
                if frame is not None:
                    x, y, height = self.spot_beside(popup, self.compositor_workarea(), frame)
                    if wm.place(os.getpid(), x, y, (self.card_metrics["width"], height),
                                title=popup.get_title()):
                        return False
            except (hypr.HyprError, kwin.KWinError) as exc:
                print(f"window: notification placement failed: {exc}", file=sys.stderr)
                return isinstance(exc, hypr.HyprTimeout) and tries[0] > 0  # busy, not refused
            if tries[0] <= 0:
                print("window: hyprland never mapped the notification stack", file=sys.stderr)
                return False
            return True

        GLib.timeout_add(PLACEMENT_RETRY_MS, attempt)

    def persist_size_soon(self, size, share=None):
        if self.state_save["timer"] is not None:
            GLib.source_remove(self.state_save["timer"])

        def flush():
            self.state_save["timer"] = None
            try:
                write_window_size(size, scale=self.css_scale(), share=share)
            except OSError as exc:
                print(f"window: could not save the window size: {exc}", file=sys.stderr)
            return False

        self.state_save["timer"] = GLib.timeout_add(STATE_SAVE_DEBOUNCE_MS, flush)

    def on_configure(self, _widget, event):
        # Only the dashboard size is ever worth remembering: the idle orb's
        # size is `--size`'s own business (it is never dragged), and saving
        # it here would overwrite a good saved dashboard size with the orb's
        # on every ordinary open/close toggle. Nor the screen's, while F11
        # holds the cockpit fullscreen.
        if self.ui["level"] == 1 and not self.ui["full"]:
            self.ui["size"] = (event.width, event.height)
            # The next open grows to what was dragged, not to the startup size. Only the
            # grip's drag is the owner's: Hyprland shrank the open cockpit to its floor
            # across a lid close and lock, and that size came back on every open.
            if self.ui.get("resizing"):
                self.args.dashboard_size = self.ui["size"]
                self.args.dashboard_scale = self.css_scale()
                self.args.dashboard_share = event.width / self.workarea()[2]
                self.persist_size_soon(self.ui["size"], self.args.dashboard_share)
            self.zoom(event.width)
        # The cards are anchored to the orb, not to the screen: dragging the
        # orb across the desktop carries whatever is waiting beside it, rather
        # than leaving it standing where the orb used to be. Every pixel of the
        # drag, so they travel with it instead of jumping at the drop.
        elif self.stack.get_children():
            self.restack()
        return False

    def resize_to(self, size, blank=None):
        """Grow or shrink; with `blank` (ms) the window is hidden across the change.

        The dock passes none, which is the whole point of it: the orb and the
        chat are one document at two sizes, so stepping between them never
        drops the socket or the reply on screen.
        """
        if blank is not None:
            self.blank_for_swap(blank)
        self.adopt_drag()  # before the resize: the position is only settled until then
        width, height = size
        self.ui["size"] = size
        self.win.set_size_request(width, height)
        self.win.resize(width, height)
        # The size request is also the WM's minimum-size hint, so leaving it at
        # the size just asked for would let the edit-mode grip grow the window
        # and never shrink it. Relaxed to a floor once the resize has been
        # asked for: small enough that any deliberate drag inward is honoured,
        # large enough that the cockpit never becomes a sliver nothing can be
        # read in or grabbed back from.
        if self.ui["level"] == 1:
            self.win.set_size_request(*MIN_DASHBOARD)
        if self.compositor() is not None:
            self.anchor_compositor(size)
        else:
            self.anchor_x11(size)

    def unblank(self):
        if self.swap["timer"] is not None:
            GLib.source_remove(self.swap["timer"])
            self.swap["timer"] = None
        self.holder.show()
        v = self.cinny["view"]
        (v if v is not None and v.get_visible() else self.shown()).grab_focus()
        return False

    def blank_for_swap(self, ms=SWAP_BLANK_MS):
        self.holder.hide()
        if self.swap["timer"] is not None:
            GLib.source_remove(self.swap["timer"])
        # A load that never finishes — a dead cockpit server, a 404 — must not
        # leave an invisible window with no way back.
        self.swap["timer"] = GLib.timeout_add(ms, self.unblank)

    def zoom(self, width):
        """The cockpit, and Messages' view with it, at the zoom the owner set, else at
        `comfortable_zoom` for a window `width` window pixels wide."""
        level = self.set_zoom or comfortable_zoom(width, self.css_scale())
        self.cockpit_view.set_zoom_level(level)
        if self.cinny["view"] is not None:
            self.cinny["view"].set_zoom_level(level)

    def zoom_by(self, direction):
        """Ctrl + (1), Ctrl - (-1) or Ctrl 0 (0, back to the default), saved per box."""
        current = self.cockpit_view.get_zoom_level()
        self.set_zoom = step_zoom(current, direction) if direction else None
        try:
            write_window_zoom(self.set_zoom)
        except OSError as exc:
            print(f"window: could not save the zoom: {exc}", file=sys.stderr)
        if self.ui["full"]:
            monitor = self.win.get_display().get_monitor_at_window(self.win.get_window())
            self.zoom(monitor.get_geometry().width)
        else:
            self.zoom(self.dashboard_target()[0])

    def dashboard_target(self):
        """The size the cockpit opens at on this screen: the dragged one's share of it
        (`shared_size`), else, for a size saved before the share was, `fitted_size`."""
        area = self.workarea()[2:]
        return (shared_size(self.args.dashboard_size, self.args.dashboard_share, area)
                or fitted_size(self.args.dashboard_size, self.args.dashboard_scale, self.css_scale(), area))

    def set_full(self, on):
        """Fill the screen with the cockpit, scaled up rather than reflowed."""
        if on == self.ui["full"]:
            return
        self.ui["full"] = on
        if on:
            monitor = self.win.get_display().get_monitor_at_window(self.win.get_window())
            self.zoom(monitor.get_geometry().width)
            self.unpin()  # the screen's size is past the pinned maximum
            if self.on_hyprland:
                try:
                    hypr.unpin(os.getpid(), TITLE)
                except hypr.HyprError as exc:
                    print(f"window: unpinning for fullscreen failed: {exc}", file=sys.stderr)
            self.win.fullscreen()
        else:
            self.zoom(self.dashboard_target()[0])
            self.win.unfullscreen()
            self.pin(self.ui["size"])
            if self.kwin is not None:
                self.anchor_after_unfullscreen()
            elif self.compositor() is not None:
                self.anchor_compositor(self.ui["size"])  # Hyprland floats and pins it again

    def anchor_after_unfullscreen(self):
        """KWin puts back the frame it saved before the fullscreen once it answers the
        unfullscreen, after any placement asked before that: the orb closed from a
        fullscreen cockpit kept the cockpit's left edge (2026-12-09). So anchor again
        when GTK reports the fullscreen gone, at whatever size the window means to be then."""
        handler = []

        def changed(_win, event):
            if not event.changed_mask & Gdk.WindowState.FULLSCREEN:
                return False
            self.win.disconnect(handler[0])
            if not event.new_window_state & Gdk.WindowState.FULLSCREEN and not self.ui["full"]:
                self.anchor()
            return False

        handler.append(self.win.connect("window-state-event", changed))

    def closed_size(self):
        """The closed window's size for the screen as it is now, read at every close: a
        TV plugged in or out since startup changes the monitor and the dpi under the
        window. `normal_size` None means no `--size` was given, so the orb follows the monitor."""
        if self.state.small():
            return mini_size(self.css_scale())
        if self.normal_size is not None:
            return self.normal_size
        return idle_size(self.anchor_monitor().get_geometry().width)

    def refit_closed(self):
        """Resize the closed window when the screen under it changed: a TV unplugged
        puts the orb back at the laptop's size without an open and close."""
        if self.ui["level"] == 0 and self.closed_size() != self.args.size:
            self.args.size = self.closed_size()
            self.ui["orb"] = self.state.orb_edge()
            self.resize_to(self.args.size)
            self.tell_pages()
        return False

    def fit_orb(self, was):
        """The closed window takes the small or the normal size after `small()` changed."""
        if self.state.small() != was:
            self.args.size = self.closed_size()
            if self.ui["level"] == 0:
                self.ui["orb"] = self.state.orb_edge()
                self.resize_to(self.args.size)
        self.tell_pages()

    def grow_dock(self, wanted):
        """Height the closed window for a dock asking for more than the strip.

        Only closed: the cockpit is sized by the owner's own drag, and a dock
        height reported by the page it left would fight it.
        """
        if self.ui["level"] != 0 or self.state.small():  # the mini orb has no dock to grow
            return
        height = dock_height(self.args.size[1], wanted)
        if height == self.ui["size"][1]:
            return
        self.resize_to((self.args.size[0], height))
