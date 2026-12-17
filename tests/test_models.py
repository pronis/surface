"""The model picker: what may answer, and what picking one actually does."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from surface import boxes, choices, coding, models, sources
from surface.config import COCKPIT, GATEWAY, SURFACE, Config
from surface.gateway import Gateway, _Client
from surface.handlers import models as models_area

GATEWAY_TOKEN = "gateway-secret"
SURFACE_TOKEN = "surface-secret"
LEDGER = {
    "configured": True,
    "local_only": False,
    "routes": [{"purpose": "reason", "model": "deepseek/deepseek-v4-flash"}],
}


def config() -> Config:
    return Config(
        tokens={GATEWAY: GATEWAY_TOKEN, SURFACE: SURFACE_TOKEN, COCKPIT: "c"},
        host="127.0.0.1",
        port=0,
    )


@pytest.fixture(autouse=True)
def no_real_lane(monkeypatch):
    """The menu asks the coding lane for its tiers: never by running the real one."""
    monkeypatch.setattr(coding, "tiers", lambda argv=None: [])


@pytest.fixture
def models_dir(tmp_path, monkeypatch):
    for name in ("NVIDIA-Nemotron-3-Nano-4B.gguf", "Qwen3-0.6B-Q8_0.gguf", "notes.txt"):
        (tmp_path / name).write_text("x")
    monkeypatch.setattr(models, "MODELS_DIR", tmp_path)
    return tmp_path


def test_the_menu_lists_the_ggufs_on_disk_and_marks_the_loaded_one(models_dir):
    listed = models.local_models(str(models_dir / "Qwen3-0.6B-Q8_0.gguf"))

    assert [m["name"] for m in listed] == [
        "NVIDIA-Nemotron-3-Nano-4B.gguf", "Qwen3-0.6B-Q8_0.gguf",
    ]
    assert [m["active"] for m in listed] == [False, True]


def test_a_model_the_directory_does_not_hold_is_refused(models_dir, tmp_path):
    """The choice arrives from the page and is written into a systemd drop-in."""
    outsider = tmp_path.parent / "elsewhere.gguf"
    outsider.write_text("x")

    with pytest.raises(ValueError):
        models.resolve_local(models.LOCAL_PREFIX + str(outsider))


async def test_picking_a_local_model_points_the_unit_at_it_and_restarts_it_if_loaded(
    models_dir, tmp_path, monkeypatch
):
    ran: list[tuple[str, ...]] = []
    drop_in = tmp_path / "drop" / "override.conf"
    monkeypatch.setattr(models, "DROP_IN", drop_in)
    monkeypatch.setattr(models, "_systemctl", lambda *args: _noop(ran, args))

    await models.select_local(models.LOCAL_PREFIX + str(models_dir / "Qwen3-0.6B-Q8_0.gguf"))

    assert f"Environment=LLAMA_MODEL={models_dir / 'Qwen3-0.6B-Q8_0.gguf'}" in drop_in.read_text()
    # `try-restart`: the server stops itself when idle (StopWhenUnneeded), so a plain
    # restart of a stopped one would load the model only for systemd to stop it again.
    # The socket is started because "no model" stops it.
    assert ran == [("daemon-reload",), ("start", models.SOCKET), ("try-restart", models.UNIT)]


async def _noop(ran: list, args: tuple) -> None:
    ran.append(args)


async def test_the_cloud_routes_are_read_under_the_surface_principal():
    seen: list[httpx.Request] = []

    def context(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=LEDGER)

    options = await sources.cloud_options(config(), transport=httpx.MockTransport(context))

    assert seen[0].headers["authorization"] == f"Bearer {SURFACE_TOKEN}"
    assert options["configured"] is True
    assert options["routes"] == [
        {"id": "cloud:reason", "purpose": "reason", "model": "deepseek/deepseek-v4-flash"}
    ]


async def test_a_privacy_locked_box_offers_no_cloud_route():
    """`local_only` is context refusing to build the upstream at all."""
    transport = httpx.MockTransport(
        lambda _r: httpx.Response(200, json={**LEDGER, "local_only": True})
    )

    options = await sources.cloud_options(config(), transport=transport)

    assert options["configured"] is False


async def test_a_cloud_pick_leaves_by_the_escalation_lane_as_the_gateway():
    seen: list[httpx.Request] = []

    def context(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={
            "id": "chatcmpl-cloud-1",
            "choices": [{"message": {"role": "assistant", "content": "the answer"},
                         "finish_reason": "stop"}],
            "usage": {"total_tokens": 12},
        })

    sources._engine_model = None
    frames = [
        frame
        async for frame in sources.chat_frames(
            config(),
            {"type": "chat", "model": "cloud:reason",
             "messages": [{"role": "user", "content": "hi"}]},
            transport=httpx.MockTransport(context),
        )
    ]

    assert seen[0].url.path == "/v1/chat/completions"
    assert str(seen[0].url).startswith(sources.CONTEXT_URL)
    assert seen[0].headers["x-pronis-escalate"] == "reason"
    assert seen[0].headers["authorization"] == f"Bearer {GATEWAY_TOKEN}"
    assert json.loads(seen[0].content)["messages"] == [{"role": "user", "content": "hi"}]
    # One chunk, shaped like the stream's: START/CONTENT/END all fold out of it.
    assert len(frames) == 1
    assert frames[0]["choices"][0]["delta"]["content"] == "the answer"
    assert frames[0]["choices"][0]["finish_reason"] == "stop"


async def test_a_refused_escalation_is_raised_in_context_own_words():
    transport = httpx.MockTransport(lambda _r: httpx.Response(
        402, json={"error": {"message": "per-day cap reached"}}
    ))

    with pytest.raises(RuntimeError, match="per-day cap reached"):
        async for _ in sources.chat_frames(
            config(), {"model": "cloud:reason", "messages": []}, transport=transport
        ):
            pass


async def test_only_the_cockpit_may_choose_the_model():
    """A local pick restarts a systemd unit, and the metered terminal's child
    holds the surface token — same reason the agent policy is the cockpit's."""
    gateway = Gateway(config())

    with pytest.raises(PermissionError):
        await gateway.select_model(_Client(SURFACE), {"model": "cloud:reason"})


