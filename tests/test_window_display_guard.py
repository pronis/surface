"""The window checks refuse the owner's real display.

They drive input with xdotool, so run outside xvfb-run they move the owner's
own mouse and keyboard (2026-10-12: a bare cinnycheck run, now the messages addon's, made Xwayland ask
for remote control, and the owner granted it).
"""

import os
import pathlib
import subprocess
import sys

import pytest

WINDOW = pathlib.Path(__file__).resolve().parents[1] / "window"
CHECKS = ["selftest.py", "keepcheck.py", "focuscheck.py", "termcheck.py"]


@pytest.mark.parametrize("check", CHECKS)
def test_refuses_the_real_display(check):
    env = {k: v for k, v in os.environ.items() if k != "XAUTHORITY"}
    # A display that does not exist: should the guard ever fail, nothing real gets driven.
    env.update(DISPLAY=":4242", WAYLAND_DISPLAY="", XAUTHORITY="/run/user/1000/xauth_owner")
    env["PYTHONPATH"] = str(WINDOW.parent / "src")
    out = subprocess.run(
        [sys.executable, str(WINDOW / check)],
        cwd=WINDOW, env=env, capture_output=True, text=True, timeout=30,
    )
    assert out.returncode != 0
    assert "refusing to run on a real display" in out.stderr, out.stderr[-500:]
