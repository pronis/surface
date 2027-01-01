"""The research tab's wire: `research.py`'s subprocess seam, and the gateway around it.

Every test here drives a scripted stand-in CLI (a `python -c`/tmp file, never
`research` itself) through `research.command`'s env override — the same
shape `test_voice.py` uses for voice, and for the same reason: this suite
must run on a box with no wiki, no model, and no `research` package
installed at all.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import textwrap

import httpx
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from surface import chats, research, sources  # noqa: E402
from surface.name import NAME  # noqa: E402

# Echoes back whatever subcommand and arguments it was called with, so a test
# can assert the CLI was handed the slug or question it expects — the pipe is
# what is under test here, not a wiki.
ECHOES_ARGV = [sys.executable, "-c", "import sys, json; print(json.dumps({'argv': sys.argv[1:]}))"]
# research's own contract for a failure it saw coming: one JSON error on
# stdout, exit 1.
FAILS_WITH_JSON_ERROR = [
    sys.executable, "-c",
    "import sys, json; print(json.dumps({'error': 'wiki is locked'})); sys.exit(1)",
]
# A crash it did not see coming: nothing usable on stdout, a reason on stderr.
FAILS_WITH_STDERR_ONLY = [
    sys.executable, "-c",
    "import sys; print('stack trace nobody wants on stdout', file=sys.stderr); sys.exit(1)",
]
# Exits clean but never printed the one JSON object the contract promises.
PRINTS_GARBAGE = [sys.executable, "-c", "print('not json')"]


def canned_page(**overrides) -> dict:
    page = {
        "slug": "why-the-sky-is-blue", "title": "Why the sky is blue",
        "updated": "2026-09-12T00:00:00Z",
        "panel": {"type": "panel", "title": "Why the sky is blue"},
        "markdown": "# Why the sky is blue\n\nRayleigh scattering.\n",
        "sources": ["https://example.com/rayleigh"], "unverified": [],
    }
    page.update(overrides)
    return page


# -- research.py: the subprocess seam ----------------------------------------


def test_the_default_command_keeps_the_venv_it_names(tmp_path, monkeypatch):
    """A venv's `bin/research` can be a symlink; following it can escape the venv."""
    monkeypatch.delenv("PRONIS_RESEARCH_CLI", raising=False)
    venv = tmp_path / "research/.venv/bin"
    venv.mkdir(parents=True)
    (venv / "pronis-research").symlink_to(sys.executable)

    argv = research.command(repo_root=tmp_path / "surface")
    assert argv == [str(venv / "pronis-research")]


def test_an_override_is_taken_whole(monkeypatch):
    monkeypatch.setenv("PRONIS_RESEARCH_CLI", "/opt/research/bin/ask --json")
    assert research.command() == ["/opt/research/bin/ask", "--json"]


async def test_listing_returns_the_parsed_object():
    assert await research.listing(ECHOES_ARGV) == {"argv": ["list"]}


async def test_read_passes_the_slug_through():
    assert await research.read("some-slug", ECHOES_ARGV) == {"argv": ["show", "some-slug"]}


async def test_run_passes_the_whole_question_through_argv_not_a_shell():
    """Spaces in the question must survive as one argument, never a shell word-split."""
    out = await research.run("is the sky blue on mars?", ECHOES_ARGV)
    assert out == {"argv": [
        "ask", "--max-sources", "3", "--where", "web", "--", "is the sky blue on mars?"]}


async def test_run_hands_the_source_count_over_and_a_dashed_question_stays_a_question():
    out = await research.run("-v or not?", ECHOES_ARGV, sources=8)
    assert out == {"argv": ["ask", "--max-sources", "8", "--where", "web", "--", "-v or not?"]}


async def test_run_hands_the_places_over_as_one_comma_list():
    out = await research.run("q", ECHOES_ARGV, where=("code", "docs"))
    assert out == {"argv": ["ask", "--max-sources", "3", "--where", "code,docs", "--", "q"]}


async def test_no_places_named_lets_the_cli_selection_pick_them():
    out = await research.run("q", ECHOES_ARGV, where=None, selection="evidence")
    assert out == {"argv": ["ask", "--max-sources", "3", "--selection", "evidence", "--", "q"]}


async def test_an_extended_run_hands_its_depth_to_the_cli():
    out = await research.run("q", ECHOES_ARGV, where=None, depth="extended")
    assert out == {"argv": ["ask", "--max-sources", "3", "--depth", "extended", "--", "q"]}


async def test_a_deeper_run_is_given_longer_before_it_is_killed(monkeypatch):
    bounds = []

    async def invoke(argv, timeout, env=None, on_progress=None):
        bounds.append(timeout)
        return {}

    monkeypatch.setattr(research, "_invoke", invoke)
    await research.run("q")
    await research.run("q", sources=12)
    await research.run("q", sources=12, where=("web", "code", "docs"))
    await research.run("q", sources=12, timeout=5.0)
    await research.run("q", sources=12, depth="extended")
    per = research.PER_SOURCE_S
    # Each place is a pass over the sources, a web pass ranks its results first, and the
    # presentation step is one more call; extended reads the web once per angle (at most 4)
    # and splits them in one more call.
    assert bounds == [5 * per, 14 * per, 38 * per, 5.0, (48 + 4 + 2) * per]
    assert per >= 240  # research's longest wait for one call


async def test_only_a_run_that_reads_the_web_is_given_time_to_rank(monkeypatch):
    bounds = []

    async def invoke(argv, timeout, env=None, on_progress=None):
        bounds.append(timeout)
        return {}

    monkeypatch.setattr(research, "_invoke", invoke)
    await research.run("q", where=("code",))
    await research.run("q", where=None)
    per = research.PER_SOURCE_S
    assert bounds == [4 * per, 11 * per]


