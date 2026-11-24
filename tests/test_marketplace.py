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
    monkeypatch.setenv("HAI_MARKETPLACE_LOG_DIR", str(tmp_path / "logs"))
    for kind in marketplace._RUNS:
        monkeypatch.setitem(marketplace._RUNS, kind, {"state": "idle", "error": None, "again": False})
    return lambda: [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def test_default_command_points_at_hai_os_beside_this_repo(monkeypatch):
    monkeypatch.delenv("HAI_ADDONS_CLI", raising=False)
    argv = setup.command(env="HAI_ADDONS_CLI", default=marketplace.ADDONS_COMMAND)
    assert argv[0].endswith("/machine/addons/addons.py")


def test_read_is_the_cli_s_rows(fake):
    state = asyncio.run(marketplace.read())
    assert state == {**ROWS, "run": {k: {"state": "idle", "error": None} for k in ("addons", "companions")}} and fake() == [[]]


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
def test_a_change_passes_the_ids_as_argv_and_answers_with_the_rows(fake, monkeypatch, action, ids):
    # The fake clone and apply could both end inside change()'s closing read on a loaded box
    # (the gate saw "done", 2026-11-24): the run is held open, so only change() is timed.
    monkeypatch.setattr(marketplace, "_run", lambda kind: asyncio.sleep(3600))
    state = asyncio.run(marketplace.change(action, ids))
    assert fake()[0] == [action, *ids]
    assert state["addons"] == ROWS["addons"] and state["changed"] == {"action": action, "ids": ids}
    assert "error" not in state
    assert state["run"]["addons"]["state"] == "running", "the apply starts in the background, not in a terminal"


def _change_and_wait(action, ids, poll=None):
    async def go():
        state = await marketplace.change(action, ids)
        for _ in range(100):
            if marketplace.run_state("addons")["state"] != "running":
                break
            await asyncio.sleep(0.05)
        return state
    return asyncio.run(go())


def test_the_apply_runs_clone_then_apply_and_keeps_its_output(fake, tmp_path):
    _change_and_wait("enable", ["prospects"])
    calls = fake()
    assert calls[0] == ["enable", "prospects"]
    assert [c for c in calls if c in (["clone"], ["apply"])] == [["clone"], ["apply"]]
    assert marketplace.run_state("addons") == {"state": "done", "error": None}
    log = asyncio.run(marketplace.run("addons", True))["run"]["addons"]["log"]
    assert log.startswith("$ clone\n") and "$ apply\n" in log


def test_a_failed_apply_step_is_reported_with_its_log(fake, monkeypatch, tmp_path):
    script = tmp_path / "bad.py"
    script.write_text("import sys\nprint('boom') if sys.argv[1:] == ['apply'] else print('{\"addons\": []}')\n"
                      "sys.exit(3 if sys.argv[1:] == ['apply'] else 0)\n")
    monkeypatch.setenv("HAI_ADDONS_CLI", f"{sys.executable} {script}")
    _change_and_wait("enable", ["prospects"])
    assert marketplace.run_state("addons") == {"state": "failed", "error": "apply exited 3"}
    assert "boom" in asyncio.run(marketplace.run("addons", True))["run"]["addons"]["log"]


def test_a_change_during_a_run_asks_for_one_more_run_not_a_second_one(fake):
    async def go():
        marketplace.start_run("addons")
        marketplace.start_run("addons")
        assert marketplace._RUNS["addons"]["again"] is True
        while marketplace.run_state("addons")["state"] == "running":
            await asyncio.sleep(0.05)
    asyncio.run(go())
    assert [c for c in fake() if c in (["clone"], ["apply"])] == [["clone"], ["apply"]] * 2


def test_a_doc_is_the_declared_file_by_exact_id_never_a_client_path(fake, monkeypatch, tmp_path):
    page = tmp_path / "money.md"
    page.write_text("# Money\n\nPlain words.\n")
    script = tmp_path / "docs.py"
    script.write_text(f"import json, sys\nprint(json.dumps({{'money': {str(page)!r}}} if sys.argv[1:] == ['docs'] else {{}}))\n")
    monkeypatch.setenv("HAI_ADDONS_CLI", f"{sys.executable} {script}")
    got = asyncio.run(marketplace.doc("money"))
    assert got["id"] == "addon:money" and got["title"] == "Money" and got["text"].startswith("# Money")
    assert got["editable"] is False and got["kind"] == "markdown"
    for bad in ("../money", "/etc/passwd", "", None, 3, "other"):
        with pytest.raises(setup.SetupError):
            asyncio.run(marketplace.doc(bad))


def test_doc_is_open_to_any_principal_and_run_is_cockpit_only():
    assert HANDLERS["addons.doc"].principal != COCKPIT_ONLY
    assert HANDLERS["addons.run"].principal == COCKPIT_ONLY


def test_a_dismiss_passes_every_id_and_changes_nothing_that_runs(fake):
    state = asyncio.run(marketplace.change("dismiss", ["prospects", "research"]))
    assert fake()[0] == ["dismiss", "prospects", "research"]
    assert state["addons"] == ROWS["addons"] and state["dismissed"] == ["prospects", "research"]
    assert "changed" not in state and "error" not in state, "a dismiss must not start the apply"
    assert state["run"]["addons"]["state"] == "idle"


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


def test_switching_through_the_gateway_path_grows_and_restores_the_real_contributions(tmp_path, monkeypatch):
    """The real `addons.py` under a throwaway HOME and catalogue: `change` enable stores the choice and the
    contributions grow, disable returns them byte for byte. The apply that follows is a separate run
    (covered above), so it is stubbed here: it would link units and start services."""
    home, repos = tmp_path / "home", tmp_path / "repos"
    addon = repos / "hai-demo"
    addon.mkdir(parents=True)
    (addon / "p.js").write_text("")
    (addon / "hai-addon.toml").write_text(
        'id = "demo"\ncore_api = 1\nname = "Demo"\nslots = ["surface"]\ntier = "supported"\n'
        '[[panels]]\nid = "demo"\ncategory = "x"\njs = "p.js"\n')
    catalogue = tmp_path / "catalogue.toml"
    catalogue.write_text('[addons.demo]\nrepo = "https://x/demo.git"\ncommit = ""\ndir = "hai-demo"\ndefault = false\n')
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("HAI_ADDONS_CATALOGUE", str(catalogue))
    monkeypatch.setenv("HAI_REPOS", str(repos))
    cli = [sys.executable, str(marketplace.Path(__file__).resolve().parents[2] / "machine/addons/addons.py")]
    monkeypatch.setenv("HAI_ADDONS_CLI", " ".join(cli))
    monkeypatch.setattr(marketplace, "start_run", lambda kind: None)

    async def contributions() -> str:
        proc = await asyncio.create_subprocess_exec(*cli, "contributions", stdout=asyncio.subprocess.PIPE)
        return (await proc.communicate())[0].decode()

    async def go():
        before = await contributions()
        on = await marketplace.change("enable", ["demo"])
        grown = await contributions()
        off = await marketplace.change("disable", ["demo"])
        return before, on, grown, off, await contributions()

    before, on, grown, off, after = asyncio.run(go())
    assert [r["enabled"] for r in on["addons"]] == [True] and on["changed"] == {"action": "enable", "ids": ["demo"]}
    assert grown != before and json.loads(grown)["panels"][0]["addon"] == "demo"
    assert [r["enabled"] for r in off["addons"]] == [False]
    assert after == before, "disabling returns the contributions byte for byte"
    assert (home / ".config/hai/addons").exists() and not (tmp_path / "x").exists()
