"""The one model picker's lists, its kept pick, and a subscription turn end to end."""

from __future__ import annotations

import json
import sys
import time

import httpx
import pytest

from hai_surface import choices, coding, dreamfile, llm, sources, subscription
from hai_surface.config import COCKPIT, GATEWAY, SURFACE, Config
from hai_surface.gateway import Gateway, _Client

LOCAL = [
    {"id": "local:/m/Qwen3-0.6B-Q8_0.gguf", "name": "Qwen3-0.6B-Q8_0.gguf", "active": True},
    {"id": "local:/m/NVIDIA-Nemotron-3-Nano-4B-UD-Q4_K_XL.gguf",
     "name": "NVIDIA-Nemotron-3-Nano-4B-UD-Q4_K_XL.gguf", "active": False},
]
CLOUD = {"configured": True, "local_only": False,
         "routes": [{"id": "cloud:reason", "purpose": "reason", "model": "deepseek/v4"}]}
TIERS = [
    {"name": "ctx-local", "runner": "ctx", "model": "local", "use_for": "", "plans": True},
    {"name": "local", "runner": "omp", "model": "hai/hai-local", "use_for": "", "plans": False},
    {"name": "haiku", "runner": "claude", "model": "haiku", "use_for": "quick", "plans": True},
    {"name": "opus", "runner": "claude", "model": "opus", "use_for": "", "plans": True},
    {"name": "ctx-flash", "runner": "ctx", "model": "deepseek/flash", "use_for": "", "plans": True},
    {"name": "openrouter-coder", "runner": "omp", "model": "x/coder", "use_for": "",
     "plans": False},
]


def options(consumer: str, *, cloud: dict = CLOUD) -> list[dict]:
    return choices.model_options(consumer, local=LOCAL, cloud=cloud, tiers=TIERS)


def ids(consumer: str, **kw) -> list[str]:
    return [o["id"] for o in options(consumer, **kw)]


@pytest.mark.parametrize("consumer", choices.CONSUMERS)
def test_every_picker_has_options_and_each_option_says_what_it_is(consumer):
    listed = options(consumer)
    assert listed, f"the {consumer} picker is empty"
    for option in listed:
        assert option["label"] and option["group"] in ("subscription", "local", "cloud", "power")
        assert option["id"] or option.get("disabled")


def test_each_picker_offers_its_own_slice_of_the_same_three_sources():
    assert ids("header") == [
        "none", "on-demand", *(m["id"] for m in LOCAL), "cloud:reason", "tier:haiku", "tier:opus"]
    # An omp agent cannot promise not to write, so it never plans.
    assert ids("planner") == ["tier:ctx-local", "tier:haiku", "tier:opus", "tier:ctx-flash"]
    assert ids("coder") == ids("jobs") == [f"tier:{t['name']}" for t in TIERS]
    # Morning's brief runs as the surface, which hai-context lets escalate for nothing.
    assert ids("morning") == ["local", "tier:haiku", "tier:opus", "tier:ctx-flash"]


def test_a_privacy_locked_cloud_is_one_disabled_row_not_a_route():
    locked = {**CLOUD, "configured": False, "local_only": True}
    row = next(o for o in options("header", cloud=locked) if o["kind"] == "cloud")
    assert row["disabled"] and row["label"] == "cloud · off (privacy mode)"


def test_the_header_names_a_gguf_as_a_model_and_ticks_the_on_demand_one():
    listed = choices.model_options("header", local=LOCAL, cloud=CLOUD, tiers=[], on_demand=True)
    labels = [o["label"] for o in listed]
    assert "✓ Qwen3 0.6B" in labels and "Nemotron 3 Nano 4B" in labels


def test_an_unknown_picker_is_refused():
    with pytest.raises(choices.ChoiceError):
        choices.model_options("nowhere", local=[], cloud={}, tiers=[])


def test_the_pick_survives_a_restart_and_a_broken_file_is_loud():
    assert choices.read_pick("header") == ""
    choices.write_pick("header", "tier:haiku")
    choices.write_pick("morning", "tier:opus")
    assert (choices.read_pick("header"), choices.read_pick("morning")) == (
        "tier:haiku", "tier:opus")
    choices.state_file("header").write_text("{not json")
    with pytest.raises(choices.ChoiceError):
        choices.read_pick("header")


# -- llm.complete: who answers a Morning or job completion -----------------------

class Posted:
    def __init__(self, monkeypatch):
        self.bodies: list[dict] = []
        monkeypatch.setattr(llm.httpx, "post", self.post)

    def post(self, url, *, headers, json, timeout):  # noqa: A002 - httpx's own name
        self.bodies.append(json)
        return httpx.Response(200, json={"choices": [{"message": {"content": "local answer"}}]},
                              request=httpx.Request("POST", url))


def complete(**kw):
    return llm.complete("t", "sys", "usr", max_tokens=9, timeout=1.0,
                        local_extra={"frequency_penalty": 0.6}, **kw)


