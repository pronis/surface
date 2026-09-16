"""The setup banner's wire: the subprocess seam onto hai-os's own check.

What counts as a finished install belongs to `machine/install/setup_state.py`
and is graded by its own suite there. What is under test here is only the pipe:
a stand-in script through `HAI_SETUP_CLI`, the same shape `test_research.py`
uses — so this suite runs on a box with no hai-os checkout beside it at all.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from hai_surface import setup  # noqa: E402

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


def test_the_default_command_points_at_hai_os_beside_this_repo(monkeypatch):
    monkeypatch.delenv("HAI_SETUP_CLI", raising=False)
    argv = setup.command()
    assert argv[0].endswith("/machine/install/setup_state.py")
    assert os.path.isabs(argv[0])


def test_the_env_override_wins(monkeypatch):
    monkeypatch.setenv("HAI_SETUP_CLI", "/opt/check --json")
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

    from hai_surface.config import Config
    from hai_surface.gateway import Gateway

    stand_in = tmp_path / "setup_state.py"
    stand_in.write_text(f"import json\nprint(json.dumps({UNFINISHED!r}))\n")
    monkeypatch.setenv("HAI_SETUP_CLI", f"{sys.executable} {stand_in}")
    gateway = Gateway(Config(tokens={"gateway": "t" * 64}, host="127.0.0.1", port=0))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}",
                           additional_headers={"x-hai-token": "t" * 64}) as ws:
            await ws.send(json.dumps({"type": "setup"}))
            while True:
                frame = json.loads(await asyncio.wait_for(ws.recv(), 5))
                if frame.get("name") == "setup.read":
                    break
    assert frame["value"]["steps"][0]["missing"] == ["cockpit"]
    assert frame["value"]["done"] is False
