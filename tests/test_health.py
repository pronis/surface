"""The Desktop senses panel's gateway half: senses' door and the composition's space list, each
a real stand-in (an HTTP server, a script), and what the page is told when one fails."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from websockets.asyncio.client import connect

from surface import health
from surface.config import Config
from surface.gateway import Gateway

TOKENS = {"cockpit": "cockpit-secret", "surface": "surface-secret"}
VIEW = {"running": True, "at": 1.0, "settings_error": "", "checks": [], "alerts": []}


@pytest.fixture
def door(monkeypatch):
    """senses' door: `answers` is what it says next, `asked` what reached it."""

    class Door(BaseHTTPRequestHandler):
        asked: list = []
        answer = (200, json.dumps(VIEW))

        def _reply(self):
            size = int(self.headers.get("content-length") or 0)
            body = json.loads(self.rfile.read(size)) if size else None
            Door.asked.append((self.command, self.path, self.headers["x-pronis-token"], body))
            status, text = Door.answer
            self.send_response(status)
            self.end_headers()
            self.wfile.write(text.encode())

        do_GET = do_POST = _reply

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Door)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("PRONIS_SENSES_URL", f"http://127.0.0.1:{server.server_port}")
    yield Door
    server.shutdown()
    server.server_close()


@pytest.fixture
def space_cli(tmp_path, monkeypatch):
    """Stands in for space.py: `program(code)` is what it runs."""

    def program(code: str) -> None:
        script = tmp_path / "space.py"
        script.write_text("import json, sys, time\n" + code, encoding="utf-8")
        monkeypatch.setenv("PRONIS_SPACE_CLI", f"{sys.executable} {script}")

    return program


async def over_the_socket(*messages: dict, answers: int = 1) -> list[dict]:
    """The `health.*` events the cockpit gets back, in the order they came."""
    gateway = Gateway(Config(tokens=TOKENS, host="127.0.0.1", port=0))
    seen: list[dict] = []
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}",
                           additional_headers={"x-pronis-token": TOKENS["cockpit"]}) as ws:
            for message in messages:
                await ws.send(json.dumps(message))
            async with asyncio.timeout(10):
                while len(seen) < answers:
                    event = json.loads(await ws.recv())
                    if str(event.get("name")).startswith("health."):
                        seen.append(event)
    return seen


async def test_the_view_comes_from_the_door_as_the_surface_principal(door):
    [event] = await over_the_socket({"type": "health.read"})
    assert (event["name"], event["value"]) == ("health.state", VIEW)
    assert door.asked[-1] == ("GET", "/v1/senses/health", "surface-secret", None)


@pytest.mark.parametrize(("message", "path"), [
    ({"type": "health.set", "check": "disk", "limits": {"free_pct": None}}, "/settings"),
    ({"type": "health.act", "key": "disk:/", "action": "snooze", "hours": 24}, "/alerts"),
])
async def test_a_change_reaches_the_door_without_its_message_type(door, message, path):
    [event] = await over_the_socket(message)
    assert (event["name"], event["value"]) == ("health.saved", VIEW)
    asked = {k: v for k, v in message.items() if k != "type"}
    assert door.asked[-1] == ("POST", f"/v1/senses/health{path}", "surface-secret", asked)


@pytest.mark.parametrize(("answer", "said"), [
    ((400, json.dumps({"error": "the warning has to come first"})), "the warning has to come first"),
    ((404, "{}"), "older than this panel"),
    ((200, "<html>"), "cannot be read (200)"),
    ((200, "[]"), "cannot be read (200)"),
    ((503, "{}"), "refused (503)"),
])
def test_a_door_that_refuses_or_answers_oddly_is_said(door, answer, said):
    door.answer = answer
    with pytest.raises(health.HealthError) as refused:
        health.ask(Config(tokens=TOKENS))
    assert said in str(refused.value)


async def test_a_stopped_senses_is_said_on_the_panel(monkeypatch):
    monkeypatch.setenv("PRONIS_SENSES_URL", "http://127.0.0.1:9")
    [event] = await over_the_socket({"type": "health.read"})
    assert event["value"]["error"] == "Desktop senses does not answer. Its service is pronis-senses."


async def test_a_long_scan_does_not_hold_up_the_page(door, space_cli):
    space_cli("time.sleep(1.5)\nprint(json.dumps({'folders': []}))")
    began = time.monotonic()
    first, second = await over_the_socket({"type": "health.space"}, {"type": "health.read"}, answers=2)
    assert (first["name"], second["name"]) == ("health.state", "health.space")
    assert second["value"] == {"folders": []}
    assert time.monotonic() - began < 8


async def test_a_clean_names_its_cache_and_never_runs_without_one(space_cli):
    space_cli("print(json.dumps({'argv': sys.argv[1:]}))")
    [event] = await over_the_socket({"type": "health.clean", "cache": "uv"})
    assert (event["name"], event["value"]) == ("health.cleaned", {"argv": ["--json", "--clean=uv"]})
    [event] = await over_the_socket({"type": "health.clean"})
    assert event["value"] == {"error": "name the cache to clean"}


def test_a_second_scan_is_refused_while_one_runs():
    with health._SPACE_BUSY, pytest.raises(health.HealthError, match="already"):
        health.space()


@pytest.mark.parametrize(("code", "said"), [
    ("print(json.dumps({'error': 'Docker is not running'})); sys.exit(1)", "Docker is not running"),
    ("sys.exit('no such module')", "no such module"),
    ("sys.exit(3)", "exit 3"),
    ("print('[]')", "[]"),
])
def test_a_scan_that_fails_says_why_and_lets_the_next_one_run(space_cli, code, said):
    space_cli(code)
    with pytest.raises(health.HealthError) as refused:
        health.space()
    assert said in str(refused.value)
    space_cli("print(json.dumps({'folders': []}))")
    assert health.space() == {"folders": []}
