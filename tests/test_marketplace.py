"""The marketplace's wire: the Addons tab's subprocess seam onto hai-os's addons.py.

What enabling does belongs to `machine/addons/` and its own suite; here only the pipe is
under test, through a stand-in script on `HAI_ADDONS_CLI` (the way test_setup.py fakes the
companions CLI), so this runs with no hai-os beside it.
"""

from __future__ import annotations

import asyncio
import json
import sys

import pytest

from hai_surface import marketplace, setup
from hai_surface.gateway import COCKPIT_ONLY, HANDLERS

# Copied from `addons.py`'s real output: a row per catalogue addon.
ROWS = {"addons": [
    {"id": "prospects", "name": "Events and news", "description": "Finds events and news worth your day.",
     "default": False, "enabled": False, "installed": False, "slots": ["background", "surface"],
     "tier": "supported", "error": None},
    {"id": "research", "name": "Research", "description": None, "default": True, "enabled": True,
     "installed": True, "slots": ["knowledge"], "tier": "community", "error": None},
]}

# A stand-in that logs its argv and mimics addons.py: a refusal prints {"error"} on stdout, exit 2.
FAKE = f"""
import json, sys
with open(sys.argv[1], "a") as log:
    log.write(json.dumps(sys.argv[2:]) + "\\n")
if sys.argv[2:3] == ["enable"] and sys.argv[3:4] == ["refused"]:
    print(json.dumps({{"error": "refused requires addon(s) not enabled: base"}}))
    sys.exit(2)
print(json.dumps({ROWS!r}))
"""


@pytest.fixture
def fake(tmp_path, monkeypatch):
    script, log = tmp_path / "addons.py", tmp_path / "calls"
    script.write_text(FAKE)
    monkeypatch.setenv("HAI_ADDONS_CLI", f"{sys.executable} {script} {log}")
    return lambda: [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def test_default_command_points_at_hai_os_beside_this_repo(monkeypatch):
    monkeypatch.delenv("HAI_ADDONS_CLI", raising=False)
    argv = setup.command(env="HAI_ADDONS_CLI", default=marketplace.ADDONS_COMMAND)
    assert argv[0].endswith("/machine/addons/addons.py")


def test_read_is_the_cli_s_rows(fake):
    state = asyncio.run(marketplace.read())
    assert state == ROWS and fake() == [[]]


@pytest.mark.parametrize("action, ids", [
    ("enable", ["--help"]), ("enable", ["Prospects"]), ("enable", ["a b"]), ("enable", ["x" * 42]),
    ("enable", []), ("enable", ["a", "b"]), ("switch", ["a"]), ("disable", "a"), ("disable", [3]),
    ("dismiss", []), ("dismiss", ["a"] * 17), ("dismiss", ["--help"]), ("dismiss", "a"),
    ("contributions", []), ("apply", []), ("clone", []), ("enable; rm", ["a"]), (None, ["a"]),
])
def test_a_bad_action_or_id_is_refused_before_any_subprocess(fake, action, ids):
    with pytest.raises(setup.SetupError):
        asyncio.run(marketplace.change(action, ids))
    assert fake() == []


@pytest.mark.parametrize("action, ids", [
    ("enable", ["prospects"]), ("disable", ["prospects"]), ("switch", ["research", "prospects"])])
def test_a_change_passes_the_ids_as_argv_and_answers_with_the_rows(fake, action, ids):
    state = asyncio.run(marketplace.change(action, ids))
    assert fake()[0] == [action, *ids]
    assert state["addons"] == ROWS["addons"] and state["changed"] == {"action": action, "ids": ids}
    assert "error" not in state


def test_a_dismiss_passes_every_id_and_changes_nothing_that_runs(fake):
    state = asyncio.run(marketplace.change("dismiss", ["prospects", "research"]))
    assert fake()[0] == ["dismiss", "prospects", "research"]
    assert state["addons"] == ROWS["addons"] and state["dismissed"] == ["prospects", "research"]
    assert "changed" not in state and "error" not in state, "a dismiss must not start the apply terminal"


def test_a_refusal_comes_back_beside_the_rows(fake):
    state = asyncio.run(marketplace.change("enable", ["refused"]))
    assert state["error"] == "refused requires addon(s) not enabled: base"
    assert state["addons"] == ROWS["addons"] and "changed" not in state


def test_change_is_cockpit_only_and_read_is_not():
    assert HANDLERS["addons.change"].principal == COCKPIT_ONLY
    assert HANDLERS["addons"].principal != COCKPIT_ONLY


def test_the_cockpit_serves_and_imports_the_marketplace_modules():
    """The selftest server is a fixed whitelist: a module missing from it 404s in the gate's browser."""
    from pathlib import Path
    cockpit = Path(__file__).resolve().parent.parent / "cockpit"
    served = (cockpit / "selftest.py").read_text(encoding="utf-8")
    app = (cockpit / "app.js").read_text(encoding="utf-8")
    for module in ("marketplace.js", "companions.js"):
        assert f'"/{module}": "{module}"' in served
    assert 'from "./marketplace.js"' in app
    assert 'data-surface="marketplace"' in (cockpit / "index.html").read_text(encoding="utf-8")


def test_the_intro_opens_once_per_box_however_many_ask(tmp_path):
    marker = tmp_path / "config/hai/marketplace-intro"
    answers = [asyncio.run(marketplace.claim_intro(marker)) for _ in range(3)]
    assert answers == [{"open": True}, {"open": False}, {"open": False}]
    assert marker.is_file() and [p.name for p in marker.parent.iterdir()] == ["marketplace-intro"], "no temp file left"


def test_the_intro_marker_lives_under_the_config_dir_unless_redirected(monkeypatch, tmp_path):
    monkeypatch.delenv("HAI_MARKETPLACE_INTRO_FILE", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert marketplace.intro_marker() == tmp_path / ".config/hai/marketplace-intro"


def test_the_intro_is_cockpit_only():
    assert HANDLERS["marketplace.intro"].principal == COCKPIT_ONLY