def test_with_no_choice_the_request_is_the_local_one_with_its_tuning(monkeypatch):
    monkeypatch.delenv(llm.JOB_ENV, raising=False)
    posted = Posted(monkeypatch)

    assert complete(settings=True) == "local answer"
    assert posted.bodies[0]["model"] == "hai-local" and posted.bodies[0]["frequency_penalty"] == 0.6


def test_a_morning_tier_goes_to_the_lane_with_no_local_tuning(monkeypatch):
    monkeypatch.delenv(llm.JOB_ENV, raising=False)
    choices.write_pick("morning", "tier:haiku")
    posted = Posted(monkeypatch)
    asked = []
    monkeypatch.setattr(coding, "tiers", lambda argv=None: TIERS)
    monkeypatch.setattr(
        llm, "ask",
        lambda tier, prompt, *, parent: (asked.append((tier, prompt, parent)),
                                         {"text": "tier answer"})[1])

    assert complete(settings=True, parent="morning") == "tier answer"
    assert asked == [("haiku", "sys\n\n---\n\nusr", "morning")] and posted.bodies == []
    # The same setting does not steer a caller that is not the Morning page.
    assert complete() == "local answer"


def test_a_job_that_was_given_the_local_tier_keeps_its_direct_request(monkeypatch):
    """`ctx-local` is the model llama-server holds: the picker's default must change nothing."""
    monkeypatch.setenv(llm.JOB_ENV, "ctx-local")
    posted = Posted(monkeypatch)
    monkeypatch.setattr(coding, "tiers", lambda argv=None: TIERS)
    monkeypatch.setattr(llm, "ask", lambda *a, **k: pytest.fail("the lane was asked"))

    assert complete() == "local answer" and posted.bodies[0]["frequency_penalty"] == 0.6


# -- a subscription turn, through a stand-in for coder.py --------------------------

FAKE_LANE = """\
import json, os, sys
prompt = sys.stdin.read()
tier = sys.argv[sys.argv.index("--ask") + 1]
print(json.dumps({"ok": True, "text": "answered " + tier + ": " + prompt, "tier": tier,
    "runner": "claude", "cost_usd": 0.001, "seconds": 1.0,
    "rate_limits": {"five_hour": {"used": %(used)s, "resets_at": %(reset)s}},
    "parent": os.environ.get("HAI_RUN_PARENT")}))
"""


@pytest.fixture
def lane(monkeypatch, tmp_path):
    """The coding lane as a script: what `llm.ask` runs, the argv and env it really gets."""
    def make(used: float = 0.3, reset: float | None = None) -> None:
        script = tmp_path / "lane.py"
        script.write_text(FAKE_LANE % {"used": used, "reset": reset or time.time() + 3600})
        monkeypatch.setenv("HAI_CODER_CLI", f"{sys.executable} {script}")
    make()
    return make


def config(tmp_path, **kw) -> Config:
    toml = tmp_path / "dream.toml"
    toml.write_text('[operator]\ndial = "assistant"\n')
    return Config(tokens={GATEWAY: "g", SURFACE: "s", COCKPIT: "c"}, dream_toml=str(toml), **kw)


def ledger(local_only: bool = False) -> httpx.MockTransport:
    return httpx.MockTransport(lambda _r: httpx.Response(
        200, json={"configured": True, "local_only": local_only, "routes": []}))


async def turn(cfg: Config, transport=None) -> list[dict]:
    request = {"model": "tier:haiku", "messages": [{"role": "user", "content": "hi"}]}
    return [f async for f in sources.chat_frames(cfg, request, transport=transport or ledger())]


async def test_a_subscription_turn_runs_the_lane_tagged_as_chat_and_keeps_the_usage(lane, tmp_path):
    frames = await turn(config(tmp_path))

    assert len(frames) == 1
    # The tier's name and the prompt arrive; the tag is what the Trust panel counts by.
    assert frames[0]["choices"][0]["delta"]["content"] == "answered haiku: hi"
    assert subscription.windows()["five_hour"]["used"] == 0.3
    assert llm.ask("haiku", "x", parent=sources.SUBSCRIPTION_PARENT)["parent"] == "surface-chat"


async def test_privacy_mode_refuses_a_turn_that_would_leave_the_box(lane, tmp_path):
    with pytest.raises(RuntimeError, match="privacy mode is on"):
        await turn(config(tmp_path), ledger(local_only=True))
    assert subscription.windows() == {}, "the lane must not have been asked"


async def test_an_unreadable_ledger_is_not_taken_for_privacy_off(lane, tmp_path):
    down = httpx.MockTransport(lambda _r: httpx.Response(500))
    with pytest.raises(RuntimeError, match="cannot confirm privacy mode"):
        await turn(config(tmp_path), down)


