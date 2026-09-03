"""The SSE framing of the chat path: unnamed chunks, and the named lifecycle frames."""

from __future__ import annotations

from hai_surface.sources import parse_sse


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
