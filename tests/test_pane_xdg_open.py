"""A link opened from a cockpit tab reaches the browser though the tab has no display.

Claude Code runs `xdg-open <url>` in its tab for a clicked link; without a display that failed
with "couldn't open your browser". `systemd-run` and `xdg-open` are fakes on a private PATH: no
test opens anything on the desktop.
"""

from __future__ import annotations

import shutil
import subprocess

import pytest

from surface.terminals import clipboard

URL = "https://example.org/a?q=1&r=two words"


@pytest.fixture
def opened(tmp_path):
    """Run `xdg-open` as a tab's PATH finds it, answering its exit code and what `systemd-run` was given."""
    got = tmp_path / "got"
    fake = tmp_path / "systemd-run"

    def run(*args: str, code: int = 0, **env: str) -> tuple[int, list[str]]:
        fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{got}"\nexit {code}\n')
        fake.chmod(0o755)
        path = f"{clipboard.SHIM_DIR}:{tmp_path}:/usr/bin:/bin"
        found = shutil.which("xdg-open", path=path)
        assert found == str(clipboard.SHIM_DIR / "xdg-open"), found
        done = subprocess.run([found, *args], env={"PATH": path, **env}, capture_output=True, timeout=10, check=False)
        return done.returncode, got.read_text().splitlines() if got.exists() else []

    return run


def test_a_link_goes_to_the_desktop_session_whole(opened):
    code, argv = opened(URL)
    assert code == 0
    assert argv[0] == "--user" and argv[-2:] == ["xdg-open", URL], argv


def test_a_browser_it_starts_outlives_it_and_a_relative_file_is_found(opened):
    _, argv = opened("notes.html")
    assert "KillMode=process" in argv and "--same-dir" in argv, argv


def test_a_refusal_is_not_reported_as_opened(opened):
    assert opened(URL, code=1)[0] == 1


def test_an_agents_own_command_still_reaches_no_desktop(opened):
    """The desktop gate marks an agent's commands by setting the display to nothing; `--version` opens nothing."""
    _, argv = opened("--version", DISPLAY="", WAYLAND_DISPLAY="agents-have-no-desktop")
    assert argv == []
