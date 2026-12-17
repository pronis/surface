"""The Talk limit (pronis D.207): which models the owner's Talk may use, set in the model
picker and kept in `talk-ceiling.json`, which context reads on every request.

Surface holds the half context cannot see. A subscription pick never crosses context, so the
refusal for it is here, in `chat_frames`; and `_effective_pick` drops a pick the limit rules
out, so the header and the phone's Talk show the model that answers. One test per journey on
the real path (`chat_frames`, the gateway's pick, the socket handler), edges under them."""

from __future__ import annotations

import json

import httpx
import pytest

from surface import ceiling, choices, sources, subscription
from surface.config import COCKPIT, SURFACE, Config
from surface.gateway import Gateway, _Client
from surface.handlers import models as models_area
from tests.test_choices import config, lane, ledger  # noqa: F401  (the coding lane as a script)

ASKED = [{"role": "user", "content": "hi"}]
VALUES = ceiling.VALUES


def set_limit(path, value: str) -> None:
    path.write_text(json.dumps({"ceiling": value}))


async def turn(cfg: Config, model: str, transport) -> list[dict]:
    request = {"model": model, "messages": ASKED}
    return [f async for f in sources.chat_frames(cfg, request, transport=transport)]


def recording() -> tuple[httpx.MockTransport, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"configured": True, "local_only": False, "routes": []})

    return httpx.MockTransport(answer), seen


# --- the journeys -------------------------------------------------------------------------


@pytest.mark.parametrize("value", VALUES)
async def test_a_subscription_turn_runs_only_where_the_limit_allows(
    value, talk_ceiling_file, lane, tmp_path  # noqa: F811
):
    set_limit(talk_ceiling_file, value)
    cfg = config(tmp_path)

    if value in (ceiling.NONE, ceiling.SUBSCRIPTION):
        frames = await turn(cfg, "tier:haiku", ledger())
        assert frames[0]["choices"][0]["delta"]["content"] == "answered haiku: hi"
        return
    with pytest.raises(RuntimeError, match="Talk is limited"):
        await turn(cfg, "tier:haiku", ledger())
    # Refused before the lane ran: no usage was read from it.
    assert subscription.windows() == {}


@pytest.mark.parametrize("value", VALUES)
async def test_a_cloud_turn_leaves_only_where_the_limit_allows(value, talk_ceiling_file, tmp_path):
    set_limit(talk_ceiling_file, value)
    transport, seen = recording()

    try:
        await turn(config(tmp_path), "cloud:cheap", transport)
    except RuntimeError as exc:
        refused = "Talk is limited" in str(exc)
    else:
        refused = False

    assert refused is (value in (ceiling.LOCAL, ceiling.SUBSCRIPTION))
    if refused:
        assert seen == [], "a refused turn asked no one"


@pytest.mark.parametrize("value", VALUES)
async def test_a_friends_model_is_sent_on_at_every_value(
    value, talk_ceiling_file, monkeypatch, tmp_path
):
    """Whether a friend's computer may answer is the privacy setting, which context keeps."""
    set_limit(talk_ceiling_file, value)
    answered: list[str] = []

    async def shared_frames(_cfg, request, **_k):
        answered.append(request["model"])
        yield {"id": "c", "choices": [{"delta": {"content": "ok"}}]}

    monkeypatch.setattr(sources, "shared_frames", shared_frames)
    picks = ["shared/mine/local", "shared/pal/model-a", "shared/any"]
    for pick in picks:
        await turn(config(tmp_path), pick, ledger())
    assert answered == picks


async def test_a_limit_set_between_two_turns_applies_to_the_next(talk_ceiling_file, tmp_path):
    cfg = config(tmp_path)
    transport, _ = recording()
    await turn(cfg, "cloud:cheap", transport)  # no file: no limit
    set_limit(talk_ceiling_file, "local")
    with pytest.raises(RuntimeError, match="Talk is limited"):
        await turn(cfg, "cloud:cheap", transport)


# --- the pick the header shows ---------------------------------------------------------------


def gateway_with(pick: str, **kinds: str) -> Gateway:
    gw = Gateway(Config(tokens={"cockpit": "c"}))
    gw._pick = pick
    gw._kinds.update(kinds)
    return gw