async def test_the_bound_follows_the_model_call_timeout_setting(monkeypatch):
    bounds = []

    async def invoke(argv, timeout, env=None, on_progress=None):
        bounds.append(timeout)
        return {}

    monkeypatch.setattr(research, "_invoke", invoke)
    monkeypatch.setenv("PRONIS_RESEARCH_MODEL_TIMEOUT_S", "400")
    await research.run("q")
    monkeypatch.setenv("PRONIS_RESEARCH_MODEL_TIMEOUT_S", "soon")
    await research.run("q")
    assert bounds == [5 * 400.0, 5 * research.PER_SOURCE_S]


async def test_a_json_error_on_a_failed_exit_is_raised_as_that_message():
    with pytest.raises(research.ResearchError, match="wiki is locked"):
        await research.listing(FAILS_WITH_JSON_ERROR)


async def test_a_failed_exit_with_no_usable_stdout_falls_back_to_stderr():
    with pytest.raises(research.ResearchError, match="stack trace nobody wants"):
        await research.listing(FAILS_WITH_STDERR_ONLY)


async def test_each_step_reaches_the_caller_as_it_happens_and_never_the_error_text():
    # A run showed one fixed line for 24 minutes while every source timed out (2026-11-11).
    script = (
        "import json, os, sys, time\n"
        "assert os.environ['PRONIS_RESEARCH_PROGRESS'] == '1'\n"
        "print('progress: Reading https://a.example', file=sys.stderr, flush=True)\n"
        "time.sleep(0.5)\n"
        "print('boom', file=sys.stderr)\n"
        "print('progress: Dropped https://a.example: timed out', file=sys.stderr)\n"
        "sys.exit(1)\n"
    )
    seen = []

    async def step(text):
        seen.append((text, asyncio.get_running_loop().time()))

    with pytest.raises(research.ResearchError) as failed:
        await research.run("q", [sys.executable, "-c", script], on_progress=step)
    assert str(failed.value) == "boom"
    assert [text for text, _ in seen] == [
        "Reading https://a.example", "Dropped https://a.example: timed out",
    ]
    # The first step arrived while the CLI still ran, not with the last one when it exited.
    assert seen[1][1] - seen[0][1] > 0.1


async def test_a_clean_exit_with_no_json_object_is_still_an_error():
    with pytest.raises(research.ResearchError, match="not one JSON object"):
        await research.listing(PRINTS_GARBAGE)


async def test_a_missing_cli_says_so_rather_than_hanging():
    with pytest.raises(research.ResearchError, match="is research installed"):
        await research.listing(["/nonexistent/research"])


# -- gateway wiring -----------------------------------------------------------

from websockets.asyncio.client import connect  # noqa: E402

from surface.agui import EventType as AG  # noqa: E402
from surface.config import Config  # noqa: E402
from surface.gateway import Gateway  # noqa: E402
from surface.handlers import sharing  # noqa: E402

TOKEN = "shared-local-token"


@pytest.fixture
async def running():
    gateway = Gateway(Config(tokens={"cockpit": TOKEN}, host="127.0.0.1", port=0))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        yield gateway, f"ws://127.0.0.1:{port}"


async def drain_snapshot(ws) -> None:
    """Consume both connect-time snapshots (state, then messages) before anything else."""
    while json.loads(await ws.recv())["type"] != AG.MESSAGES_SNAPSHOT:
        pass


async def next_named(ws, name, limit=20):
    for _ in range(limit):
        ev = json.loads(await asyncio.wait_for(ws.recv(), 5))
        if ev.get("name") == name:
            return ev
    raise AssertionError(f"never saw {name}")


async def test_research_list_answers_only_the_asking_client(running, tmp_path, monkeypatch):
    script = tmp_path / "list.py"
    script.write_text("import json\nprint(json.dumps({'pages': [{'slug': 'a'}]}))\n")
    monkeypatch.setenv("PRONIS_RESEARCH_CLI", f"{sys.executable} {script}")
    _, url = running
    async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as asker, \
            connect(url, additional_headers={"x-pronis-token": TOKEN}) as bystander:
        await drain_snapshot(asker)
        await drain_snapshot(bystander)
        await asker.send(json.dumps({"type": "research.list"}))
        ev = await next_named(asker, "research.list")
        assert ev["value"] == {"pages": [{"slug": "a"}]}
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(bystander.recv(), 0.3)


async def test_research_read_passes_the_slug_and_reports_a_cli_error(
    running, tmp_path, monkeypatch
):
    script = tmp_path / "show_fails.py"
    script.write_text(
        "import sys, json\nprint(json.dumps({'error': 'no such page'}))\nsys.exit(1)\n"
    )
    monkeypatch.setenv("PRONIS_RESEARCH_CLI", f"{sys.executable} {script}")
    _, url = running
    async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as ws:
        await drain_snapshot(ws)
        await ws.send(json.dumps({"type": "research.read", "slug": "missing"}))
        ev = await next_named(ws, "research.read")
        assert ev["value"] == {"error": "no such page"}


