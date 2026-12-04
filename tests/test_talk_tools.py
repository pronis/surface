"""A Talk turn's tool calls ride on the reply they belong to."""

from __future__ import annotations

from pronis_surface import talks
from pronis_surface.agui import EventType as AG
from pronis_surface.agui import event
from pronis_surface.state import SurfaceState
from pronis_surface.translate import Translator

THREAD = "session-1"
START = {"type": "tool_call_start",
         "data": {"agent": "orchestrator", "tool": "research", "arguments": {"q": "hi"}}}
END = {"type": "tool_call_end",
       "data": {"agent": "orchestrator", "tool": "research", "result": "found it"}}


def apply(state, events):
    for ev in events:
        state.apply(ev)


def open_reply(state, message_id="chatcmpl-1"):
    state.apply(event(AG.TEXT_MESSAGE_START, THREAD, messageId=message_id, role="assistant"))


def in_snapshot(state):
    return state.snapshot(THREAD)[1]["messages"]


def test_a_running_tool_is_in_the_snapshot_of_a_page_attaching_mid_turn():
    state, translator = SurfaceState(), Translator(THREAD)
    open_reply(state)
    apply(state, translator.bus(START))
    message = in_snapshot(state)[0]
    assert message["open"] is True
    assert [(t["name"], t["args"], t["result"]) for t in message["tools"]] \
        == [("research", "{'q': 'hi'}", None)]


def test_a_finished_tool_stays_on_the_kept_message_and_in_the_talk_file(tmp_path, monkeypatch):
    monkeypatch.setenv("HAI_TALKS_DIR", str(tmp_path))
    state, translator = SurfaceState(), Translator(THREAD)
    open_reply(state)
    apply(state, translator.bus(START) + translator.bus(END))
    state.apply(event(AG.TEXT_MESSAGE_END, THREAD, messageId="chatcmpl-1"))
    assert "open" not in state.messages[0]
    assert state.messages[0]["tools"][0]["result"] == "found it"
    talks.save("0123456789ab", state.messages)
    kept = talks.load("0123456789ab")["messages"][0]
    assert (kept["tools"][0]["name"], kept["tools"][0]["result"]) == ("research", "found it")


def test_a_tool_outside_a_reply_belongs_to_no_message():
    state, translator = SurfaceState(), Translator(THREAD)
    state.apply(event(AG.TEXT_MESSAGE_START, THREAD, messageId="user-1", role="user"))
    apply(state, translator.bus(START) + translator.bus(END))
    assert "tools" not in in_snapshot(state)[0]


def thinking(exchange, delta):
    return {"type": "chat_reasoning", "data": {"exchange": exchange, "delta": delta}}


def test_how_far_the_model_has_read_is_not_kept_with_the_reply():
    state, translator = SurfaceState(), Translator(THREAD)
    open_reply(state)
    events = translator.bus({"type": "chat_reasoning", "data": {"exchange": 7, "reading": 38}})
    assert [(e["name"], e["value"]["reading"]) for e in events] == [("talk.reading", 38)]
    apply(state, events)
    assert "tools" not in in_snapshot(state)[0]


def test_each_model_call_writes_one_thinking_row_above_its_tool():
    state, translator = SurfaceState(), Translator(THREAD)
    open_reply(state)
    apply(state, translator.bus(thinking(7, "first ")) + translator.bus(thinking(7, "thought"))
          + translator.bus(START) + translator.bus(END) + translator.bus(thinking(8, "second")))
    rows = in_snapshot(state)[0]["tools"]
    assert [(t.get("kind"), t["name"], t["result"]) for t in rows] == [
        ("thinking", "thinking", "first thought"),
        (None, "research", "found it"),
        ("thinking", "thinking", "second"),
    ]


def test_thinking_with_no_reply_open_belongs_to_no_message():
    state, translator = SurfaceState(), Translator(THREAD)
    state.apply(event(AG.TEXT_MESSAGE_START, THREAD, messageId="user-1", role="user"))
    apply(state, translator.bus(thinking(7, "stray")))
    assert "tools" not in in_snapshot(state)[0]


def test_thinking_is_not_replayed_to_a_page_that_has_it_in_the_snapshot():
    state, translator = SurfaceState(), Translator(THREAD)
    open_reply(state)
    apply(state, translator.bus(thinking(7, "once")))
    assert state.feed == []


def test_a_tool_called_mid_reply_drops_the_narration_before_it():
    """2026-11-14: a local model's step before a tool call read "[tool_call:system_status]
    I need to check..." and once a whole retrieved docs excerpt; the answer is only the
    text after the last tool call, as in the EvolveJarvis app."""
    state, translator = SurfaceState(), Translator(THREAD)
    open_reply(state)
    state.apply(event(AG.TEXT_MESSAGE_CONTENT, THREAD, messageId="chatcmpl-1", delta="Let me look. "))
    apply(state, translator.bus(thinking(8, "hm")) + translator.bus(START) + translator.bus(END))
    state.apply(event(AG.TEXT_MESSAGE_CONTENT, THREAD, messageId="chatcmpl-1", delta="Found it."))
    message = in_snapshot(state)[0]
    assert message["content"] == "Found it."
    assert [(t["name"], t["at"]) for t in message["tools"]] == [("thinking", 0), ("research", 0)]
    assert message["tools"][0]["result"] == "hm"  # the step's reasoning stays in its row
    # 2026-11-18: the owner heard it spoken and could not find it; it is kept on the row it
    # led to, which the page draws and the next turn's history never carries.
    assert [t.get("said") for t in message["tools"]] == [None, "Let me look. "]