async def test_a_cloud_purpose_nobody_pinned_is_refused(monkeypatch):
    gateway = Gateway(config())
    monkeypatch.setattr(sources, "cloud_options", _options)

    with pytest.raises(ValueError):
        await gateway.select_model(_Client(COCKPIT), {"model": "cloud:invent-one"})
    assert gateway._pick == ""


async def _options(_config, **_kwargs) -> dict:
    return {"configured": True, "local_only": False,
            "routes": [{"id": "cloud:reason", "purpose": "reason", "model": "m"}]}


async def test_a_chosen_cloud_route_carries_the_next_turn(models_dir, monkeypatch):
    """The pick is the box's, not the client's: it reaches the engine call as the
    request's model, which is what `chat_frames` branches on."""
    gateway = Gateway(config())
    monkeypatch.setattr(sources, "cloud_options", _options)
    monkeypatch.setattr(sources, "engine_model", _engine_model)
    sent: list[dict] = []

    async def chat(request, **_):
        sent.append(request)
        return
        yield  # pragma: no cover - an empty async generator

    gateway._chat = chat
    menu = await gateway.select_model(_Client(COCKPIT), {"model": "cloud:reason"})
    assert menu["selected"] == "cloud:reason"

    await gateway.run_chat({"messages": [{"role": "user", "content": "hi"}]})
    assert sent[0]["model"] == "cloud:reason"

    # And back to local: the pick is cleared, so the engine answers again.
    monkeypatch.setattr(models, "select_local", _select_local)
    await gateway.select_model(
        _Client(COCKPIT),
        {"model": models.LOCAL_PREFIX + str(models_dir / "Qwen3-0.6B-Q8_0.gguf")},
    )
    await gateway.run_chat({"messages": [{"role": "user", "content": "hi"}]})
    assert "model" not in sent[1]


