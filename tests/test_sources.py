"""The SSE framing of the chat path, the approvals-source shapes, and the budget poll."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from surface import caps, sources
from surface.config import Config
from surface.sources import parse_sse
from tests.fakes import (
    AGENT_SPEND_BODY,
    CLOUD_LEDGER_BODY,
    RUN_SPEND_BODY,
    TOKENS_SPENT_BODY,
    FakeApprovals,
    FakeContext,
    dream_toml,
)

TOKEN = "shared-local-token"


def test_an_unnamed_data_chunk_has_no_event_name():
    assert parse_sse('data: {"id":"chatcmpl-abc"}\n') == (None, '{"id":"chatcmpl-abc"}')


def test_a_named_frame_carries_its_event_name():
    # `stream_bridge._format_named_event`, and the managed-agent route's hand-rolled twin.
    frame = "event: tool_call_start\ndata: {\"tool\":\"search\"}\n"
    assert parse_sse(frame) == ("tool_call_start", '{"tool":"search"}')


def test_the_terminator_is_a_frame_like_any_other():
    assert parse_sse("data: [DONE]\n") == (None, "[DONE]")


def test_a_comment_only_frame_is_nothing():
    assert parse_sse(": keep-alive\n") is None


async def test_poll_approvals_synthesizes_requested_then_resolved(monkeypatch):
    monkeypatch.setattr(sources, "POLL_INTERVAL", 0)
    fake = FakeApprovals()
    fake.queue(
        "a1", action_type="shell", description="rm x", permission_key="shell.rm", tier="high"
    )
    config = Config(tokens={"gateway": TOKEN})
    gen = sources.poll_approvals(config, transport=fake.transport)
    try:
        requested = await asyncio.wait_for(gen.__anext__(), 1)
        assert requested == {"type": "approval_requested", "data": fake.pending["a1"]}
        fake.pending.clear()  # resolved out of band — this loop only notices the gap
        resolved = await asyncio.wait_for(gen.__anext__(), 1)
        assert resolved == {"type": "approval_resolved", "data": {"id": "a1", "status": "resolved"}}
    finally:
        await gen.aclose()


async def test_resolve_approval_posts_to_the_existing_rest():
    fake = FakeApprovals()
    fake.queue("a1", action_type="shell")
    config = Config(tokens={"gateway": TOKEN})
    result = await sources.resolve_approval(
        config, "a1", "approve", always=True, transport=fake.transport
    )
    assert result == {"status": "approve", "id": "a1"}
    assert fake.decisions == [("a1", "approve", True, "")]
    assert "a1" not in fake.pending


async def test_resolve_approval_posts_a_denials_message():
    fake = FakeApprovals()
    fake.queue("a1", action_type="agent_permission_prompt")
    config = Config(tokens={"gateway": TOKEN})
    await sources.resolve_approval(
        config, "a1", "deny", message="use mkdir", transport=fake.transport
    )
    assert fake.decisions == [("a1", "deny", False, "use mkdir")]


async def test_resolve_approval_answers_as_the_cockpit():
    # Only the owner's socket reaches this, and the engine lets only `cockpit`
    # approve an always-ask tool: `surface` is also held by agent children.
    fake = FakeApprovals()
    fake.queue("a1", action_type="tool_call")
    config = Config(tokens={"gateway": TOKEN, "cockpit": "ck", "surface": "sf"})
    await sources.resolve_approval(config, "a1", "approve", transport=fake.transport)
    assert fake.bearers == ["Bearer ck"]


async def test_resolve_approval_rejects_an_unknown_decision():
    with pytest.raises(ValueError):
        await sources.resolve_approval(Config(tokens={"gateway": TOKEN}), "a1", "maybe")


async def test_poll_budget_joins_the_two_context_bodies_with_the_owners_dial(tmp_path):
    fake = FakeContext()
    dial = "assistant"
    toml = dream_toml(tmp_path / "dream.toml", dial)
    config = Config(tokens={"gateway": TOKEN}, budget_poll_s=0, dream_toml=toml)
    gen = sources.poll_budget(
        config,
        transport=fake.transport,
        agent_spend=lambda: AGENT_SPEND_BODY,
        run_spend=lambda: RUN_SPEND_BODY,
    )
    try:
        frame = await asyncio.wait_for(gen.__anext__(), 1)
    finally:
        await gen.aclose()
    assert frame == {
        "type": "budget",
        "data": {
            "day": TOKENS_SPENT_BODY["day"],
            "tokens_spent": TOKENS_SPENT_BODY["tokens_spent"],
            "dial": dial,
            # Locked: the suite never has the unlock file (conftest), and the panel greys unsafe on it.
            "unsafe_unlocked": False,
            "daily_tokens": sources.DAILY_TOKENS[dial],
            "unlimited": False,
            # The three caps are the level's own presets: this dream.toml
            # carries no `[operator.budget.*]` override, so none is set here.
            "caps": caps.PRESETS[dial],
            "caps_set_here": [],
            "cap_fields": list(caps.FIELDS),
            "daily_usd": caps.PRESETS[dial]["per_day_usd"],
            # The fenced ledger plus the runs no ledger row holds — the fenced
            # part of the runs would be the same money twice.
            "spent_usd": CLOUD_LEDGER_BODY["spent_today_usd"]
            + RUN_SPEND_BODY["unfenced_today_usd"],
            "spent_month_usd": CLOUD_LEDGER_BODY["spent_this_month_usd"]
            + RUN_SPEND_BODY["unfenced_this_month_usd"],
            "usd_mode": "normal",
            "soft_ratio": sources.SOFT_BUDGET_RATIO,
            "mode": "normal",
            "cloud": {
                "spent_today_usd": CLOUD_LEDGER_BODY["spent_today_usd"],
                "spent_this_month_usd": CLOUD_LEDGER_BODY["spent_this_month_usd"],
                "configured": CLOUD_LEDGER_BODY["configured"],
                "allow_auto": CLOUD_LEDGER_BODY["allow_auto"],
                "local_only": False,
                "strict": False,
                "other_boxes": CLOUD_LEDGER_BODY["other_boxes"],
            },
            # No privacy.env: a box installed before the setting, off.
            "privacy": "off",
            # Carried through whole on its own line as well: the headline adds
            # only the unfenced part of it.
            "runs": RUN_SPEND_BODY,
            # No chat turn made on this box, and no limit set in its dream file.
            "subscription": {"windows": {}, "limit_percent": None},
            "agents": AGENT_SPEND_BODY,
        },
    }
    # The shared local token, the same one the sidecar presents upstream.
    assert set(fake.bearers) == {f"Bearer {TOKEN}"}


async def test_poll_budget_reports_an_unreadable_dial_as_unknown(tmp_path):
    config = Config(
        tokens={"gateway": TOKEN}, budget_poll_s=0, dream_toml=str(tmp_path / "absent.toml")
    )
    gen = sources.poll_budget(
        config,
        transport=FakeContext().transport,
        agent_spend=lambda: AGENT_SPEND_BODY,
        run_spend=lambda: RUN_SPEND_BODY,
    )
    try:
        frame = await asyncio.wait_for(gen.__anext__(), 1)
    finally:
        await gen.aclose()
    assert frame["data"]["dial"] is None
    assert frame["data"]["daily_tokens"] is None
    assert frame["data"]["mode"] is None
    # An unreadable dial has no allowance to report, which is not the same
    # claim as Experimental's "no limit" — the panel says different things.
    assert frame["data"]["unlimited"] is False


def test_experimental_has_no_daily_stop_rather_than_an_unknown_one():
    frame = sources.budget_frame({"day": "2026-09-15", "tokens_spent": 10**9}, {}, "experimental")
    assert frame["data"]["daily_tokens"] is None
    assert frame["data"]["unlimited"] is True
    assert frame["data"]["mode"] == "normal"


def test_every_dial_carries_a_dollar_cap_and_experimental_can_hit_it():
    """The token stop is Experimental's to drop; the money stop is nobody's.
    A ledger reading its cap back must come through as blocked, on the dial
    whose whole point is that it does not stop on tokens."""
    assert sources.DAILY_TOKENS, "no dials to check"
    for dial in sources.DAILY_TOKENS:
        for field in caps.FIELDS:
            assert caps.PRESETS[dial][field] > 0, (dial, field)
    cap = caps.PRESETS["experimental"]["per_day_usd"]
    spent = {"day": "2026-09-15", "tokens_spent": 10**9}
    over = sources.budget_frame(spent, {"spent_today_usd": cap}, "experimental")["data"]
    assert over["usd_mode"] == "blocked"
    assert over["mode"] == "normal"  # tokens still unlimited there
    under = sources.budget_frame(spent, {"spent_today_usd": cap / 2}, "experimental")["data"]
    assert under["usd_mode"] == "normal"
    soft = sources.budget_frame(spent, {"spent_today_usd": cap * 0.9}, "experimental")["data"]
    assert soft["usd_mode"] == "terse"


def test_an_unreadable_dial_has_no_dollar_cap_to_report():
    frame = sources.budget_frame(
        {"day": "2026-09-15", "tokens_spent": 1}, {"spent_today_usd": 4.0}, "sideways"
    )["data"]
    assert frame["caps"] is None
    assert frame["daily_usd"] is None
    assert frame["usd_mode"] is None


async def test_a_failed_budget_poll_yields_nothing_and_retries(tmp_path):
    def unauthorized(request):
        return httpx.Response(401, json={"detail": "no"})

    toml = dream_toml(tmp_path / "d.toml", "partner")
    config = Config(tokens={"gateway": TOKEN}, budget_poll_s=0.01, dream_toml=toml)
    gen = sources.poll_budget(config, transport=httpx.MockTransport(unauthorized))
    try:
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(gen.__anext__(), 0.2)
    finally:
        await gen.aclose()


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("code, phrase", [
    ("model_consent_denied", "denied"),
    ("model_consent_expired", "expired"),
    ("model_consent_no_approver", "no approver is configured"),
    ("model_consent_unavailable", "could not confirm"),
])
async def test_chat_consent_failure_uses_safe_actionable_text(stream, code, phrase):
    def engine(request):
        data = {"error": {"code": code, "message": "never-echo-upstream", "status": 403}}
        return (httpx.Response(200, text=f"data: {json.dumps(data)}\n\n") if stream
                else httpx.Response(409, json=data))

    gen = sources.chat_frames(Config(tokens={"gateway": TOKEN}),
                              {"model": "model-a", "messages": []},
                              transport=httpx.MockTransport(engine))
    with pytest.raises(RuntimeError, match=phrase) as exc:
        _ = [frame async for frame in gen]
    text = str(exc.value)
    assert ("new card" if code.endswith("expired") else "your devices") in text
    assert "HTTP" not in text and "never-echo" not in text
    assert "blocked this send" in text.lower()
    assert "stayed on your devices" not in text.lower()


async def test_a_chat_turn_carries_the_model_the_engine_says_it_is_running():
    # `/v1/chat/completions` lists model as required and 422s without it, and a
    # 422 here is invisible in the cockpit: the compose box clears, no reply
    # ever arrives, and the box looks like it is sending nothing at all. The
    # name has to be one the engine owns too — its MultiEngine routes on it and
    # refuses anything else — so it comes from the engine's own `/v1/info`.
    sent = {}

    def engine(request):
        if request.url.path == "/v1/info":
            return httpx.Response(200, json={"model": "/models/nemotron.gguf",
                                             "agent": "orchestrator", "engine": "multi"})
        sent.update(json.loads(request.content))
        return httpx.Response(200, text="data: [DONE]\n\n")

    sources._engine_model = None
    gen = sources.chat_frames(
        Config(tokens={"gateway": TOKEN}),
        {"type": "chat", "messages": [{"role": "user", "content": "hi"}]},
        transport=httpx.MockTransport(engine),
    )
    assert [frame async for frame in gen] == []
    assert sent["model"] == "/models/nemotron.gguf"
    assert sent["stream"] is True
    assert "type" not in sent  # the socket's envelope, not the engine's field


async def test_a_chat_turn_falls_back_when_the_engine_will_not_name_its_model():
    # An engine still starting must not fix the wrong name for the life of the
    # process: the turn goes out under CHAT_MODEL and the next one asks again.
    sent = {}
    asked = []

    def engine(request):
        if request.url.path == "/v1/info":
            asked.append(1)
            return httpx.Response(503, text="starting")
        sent.update(json.loads(request.content))
        return httpx.Response(200, text="data: [DONE]\n\n")

    sources._engine_model = None
    for _ in range(2):
        gen = sources.chat_frames(
            Config(tokens={"gateway": TOKEN}),
            {"type": "chat", "messages": [{"role": "user", "content": "hi"}]},
            transport=httpx.MockTransport(engine),
        )
        assert [frame async for frame in gen] == []
    assert sent["model"] == sources.CHAT_MODEL
    assert len(asked) == 2


async def test_a_caller_that_names_a_model_keeps_it():
    sent = {}

    def engine(request):
        sent.update(json.loads(request.content))
        return httpx.Response(200, text="data: [DONE]\n\n")

    sources._engine_model = None
    gen = sources.chat_frames(
        Config(tokens={"gateway": TOKEN}),
        {"type": "chat", "model": "some-gguf", "messages": []},
        transport=httpx.MockTransport(engine),
    )
    assert [frame async for frame in gen] == []
    assert sent["model"] == "some-gguf"


async def test_terminal_activity_is_emitted_only_when_it_changes(monkeypatch):
    """The orb's poll is every couple of seconds for as long as the gateway
    runs, so a frame per poll would be a frame per two seconds forever."""
    from surface import terminal

    readings = iter([[], ["hai-omp-1"], ["hai-omp-1"], [], []])
    monkeypatch.setattr(terminal, "active_sessions", lambda *a, **k: next(readings, []))

    frames = []
    stream = sources.poll_terminal_activity(interval=0)
    for _ in range(3):
        frames.append(await asyncio.wait_for(anext(stream), timeout=2))

    # A fourth reading of the same quiet state must not produce a fourth frame.
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(anext(stream), timeout=0.2)
    await stream.aclose()

    assert [f["data"]["busy"] for f in frames] == [False, True, False]


def _mail_config():
    return Config(tokens={"cockpit": "cockpit-secret", "surface": "surface-secret"},
                  openjarvis="http://engine.test")


def test_engine_mail_asks_as_the_cockpit_and_is_reused(monkeypatch):
    monkeypatch.setattr(sources, "_mail", None)
    seen = []

    def handler(request):
        seen.append((request.url.path, request.headers["authorization"]))
        return httpx.Response(200, json={"accounts": [{"account": "me@x.org"}]})

    transport = httpx.MockTransport(handler)
    first = sources.engine_mail(_mail_config(), transport=transport)
    again = sources.engine_mail(_mail_config(), transport=transport)
    assert seen == [("/v1/mail/recent", "Bearer cockpit-secret")]
    assert first["accounts"] == [{"account": "me@x.org"}] and "fetched" in first
    assert again is first


def test_connect_mail_posts_to_the_engines_imap_connect_and_forgets_the_cache(monkeypatch):
    monkeypatch.setattr(sources, "_mail", (0.0, {"stale": True}))
    seen = []

    def handler(request):
        seen.append((request.url.path, request.headers["authorization"],
                     json.loads(request.content)))
        return httpx.Response(200, json={"connected": True, "status": "connected"})

    answer = sources.connect_mail(
        _mail_config(), {"email": " me@x.org ", "password": "app pw", "host": ""},
        transport=httpx.MockTransport(handler))
    assert seen == [("/v1/connectors/imap/connect", "Bearer cockpit-secret",
                     {"email": "me@x.org", "password": "app pw"})]
    assert answer == {"account": "me@x.org", "connected": True}
    assert sources._mail is None


@pytest.mark.parametrize("message", [
    {"email": "nobody", "password": "x"},
    {"email": "me@x.org", "password": ""},
    {"email": "me@x.org", "password": "x", "host": 5},
])
def test_connect_mail_refuses_a_malformed_request_before_the_engine(message):
    def handler(request):
        raise AssertionError("the engine was asked")

    with pytest.raises(ValueError):
        sources.connect_mail(_mail_config(), message, transport=httpx.MockTransport(handler))


def test_connect_mail_surfaces_the_engines_refusal():
    transport = httpx.MockTransport(
        lambda request: httpx.Response(400, json={"detail": "IMAP login rejected"}))
    with pytest.raises(RuntimeError, match="IMAP login rejected"):
        sources.connect_mail(_mail_config(), {"email": "me@x.org", "password": "bad"},
                             transport=transport)


def test_mark_seen_posts_to_the_engine_and_the_cache_learns_it(monkeypatch):
    cached = {"accounts": [{"account": "me@x.org", "messages": [
        {"uid": "41", "uidvalidity": "7", "read": False},
        {"uid": "42", "uidvalidity": "7", "read": False}]}]}
    monkeypatch.setattr(sources, "_mail", (0.0, cached))
    seen = []

    def handler(request):
        seen.append((request.url.path, request.headers["authorization"],
                     json.loads(request.content)))
        return httpx.Response(200, json={"seen": True})

    mark = {"connector": "imap", "account": "me@x.org", "uid": "41", "uidvalidity": "7"}
    answer = sources.mark_seen(_mail_config(), {"type": "mail.seen", **mark},
                               transport=httpx.MockTransport(handler))
    assert seen == [("/v1/mail/seen", "Bearer cockpit-secret", mark)]
    assert answer == {"seen": True, "uid": "41"}
    assert [m["read"] for m in cached["accounts"][0]["messages"]] == [True, False]


@pytest.mark.parametrize("change", [{"uid": "1:*"}, {"account": None}, {"uidvalidity": ""}])
def test_mark_seen_refuses_a_malformed_mark_before_the_engine(change):
    def handler(request):
        raise AssertionError("the engine was asked")

    mark = {"connector": "imap", "account": "me@x.org", "uid": "41", "uidvalidity": "7"}
    with pytest.raises(ValueError):
        sources.mark_seen(_mail_config(), {**mark, **change},
                          transport=httpx.MockTransport(handler))


async def test_chat_reasoning_reads_context_as_the_surface():
    seen = []

    def answer(request):
        seen.append(request)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=(
            b'event: reasoning\ndata: {"exchange": 7, "delta": "hm"}\n\n'))

    frames = sources.chat_reasoning(
        Config(tokens={"surface": "surface-token"}), transport=httpx.MockTransport(answer))
    frame = await anext(frames)
    await frames.aclose()
    assert frame == {"type": "chat_reasoning", "data": {"exchange": 7, "delta": "hm"}}
    assert str(seen[0].url) == f"{sources.llm.CONTEXT_URL}/v1/chat/reasoning"
    assert seen[0].headers["authorization"] == "Bearer surface-token"


def test_the_unread_mail_read_asks_the_engine_for_unseen_and_is_never_cached(monkeypatch):
    monkeypatch.setattr(sources, "_mail", None)
    asked = []

    def handle(request):
        asked.append((request.url.path, dict(request.url.params), request.headers["authorization"]))
        return httpx.Response(200, json={"accounts": []})
    config = Config(tokens={"gateway": TOKEN, "cockpit": "ck"})
    transport = httpx.MockTransport(handle)
    sources.engine_mail(config, unread=30, transport=transport)
    sources.engine_mail(config, unread=30, transport=transport)
    sources.engine_mail(config, transport=transport)
    sources.engine_mail(config, transport=transport)
    assert asked == [("/v1/mail/recent", {"unseen": "true", "limit": "30"}, "Bearer ck")] * 2 \
        + [("/v1/mail/recent", {}, "Bearer ck")]


def test_a_message_marked_seen_or_read_in_the_last_answer_reads_as_read(monkeypatch):
    monkeypatch.setattr(sources, "_marked", set())
    monkeypatch.setattr(sources, "_mail", (0.0, {"accounts": [{"account": "me@x", "messages": [
        {"uid": "7", "uidvalidity": "9", "read": True}, {"uid": "8", "uidvalidity": "9"}]}]}))
    assert sources.engine_read("me@x", "9", "7")
    assert not sources.engine_read("me@x", "9", "8")
    assert not sources.engine_read("other@x", "9", "7")
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"seen": True}))
    sources.mark_seen(Config(tokens={"gateway": TOKEN, "cockpit": "ck"}),
                      {"connector": "imap", "account": "me@x", "uid": "99", "uidvalidity": "9"},
                      transport=transport)
    # 99 is deeper than the last answer: only the mark itself remembers it.
    assert sources.engine_read("me@x", "9", "99")


async def test_a_model_row_in_the_new_field_spelling_reads_as_the_old():
    rows = [{"id": "box/tiiny/q", "pronis_box": {"box": "tiiny", "available": True, "loaded": True},
             "pronis_load": {"running": 1, "queued": 0}},
            {"id": "shared/friend/m", "pronis_shared": {"remote": "friend", "available": True}},
            {"id": "local"}]
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"data": rows}))

    got = await sources.shared_models(Config(tokens={"surface": TOKEN}), transport=transport)

    assert [m["id"] for m in got] == ["box/tiiny/q", "shared/friend/m"]
    assert got[0]["pronis_box"]["loaded"] is True
    assert got[0]["pronis_load"] == {"running": 1, "queued": 0}