async def test_a_research_run_is_visible_to_every_attached_body(
    running, tmp_path, monkeypatch
):
    page = canned_page()
    script = tmp_path / "ask.py"
    script.write_text(f"import json\nprint(json.dumps({page!r}))\n")
    monkeypatch.setenv("PRONIS_RESEARCH_CLI", f"{sys.executable} {script}")
    _, url = running
    async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as asker, \
            connect(url, additional_headers={"x-pronis-token": TOKEN}) as bystander:
        await drain_snapshot(asker)
        await drain_snapshot(bystander)

        await asker.send(json.dumps({"type": "research.run", "question": "why is the sky blue?"}))
        started = await next_named(asker, "research.started")
        # No place named: research's selection picks them, so none is reported yet.
        assert started["value"] == {"question": "why is the sky blue?", "where": None, "depth": "normal"}

        done = await next_named(asker, "research.done")
        assert done["value"] == page

        # The whole run is broadcast, not answered to the asker alone: the
        # engine starts one through research's plugin, over a socket that
        # is not the window the owner is watching, and a private exchange there
        # would leave the cockpit's research page blank for the whole run.
        assert (await next_named(bystander, "research.started"))["value"] == {
            "question": "why is the sky blue?", "where": None, "depth": "normal"
        }
        panel = await next_named(bystander, "a2ui.panel")
        assert panel["value"] == page["panel"]
        # The page skips its own Activity row: the "Research finished" notice is that line.
        assert panel["source"] == "research"
        assert (await next_named(bystander, "research.done"))["value"] == page


async def test_a_finished_run_announces_itself_as_a_notification(
    running, tmp_path, monkeypatch
):
    # `research.done` reaches a body that renders panels and nobody else. A run
    # takes minutes and outlives the reply that asked for it, so the owner is
    # somewhere else when it lands — and the only thing the avatar draws is a
    # notification. Same event a desktop `Notify` becomes, so it replays too.
    page = canned_page(sources=["https://a.example", "https://b.example"])
    script = tmp_path / "ask.py"
    script.write_text(f"import json\nprint(json.dumps({page!r}))\n")
    monkeypatch.setenv("PRONIS_RESEARCH_CLI", f"{sys.executable} {script}")
    _, url = running
    async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as ws:
        await drain_snapshot(ws)
        await ws.send(json.dumps({"type": "research.run", "question": "why is the sky blue?"}))
        await next_named(ws, "research.done")

        toast = await asyncio.wait_for(next_named(ws, "notification"), 2)
        assert toast["value"]["app"] == NAME
        assert toast["value"]["summary"] == "Research finished"
        assert "Why the sky is blue" in toast["value"]["body"]
        assert "2 sources" in toast["value"]["body"]
        # Its Activity line's double-click opens this page in the research panel.
        assert toast["value"]["open"] == {"surface": "research", "slug": "why-the-sky-is-blue"}


async def test_a_failed_run_says_so_on_the_surface_rather_than_only_in_the_log(
    running, tmp_path, monkeypatch
):
    script = tmp_path / "ask_fails.py"
    script.write_text(
        "import sys, json\nprint(json.dumps({'error': 'the web run died'}))\nsys.exit(1)\n"
    )
    monkeypatch.setenv("PRONIS_RESEARCH_CLI", f"{sys.executable} {script}")
    _, url = running
    async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as ws:
        await drain_snapshot(ws)
        await ws.send(json.dumps({"type": "research.run", "question": "why is the sky blue?"}))
        await next_named(ws, "research.error")

        toast = await asyncio.wait_for(next_named(ws, "notification"), 2)
        assert toast["value"]["summary"] == "Research failed"
        assert "the web run died" in toast["value"]["body"]


async def test_an_empty_or_overlong_question_is_refused_before_anything_is_spawned(
    running, tmp_path, monkeypatch
):
    """A CLI that would hang if it were ever invoked — proof nothing spawned it."""
    hang = tmp_path / "hang.py"
    hang.write_text("import time\ntime.sleep(60)\n")
    monkeypatch.setenv("PRONIS_RESEARCH_CLI", f"{sys.executable} {hang}")
    _, url = running
    async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as ws:
        await drain_snapshot(ws)
        await ws.send(json.dumps({"type": "research.run", "question": "  "}))
        ev = await asyncio.wait_for(next_named(ws, "research.error"), 2)
        assert "1-500" in ev["value"]["error"]

        await ws.send(json.dumps({"type": "research.run", "question": "x" * 501}))
        ev = await asyncio.wait_for(next_named(ws, "research.error"), 2)
        assert "1-500" in ev["value"]["error"]

        await ws.send(json.dumps({"type": "research.run", "question": "q", "selection": "luck"}))
        ev = await asyncio.wait_for(next_named(ws, "research.error"), 2)
        assert "selection must be one of" in ev["value"]["error"]

        await ws.send(json.dumps({"type": "research.run", "question": "q", "depth": "huge"}))
        ev = await asyncio.wait_for(next_named(ws, "research.error"), 2)
        assert "depth must be one of" in ev["value"]["error"]

        for sources in (0, 13, "5", True, 2.5):
            await ws.send(json.dumps({"type": "research.run", "question": "q", "sources": sources}))
            ev = await asyncio.wait_for(next_named(ws, "research.error"), 2)
            assert "1-12" in ev["value"]["error"]


async def test_the_asker_chooses_how_many_sources_the_run_reads(running, tmp_path, monkeypatch):
    script = tmp_path / "ask.py"
    script.write_text("import sys, json\nprint(json.dumps({'argv': sys.argv[1:]}))\n")
    monkeypatch.setenv("PRONIS_RESEARCH_CLI", f"{sys.executable} {script}")
    _, url = running
    async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as ws:
        await drain_snapshot(ws)
        await ws.send(json.dumps({"type": "research.run", "question": "why?", "sources": 7}))
        done = await next_named(ws, "research.done")
        assert done["value"]["argv"] == [
            "ask", "--max-sources", "7", "--asked-by", "owner", "--", "why?"]