async def test_the_compose_box_switch_steers_the_turn_on_the_loaded_gguf(monkeypatch):
    """Agent is the engine chat; one completion is a context call (`local`). A cloud or
    subscription pick has only one completion, so the switch cannot turn it into an agent."""
    gateway = Gateway(config())
    monkeypatch.setattr(sources, "cloud_options", _options)
    monkeypatch.setattr(sources, "engine_model", _engine_model)
    sent: list[dict] = []

    async def chat(request, **_):
        sent.append(request)
        return
        yield  # pragma: no cover - an empty async generator

    gateway._chat = chat
    turn = {"messages": [{"role": "user", "content": "hi"}]}
    await gateway.run_chat(turn)
    assert "model" not in sent[-1]

    menu = await gateway.select_chat_mode(_Client(COCKPIT), {"mode": "completion"})
    assert menu["chat"] == {"mode": "completion", "modes": ["agent", "completion"]}
    await gateway.run_chat(turn)
    assert sent[-1]["model"] == "local"
    # Kept across a restart, like the pick.
    assert Gateway(config())._chat_mode() == "completion"

    await gateway.select_chat_mode(_Client(COCKPIT), {"mode": "agent"})
    await gateway.run_chat(turn)
    assert "model" not in sent[-1]

    menu = await gateway.select_model(_Client(COCKPIT), {"model": "cloud:reason"})
    assert menu["chat"] == {"mode": "completion", "modes": ["completion"]}
    with pytest.raises(ValueError):
        await gateway.select_chat_mode(_Client(COCKPIT), {"mode": "agent"})
    with pytest.raises(PermissionError):
        await gateway.select_chat_mode(_Client(SURFACE), {"mode": "completion"})


async def test_a_local_one_completion_goes_to_context_as_the_surface():
    seen: list[httpx.Request] = []

    def context(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={
            "choices": [{"message": {"content": "local answer"}, "finish_reason": "stop"}]})

    frames = [frame async for frame in sources.chat_frames(
        config(), {"type": "chat", "model": "local",
                   "messages": [{"role": "user", "content": "hi"}]},
        transport=httpx.MockTransport(context))]

    assert seen[0].url.path == "/v1/chat/completions"
    assert seen[0].headers["authorization"] == f"Bearer {SURFACE_TOKEN}"
    body = json.loads(seen[0].content)
    assert body["model"] == "own-local" and body["messages"] == [{"role": "user", "content": "hi"}]
    # Thinking is context's to switch on for the `chat` task, so the body names none.
    assert "chat_template_kwargs" not in body
    assert seen[0].headers["x-pronis-task"] == "chat"
    assert frames[0]["choices"][0]["delta"]["content"] == "local answer"


async def _engine_model(_config, **_kwargs) -> str:
    # What `/v1/info` really answers on this composition: llama-server's alias
    # (`LLAMA_ARG_ALIAS=hai-local`), never a path. A fake that returned a path here is
    # what let the menu ship marking nothing.
    return "hai-local"


async def _select_local(_choice: str) -> None:
    await asyncio.sleep(0)


#: `systemctl --user show -p Environment pronis-llama-server.service`, recorded verbatim
#: from a box running the composition (2026-09-18).
SHOWN = (
    "Environment=LLAMA_MODEL=/home/a/Documents/models/NVIDIA-Nemotron-3-Nano-4B-UD-Q4_K_XL.gguf "
    "LLAMA_PORT=18703 LLAMA_CTX_SIZE=32768 LLAMA_NGL=99 LLAMA_ARG_REASONING=off "
    "LLAMA_ARG_ALIAS=hai-local\n"
)


def test_the_loaded_gguf_is_read_out_of_the_units_environment():
    assert models.model_in_environment(SHOWN) == (
        "/home/a/Documents/models/NVIDIA-Nemotron-3-Nano-4B-UD-Q4_K_XL.gguf"
    )
    assert models.model_in_environment("Environment=LLAMA_PORT=18703\n") is None


