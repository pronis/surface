"""The SSE framing of the chat path, and the two approvals-source shapes."""

from __future__ import annotations

import asyncio

import pytest

from hai_surface import sources
from hai_surface.config import Config
from hai_surface.sources import parse_sse
from tests.fakes import FakeApprovals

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
    config = Config(token=TOKEN)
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
    config = Config(token=TOKEN)
    result = await sources.resolve_approval(
        config, "a1", "approve", always=True, transport=fake.transport
    )
    assert result == {"status": "approve", "id": "a1"}
    assert fake.decisions == [("a1", "approve", True)]
    assert "a1" not in fake.pending


async def test_resolve_approval_rejects_an_unknown_decision():
    with pytest.raises(ValueError):
        await sources.resolve_approval(Config(token=TOKEN), "a1", "maybe")