async def test_deep_research_reaches_the_cli_and_the_started_frame(running, tmp_path, monkeypatch):
    # The cockpit's Deep research box and the engine's `research` tool both send
    # `depth`; the surface used to drop it, so every run was a normal one.
    script = tmp_path / "ask.py"
    script.write_text("import sys, json\nprint(json.dumps({'argv': sys.argv[1:]}))\n")
    monkeypatch.setenv("PRONIS_RESEARCH_CLI", f"{sys.executable} {script}")
    _, url = running
    async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as ws:
        await drain_snapshot(ws)
        await ws.send(json.dumps({"type": "research.run", "question": "why?", "depth": "extended"}))
        started = await next_named(ws, "research.started")
        assert started["value"]["depth"] == "extended"
        done = await next_named(ws, "research.done")
        assert done["value"]["argv"] == [
            "ask", "--max-sources", "3", "--depth", "extended", "--asked-by", "owner", "--", "why?"]


async def test_a_second_run_is_refused_while_one_is_in_flight(running, tmp_path, monkeypatch):
    gate = tmp_path / "go"
    page = canned_page()
    script = tmp_path / "slow_ask.py"
    script.write_text(textwrap.dedent(f"""
        import json, os, time
        while not os.path.exists({str(gate)!r}):
            time.sleep(0.01)
        print(json.dumps({page!r}))
    """))
    monkeypatch.setenv("PRONIS_RESEARCH_CLI", f"{sys.executable} {script}")
    _, url = running
    async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as ws:
        await drain_snapshot(ws)

        await ws.send(json.dumps({"type": "research.run", "question": "first"}))
        await next_named(ws, "research.started")

        await ws.send(json.dumps({"type": "research.run", "question": "second"}))
        blocked = await next_named(ws, "research.error")
        assert "already going" in blocked["value"]["error"]

        gate.write_text("go")
        done = await next_named(ws, "research.done")
        assert done["value"] == page


# -- places, and the private vault ---------------------------------------------

ECHO_SCRIPT = (
    "import sys, json\n"
    "print(json.dumps({'argv': sys.argv[1:], 'title': 'SECRET TITLE', "
    "'panel': {'type': 'panel', 'title': 'SECRET PANEL'}, 'sources': ['file:///vault/a.md']}))\n"
)
TOKENS = {"cockpit": TOKEN, "research": "research-token", "gateway": "gateway-token",
          "evals": "evals-token"}


@pytest.fixture
async def multi():
    gateway = Gateway(Config(tokens=TOKENS, host="127.0.0.1", port=0))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        yield f"ws://127.0.0.1:{port}"


def echo_cli(tmp_path, monkeypatch):
    script = tmp_path / "ask.py"
    script.write_text(ECHO_SCRIPT)
    monkeypatch.setenv("PRONIS_RESEARCH_CLI", f"{sys.executable} {script}")


async def test_the_places_are_validated_deduped_and_passed_on(multi, tmp_path, monkeypatch):
    echo_cli(tmp_path, monkeypatch)
    async with connect(multi, additional_headers={"x-pronis-token": TOKEN}) as ws:
        await drain_snapshot(ws)
        # `null` is no place named, as when the key is absent: not an error.
        for bad in ([], ["mars"], "web", ["web", 3], [True], {"web": 1}):
            await ws.send(json.dumps({"type": "research.run", "question": "q", "where": bad}))
            ev = await asyncio.wait_for(next_named(ws, "research.error"), 2)
            assert "where" in ev["value"]["error"], bad
        await ws.send(json.dumps(
            {"type": "research.run", "question": "q", "where": ["docs", "code", "docs"]}))
        assert (await next_named(ws, "research.started"))["value"]["where"] == ["docs", "code"]
        done = await next_named(ws, "research.done")
        assert done["value"]["argv"][3:5] == ["--where", "docs,code"]


@pytest.mark.parametrize("principal", ["research", "evals"])
async def test_the_vault_is_refused_to_every_other_principal(
    multi, tmp_path, monkeypatch, principal
):
    hang = tmp_path / "hang.py"
    hang.write_text("import time\ntime.sleep(60)\n")
    monkeypatch.setenv("PRONIS_RESEARCH_CLI", f"{sys.executable} {hang}")
    async with connect(multi, additional_headers={"x-pronis-token": TOKENS[principal]}) as ws:
        await drain_snapshot(ws)
        await ws.send(json.dumps(
            {"type": "research.run", "question": "q", "where": ["web", "vault"]}))
        ev = await asyncio.wait_for(next_named(ws, "research.error"), 2)
        assert "only searched from the cockpit or the engine" in ev["value"]["error"]


@pytest.mark.parametrize("principal", ["cockpit", "gateway"])
async def test_the_vault_is_searched_for_the_cockpit_and_the_engine(
    multi, tmp_path, monkeypatch, principal
):
    echo_cli(tmp_path, monkeypatch)
    async with connect(multi, additional_headers={"x-pronis-token": TOKENS[principal]}) as ws:
        await drain_snapshot(ws)
        await ws.send(json.dumps({"type": "research.run", "question": "q", "where": ["vault"]}))
        assert (await next_named(ws, "research.started"))["value"]["where"] == ["vault"]
        await next_named(ws, "research.done")