async def test_the_menu_marks_the_loaded_model_although_the_engine_answers_an_alias(
    models_dir, monkeypatch
):
    """The regression: `/v1/info` names the alias, so matching `active` against the paths
    on disk marked nothing and the cockpit's menu drew itself blank."""
    loaded = models_dir / "Qwen3-0.6B-Q8_0.gguf"
    monkeypatch.setattr(sources, "engine_model", _engine_model)
    monkeypatch.setattr(models, "loaded_model", lambda: _loaded(str(loaded)))
    monkeypatch.setattr(models, "server_running", lambda: _loaded(True))
    monkeypatch.setattr(sources, "cloud_options", _options)

    menu = await models_area.model_menu(Gateway(config()))

    assert menu["selected"] == models.LOCAL_PREFIX + str(loaded)
    assert [m["active"] for m in menu["local"]] == [False, True]


async def _loaded(path: str) -> str:
    return path


async def test_no_model_stops_the_backend_and_the_menu_says_so(models_dir, monkeypatch):
    """"No model" frees what llama-server holds: a stop, not a drop-in, so the next boot
    brings the default model back and "none" is never what the box starts on. The socket
    stops with it, or the next request would load the model straight back."""
    ran: list[tuple[str, ...]] = []
    monkeypatch.setattr(models, "_systemctl", lambda *args: _noop(ran, args))
    monkeypatch.setattr(sources, "engine_model", _engine_model)
    monkeypatch.setattr(sources, "cloud_options", _options)
    monkeypatch.setattr(models, "loaded_model", lambda: _loaded(models.NONE))
    monkeypatch.setattr(models, "server_running", lambda: _loaded(False))
    gateway = Gateway(config())
    gateway._pick = "cloud:reason"

    menu = await gateway.select_model(_Client(COCKPIT), {"model": models.NONE})

    assert ran == [("stop", models.SOCKET, models.PROXY, models.UNIT)]
    assert gateway._pick == ""
    assert menu["selected"] == models.NONE
    assert not any(m["active"] for m in menu["local"])


BACKENDS = ("pronis-llama-server.service", "pronis-llama-embed.service")
PROXY = "pronis-llama-proxy.service"
EMBED_PROXY = "pronis-llama-embed-proxy.service"


async def test_load_when_needed_toggles_idle_sleep_on_both_backends(
    models_dir, tmp_path, monkeypatch
):
    """"Load when needed" lets llama-server unload after idle and reload on the next
    request (`--sleep-idle-seconds`); the embedder sleeps too, or its VRAM alone keeps
    the GPU awake. `try-restart`, so a backend stopped by "no model" stays stopped."""
    ran: list[tuple[str, ...]] = []
    units = tmp_path / "units"
    monkeypatch.setattr(models, "DROP_IN", units / f"{models.UNIT}.d" / "override.conf")
    monkeypatch.setattr(models, "_systemctl", lambda *args: _noop(ran, args))
    monkeypatch.setattr(models, "loaded_model", lambda: _loaded("/m/a.gguf"))
    monkeypatch.setattr(models, "server_running", lambda: _loaded(True))
    monkeypatch.setattr(sources, "engine_model", _engine_model)
    monkeypatch.setattr(sources, "cloud_options", _options)
    gateway = Gateway(config())

    menu = await gateway.select_model(_Client(COCKPIT), {"model": models.ON_DEMAND})

    assert menu["on_demand"] is True
    sleep = f'"LLAMA_SLEEP_ARGS=--sleep-idle-seconds {models.SLEEP_IDLE_S + 30}"'
    for unit in BACKENDS:
        assert sleep in (tmp_path / "units" / f"{unit}.d" / "sleep.conf").read_text()
    # A sleeping llama-server still keeps the NVIDIA card out of runtime D3 (measured
    # 2026-10-07), so the proxy exits after the same idle time and the server stops with it.
    proxy = (units / f"{PROXY}.d" / "sleep.conf").read_text()
    assert f'"LLAMA_PROXY_ARGS=--exit-idle-time={models.SLEEP_IDLE_S}"' in proxy
    # The embedder stops when idle too (D.67): its proxy follows the same toggle.
    embed_proxy = (units / f"{EMBED_PROXY}.d" / "sleep.conf").read_text()
    assert f'"LLAMA_PROXY_ARGS=--exit-idle-time={models.SLEEP_IDLE_S}"' in embed_proxy
    assert ran == [("daemon-reload",), ("try-restart", *BACKENDS, PROXY, EMBED_PROXY)]

    ran.clear()
    menu = await gateway.select_model(_Client(COCKPIT), {"model": models.ON_DEMAND})

    assert menu["on_demand"] is False
    for unit in BACKENDS:
        # An explicit "off", so machine/boot/install.sh's default never turns it back on.
        assert '"LLAMA_SLEEP_ARGS="' in (units / f"{unit}.d" / "sleep.conf").read_text()
    assert '"LLAMA_PROXY_ARGS="' in (units / f"{PROXY}.d" / "sleep.conf").read_text()
    assert '"LLAMA_PROXY_ARGS="' in (units / f"{EMBED_PROXY}.d" / "sleep.conf").read_text()
    assert ran == [("daemon-reload",), ("try-restart", *BACKENDS, PROXY, EMBED_PROXY)]