@pytest.mark.parametrize("value", VALUES)
def test_a_saved_pick_outside_the_limit_shows_the_loaded_model_and_stays_saved(
    value, talk_ceiling_file
):
    set_limit(talk_ceiling_file, value)
    gw = gateway_with("cloud:cheap")

    expected = "" if value in (ceiling.LOCAL, ceiling.SUBSCRIPTION) else "cloud:cheap"
    assert gw._effective_pick() == expected
    assert gw._pick == "cloud:cheap"  # lifting the limit brings it back


def test_the_picks_that_stay_at_local(talk_ceiling_file):
    set_limit(talk_ceiling_file, "local")
    gw = gateway_with("shared/mine/local", **{"shared/mine/local": ceiling.COMPUTER,
                                               "tier:q": ceiling.COMPUTER})

    assert gw._effective_pick() == "shared/mine/local"
    assert gateway_with("box/tiiny/x")._effective_pick() == "box/tiiny/x"
    assert gateway_with("best")._effective_pick() == "best"
    assert gateway_with("")._effective_pick() == ""
    gw._pick = "tier:q"
    assert gw._effective_pick() == "tier:q"


def test_a_pick_nothing_can_place_is_outside_whenever_a_limit_is_set(talk_ceiling_file):
    assert gateway_with("tier:gone")._effective_pick() == "tier:gone"
    set_limit(talk_ceiling_file, "cloud")
    assert gateway_with("tier:gone")._effective_pick() == ""


@pytest.mark.parametrize("value", VALUES)
def test_a_saved_friends_pick_stays_at_every_value(value, talk_ceiling_file):
    set_limit(talk_ceiling_file, value)
    for pick in ("shared/pal/model-a", "any-shared", "shared/any"):
        assert gateway_with(pick)._effective_pick() == pick


async def test_after_a_restart_a_saved_tier_answers_at_local(talk_ceiling_file, monkeypatch):
    """`_kinds` is empty until a menu is built: a turn places the tier before it reads it."""
    set_limit(talk_ceiling_file, "local")
    from surface import coding
    monkeypatch.setattr(coding, "tiers", lambda: [{"name": "q", "runner": "omp", "model": "hai/local"}])
    monkeypatch.setattr(choices, "tier_kind", lambda tier: "local")
    for pick, kept in (("tier:q", True), ("tier:gone", False)):
        gw = gateway_with(pick)
        assert gw._effective_pick() == "", pick  # nothing placed yet: the closed default
        await gw._place_pick(pick)
        assert gw._effective_pick() == (pick if kept else ""), pick


async def test_a_tier_edited_to_the_cloud_is_dropped_on_the_next_turn(
    talk_ceiling_file, monkeypatch
):
    set_limit(talk_ceiling_file, "local")
    from surface import coding
    kind = ["local"]
    monkeypatch.setattr(coding, "tiers", lambda: [{"name": "q", "runner": "omp", "model": "m"}])
    monkeypatch.setattr(choices, "tier_kind", lambda tier: kind[0])
    gw = gateway_with("tier:q")
    await gw._place_pick("tier:q")
    assert gw._effective_pick() == "tier:q"
    kind[0] = "cloud"
    await gw._place_pick("tier:q")
    assert gw._effective_pick() == ""


async def test_a_tier_deleted_after_a_menu_placed_it_is_dropped(talk_ceiling_file, monkeypatch):
    set_limit(talk_ceiling_file, "local")
    from surface import coding
    monkeypatch.setattr(coding, "tiers", lambda: [])
    gw = gateway_with("tier:q", **{"tier:q": ceiling.COMPUTER})  # a menu built before the edit
    await gw._place_pick("tier:q")
    assert gw._effective_pick() == ""


def test_best_never_chooses_what_the_limit_rules_out(talk_ceiling_file):
    set_limit(talk_ceiling_file, "local")
    gw = gateway_with("best")
    assert gw._within_limit("cloud:cheap") == ""


# --- the file, and who may write it -------------------------------------------------------


def test_missing_is_no_limit_and_a_broken_file_is_local(talk_ceiling_file, caplog):
    assert ceiling.state() == ("none", "")
    for text in ("", "{", "[]", '{"ceiling": "friends"}', '{"ceiling": 3}'):
        talk_ceiling_file.write_text(text)
        caplog.clear()
        value, damaged = ceiling.state()
        assert (value, bool(damaged)) == ("local", True), text
        assert "treating it as local" in caplog.text, text
    talk_ceiling_file.unlink()
    talk_ceiling_file.mkdir()
    assert ceiling.read() == "local"