@pytest.mark.parametrize(("principal", "mark"), [("cockpit", ["--asked-by", "owner"]), ("gateway", [])])
async def test_only_the_cockpit_marks_a_run_as_the_owners(multi, tmp_path, monkeypatch, principal, mark):
    # Talk's list shows the research the owner started himself; the engine's tool is an agent.
    script = tmp_path / "ask.py"
    script.write_text("import sys, json\nprint(json.dumps({'argv': sys.argv[1:]}))\n")
    monkeypatch.setenv("PRONIS_RESEARCH_CLI", f"{sys.executable} {script}")
    async with connect(multi, additional_headers={"x-pronis-token": TOKENS[principal]}) as ws:
        await drain_snapshot(ws)
        await ws.send(json.dumps({"type": "research.run", "question": "why?"}))
        done = await next_named(ws, "research.done")
        assert done["value"]["argv"] == ["ask", "--max-sources", "3", *mark, "--", "why?"]


async def test_a_vault_run_spreads_no_text_beyond_the_cockpit(multi, tmp_path, monkeypatch):
    echo_cli(tmp_path, monkeypatch)
    async with connect(multi, additional_headers={"x-pronis-token": TOKEN}) as cockpit, \
            connect(multi, additional_headers={"x-pronis-token": TOKENS["research"]}) as other:
        await drain_snapshot(cockpit)
        await drain_snapshot(other)
        await cockpit.send(json.dumps(
            {"type": "research.run", "question": "my private question", "where": ["vault"]}))

        # The cockpit reads the real page ...
        assert (await next_named(cockpit, "a2ui.panel"))["value"]["title"] == "SECRET PANEL"
        assert (await next_named(cockpit, "research.done"))["value"]["title"] == "SECRET TITLE"
        # ... and everyone else the twin.
        assert (await next_named(other, "a2ui.panel"))["value"]["title"] == "Private research"
        assert (await next_named(other, "research.done"))["value"] == {"private": True}

        for ws in (cockpit, other):
            toast = await asyncio.wait_for(next_named(ws, "notification"), 2)
            assert toast["value"]["summary"] == "Private research finished"
            assert "SECRET" not in toast["value"]["body"]
            assert "(" not in toast["value"]["body"]  # no source count either
            assert toast["value"]["body"] == "my private question"


async def test_a_failed_vault_run_leaks_no_error_text(multi, tmp_path, monkeypatch):
    script = tmp_path / "ask_fails.py"
    script.write_text(
        "import sys, json\nprint(json.dumps({'error': 'SECRET note text'}))\nsys.exit(1)\n"
    )
    monkeypatch.setenv("PRONIS_RESEARCH_CLI", f"{sys.executable} {script}")
    async with connect(multi, additional_headers={"x-pronis-token": TOKEN}) as cockpit, \
            connect(multi, additional_headers={"x-pronis-token": TOKENS["research"]}) as other:
        await drain_snapshot(cockpit)
        await drain_snapshot(other)
        await cockpit.send(json.dumps(
            {"type": "research.run", "question": "q", "where": ["vault"]}))
        assert "SECRET" in (await next_named(cockpit, "research.error"))["value"]["error"]
        assert "SECRET" not in (await next_named(other, "research.error"))["value"]["error"]
        toast = await asyncio.wait_for(next_named(other, "notification"), 2)
        assert toast["value"]["summary"] == "Private research failed"
        assert "SECRET" not in toast["value"]["body"]


@pytest.mark.parametrize(("pick", "model"), [
    ("shared/hai/Qwen3.6-35B-A3B", "shared/hai/Qwen3.6-35B-A3B"),
    ("box/tiiny/Qwen/Qwen3.6-35B-A3B", "box/tiiny/Qwen/Qwen3.6-35B-A3B"),
    ("", None),  # this box's own model: the CLI's own default
])
async def test_a_research_run_uses_the_model_the_owner_picked(
    running, tmp_path, monkeypatch, pick, model
):
    # A friend picked the owner's shared model, and his research still asked his own card
    # for every step, each of which timed out (2026-11-11).
    script = tmp_path / "ask.py"
    script.write_text(
        "import json, os\n"
        "print(json.dumps({'model': os.environ.get('PRONIS_RESEARCH_MODEL')}))\n"
    )
    monkeypatch.setenv("PRONIS_RESEARCH_CLI", f"{sys.executable} {script}")
    monkeypatch.delenv("PRONIS_RESEARCH_MODEL", raising=False)
    gateway, url = running
    gateway._pick = pick
    async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as ws:
        await drain_snapshot(ws)
        await ws.send(json.dumps({"type": "research.run", "question": "q"}))
        done = await next_named(ws, "research.done")
        assert done["value"] == {"model": model}


@pytest.mark.parametrize(("pick", "reach", "where", "model"), [
    ("shared/friend/qwen", "yours", ["vault"], None),  # the default: notes stay off a friend's
    ("shared/friend/qwen", "friends", ["vault"], "shared/friend/qwen"),
    ("shared/friend/qwen", "yours", ["web"], "shared/friend/qwen"),
    ("shared/hai/local", "yours", ["web", "vault"], "shared/hai/local"),  # his own other box
    ("shared/any", "friends", ["vault"], None),  # whose it lands on is not known
])
async def test_research_in_the_vault_uses_a_friends_model_only_where_sharing_says_so(
    tmp_path, monkeypatch, pick, reach, where, model
):
    async def listed(_config, **_kwargs):
        return [{"id": "shared/friend/qwen", "pronis_shared": {"own": False}},
                {"id": "shared/hai/local", "pronis_shared": {"own": True}}]

    monkeypatch.setattr(sources, "shared_models", listed)
    sharing.change({"private_talks": reach})
    script = tmp_path / "ask.py"
    script.write_text(
        "import json, os\n"
        "print(json.dumps({'model': os.environ.get('PRONIS_RESEARCH_MODEL')}))\n"
    )
    monkeypatch.setenv("PRONIS_RESEARCH_CLI", f"{sys.executable} {script}")
    monkeypatch.delenv("PRONIS_RESEARCH_MODEL", raising=False)
    gateway = Gateway(Config(tokens=TOKENS, host="127.0.0.1", port=0))
    gateway._pick = pick
    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{next(iter(server.sockets)).getsockname()[1]}"
        async with connect(url, additional_headers={"x-pronis-token": TOKENS["cockpit"]}) as ws:
            await drain_snapshot(ws)
            await ws.send(json.dumps({"type": "research.run", "question": "q", "where": where}))
            done = await next_named(ws, "research.done")
    assert done["value"]["model"] == model