def _show(server: str, socket: str):
    async def show(*args):
        if models.SOCKET in args:
            return f"ActiveState={socket}\n"
        return f"ActiveState={server}\n" + SHOWN
    return show


async def test_a_stopped_endpoint_reads_as_no_model(monkeypatch):
    monkeypatch.setattr(models, "_systemctl", _show("inactive", "inactive"))

    assert await models.loaded_model() == models.NONE


async def test_a_server_stopped_for_idle_still_reads_as_its_model(monkeypatch):
    """The socket still listens, so the next request loads this model: the menu keeps it
    marked rather than flipping to "none" every time the server idles out."""
    monkeypatch.setattr(models, "_systemctl", _show("inactive", "active"))

    assert await models.loaded_model() == (
        "/home/a/Documents/models/NVIDIA-Nemotron-3-Nano-4B-UD-Q4_K_XL.gguf"
    )


async def test_a_failed_server_reads_as_no_model(monkeypatch):
    monkeypatch.setattr(models, "_systemctl", _show("failed", "active"))

    assert await models.loaded_model() == models.NONE


def test_only_the_cockpit_may_answer_a_held_message_in_a_terminal(monkeypatch):
    from surface import terminal

    asked = []
    monkeypatch.setattr(terminal, "answer_held_message", lambda *a: asked.append(a) or True)
    gateway = Gateway(config())
    ask = {"terminal": "hai-claude-1", "decision": "approve"}
    with pytest.raises(PermissionError):
        gateway.answer_held(_Client(SURFACE), ask)
    assert asked == []
    assert gateway.answer_held(_Client(COCKPIT), ask) == {**ask, "ok": True}
    shown = {"from": "a peer", "body": "hello"}
    gateway.answer_held(_Client(COCKPIT), {**ask, "shown": shown})
    assert asked == [("hai-claude-1", "approve", None), ("hai-claude-1", "approve", shown)]


