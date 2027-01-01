"""The marketplace's wire: the Addons tab's subprocess seam onto the composition's addons.py.

What enabling does belongs to `machine/addons/` and its own suite; here only the pipe is
under test, through a stand-in script on `PRONIS_ADDONS_CLI` (the way test_setup.py fakes the
companions CLI), so this runs with no composition beside it.
"""

from __future__ import annotations

import asyncio
import fcntl
import json
import sys

import pytest

from surface import marketplace, setup
from surface.gateway import COCKPIT_ONLY, HANDLERS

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
    monkeypatch.setenv("PRONIS_ADDONS_CLI", f"{sys.executable} {script} {log}")
    monkeypatch.setenv("PRONIS_MARKETPLACE_LOG_DIR", str(tmp_path / "logs"))
    for kind in marketplace._RUNS:
        monkeypatch.setitem(marketplace._RUNS, kind, {"state": "idle", "error": None, "again": False})
    monkeypatch.setitem(marketplace._RUNS["companions"], "queue", [])
    monkeypatch.setitem(marketplace._RUNS["companions"], "current", None)
    monkeypatch.setitem(marketplace._RUNS["companions"], "failed", {})
    monkeypatch.setitem(marketplace._RUNS["companions"], "waiting", False)
    monkeypatch.setenv("PRONIS_COMPANIONS_LOCK", str(tmp_path / "state/companions.lock"))
    monkeypatch.setattr(marketplace, "LOCK_POLL_S", 0.05)
    return lambda: [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def test_a_test_that_names_no_installer_starts_none_of_this_box(tmp_path):
    """Ticking an app starts companions.sh on the gateway: the test of who may tick one ran the real installer."""
    (_, argv), = marketplace._steps("companions")
    assert not argv[0].endswith("companions.sh")
    assert marketplace.log_path("companions").is_relative_to(tmp_path) and marketplace.lock_path().is_relative_to(tmp_path)


def test_default_command_points_at_pronis_beside_this_repo(monkeypatch):
    monkeypatch.delenv("PRONIS_ADDONS_CLI", raising=False)
    argv = setup.command(env="PRONIS_ADDONS_CLI", default=marketplace.ADDONS_COMMAND)
    assert argv[0].endswith("/machine/addons/addons.py")


def test_read_is_the_cli_s_rows(fake):
    state = asyncio.run(marketplace.read())
    idle = {"state": "idle", "error": None}
    assert state == {**ROWS, "run": {"addons": idle, "companions": {**idle, "current": None, "queue": [], "failed": {}, "waiting": False}}} and fake() == [[]]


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
    monkeypatch.setenv("PRONIS_ADDONS_CLI", f"{sys.executable} {script}")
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
    monkeypatch.setenv("PRONIS_ADDONS_CLI", f"{sys.executable} {script}")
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


def test_switching_through_the_gateway_path_grows_and_restores_the_real_contributions(tmp_path, monkeypatch):
    """The real `addons.py` under a throwaway HOME and catalogue: `change` enable stores the choice and the
    contributions grow, disable returns them byte for byte. The apply that follows is a separate run
    (covered above), so it is stubbed here: it would link units and start services."""
    home, repos = tmp_path / "home", tmp_path / "repos"
    (home / ".config/pronis").mkdir(parents=True)  # setup makes it before anything is switched on
    addon = repos / "hai-demo"
    addon.mkdir(parents=True)
    (addon / "p.js").write_text("")
    (addon / "addon.toml").write_text(
        'id = "demo"\ncore_api = 1\nname = "Demo"\nslots = ["surface"]\ntier = "supported"\n'
        '[[panels]]\nid = "demo"\ncategory = "x"\njs = "p.js"\n')
    catalogue = tmp_path / "catalogue.toml"
    catalogue.write_text('[addons.demo]\nrepo = "https://x/demo.git"\ncommit = ""\ndir = "hai-demo"\ndefault = false\n')
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PRONIS_ADDONS_CATALOGUE", str(catalogue))
    monkeypatch.setenv("PRONIS_REPOS", str(repos))
    cli = [sys.executable, str(marketplace.Path(__file__).resolve().parents[2] / "machine/addons/addons.py")]
    monkeypatch.setenv("PRONIS_ADDONS_CLI", " ".join(cli))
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
    assert (home / ".config/pronis/addons").exists() and not (tmp_path / "x").exists()


# ---- companions.install: one app's install queued on the companions run -----------------

#: companions.py's stand-in: `read` lists two apps, every call is logged; `add` prints the rows too.
COMPANIONS_CLI = """
import json, sys
with open(sys.argv[1], "a") as log:
    log.write(json.dumps(sys.argv[2:]) + "\\n")
print(json.dumps({"companions": [{"id": "obsidian"}, {"id": "signal-desktop"}]}))
"""


@pytest.fixture
def companions(fake, tmp_path, monkeypatch):
    """(cli calls, script calls): a stand-in companions.py and a slow companions.sh that records overlap."""
    cli, calls = tmp_path / "companions.py", tmp_path / "cli-calls"
    cli.write_text(COMPANIONS_CLI)
    sh, ran = tmp_path / "companions.sh", tmp_path / "sh-calls"
    sh.write_text(f"""#!/bin/bash
echo "start $* held=$PRONIS_COMPANIONS_LOCK_HELD" >> {ran}
printf '%s\\t%s\\t%s\\t%s\\n' "$2" download {tmp_path}/part 100 > "$PRONIS_COMPANIONS_PROGRESS"
head -c 40 /dev/zero > {tmp_path}/part
sleep 0.3
# A test that polls mid-download holds the run there: 0.3 s alone is missed under a loaded gate.
for _ in $(seq 500); do [ -e {tmp_path}/hold ] || break; sleep 0.02; done
echo "end $*" >> {ran}
""")
    sh.chmod(0o755)
    monkeypatch.setenv("PRONIS_SETUP_COMPANIONS_CLI", f"{sys.executable} {cli} {calls}")
    monkeypatch.setenv("PRONIS_SETUP_COMPANIONS_SCRIPT", str(sh))
    def lines(f):
        return f.read_text().splitlines() if f.exists() else []

    return lambda: [json.loads(x) for x in lines(calls)], lambda: lines(ran)


@pytest.mark.parametrize("bad", ["nope", "-x", "../obsidian", "Obsidian", "", None, 3, ["obsidian"]])
def test_install_refuses_an_unknown_or_flag_looking_id_before_anything_runs(companions, bad):
    cli_calls, ran = companions
    with pytest.raises(setup.SetupError):
        asyncio.run(marketplace.install_companion(bad, False))
    assert [c for c in cli_calls() if c[0] != "read"] == [] and ran() == []
    assert marketplace.run_state("companions")["state"] == "idle"


def test_install_ticks_the_app_then_queues_it_and_answers_like_run(companions):
    cli_calls, ran = companions

    async def go():
        answer = await marketplace.install_companion("obsidian", False)
        while marketplace.run_state("companions")["state"] == "running":
            await asyncio.sleep(0.05)
        return answer

    answer = asyncio.run(go())
    assert [c[:2] for c in cli_calls()] == [["read"], ["add", "obsidian"]]
    assert set(answer) == {"run"} and answer["run"]["companions"]["state"] == "running"
    assert ran()[0].startswith("start --only obsidian") and "--update" not in ran()[0]
    assert marketplace.run_state("companions") == {"state": "done", "error": None, "current": None, "queue": [],
                                                   "failed": {}, "waiting": False}


def test_update_does_not_tick_and_passes_update(companions):
    cli_calls, ran = companions

    async def go():
        await marketplace.install_companion("obsidian", True)
        while marketplace.run_state("companions")["state"] == "running":
            await asyncio.sleep(0.05)

    asyncio.run(go())
    assert [c[0] for c in cli_calls()] == ["read"]
    assert ran()[0] == "start --only obsidian --update held=1"


def test_a_running_poll_carries_current_and_the_queue(companions, tmp_path):
    async def go():
        (tmp_path / "hold").touch()
        await marketplace.install_companion("obsidian", False)
        answer = await marketplace.install_companion("signal-desktop", True)
        await marketplace.install_companion("signal-desktop", True)  # a duplicate of a queued id
        await marketplace.install_companion("obsidian", False)  # a duplicate of the running id
        for _ in range(500):
            polled = (await marketplace.run("companions"))["run"]["companions"]
            if polled["current"] and polled["current"]["phase"] == "download" and polled["current"]["bytes"]:
                break
            await asyncio.sleep(0.02)
        (tmp_path / "hold").unlink()
        while marketplace.run_state("companions")["state"] == "running":
            await asyncio.sleep(0.05)
        return answer, polled

    answer, polled = asyncio.run(go())
    assert answer["run"]["companions"]["queue"] == ["signal-desktop"]
    assert polled["current"] == {"id": "obsidian", "update": False, "phase": "download", "bytes": 40, "total": 100}
    assert polled["queue"] == ["signal-desktop"] and polled["state"] == "running"


def test_two_installs_back_to_back_both_run_in_order_never_together(companions):
    cli_calls, ran = companions

    async def go():
        await marketplace.install_companion("obsidian", False)
        await marketplace.install_companion("signal-desktop", False)
        while marketplace.run_state("companions")["state"] == "running":
            await asyncio.sleep(0.05)

    asyncio.run(go())
    assert ran() == ["start --only obsidian held=1", "end --only obsidian",
                     "start --only signal-desktop held=1", "end --only signal-desktop"]
    assert marketplace.run_state("companions")["state"] == "done"


def test_a_failed_install_does_not_stop_the_queue_and_the_error_is_kept(companions, tmp_path, monkeypatch):
    sh = tmp_path / "companions.sh"
    sh.write_text(f"#!/bin/bash\necho \"$*\" >> {tmp_path}/sh-calls\n[ \"$2\" = obsidian ] && {{ echo \"companions: FAIL — obsidian: download failed: https://example.invalid/o.AppImage\" >&2; exit 3; }}\nexit 0\n")

    async def go():
        marketplace.queue_install("obsidian", False)  # both queued before the first can finish
        marketplace.queue_install("signal-desktop", False)
        while marketplace.run_state("companions")["state"] == "running":
            await asyncio.sleep(0.05)

    asyncio.run(go())
    assert companions[1]() == ["--only obsidian", "--only signal-desktop"]
    state = marketplace.run_state("companions")
    assert state["state"] == "failed" and "exited 3" in state["error"]
    # Each failure stays on its own app, with the installer's reason: the later success clears nothing.
    assert state["failed"] == {"obsidian": "download failed: https://example.invalid/o.AppImage"}

    asyncio.run(_requeue("obsidian"))
    assert set(marketplace.run_state("companions")["failed"]) == {"obsidian"}  # failed again, its own card


async def _requeue(app):
    marketplace.queue_install(app, False)
    assert app not in marketplace.run_state("companions")["failed"]  # a retry clears it at once
    for _ in range(200):  # 10 s; a run that never ends fails here, not by hanging the suite
        if marketplace.run_state("companions")["state"] != "running":
            return
        await asyncio.sleep(0.05)
    raise AssertionError("the companions run never ended")


def test_an_unexpected_error_inside_a_run_ends_it_failed_never_running(companions, monkeypatch):
    def broken(kind, item):
        raise RuntimeError("bug in a step builder")
    monkeypatch.setattr(marketplace, "_steps", broken)

    async def go():
        marketplace.queue_install("obsidian", False)
        for _ in range(100):
            await asyncio.sleep(0.02)
            if marketplace.run_state("companions")["state"] != "running":
                break

    asyncio.run(go())
    state = marketplace.run_state("companions")
    assert state["state"] == "failed" and state["current"] is None
    assert state["error"] == "the run stopped unexpectedly: bug in a step builder"
    assert state["failed"] == {"obsidian": "the run stopped unexpectedly: bug in a step builder"}


def test_the_whole_run_waits_behind_queued_installs(companions):
    async def go():
        await marketplace.install_companion("obsidian", False)
        marketplace.start_run("companions")
        marketplace.start_run("companions")
        assert marketplace.run_state("companions")["queue"] == ["obsidian"]  # the whole run has no id to show
        while marketplace.run_state("companions")["state"] == "running":
            await asyncio.sleep(0.05)

    asyncio.run(go())
    assert [x.split()[:2] for x in companions[1]() if x.startswith("start")] == [["start", "--only"], ["start", "held=1"]]


def test_a_whole_run_clears_the_failures_of_earlier_tries(companions):
    """A whole run installs every ticked app again, so a card must not keep showing an older try's failure."""
    marketplace._RUNS["companions"]["failed"]["obsidian"] = "download failed"

    async def go():
        marketplace.start_run("companions")
        while marketplace.run_state("companions")["state"] == "running":
            await asyncio.sleep(0.05)

    asyncio.run(go())
    state = marketplace.run_state("companions")
    assert state["state"] == "done" and state["failed"] == {}


def test_install_is_cockpit_only():
    assert HANDLERS["companions.install"].principal == COCKPIT_ONLY


def _try_flock(path):
    handle = open(path, "a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


def test_a_run_waits_for_the_box_s_own_heal_then_installs_and_never_fails(companions, tmp_path):
    cli_calls, ran = companions
    lock = tmp_path / "state/companions.lock"
    lock.parent.mkdir()
    heal = open(lock, "w")
    fcntl.flock(heal, fcntl.LOCK_EX)

    async def go():
        await marketplace.install_companion("obsidian", False)
        await asyncio.sleep(0.4)
        waiting = marketplace.run_state("companions")
        before = ran()
        heal.close()  # the heal worker ends
        while marketplace.run_state("companions")["state"] == "running":
            await asyncio.sleep(0.05)
        return waiting, before

    waiting, before = asyncio.run(go())
    assert waiting["state"] == "running" and waiting["waiting"] is True and before == []
    assert ran()[0] == "start --only obsidian held=1"
    assert marketplace.run_state("companions")["state"] == "done"


def test_the_lock_is_held_for_the_whole_run_and_freed_after_it(companions, tmp_path):
    cli_calls, ran = companions
    lock = tmp_path / "state/companions.lock"
    seen = []

    async def go():
        # The first install is held until the second is queued: on a loaded box the second's CLI calls
        # outlast the first's run, which then ends and frees the lock, making two runs, not one queue.
        (tmp_path / "hold").touch()
        await marketplace.install_companion("obsidian", False)
        await marketplace.install_companion("signal-desktop", False)
        (tmp_path / "hold").unlink()
        while marketplace.run_state("companions")["state"] == "running":
            probe = _try_flock(lock)  # what git_sync's heal does each tick
            seen.append(probe is None)
            if probe:
                probe.close()
            await asyncio.sleep(0.02)

    asyncio.run(go())
    assert seen and all(seen), "the heal could have started between two queued installs"
    free = _try_flock(lock)
    assert free is not None, "the run released the lock"
    free.close()


# ---- change(): an addon's own apps are installed when it is switched on ---------------------

def _needy_cli(tmp_path, missing):
    """An addons.py stand-in whose `needy` row names `missing` as its not-installed required apps."""
    rows = {"addons": [{"id": "needy", "missing_apps": missing, "download": "1.7 GB" if missing else None},
                       {"id": "old", "missing_apps": ["unrelated"]}]}
    cli = tmp_path / "needy.py"
    cli.write_text(f"import json\nprint(json.dumps({rows!r}))\n")
    return [sys.executable, str(cli)]


@pytest.mark.parametrize("action, ids", [("enable", ["needy"]), ("switch", ["old", "needy"])])
def test_enabling_an_addon_queues_the_install_of_its_missing_app(companions, tmp_path, action, ids):
    _, ran = companions

    async def go():
        state = await marketplace.change(action, ids, _needy_cli(tmp_path, ["voice"]))
        while marketplace.run_state("companions")["state"] == "running":
            await asyncio.sleep(0.05)
        return state

    state = asyncio.run(go())
    assert state["run"]["companions"]["state"] == "running"
    assert [r.split()[:3] for r in ran() if r.startswith("start")] == [["start", "--only", "voice"]]


def test_an_addon_whose_apps_are_installed_queues_nothing(companions, tmp_path):
    _, ran = companions
    async def go():
        await marketplace.change("enable", ["needy"], _needy_cli(tmp_path, []))
        while marketplace.run_state("companions")["state"] == "running":
            await asyncio.sleep(0.05)

    asyncio.run(go())
    assert ran() == [] and marketplace.run_state("companions")["state"] == "idle"


def test_a_refused_enable_and_a_disable_queue_nothing(companions, tmp_path):
    _, ran = companions
    asyncio.run(marketplace.change("enable", ["refused"]))
    asyncio.run(marketplace.change("disable", ["needy"], _needy_cli(tmp_path, ["voice"])))
    assert ran() == [] and marketplace.run_state("companions")["state"] == "idle"


def test_a_failure_line_from_before_the_rename_is_still_read(companions):
    marketplace.log_path("companions").parent.mkdir(parents=True, exist_ok=True)
    marketplace.log_path("companions").write_text("hai-companions: FAIL — obsidian: old words\n")
    assert marketplace._reason("obsidian") == "old words"
    marketplace.log_path("companions").write_text("hai-companions: FAIL — obsidian: old\ncompanions: FAIL — obsidian: new\n")
    assert marketplace._reason("obsidian") == "new"
