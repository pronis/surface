"""The old `hai*` page globals alias the `pronis*` ones for one release (rename plan F9c)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[1] / "cockpit" / "legacy-names.js"


def run(script: str) -> str:
    done = subprocess.run(
        ["node", "-e", f"globalThis.window = globalThis; {SOURCE.read_text()}\n{script}"],
        capture_output=True, text=True, check=True)
    return done.stdout.strip()


pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")


def test_an_old_name_reads_the_object_the_new_name_holds():
    assert run('window.pronisStore = {a: 1}; console.log(window.haiStore === window.pronisStore)') == "true"


def test_an_old_assignment_lands_on_the_new_name():
    # texting's chat bridge: `window.pronisChat = window.haiChat = {...}`
    out = run('const o = {x: 1}; window.pronisChat = window.haiChat = o; '
              'console.log(window.pronisChat === o, window.haiChat === o)')
    assert out == "true true"


def test_the_layout_global_is_aliased_with_its_capital():
    assert run('window.CockpitLayout = {doc: 1}; console.log(window.HaiLayout.doc)') == "1"


def test_a_value_set_by_an_older_window_before_the_page_is_carried_over():
    out = subprocess.run(
        ["node", "-e", f"globalThis.window = globalThis; window.haiToken = 't0k'; {SOURCE.read_text()}\n"
         "console.log(window.pronisToken, window.haiToken)"], capture_output=True, text=True, check=True)
    assert out.stdout.split() == ["t0k", "t0k"]