async def test_an_old_idle_time_moves_to_the_current_one(tmp_path, monkeypatch):
    """A box whose "on" drop-in says 300 s gets the current default at gateway start (the
    5-minute tail kept the NVIDIA card awake, 2026-10-16); "off" and current are left."""
    ran: list[tuple[str, ...]] = []
    units = tmp_path / "units"
    monkeypatch.setattr(models, "DROP_IN", units / f"{models.UNIT}.d" / "override.conf")
    monkeypatch.setattr(models, "_systemctl", lambda *args: _noop(ran, args))
    conf = units / f"{models.UNIT}.d" / "sleep.conf"
    conf.parent.mkdir(parents=True)

    conf.write_text('[Service]\nEnvironment="LLAMA_SLEEP_ARGS=--sleep-idle-seconds 300"\n')
    assert await models.keep_idle_current() is True
    assert f'"LLAMA_SLEEP_ARGS=--sleep-idle-seconds {models.SLEEP_IDLE_S + 30}"' in conf.read_text()
    proxy = (units / f"{PROXY}.d" / "sleep.conf").read_text()
    assert f'"LLAMA_PROXY_ARGS=--exit-idle-time={models.SLEEP_IDLE_S}"' in proxy
    assert ("try-restart", *BACKENDS, PROXY, EMBED_PROXY) in ran

    ran.clear()
    assert await models.keep_idle_current() is False
    conf.write_text('[Service]\nEnvironment="LLAMA_SLEEP_ARGS="\n')
    assert await models.keep_idle_current() is False
    assert ran == []
    assert models.SLEEP_IDLE_S == 60
    # The server sleeps after its proxy exits, never at the same moment (SLEEP_AFTER_EXIT_S).
    assert models.SLEEP_AFTER_EXIT_S == 30


BOX_PICK = "box/tiiny/Qwen/Qwen3.6-35B-A3B"


def _down(state: str = "down", running: tuple[str, ...] = ("Qwen/Qwen3.6-35B-A3B",)) -> list[dict]:
    row = {"name": "tiiny", "state": state, "text": f"tiiny: {state}"}
    return [{**row, "models": list(running)} if state == "running" else row]


async def _boxed_gateway(models_dir, monkeypatch, state: str | None):
    """A gateway whose saved pick is on the Tiiny, the Nemotron-like GGUF loaded, and the
    box row in `state` (None: not read yet); `sent` collects what reaches the chat seam."""
    loaded = models_dir / "NVIDIA-Nemotron-3-Nano-4B.gguf"
    monkeypatch.setattr(sources, "engine_model", _engine_model)
    monkeypatch.setattr(sources, "cloud_options", _options)
    monkeypatch.setattr(models, "loaded_model", lambda: _loaded(str(loaded)))
    monkeypatch.setattr(models, "server_running", lambda: _loaded(True))
    gateway = Gateway(config())
    gateway._keep_pick(BOX_PICK)
    gateway._box_rows = _down(state) if state else []
    sent: list[dict] = []

    async def chat(request, **_):
        sent.append(request)
        return
        yield  # pragma: no cover - an empty async generator

    gateway._chat = chat
    return gateway, sent, loaded


async def test_a_picked_box_that_stops_answering_falls_back_to_the_local_model(
    models_dir, monkeypatch
):
    gateway, sent, loaded = await _boxed_gateway(models_dir, monkeypatch, "down")

    await gateway.run_chat({"messages": [{"role": "user", "content": "hi"}]})
    menu = await models_area.model_menu(gateway)

    assert "model" not in sent[0]
    assert menu["selected"] == models.LOCAL_PREFIX + str(loaded)
    assert menu["choices"]["header"]["selected"] == menu["selected"]
    assert menu["away"] == BOX_PICK
    # The pick is kept: a Tiiny reboot must not lose the owner's choice.
    assert choices.read_pick("header") == BOX_PICK
    assert gateway._pick == BOX_PICK


async def test_a_picked_box_that_answers_keeps_the_turn(models_dir, monkeypatch):
    for state in ("running", "idle", None):
        gateway, sent, _ = await _boxed_gateway(models_dir, monkeypatch, state)
        await gateway.run_chat({"messages": [{"role": "user", "content": "hi"}]})
        menu = await models_area.model_menu(gateway)
        assert sent[0]["model"] == BOX_PICK
        assert menu["selected"] == BOX_PICK
        assert menu["away"] == ""