@pytest.mark.parametrize("value", VALUES)
async def test_the_cockpit_sets_each_value_and_context_would_read_the_same(
    value, talk_ceiling_file, monkeypatch
):
    async def menu(_gw):
        return {"menu": True}

    monkeypatch.setattr(models_area, "model_menu", menu)

    assert await models_area.set_ceiling(
        gateway_with(""), _Client(COCKPIT), {"ceiling": value}) == {"menu": True}
    assert json.loads(talk_ceiling_file.read_text()) == {"ceiling": value}
    assert ceiling.read() == value


@pytest.mark.parametrize("bad", ["friends", "", None, 3, ["local"], "LOCAL"])
async def test_an_unknown_value_is_refused_and_the_file_is_untouched(bad, talk_ceiling_file):
    set_limit(talk_ceiling_file, "cloud")
    with pytest.raises(ValueError, match="the Talk limit is one of"):
        await models_area.set_ceiling(gateway_with(""), _Client(COCKPIT), {"ceiling": bad})
    assert ceiling.read() == "cloud"


@pytest.mark.parametrize("principal", [SURFACE, "gateway", "scheduler", None])
async def test_only_the_cockpit_may_set_it(principal, talk_ceiling_file):
    with pytest.raises(PermissionError):
        await models_area.set_ceiling(gateway_with(""), _Client(principal), {"ceiling": "local"})
    assert not talk_ceiling_file.exists()


def test_the_picker_rows_say_why_they_are_greyed(talk_ceiling_file):
    set_limit(talk_ceiling_file, "local")
    gw = gateway_with("")
    tiers = [{"name": "haiku", "runner": "claude", "model": "claude-haiku"},
             {"name": "flash", "runner": "ctx", "model": "deepseek/v4-flash"}]
    cloud = {"configured": True, "routes": [{"purpose": "cheap", "model": "deepseek/v4-flash"}]}
    local = [{"id": "m.gguf", "name": "m.gguf", "label": "M", "active": True}]
    options = choices.model_options("header", local=local, cloud=cloud, tiers=tiers)
    marked = {o["id"]: o for o in models_area.mark_limited(gw, options)}

    assert "limited" not in marked["m.gguf"]
    assert "the subscription" in marked["tier:haiku"]["limited"]
    assert "paid per token" in marked["tier:flash"]["limited"]
    assert "limited" not in marked[choices.BEST]
    # Power switches (share, load when needed) are not models: never greyed.
    assert all("limited" not in o for o in marked.values() if o["kind"] == "power")
    assert len(marked) == len(options) and len(marked) > 4


def test_a_friends_row_is_never_greyed_by_the_limit(talk_ceiling_file):
    set_limit(talk_ceiling_file, "local")
    listed = [
        {"id": "shared/any", "pronis_shared": {"available": True, "any": True,
                                               "remote": "pal", "label": "model-a"}},
        {"id": "shared/pal/model-a", "pronis_shared": {"available": True, "remote": "pal"}},
    ]
    marked = models_area.mark_limited(gateway_with(""), choices.shared_options(listed))
    assert {o["id"] for o in marked} == {"shared/any", "shared/pal/model-a"}
    assert all("limited" not in o for o in marked)


@pytest.mark.parametrize("body, strict", [
    ({}, False), ({"local_only": True}, True), ({"local_only": True, "strict": True}, True),
    ({"local_only": True, "strict": False}, False),
])
async def test_the_picker_learns_whether_privacy_mode_keeps_friends_out(body, strict, tmp_path):
    transport = httpx.MockTransport(lambda _r: httpx.Response(200, json=body))
    assert (await sources.cloud_options(config(tmp_path), transport=transport))["strict"] is strict


async def test_the_ledger_tells_a_context_that_keeps_the_limit_from_an_older_one(tmp_path):
    for body, reads in (({"routes": []}, False), ({"routes": [], "talk_limit": "none"}, True)):
        transport = httpx.MockTransport(lambda _r, body=body: httpx.Response(200, json=body))
        assert (await sources.cloud_options(config(tmp_path), transport=transport))[
            "reads_limit"] is reads
