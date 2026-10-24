#!/usr/bin/env python3
"""HAI OS always-on avatar window: GTK3 + WebKit2, X11 or Hyprland.

One undecorated, always-on-top, skip-taskbar window holding two WebKit2 views
(the avatar page and, once first opened, the cockpit), anchored to the top-right
of a monitor's work area and transparent wherever the toolkit allows it (an RGBA
visual under a running compositor, plus a transparent WebKit background).

Two placement backends, picked from the session rather than from a flag:

* **X11** — `_NET_WM_STATE_ABOVE` and `gtk_window_move`, which KDE/X11 honours.
  The hints go on the window before it is mapped, so they hold even with no
  window manager running (that is what `window/check.sh` grades under Xvfb).
* **Hyprland** (so, Omarchy) — none of that exists on Wayland: a client cannot
  position itself or ask to stay on top. `hypr.py` asks the compositor for the
  equivalent instead, `float` + `pin` + a move dispatch. Every X11 call below
  is left in place and is simply inert there.

Another Wayland compositor (KDE's, the only session Plasma 6 installs) is given
the X11 backend through XWayland, where the window manager honours the same
calls as on a real X server (`gdk_backend`). As a native Wayland window it
opened wherever the compositor put it, under other windows, and grew off the
right edge. `gtk-layer-shell` is the native answer and is a package to install
(`extra/gtk-layer-shell` on Arch); neither route here needs one.

    python3 window/hai_window.py --url http://127.0.0.1:18704/avatar/index.html
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import signal
import socket
import subprocess
import sys
import threading
import traceback
import urllib.parse

# Run as a script, `window/` is already sys.path[0]; loaded any other way
# (tests import this file by path) it is not, and the sibling import fails.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import hypr  # noqa: E402  (the path above has to be set first)
import tray  # noqa: E402

TITLE = "HAI OS avatar"
# The longest focused-terminal label the title takes (`window_title`).
PROJECT_MAX = 80
# JavaScriptCore's thread-pause signal, moved off the SIGUSR1 the toggle owns (`main`).
JSC_GC_SIGNAL = signal.SIGUSR2
DEFAULT_URL = "http://127.0.0.1:18704/avatar/index.html"
# One file per principal since 2026-09-08. This window hands its token to a
# browser page, which puts it in a URL and then in localStorage — the most
# exposed place any of these secrets lives — so it presents the cockpit's own
# secret and never the gateway's, which alone may drive the cloud lane.
DEFAULT_TOKEN_DIR = "~/.config/hai/tokens"
COCKPIT = "cockpit"
# The pre-migration shared file, still read when no per-principal store exists:
# on that box every caller holds this one secret already, so nothing is widened.
DEFAULT_TOKEN_FILE = "~/.config/hai/token"
# Where the cockpit's own size — the one the owner last dragged the resize
# grip to — is remembered across restarts. State, not config: the owner never
# edits this file by hand, which is what puts it under `state` rather than
# beside the token and the layout document under `config`.
# The env override exists for the checks: they open a real cockpit under Xvfb,
# which saves a size, and a check must never write into the owner's own state.
WINDOW_STATE_FILE = os.environ.get("HAI_WINDOW_STATE") or "~/.local/state/hai/window.json"
# The per-box window options the cockpit header's small-orb button sets, off until the
# owner turns one on: "mini" draws the closed orb as small as the face in the
# cockpit's header. They live in `window.json` under "options", beside the saved
# size; a key no longer named here (the retired "still") is ignored on load.
OPTION_NAMES = ("mini",)
# The cockpit header's face (`.dock-face canvas` in cockpit/style.css), in CSS
# pixels: the mini orb's width, so the two read as one thing.
MINI_CSS = 51
# A minimised window comes back by itself after this long, so no state of the
# window is ever a trap: a KDE box has no key bound to summon it until the owner
# installs one. 0 turns the return off and leaves the key and the signal.
MINIMISE_MINUTES = 30
# Long enough for the page to paint its first frames before the pixbuf grab.
SCREENSHOT_SETTLE_MS = 1200
# Hyprland only: how long to keep asking the compositor to place a window it
# has not mapped yet. 25 x 120ms is three seconds — far past the ~200ms a map
# actually takes, and short enough that a window it will never map says so.
PLACEMENT_RETRY_MS = 120
PLACEMENT_TRIES = 25
# `configure-event` fires on every pixel of an interactive resize; collecting
# a whole drag into one write is the same idea as `cockpit/edit.js`'s own
# `persistSoon()` debounce, for the same reason — the disk write is not free
# and the pointer is still moving.
STATE_SAVE_DEBOUNCE_MS = 400
# How long the view may stay hidden across a page swap before it is shown
# again whatever happened to the load — see `blank_for_swap`.
SWAP_BLANK_MS = 1500
# How long the window stays blank while it changes size under a view that is
# already loaded (the orb and the cockpit both stay loaded once they have been
# shown): long enough for the compositor to have taken the new size, so the
# view is never drawn at the old one.
REVEAL_MS = 150
# The floor a resize drag may not take the cockpit below — see `resize_to`.
MIN_DASHBOARD = (480, 320)
# Notifications, and any question waiting on the owner, are drawn beside the
# orb in one window holding a stack of cards — see `show_toast` and `show_ask`.
# Width, gap from the window, and the title the checks find it by.
TOAST_TITLE = "HAI OS toast"
TOAST_WIDTH = 340
TOAST_GAP = 12
TOAST_MS = 12000  # avatar/index.html's own TOAST_MS
# How many cards the stack may hold before the oldest toast is dropped: enough
# that a burst piles up, few enough that it never covers the screen.
TOAST_STACK_MAX = 5
# The stack's title while a question is waiting in it. Nothing reads a title on
# an undecorated window but the checks, which have no other way to tell a pile
# of notifications from one that is waiting on an answer.
ASK_TITLE = "HAI OS asks"
# The cards mirror `#toast` in avatar/index.html, which a page outside this
# window still draws over itself.
TOAST_CSS = b"""
.hai-toast { background-color: rgba(15,20,26,0.94); border: 1px solid rgba(255,255,255,0.14);
  border-radius: 10px; padding: 8px 12px; color: #e8ebee; font-size: 14px; }
.hai-toast label { color: #e8ebee; }
.hai-toast .app { font-weight: 700; font-size: 11px; color: #8fd8cc; }
.hai-toast .summary { font-weight: 600; }
.hai-toast .body { opacity: 0.82; }
.hai-toast.light { background-color: rgba(255,255,255,0.96); border-color: rgba(22,50,74,0.18);
  color: #16324a; }
/* The popup never takes focus, and a theme's `label:backdrop` colours every
   label itself, beating the colour the card hands down: the labels need their own. */
.hai-toast.light label { color: #16324a; }
.hai-toast.light .app { color: #0f766e; }
.hai-ask .what { font-weight: 600; color: #f59e0b; }
.hai-ask .more { opacity: 0.7; font-size: 12px; }
.hai-ask button { background-image: none; background-color: rgba(255,255,255,0.07);
  border: 1px solid rgba(255,255,255,0.14); color: #e8ebee; padding: 2px 0; }
.hai-ask button.approve { color: #4ade80; border-color: rgba(74,222,128,0.45); }
.hai-ask button.deny { color: #f87171; border-color: rgba(248,113,113,0.45); }
.hai-ask entry { background-image: none; background-color: #0d1117; color: #e8ebee;
  border: 1px solid rgba(255,255,255,0.14); }
"""
AVATAR_MARKERS = ("/avatar/index.html", "/avatar/rive/index.html")


def checkout_head():
    """This checkout's HEAD commit, or "" when git cannot say.

    The pages are loaded once and kept, and git_sync restarts this window only
    when a Python file here changes: a pull that touched `cockpit/` or `avatar/`
    is noticed by the HEAD moving, and the next open loads the page again.
    shortcut: HEAD only, so uncommitted edits to a page show after a restart.
    """
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=pathlib.Path(__file__).parent,
                             capture_output=True, text=True, timeout=2, check=True)
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip()


def guarded(fn, keep):
    """`fn` as a GLib source callback that answers `keep` whatever `fn` does: a callback
    that raises is removed from the loop silently, which left the window deaf to SIGUSR1."""
    def run():
        try:
            fn()
        except Exception:  # noqa: BLE001 - the boundary of a main-loop source
            traceback.print_exc()
        return keep
    return run


def coalesced(schedule, run):
    """A `request()` that has `schedule` queue `run` once however often it is called until
    `run` starts: a burst of compositor events must not queue a main-loop call each."""
    pending = {"on": False}

    def once():
        pending["on"] = False  # before the work, so an event during it asks again
        return run()

    def request():
        if not pending["on"]:
            pending["on"] = True
            schedule(once)

    return request


def head_moved(now, loaded):
    """Whether a page loaded at `loaded` is stale at HEAD `now`. A `now` of "" is git failing
    (a timeout under load), not a pull: reloading then would drop the cockpit's terminals."""
    return bool(now) and now != loaded


def derive_cockpit_url(avatar_url):
    """The cockpit URL on the same server as `avatar_url`, if any.

    The cockpit is the server's *root*, not a `/cockpit/` path under it:
    `hai-cockpit.service` serves `hai-surface/cockpit/` as the document root,
    and `cockpit/avatar` is a symlink pointing back out at `../avatar`. So the
    avatar hanging at `/avatar/index.html` puts the cockpit at `/index.html`,
    one level up — deriving `/cockpit/index.html` asked for a path that only
    exists if someone serves the whole repo, and 404ed against the unit that
    actually ships. `--cockpit-url` covers any other layout.
    """
    for marker in AVATAR_MARKERS:
        idx = avatar_url.find(marker)
        if idx != -1:
            return avatar_url[:idx] + "/index.html"
    return None


def token_script(token, origins):
    """Page script handing the cockpit token over as `window.haiToken`, or None.

    Only a page whose `location.origin` is one of `origins` (`own_origin` form) gets
    it: WebKit's URL patterns ignore the port, so the pattern is only a prefilter.

    The gateway takes the token as the socket's first frame, and a browser
    cannot set a header on a WebSocket, so the page needs the token itself.
    It used to ride in the URL as `?token=`, and WebKit names the URL a page
    was loaded with as the source of every console message the window writes
    to the journal, so the token showed up in the journal. A missing token
    hands nothing: an empty one would sign the socket in as nobody.
    """
    if not token:
        return None
    return (f"if ({json.dumps(sorted(origins))}.includes(location.origin)) "
            f"window.haiToken = {json.dumps(token)};")


DEFAULT_PORTS = {"http": 80, "https": 443}


def own_origin(uri):
    """`scheme://host[:port]` of `uri`, as a page's `location.origin` spells it (a default
    port left out), or None when `uri` names no host."""
    try:
        parts = urllib.parse.urlsplit(uri or "")
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if not parts.scheme or not host:
        return None
    host = f"[{host}]" if ":" in host else host
    port = f":{port}" if port and port != DEFAULT_PORTS.get(parts.scheme) else ""
    return f"{parts.scheme}://{host}{port}"


def navigation_verdict(uri, origins):
    """What the orb's and the cockpit's views do with a navigation to `uri`: "allow" for
    this window's own origins (and `about:`/`blob:`, which a srcdoc or error page uses),
    "external" for a link the default browser may open, else "block".

    A page navigated away to would keep the `hai` message handler and the microphone.
    """
    if (urllib.parse.urlsplit(uri or "").scheme.lower() in ("about", "blob")
            or own_origin(uri) in origins):
        return "allow"
    return "external" if external_url(uri) else "block"


def own_pages(*urls):
    """WebKit URL patterns for the hosts this window's own pages come from.

    The port is dropped because WebKit's pattern syntax has none: this only narrows
    where the token script runs, the script itself checks the exact origin.
    """
    hosts = {urllib.parse.urlsplit(u)[:2] for u in urls if u}
    return sorted(f"{scheme}://{host.rsplit(':', 1)[0]}/*" for scheme, host in hosts)


def external_url(uri):
    """`uri` when a link asking for a new window may go to the default browser, else None.

    WebKitGTK drops a `target="_blank"` link unless the embedder handles it, so every
    such link in the cockpit (a network's terms, a reader source) did nothing. Only
    http(s) and `obsidian:` (a vault note, opened in Obsidian) leave the window: a
    `file:` or `javascript:` link from a page never does.
    """
    scheme = urllib.parse.urlsplit(uri or "").scheme.lower()
    return uri if scheme in ("http", "https", "obsidian") else None


def window_title(project):
    """TITLE, led by the page's "<dir> : <launcher>" when it names one.

    The page's words become a window title the compositor and every watcher see,
    so only printable text goes in, capped; the suffix stays TITLE so the checks'
    and hypr.py's lookups still find the window.
    """
    project = "".join(c for c in str(project) if c.isprintable()).strip()[:PROJECT_MAX]
    return f"{project} — {TITLE}" if project else TITLE


def loopback_base(base):
    """`base` as a loopback http origin, or None. Cinny's views carry (HAI's) or sit beside
    (the other account's) a window-side message handler, so only this box's own server
    is loaded into one."""
    if not isinstance(base, str):
        return None
    parts = urllib.parse.urlsplit(base)
    if parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost"):
        return None
    return f"http://{parts.hostname}:{parts.port}" if parts.port else f"http://{parts.hostname}"


def cinny_bases(cockpit_url):
    """(HAI base, other account's base) as `cockpit/chat.js` reads them off the cockpit
    URL: `?cinny=` (default 127.0.0.1:18708) and `?cinny_other=` (default: the same host
    one port up). Either is None when it is not a loopback origin."""
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(cockpit_url or "").query)
    hai = loopback_base(query.get("cinny", ["http://127.0.0.1:18708"])[0])
    beside = f"http://{urllib.parse.urlsplit(hai).hostname}:18709" if hai else None
    return hai, loopback_base(query.get("cinny_other", [beside])[0])


def has_other_account(path):
    """Setup's "Do you already have a Matrix account?" (`messages_choice.py`): yes or no."""
    try:
        return pathlib.Path(path).expanduser().read_text(encoding="utf-8").strip() == "yes"
    except OSError:
        return False


def default_token_file(token_dir=DEFAULT_TOKEN_DIR, legacy=DEFAULT_TOKEN_FILE):
    """The cockpit's own token file, or the pre-migration shared one.

    Falling back rather than failing is deliberate: a box that has not re-run
    `install.sh` has only the shared file, and on it every caller presents that
    secret anyway. Once the store exists the window stops handing a browser
    page the gateway's secret, without anyone having to migrate it by hand.
    """
    own = pathlib.Path(token_dir).expanduser() / COCKPIT
    return str(own) if own.is_file() else legacy


def read_token(path):
    """This window's token, or "" — a missing one must not stop the window."""
    try:
        return pathlib.Path(path).expanduser().read_text(encoding="utf-8").strip()
    except OSError as exc:
        print(f"hai-window: no shared token at {path} ({exc}); the cockpit will not connect",
              file=sys.stderr)
        return ""


def anchored(workarea, size, inset):
    """Position of a `size` window `inset` = (right, top) in from the top-right.

    `workarea` is (x, y, w, h), `size` is (w, h). The inset is the whole state
    of the placement: growing from the orb to the cockpit keeps the same corner
    rather than re-deriving a position from whatever size the toolkit happens
    to report, which is what walked the window across the screen on every
    resize. A drag changes the inset; nothing else does.

    Clamped at both ends so the window lands on the monitor whatever the inset
    says — dragged past an edge, or larger than the area it is anchored in.
    """
    ax, ay, aw, ah = workarea
    w, h = size
    right, top = inset
    return (
        ax + min(max(aw - w - right, 0), max(aw - w, 0)),
        ay + max(min(top, ah - h), 0),
    )


def top_right(workarea, size, margin):
    """`anchored` at an equal margin in from the top and the right."""
    return anchored(workarea, size, (margin, margin))


def beside(workarea, window, width, gap):
    """x for a `width`-wide toast next to `window` = (x, y, w, h).

    On whichever side of the window has more room in `workarea` (x, y, w, h):
    the orb in its top-right corner gets it on the left, one dragged against
    the left edge gets it on the right. Clamped to the area when neither fits.
    """
    ax, _ay, aw, _ah = workarea
    x, _y, w, _h = window
    left_room, right_room = x - ax, ax + aw - (x + w)
    want = x - gap - width if left_room >= right_room else x + w + gap
    return max(ax, min(want, ax + aw - width))


def parse_size(text):
    """`WxH`, or `auto` — resolved from the monitor once there is one."""
    if text is None or str(text).strip().lower() == "auto":
        return None
    w, _, h = str(text).lower().partition("x")
    return int(w), int(h)


def read_window_size(path=WINDOW_STATE_FILE):
    """The window size last saved by a resize, as (width, height), or None.

    Read at startup as the default for `--dashboard-size`. A missing file is
    the ordinary case — nobody has dragged the grip yet — and a corrupt one
    must not stop the window opening either: both come back as None rather
    than raising, the same way `read_token` treats a missing token.
    """
    try:
        data = json.loads(pathlib.Path(path).expanduser().read_text(encoding="utf-8"))
        if "width" not in data and "height" not in data:
            return None  # no size saved yet; a file holding only the options is ordinary
        width, height = int(data["width"]), int(data["height"])
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f"hai-window: {path} is not a saved window size ({exc}); using the default",
              file=sys.stderr)
        return None
    if width <= 0 or height <= 0:
        print(f"hai-window: {path} holds a non-positive size {width}x{height}; using the default",
              file=sys.stderr)
        return None
    return width, height


def _read_state(path):
    """The whole saved state as a dict; an absent or unreadable file is {}."""
    try:
        data = json.loads(pathlib.Path(path).expanduser().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        print(f"hai-window: {path} is unreadable ({exc}); starting it again", file=sys.stderr)
        return {}
    return data if isinstance(data, dict) else {}


def _write_state(data, path):
    """Replace `path` whole through a temp file and a rename.

    `configure-event` fires repeatedly while the pointer is still moving, and a
    reader must never catch this file half-written (`layout.py`'s own `write`).
    """
    target = pathlib.Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(target)


def write_window_size(size, path=WINDOW_STATE_FILE):
    """Persist `size` = (width, height), keeping every other saved key."""
    width, height = size
    _write_state({**_read_state(path), "width": int(width), "height": int(height)}, path)


def read_window_options(path=WINDOW_STATE_FILE):
    """The owner's window options, off for any that is missing or not exactly true."""
    saved = _read_state(path).get("options")
    saved = saved if isinstance(saved, dict) else {}
    return {name: saved.get(name) is True for name in OPTION_NAMES}


def write_window_options(options, path=WINDOW_STATE_FILE):
    """Persist `options`, keeping the saved size."""
    _write_state({**_read_state(path),
                  "options": {name: options.get(name) is True for name in OPTION_NAMES}}, path)


def mini_size(scale):
    """The mini orb's window: the face's width at `scale` window pixels per CSS
    pixel, and the canvas's own 320x256 ratio tall. No dock, so nothing else."""
    width = max(1, round(MINI_CSS * scale))
    return width, max(1, round(width * 256 / 320))


def default_dashboard_size(env, path=WINDOW_STATE_FILE):
    """`--dashboard-size`'s own default: the env override, then the size the
    owner last dragged the grip to, then the shipped constant.

    A CLI `--dashboard-size` still wins over all three — argparse only reaches
    this default when the flag was not passed on the command line.
    """
    explicit = env("HAI_WINDOW_DASHBOARD_SIZE")
    if explicit:
        return explicit
    saved = read_window_size(path)
    return f"{saved[0]}x{saved[1]}" if saved else "1280x800"


#: The idle orb is the same share of every screen: its width is the monitor's
#: width over this divisor, in the logical pixels the window itself is laid out
#: in, so a 1536-wide desktop (1920 at 1.25) gets 120 and a 1920 one 150.
#: Clamped at both ends — smaller than 100 is a dot, bigger than 300 furniture.
IDLE_DIVISOR = 12.8
IDLE_MIN = 100
IDLE_MAX = 300
#: Height added below the orb for the dock: the line saying what is running,
#: the last thing said, and the compose row with its microphone. A fixed number
#: rather than a ratio, because type does not get bigger with the panel — this
#: is a line of status, a couple of lines of reply and the input row.
DOCK_STRIP = 100
#: The tallest the dock may make the closed window grow itself, for a card that
#: does not fit the strip — an approval waiting on the owner. A ceiling rather
#: than whatever the page asks for: the closed window sits over his desktop all
#: day, and a page with a layout bug must not be able to cover it.
DOCK_MAX = 340


def dock_height(closed_height, wanted):
    """Height the closed window takes for a dock asking for `wanted` pixels.

    The strip is the floor — a page reporting less never shrinks the window
    below the layout it was designed for — and `DOCK_MAX` the ceiling.
    """
    return (closed_height - DOCK_STRIP) + int(
        max(DOCK_STRIP, min(round(wanted), DOCK_MAX))
    )


def fullscreen_zoom(window, screen):
    """Page zoom that fills `screen` with the dashboard laid out at `window`.

    The smaller of the two ratios, so the page's CSS viewport keeps the
    window's size on that axis and gains only the leftover on the other: the
    dashboard grows rather than reflowing into more columns.
    """
    (ww, wh), (sw, sh) = window, screen
    if ww <= 0 or wh <= 0:
        return 1.0
    return max(1.0, min(sw / ww, sh / wh))


#: The face is not square: avatar/index.html gives the canvas a 320x256 raster,
#: which is the ring plus its glow and no more, and then pulls the dock up over
#: the 22.5 rows of glow below the ring. The window has to know the ratio that
#: leaves, or the height goes to the dock as empty space between the orb and the
#: first line under it.
FACE_RATIO = (256 - 22.5) / 320
#: The ring's centre, as a share of the window's width down from its top: the
#: canvas is as wide as the window and 256/320 of that tall, and body.js draws
#: the ring in its middle. A notification is levelled on this line.
ORB_CENTRE = 128 / 320
def idle_size(width):
    """Closed size on a monitor `width` logical pixels wide: the orb + its dock.

    Logical, the unit the window is sized in, so the orb keeps its proportion of
    the screen at any scale. Real pixels are not: GTK rounds a fractional scale
    up to a whole one (1.25 reads as 2), and a size computed in them comes out
    too big once the compositor scales the window again.

    The width is the orb (avatar/index.html's `#face` fills it); the height is
    the face at its own ratio plus the dock under it, because the closed window
    is not a bare orb — it shows a notification and takes a sentence.
    """
    orb = max(IDLE_MIN, min(IDLE_MAX, int(round(max(width, 0) / IDLE_DIVISOR))))
    return orb, int(round(orb * FACE_RATIO)) + DOCK_STRIP


def parse_args(argv=None):
    env = os.environ.get
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--url", default=env("HAI_WINDOW_URL", DEFAULT_URL))
    # 256, not the avatar body's own 320: the orb and its label only fill the
    # middle ~64% of the raster, so a 320 window puts 60px of nothing down each
    # side. The canvas scales to whatever this is (avatar/index.html).
    p.add_argument("--size", type=parse_size, default=env("HAI_WINDOW_SIZE", "auto"))
    p.add_argument("--margin", type=int, default=int(env("HAI_WINDOW_MARGIN", "24")))
    p.add_argument(
        "--monitor",
        type=int,
        default=int(env("HAI_WINDOW_MONITOR", "-1")),
        help="monitor index to anchor to; -1 is the primary one",
    )
    p.add_argument("--screenshot", metavar="PNG", help="write the window's pixels here once loaded")
    p.add_argument("--mute", action="store_true", help="play no sound (the checks)")
    p.add_argument(
        "--exit-after", type=float, default=0.0, help="quit after N seconds; 0 runs until closed"
    )
    p.add_argument(
        "--cockpit-url",
        default=env("HAI_WINDOW_COCKPIT_URL"),
        help="opened on click; derived from --url (avatar -> cockpit) when unset",
    )
    p.add_argument(
        "--token-file",
        default=env("HAI_TOKEN_FILE") or default_token_file(),
        help="the cockpit's own token, handed to its pages as window.haiToken",
    )
    p.add_argument(
        "--other-file",
        default="~/.config/hai/matrix_other",
        help="setup's answer on a second Matrix account; yes loads its Messages view at start",
    )
    p.add_argument(
        "--dashboard-size",
        type=parse_size,
        default=default_dashboard_size(env),
        help="window size grown to on click, before loading the cockpit",
    )
    p.add_argument(
        "--voice-key",
        default=env("HAI_VOICE_KEY", "F10"),
        help="bound in Hyprland to toggle the microphone from anywhere; empty binds nothing",
    )
    p.add_argument(
        "--summon-key",
        default=env("HAI_SUMMON_KEY", "SUPER + F10"),
        help="bound in Hyprland to hide the window or bring it back; empty binds nothing",
    )
    p.add_argument(
        "--minimise-minutes",
        type=float,
        default=float(env("HAI_WINDOW_MINIMISE_MINUTES", str(MINIMISE_MINUTES))),
        help="a minimised window returns after this long; 0 never",
    )
    return p.parse_args(argv)  # argparse runs `type` over a string default too


def gdk_backend(env):
    """The GDK backend to ask for, or None to leave GTK's own choice alone.

    A Wayland session that is not Hyprland goes through XWayland: a native
    Wayland client cannot position itself or stay on top, and only Hyprland has
    `hypr.py` to ask the compositor instead. `wayland` stays as the fallback for
    a session with no XWayland; an explicit `GDK_BACKEND` always wins.

    A Wayland session with no `DISPLAY` yet (the unit started before Plasma
    exported it) asks for x11 alone: GTK would otherwise find `wayland-0` by
    itself and open the native window, while a failed start is retried by
    systemd with the full environment.
    """
    wayland = env.get("WAYLAND_DISPLAY") or env.get("XDG_SESSION_TYPE") == "wayland"
    if env.get("GDK_BACKEND") or not wayland or hypr.active(env):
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
            print(f"hai-window: watchdog ping failed: {exc}", file=sys.stderr)
        return True

    ping()
    return glib.timeout_add(max(1, int(usec) // 2000), ping)


def main(argv=None):
    args = parse_args(argv)

    backend = gdk_backend(os.environ)
    if backend:  # before gi opens the display
        os.environ["GDK_BACKEND"] = backend
        # Under XWayland the DMA-BUF renderer kept Xwayland at 80-100% of a core
        # while typing in Messages and the keys queued behind it; shared memory
        # measured 5-30%. Inherited by the web processes; an explicit value wins.
        os.environ.setdefault("WEBKIT_DISABLE_DMABUF_RENDERER", "1")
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

    # Before Gtk is imported: its init freezes the X11 res_class from the
    # prgname, and the class is what a KDE window rule matches.
    GLib.set_prgname("hai-window")

    gi.require_version("Gdk", "3.0")
    gi.require_version("GdkPixbuf", "2.0")
    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk, WebKit2  # noqa: F401

    if Gdk.Display.get_default() is None:
        print(
            "hai-window: no display — set DISPLAY (X11) or WAYLAND_DISPLAY and retry",
            file=sys.stderr,
        )
        return 2

    if args.size is None:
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
    # be silently clamped straight back. Nothing else here gives the WM a way
    # to resize the window (it is undecorated, so there are no border handles
    # to grab), so this widens nothing outside the grip's own gesture.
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

    # The closed window's size is `args.size` from here on; `normal_size` is what the owner's
    # `--size` (or the monitor) asked for, which the mini orb replaces while it is on.
    options = read_window_options()
    normal_size = args.size
    if options["mini"]:
        args.size = mini_size(css_scale())
        win.set_size_request(*args.size)
        win.set_default_size(*args.size)

    # Hidden by the owner until summoned: see `minimise` and `summon`. Early, because
    # the compositor-event thread reads it from the first event on.
    minimised = {"on": False, "timer": None}
    # While minimised the tray icon is the one thing on screen: a click calls `summon`.
    tray_icon = tray.Tray(lambda: summon())
    # Do not disturb, as the orb page reports it (the gateway keeps the switch): the
    # orb is drawn small while it is on, whatever the owner's "small orb" option says,
    # and goes back when it ends. Never written to window.json.
    quiet = {"on": False}

    def small():
        return options["mini"] or quiet["on"]

    def orb_edge():
        """Where the orb ends in the closed window: all of the mini orb (it has no dock
        under it), the strip's top otherwise. Everything above it opens and drags."""
        return args.size[1] if small() else args.size[1] - DOCK_STRIP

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

    def on_own_page(view):
        """Whether the view now shows one of this window's own pages."""
        return own_origin(view.get_uri()) in page_origins

    def on_permission(view, request):
        """Grant capture to our own page, refuse everything else explicitly."""
        if isinstance(request, WebKit2.UserMediaPermissionRequest) and on_own_page(view):
            request.allow()
        else:
            request.deny()
        return True

    # One context for both views, so storage, cookies and the cockpit token in
    # localStorage are shared exactly as they were when one view held both pages.
    context = WebKit2.WebContext.get_default()
    # No HTTP cache. `python3 -m http.server` (what hai-cockpit.service runs)
    # sends Last-Modified and no Cache-Control, so WebKit caches heuristically
    # and keeps serving the avatar page it read the first time — an edit to
    # avatar/index.html then does nothing here until that expires, however
    # many times the window is restarted.
    context.set_cache_model(WebKit2.CacheModel.DOCUMENT_VIEWER)
    # Cinny notifies only where `Notification.permission` already reads "granted" (it
    # never asks), so the other account's origin is granted as each web process starts.
    # Not the HAI account's: its notices come from matrix_notify through the gateway.
    hai_base, other_base = cinny_bases(args.cockpit_url or derive_cockpit_url(args.url))
    context.connect("initialize-notification-permissions", lambda ctx: (
        ctx.initialize_notification_permissions(
            [WebKit2.SecurityOrigin.new_for_uri(other_base)] if other_base else [], [])))

    def launch_external(uri):
        if not uri:
            return
        try:
            Gio.AppInfo.launch_default_for_uri(uri, None)
        except GLib.Error as exc:
            print(f"hai-window: could not open {uri}: {exc.message}", flush=True)

    def on_policy(_view, decision, kind):
        """A link asking for a new window opens in the default browser, never in here."""
        if kind != WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION:
            return False
        launch_external(external_url(decision.get_navigation_action().get_request().get_uri()))
        decision.ignore()
        return True

    def on_view_policy(view, decision, kind):
        """`on_policy` for the orb and the cockpit, which stay on this window's own origins."""
        if kind == WebKit2.PolicyDecisionType.NAVIGATION_ACTION:
            uri = decision.get_navigation_action().get_request().get_uri()
            verdict = navigation_verdict(uri, page_origins)
            if verdict == "allow":
                return False
            if verdict == "external":
                launch_external(uri)
            decision.ignore()
            return True
        return on_policy(view, decision, kind)

    # The script runs only in the top frame and only where `location.origin` is one of
    # this window's own, so neither a frame inside the cockpit nor a page on another
    # port of the same host (the pattern below ignores ports) can read the token.
    hand_token = token_script(read_token(args.token_file), sorted(page_origins))
    token_pages = own_pages(args.url, args.cockpit_url or derive_cockpit_url(args.url))

    def make_view():
        manager = WebKit2.UserContentManager()
        if hand_token:
            manager.add_script(WebKit2.UserScript.new(
                hand_token, WebKit2.UserContentInjectedFrames.TOP_FRAME,
                WebKit2.UserScriptInjectionTime.START, token_pages, None))
        view = WebKit2.WebView(web_context=context, user_content_manager=manager)
        view.set_is_muted(args.mute)
        # The page records the microphone itself and sends the samples over the
        # socket it already holds (hai_surface/voice.py) — the same path the cockpit
        # uses in a browser. WebKitGTK keeps capture off unless asked, and there is
        # no chrome here to answer a permission prompt with, so this window answers
        # for the two pages it ever loads: its own.
        view.get_settings().set_property("enable-media-stream", True)
        # This window has no inspector, so the page's console (a failed play(),
        # a script error) goes to stdout and from there to the unit's journal.
        view.get_settings().set_property("enable-write-console-messages-to-stdout", True)
        view.connect("permission-request", on_permission)
        view.connect("decide-policy", on_view_policy)
        view.set_background_color(Gdk.RGBA(0, 0, 0, 0))
        return view

    # Two views, one shown at a time: the orb's page and the cockpit's. Closing
    # to the orb hides the cockpit's view instead of loading the orb into it, so
    # the cockpit document (its terminals, its sockets, the Messages iframe)
    # survives the close. A hidden view is unmapped, which WebKit reports to the
    # page as `visibilityState: "hidden"`: that is how the cockpit knows nobody
    # is looking (notifications dim only when seen).
    orb_view = make_view()
    cockpit_view = make_view()
    holder = Gtk.Stack()
    holder.add(orb_view)
    holder.add(cockpit_view)
    # An overlay so Messages can be a second view over the cockpit (see `on_cinny`).
    overlay = Gtk.Overlay()
    overlay.add(holder)
    win.add(overlay)

    on_hyprland = hypr.active()

    def set_rules():
        """Before the window is shown: the rule has to be in place by the time
        the compositor first composites it, or the avatar flashes as a grey
        slab. `set_prgname` above is what makes the class match."""
        try:
            hypr.no_blur("hai-window")
        except hypr.HyprError as exc:
            print(f"hai-window: could not turn off the backdrop blur: {exc}", file=sys.stderr)
        try:
            hypr.no_initial_focus("hai-window")
        except hypr.HyprError as exc:
            print(f"hai-window: could not map without focus: {exc}", file=sys.stderr)
        # The avatar too: mapped tiled, WebKit paints a tile-sized frame, and
        # when the dispatch shrinks it before the page repaints, Hyprland keeps
        # squeezing that frame into 120x188 (seen at boot and after the
        # screensaver, whose fullscreen hides and re-maps the avatar).
        try:
            hypr.popup_rule(TOAST_TITLE, ASK_TITLE, TITLE)
        except hypr.HyprError as exc:
            print(f"hai-window: could not float the avatar and its stack: {exc}", file=sys.stderr)

    if on_hyprland:
        set_rules()

    def bind_voice():
        """The page's own keydown only hears the key while this window has
        focus; the compositor's binding is what makes it work from anywhere."""
        if not args.voice_key:
            return
        toggle = str(pathlib.Path(__file__).resolve().parent / "hai-voice-toggle")
        try:
            hypr.bind(args.voice_key, toggle, "Toggle HAI voice")
        except hypr.HyprError as exc:
            print(f"hai-window: could not bind {args.voice_key}: {exc}", file=sys.stderr)

    def bind_summon():
        """The compositor's key that hides the window and brings it back: the one
        way to the window that needs nothing on screen, as the window is hidden."""
        if not args.summon_key:
            return
        toggle = str(pathlib.Path(__file__).resolve().parent / "hai-window-toggle")
        try:
            hypr.bind(args.summon_key, toggle, "Hide or show HAI OS")
        except hypr.HyprError as exc:
            print(f"hai-window: could not bind {args.summon_key}: {exc}", file=sys.stderr)

    if on_hyprland:
        bind_voice()
        bind_summon()

    # Everything about where this window sits, in one place. `inset` is the
    # distance from the work area's top-right corner and is the only thing a
    # placement reads: `size` is passed in by whoever is resizing, because GTK
    # keeps reporting the *previous* size until a resize has been through the
    # compositor — deriving a position from `win.get_size()` here is what put
    # the dock 166px off the right edge and the cockpit's Escape at mid-screen.
    ui = {
        "level": 0,
        # Where the orb ends, in CSS pixels: everything above it is the handle
        # that drags and opens, everything below is the dock's own form. The
        # page reports the real number once it has laid out; until then this is
        # the size the window was built at, so the first click is never dead.
        "orb": orb_edge(),
        # The buttons the page draws over the orb, each (x, y, w, h): their
        # clicks are the page's. Reported by the page, like `orb`, never guessed here.
        "hole": [],
        "size": args.size,
        "inset": (args.margin, args.margin),
        "dragged": False,
        # F11 on the cockpit: the screen filled, the page zoomed to match.
        "full": False,
    }

    # Whether a surface inside the page owns the keyboard right now. Only the
    # page knows where focus is, and the window's one keyboard gesture — see
    # `on_key` — has to stand aside while a terminal has it. Held here rather
    # than asked for per keystroke: focus moves long before the key arrives, so
    # a flag set on focus is settled by the time the key lands, where asking
    # the page mid-keystroke would race it. `cockpit/terminal.js` is what posts
    # it, and `resize_to` drops it with the document that made it.
    keyboard = {"claimed": False}
    # "view" is the one Messages is showing; "views" has one per Cinny origin (the HAI
    # account's, and the owner's other Matrix account's, made when the cockpit says
    # there is one), and "hai" is the only one that may ever be signed in by the cockpit.
    cinny = {"view": None, "views": {}, "hai": None, "ready": False, "hash": None,
             "stale": False, "rect": None, "retry": {}}
    # A Messages view whose page could not load is retried after this many seconds,
    # doubling up to the cap: the window can start before hai-cinny does (a boot, an
    # install), and a box with Messages off has no Cinny at all, so it stays quiet.
    CINNY_RETRY_S, CINNY_RETRY_MAX_S = 5, 300

    def shown():
        """The view on screen: the cockpit's at level 1, the orb's otherwise."""
        return cockpit_view if ui["level"] == 1 else orb_view

    def name_project(project):
        """Put the focused terminal's "<dir> : <launcher>" in front of the title.

        ActivityWatch records the focused window's title, and this window is where
        the terminals live, so the title is what lets per-project time be counted
        (batman-time reads "<dir> : <cmd> — <app>"). Empty puts the plain title back.
        """
        title = window_title(project)
        if win.get_title() != title:
            win.set_title(title)

    # "ready" once the cockpit's first load has finished: from then on it is
    # shown and hidden, never loaded again. Anything else loads it on the next open.
    cockpit = {"state": None}
    # The HEAD each page was loaded at; a different one now means the page is stale.
    loaded_at = {"cockpit": "", "orb": ""}

    def workarea_x11():
        display = Gdk.Display.get_default()
        monitor = display.get_monitor(args.monitor) if args.monitor >= 0 else None
        monitor = monitor or display.get_primary_monitor() or display.get_monitor(0)
        area = monitor.get_workarea()
        return area.x, area.y, area.width, area.height

    def adopt_drag():
        """Make wherever the owner dropped the window the new anchor.

        Read before anything resizes, so both numbers are settled: after a drag
        the window has been standing still since the button came up. X11 only —
        a Wayland client is not told where it is, so on Hyprland a dragged
        window returns to the anchor at the next resize.
        """
        if not ui["dragged"] or on_hyprland:
            ui["dragged"] = False
            return
        ui["dragged"] = False
        ax, ay, aw, _ah = workarea_x11()
        x, y = win.get_position()
        w, _h = win.get_size()
        ui["inset"] = (ax + aw - (x + w), y - ay)

    def anchor_x11(size):
        area = workarea_x11()
        where = anchored(area, size, ui["inset"])
        # One request carrying both the position and the size, not `win.move()`
        # after `win.resize()`. A window manager clamps a move so the window
        # stays on screen, and it clamps against the size it currently knows:
        # asking a 1280-wide cockpit to move to the orb's own x put its left
        # edge at screen width minus 1280 — and the shrink that followed left
        # the orb sitting at that clamped position instead of the top right
        # corner. Measured under KWin originally; the check now runs openbox,
        # which clamps the same way.
        gdk_win = win.get_window()
        if gdk_win is None:
            win.move(*where)
            return False
        # The minimum-size hint is clamped against too, and GTK only writes a
        # new one on its own idle: asking for the orb's position while the
        # cockpit's 480px floor was still the published minimum put the window
        # at screen width minus 480. This publishes the floor for the size
        # being asked for first, in the same call stack.
        hints = Gdk.Geometry()
        hints.min_width, hints.min_height = MIN_DASHBOARD if ui["level"] == 1 else size
        gdk_win.set_geometry_hints(hints, Gdk.WindowHints.MIN_SIZE)
        gdk_win.move_resize(where[0], where[1], size[0], size[1])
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
                x, y = anchored(hypr.workarea(args.monitor), size, ui["inset"])
                if hypr.place(os.getpid(), x, y, size, title=TITLE):
                    return False
            except hypr.HyprError as exc:
                print(f"hai-window: hyprland placement failed: {exc}", file=sys.stderr)
                return isinstance(exc, hypr.HyprTimeout) and tries[0] > 0  # busy, not refused
            if tries[0] <= 0:
                print("hai-window: hyprland never mapped the window", file=sys.stderr)
                return False
            return True

        GLib.timeout_add(PLACEMENT_RETRY_MS, attempt)

    def anchor(*_):
        # `ui["size"]`, never `win.get_size()`: the size this window means to
        # be is state it keeps, and the toolkit's answer lags a resize.
        if on_hyprland:
            anchor_hyprland(ui["size"])
        else:
            anchor_x11(ui["size"])
        return False

    if not on_hyprland:
        anchor()  # a position asked for before the map, so there is no jump
    win.connect("map-event", anchor)  # a WM that ignored the initial position

    # Hyprland draws a pinned window over a fullscreen one, where KWin lowers a
    # keep-above window beneath it; so the avatar hides itself while another
    # window is fullscreen on its monitor, and the map-event above re-anchors
    # it when it comes back. `monitor` is remembered: a hidden window is not in
    # the client list, and forgetting it would show the avatar straight back.
    cover = {"monitor": None, "hidden": False}

    def follow_fullscreen():
        try:
            mine, covered = hypr.fullscreen_state(os.getpid(), TITLE)
        except hypr.HyprError as exc:
            print(f"hai-window: fullscreen check failed: {exc}", file=sys.stderr)
            return False
        if mine is not None:
            cover["monitor"] = mine
        if cover["monitor"] in covered and not cover["hidden"]:
            cover["hidden"] = True
            win.hide()
        elif cover["monitor"] not in covered and cover["hidden"]:
            cover["hidden"] = False
            if not minimised["on"]:  # a minimised window stays away until summoned
                win.show()
        return False

    follow_soon = coalesced(GLib.idle_add, follow_fullscreen)

    def uncover():
        """Out of the way of a card's click: the fullscreen window steps down,
        and its `fullscreen` event shows the avatar again (`follow_fullscreen`)."""
        if not (on_hyprland and cover["hidden"]):
            return
        try:
            hypr.leave_fullscreen(os.getpid(), cover["monitor"])
        except hypr.HyprError as exc:
            print(f"hai-window: leaving fullscreen failed: {exc}", file=sys.stderr)

    def watch_fullscreen():
        try:
            for name in hypr.events():
                if name in hypr.FULLSCREEN_EVENTS:
                    follow_soon()
                elif name == "configreloaded":
                    # A reload rebuilds the bindings from the config files and
                    # drops every one asked for at runtime — and Hyprland
                    # reloads on its own whenever one of those files is saved.
                    # The window rules go with them: a card mapped after a
                    # reload filled half the screen tiled, then shrank.
                    set_rules()
                    bind_voice()
                    bind_summon()
        except OSError as exc:
            print(f"hai-window: hyprland event socket lost: {exc}", file=sys.stderr)

    if on_hyprland:
        threading.Thread(target=watch_fullscreen, daemon=True).start()

    # Notifications sit beside the orb, never over it. Their own window rather
    # than a wider one: a transparent strip next to the orb would still swallow
    # every click meant for the desktop under it. The page posts them
    # (avatar/index.html's `showToast`) because only this side knows where the
    # orb is on screen.
    # Under XWayland (KDE) GTK lengths are device pixels and CSS `px` is not
    # dpi-scaled, so the cards draw at 1/scale of the desktop: grow them by
    # Xft.dpi/96. Hyprland is native Wayland, where GTK scales for us. Read
    # again at every card, never once at start: the dpi is not yet set when the
    # window starts at login, and a scale change later has to reach the cards.
    style_css = Gtk.CssProvider()
    Gtk.StyleContext.add_provider_for_screen(
        screen, style_css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )
    cards = {"k": 0.0, "width": TOAST_WIDTH, "gap": TOAST_GAP}

    def rescale():
        k = css_scale()
        if k == cards["k"]:
            return
        cards.update(k=k, width=round(TOAST_WIDTH * k), gap=round(TOAST_GAP * k))
        style_css.load_from_data(
            re.sub(rb"(\d+)px", lambda m: b"%dpx" % round(int(m[1]) * k), TOAST_CSS))
        stack.set_size_request(cards["width"], -1)

    # One window holding a stack of cards, newest at the top: a notification
    # and a question waiting on him are the same surface, so a question can
    # never be hidden behind a toast that landed on the same spot, and two
    # notifications arriving together pile up instead of replacing each other.
    # TOPLEVEL, not an override-redirect POPUP: a question's message box has to
    # be typed into, and the keyboard is never given to an override-redirect
    # window.
    notif_win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL, title=TOAST_TITLE)
    notif_win.set_decorated(False)
    notif_win.set_keep_above(True)
    notif_win.set_skip_taskbar_hint(True)
    notif_win.set_skip_pager_hint(True)
    notif_win.set_type_hint(Gdk.WindowTypeHint.UTILITY)
    # It appears while he is working in another window: taking the keyboard
    # would put his next sentence into it. A click gives it focus, which is
    # what typing an answer already costs.
    notif_win.set_focus_on_map(False)
    notif_win.set_app_paintable(True)  # transparent round the cards' corners
    if visual is not None:
        notif_win.set_visual(visual)
    stack = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    notif_win.add(stack)
    stack.show()
    rescale()

    def spot_beside(popup, area, frame):
        """(x, y, height) putting `popup` on the orb's free side, its middle on
        the ring's centre, for the orb's window at `frame` = (x, y, w, h).

        The height is asked for after the caller has filled the card, so it is
        this card's.
        """
        x = beside(area, frame, cards["width"], cards["gap"])
        _minimum, natural = popup.get_preferred_size()
        y = max(area[1], frame[1] + round(frame[2] * ORB_CENTRE) - natural.height // 2)
        return x, y, natural.height

    def place_beside(popup):
        """X11: the frame's own position, not `ui["inset"]` — a dragged window
        only becomes the new anchor at the next resize (`adopt_drag`)."""
        frame = win.get_window().get_frame_extents()
        x, y, _height = spot_beside(
            popup, workarea_x11(), (frame.x, frame.y, frame.width, frame.height))
        popup.resize(1, 1)  # down to the cards' own height
        popup.move(x, y)

    def place_beside_hyprland(popup):
        """Hyprland: the same spot, asked of the compositor, which alone knows
        where the orb is. The popup maps floating and pinned by `popup_rule`;
        this moves it, retrying like `anchor_hyprland` until it has mapped.
        """
        tries = [PLACEMENT_TRIES]

        def attempt():
            if not popup.get_visible():
                return False  # emptied and hidden before it ever mapped
            tries[0] -= 1
            try:
                frame = hypr.geometry(os.getpid(), TITLE)
                if frame is None and cover["hidden"]:
                    # Hidden under a fullscreen window, the orb has no frame to
                    # ask for; unplaced, Hyprland centres the stack on screen.
                    x, y = anchored(hypr.workarea(args.monitor), ui["size"], ui["inset"])
                    frame = (x, y, *ui["size"])
                if frame is not None:
                    x, y, height = spot_beside(popup, hypr.workarea(args.monitor), frame)
                    if hypr.place(os.getpid(), x, y, (cards["width"], height),
                                  title=popup.get_title()):
                        return False
            except hypr.HyprError as exc:
                print(f"hai-window: notification placement failed: {exc}", file=sys.stderr)
                return isinstance(exc, hypr.HyprTimeout) and tries[0] > 0  # busy, not refused
            if tries[0] <= 0:
                print("hai-window: hyprland never mapped the notification stack", file=sys.stderr)
                return False
            return True

        GLib.timeout_add(PLACEMENT_RETRY_MS, attempt)

    def restack():
        """Re-place the window around what the stack now holds, or hide it."""
        if not stack.get_children():
            notif_win.hide()
            return False
        if on_hyprland:
            notif_win.show()  # a Wayland window is placed once it has mapped
            place_beside_hyprland(notif_win)
            return False
        place_beside(notif_win)
        notif_win.show()
        return False

    def new_card(*classes):
        rescale()
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        for name in ("hai-toast", *classes):
            card.get_style_context().add_class(name)
        card.set_size_request(cards["width"], -1)
        return card

    def add_line(card, name, lines):
        label = Gtk.Label(xalign=0)
        label.get_style_context().add_class(name)
        label.set_line_wrap(lines > 1)
        label.set_lines(lines)
        label.set_ellipsize(3)  # Pango.EllipsizeMode.END, without importing Pango
        card.pack_start(label, False, False, 0)
        return label

    toast_text = {}  # card -> (app, summary, body), to spot the same notice again

    def drop_card(card):
        toast_text.pop(card, None)
        if card.get_parent() is None:
            return False  # already gone (a timer after a click): nothing to restack
        stack.remove(card)
        card.destroy()
        restack()
        return False

    def clear_toasts():
        """Every card that leaves on its own; a question stays until answered."""
        for card in stack.get_children():
            if card is not ask["card"]:
                drop_card(card)
        return False

    def open_notice(notice, card):
        if "key" in notice:
            orb_view.run_javascript(
                f"window.openNotice && window.openNotice({json.dumps(notice)})", None, None, None)
        drop_card(card)
        if notice.get("cinny"):
            open_messages(notice["cinny"])
        if notice.get("notification") is not None:
            # Cinny's own click handler takes it to the message.
            notice["notification"].clicked()
        elif not focus_source(notice.get("pids")) and not notice.get("id"):
            # Nothing on screen sent it (HAI OS's own notices, a job's) and no
            # app takes the click: the cockpit is where it can be read.
            show(1)
        return False

    def focus_source(pids):
        """Focus the window of the process a notice came from (Hyprland).
        False when none owns one, or the nearest is this window itself."""
        if not (on_hyprland and isinstance(pids, list)) or os.getpid() in pids:
            return False
        try:
            return hypr.focus_nearest(pids)
        except hypr.HyprError as exc:
            print(f"hai-window: focusing the sender failed: {exc}", file=sys.stderr)
            return False

    def show_toast(said):
        # A minimised window asked for quiet: the notice stays in the cockpit's Activity.
        # `anywhere`: one with no Activity row (the other Matrix account's) shows over
        # the cockpit too.
        if minimised["on"] or (ui["level"] != 0 and not said.get("anywhere")):
            return
        if win.get_window() is None:
            return
        # The same notice sent again is one card, the newest (as the Activity
        # row and the orb's line): the older one goes once this one is in the stack.
        same = tuple(str(said.get(name) or "") for name in ("app", "summary", "body"))
        olds = [c for c, t in toast_text.items() if t == same]
        card = new_card()
        if said.get("theme") == "light-blue":
            card.get_style_context().add_class("light")
        empty = []
        for name, lines in (("app", 1), ("summary", 1), ("body", 2)):
            text = str(said.get(name) or "")
            label = add_line(card, name, lines)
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
                GLib.idle_add(drop_card, w)
                return True
            if event.button != 1:
                return False
            if name or n:
                uncover()
            if name:
                # Sent from inside a cockpit terminal: the card leads back to it.
                GLib.idle_add(open_terminal, name)
            elif n:
                # Anything else: the page marks it seen and, when its app took
                # a default action, hands the click to that app (link.js); the
                # sender's window comes forward, or the cockpit opens.
                GLib.idle_add(open_notice, n, w)
            return True

        wrapped.connect("button-release-event", on_card_click)
        if terminal or notice:
            wrapped.set_tooltip_text("Open this terminal" if terminal else "Open it")
            wrapped.connect("realize", lambda w: w.get_window().set_cursor(
                Gdk.Cursor.new_from_name(w.get_display(), "pointer")))
        wrapped.show()
        card = wrapped
        toast_text[card] = same
        stack.pack_start(card, False, False, 0)
        # Newest on top, but never above a question: that one is what he has to
        # answer, and a toast pushing it down the pile is how it gets missed.
        stack.reorder_child(card, 1 if ask["card"] is not None else 0)
        # Dropped only now, so the stack never empties and the popup is not hidden
        # and shown again in one breath (which left it unmapped under the pointer).
        for old in olds:
            drop_card(old)
        # A stack taller than the screen is nobody's notification centre: the
        # oldest thing that leaves on its own goes when the pile gets there.
        while len(stack.get_children()) > TOAST_STACK_MAX:
            oldest = [c for c in stack.get_children() if c is not ask["card"]][-1]
            drop_card(oldest)
        GLib.timeout_add(TOAST_MS, drop_card, card)
        restack()

    # A question waiting on him is a card in the same stack, with the answer on
    # it: the one surface that reaches him while he is working in another
    # window, with nothing to open first. A toast says a thing once and goes;
    # this one stays until the question is answered anywhere.
    ask = {"card": None, "widgets": (), "id": None, "lines": ()}

    def answer_ask(decision, message=""):
        """Hand the answer to the page, which owns the socket and the queue.

        Nothing is decided here and the card holds no credentials: this window
        only draws the question and takes the click. The controls go dead until
        the page says what happened — resolved takes the card down, and a
        failure re-raises the same question with them live again.
        """
        for widget in ask["widgets"]:
            widget.set_sensitive(False)
        orb_view.run_javascript(
            f"window.answerAsk && window.answerAsk({json.dumps(decision)}, {json.dumps(message)})",
            None, None, None,
        )

    def hide_ask():
        if ask["card"] is not None:
            card, ask["card"], ask["widgets"] = ask["card"], None, ()
            notif_win.set_title(TOAST_TITLE)
            drop_card(card)
        return False

    def show_ask(asked):
        """`{ask: {...}}` from the page: the question it is showing, or None."""
        if not asked or ui["level"] != 0 or win.get_window() is None:
            hide_ask()
            return
        # An agent is blocked on this answer: a hidden window must not hide it.
        summon()
        if ask["card"] is not None and asked.get("id") is not None and asked["id"] == ask["id"]:
            # The page reposts the question it is already showing (the queue count moved,
            # or an answer failed): redraw its lines, keep what was typed and the focus.
            what, detail, more = ask["lines"]
            what.set_text(str(asked.get("what") or "a tool call"))
            detail.set_text(str(asked.get("detail") or ""))
            detail.set_visible(bool(asked.get("detail")))
            waiting = int(asked.get("more") or 0)
            more.set_text(f"{waiting} more waiting" if waiting > 0 else "")
            more.set_visible(waiting > 0)
            for widget in ask["widgets"]:
                widget.set_sensitive(True)  # a failed answer re-raises it with the controls live
            restack()  # a line may have appeared or gone
            return
        hide_ask()  # the previous question, answered or superseded
        card = new_card("hai-ask")
        what = add_line(card, "what", 1)
        what.set_text(str(asked.get("what") or "a tool call"))
        detail = add_line(card, "detail", 2)
        detail.set_text(str(asked.get("detail") or ""))
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, homogeneous=True)
        for decision, label in (("approve", "Approve"), ("deny", "Deny")):
            button = Gtk.Button(label=label)
            button.get_style_context().add_class(decision)
            button.connect("clicked", lambda _b, d=decision: answer_ask(d))
            buttons.pack_start(button, True, True, 0)
        card.pack_start(buttons, False, False, 0)
        message = Gtk.Entry()
        message.set_placeholder_text("…or say what to do instead")
        message.connect("activate", lambda entry: entry.get_text().strip()
                        and answer_ask("deny", entry.get_text().strip()))
        card.pack_start(message, False, False, 0)
        more = add_line(card, "more", 1)
        waiting = int(asked.get("more") or 0)
        more.set_text(f"{waiting} more waiting" if waiting > 0 else "")
        card.show_all()  # every control, then the lines with nothing in them
        detail.set_visible(bool(asked.get("detail")))
        more.set_visible(waiting > 0)
        stack.pack_start(card, False, False, 0)
        stack.reorder_child(card, 0)  # the one thing here that is waiting on him
        ask["card"], ask["widgets"] = card, (*buttons.get_children(), message)
        ask["id"], ask["lines"] = asked.get("id"), (what, detail, more)
        notif_win.set_title(ASK_TITLE)
        restack()

    def on_notif_key(_widget, event):
        # Escape puts the stack away without answering: a question is still
        # waiting in the cockpit's queue, which is where it lives.
        if Gdk.keyval_name(event.keyval) == "Escape":
            hide_ask()
            clear_toasts()
            return True
        return False

    notif_win.connect("key-press-event", on_notif_key)

    # Phase 5: the owner drags the cockpit's own resize grip and the new size
    # outlives this run. `configure-event` carries it directly — never
    # `win.get_size()`, which answers with the size the window just *left*
    # until the resize has been through the compositor, the same gotcha
    # `anchor()` above is built around.
    state_save = {"timer": None}

    def persist_size_soon(size):
        if state_save["timer"] is not None:
            GLib.source_remove(state_save["timer"])

        def flush():
            state_save["timer"] = None
            try:
                write_window_size(size)
            except OSError as exc:
                print(f"hai-window: could not save the window size: {exc}", file=sys.stderr)
            return False

        state_save["timer"] = GLib.timeout_add(STATE_SAVE_DEBOUNCE_MS, flush)

    def on_configure(_widget, event):
        # Only the dashboard size is ever worth remembering: the idle orb's
        # size is `--size`'s own business (it is never dragged), and saving
        # it here would overwrite a good saved dashboard size with the orb's
        # on every ordinary open/close toggle. Nor the screen's, while F11
        # holds the cockpit fullscreen.
        if ui["level"] == 1 and not ui["full"]:
            ui["size"] = (event.width, event.height)
            # The next open grows to what was dragged, not to the startup size.
            args.dashboard_size = ui["size"]
            persist_size_soon(ui["size"])
        # The cards are anchored to the orb, not to the screen: dragging the
        # orb across the desktop carries whatever is waiting beside it, rather
        # than leaving it standing where the orb used to be. Every pixel of the
        # drag, so they travel with it instead of jumping at the drop.
        elif stack.get_children():
            restack()
        return False

    win.connect("configure-event", on_configure)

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
    swap = {"timer": None}

    def unblank():
        if swap["timer"] is not None:
            GLib.source_remove(swap["timer"])
            swap["timer"] = None
        holder.show()
        v = cinny["view"]
        (v if v is not None and v.get_visible() else shown()).grab_focus()
        return False

    def blank_for_swap(ms=SWAP_BLANK_MS):
        holder.hide()
        if swap["timer"] is not None:
            GLib.source_remove(swap["timer"])
        # A load that never finishes — a dead cockpit server, a 404 — must not
        # leave an invisible window with no way back.
        swap["timer"] = GLib.timeout_add(ms, unblank)

    def resize_to(size, blank=None):
        """Grow or shrink; with `blank` (ms) the window is hidden across the change.

        The dock passes none, which is the whole point of it: the orb and the
        chat are one document at two sizes, so stepping between them never
        drops the socket or the reply on screen.
        """
        if blank is not None:
            blank_for_swap(blank)
        adopt_drag()  # before the resize: the position is only settled until then
        width, height = size
        ui["size"] = size
        win.set_size_request(width, height)
        win.resize(width, height)
        # The size request is also the WM's minimum-size hint, so leaving it at
        # the size just asked for would let the edit-mode grip grow the window
        # and never shrink it. Relaxed to a floor once the resize has been
        # asked for: small enough that any deliberate drag inward is honoured,
        # large enough that the cockpit never becomes a sliver nothing can be
        # read in or grabbed back from.
        if ui["level"] == 1:
            win.set_size_request(*MIN_DASHBOARD)
        if on_hyprland:
            anchor_hyprland(size)
        else:
            anchor_x11(size)

    # Both pages are loaded once and stay loaded: same document, same socket,
    # same conversation — growing must not drop the reply you were reading, and
    # closing must not drop the cockpit's terminals and Messages.

    def set_full(on):
        """Fill the screen with the cockpit, scaled up rather than reflowed."""
        if on == ui["full"]:
            return
        ui["full"] = on
        if on:
            monitor = win.get_display().get_monitor_at_window(win.get_window())
            geometry = monitor.get_geometry()
            cockpit_view.set_zoom_level(
                fullscreen_zoom(win.get_size(), (geometry.width, geometry.height))
            )
            win.fullscreen()
        else:
            cockpit_view.set_zoom_level(1.0)
            win.unfullscreen()
        for v in cinny["views"].values():
            v.set_zoom_level(cockpit_view.get_zoom_level())

    def cockpit_stale():
        return cockpit["state"] != "ready" or head_moved(checkout_head(), loaded_at["cockpit"])

    def load_cockpit(terminal, messages):
        url = cockpit_url
        asked = {k: v for k, v in (("terminal", terminal), ("messages", messages)) if v}
        if asked:
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}{urllib.parse.urlencode(asked)}"
        cockpit["state"] = "loading"
        loaded_at["cockpit"] = checkout_head()
        cockpit_view.load_uri(url)

    def show(level, terminal=None, messages=None):
        """Switch to `level`. The cockpit is loaded by its first open only
        (with `?terminal=` when `terminal` names a tab to select, `?messages=`
        when `messages` is a Cinny route to open); later opens show the
        document that is already there."""
        level = max(0, min(LEVELS - 1, level))
        if level == 1 and not cockpit_url:
            return
        if level == ui["level"]:
            # Already open, but a tab or a Messages route was asked for of a cockpit that
            # is not loaded (or is stale): load it with the ask, or the click does nothing.
            if level == 1 and (terminal or messages) and cockpit_stale():
                load_cockpit(terminal, messages)
            return
        set_full(False)
        ui["level"] = level
        # The stack belongs beside the orb, and the orb is changing size. The
        # question goes with it: the cockpit has its own approval bars, and the
        # orb page that posts this one is hidden (its messages are dropped).
        hide_ask()
        clear_toasts()
        # A claim belongs to the page on screen: the view that just left cannot
        # report the blur it gets from being hidden (its messages are dropped).
        keyboard["claimed"] = False
        if level == 1:
            # The cockpit never reports an orb, and a stale one from the avatar
            # page would turn the dashboard's top strip into a drag handle.
            ui["orb"] = None
            fresh = cockpit_stale()
            resize_to(args.dashboard_size, SWAP_BLANK_MS if fresh else REVEAL_MS)
            holder.set_visible_child(cockpit_view)
            if fresh:
                load_cockpit(terminal, messages)
            else:
                # The page may still hold a dialog or a focused terminal.
                cockpit_view.run_javascript(
                    "window.haiKeyboard && window.haiKeyboard.refresh()", None, None, None)
                if args.screenshot:
                    GLib.timeout_add(SCREENSHOT_SETTLE_MS, grab)
        else:
            name_project("")  # the orb shows no terminal
            ui["orb"] = orb_edge()
            stale = head_moved(checkout_head(), loaded_at["orb"])
            resize_to(args.size, SWAP_BLANK_MS if stale else REVEAL_MS)
            holder.set_visible_child(orb_view)
            # The cockpit stays loaded, so its load never takes Messages away:
            # the view over it goes now and returns when chat.js posts a rect.
            cinny_hide()
            # Nothing in the hidden cockpit keeps the keyboard: a terminal left
            # focused would claim Escape again on return, and Escape closes.
            cockpit_view.run_javascript(
                "document.activeElement && document.activeElement.blur()", None, None, None)
            # What the orb page told the window while it was hidden was dropped:
            # it says it again (the dock's height, its button, a waiting question).
            if stale:
                loaded_at["orb"] = checkout_head()
                orb_view.load_uri(args.url)
            else:
                orb_view.run_javascript(
                    "window.haiShown && window.haiShown()", None, None, None)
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
        if not (isinstance(name, str) and name.startswith("hai-") and cockpit_url):
            return
        if cockpit_stale():
            show(1, terminal=name)
            return
        show(1)
        cockpit_view.run_javascript(
            f"window.openTerminal && window.openTerminal({json.dumps(name)})", None, None, None)

    def open_messages(path):
        """Open the cockpit's Messages on a message, as `open_terminal` does a tab.

        `path` is a Messages notice's Cinny route (`matrix_notify.route`), or "other:"
        for the owner's other account; the page's `window.openMessages` opens the
        dialog and hands it to `on_cinny`."""
        if not (isinstance(path, str) and (path.startswith("/") or path == "other:")
                and cockpit_url):
            return
        if cockpit_stale():
            show(1, messages=path)
            return
        show(1)
        cockpit_view.run_javascript(
            f"window.openMessages && window.openMessages({json.dumps(path)})", None, None, None)

    def grow_dock(wanted):
        """Height the closed window for a dock asking for more than the strip.

        Only closed: the cockpit is sized by the owner's own drag, and a dock
        height reported by the page it left would fight it.
        """
        if ui["level"] != 0 or small():  # the mini orb has no dock to grow
            return
        height = dock_height(args.size[1], wanted)
        if height == ui["size"][1]:
            return
        resize_to((args.size[0], height))

    def tell_pages():
        """Say the options to both pages: the orb draws its mini look, the cockpit's
        window controls show what is on. Both are loaded whether or not one is on screen."""
        state = json.dumps({**options, "summon": args.summon_key if on_hyprland else "",
                            "minutes": args.minimise_minutes})
        orb_view.run_javascript(
            f"window.haiMini && window.haiMini({json.dumps(small())})", None, None, None)
        cockpit_view.run_javascript(
            f"window.haiWindowOptions && window.haiWindowOptions({state})", None, None, None)

    def fit_orb(was):
        """The closed window takes the small or the normal size after `small()` changed."""
        if small() != was:
            args.size = mini_size(css_scale()) if small() else normal_size
            if ui["level"] == 0:
                ui["orb"] = orb_edge()
                resize_to(args.size)
        tell_pages()

    def set_quiet(on):
        was = small()
        quiet["on"] = on is True
        fit_orb(was)

    def set_options(new):
        was = small()
        for name in OPTION_NAMES:
            if name in new:
                options[name] = new[name] is True
        try:
            write_window_options(options)
        except OSError as exc:
            print(f"hai-window: could not save the window options: {exc}", file=sys.stderr)
        fit_orb(was)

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
        if minimised["on"] or ask["card"] is not None:  # a waiting question stays on screen
            return
        show(0)
        clear_toasts()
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
        # The cockpit's module script can run after the load's FINISHED, whose
        # tell_pages then found no handler: the page asks again once it has one.
        if asked.get("state") is True:
            tell_pages()

    # `hai-window-toggle` sends this, from the compositor's key or a terminal: the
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
    press = {"x": 0.0, "y": 0.0, "armed": False, "drag": False, "resize": False}

    def on_orb(event):
        if any(x <= event.x < x + w and y <= event.y < y + h for x, y, w, h in ui["hole"]):
            return False
        return ui["orb"] is not None and event.y <= ui["orb"]

    def on_press(_widget, event):
        if event.button == 1:
            # The orb is a handle without being told; anything else has to ask.
            # `resize` always starts False here too: it is armed only by the
            # grip's own message (below), never by where the press landed.
            press.update(x=event.x_root, y=event.y_root, armed=True,
                         drag=on_orb(event), resize=False)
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
            # SOUTH_WEST: the grip sits at the bottom-left, and the corner
            # this window is anchored from — the top-right — must not move
            # under a resize the way it would if the WM picked any other edge.
            win.begin_resize_drag(
                Gdk.WindowEdge.SOUTH_WEST, 1, int(event.x_root), int(event.y_root), event.time
            )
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

    # Messages is Cinny in a view of its own, stacked over the cockpit view. WebKitGTK
    # keeps a cross-origin frame's localStorage and IndexedDB in memory only, so Cinny
    # inside the cockpit's frame signed in as a new Matrix device on every restart
    # (docs/MESSAGING.md B13, DECISIONS.md D.81). As a top-level view in the same
    # persistent web context its storage is saved. The cockpit's `cockpit/chat.js`
    # posts {"cinny": {"base", "rect": [x, y, w, h] | null, "hash", "token", "off"}}:
    # the dialog's content box in device pixels (null: hidden), a room to open, and
    # the sign-in answer. The view is made hidden when the window starts (on the
    # cockpit URL's `cinny` base, as chat.js reads it), then only shown and hidden, so
    # Cinny's first catch-up runs before Messages is opened and it keeps syncing with
    # the dialog closed or the window an orb. The owner's other Matrix account (B11) is
    # a second view on its own origin, so both stay signed in and switching is instant;
    # it is made at start too once setup says there is one (`--other-file`), so it
    # syncs and notifies from the start. It has no `haiCinny` handler and is never
    # handed a token; its notices are Cinny's own web notifications, shown as cards.
    def cinny_path(v=None):
        return urllib.parse.urlsplit((v or cinny["view"]).get_uri() or "").path

    def cinny_js(source, v=None):
        (v or cinny["view"]).run_javascript(source, None, None, None)

    def cinny_hide():
        v = cinny["view"]
        if v is not None and v.get_visible():
            v.hide()
            shown().grab_focus()

    def cinny_apply_hash():
        if cinny["ready"] and cinny["hash"]:
            cinny_js(f"location.hash = {json.dumps(cinny['hash'])}")
            cinny["hash"] = None

    def cinny_answer(token=None, off=None):
        """Hand the sign-in answer to the HAI view's start page, and only while it is the
        page. Never to any other view: the token signs in the owner's HAI account."""
        hai = cinny["hai"]
        if hai is None or cinny_path(hai) != "/hai-start.html":
            return
        if isinstance(token, str):
            cinny_js(f"window.haiCinnyToken && window.haiCinnyToken({json.dumps(token)})", hai)
        else:
            # Asked before the cockpit could sign it in (it loads at window start): the
            # start page asks again when Messages is next shown.
            cinny["stale"] = True
            cinny_js(f"window.haiCinnyOff && window.haiCinnyOff({json.dumps(str(off))})", hai)

    def on_cinny_message(_manager, message):
        """The start page asks to be signed in; the cockpit page holds the means to."""
        try:
            asked = json.loads(message.get_js_value().to_json(0))
        except (ValueError, AttributeError):
            return
        hai = cinny["hai"]
        if not (isinstance(asked, dict) and asked.get("login") is True
                and hai is not None and cinny_path(hai) == "/hai-start.html"):
            return
        if ui["level"] != 1:
            return cinny_answer(off="Open the cockpit to sign Messages in.")
        cockpit_view.run_javascript(
            "window.haiChat ? window.haiChat.signIn() : window.webkit.messageHandlers.hai"
            ".postMessage({cinny: {off: 'The cockpit has not loaded yet; reopen Messages.'}})",
            None, None, None)

    def served(v):
        """Whether the view holds a page the server sent. A failed load is followed by
        a second, clean-looking load of WebKit's own error page, which has no response."""
        resource = v.get_main_resource()
        response = resource.get_response() if resource is not None else None
        return response is not None and 0 < response.get_status_code() < 400

    def on_cinny_load(v, event):
        if event == WebKit2.LoadEvent.FINISHED and served(v):
            if cinny["retry"].pop(v, None) is not None:
                print(f"hai-window: the Messages view loaded {v.get_uri()}", flush=True)
        if v is not cinny["view"]:
            return
        if event == WebKit2.LoadEvent.STARTED:
            cinny["ready"] = False
        elif event == WebKit2.LoadEvent.FINISHED:
            cinny["ready"] = served(v) and urllib.parse.urlsplit(v.get_uri() or "").path == "/"
            cinny_apply_hash()

    def on_cinny_failed(v, _event, uri, error):
        """Cinny not answering yet leaves WebKit's "connection refused" page in the view
        for good: nothing reloads it until the window restarts (seen 2026-10-14, when
        Messages was installed after the window had started). Load it again, backing
        off, and at once when Messages is next opened (`on_cinny`)."""
        if error.matches(WebKit2.NetworkError.quark(), WebKit2.NetworkError.CANCELLED):
            return False  # a newer load replaced it: not a failure
        delay = cinny["retry"].get(v)
        if delay is None:
            print(f"hai-window: the Messages view could not load {uri} ({error.message});"
                  " trying again until it answers", flush=True)
        delay = min(CINNY_RETRY_MAX_S, (delay or CINNY_RETRY_S / 2) * 2)
        cinny["retry"][v] = delay

        def again():
            if cinny["retry"].get(v) == delay and not v.is_loading():
                v.load_uri(uri)
            return False
        GLib.timeout_add_seconds(int(delay), again)
        return False

    def on_cinny_gone(v, reason, base):
        # A dead web process leaves the view its bare background, a black panel that
        # never recovers on its own: say why in the journal, then load Cinny again.
        print(f"hai-window: the Messages view's web process ended ({reason.value_nick}); "
              "reloading it", flush=True)
        if v is cinny["view"]:
            cinny["ready"] = False
        v.load_uri(f"{base}/hai-start.html" if v is cinny["hai"] else f"{base}/")

    def make_cinny(base, hai):
        manager = WebKit2.UserContentManager()
        if hai:  # only this view may ask to be signed in
            manager.register_script_message_handler("haiCinny")
            manager.connect("script-message-received::haiCinny", on_cinny_message)
        # The same web context as the cockpit's: one persistent store on disk.
        v = WebKit2.WebView(web_context=context, user_content_manager=manager)
        if not hai:
            v.connect("permission-request", on_cinny_permission)
            v.connect("show-notification", on_cinny_notification)
        v.set_is_muted(args.mute)
        # Not Cinny's console: matrix-js-sdk logs every sync request at debug, ~3k journal
        # lines an hour (measured 2026-10-21). Its load failures and crashes still print below.
        v.get_settings().set_property("enable-write-console-messages-to-stdout", False)
        v.connect("web-process-terminated", on_cinny_gone, base)
        v.set_background_color(Gdk.RGBA(0.1, 0.1, 0.1, 1))
        v.set_zoom_level(cockpit_view.get_zoom_level())
        v.connect("decide-policy", on_policy)
        v.connect("context-menu", lambda *_: True)
        v.connect("load-changed", on_cinny_load)
        v.connect("load-failed", on_cinny_failed)
        v.set_no_show_all(True)
        overlay.add_overlay(v)
        cinny["views"][base] = v
        if hai:
            cinny["hai"] = cinny["view"] = v
        v.load_uri(f"{base}/hai-start.html" if hai else f"{base}/")
        return v

    def on_cinny_permission(_view, request):
        """The other account's Cinny may notify; it gets nothing else."""
        if isinstance(request, WebKit2.NotificationPermissionRequest):
            request.allow()
        else:
            request.deny()
        return True

    def on_cinny_notification(v, notification):
        """A web notification from the other account's Cinny is a card, unless that
        view is the one on screen."""
        if v.get_visible() and ui["level"] == 1:
            return True
        show_toast({"app": "Messages", "summary": notification.get_title(),
                    "body": notification.get_body(), "anywhere": True,
                    "open": {"cinny": "other:", "notification": notification}})
        return True

    def cinny_place(*_):
        """Pin the shown view to the rect on all four sides. Aligned to the start with a
        size request, a view that had been laid out larger kept its natural size and
        spilled past the dialog (2026-10-14)."""
        v, rect = cinny["view"], cinny["rect"]
        if v is None or rect is None:
            return
        x, y, w, h = rect
        want = (x, y, max(0, overlay.get_allocated_width() - x - w),
                max(0, overlay.get_allocated_height() - y - h))
        if (v.get_margin_start(), v.get_margin_top(), v.get_margin_end(),
                v.get_margin_bottom()) != want:
            v.set_margin_start(want[0])
            v.set_margin_top(want[1])
            v.set_margin_end(want[2])
            v.set_margin_bottom(want[3])

    overlay.connect("size-allocate", cinny_place)

    def cinny_activate(v):
        """Make `v` the view Messages shows; the one it replaces goes."""
        old = cinny["view"]
        if v is old:
            return
        if old is not None and old.get_visible():
            old.hide()
        cinny["view"] = v
        cinny["ready"] = not v.is_loading() and cinny_path(v) == "/"

    def on_cinny(asked):
        if ui["level"] != 1:
            return
        if "rect" in asked:
            rect, base = asked["rect"], asked.get("base")
            if rect is None:
                cinny_hide()
            elif (isinstance(rect, list) and len(rect) == 4 and isinstance(base, str)
                  and all(isinstance(n, (int, float)) and not isinstance(n, bool) and n >= 0
                          for n in rect)):
                base = loopback_base(base)
                if base is None:
                    return
                # The HAI view is made at window start; any other base is the owner's
                # other account, made now if setup's answer did not, and never signed in by us.
                v = cinny["views"].get(base) or make_cinny(base, False)
                cinny_activate(v)
                cinny["rect"] = tuple(int(round(n / win.get_scale_factor())) for n in rect)
                cinny_place()
                if not v.get_visible():
                    if v in cinny["retry"] and not v.is_loading():
                        v.load_uri(f"{base}/hai-start.html" if v is cinny["hai"] else f"{base}/")
                    if cinny["stale"] and cinny_path() == "/hai-start.html":
                        cinny["stale"] = False
                        v.reload()
                    v.show()
                    v.grab_focus()
        if isinstance(asked.get("hash"), str) and asked["hash"].startswith("/"):
            cinny["hash"] = asked["hash"]
            cinny_apply_hash()
        if isinstance(asked.get("token"), str):
            cinny_answer(token=asked["token"])
        elif "off" in asked:
            cinny_answer(off=asked["off"])

    # The page asks for the cockpit; the window is what can grow to hold it.
    # `avatar/link.js` posts {"open": "cockpit"} on the dock's own button,
    # and {"hole": [[x, y, w, h], ...]} for its buttons drawn over the orb,
    # Phase 4's `cockpit/edit.js` posts {"resize": "corner"} on its resize
    # grip, `cockpit/terminal.js` posts {"keyboard": "claim"|"free"} as a
    # terminal takes and gives up focus, and `cockpit/layout.js` posts
    # {"placed": true} once its first page is laid out — a page-to-window seam
    # narrow enough to name in one line each.
    def on_page_message(_manager, message):
        try:
            asked = json.loads(message.get_js_value().to_json(0))
        except (ValueError, AttributeError):
            return
        if not isinstance(asked, dict):
            return
        if asked.get("open") == "cockpit":
            show_dashboard()
        elif asked.get("window") is not None:
            on_window_message(asked["window"])
        elif isinstance(asked.get("dnd"), bool):
            set_quiet(asked["dnd"])
        elif asked.get("drag") is True:
            press["drag"] = True
        elif asked.get("resize") == "corner":
            press["resize"] = True
        elif asked.get("keyboard") in ("claim", "free"):
            keyboard["claimed"] = asked["keyboard"] == "claim"
        # Both arrive in device pixels; GTK's are those divided by its own
        # whole-number scale (1 on X11, 2 on a scaled Wayland output).
        elif isinstance(asked.get("orb"), (int, float)):
            if small():
                return  # the page's dock is hidden, so its top is not where the orb ends
            ui["orb"] = asked["orb"] / win.get_scale_factor()
        elif "hole" in asked:
            holes = asked["hole"] if isinstance(asked["hole"], list) else []
            ui["hole"] = [
                [v / win.get_scale_factor() for v in hole] for hole in holes
                if isinstance(hole, list) and len(hole) == 4
                and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in hole)
            ]
        elif isinstance(asked.get("dock"), (int, float)):  # grow_dock drops it when mini
            grow_dock(asked["dock"] / win.get_scale_factor())
        elif "ask" in asked:
            show_ask(asked["ask"] if isinstance(asked["ask"], dict) else None)
        elif isinstance(asked.get("toast"), dict):
            show_toast(asked["toast"])
        elif isinstance(asked.get("project"), str):
            name_project(asked["project"])
        elif isinstance(asked.get("terminal"), str):
            open_terminal(asked["terminal"])  # the page's own toast, clicked (Hyprland)
        elif isinstance(asked.get("messages"), str):
            open_messages(asked["messages"])  # the same, for a Messages notice
        elif isinstance(asked.get("cinny"), dict):
            on_cinny(asked["cinny"])
        elif asked.get("placed") is True:
            unblank()  # the cockpit's panels are laid out: see `on_load`
        elif isinstance(asked.get("music"), dict) and music is not None:
            music.handle(asked["music"])

    # The music outlives the page that started it (`music.py`): a right click
    # or Escape loads the avatar page and would end an <audio> element with it.
    def to_page(state):
        # The ring's spectrum is drawn only by the cockpit; the orb has no use for it.
        if "bands" in state and ui["level"] == 0:
            return
        js = f"window.haiMusic && window.haiMusic({json.dumps(state)})"
        # Both pages stay loaded, so both hear it; the spectrum is the cockpit's alone.
        for page in ((cockpit_view,) if "bands" in state else (orb_view, cockpit_view)):
            page.run_javascript(js, None, None, None)

    music = None
    # A muted window (the checks) gets no player: `set_is_muted` reaches only the page.
    if not args.mute:
        try:
            import music as music_module
            music = music_module.Music(pathlib.Path(__file__).resolve().parent.parent / "cockpit",
                                       to_page)
        except (ImportError, ValueError) as exc:  # no GStreamer typelib: the page plays it itself
            print(f"hai-window: no music player: {exc}", file=sys.stderr)

    def wire(view):
        content = view.get_user_content_manager()
        content.register_script_message_handler("hai")
        # Only the page on screen speaks for the window: the hidden one is still
        # running (its sockets, its timers) and must not move the window.
        content.connect(
            "script-message-received::hai",
            lambda manager, message: (
                view is shown() and on_own_page(view) and on_page_message(manager, message)))

        view.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.BUTTON_RELEASE_MASK
            | Gdk.EventMask.BUTTON1_MOTION_MASK
        )
        view.connect("button-press-event", on_press)
        view.connect("motion-notify-event", on_motion)
        view.connect("button-release-event", on_release)
        # No WebKit context menu: a right click is the shrink gesture here, and a
        # chromeless HUD has no use for "Reload"/"Inspect Element" anyway.
        view.connect("context-menu", lambda *_: True)
        view.connect("load-changed", on_load)

    # Escape shrinks too, and is the gesture that matters: the window has no
    # chrome, so there is nothing on screen to tell anyone which mouse button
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

    def on_key(_widget, event):
        # F11 toggles the cockpit fullscreen, focused terminal or not, and is
        # consumed so the page never sees it and WebKit never hands it back.
        if event.keyval == Gdk.KEY_F11 and ui["level"] == 1:
            set_full(not ui["full"])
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

    # A close collapses to the orb; it must never end the process. GTK3 destroys
    # the window on the default `delete-event`, the `destroy` handler above then
    # quits the main loop, and the unit's `Restart=on-failure` does not bring an
    # exit 0 back — which is how the window went away on 2026-09-11 and stayed
    # away. Collapsing rather than hiding is what keeps the orb on screen, which
    # is the only handle this window has: it is skip-taskbar and skip-pager by
    # design, and the avatar and the cockpit are one window, so anything that
    # takes the window off screen takes the avatar with it.
    win.connect("delete-event", lambda _w, _e: (show_avatar(), True)[1])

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

    def on_load(view, event):
        # A new cockpit document has no Messages dialog open: the view over it goes.
        if view is cockpit_view and event == WebKit2.LoadEvent.STARTED:
            cinny_hide()
        # Only a finished load earns a screenshot, so a missing file is a failed
        # page and not a slow one.
        if event != WebKit2.LoadEvent.FINISHED:
            return
        if view is cockpit_view:
            cockpit["state"] = "ready"
        tell_pages()
        # The cockpit finishes loading as an empty grid and places its panels
        # only once its layout is in (up to 0.8s later, measured); `layout.js`
        # posts {"placed": true} then, and that is what ends its blank. The
        # avatar never posts it, so its blank ends here as before.
        if view is orb_view and ui["level"] == 0:
            unblank()  # the new page is on screen; the swap's blank is over
        if args.screenshot and view is shown():
            GLib.timeout_add(SCREENSHOT_SETTLE_MS, grab)

    def on_load_failed(_view, *_):
        # A dead server's error page is not a cockpit to keep: the next open loads again.
        cockpit["state"] = None
        return False

    cockpit_view.connect("load-failed", on_load_failed)
    wire(orb_view)
    wire(cockpit_view)

    if args.exit_after > 0:
        GLib.timeout_add(int(args.exit_after * 1000), lambda: (Gtk.main_quit(), False)[1])

    loaded_at["orb"] = checkout_head()
    orb_view.load_uri(args.url)
    win.show_all()
    # Messages starts syncing now, not on its first open: a first catch-up over
    # hundreds of bridged rooms took long enough to be noticed (MESSAGING.md B13).
    if hai_base:
        make_cinny(hai_base, True)
    if other_base and other_base != hai_base and has_other_account(args.other_file):
        make_cinny(other_base, False)
    feed_watchdog(GLib)
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