async def test_a_picked_box_running_another_model_answers_on_whatever_is_loaded(
    models_dir, monkeypatch
):
    # The box swapped to another model (a job, a guest's pick): the pick asked for one no
    # longer loaded and every phone turn got context's 404 "not loaded" (owner, 2026-11-21).
    gateway, sent, _ = await _boxed_gateway(models_dir, monkeypatch, None)
    gateway._box_rows = _down("running", running=("trohrbaugh/Qwen3.8-27B-heretic-ara-Turbo",))
    await gateway.run_chat({"messages": [{"role": "user", "content": "hi"}]})
    menu = await models_area.model_menu(gateway)
    assert "model" not in sent[0]
    assert menu["away"] == BOX_PICK
    assert choices.read_pick("header") == BOX_PICK


async def test_the_poll_moves_the_pick_onto_the_model_a_swapped_box_runs(models_dir, monkeypatch):
    # The header kept naming a model the box no longer ran, and Talk asked for it (owner,
    # 2026-11-21): the pick follows what the box loaded, and the header shows nothing away.
    heretic = "trohrbaugh/Qwen3.8-27B-heretic-ara-Turbo"
    gateway, sent, _ = await _boxed_gateway(models_dir, monkeypatch, None)
    monkeypatch.setattr(boxes, "names", lambda: ["tiiny"])
    answers: list = [[_m(heretic, available=True, loaded=True)]]

    async def shared(_config, **_kwargs):
        return answers[0]

    monkeypatch.setattr(sources, "shared_models", shared)
    await gateway._fetch_box()
    await gateway.run_chat({"messages": [{"role": "user", "content": "hi"}]})
    menu = await models_area.model_menu(gateway)
    assert choices.read_pick("header") == f"box/tiiny/{heretic}"
    assert sent[0]["model"] == f"box/tiiny/{heretic}"
    assert menu["selected"] == f"box/tiiny/{heretic}"
    assert menu["away"] == ""

    answers[0] = None  # down: the pick stays for when the box is back
    await gateway._fetch_box()
    assert choices.read_pick("header") == f"box/tiiny/{heretic}"


async def test_a_box_list_asked_before_a_pick_does_not_undo_it(models_dir, monkeypatch):
    gateway, _, _ = await _boxed_gateway(models_dir, monkeypatch, None)
    monkeypatch.setattr(boxes, "names", lambda: ["tiiny"])

    async def shared(_config, **_kwargs):
        gateway._keep_pick(BOX_PICK)  # the owner picked while the list was on its way
        return [_m("trohrbaugh/Qwen3.8-27B-heretic-ara-Turbo", available=True, loaded=True)]

    monkeypatch.setattr(sources, "shared_models", shared)
    await gateway._fetch_box()
    assert choices.read_pick("header") == BOX_PICK


async def test_an_explicit_local_pick_while_the_box_is_down_replaces_the_saved_pick(
    models_dir, monkeypatch
):
    gateway, _, loaded = await _boxed_gateway(models_dir, monkeypatch, "down")
    await gateway.select_model(_Client(COCKPIT), {"model": models.LOCAL_PREFIX + str(loaded)})
    assert choices.read_pick("header") == ""
    assert gateway._pick == ""

    gateway, _, loaded = await _boxed_gateway(models_dir, monkeypatch, "down")
    monkeypatch.setattr(models, "select_local", _select_local)
    other = models_dir / "Qwen3-0.6B-Q8_0.gguf"
    await gateway.select_model(_Client(COCKPIT), {"model": models.LOCAL_PREFIX + str(other)})
    assert choices.read_pick("header") == ""


async def test_the_poll_pushes_a_fresh_menu_when_the_picked_box_flips(models_dir, monkeypatch):
    gateway, _, _ = await _boxed_gateway(models_dir, monkeypatch, None)
    monkeypatch.setattr(boxes, "names", lambda: ["tiiny"])
    cockpit, surface = _Client(COCKPIT), _Client(SURFACE)
    gateway._clients |= {cockpit, surface}
    answers: list = [None]  # context lists nothing: the box reads down

    async def shared(_config, **_kwargs):
        return answers[0]

    monkeypatch.setattr(sources, "shared_models", shared)

    await gateway._fetch_box()  # up (not read) -> down
    pushed = cockpit.queue.get_nowait()
    assert pushed["name"] == "models.list"
    assert pushed["value"]["selected"] != BOX_PICK
    assert pushed["value"]["away"] == BOX_PICK
    assert surface.queue.empty()

    await gateway._fetch_box()  # still down: nothing new
    assert cockpit.queue.empty()

    answers[0] = [_m("Qwen/Qwen3.6-35B-A3B", available=True, loaded=True)]
    await gateway._fetch_box()  # down -> up
    pushed = cockpit.queue.get_nowait()
    assert pushed["value"]["selected"] == BOX_PICK
    assert pushed["value"]["away"] == ""


