"""What the window's parts share: its constants, its pure helpers and its state.

Everything here is plain Python with no GTK: `window.py` re-exports it (the
tests and the checks read these names off that module), and the job modules
(`placement.py`, `pages.py`, `cards.py`, `messages.py`) import it, which they
could not do from `window.py` itself, as it imports them.
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from name import NAME
from pronis_env import env as read_env

TITLE = f"{NAME} avatar"


class Toggle(NamedTuple):
    """A key's script and the names it is bound under; `old_*` is what a window before the F4e rename bound,
    which KDE's binding retires (`kde.bind(legacy=...)`) until R7."""

    script: str
    name: str  # the KDE shortcut's display name
    description: str  # Hyprland's and Cinnamon's
    old_script: str
    old_name: str

    @property
    def desktop_id(self) -> str:
        return f"{self.script}.desktop"

    @property
    def old_desktop_id(self) -> str:
        return f"{self.old_script}.desktop"


VOICE_TOGGLE = Toggle("voice-toggle", "Voice toggle", "Toggle voice", "hai-voice-toggle", "HAI voice toggle")
SUMMON_TOGGLE = Toggle("window-toggle", "Window toggle", "Hide or show the window",
                       "hai-window-toggle", "HAI window toggle")
# The longest focused-terminal label the title takes (`window_title`).
PROJECT_MAX = 80
# JavaScriptCore's thread-pause signal, moved off the SIGUSR1 the toggle owns (`main`).
JSC_GC_SIGNAL = signal.SIGUSR2
DEFAULT_URL = "http://127.0.0.1:18704/avatar/index.html"
# One file per principal since 2026-09-08. This window hands its token to a
# browser page, which puts it in a URL and then in localStorage — the most
# exposed place any of these secrets lives — so it presents the cockpit's own
# secret and never the gateway's, which alone may drive the cloud lane.
DEFAULT_TOKEN_DIR = "~/.config/pronis/tokens"
COCKPIT = "cockpit"
# The pre-migration shared file, still read when no per-principal store exists:
# on that box every caller holds this one secret already, so nothing is widened.
DEFAULT_TOKEN_FILE = "~/.config/pronis/token"
# Where the cockpit's own size — the one the owner last dragged the resize
# grip to — is remembered across restarts. State, not config: the owner never
# edits this file by hand, which is what puts it under `state` rather than
# beside the token and the layout document under `config`.
# The env override exists for the checks: they open a real cockpit under Xvfb,
# which saves a size, and a check must never write into the owner's own state.
WINDOW_STATE_FILE = read_env("PRONIS_WINDOW_STATE") or "~/.local/state/pronis/window.json"
# The per-box window options the cockpit header's small-orb button sets, off until the
# owner turns one on: "mini" draws the closed orb as small as the face in the
# cockpit's header. They live in `window.json` under "options", beside the saved
# size; a key no longer named here (the retired "still") is ignored on load.
# "full" is F11's last state: the cockpit reopens fullscreen while it is on.
OPTION_NAMES = ("mini", "full")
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
# Each page's web process frees caches and collects garbage from a third of this and
# hard from half (WebKit's thresholds). WebKit's own default is 3 GB, so on a 16 GB box
# it never trimmed and four pages held ~1 GB within 15 minutes (2026-11-29). No kill
# threshold: a page is never ended for its size.
WEB_MEMORY_LIMIT_MB = 600
# How long the view may stay hidden across a page swap before it is shown
# again whatever happened to the load — see `blank_for_swap`.
SWAP_BLANK_MS = 1500
# How long the window stays blank while it changes size under a view that is
# already loaded (the orb and the cockpit both stay loaded once they have been
# shown): long enough for the compositor to have taken the new size, so the
# view is never drawn at the old one.
REVEAL_MS = 150
# How often a page left on screen is told whether its code on disk moved past what it loaded
# (`head_moved`): only a swap reloads one, and the orb can sit for days unswapped.
STALE_CHECK_S = 60
# The floor a resize drag may not take the cockpit below — see `resize_to`.
MIN_DASHBOARD = (480, 320)
# Notifications, and any question waiting on the owner, are drawn beside the
# orb in one window holding a stack of cards — see `show_toast` and `show_ask`.
# Width, gap from the window, and the title the checks find it by.
TOAST_TITLE = f"{NAME} toast"
TOAST_WIDTH = 340
TOAST_GAP = 12
TOAST_MS = 12000  # avatar/index.html's own TOAST_MS
# How many cards the stack may hold before the oldest toast is dropped: enough
# that a burst piles up, few enough that it never covers the screen.
TOAST_STACK_MAX = 5
# The stack's title while a question is waiting in it. Nothing reads a title on
# an undecorated window but the checks, which have no other way to tell a pile
# of notifications from one that is waiting on an answer.
ASK_TITLE = f"{NAME} asks"
# The cards mirror `#toast` in avatar/index.html, which a page outside this
# window still draws over itself.
TOAST_CSS = b"""
.toast { background-color: rgba(15,20,26,0.94); border: 1px solid rgba(255,255,255,0.14);
  border-radius: 10px; padding: 8px 12px; color: #e8ebee; font-size: 14px; }
.toast label { color: #e8ebee; }
.toast .app { font-weight: 700; font-size: 11px; color: #8fd8cc; }
.toast .summary { font-weight: 600; }
.toast .body { opacity: 0.82; }
.toast.light { background-color: rgba(255,255,255,0.96); border-color: rgba(22,50,74,0.18);
  color: #16324a; }
/* The popup never takes focus, and a theme's `label:backdrop` colours every
   label itself, beating the colour the card hands down: the labels need their own. */
.toast.light label { color: #16324a; }
.toast.light .app { color: #0f766e; }
.ask .what { font-weight: 600; color: #f59e0b; }
.ask .more { opacity: 0.7; font-size: 12px; }
.ask .message { background-color: rgba(255,255,255,0.05); padding: 4px 6px; }
.ask button { background-image: none; background-color: rgba(255,255,255,0.07);
  border: 1px solid rgba(255,255,255,0.14); color: #e8ebee; padding: 2px 0; }
.ask button.approve { color: #4ade80; border-color: rgba(74,222,128,0.45); }
.ask button.deny { color: #f87171; border-color: rgba(248,113,113,0.45); }
.ask entry { background-image: none; background-color: #0d1117; color: #e8ebee;
  border: 1px solid rgba(255,255,255,0.14); }
"""
AVATAR_MARKERS = ("/avatar/index.html", "/avatar/rive/index.html")


