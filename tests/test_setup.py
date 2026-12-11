"""The setup banner's wire: the subprocess seam onto the composition's own check.

What counts as a finished install belongs to `machine/install/setup_state.py`
and is graded by its own suite there. What is under test here is only the pipe:
a stand-in script through `PRONIS_SETUP_CLI`, the same shape `test_research.py`
uses — so this suite runs on a box with no the composition checkout beside it at all.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from surface import setup  # noqa: E402
from tests.fakes import assert_grandchild_killed, hangs_with_a_grandchild  # noqa: E402

UNFINISHED = {"done": False, "launcher": "install", "steps": [
    {"id": "tokens", "label": "tokens", "ok": False, "missing": ["cockpit"],
     "detail": "8/9 principals", "blocking": True, "fix": None},
]}
ANSWERS = [sys.executable, "-c",
           f"import json; print(json.dumps({UNFINISHED!r}))"]
PRINTS_A_LIST = [sys.executable, "-c", "print('[1, 2]')"]
FAILS_WITH_STDERR = [sys.executable, "-c",
                     "import sys; print('no such root', file=sys.stderr); sys.exit(2)"]
HANGS = [sys.executable, "-c", "import time; time.sleep(30)"]


def test_the_default_command_points_at_pronis_beside_this_repo(monkeypatch):
    monkeypatch.delenv("PRONIS_SETUP_CLI", raising=False)
    argv = setup.command()
    assert argv[0].endswith("/machine/install/setup_state.py")
    assert os.path.isabs(argv[0])


def test_the_env_override_wins(monkeypatch):
    monkeypatch.setenv("PRONIS_SETUP_CLI", "/opt/check --json")
    assert setup.command() == ["/opt/check", "--json"]


def test_the_check_s_own_json_is_what_the_page_gets():
    assert asyncio.run(setup.read(ANSWERS)) == UNFINISHED


def test_a_missing_check_names_itself():
    with pytest.raises(setup.SetupError, match="no setup check at"):
        asyncio.run(setup.read(["/nonexistent/setup_state.py"]))


def test_a_failing_check_carries_its_last_stderr_line():
    with pytest.raises(setup.SetupError, match="no such root"):
        asyncio.run(setup.read(FAILS_WITH_STDERR))


def test_json_that_is_not_one_object_is_refused():
    # A list parses; a banner built from it would render nothing and say
    # nothing, which is worse than the gateway's `{"error": ...}`.
    with pytest.raises(setup.SetupError, match="not one JSON object"):
        asyncio.run(setup.read(PRINTS_A_LIST))


def test_a_hung_check_is_killed_rather_than_waited_on(monkeypatch):
    monkeypatch.setattr(setup, "TIMEOUT_S", 0.3)
    with pytest.raises(setup.SetupError, match="timed out"):
        asyncio.run(setup.read(HANGS))


async def test_the_gateway_answers_a_setup_frame_privately(tmp_path, monkeypatch):
    """One `{"type":"setup"}` in, one CUSTOM `setup.read` back on that socket."""
    from websockets.asyncio.client import connect

    from surface.config import Config
    from surface.gateway import Gateway

    stand_in = tmp_path / "setup_state.py"
    stand_in.write_text(f"import json\nprint(json.dumps({UNFINISHED!r}))\n")
    monkeypatch.setenv("PRONIS_SETUP_CLI", f"{sys.executable} {stand_in}")
    gateway = Gateway(Config(tokens={"cockpit": "t" * 64}, host="127.0.0.1", port=0))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}",
                           additional_headers={"x-pronis-token": "t" * 64}) as ws:
            await ws.send(json.dumps({"type": "setup"}))
            while True:
                frame = json.loads(await asyncio.wait_for(ws.recv(), 5))
                if frame.get("name") in ("setup.read", "refused"):
                    break
    assert frame["value"]["steps"][0]["missing"] == ["cockpit"]
    assert frame["value"]["done"] is False


# -- the one write: setup.apply ----------------------------------------------

#: A stand-in for engine_config.py: records its argv, answers like the real one.
APPLIES = [sys.executable, "-c",
           "import json, sys; print(json.dumps({'applied': sys.argv[4:], 'gateway': 'restarting',"
           " 'argv': sys.argv[1:]}))"]
REFUSES = [sys.executable, "-c",
           "import sys; print('engine_config: sandboxed already set', file=sys.stderr);"
           " sys.exit(1)"]


def test_apply_passes_the_ids_after_a_double_dash_then_rereads_the_check():
    state = asyncio.run(setup.apply(["sandboxed", "require_auth"], APPLIES, ANSWERS))
    assert state["applied"]["argv"] == ["apply", "--restart", "--", "sandboxed", "require_auth"]
    assert state["steps"] == UNFINISHED["steps"]


def test_a_refused_apply_still_answers_with_the_check():
    state = asyncio.run(setup.apply(["sandboxed"], REFUSES, ANSWERS))
    assert state["apply_error"] == "engine_config: sandboxed already set"
    assert state["steps"] == UNFINISHED["steps"]


@pytest.mark.parametrize("ids", [[], "sandboxed", ["--restart"], ["Sandboxed"], [3], None])
def test_ids_off_the_socket_are_checked_before_anything_runs(ids):
    with pytest.raises(setup.SetupError, match="list of key ids"):
        asyncio.run(setup.apply(ids, ["/nonexistent"], ["/nonexistent"]))


async def test_only_the_cockpit_may_apply(tmp_path, monkeypatch):
    """The metered terminal's child holds the surface token and can open this
    socket too; an engine-config edit is the cockpit's alone, like the gate's."""
    from websockets.asyncio.client import connect

    from surface.config import COCKPIT, GATEWAY, SURFACE, Config
    from surface.gateway import Gateway

    ran = tmp_path / "ran"
    stand_in = tmp_path / "engine_config.py"
    stand_in.write_text(f"import json, pathlib\npathlib.Path({str(ran)!r}).write_text('x')\n"
                        "print(json.dumps({'applied': [], 'gateway': 'restarting'}))\n")
    check = tmp_path / "setup_state.py"
    check.write_text(f"import json\nprint(json.dumps({UNFINISHED!r}))\n")
    monkeypatch.setenv("PRONIS_SETUP_APPLY_CLI", f"{sys.executable} {stand_in}")
    monkeypatch.setenv("PRONIS_SETUP_CLI", f"{sys.executable} {check}")
    tokens = {GATEWAY: "g" * 64, SURFACE: "s" * 64, COCKPIT: "c" * 64}
    gateway = Gateway(Config(tokens=tokens, host="127.0.0.1", port=0))

    async def ask(token: str) -> dict:
        async with connect(f"ws://127.0.0.1:{port}",
                           additional_headers={"x-pronis-token": token}) as ws:
            await ws.send(json.dumps({"type": "setup.apply", "keys": ["sandboxed"]}))
            while True:
                frame = json.loads(await asyncio.wait_for(ws.recv(), 5))
                if frame.get("name") in ("setup.read", "refused"):
                    return frame["value"]

    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        refused = await ask("s" * 64)
        assert "may not send" in refused["error"]
        assert not ran.exists()
        allowed = await ask("c" * 64)
    assert ran.exists()
    assert allowed["applied"]["gateway"] == "restarting"


# -- the companion apps answer: setup.companions ------------------------------

#: A stand-in for companions.py: answers with the ids it was handed as one argv element.
STORES_IDS = [sys.executable, "-c",
              "import json, sys; print(json.dumps({'argv': sys.argv[1:]}))"]


def test_choose_companions_stores_then_rereads_the_check(tmp_path):
    seen = tmp_path / "argv"
    stand_in = [sys.executable, "-c",
                f"import json, pathlib, sys; pathlib.Path({str(seen)!r})"
                f".write_text(json.dumps(sys.argv[1:])); print('{{}}')"]
    state = asyncio.run(setup.choose_companions(["obsidian", "signal-desktop"], stand_in, ANSWERS))
    assert state["companions_chosen"] == ["obsidian", "signal-desktop"]
    assert state["steps"] == UNFINISHED["steps"]
    assert json.loads(seen.read_text()) == ["choose", "obsidian,signal-desktop"]


def test_a_tab_missing_its_program_adds_that_app_to_the_ticked_ones(tmp_path):
    seen = tmp_path / "argv"
    stand_in = [sys.executable, "-c",
                f"import json, pathlib, sys; pathlib.Path({str(seen)!r})"
                f".write_text(json.dumps(sys.argv[1:])); print('{{}}')"]
    state = asyncio.run(setup.choose_companions(["omp"], stand_in, ANSWERS, add=True))
    assert state["companions_chosen"] == ["omp"]
    assert json.loads(seen.read_text()) == ["add", "omp"]


def test_choose_companions_none_is_a_full_answer():
    state = asyncio.run(setup.choose_companions([], STORES_IDS, ANSWERS))
    assert state["companions_chosen"] == []


def test_a_refused_companions_answer_still_answers_with_the_check():
    state = asyncio.run(setup.choose_companions(["obsidian"], FAILS_WITH_STDERR, ANSWERS))
    assert state["apply_error"] == "no such root"
    assert "companions_chosen" not in state


@pytest.mark.parametrize("value", [
    ["a;rm"], ["../x"], ["-h"], ["Obsidian"], ["a,b"], ["a b"], [""], ["a\nb"],
    "obsidian", None, {"a": 1}, [1], ["ok", None], ["a"] * 17,
])
def test_companion_ids_off_the_socket_are_checked_before_anything_runs(value):
    with pytest.raises(setup.SetupError, match="setup.companions needs"):
        asyncio.run(setup.choose_companions(value, ["/nonexistent"], ["/nonexistent"]))


async def test_only_the_cockpit_may_choose_companions(tmp_path, monkeypatch):
    """Ticking an app starts downloads on this box: a surface-token child is refused."""
    from websockets.asyncio.client import connect

    from surface.config import COCKPIT, GATEWAY, SURFACE, Config
    from surface.gateway import Gateway

    ran = tmp_path / "ran"
    stand_in = tmp_path / "companions.py"
    stand_in.write_text(f"import json, pathlib, sys\n"
                        f"pathlib.Path({str(ran)!r}).write_text(sys.argv[2])\n"
                        "print(json.dumps({'companions': []}))\n")
    check = tmp_path / "setup_state.py"
    check.write_text(f"import json\nprint(json.dumps({UNFINISHED!r}))\n")
    monkeypatch.setenv("PRONIS_SETUP_COMPANIONS_CLI", f"{sys.executable} {stand_in}")
    monkeypatch.setenv("PRONIS_SETUP_CLI", f"{sys.executable} {check}")
    tokens = {GATEWAY: "g" * 64, SURFACE: "s" * 64, COCKPIT: "c" * 64}
    gateway = Gateway(Config(tokens=tokens, host="127.0.0.1", port=0))

    async def ask(token: str) -> dict:
        async with connect(f"ws://127.0.0.1:{port}",
                           additional_headers={"x-pronis-token": token}) as ws:
            await ws.send(json.dumps({"type": "setup.companions", "ids": ["obsidian"]}))
            while True:
                frame = json.loads(await asyncio.wait_for(ws.recv(), 5))
                if frame.get("name") in ("setup.read", "refused"):
                    return frame["value"]

    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        refused = await ask("s" * 64)
        assert "may not send" in refused["error"]
        assert not ran.exists()
        allowed = await ask("c" * 64)
    assert ran.read_text() == "obsidian"
    assert allowed["companions_chosen"] == ["obsidian"]


@pytest.mark.parametrize("background", [True, False])
async def test_companions_install_runs_on_the_gateway_not_in_a_terminal(tmp_path, monkeypatch, background):
    """Both callers get the install run here: the Marketplace (`background`) drops `companions_chosen`, the setup
    card keeps it so it can follow the run; neither opens a terminal tab."""
    from websockets.asyncio.client import connect

    from surface import marketplace
    from surface.config import COCKPIT, GATEWAY, SURFACE, Config
    from surface.gateway import Gateway

    stand_in = tmp_path / "companions.py"
    stand_in.write_text("import json\nprint(json.dumps({'companions': []}))\n")
    check = tmp_path / "setup_state.py"
    check.write_text(f"import json\nprint(json.dumps({UNFINISHED!r}))\n")
    script = tmp_path / "companions.sh"
    script.write_text(f"#!/bin/sh\ntouch {tmp_path / 'installed'}\n")
    script.chmod(0o755)
    monkeypatch.setenv("PRONIS_SETUP_COMPANIONS_CLI", f"{sys.executable} {stand_in}")
    monkeypatch.setenv("PRONIS_SETUP_CLI", f"{sys.executable} {check}")
    monkeypatch.setenv("PRONIS_SETUP_COMPANIONS_SCRIPT", str(script))
    monkeypatch.setenv("PRONIS_MARKETPLACE_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setitem(marketplace._RUNS, "companions", {"state": "idle", "error": None, "again": False, "queue": [], "current": None,
                                                              "failed": {}, "waiting": False})
    tokens = {GATEWAY: "g" * 64, SURFACE: "s" * 64, COCKPIT: "c" * 64}
    gateway = Gateway(Config(tokens=tokens, host="127.0.0.1", port=0))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}", additional_headers={"x-pronis-token": "c" * 64}) as ws:
            await ws.send(json.dumps({"type": "setup.companions", "ids": ["obsidian"], "background": background}))
            while True:
                frame = json.loads(await asyncio.wait_for(ws.recv(), 5))
                if frame.get("name") == "setup.read":
                    break
        for _ in range(100):
            if marketplace.run_state("companions")["state"] != "running":
                break
            await asyncio.sleep(0.05)
    assert ("companions_chosen" in frame["value"]) is (not background)
    assert marketplace.run_state("companions") == {"state": "done", "error": None, "current": None, "queue": [],
                                                   "failed": {}, "waiting": False}
    assert (tmp_path / "installed").exists()


def test_a_timed_out_check_takes_its_children_with_it(monkeypatch, tmp_path):
    monkeypatch.setattr(setup, "TIMEOUT_S", 0.5)
    pidfile = tmp_path / "pid"
    with pytest.raises(setup.SetupError, match="timed out"):
        asyncio.run(setup.read(hangs_with_a_grandchild(pidfile)))
    assert_grandchild_killed(pidfile)


# -- the "Update automatically" tick: setup.auto_update -----------------------

def test_the_update_tick_passes_on_or_off_and_answers_with_the_check(tmp_path):
    seen = tmp_path / "argv"
    stand_in = [sys.executable, "-c",
                f"import json, pathlib, sys; pathlib.Path({str(seen)!r})"
                f".write_text(json.dumps(sys.argv[1:])); print(json.dumps({{'auto_update': True}}))"]
    state = asyncio.run(setup.auto_update(True, stand_in))
    assert state == {"auto_update": True}
    assert json.loads(seen.read_text()) == ["auto-update", "on"]
    asyncio.run(setup.auto_update(False, stand_in))
    assert json.loads(seen.read_text()) == ["auto-update", "off"]


def test_the_update_tick_takes_only_a_boolean():
    with pytest.raises(setup.SetupError):
        asyncio.run(setup.auto_update("on", STORES_IDS))


def test_each_finished_install_is_heard_whoever_started_it(tmp_path):
    """install.sh's last step rewrites the stamp; the card then grades the box again. A run from a
    terminal, or one whose tab was closed, left the card stale until it heard this (2026-12-08)."""
    stamp = tmp_path / "setup-head"

    async def run() -> list[str]:
        heard: list[str] = []
        runs = setup.finished_runs(stamp, interval=0.01)

        async def listen() -> None:
            async for _ in runs:
                heard.append(stamp.read_text())

        task = asyncio.create_task(listen())
        await asyncio.sleep(0.05)  # no stamp yet: nothing finished
        stamp.write_text("aaa\n")  # a box's first run
        await asyncio.sleep(0.05)
        stamp.write_text("bbbb\n")  # a later run on a newer commit
        await asyncio.sleep(0.05)
        task.cancel()
        return heard

    assert asyncio.run(run()) == ["aaa\n", "bbbb\n"]


def test_a_stamp_already_there_at_start_is_not_a_finished_run(tmp_path):
    """The gateway restarting must not tell every open page that setup just finished."""
    stamp = tmp_path / "setup-head"
    stamp.write_text("aaa\n")

    async def run() -> int:
        count = 0

        async def listen() -> None:
            nonlocal count
            async for _ in setup.finished_runs(stamp, interval=0.01):
                count += 1

        task = asyncio.create_task(listen())
        await asyncio.sleep(0.05)
        task.cancel()
        return count

    assert asyncio.run(run()) == 0