def _m(model, **pronis_box):
    return {"id": f"box/tiiny/{model}", "pronis_box": {"box": "tiiny", **pronis_box}}


@pytest.mark.parametrize(("server", "up"), [("active", True), ("activating", True),
                                            ("inactive", False), ("failed", False)])
async def test_the_model_is_resident_only_while_its_server_runs(monkeypatch, server, up):
    monkeypatch.setattr(models, "_systemctl", _show(server, "active"))

    assert await models.server_running() is up


async def test_one_slow_context_answer_does_not_take_the_box_off_the_header(models_dir, monkeypatch):
    # The box answered every poll of 2026-12-12 evening; one list that context took past
    # BOX_TIMEOUT_S read as "not answering" for a whole tick and dropped the pick to local.
    gateway, _, _ = await _boxed_gateway(models_dir, monkeypatch, None)
    monkeypatch.setattr(boxes, "names", lambda: ["tiiny"])
    monkeypatch.setattr(gateway, "BOX_RETRY_S", 0.0)
    calls: list[int] = []

    async def shared(_config, **_kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise TimeoutError
        return [_m("Qwen/Qwen3.6-35B-A3B", available=True, loaded=True)]

    monkeypatch.setattr(sources, "shared_models", shared)
    await gateway._fetch_box()
    assert [r["state"] for r in gateway._box_rows] == ["running"]
    assert len(calls) == 2


@pytest.mark.parametrize("reads, value, offered", [
    (True, "none", True), (False, "none", False),
    # One already set stays shown on a box whose context is older, so it can be lifted.
    (False, "local", True),
])
async def test_the_talk_limit_is_offered_only_with_a_context_that_keeps_it(
    reads, value, offered, models_dir, monkeypatch, talk_ceiling_file
):
    """Each repo updates on its own: a context from before the limit would not keep it."""
    if value != "none":
        talk_ceiling_file.write_text(json.dumps({"ceiling": value}))

    async def options(_config, **_kwargs) -> dict:
        return {**(await _options(_config)), "reads_limit": reads}

    monkeypatch.setattr(sources, "engine_model", _engine_model)
    monkeypatch.setattr(models, "loaded_model", lambda: _loaded(""))
    monkeypatch.setattr(models, "server_running", lambda: _loaded(False))
    monkeypatch.setattr(sources, "cloud_options", options)

    menu = await models_area.model_menu(Gateway(config()))

    assert (menu["ceiling"] is not None) is offered
    if offered:
        assert menu["ceiling"]["value"] == value and menu["ceiling"]["damaged"] == ""


@pytest.mark.parametrize("told, friends", [({"strict": True}, False), ({"strict": False}, True),
                                           ({}, True)])
async def test_the_talk_limit_says_whether_privacy_mode_keeps_friends_out(
    told, friends, models_dir, monkeypatch, talk_ceiling_file
):
    async def options(_config, **_kwargs) -> dict:
        return {**(await _options(_config)), **told}

    monkeypatch.setattr(sources, "engine_model", _engine_model)
    monkeypatch.setattr(models, "loaded_model", lambda: _loaded(""))
    monkeypatch.setattr(models, "server_running", lambda: _loaded(False))
    monkeypatch.setattr(sources, "cloud_options", options)

    menu = await models_area.model_menu(Gateway(config()))

    assert menu["ceiling"]["friends"] is friends