def page_version(root=None, here=None):
    """What the window's pages load, as one string, or "" when it cannot be read.

    The pages are loaded once and kept, and git_sync restarts this window only when
    a Python file here changes, so the window notices newer page code itself: each
    page file's path, mtime and size under this checkout's `cockpit/` and `avatar/`
    (by extension, so a test script, a `__pycache__` or the live state that
    `cockpit/data/` links to never moves it), the root's `NAME` (served as
    `/name.js`), and every panel file the enabled add-ons declare, listed by the
    same `addons.py contributions` the page server serves them from. A pull, an
    uncommitted edit, an add-on's own update and an add-on switched on or off all
    move it; a commit touching no page does not.
    """
    here = pathlib.Path(here) if here else pathlib.Path(__file__).resolve().parents[1]
    root = pathlib.Path(root) if root else here.parent
    panels = _panel_files(root)
    if panels is None:
        return ""  # never a half version: a flapping one would reload the cockpit
    digest = hashlib.sha1()
    try:
        files = {f for d in (here / "cockpit", here / "avatar") if d.is_dir() for f in _page_files(d)}
        for f in sorted(files | {root / "NAME"} | {pathlib.Path(p) for p in panels}):
            st = f.stat() if f.exists() else None
            digest.update(f"{f}\0{st.st_mtime_ns if st else -1}\0{st.st_size if st else -1}\n".encode())
    except OSError:
        return ""
    return digest.hexdigest()


# What a page loads: its code, styles, pictures, sounds, fonts and the Rive face.
PAGE_SUFFIXES = {".html", ".js", ".mjs", ".css", ".json", ".svg", ".png", ".jpg", ".webp", ".ico",
                 ".mp3", ".ogg", ".wav", ".ttf", ".woff", ".woff2", ".riv", ".wasm"}
# Never page code: the live state `data/` links to, test data, verification pictures
# (`avatar/shots/`, gitignored) and generated or tool folders.
SKIPPED_FOLDERS = {"data", "__pycache__", "node_modules", "fixtures", "shots"}
# Files with a page suffix that no page loads: the orb's browser checks and their npm manifest,
# and a Rive mapping staged beside the live one.
SKIPPED_ENDINGS = (".check.mjs", ".next.json", "package.json", "package-lock.json")