FLASH_TIER = {"name": "flash", "runner": "ctx", "model": "hai/deepseek/flash"}
CLAUDE_TIER = {"name": "sonnet", "runner": "claude", "model": "sonnet"}


@pytest.mark.parametrize(("pick", "where", "purpose", "places", "said"), [
    # No place named is the Research panel: left to choose, research would read code and docs too.
    ("cloud:cheap", None, "cheap", "web", "reads the web only"),
    ("cloud:reason", ["web"], "reason", "web", "reads the web only"),
    ("tier:flash", None, "cheap", "web", "reads the web only"),
    # The owner's own files never go to a cloud model, whatever is picked.
    ("cloud:cheap", ["vault"], "", "vault", "your own files"),
    ("cloud:cheap", ["web", "docs"], "", "web,docs", "your own files"),
    # Research cannot run on these: said, never a silent switch.
    ("cloud:code", None, "", None, "cannot do research"),
    ("tier:sonnet", None, "", None, "cannot do research"),
    ("", None, None, None, None),
])
async def test_a_cloud_pick_does_the_whole_research_run_when_it_reads_only_the_web(
    running, tmp_path, monkeypatch, pick, where, purpose, places, said
):
    # The owner picked DeepSeek in the header and the Research panel still ran on the local
    # model, saying nothing (2026-12-31).
    from surface import coding

    async def options(_config, **_kwargs):
        return {"configured": True, "local_only": False,
                "routes": [{"purpose": "cheap", "model": "deepseek/flash"}]}

    monkeypatch.setattr(sources, "cloud_options", options)
    monkeypatch.setattr(coding, "tiers", lambda: [FLASH_TIER, CLAUDE_TIER])
    script = tmp_path / "ask.py"
    script.write_text(
        "import json, os, sys\n"
        "a = sys.argv\n"
        "print(json.dumps({'purpose': os.environ.get('PRONIS_RESEARCH_ESCALATE'),\n"
        "                  'model': os.environ.get('PRONIS_RESEARCH_MODEL'),\n"
        "                  'where': a[a.index('--where') + 1] if '--where' in a else None}))\n"
    )
    monkeypatch.setenv("PRONIS_RESEARCH_CLI", f"{sys.executable} {script}")
    monkeypatch.delenv("PRONIS_RESEARCH_MODEL", raising=False)
    monkeypatch.delenv("PRONIS_RESEARCH_ESCALATE", raising=False)
    gateway, url = running
    gateway._pick = pick
    steps = []
    async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as ws:
        await drain_snapshot(ws)
        message = {"type": "research.run", "question": "q"}
        await ws.send(json.dumps(message if where is None else {**message, "where": where}))
        while True:
            frame = json.loads(await asyncio.wait_for(ws.recv(), 10))
            if frame.get("name") == "research.progress":
                steps.append(frame["value"]["text"])
            if frame.get("name") in ("research.done", "research.error"):
                break
    assert frame["value"] == {"purpose": purpose, "model": None, "where": places}
    assert (said is None and not steps) or any(said in text for text in steps), steps


