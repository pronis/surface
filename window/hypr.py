#!/usr/bin/env python3
"""Hyprland placement for the always-on avatar window — the Omarchy path.

Wayland has no `_NET_WM_STATE_ABOVE` and no client-side positioning: a window
cannot put itself in the top-right corner or ask to stay above its neighbours.
Everything `window.py` does with X11 hints is asked of the compositor here
instead, over `hyprctl`. `float` + `pin` is the pair that matches the X11
behaviour — a pinned floating window sits above the tiled ones and follows
every workspace — and the position is a dispatch rather than a window rule, so
it can be redone when the avatar grows into the cockpit.

Hyprland 0.56 (Omarchy's) replaced the flat `hyprctl dispatch <name> <args>`
form with a Lua API reached through `hyprctl`: `hl.dispatch(hl.dsp.window.pin
{...})`. `hyprctl keyword windowrule` no longer works there at all — it answers
"keyword can't work with non-legacy parsers" — so the one rule this module
needs goes through `hl.window_rule{...}` instead. `hyprctl repl <code>` both
runs the code and prints what it returns; `hyprctl eval` runs it and prints
"ok", so it cannot be read back.

stdlib only, and no `gi` import, so the module is importable (and testable)
without a display.

    python3 window/hypr.py        # self-check, plus a live probe when running
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess

HYPRCTL = "hyprctl"
# Patched by the tests; the same seam pronis.py uses for systemctl.
DEFAULT_RUN = subprocess.run
# The compositor maps a window a beat after the client shows it, and answers
# for a Lua call in well under a second when it is alive at all.
TIMEOUT_S = 3.0


class HyprError(RuntimeError):
    """hyprctl could not be reached, or answered with an error."""


class HyprTimeout(HyprError):
    """hyprctl did not answer in `TIMEOUT_S`: a busy compositor, worth asking again."""


def active(env: dict[str, str] | None = None) -> bool:
    """True when this process is talking to a running Hyprland (so, Omarchy).

    The signature variable is set by the compositor for every client in the
    session and is the only reliable tell: `XDG_CURRENT_DESKTOP` can be
    inherited by a process started from somewhere else entirely.
    """
    env = os.environ if env is None else env
    return bool(env.get("HYPRLAND_INSTANCE_SIGNATURE")) and shutil.which(HYPRCTL) is not None


def lua(code: str, run=None) -> str:
    """Run `code` in the compositor and return what it returned, as text."""
    run = run or DEFAULT_RUN
    try:
        done = run([HYPRCTL, "repl", code], capture_output=True, text=True, timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired as exc:
        raise HyprTimeout(str(exc)) from exc
    except (OSError, subprocess.SubprocessError) as exc:  # not installed, or wedged
        raise HyprError(str(exc)) from exc
    out = (done.stdout or "").strip()
    if done.returncode != 0 or out.startswith("error:"):
        raise HyprError(out or (done.stderr or "").strip() or f"hyprctl exited {done.returncode}")
    return out


def _monitor_expr(index: int) -> str:
    """Lua naming the monitor to anchor to. -1 is the active one.

    X11's "primary monitor" has no Wayland equivalent; the monitor holding the
    focus is the one the owner is looking at, which is what -1 means here.
    """
    return "hl.get_active_monitor()" if index < 0 else f"hl.get_monitors()[{index + 1}]"


def _workarea_lua(index: int) -> str:
    # Hyprland reports a monitor's *pixel* size but positions windows in
    # logical coordinates, so a scaled output (1.25 on Omarchy's default laptop
    # profile) has to be divided down before the two can be compared.
    # `reserved` is already logical: it is what a bar with an exclusive zone
    # subtracts, and is zero for an overlay bar like the Omarchy shell's.
    return (
        f"local m = {_monitor_expr(index)} "
        "if not m then return 'none' end "
        "local r = m.reserved "
        "local l, t = math.floor(r.left), math.floor(r.top) "
        "return string.format('%d %d %d %d', math.floor(m.x) + l, math.floor(m.y) + t, "
        "math.floor(m.width / m.scale) - l - math.floor(r.right), "
        "math.floor(m.height / m.scale) - t - math.floor(r.bottom))"
    )


def parse_workarea(text: str) -> tuple[int, int, int, int]:
    """The four integers `_workarea_lua` prints, or a HyprError explaining."""
    parts = text.split()
    if len(parts) != 4 or not all(p.lstrip("-").isdigit() for p in parts):
        raise HyprError(f"unreadable monitor geometry: {text!r}")
    x, y, w, h = (int(p) for p in parts)
    if w <= 0 or h <= 0:
        raise HyprError(f"empty monitor work area: {text!r}")
    return x, y, w, h


def workarea(index: int = -1, run=None) -> tuple[int, int, int, int]:
    """(x, y, w, h) of a monitor's usable area, in Hyprland's logical pixels."""
    return parse_workarea(lua(_workarea_lua(index), run=run))


def _lua_title(title: str) -> str:
    """`title` as a Lua string literal, refusing anything that could escape it."""
    if not title.replace(" ", "").replace("-", "").isalnum():
        raise HyprError(f"refusing to match on the title {title!r}")
    return f"'{title}'"


def _find_lua(pid: int, title: str | None) -> str:
    # A local `find()` naming the window by pid and, when given, its title's
    # ending: the avatar's title gains the focused terminal's project in front
    # ("the composition : claude — the composition avatar") for ActivityWatch. The pid alone
    # stopped being enough once the notification stack became a window of its
    # own on Hyprland: the avatar and the stack share a
    # process, and `hl.get_window('pid:...')` answers with whichever it meets
    # first. The title is what tells them apart — never the title alone, or a
    # second avatar process would be matched.
    same_title = (f" and string.sub(c.title or '', -{len(title)}) == {_lua_title(title)}"
                  if title is not None else "")
    return (
        "local function find() for _, c in ipairs(hl.get_windows()) do "
        f"if c.pid == {pid}{same_title} then return c end end end "
    )


def _place_lua(
    pid: int, x: int, y: int, size: tuple[int, int] | None, title: str | None = None
) -> str:
    # One call carries the whole placement, so there is no half-placed window
    # to recover from — either the compositor has not mapped it yet ("pending")
    # or it comes back floating and pinned.
    #
    # `action = 'set'` does not mean "set" in Hyprland 0.56.2: `float` toggles,
    # so the second placement of a window — the one that grows the orb into the
    # dashboard — tiled it back into the layout and unpinned it with it, which
    # is a dashboard that opens *beside* the other windows instead of over
    # them. Hence the state guards: dispatch only what is not already true.
    # The handle is re-read after each one, since a window that has just
    # changed layout is not the object that was asked to change.
    resize = (
        f"hl.dispatch(hl.dsp.window.resize({{x = {size[0]}, y = {size[1]}, window = w}})) "
        if size
        else ""
    )
    return (
        _find_lua(pid, title)
        + "local w = find() "
        "if not w then return 'pending' end "
        # Hyprland pins no fullscreen window: F11's own fullscreen, left a beat
        # before the client's unfullscreen lands, is left here first.
        "if w.fullscreen == 2 then "
        "hl.dispatch(hl.dsp.window.fullscreen({mode = 'fullscreen', window = w})) "
        "w = find() end "
        "if not w.floating then "
        "hl.dispatch(hl.dsp.window.float({action = 'set', window = w})) "
        "w = find() end "
        "if not w.pinned then "
        "hl.dispatch(hl.dsp.window.pin({action = 'set', window = w})) "
        "w = find() end "
        "hl.dispatch(hl.dsp.window.set_prop({prop = 'noborder', value = true, window = w})) "
        "hl.dispatch(hl.dsp.window.set_prop({prop = 'norounding', value = true, window = w})) "
        f"{resize}"
        f"hl.dispatch(hl.dsp.window.move({{x = {x}, y = {y}, window = w}})) "
        "local a = find() "
        "return (a.floating and 'floating' or 'tiled') .. ' ' .. "
        "(a.pinned and 'pinned' or 'unpinned')"
    )


def place(
    pid: int,
    x: int,
    y: int,
    size: tuple[int, int] | None = None,
    title: str | None = None,
    run=None,
) -> bool:
    """Float, pin and move `pid`'s window titled `title` to (x, y); size it first.

    False means the compositor has not mapped the window yet — the normal
    answer for the first frames after the client shows it, and the caller's cue
    to try again rather than to give up.
    """
    answer = lua(_place_lua(pid, x, y, size, title), run=run)
    if answer == "pending":
        return False
    if answer != "floating pinned":
        raise HyprError(f"window placed but not as asked: {answer}")
    return True


def _unpin_lua(pid: int, title: str | None) -> str:
    # `pin` toggles like `float`: guarded on the state it leaves.
    return (
        _find_lua(pid, title)
        + "local w = find() "
        "if not w then return 'pending' end "
        "if w.pinned then hl.dispatch(hl.dsp.window.pin({action = 'set', window = w})) end "
        "return 'ok'"
    )


def unpin(pid: int, title: str | None = None, run=None) -> bool:
    """Unpin `pid`'s window titled `title`: Hyprland ignores a pinned window's
    fullscreen request, so F11 did nothing on the floating, pinned cockpit.
    False means the compositor has not mapped the window yet, as for `place`."""
    return lua(_unpin_lua(pid, title), run=run) != "pending"


def _geometry_lua(pid: int, title: str) -> str:
    return (
        _find_lua(pid, title)
        + "local w = find() if not w then return 'none' end "
        "return string.format('%d %d %d %d', math.floor(w.at.x), math.floor(w.at.y), "
        "math.floor(w.size.x), math.floor(w.size.y))"
    )


def geometry(pid: int, title: str, run=None) -> tuple[int, int, int, int] | None:
    """(x, y, w, h) of `pid`'s window titled `title`, or None before it maps.

    Asked of the compositor because a Wayland client is never told where its
    own window is; the same logical pixels `workarea` answers in.
    """
    answer = lua(_geometry_lua(pid, title), run=run)
    if answer == "none":
        return None
    return parse_workarea(answer)  # the same four integers


def _json(what: str, run=None):
    """`hyprctl -j <what>` parsed: the stable JSON surface, not the Lua one."""
    run = run or DEFAULT_RUN
    try:
        done = run([HYPRCTL, "-j", what], capture_output=True, text=True, timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired as exc:
        raise HyprTimeout(str(exc)) from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise HyprError(str(exc)) from exc
    if done.returncode != 0:
        raise HyprError((done.stderr or "").strip() or f"hyprctl exited {done.returncode}")
    try:
        return json.loads(done.stdout)
    except ValueError as exc:
        raise HyprError(f"unreadable hyprctl -j {what}: {exc}") from exc


def covering(clients: list, monitors: list, pid: int, title: str) -> tuple[int | None, set[int]]:
    """(the monitor `pid`'s `title` window is on, or None while it is unmapped;
    the monitors whose visible workspace another process holds fullscreen).

    A pinned window is drawn above everything, fullscreen included — KWin
    lowers a keep-above window under a fullscreen one, Hyprland does not — so
    the avatar has to step aside itself. Bit 2 of `fullscreen` is real
    fullscreen; bit 1 is maximize, which the avatar stays above. The window's
    own process is never counted: the cockpit's F11 is the avatar itself.
    """
    mine = next((c["monitor"] for c in clients
                 if c["pid"] == pid and c["title"].endswith(title)), None)
    held = {
        c["workspace"]["id"] for c in clients if c["pid"] != pid and c.get("fullscreen", 0) & 2
    }
    return mine, {m["id"] for m in monitors if m["activeWorkspace"]["id"] in held}


def fullscreen_state(pid: int, title: str, run=None) -> tuple[int | None, set[int]]:
    """`covering`, read live from the compositor."""
    return covering(_json("clients", run), _json("monitors", run), pid, title)


def fullscreen_over(clients: list, monitors: list, pid: int, monitor: int) -> list[str]:
    """Addresses of the windows `covering` counts against `monitor`."""
    shown = {m["activeWorkspace"]["id"] for m in monitors if m["id"] == monitor}
    return [
        c["address"] for c in clients
        if c["pid"] != pid and c.get("fullscreen", 0) & 2 and c["workspace"]["id"] in shown
    ]


def _leave_fullscreen_lua(addresses: list[str]) -> str:
    for address in addresses:
        if not re.fullmatch(r"0x[0-9a-f]+", address):
            raise HyprError(f"refusing to build a dispatch from {address!r}")
    wanted = ", ".join(f"['{a}'] = true" for a in addresses)
    # `fullscreen` toggles, like `float`: guarded on the state it leaves.
    return (
        f"local wanted = {{{wanted}}} "
        "for _, c in ipairs(hl.get_windows()) do "
        "if wanted[tostring(c.address)] and c.fullscreen == 2 then "
        "hl.dispatch(hl.dsp.window.fullscreen({mode = 'fullscreen', window = c})) end end "
        "return 'ok'"
    )


def leave_fullscreen(pid: int, monitor: int, run=None) -> None:
    """Take every other window out of fullscreen on `monitor`'s visible workspace.

    A click on a notification goes to what it came from, the cockpit or the
    sending app, and neither can be seen under a fullscreen window.
    """
    addresses = fullscreen_over(_json("clients", run), _json("monitors", run), pid, monitor)
    if addresses:
        lua(_leave_fullscreen_lua(addresses), run=run)


def _focus_lua(pids: list[int]) -> str:
    for pid in pids:
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1:
            raise HyprError(f"refusing to build a dispatch from {pid!r}")
    rank = ", ".join(f"[{pid}] = {i}" for i, pid in enumerate(pids))
    # shortcut: a process with several windows gets whichever Hyprland lists
    # first; ask the app (its default action) when that matters.
    return (
        f"local rank = {{{rank}}} local best, at = nil, math.huge "
        "for _, c in ipairs(hl.get_windows()) do local r = rank[c.pid] "
        "if r and r < at then best, at = c, r end end "
        "if not best then return 'none' end "
        "hl.dispatch(hl.dsp.focus({window = best})) return 'focused'"
    )


def focus_nearest(pids: list[int], run=None) -> bool:
    """Focus the window of the nearest process in `pids` (a notification's
    sender and its ancestors, nearest first); False when none owns one."""
    return bool(pids) and lua(_focus_lua(pids), run=run) == "focused"


# The events after which what is fullscreen on a monitor's visible workspace
# can have changed. `fullscreen` alone misses a switch onto a workspace that
# was fullscreen all along, and a fullscreen window closing or moving away.
FULLSCREEN_EVENTS = frozenset({
    "fullscreen", "workspace", "workspacev2", "focusedmon", "focusedmonv2",
    "closewindow", "movewindow", "movewindowv2", "openwindow",
})


def events(env: dict[str, str] | None = None):
    """Yield each event name from Hyprland's event socket, blocking; ends
    when the compositor closes it."""
    env = os.environ if env is None else env
    path = os.path.join(
        env.get("XDG_RUNTIME_DIR", ""), "hypr", env["HYPRLAND_INSTANCE_SIGNATURE"], ".socket2.sock"
    )
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.connect(path)
        for line in sock.makefile("r", encoding="utf-8", errors="replace"):
            yield line.split(">>", 1)[0]


def _popup_rule_lua(*titles: str) -> str:
    either = " .. '|' .. ".join(_lua_title(t) for t in titles)
    return (
        "hl.window_rule({name = 'hai-popup', "
        f"match = {{title = '^(' .. {either} .. ')$'}}, "
        "float = true, pin = true, no_initial_focus = true}) return 'ok'"
    )


def popup_rule(*titles: str, run=None) -> None:
    """Map every window titled one of `titles` floating, pinned and unfocused.

    A rule, so it holds from the first frame: a window floated by dispatch
    after it maps spends that frame tiled, and every notification would shove
    the owner's tiled windows aside and back. Static rules only see the title
    the window maps with, so every title the window can map with is named.
    """
    lua(_popup_rule_lua(*titles), run=run)


def _no_blur_lua(window_class: str) -> str:
    return (
        f"hl.window_rule({{match = {{class = '{window_class}'}}, no_blur = true}}) return 'ok'"
    )


def no_blur(window_class: str, run=None) -> None:
    """Opt every window of `window_class` out of the compositor's backdrop blur.

    A transparent window is not transparent under a blur: Hyprland fills the
    see-through pixels with a blurred, brightened copy of whatever is behind,
    and at Omarchy's settings (size 8, passes 3, brightness 1.4) that is a flat
    milky slab — which is what made a 320x320 avatar read as a big grey square
    with an orb in it rather than an orb floating on the desktop.

    A rule, not `set_prop`: `set_prop` accepts any `prop` name without
    complaint, including names that do nothing, and neither 'noblur' nor
    'no_blur' has any effect through it. Only fields Hyprland recognises may
    go in the rule — one it rejects takes the whole rule down silently, which
    is why this sets `no_blur` alone.
    """
    if not window_class.replace("-", "").replace("_", "").replace(".", "").isalnum():
        raise HyprError(f"refusing to build a rule from {window_class!r}")
    lua(_no_blur_lua(window_class), run=run)


def _no_initial_focus_lua(window_class: str) -> str:
    return (
        f"hl.window_rule({{match = {{class = '{window_class}'}}, no_initial_focus = true}}) "
        "return 'ok'"
    )


def no_initial_focus(window_class: str, run=None) -> None:
    """Map every window of `window_class` without taking focus.

    Omarchy sets `misc:on_focus_under_fullscreen = 1`: a window that takes
    focus on a workspace held fullscreen takes the fullscreen over. Started
    while a video played fullscreen, the avatar mapped focused and filled the
    screen, and a fullscreen window cannot be pinned. Its own rule, apart from
    `no_blur`, for the same reason that one carries a single field.
    """
    if not window_class.replace("-", "").replace("_", "").replace(".", "").isalnum():
        raise HyprError(f"refusing to build a rule from {window_class!r}")
    lua(_no_initial_focus_lua(window_class), run=run)


def _bind_lua(keys: str, command: str, description: str) -> str:
    return (
        f"hl.unbind('{keys}') "
        f"hl.bind('{keys}', hl.dsp.exec_cmd('{command}'), {{description = '{description}'}}) "
        "return 'ok'"
    )


def bind(keys: str, command: str, description: str, run=None) -> None:
    """Make `keys` run `command` from anywhere on the desktop.

    A page hears a key only while its window has focus, so a key meant to work
    with something else in front has to be the compositor's. Unbound first:
    this is asked on every start of the window, and the same key bound twice
    runs the command twice on one press.

    `command` is one path and nothing else. `exec_cmd` hands it to a shell, so
    a path with a space in it would need quoting this does not do, and is
    refused rather than run as two words.
    """
    plain = keys.replace(" ", "").replace("+", "").replace("_", "")
    path = command.replace("/", "").replace("-", "").replace("_", "").replace(".", "")
    words = description.replace(" ", "")
    if not (plain.isalnum() and path.isalnum() and words.isalnum()):
        raise HyprError(f"refusing to build a binding from {keys!r} and {command!r}")
    lua(_bind_lua(keys, command, description), run=run)


def _self_check() -> None:
    assert parse_workarea("0 40 1536 824") == (0, 40, 1536, 824)
    for bad in ("none", "", "0 0 1536", "0 0 0 864", "a b c d"):
        try:
            parse_workarea(bad)
        except HyprError:
            pass
        else:  # pragma: no cover - only reached when the guard regresses
            raise AssertionError(f"parse_workarea accepted {bad!r}")
    # The generated Lua must name the window by pid, never by title: two
    # avatar windows would otherwise fight over one placement.
    assert "c.pid == 4242 then" in _place_lua(4242, 10, 20, None)
    toast = _place_lua(4242, 10, 20, None, "HAI OS toast")
    assert "c.pid == 4242 and string.sub(c.title or '', -12) == 'HAI OS toast'" in toast
    assert "resize" not in _place_lua(4242, 10, 20, None)
    # Both layout dispatches are guarded on the state they mean to reach —
    # unguarded, each one toggles, and the second placement undoes the first.
    for dispatch in ("float", "pin"):
        assert f"if not w.{'floating' if dispatch == 'float' else 'pinned'} then " \
            f"hl.dispatch(hl.dsp.window.{dispatch}(" in _place_lua(4242, 10, 20, None)
    assert "x = 320, y = 320" in _place_lua(4242, 10, 20, (320, 320))
    assert "hl.get_active_monitor()" in _workarea_lua(-1)
    assert "hl.get_monitors()[2]" in _workarea_lua(1)
    assert "no_blur = true" in _no_blur_lua("hai-window")
    print("ok hypr self-check")


if __name__ == "__main__":
    _self_check()
    if active():
        print(f"live: work area {workarea()}")
    else:
        print("no Hyprland in this session — live probe skipped")