def _page_files(folder):
    # scandir knows a folder from its directory entry: only page files are ever stat'ed, so
    # the gate's file trace (scripts/gate_trace.py) sees the window touch nothing else.
    with os.scandir(folder) as entries:
        for entry in entries:
            if entry.name.startswith("."):
                continue
            if entry.is_dir(follow_symlinks=False):
                if entry.name not in SKIPPED_FOLDERS:
                    yield from _page_files(pathlib.Path(entry.path))
            elif (pathlib.Path(entry.name).suffix.lower() in PAGE_SUFFIXES
                  and not entry.name.endswith(SKIPPED_ENDINGS) and _is_file(entry)):
                yield pathlib.Path(entry.path)


def _is_file(entry):
    try:
        return entry.is_file()
    except OSError:  # a symlink loop: no page can load it either
        return False


def _panel_files(root):
    """The enabled add-ons' declared panel files (absolute paths), or None when `addons.py` never answered.

    A box without the add-ons seam has none. The listing costs a Python start (about 0.2 s cold),
    and this runs on the GTK main loop, which a watchdog kills after 30 s of silence: only the
    first call waits for it (at start, before the pages load). After that the last answer is used
    and a thread asks again once it is a minute old; a failed ask keeps the last answer, so the
    version never flaps, and a panel switched on shows within about two minutes.
    """
    script = root / "machine" / "addons" / "addons.py"
    if not script.is_file():
        return []
    key = str(root)
    hit = _PANEL_CACHE.get(key)
    if hit is None:
        _ask_panels(script, key)
        # A first ask that failed leaves no list: later asks go through the thread like any other.
        hit = _PANEL_CACHE.setdefault(key, (time.monotonic(), None))
    elif time.monotonic() - hit[0] >= PANEL_LIST_TTL_S and key not in _PANEL_ASKING:
        # Only the GTK thread calls this; the mark goes on before the thread starts, so the
        # thread's own discard always comes after it, however fast it fails.
        _PANEL_ASKING.add(key)
        try:
            threading.Thread(target=_ask_panels, args=(script, key), daemon=True).start()
        except RuntimeError:  # no thread to be had: ask again at the next call
            _PANEL_ASKING.discard(key)
    return hit[1]


def _ask_panels(script, key):
    try:
        done = subprocess.run([sys.executable, str(script), "contributions"], capture_output=True,
                              text=True, timeout=PANEL_LIST_TIMEOUT_S, check=True)
        files = sorted({p[k] for p in json.loads(done.stdout).get("panels", [])
                        for k in ("js", "css", "html") if p.get(k)})
        _PANEL_CACHE[key] = (time.monotonic(), files)
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError, TypeError):
        if key in _PANEL_CACHE:  # keep the last answer, ask again after the next minute
            _PANEL_CACHE[key] = (time.monotonic(), _PANEL_CACHE[key][1])
    finally:
        _PANEL_ASKING.discard(key)


_PANEL_CACHE: dict = {}
_PANEL_ASKING: set = set()
PANEL_LIST_TTL_S = 60
PANEL_LIST_TIMEOUT_S = 5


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
    """Whether a page loaded at version `loaded` is stale at `now` (`page_version`). An empty
    version on either side is one that could not be read, never newer code: reloading then
    would drop the cockpit's terminals, and a page loaded unread is adopted (`adopt_version`)."""
    return bool(now) and bool(loaded) and now != loaded


def adopt_version(loaded_at, now):
    """Give each page loaded while its version could not be read (`""`) the first one read since."""
    for name, version in loaded_at.items():
        if not version and now:
            loaded_at[name] = now


def derive_cockpit_url(avatar_url):
    """The cockpit URL on the same server as `avatar_url`, if any.

    The cockpit is the server's *root*, not a `/cockpit/` path under it:
    `pronis-cockpit.service` serves `surface/cockpit/` as the document root,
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
    """Page script handing the cockpit token over as `window.pronisToken` (and `haiToken`, for a page
    from before the rename, until R7), or None.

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
            f"window.pronisToken = window.haiToken = {json.dumps(token)};")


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

    A page navigated away to would keep the `pronis` message handler and the microphone.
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


def own_scope(argv):
    """`argv` run in a transient systemd scope of its own, when systemd can make one.

    A program the window starts (the browser behind a link) otherwise joins
    `pronis-window.service`'s cgroup, and `KillMode=control-group` takes it down with
    every restart of the unit, git_sync's included.
    """
    if run := shutil.which("systemd-run"):
        return [run, "--user", "--scope", "--quiet", "--collect", "--", *argv]
    return list(argv)