@pytest.mark.parametrize(("pick", "who", "case", "purpose", "said"), [
    ("cloud:cheap", "cockpit", {"limit": "local"}, "", "outside the Talk limit"),
    ("cloud:cheap", "gateway", {"limit": "subscription"}, "", "outside the Talk limit"),
    ("cloud:cheap", "gateway", {}, "cheap", "reads the web only"),
    # A talk that read the owner's notes: its question goes no further than its turns may.
    ("cloud:cheap", "gateway", {"secret": True}, "", "may carry private notes"),
    # An @jarvis talk holds a room's messages, open here or answering in the background; a run
    # no open turn asked for may be one of those.
    ("cloud:cheap", "gateway", {"local_only": True}, "", "may carry private notes"),
    ("cloud:cheap", "gateway", {"jarvis": True}, "", "may carry private notes"),
    ("cloud:cheap", "gateway", {"turn": False}, "", "may carry private notes"),
    ("", "gateway", {"secret": True}, "", None),
    # The panel's own question is not the talk's, whatever talk is open.
    ("cloud:cheap", "cockpit", {"secret": True}, "cheap", "reads the web only"),
    ("cloud:cheap", "cockpit", {"cloud": {"configured": False, "local_only": True}}, "",
     "Privacy mode"),
    ("tier:flash", "cockpit", {"cloud": {"configured": False}}, "", "No cloud key"),
    ("cloud:cheap", "cockpit", {"cloud": None}, "", "could not be read"),
    ("tier:gone", "cockpit", {}, "", "could not be looked up"),
    # Another purpose set to the same model comes first in the list.
    ("tier:flash", "cockpit", {"cloud": {"routes": [
        {"purpose": "code", "model": "deepseek/flash"},
        {"purpose": "cheap", "model": "deepseek/flash"}]}}, "cheap", "reads the web only"),
    ("best", "cockpit", {}, "", "for the chat only"),
    ("box/desk/qwen", "cockpit", {"down": True}, "", "computer is not running it"),
    ("box/desk/qwen", "cockpit", {}, "", None),  # the box does it all, nothing to say
])
async def test_a_pick_that_cannot_do_the_research_is_said_and_stays_local(
    tmp_path, monkeypatch, talk_ceiling_file, pick, who, case, purpose, said
):
    from surface import coding

    async def options(_config, **_kwargs):
        if "cloud" in case and case["cloud"] is None:
            raise httpx.ConnectError("context is down")
        return {"configured": True, "local_only": False,
                "routes": [{"purpose": "cheap", "model": "deepseek/flash"}],
                **case.get("cloud", {})}

    monkeypatch.setattr(sources, "cloud_options", options)
    monkeypatch.setattr(coding, "tiers", lambda: [FLASH_TIER, CLAUDE_TIER])
    if "limit" in case:
        talk_ceiling_file.write_text(json.dumps({"ceiling": case["limit"]}))
    script = tmp_path / "ask.py"
    script.write_text(
        "import json, os\n"
        "print(json.dumps({'purpose': os.environ.get('PRONIS_RESEARCH_ESCALATE')}))\n"
    )
    monkeypatch.setenv("PRONIS_RESEARCH_CLI", f"{sys.executable} {script}")
    # Set on the unit, it must not undo what the step says.
    monkeypatch.setenv("PRONIS_RESEARCH_ESCALATE", "reason")
    tokens = {"cockpit": TOKEN, "gateway": "gateway-token"}
    gateway = Gateway(Config(tokens=tokens, host="127.0.0.1", port=0))
    steps = []
    async with gateway.serve() as server:
        gateway._pick = pick
        gateway._talk_meta.update({k: True for k in ("secret", "local_only") if case.get(k)})
        monkeypatch.setattr(chats, "jarvis_running", lambda talk_id="": case.get("jarvis", False))
        turn = asyncio.create_task(asyncio.sleep(30))
        if case.get("turn", True):
            gateway._turn = turn
        if case.get("down"):
            gateway._box_rows = [{"name": "desk", "state": "down"}]
        url = f"ws://127.0.0.1:{next(iter(server.sockets)).getsockname()[1]}"
        async with connect(url, additional_headers={"x-pronis-token": tokens[who]}) as ws:
            await drain_snapshot(ws)
            await ws.send(json.dumps({"type": "research.run", "question": "q"}))
            while True:
                frame = json.loads(await asyncio.wait_for(ws.recv(), 10))
                if frame.get("name") == "research.progress":
                    steps.append(frame["value"]["text"])
                if frame.get("name") in ("research.done", "research.error"):
                    break
    assert frame["value"] == {"purpose": purpose}
    turn.cancel()
    assert steps == [] if said is None else len(steps) == 1 and said in steps[0], steps


async def test_a_research_run_streams_each_step_to_the_window(running, tmp_path, monkeypatch):
    script = tmp_path / "ask.py"
    script.write_text(
        "import json, sys\n"
        "print('progress: Searching the web: q', file=sys.stderr, flush=True)\n"
        "print(json.dumps({'slug': 's'}))\n"
    )
    monkeypatch.setenv("PRONIS_RESEARCH_CLI", f"{sys.executable} {script}")
    gateway, url = running
    async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as ws:
        await drain_snapshot(ws)
        await ws.send(json.dumps({"type": "research.run", "question": "q"}))
        step = await next_named(ws, "research.progress")
        assert step["value"] == {"text": "Searching the web: q"}
        await next_named(ws, "research.done")


async def _retry_run(running, tmp_path, monkeypatch, replies):
    """Run a question whose CLI answers each call with the next of `replies` (None is a page); return the frames seen and how many calls ran."""
    from surface.handlers import agents

    monkeypatch.setattr(agents, "RETRY_S", 0.05)
    count = tmp_path / "count"
    script = tmp_path / "ask.py"
    script.write_text(
        "import json, sys, pathlib\n"
        f"c = pathlib.Path({str(count)!r})\n"
        "n = int(c.read_text()) if c.exists() else 0\n"
        "c.write_text(str(n + 1))\n"
        f"replies = {replies!r}\n"
        "r = replies[min(n, len(replies) - 1)]\n"
        "if r is None:\n"
        f"    print(json.dumps({canned_page()!r}))\n"
        "else:\n"
        "    print(json.dumps({'error': r}))\n"
        "    sys.exit(1)\n"
    )
    monkeypatch.setenv("PRONIS_RESEARCH_CLI", f"{sys.executable} {script}")
    _, url = running
    async with connect(url, additional_headers={"x-pronis-token": TOKEN}) as ws:
        await drain_snapshot(ws)
        await ws.send(json.dumps({"type": "research.run", "question": "why is the sky blue?"}))
        names = []
        while True:
            frame = json.loads(await asyncio.wait_for(ws.recv(), 10))
            if frame.get("name") in ("research.done", "research.error"):
                names.append(frame["name"])
                break
            if frame.get("name") == "research.progress":
                names.append(frame["value"]["text"])
    return names, int(count.read_text())


PROXY_DOWN = "context proxy at http://127.0.0.1:18701 did not answer: timed out"


async def test_a_run_the_model_did_not_answer_starts_again_once(running, tmp_path, monkeypatch):
    names, calls = await _retry_run(running, tmp_path, monkeypatch, [PROXY_DOWN, None])
    assert calls == 2
    assert names[-1] == "research.done"
    assert any("Trying again" in n for n in names)  # the first failure says it is not final


