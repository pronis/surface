"""KWin focus for a notification's app: the KDE twin of `hypr.focus_nearest`.

On Wayland an app raises its own window only with an xdg-activation token, which
a notification server hands it in the spec's `ActivationToken` signal before
`ActionInvoked`. Ours cannot mint one: the gateway has no surface and this window
is an XWayland client, so a click invokes Thunderbird's action, Thunderbird opens
the mail, and KWin's focus-stealing prevention keeps its window behind. The
compositor itself is not bound by that rule, so a KWin script, loaded over
D-Bus (`org.kde.KWin /Scripting`), activates the window instead.

A KWin script cannot answer its caller, so `focus_nearest` cannot say whether a
window was found; callers use it only for an app that took the click, which is
running and so has one.

stdlib only (`gdbus`, which ships with GLib), no `gi`, so the module is importable
and testable without a display, like `hypr.py`. `window/kwinfocuscheck.sh` runs it
against a real KWin.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from collections.abc import Mapping

GDBUS = "gdbus"
# Patched by the tests; the same seam as `hypr.DEFAULT_RUN`.
DEFAULT_RUN = subprocess.run
TIMEOUT_S = 3.0
PLUGIN = "hai-focus"


class KWinError(RuntimeError):
    """KWin could not be reached over the session bus, or refused the script."""


def active(env: Mapping[str, str] | None = None) -> bool:
    """True in a Plasma session, where org.kde.KWin answers on the session bus."""
    env = os.environ if env is None else env
    desktops = env.get("XDG_CURRENT_DESKTOP", "").split(":")
    return "KDE" in desktops and shutil.which(GDBUS) is not None


def _focus_js(pids: list[int]) -> str:
    for pid in pids:
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1:
            raise KWinError(f"refusing to build a script from {pid!r}")
    rank = ", ".join(f"{pid}: {i}" for i, pid in enumerate(pids))
    # shortcut: a process with several windows gets whichever KWin lists first,
    # as on Hyprland. normalWindow leaves out panels, the desktop and popups.
    return (
        f"const rank = {{{rank}}}; let best = null, at = Infinity;\n"
        "for (const w of workspace.windowList()) {\n"
        "  const r = rank[w.pid];\n"
        "  if (w.normalWindow && r !== undefined && r < at) { best = w; at = r; }\n"
        "}\n"
        "if (best) { best.minimized = false; workspace.activeWindow = best; }\n"
    )


def _call(run, path: str, method: str, *args: str) -> str:
    try:
        done = run(
            [GDBUS, "call", "--session", "--dest", "org.kde.KWin", "--object-path", path,
             "--method", method, *args],
            capture_output=True, text=True, timeout=TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        raise KWinError(str(exc)) from exc
    if done.returncode != 0:
        raise KWinError((done.stderr or "").strip() or f"gdbus exited {done.returncode}")
    return (done.stdout or "").strip()


def focus_nearest(pids: list[int], run=None, script_dir: str | None = None) -> None:
    """Activate the normal window of the nearest process in `pids` (a notification's
    sender and its ancestors, nearest first), if KWin lists one."""
    if not pids:
        return
    run = run or DEFAULT_RUN
    code = _focus_js(pids)
    folder = script_dir or os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
    path = os.path.join(folder, "hai-window-focus.js")
    # KWin reads the file after `run` returns, so it stays; written whole, then renamed.
    with tempfile.NamedTemporaryFile("w", dir=folder, delete=False, suffix=".js") as out:
        out.write(code)
    os.replace(out.name, path)
    # The last call's script is still loaded under the name: loadScript refuses a
    # loaded name with -1, and unloading it right after `run` could beat its run.
    _call(run, "/Scripting", "org.kde.kwin.Scripting.unloadScript", PLUGIN)
    reply = _call(run, "/Scripting", "org.kde.kwin.Scripting.loadScript", path, PLUGIN)
    number = reply.strip("(),").split(",")[0].strip()
    if not number.lstrip("-").isdigit() or int(number) < 0:
        raise KWinError(f"KWin did not load the focus script: {reply}")
    _call(run, f"/Scripting/Script{number}", "org.kde.kwin.Script.run")

