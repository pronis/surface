"""The evening review's door into the proposals store: cockpit alone, validated, one subprocess."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest
from websockets.asyncio.client import connect

from hai_surface import proposals
from hai_surface.agui import EventType as AG
from hai_surface.gateway import Gateway
from tests.test_agent_policy import COCKPIT_TOKEN, SURFACE_TOKEN, config
from tests.test_gateway import read_until

GOOD_ID = "skill-20261012T101500-0a1b2c3d"
LISTING = {"host": "box", "proposals": [{"id": GOOD_ID, "state": "applied", "kind": "skill"}]}


def stub(tmp_path: Path, answer: dict, monkeypatch) -> Path:
    """A stand-in for proposals.py that records its argv, then answers."""
    seen = tmp_path / "seen.jsonl"
    script = tmp_path / "stub.py"
    script.write_text(
        "import json, sys\n"
        f"open({str(seen)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        f"print(json.dumps({answer!r}))\n"
    )
    monkeypatch.setenv("HAI_PROPOSALS_CLI", f"{sys.executable} {script}")
    return seen


def calls(seen: Path) -> list[list[str]]:
    return [json.loads(line) for line in seen.read_text().splitlines()] if seen.exists() else []


def test_listing_runs_the_list_command(tmp_path, monkeypatch):
    seen = stub(tmp_path, LISTING, monkeypatch)
    assert proposals.listing() == LISTING
    assert calls(seen) == [["list"]]


def test_an_act_runs_the_verb_then_returns_the_fresh_list(tmp_path, monkeypatch):
    seen = stub(tmp_path, LISTING, monkeypatch)
    assert proposals.act(GOOD_ID, "cancel") == LISTING
    assert calls(seen) == [["cancel", GOOD_ID], ["list"]]


def test_an_error_from_the_command_comes_back_on_the_card(tmp_path, monkeypatch):
    seen = stub(tmp_path, {"error": "host mismatch"}, monkeypatch)
    out = proposals.act(GOOD_ID, "approve")
    assert out["error"] == "host mismatch"
    assert calls(seen) == [["approve", GOOD_ID]]  # no list after a refused act


@pytest.mark.parametrize(("pid", "action"), [
    ("../../etc/passwd", "approve"), ("--help", "cancel"), ("skill-1", "reject"),
    (GOOD_ID + "\n", "approve"), (GOOD_ID, "delete"), (GOOD_ID, "show"), (None, "approve"),
])
def test_a_bad_id_or_action_never_reaches_the_subprocess(tmp_path, monkeypatch, pid, action):
    seen = stub(tmp_path, LISTING, monkeypatch)
    with pytest.raises(ValueError, match="proposals.act"):
        proposals.act(pid, action)
    assert calls(seen) == []


def test_a_command_that_cannot_run_is_an_error_not_a_crash(monkeypatch):
    monkeypatch.setenv("HAI_PROPOSALS_CLI", "/nonexistent/python /nonexistent/proposals.py")
    assert "error" in proposals.listing()


@pytest.mark.parametrize(("token", "allowed"), [(COCKPIT_TOKEN, True), (SURFACE_TOKEN, False)])
@pytest.mark.parametrize("message", [
    {"type": "proposals.list"}, {"type": "proposals.act", "id": GOOD_ID, "action": "cancel"},
])
async def test_only_the_cockpit_lists_and_acts(tmp_path, monkeypatch, token, allowed, message):
    seen = stub(tmp_path, LISTING, monkeypatch)
    gateway = Gateway(config())
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        url = f"ws://127.0.0.1:{port}"
        async with connect(url, additional_headers={"x-hai-token": token}) as ws:
            await read_until(ws, AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps(message))
            answer = json.loads(await asyncio.wait_for(ws.recv(), 5))
    assert answer["name"] == ("proposals.listed" if allowed else "refused")
    if allowed:
        assert answer["value"] == LISTING
    else:
        assert "may not send" in answer["value"]["error"]
        assert calls(seen) == []
