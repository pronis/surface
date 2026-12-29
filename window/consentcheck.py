"""Offline GTK geometry check: /usr/bin/python3 window/consentcheck.py."""

from types import SimpleNamespace

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from cards import TOAST_WIDTH, Cards  # noqa: E402
from gi.repository import Gtk  # noqa: E402


def check(scale):
    win = Gtk.OffscreenWindow()
    win.show()
    state = SimpleNamespace(ui={"level": 0}, minimised=False, card_metrics={"k": 0})
    cards = Cards(win, state, None, None, win.get_screen(), False)
    cards.css_scale = lambda: scale
    cards.summon = cards.restack = lambda: False
    message = "Outside your devices → " + "m" * 160 + "\n#1 tool · vault_read · 500 chars" * 40
    ask = {"id": "1", "what": "Send private data?", "message": message, "approve": "Send private data"}
    cards.show_ask(ask)
    cards.show_ask({**ask, "more": 1})
    card = cards.ask["card"]
    cards.stack.remove(card)
    win.add(card)
    win.resize(round(TOAST_WIDTH * scale), 1)
    while Gtk.events_pending():
        Gtk.main_iteration()
    width, height = win.get_size()
    print(f"scale {scale}: {width}x{height}")
    assert width <= round(TOAST_WIDTH * scale) and height <= round(340 * scale)
    approve, deny, _ = cards.ask["widgets"]
    assert (approve.get_label(), deny.get_label()) == ("Send private data", "Deny")
    preview = cards.ask["lines"][1]
    scroll = preview.get_ancestor(Gtk.ScrolledWindow)
    assert preview.get_text() == message and not preview.get_layout().is_ellipsized()
    assert scroll.get_vadjustment().get_upper() > scroll.get_allocated_height()
    text_width, text_height = preview.get_layout().get_pixel_size()
    assert text_width <= preview.get_allocated_width() <= scroll.get_allocated_width()
    assert text_height <= preview.get_allocated_height()
    assert approve.get_child().get_layout().get_pixel_size()[0] <= approve.get_allocated_width()
    win.destroy()
    cards.notif_win.destroy()


if __name__ == "__main__":
    for scale in (1, 1.5):
        check(scale)
