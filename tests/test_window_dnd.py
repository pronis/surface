"""Do not disturb mutes Cinny's own new-message sound (`window/messages.py` `watch_dnd`).

Cinny plays that sound from an <audio> in its page, so the gateway's quiet flag never
reached it: it chimed over a film with do not disturb on (2026-11-16). The window's
modules need gi, which the venv lacks, so the check runs under the system python the
window runs under, and skips on a box without WebKit2GTK.
"""

import json
import os
import pathlib
import shutil
import subprocess

import pytest

WINDOW = pathlib.Path(__file__).resolve().parents[1] / "window"

SCRIPT = r"""
import json, os, sys, types
import gi
gi.require_version("Gdk", "3.0"); gi.require_version("Gtk", "3.0"); gi.require_version("WebKit2", "4.1")
from gi.repository import GLib
import messages

class View:
    muted = None
    def set_is_muted(self, on): self.muted = on

state = types.SimpleNamespace(args=types.SimpleNamespace(mute=False), ui={}, cinny={"views": {}})
context = types.SimpleNamespace(connect=lambda *_: None)  # the constructor hooks downloads on it
m = messages.Messages(None, state, context, None)
early = View(); state.cinny["views"]["a"] = early
path = os.environ["PRONIS_DND_FILE"]
seen = []

def settle(want):
    ctx = GLib.MainContext.default()
    deadline = GLib.get_monotonic_time() + 5_000_000
    while early.muted is not want and GLib.get_monotonic_time() < deadline:
        ctx.iteration(False)
    return early.muted

m.watch_dnd()
seen.append(early.muted)                      # no file yet: off
for on in (True, False):
    tmp = path + ".tmp"
    open(tmp, "w").write(json.dumps({"on": on})); os.replace(tmp, path)  # as dnd.write does
    seen.append(settle(on))
open(path, "w").write("{half")                # corrupt: silent, never read as off
seen.append(settle(True))
print(json.dumps({"seen": seen, "quiet": state.cinny["quiet"]}))
"""


def test_do_not_disturb_mutes_and_unmutes_every_cinny_view(tmp_path):
    python = shutil.which("python3", path="/usr/bin")
    if not python or subprocess.run([python, "-c", "import gi; gi.require_version('WebKit2', '4.1')"],
                                    capture_output=True).returncode:
        pytest.skip("no system gi with WebKit2GTK 4.1")
    env = {**os.environ, "PRONIS_DND_FILE": str(tmp_path / "dnd.json"), "PYTHONPATH": str(WINDOW)}
    out = subprocess.run([python, "-c", SCRIPT], capture_output=True, text=True, env=env,
                         cwd=WINDOW, timeout=60)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout.strip().splitlines()[-1]) == {
        "seen": [False, True, False, True], "quiet": True}