async def test_the_limit_refuses_once_a_window_reaches_it_and_says_which(lane, tmp_path):
    cfg = config(tmp_path)
    subscription.set_limit(cfg.dream_toml, 50)
    await turn(cfg)  # 30%: under the limit, and the call reports 30%
    lane(used=0.62)
    await turn(cfg)  # the share is known only after this call
    with pytest.raises(RuntimeError, match=r"5-hour window is at 62%.*your 50% limit"):
        await turn(cfg)


async def test_a_window_that_has_reset_is_unknown_not_the_old_figure(lane, tmp_path):
    cfg = config(tmp_path)
    subscription.set_limit(cfg.dream_toml, 10)
    lane(used=0.9, reset=time.time() - 5)
    await turn(cfg)
    assert subscription.windows() == {}
    assert len(await turn(cfg)) == 1


def test_the_limit_is_the_owners_overlay_and_never_the_tracked_file(tmp_path):
    cfg = config(tmp_path)
    before = (tmp_path / "dream.toml").read_text()

    assert subscription.limit(cfg.dream_toml) is None
    subscription.set_limit(cfg.dream_toml, 80)

    assert subscription.limit(cfg.dream_toml) == 80
    assert (tmp_path / "dream.toml").read_text() == before
    assert dreamfile.local_of(cfg.dream_toml).read_text().strip().endswith("limit_percent = 80")
    assert subscription.set_limit(cfg.dream_toml, None) is None
    assert subscription.limit(cfg.dream_toml) is None
    for bad in (101, -3, 2.5, True, "x"):
        with pytest.raises(subscription.LimitError):
            subscription.set_limit(cfg.dream_toml, bad)


# -- the gateway holds the header's pick --------------------------------------------

@pytest.fixture
def gateway(monkeypatch, tmp_path):
    monkeypatch.setattr(coding, "tiers", lambda argv=None: TIERS)

    async def options(_config, **_kw):
        return CLOUD
    monkeypatch.setattr(sources, "cloud_options", options)
    monkeypatch.setattr(sources, "engine_model", lambda *_a, **_k: _value("m"))
    return lambda: Gateway(config(tmp_path))


async def _value(v):
    return v


async def test_a_subscription_pick_is_kept_across_a_restart_and_a_local_pick_clears_it(
        gateway, monkeypatch):
    first = gateway()
    menu = await first.select_model(_Client(COCKPIT), {"model": "tier:haiku"})
    assert menu["selected"] == "tier:haiku"

    assert gateway()._pick == "tier:haiku", "a second gateway reads what the first kept"
    assert choices.read_pick("header") == "tier:haiku"

    async def loaded():
        return None
    monkeypatch.setattr("hai_surface.models.loaded_model", loaded)
    monkeypatch.setattr("hai_surface.models.select_none", lambda: _value(None))
    await first.select_model(_Client(COCKPIT), {"model": "none"})
    assert gateway()._pick == ""


async def test_only_a_subscription_tier_may_be_picked_for_the_header(gateway):
    first = gateway()
    for bad in ("tier:openrouter-coder", "tier:ctx-flash", "tier:nothing"):
        with pytest.raises(ValueError):
            await first.select_model(_Client(COCKPIT), {"model": bad})
    assert first._pick == ""


async def test_the_menu_carries_every_pickers_list_and_morning_keeps_its_own_pick(gateway):
    first = gateway()
    await first.select_morning_model(_Client(COCKPIT), {"model": "tier:opus"})
    menu = await first.model_menu()

    assert set(menu["choices"]) == set(choices.CONSUMERS)
    assert menu["choices"]["morning"]["selected"] == "tier:opus"
    assert menu["choices"]["header"]["selected"] == menu["selected"]
    with pytest.raises(ValueError):
        await first.select_morning_model(_Client(COCKPIT), {"model": "cloud:reason"})
    with pytest.raises(PermissionError):
        await first.select_morning_model(_Client(SURFACE), {"model": "local"})
    await first.select_morning_model(_Client(COCKPIT), {"model": "local"})
    assert choices.read_pick("morning") == ""


def test_only_the_cockpit_sets_the_subscription_limit(gateway):
    first = gateway()
    with pytest.raises(PermissionError):
        first._set_subscription_limit(_Client(SURFACE), 5)
    assert first._set_subscription_limit(_Client(COCKPIT), 70) == 70
    assert json.dumps(subscription.view(first.config.dream_toml)["limit_percent"]) == "70"


def test_a_window_exactly_at_the_limit_refuses(tmp_path):
    cfg = config(tmp_path)
    subscription.set_limit(cfg.dream_toml, 50)
    subscription.keep({"five_hour": {"used": 0.5, "resets_at": time.time() + 60}})
    assert "at or over your 50% limit" in subscription.refusal(cfg.dream_toml)
    subscription.keep({"five_hour": {"used": 0.49, "resets_at": time.time() + 60}})
    assert subscription.refusal(cfg.dream_toml) is None