def window_title(project):
    """TITLE, led by the page's "<dir> : <launcher>" when it names one.

    The page's words become a window title the compositor and every watcher see,
    so only printable text goes in, capped; the suffix stays TITLE so the checks'
    and hypr.py's lookups still find the window.
    """
    project = "".join(c for c in str(project) if c.isprintable()).strip()[:PROJECT_MAX]
    return f"{project} — {TITLE}" if project else TITLE


def loopback_base(base):
    """`base` as a loopback http origin, or None. Cinny's view carries a
    window-side message handler, so only this box's own server is loaded into it."""
    if not isinstance(base, str):
        return None
    parts = urllib.parse.urlsplit(base)
    if parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost"):
        return None
    return f"http://{parts.hostname}:{parts.port}" if parts.port else f"http://{parts.hostname}"


def cinny_base(cockpit_url):
    """Cinny's origin as the messages addon's `cockpit/messages.js` reads it off the cockpit URL:
    `?cinny=` (default 127.0.0.1:18708). None when it is not a loopback origin."""
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(cockpit_url or "").query)
    return loopback_base(query.get("cinny", ["http://127.0.0.1:18708"])[0])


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
        print(f"window: no shared token at {path} ({exc}); the cockpit will not connect",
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


def level_with(workarea, window, height):
    """y for a `height`-tall stack beside `window` = (x, y, w, h): its middle on the
    ring's centre, moved down or up as far as it takes to stay whole on `workarea`;
    a stack taller than the area starts at its top."""
    _ax, ay, _aw, ah = workarea
    _x, y, w, _h = window
    want = y + round(w * ORB_CENTRE) - height // 2
    return max(ay, min(want, ay + ah - height))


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
        print(f"window: {path} is not a saved window size ({exc}); using the default",
              file=sys.stderr)
        return None
    if width <= 0 or height <= 0:
        print(f"window: {path} holds a non-positive size {width}x{height}; using the default",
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
        print(f"window: {path} is unreadable ({exc}); starting it again", file=sys.stderr)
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


def write_window_size(size, path=WINDOW_STATE_FILE, scale=None, share=None):
    """Persist `size` = (width, height), keeping every other saved key, with the
    `css_scale` it was dragged at (`fitted_size`) and the `share` of the work area's
    width it took, so another screen gets the same part of itself (`shared_size`)."""
    width, height = size
    state = {**_read_state(path), "width": int(width), "height": int(height)}
    if scale is not None:
        state["scale"] = float(scale)
    if share is not None:
        state["share"] = float(share)
    _write_state(state, path)


def read_window_share(path=WINDOW_STATE_FILE):
    """The share of the screen's width the saved size took, or None for a file written
    before it was kept, or a share that is not a number in (0, 1]."""
    share = _read_state(path).get("share")
    if isinstance(share, bool) or not isinstance(share, (int, float)) or not 0 < share <= 1:
        return None
    return float(share)


def shared_size(size, share, area):
    """The cockpit on `area` = (width, height): `share` of its width at the aspect of
    `size`, shrunk whole to fit a shorter screen; None without a share (`fitted_size`)."""
    if share is None:
        return None
    width = area[0] * share
    height = width * size[1] / size[0]
    if height > area[1]:
        width, height = width * area[1] / height, area[1]
    return round(width), round(height)


def shared_inset(inset, share, area):
    """The (right, top) inset on `area` = (width, height): the same share of it as where the
    owner dropped the window, or `inset` as it stands (the margin) before any drag."""
    if share is None:
        return inset
    return round(area[0] * share[0]), round(area[1] * share[1])


def read_window_scale(path=WINDOW_STATE_FILE):
    """The `css_scale` the saved size was dragged at, or None for a file written before
    it was kept (or a size not worth trusting): that size is then taken as it stands."""
    scale = _read_state(path).get("scale")
    if isinstance(scale, bool) or not isinstance(scale, (int, float)) or scale <= 0:
        return None
    return float(scale)


def fitted_size(size, saved_scale, scale, area):
    """The cockpit's `size`, dragged at `saved_scale`, in this screen's window pixels at
    `scale`, and never past `area` = (width, height): window pixels are device pixels
    under XWayland, so 2880x1661 dragged on a 1.875 panel overflowed a 1920x1080 TV."""
    k = scale / saved_scale if saved_scale else 1.0
    return min(round(size[0] * k), area[0]), min(round(size[1] * k), area[1])


def read_window_zoom(path=WINDOW_STATE_FILE):
    """The page zoom the owner set with Ctrl +/-, or None for `comfortable_zoom`'s default.
    Anything not a number within `ZOOM_STEPS` reads as unset, never as a broken page."""
    zoom = _read_state(path).get("zoom")
    if isinstance(zoom, bool) or not isinstance(zoom, (int, float)):
        return None
    return float(zoom) if ZOOM_STEPS[0] <= zoom <= ZOOM_STEPS[-1] else None


def write_window_zoom(zoom, path=WINDOW_STATE_FILE):
    """Persist `zoom`, or drop it with None (Ctrl 0: back to the default), keeping the rest."""
    state = {k: v for k, v in _read_state(path).items() if k != "zoom"}
    _write_state(state if zoom is None else {**state, "zoom": zoom}, path)


def step_zoom(current, direction):
    """The next of `ZOOM_STEPS` above (`direction` > 0) or below `current`, clamped at the
    ends; a default zoom between two steps goes to the nearer one in that direction."""
    if direction > 0:
        return next((z for z in ZOOM_STEPS if z > current + 0.005), ZOOM_STEPS[-1])
    return next((z for z in reversed(ZOOM_STEPS) if z < current - 0.005), ZOOM_STEPS[0])


def read_window_options(path=WINDOW_STATE_FILE):
    """The owner's window options, off for any that is missing or not exactly true."""
    saved = _read_state(path).get("options")
    saved = saved if isinstance(saved, dict) else {}
    return {name: saved.get(name) is True for name in OPTION_NAMES}


def write_window_options(options, path=WINDOW_STATE_FILE):
    """Persist `options`, keeping the saved size."""
    _write_state({**_read_state(path),
                  "options": {name: options.get(name) is True for name in OPTION_NAMES}}, path)


# The orb's look on this box: `face` in window.json, picked in the cockpit's window menu.
# avatar/body.js draws each one; anything else draws the classic face, so a box that
# never chose keeps the look it had.
FACE_NAMES = ("classic", "axela", "lantern", "owl")


def read_face(path=WINDOW_STATE_FILE):
    """The saved face, or "classic" when it is missing or not one of FACE_NAMES."""
    face = _read_state(path).get("face")
    return face if face in FACE_NAMES else "classic"


def write_face(face, path=WINDOW_STATE_FILE):
    """Persist `face`, keeping every other saved key; a name not in FACE_NAMES is refused."""
    if face not in FACE_NAMES:
        raise ValueError(f"unknown face {face!r}")
    _write_state({**_read_state(path), "face": face}, path)


def face_script(path=WINDOW_STATE_FILE):
    """Page script naming the saved face as `window.pronisFace`, or None for the classic one."""
    face = read_face(path)
    return f"window.pronisFace = {json.dumps(face)};" if face != "classic" else None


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
    explicit = env("PRONIS_WINDOW_DASHBOARD_SIZE")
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
#: day, and a page with a layout bug must not be able to cover it. 400 holds a
#: full draft (six lines) over a four-line reply at 180 dpi, which needs 381.
DOCK_MAX = 400


def dock_height(closed_height, wanted):
    """Height the closed window takes for a dock asking for `wanted` pixels.

    The strip is the floor — a page reporting less never shrinks the window
    below the layout it was designed for — and `DOCK_MAX` the ceiling.
    """
    return (closed_height - DOCK_STRIP) + int(
        max(DOCK_STRIP, min(round(wanted), DOCK_MAX))
    )


#: The CSS width the dashboard is laid out at once its window is wider: past
#: it the page scales up instead of reflowing into more columns. Tuning knobs.
DASHBOARD_TARGET_WIDTH = 1280
#: However wide the screen, the default zoom never goes past this; Ctrl + can.
DASHBOARD_MAX_ZOOM = 1.5
#: The levels Ctrl + and Ctrl - step through, a browser's.
ZOOM_STEPS = (0.5, 0.67, 0.75, 0.8, 0.9, 1.0, 1.1, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0)


def comfortable_zoom(width, scale):
    """The default page zoom, until the owner sets one with Ctrl +/-: the dashboard laid
    out at a comfortable width, for both modes.

    `width` is in window pixels and `scale` is window pixels per CSS pixel
    (`css_scale`): under XWayland at 1.875 a 2880-pixel window is 1536 CSS pixels
    wide, and reading it as 2880 zoomed the page to the cap.

    A window that wide shows `DASHBOARD_TARGET_WIDTH` CSS pixels, so a
    small window keeps its 1:1 layout (never shrunk), a wide window or screen
    grows the page rather than reflowing it, and `DASHBOARD_MAX_ZOOM` keeps a
    large monitor from overzooming.
    """
    if width <= 0:
        return 1.0
    return max(1.0, min(width / scale / DASHBOARD_TARGET_WIDTH, DASHBOARD_MAX_ZOOM))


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


@dataclass
class WindowState:
    """The state the window's parts read and write together, in one place.

    Each part (`placement.py`, `pages.py`, `cards.py`, `messages.py`) is handed this
    object and keeps the dicts it uses as attributes of its own, so a change one part
    makes is the one the others read. `args.size` and `args.dashboard_size` are
    written too: the closed window's size and the cockpit's last dragged one.
    """

    args: Any
    options: dict
    # Hidden by the owner until summoned: see `minimise` and `summon`. Early, because
    # the compositor-event thread reads it from the first event on.
    minimised: dict = field(default_factory=lambda: {"on": False, "timer": None})
    # Hyprland draws a pinned window over a fullscreen one, where KWin lowers a
    # keep-above window beneath it; so the avatar hides itself while another
    # window is fullscreen on its monitor, and the map-event above re-anchors
    # it when it comes back. `monitor` is remembered: a hidden window is not in
    # the client list, and forgetting it would show the avatar straight back.
    cover: dict = field(default_factory=lambda: {"monitor": None, "hidden": False})
    # Whether a surface inside the page owns the keyboard right now. Only the
    # page knows where focus is, and the window's one keyboard gesture — see
    # `on_key` — has to stand aside while a terminal has it. Held here rather
    # than asked for per keystroke: focus moves long before the key arrives, so
    # a flag set on focus is settled by the time the key lands, where asking
    # the page mid-keystroke would race it. `cockpit/terminal.js` is what posts
    # it, and `resize_to` drops it with the document that made it.
    keyboard: dict = field(default_factory=lambda: {"claimed": False})
    # "view" is Messages (Cinny), loaded from "base" when the window starts.
    cinny: dict = field(default_factory=lambda: {
        "view": None, "base": None, "ready": False, "hash": None,
        "stale": False, "rect": None, "retry": {}})
    # "ready" once the cockpit's first load has finished: from then on it is
    # shown and hidden, never loaded again. Anything else loads it on the next open.
    cockpit: dict = field(default_factory=lambda: {"state": None})
    # The page version (`page_version`) each page was loaded at; a different one now means the page is stale.
    loaded_at: dict = field(default_factory=lambda: {"cockpit": "", "orb": ""})
    # The pointer gesture in flight on a page: where it went down and what it armed.
    press: dict = field(default_factory=lambda: {
        "x": 0.0, "y": 0.0, "armed": False, "drag": False, "resize": False})
    # The cards' CSS scale and the width and gap it gives them (`Cards.rescale`).
    card_metrics: dict = field(default_factory=lambda: {
        "k": 0.0, "width": TOAST_WIDTH, "gap": TOAST_GAP})
    ui: dict = field(init=False)

    def __post_init__(self):
        # Everything about where this window sits, in one place. `inset` is the
        # distance from the work area's top-right corner and is the only thing a
        # placement reads: `size` is passed in by whoever is resizing, because GTK
        # keeps reporting the *previous* size until a resize has been through the
        # compositor — deriving a position from `win.get_size()` here is what put
        # the dock 166px off the right edge and the cockpit's Escape at mid-screen.
        self.ui = {
            "level": 0,
            # Where the orb ends, in CSS pixels: everything above it is the handle
            # that drags and opens, everything below is the dock's own form. The
            # page reports the real number once it has laid out; until then this is
            # the size the window was built at, so the first click is never dead.
            "orb": self.orb_edge(),
            # The buttons the page draws over the orb, each (x, y, w, h): their
            # clicks are the page's. Reported by the page, like `orb`, never guessed here.
            "hole": [],
            "size": self.args.size,
            "inset": (self.args.margin, self.args.margin),
            "dragged": False,
            # The grip's resize is under way: from its handover to the next press or focus loss.
            "resizing": False,
            # F11 on the cockpit: the screen filled, the page zoomed to match.
            "full": False,
        }

    def small(self):
        return self.options["mini"]

    def orb_edge(self):
        """Where the orb ends in the closed window: all of the mini orb (it has no dock
        under it), the strip's top otherwise. Everything above it opens and drags."""
        return self.args.size[1] if self.small() else self.args.size[1] - DOCK_STRIP
