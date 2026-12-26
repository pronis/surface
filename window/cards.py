"""The notification window: a stack of cards beside the orb, holding toasts and the
question that waits on him.

One class, `Cards`, built by `window.main()` with the window, the shared
`WindowState`, the orb view and the screen's visual. It owns the card window, the
style provider, the stack and the waiting question; what it needs from the parts built
after it, or from `main()`, is a hook attribute `main()` assigns before a card shows.
"""

from __future__ import annotations

import json
import os
import re
import sys

import hypr
import kwin
from gi.repository import Gdk, GLib, Gtk
from shared import (
    ASK_TITLE,
    TOAST_CSS,
    TOAST_GAP,
    TOAST_MS,
    TOAST_STACK_MAX,
    TOAST_TITLE,
    TOAST_WIDTH,
    external_url,
)

#: How much of a chat message the orb's ask card shows before it ellipsizes;
#: the cockpit's card shows all of it.
MESSAGE_LINES = 14


class Cards:
    """Hooks, set by `main()` before a card shows: `placement`, `open_terminal`,
    `open_messages`, `open_talk`, `open_link`, `show`, `summon`, `css_scale`."""

    def __init__(self, win, state, orb_view, visual, screen, on_hyprland):
        self.win = win
        self.state = state
        self.orb_view = orb_view
        self.on_hyprland = on_hyprland
        self.ui = state.ui
        self.minimised = state.minimised
        self.card_metrics = state.card_metrics
        # Notifications sit beside the orb, never over it. Their own window rather
        # than a wider one: a transparent strip next to the orb would still swallow
        # every click meant for the desktop under it. The page posts them
        # (avatar/index.html's `showToast`) because only this side knows where the
        # orb is on screen.
        # Under X11 GTK lengths are device pixels and CSS `px` is not dpi-scaled,
        # so the cards draw at 1/scale of the desktop: grow them by Xft.dpi/96.
        # Hyprland and KDE run the window natively on Wayland, where GTK scales for us. Read
        # again at every card, never once at start: the dpi is not yet set when the
        # window starts at login, and a scale change later has to reach the cards.
        self.style_css = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_screen(
            screen, self.style_css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        # One window holding a stack of cards, newest at the top: a notification
        # and a question waiting on him are the same surface, so a question can
        # never be hidden behind a toast that landed on the same spot, and two
        # notifications arriving together pile up instead of replacing each other.
        # TOPLEVEL, not an override-redirect POPUP: a question's message box has to
        # be typed into, and the keyboard is never given to an override-redirect
        # window.
        self.notif_win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL, title=TOAST_TITLE)
        self.notif_win.set_decorated(False)
        self.notif_win.set_keep_above(True)
        self.notif_win.set_skip_taskbar_hint(True)
        self.notif_win.set_skip_pager_hint(True)
        self.notif_win.set_type_hint(Gdk.WindowTypeHint.UTILITY)
        # It appears while he is working in another window: taking the keyboard
        # would put his next sentence into it. A click gives it focus, which is
        # what typing an answer already costs.
        self.notif_win.set_focus_on_map(False)
        self.notif_win.set_app_paintable(True)  # transparent round the cards' corners
        if visual is not None:
            self.notif_win.set_visual(visual)
        self.stack = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.notif_win.add(self.stack)
        self.stack.show()
        # rescale() needs the `css_scale` hook, which main() sets after building this
        # object: it is called from main() once the hook is in.

        self.toast_text = {}  # card -> (app, summary, body), to spot the same notice again

        # A question waiting on him is a card in the same stack, with the answer on
        # it: the one surface that reaches him while he is working in another
        # window, with nothing to open first. A toast says a thing once and goes;
        # this one stays until the question is answered anywhere.
        self.ask = {"card": None, "widgets": (), "id": None, "lines": ()}

        self.notif_win.connect("key-press-event", self.on_notif_key)

    def rescale(self):
        k = self.css_scale()
        if k == self.card_metrics["k"]:
            return
        self.card_metrics.update(k=k, width=round(TOAST_WIDTH * k), gap=round(TOAST_GAP * k))
        self.style_css.load_from_data(
            re.sub(rb"(\d+)px", lambda m: b"%dpx" % round(int(m[1]) * k), TOAST_CSS))
        self.stack.set_size_request(self.card_metrics["width"], -1)

    def restack(self):
        """Re-place the window around what the stack now holds, or hide it."""
        if not self.stack.get_children():
            self.notif_win.hide()
            return False
        if self.placement.compositor() is not None:
            self.notif_win.show()  # a Wayland window is placed once it has mapped
            self.placement.place_beside_compositor(self.notif_win)
            return False
        self.placement.place_beside(self.notif_win)
        self.notif_win.show()
        return False

    def new_card(self, *classes):
        self.rescale()
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        for name in ("toast", *classes):
            card.get_style_context().add_class(name)
        card.set_size_request(self.card_metrics["width"], -1)
        return card

    def add_line(self, card, name, lines):
        label = Gtk.Label(xalign=0)
        label.get_style_context().add_class(name)
        label.set_line_wrap(lines > 1)
        label.set_lines(lines)
        label.set_ellipsize(3)  # Pango.EllipsizeMode.END, without importing Pango
        card.pack_start(label, False, False, 0)
        return label

    def drop_card(self, card):
        self.toast_text.pop(card, None)
        if card.get_parent() is None:
            return False  # already gone (a timer after a click): nothing to restack
        self.stack.remove(card)
        card.destroy()
        self.restack()
        return False

    def clear_toasts(self):
        """Every card that leaves on its own; a question stays until answered."""
        for card in self.stack.get_children():
            if card is not self.ask["card"]:
                self.drop_card(card)
        return False

    def open_notice(self, notice, card):
        took = bool(notice.get("id"))  # its app takes the click (state.js noticeOpen)
        if "key" in notice:
            self.orb_view.run_javascript(
                f"window.openNotice && window.openNotice({json.dumps(notice)})", None, None, None)
        self.drop_card(card)
        if notice.get("cinny"):
            self.open_messages(notice["cinny"])
        if notice.get("url"):
            # A calendar reminder's meeting or map: the browser, not the cockpit.
            self.open_link(external_url(notice["url"]))
        elif notice.get("talk"):
            self.open_talk(notice["talk"])  # an answer's notice: the talk it was written into
        elif not self.focus_source(notice.get("pids"), took) and not took:
            # Nothing on screen sent it (the composition's own notices, a job's) and no
            # app takes the click: the cockpit is where it can be read.
            self.show(1)
        return False

    def focus_source(self, pids, took_click=False):
        """Focus the window of the process a notice came from. False when none
        owns one, or the nearest is this window itself. On KDE only once its app
        took the click (`took_click`), as a KWin script cannot say whether it found
        a window: a job's notice, with no window, still opens the cockpit there."""
        if not isinstance(pids, list) or os.getpid() in pids:
            return False
        try:
            if self.on_hyprland:
                return hypr.focus_nearest(pids)
            if took_click and kwin.active():
                kwin.focus_nearest(pids)
                return True
        except (hypr.HyprError, kwin.KWinError) as exc:
            print(f"window: focusing the sender failed: {exc}", file=sys.stderr)
        return False

    def show_toast(self, said):
        # A minimised window asked for quiet: the notice stays in the cockpit's Activity.
        if self.minimised["on"] or self.ui["level"] != 0:
            return
        if self.win.get_window() is None:
            return
        # The same notice sent again is one card, the newest (as the Activity
        # row and the orb's line): the older one goes once this one is in the stack.
        same = tuple(str(said.get(name) or "") for name in ("app", "summary", "body"))
        olds = [c for c, t in self.toast_text.items() if t == same]
        card = self.new_card()
        if said.get("mode") == "light":
            card.get_style_context().add_class("light")
        empty = []
        for name, lines in (("app", 1), ("summary", 1), ("body", 2)):
            text = str(said.get(name) or "")
            label = self.add_line(card, name, lines)
            label.set_text(text.upper() if name == "app" else text)
            if not text:
                empty.append(label)
        # `show_all` first, then hide what has no text: it shows every child,
        # so a line hidden before it would come back with the card.
        card.show_all()
        for label in empty:
            label.set_visible(False)
        terminal = said.get("terminal")
        notice = said.get("open")
        # A Box has no window to take a click, so every card is wrapped, in an
        # input-only one that paints nothing round the card's corners. A right
        # click puts any card away; a left click opens what it came from.
        wrapped = Gtk.EventBox()
        wrapped.set_visible_window(False)
        wrapped.add(card)

        # On idle: opening the cockpit clears the stack, and this card must
        # not be destroyed inside its own signal handler.
        def on_card_click(w, event, name=terminal, n=notice):
            if event.button == 3:
                GLib.idle_add(self.drop_card, w)
                return True
            if event.button != 1:
                return False
            if name or n:
                self.placement.uncover()
            if name:
                # Sent from inside a cockpit terminal: the card leads back to it.
                GLib.idle_add(self.open_terminal, name)
            elif n:
                # Anything else: the page marks it seen and, when its app took
                # a default action, hands the click to that app (link.js); the
                # sender's window comes forward, or the cockpit opens.
                GLib.idle_add(self.open_notice, n, w)
            return True

        wrapped.connect("button-release-event", on_card_click)
        if terminal or notice:
            wrapped.set_tooltip_text("Open this terminal" if terminal else "Open it")
            wrapped.connect("realize", lambda w: w.get_window().set_cursor(
                Gdk.Cursor.new_from_name(w.get_display(), "pointer")))
        wrapped.show()
        card = wrapped
        self.toast_text[card] = same
        self.stack.pack_start(card, False, False, 0)
        # Newest on top, but never above a question: that one is what he has to
        # answer, and a toast pushing it down the pile is how it gets missed.
        self.stack.reorder_child(card, 1 if self.ask["card"] is not None else 0)
        # Dropped only now, so the stack never empties and the popup is not hidden
        # and shown again in one breath (which left it unmapped under the pointer).
        for old in olds:
            self.drop_card(old)
        # A stack taller than the screen is nobody's notification centre: the
        # oldest thing that leaves on its own goes when the pile gets there.
        while len(self.stack.get_children()) > TOAST_STACK_MAX:
            oldest = [c for c in self.stack.get_children() if c is not self.ask["card"]][-1]
            self.drop_card(oldest)
        GLib.timeout_add(TOAST_MS, self.drop_card, card)
        self.restack()

    def answer_ask(self, decision, message=""):
        """Hand the answer to the page, which owns the socket and the queue.

        Nothing is decided here and the card holds no credentials: this window
        only draws the question and takes the click. The controls go dead until
        the page says what happened — resolved takes the card down, and a
        failure re-raises the same question with them live again.
        """
        for widget in self.ask["widgets"]:
            widget.set_sensitive(False)
        self.orb_view.run_javascript(
            f"window.answerAsk && window.answerAsk({json.dumps(decision)}, {json.dumps(message)})",
            None, None, None,
        )

    def hide_ask(self):
        if self.ask["card"] is not None:
            card, self.ask["card"], self.ask["widgets"] = self.ask["card"], None, ()
            self.notif_win.set_title(TOAST_TITLE)
            self.drop_card(card)
        return False

    def show_ask(self, asked):
        """`{ask: {...}}` from the page: the question it is showing, or None."""
        if not asked or self.ui["level"] != 0 or self.win.get_window() is None:
            self.hide_ask()
            return
        # An agent is blocked on this answer: a hidden window must not hide it.
        self.summon()
        if (self.ask["card"] is not None and asked.get("id") is not None
                and asked["id"] == self.ask["id"]):
            # The page reposts the question it is already showing (the queue count moved,
            # or an answer failed): redraw its lines, keep what was typed and the focus.
            what, preview, detail, more = self.ask["lines"]
            what.set_text(str(asked.get("what") or "a tool call"))
            preview.set_text(str(asked.get("message") or ""))
            preview.set_visible(bool(asked.get("message")))
            detail.set_text(str(asked.get("detail") or ""))
            detail.set_visible(bool(asked.get("detail")))
            waiting = int(asked.get("more") or 0)
            more.set_text(f"{waiting} more waiting" if waiting > 0 else "")
            more.set_visible(waiting > 0)
            for widget in self.ask["widgets"]:
                widget.set_sensitive(True)  # a failed answer re-raises it with the controls live
            self.restack()  # a line may have appeared or gone
            return
        self.hide_ask()  # the previous question, answered or superseded
        card = self.new_card("ask")
        what = self.add_line(card, "what", 1)
        what.set_text(str(asked.get("what") or "a tool call"))
        # A model review must fit beside the orb, including a long unbroken
        # model id. Scroll the inventory, never the buttons, and omit no lines.
        approve = asked.get("approve") or "Approve"
        if asked.get("approve"):
            scroll = Gtk.ScrolledWindow()
            scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            scroll.set_min_content_height(round(180 * self.card_metrics["k"]))
            preview = Gtk.Label(xalign=0, yalign=0)
            preview.get_style_context().add_class("message")
            preview.set_line_wrap(True)
            preview.set_line_wrap_mode(2)  # Pango.WrapMode.WORD_CHAR, without importing Pango
            preview.set_max_width_chars(1)
            scroll.add(preview)
            card.pack_start(scroll, False, False, 0)
        else:
            # A chat send: who gets what, which its arguments (a text file's path) never say.
            preview = self.add_line(card, "message", MESSAGE_LINES)
        preview.set_text(str(asked.get("message") or ""))
        detail = self.add_line(card, "detail", 2)
        detail.set_text(str(asked.get("detail") or ""))
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, homogeneous=True)
        for decision, label in (("approve", approve), ("deny", "Deny")):
            button = Gtk.Button(label=label)
            button.get_style_context().add_class(decision)
            button.connect("clicked", lambda _b, d=decision: self.answer_ask(d))
            buttons.pack_start(button, True, True, 0)
        card.pack_start(buttons, False, False, 0)
        message = Gtk.Entry()
        message.set_placeholder_text("…or say what to do instead")
        message.connect("activate", lambda entry: entry.get_text().strip()
                        and self.answer_ask("deny", entry.get_text().strip()))
        card.pack_start(message, False, False, 0)
        more = self.add_line(card, "more", 1)
        waiting = int(asked.get("more") or 0)
        more.set_text(f"{waiting} more waiting" if waiting > 0 else "")
        card.show_all()  # every control, then the lines with nothing in them
        preview.set_visible(bool(asked.get("message")))
        detail.set_visible(bool(asked.get("detail")))
        more.set_visible(waiting > 0)
        self.stack.pack_start(card, False, False, 0)
        self.stack.reorder_child(card, 0)  # the one thing here that is waiting on him
        self.ask["card"], self.ask["widgets"] = card, (*buttons.get_children(), message)
        self.ask["id"], self.ask["lines"] = asked.get("id"), (what, preview, detail, more)
        self.notif_win.set_title(ASK_TITLE)
        self.restack()

    def on_notif_key(self, _widget, event):
        # Escape puts the stack away without answering: a question is still
        # waiting in the cockpit's queue, which is where it lives.
        if Gdk.keyval_name(event.keyval) == "Escape":
            self.hide_ask()
            self.clear_toasts()
            return True
        return False