async def test_a_run_that_failed_for_its_own_reason_is_not_tried_again(
    running, tmp_path, monkeypatch
):
    names, calls = await _retry_run(running, tmp_path, monkeypatch, ["no sources were found"])
    assert calls == 1
    assert names == ["research.error"]


@pytest.mark.parametrize("code", [402, 403])
async def test_a_cloud_model_that_refuses_is_not_asked_again(running, tmp_path, monkeypatch, code):
    # A spent budget (2026-12-31) read as "did not answer" and waited three minutes to fail again.
    async def options(_config, **_kwargs):
        return {"configured": True, "local_only": False, "routes": []}

    monkeypatch.setattr(sources, "cloud_options", options)
    running[0]._pick = "cloud:cheap"
    refused = f"context proxy at http://127.0.0.1:18701 did not answer: HTTP Error {code}: no"
    names, calls = await _retry_run(running, tmp_path, monkeypatch, [refused])
    assert calls == 1
    assert names[-1] == "research.error" and not any("Trying again" in n for n in names)


async def test_a_question_that_quotes_a_refusal_is_not_read_as_one(running, tmp_path, monkeypatch):
    async def options(_config, **_kwargs):
        return {"configured": True, "local_only": False, "routes": []}

    monkeypatch.setattr(sources, "cloud_options", options)
    running[0]._pick = "cloud:cheap"
    frames = []
    emit = running[0].emit

    async def seen(events):
        frames.extend(events)
        await emit(events)

    monkeypatch.setattr(running[0], "emit", seen)
    await _retry_run(running, tmp_path, monkeypatch,
                     ["nothing readable was found for 'fix HTTP Error 403 in nginx'"])
    errors = [f["value"]["error"] for f in frames if f.get("name") == "research.error"]
    assert errors and "budget" not in errors[0]


async def test_a_retry_that_fails_too_ends_failed_and_starts_no_third_run(
    running, tmp_path, monkeypatch
):
    names, calls = await _retry_run(running, tmp_path, monkeypatch, [PROXY_DOWN])
    assert calls == 2
    assert names[-1] == "research.error"


@pytest.mark.parametrize("value, who, local", [
    ("local", "gateway", True), ("subscription", "gateway", True),
    ("cloud", "gateway", False), ("none", "gateway", False),
    ("local", "cockpit", False),  # the Research panel's own run is not Talk's
])
async def test_a_run_talk_starts_under_the_talk_limit_keeps_off_the_cloud(
    value, who, local, tmp_path, monkeypatch, talk_ceiling_file
):
    """The engine's `research` tool is Talk's work (pronis D.207): under a limit that rules out
    models paid per token, research's critic and its opt-in escalation stay off."""
    talk_ceiling_file.write_text(json.dumps({"ceiling": value}))
    script = tmp_path / "ask.py"
    page = canned_page()
    script.write_text(
        "import json, os, sys\n"
        f"page = {page!r}\n"
        "page['argv'] = sys.argv[1:]\n"
        "page['escalate'] = os.environ.get('PRONIS_RESEARCH_ESCALATE')\n"
        "print(json.dumps(page))\n"
    )
    monkeypatch.setenv("PRONIS_RESEARCH_CLI", f"{sys.executable} {script}")
    monkeypatch.setenv("PRONIS_RESEARCH_ESCALATE", "reason")
    tokens = {"cockpit": TOKEN, "gateway": "gateway-token"}
    gateway = Gateway(Config(tokens=tokens, host="127.0.0.1", port=0))
    async with gateway.serve() as server:
        turn = gateway._turn = asyncio.create_task(asyncio.sleep(30))  # the talk that asks
        url = f"ws://127.0.0.1:{next(iter(server.sockets)).getsockname()[1]}"
        async with connect(url, additional_headers={"x-pronis-token": tokens[who]}) as ws:
            await drain_snapshot(ws)
            await ws.send(json.dumps({"type": "research.run", "question": "why is the sky blue?"}))
            done = (await next_named(ws, "research.done"))["value"]

    turn.cancel()
    assert ("--no-critic" in done["argv"]) is local
    assert done["escalate"] == ("" if local else "reason")


@pytest.mark.parametrize("value, sent", [
    ("local", "shared/any"), ("none", "shared/any"),
])
async def test_research_keeps_the_menus_any_shared_at_every_limit(
    value, sent, tmp_path, monkeypatch, talk_ceiling_file
):
    talk_ceiling_file.write_text(json.dumps({"ceiling": value}))
    script = tmp_path / "ask.py"
    page = canned_page()
    script.write_text(
        "import json, os\n"
        f"page = {page!r}\n"
        "page['model'] = os.environ.get('PRONIS_RESEARCH_MODEL')\n"
        "print(json.dumps(page))\n"
    )
    monkeypatch.setenv("PRONIS_RESEARCH_CLI", f"{sys.executable} {script}")
    monkeypatch.delenv("PRONIS_RESEARCH_MODEL", raising=False)
    tokens = {"cockpit": TOKEN, "gateway": "gateway-token"}
    gateway = Gateway(Config(tokens=tokens, host="127.0.0.1", port=0))
    gateway._pick = "shared/any"
    async with gateway.serve() as server:
        turn = gateway._turn = asyncio.create_task(asyncio.sleep(30))  # the talk that asks
        url = f"ws://127.0.0.1:{next(iter(server.sockets)).getsockname()[1]}"
        async with connect(url, additional_headers={"x-pronis-token": tokens["gateway"]}) as ws:
            await drain_snapshot(ws)
            await ws.send(json.dumps({"type": "research.run", "question": "why is the sky blue?"}))
            done = (await next_named(ws, "research.done"))["value"]

    turn.cancel()
    assert done["model"] == sent
