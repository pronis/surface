"""The Desktop senses panel's gateway half: senses' door and the composition's space list, each
a real stand-in (an HTTP server, a script), and what the page is told when one fails."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from websockets.asyncio.client import connect

from surface import health
from surface.config import Config
from surface.gateway import Gateway
from surface.terminals import tmux, usage
from surface.terminals.table import TerminalError
from tests.support.terminal_kit import _pane, _until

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


async def over_the_socket(*messages: dict, answers: int = 1, names: str = "health.") -> list[dict]:
    """The `health.*` (or `names`) events the cockpit gets back, in the order they came."""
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
                    if str(event.get("name")).startswith(names):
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


# -- the tab at fault --------------------------------------------------------------------------

CHECKS = [{"id": "memory", "blames": "memory", "tell": False}, {"id": "heat", "blames": "cpu", "tell": False},
          {"id": "disk", "blames": "", "tell": False}]
CALM, BUSY = 300_000_000, 2_500_000_000


def standing(check="memory", level=2, state="open", tell=False, running=True) -> tuple[int, str]:
    """The door's answer with one alert; `blames` and `tell` as senses' health.py sends them."""
    alert = {"key": check, "check": check, "level": level, "state": state, "title": "Memory nearly full",
             "text": "4% of RAM left", "opened_at": 1.0}
    checks = [{**c, "tell": tell and c["id"] == check} for c in CHECKS]
    return 200, json.dumps({**VIEW, "running": running, "checks": checks, "alerts": [alert]})


@pytest.fixture
def tabs(tmp_path, monkeypatch, _tmux_test_socket):
    """Real tmux tabs, each drawing Claude's input box and writing every key it gets to a file;
    the kernel's figures about them are files here, laid out as on the owner's laptop."""
    proc, groups = tmp_path / "proc", tmp_path / "cgroup"
    monkeypatch.setattr(usage, "PROC", proc)
    monkeypatch.setattr(usage, "CGROUPS", groups)
    monkeypatch.setattr(usage, "SAMPLE_S", 0.01)

    class Tabs:
        def open(self, name, anon=0, swap=0, box="", nested=False, cached=0):
            typed, rule = tmp_path / f"{name}.typed", "─" * 8
            tmux._tmux("new-session", "-d", "-s", name, "-x", "200", "-y", "20",
                       f"stty raw -echo; printf '{rule}\\r\\n❯\u00a0{box}\\r\\n{rule}\\r\\n'; exec cat > {typed}")
            scope = f"user.slice/app.slice/tmux-spawn-{name}.scope"
            pid = proc / _pane(name, "#{pane_pid}")
            pid.mkdir(parents=True)
            (pid / "cgroup").write_text(f"1:net_cls:/\n0::/{scope}{'/init.scope' if nested else ''}\n")
            (groups / scope).mkdir(parents=True)
            (groups / scope / "memory.stat").write_text(f"anon {anon}\nfile {cached}\n")
            (groups / scope / "memory.swap.current").write_text(f"{swap}\n")
            (groups / scope / "cpu.stat").write_text("usage_usec 1000\n")
            return groups / scope

        def typed(self, name):
            file = tmp_path / f"{name}.typed"
            # Bytes: read as text, the Enter this looks for (\r) would come out as \n.
            return file.read_bytes().decode() if file.exists() else ""

        async def ready(self, name):
            await _until(lambda: tmux._input_ready(name) or "❯" in
                         tmux._tmux("capture-pane", "-p", "-t", f"={name}:").stdout)

    return Tabs()


async def test_a_memory_notice_names_the_tab_and_the_panel_types_into_it_unsent(door, tabs):
    """The journey: the runner's notice, its double-click, the words in that tab's box."""
    door.answer = standing()
    tabs.open("claude-1", anon=CALM, cached=9_000_000_000)  # it only read files: never the cause
    tabs.open("claude-2", anon=BUSY - 500_000_000, swap=500_000_000, nested=True)
    tabs.open("cat-1", anon=8_000_000_000)  # not a Claude Code tab
    await tabs.ready("claude-2")

    [notice] = await over_the_socket({"type": "notify", "key": "health:memory", "ref": "health:memory",
                                      "summary": "Memory nearly full", "body": "4% of RAM left"},
                                     names="notification")
    assert notice["value"]["tab"] == "claude-2"
    assert notice["value"]["body"] == "4% of RAM left. claude-2 uses the most: 2.5 GB of memory."

    [told] = await over_the_socket({"type": "health.tell", "key": "memory", "tab": "claude-2"})
    assert (told["name"], told["value"]) == ("health.told", {"key": "memory", "tab": "claude-2"})
    await _until(lambda: "stopped." in tabs.typed("claude-2"))
    assert "this session uses 2.5 GB of memory. Pause or reduce your test runs" in tabs.typed("claude-2")
    assert "\r" not in tabs.typed("claude-2"), "it was sent"
    assert tabs.typed("claude-1") == ""


async def test_the_panel_hears_which_tab_and_only_for_an_alert_that_stands(door, tabs):
    tabs.open("claude-1", anon=BUSY)
    named = {"tab": "claude-1", "uses": "2.5 GB of memory"}
    for answer, session in ((standing(), named), (standing(state="snoozed"), named),
                            (standing(state="resolved"), None), (standing("disk"), None),
                            (standing(running=False), None)):
        door.answer = answer
        [event] = await over_the_socket({"type": "health.read"})
        assert event["value"]["alerts"][0].get("session") == session, answer


async def test_no_tab_is_named_when_none_uses_enough(door, tabs):
    door.answer = standing()
    tabs.open("claude-1", anon=CALM)
    [notice] = await over_the_socket({"type": "notify", "key": "health:memory", "summary": "Memory",
                                      "body": "4% left"}, names="notification")
    assert "tab" not in notice["value"]
    assert notice["value"]["body"] == "4% left"


async def test_a_notice_goes_out_when_senses_does_not_answer(monkeypatch):
    monkeypatch.setenv("PRONIS_SENSES_URL", "http://127.0.0.1:9")
    [notice] = await over_the_socket({"type": "notify", "key": "health:memory", "summary": "Memory",
                                      "body": "4% left"}, names="notification")
    assert (notice["value"]["body"], "tab" in notice["value"]) == ("4% left", False)


async def test_a_tmux_that_does_not_answer_costs_neither_the_notice_nor_the_panel(door, monkeypatch):
    """Likely exactly when memory runs out."""
    door.answer = standing()

    def stuck(*_, **__):
        raise TerminalError("tmux did not answer")

    monkeypatch.setattr(tmux, "_tmux", stuck)
    [notice] = await over_the_socket({"type": "notify", "key": "health:memory", "summary": "Memory",
                                      "body": "4% left"}, names="notification")
    assert notice["value"]["body"] == "4% left"
    [event] = await over_the_socket({"type": "health.read"})
    assert event["value"]["alerts"][0]["title"] == "Memory nearly full"


@pytest.mark.parametrize(("box", "answer", "tab", "said"), [
    ("half a thought", standing(), "claude-1", "text of yours in its box"),
    ("", standing(state="resolved"), "claude-1", "alert is over"),
    ("", standing(), "claude-7", "claude-7 is closed"),
    ("", standing(), None, "is closed"),
])
async def test_nothing_is_typed_and_the_reason_is_said(door, tabs, box, answer, tab, said):
    door.answer = answer
    tabs.open("claude-1", anon=BUSY, box=box)
    await tabs.ready("claude-1")
    [told] = await over_the_socket({"type": "health.tell", "key": "memory", "tab": tab})
    assert said in told["value"]["error"]
    assert tabs.typed("claude-1") == ""


async def test_switched_on_it_sends_once_says_so_and_waits_half_an_hour(door, tabs, monkeypatch):
    door.answer = standing(tell=True)
    tabs.open("claude-1", anon=BUSY)
    await tabs.ready("claude-1")
    said, told = [], {}

    async def announce(summary, body, *, terminal):
        said.append((summary, body, terminal))

    for _ in range(3):
        await health.tell_tabs(Config(tokens=TOKENS), told, announce)
    await _until(lambda: "\r" in tabs.typed("claude-1"))
    assert tabs.typed("claude-1").count("\r") == 1
    [(summary, body, terminal)] = said
    assert (summary, terminal) == ("Asked claude-1 to slow down", "claude-1")
    assert "2.5 GB of memory" in body

    told["claude-1"] -= health.TELL_AGAIN_S
    await health.tell_tabs(Config(tokens=TOKENS), told, announce)
    assert len(said) == 2


@pytest.mark.parametrize(("answer", "box"), [
    (standing(tell=False), ""), (standing(tell=True, level=1), ""),
    (standing(tell=True, state="snoozed"), ""), (standing(tell=True, state="expected"), ""),
    (standing(tell=True, running=False), ""), (standing(tell=True), "half a thought"),
    ((503, "{}"), ""),
])
async def test_it_never_sends_by_itself_otherwise(door, tabs, answer, box):
    door.answer = answer
    tabs.open("claude-1", anon=BUSY, box=box)
    await tabs.ready("claude-1")

    async def announce(*said, **_):
        raise AssertionError(said)

    told: dict = {}
    await health.tell_tabs(Config(tokens=TOKENS), told, announce)
    assert (told, tabs.typed("claude-1")) == ({}, "")


async def test_a_restart_does_not_send_the_same_tab_a_second_message(door, tabs, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(health, "_TOLD", {})
    door.answer = standing(tell=True)
    tabs.open("claude-1", anon=BUSY)
    await tabs.ready("claude-1")
    said = []

    async def announce(summary, *_, **__):
        said.append(summary)

    await health.look(Config(tokens=TOKENS), announce)
    health._TOLD.clear()  # what a restart of the gateway leaves of it
    await health.look(Config(tokens=TOKENS), announce)
    assert said == ["Asked claude-1 to slow down"]

    health._TOLD.clear()
    health.told_path().write_text("{half")  # damaged: the limit starts over, the watch goes on
    await health.look(Config(tokens=TOKENS), announce)
    assert len(said) == 2


async def test_with_every_switch_off_senses_is_asked_rarely_until_one_is_changed(door, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    clock = SimpleNamespace(monotonic=lambda: clock.now, time=time.time, now=1000.0)
    monkeypatch.setattr(health, "time", clock)
    monkeypatch.setattr(health, "_next_look", 0.0)
    config = Config(tokens=TOKENS)

    async def asked(answer, looks=4) -> int:
        door.answer = answer
        door.asked.clear()
        for _ in range(looks):
            await health.look(config, None)
            clock.now += health.LOOK_S
        return len(door.asked)

    calm = standing(state="resolved")
    assert await asked(calm) == 1
    clock.now += health.IDLE_S
    assert await asked(calm) == 1
    health.ask(config, "/settings", {"check": "memory", "tell": True})
    assert await asked(standing(state="resolved", tell=True)) == 4
    assert await asked((503, "{}")) == 4  # senses being restarted is no word on the switches

    async def broken(*_):
        raise OSError("no memory to start a process")

    with monkeypatch.context() as patch:
        patch.setattr(health, "tell_tabs", broken)
        with pytest.raises(OSError, match="no memory"):
            await health.look(config, None)
    assert await asked(calm, looks=1) == 1  # nor is a look that failed

    def meanwhile(*_, **__):  # a look that began before the change landed read the old switches
        health._next_look = clock.now + health.IDLE_S
        return post(*_, **__)

    post = health.httpx.post
    monkeypatch.setattr(health.httpx, "post", meanwhile)
    health.ask(config, "/settings", {"check": "memory", "tell": True})
    assert await asked(standing(state="resolved", tell=True), looks=1) == 1


def test_heat_blames_the_tab_that_keeps_the_processor_busy(tabs, monkeypatch):
    scope = tabs.open("claude-1", anon=BUSY)
    tabs.open("claude-2")
    now = [100.0]

    def work(seconds):  # three cores' worth while the two readings are taken
        now[0] += 0.05
        (scope / "cpu.stat").write_text(f"usage_usec {1000 + 3 * 50_000}\n")

    monkeypatch.setattr(usage, "time", SimpleNamespace(sleep=work, monotonic=lambda: now[0]))
    name, cores = usage.heaviest("cpu")
    assert name == "claude-1"
    assert cores == pytest.approx(3)


def test_a_tab_without_a_scope_of_its_own_has_no_figures(tabs):
    """Started from a shell with no user systemd, every tab would show the whole login's use."""
    tabs.open("claude-1", anon=BUSY)
    [pid] = usage.PROC.iterdir()
    (pid / "cgroup").write_text("0::/user.slice/session-2.scope\n")
    assert usage.used("memory") == {}


def test_the_message_fits_the_box_and_carries_only_a_figure():
    for kind, amount in (("memory", 123.4e9), ("cpu", 99.9)):
        text = health.MESSAGE[kind].format(uses=health.uses(kind, amount))
        assert tmux.clean_prefill(text) == text
        assert "/" not in text
