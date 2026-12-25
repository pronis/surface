"""Every row of Spec 1's mapping table, asserted against the translator."""

from __future__ import annotations

import pytest

from surface import sources
from surface.agui import EventType as AG
from surface.translate import (
    TOOL_RESULT_PREVIEW,
    Translator,
    importance,
    is_mail,
    is_message,
    is_work,
)
from tests.fakes import CLOUD_LEDGER_BODY, TOKENS_SPENT_BODY, bus, chunk

AGENT = "agent-uuid-1"


def types(events: list[dict]) -> list[str]:
    return [e["type"] for e in events]


def only(events: list[dict], type_: str) -> dict:
    matches = [e for e in events if e["type"] == type_]
    assert len(matches) == 1, f"expected one {type_}, got {types(events)}"
    return matches[0]


def test_tick_start_is_run_started_on_the_agent_thread():
    t = Translator()
    out = t.bus(bus("agent_tick_start", agent_id=AGENT, agent_name="scout"))
    started = only(out, AG.RUN_STARTED)
    assert started["threadId"] == AGENT
    # Nothing on the wire carries a run id; the adapter mints one.
    assert started["runId"].startswith("run-")


def test_turn_start_thread_comes_from_the_agent_key():
    t = Translator()
    started = only(t.bus(bus("agent_turn_start", agent=AGENT, input="hi")), AG.RUN_STARTED)
    assert started["threadId"] == AGENT


def test_agentless_events_land_on_the_sidecar_session_thread():
    t = Translator()
    started = only(t.bus(bus("agent_tick_start")), AG.RUN_STARTED)
    assert started["threadId"] == t.session_id


def test_tick_end_is_run_finished_and_carries_the_run_id():
    t = Translator()
    run_id = only(t.bus(bus("agent_tick_start", agent_id=AGENT)), AG.RUN_STARTED)["runId"]
    out = t.bus(bus("agent_tick_end", agent_id=AGENT, status="ok", duration=1.5))
    finished = only(out, AG.RUN_FINISHED)
    assert finished["runId"] == run_id
    assert finished["result"] == {"status": "ok", "duration": 1.5}


def test_tick_error_is_run_error_with_message_and_code():
    t = Translator()
    t.bus(bus("agent_tick_start", agent_id=AGENT))
    error = only(
        t.bus(bus("agent_tick_error", agent_id=AGENT, error="boom", code="E1")), AG.RUN_ERROR
    )
    assert error["message"] == "boom"
    assert error["code"] == "E1"


def test_a_second_report_of_one_turn_does_not_open_a_second_run():
    # The bus and the named chat frames both announce the same turn once
    # `server.stream_events` is on.
    t = Translator()
    assert types(t.bus(bus("agent_tick_start", agent_id=AGENT))).count(AG.RUN_STARTED) == 1
    assert AG.RUN_STARTED not in types(t.named("agent_turn_start", {"agent": AGENT}))


def test_workflow_skill_and_operator_events_are_steps():
    t = Translator()
    for name, key, value in [
        ("workflow_node_start", "node", "plan"),
        ("skill_execute_start", "skill", "search"),
        ("operator_tick_start", "operator", "watch"),
    ]:
        step = only(t.bus(bus(name, agent=AGENT, **{key: value})), AG.STEP_STARTED)
        assert step["stepName"] == value
    assert only(t.bus(bus("workflow_node_end", agent=AGENT, node="plan")), AG.STEP_FINISHED)


def test_tool_call_start_names_the_tool_and_mints_a_call_id():
    t = Translator()
    out = t.bus(bus("tool_call_start", agent=AGENT, tool="search", arguments={"q": "x"}))
    start = only(out, AG.TOOL_CALL_START)
    assert start["toolCallName"] == "search"
    assert start["toolCallId"].startswith("call-")


def test_tool_call_end_pairs_fifo_per_agent_and_tool():
    t = Translator()
    first = only(t.bus(bus("tool_call_start", agent=AGENT, tool="search")), AG.TOOL_CALL_START)
    second = only(t.bus(bus("tool_call_start", agent=AGENT, tool="search")), AG.TOOL_CALL_START)
    other = only(t.bus(bus("tool_call_start", agent=AGENT, tool="shell")), AG.TOOL_CALL_START)
    def end(tool):
        ended = t.bus(bus("tool_call_end", agent=AGENT, tool=tool, success=True))
        return only(ended, AG.TOOL_CALL_END)

    ends = [end("search"), end("shell"), end("search")]
    assert [e["toolCallId"] for e in ends] == [
        first["toolCallId"],
        other["toolCallId"],
        second["toolCallId"],
    ]


def test_an_end_names_its_own_call_when_parallel_calls_end_out_of_order():
    # Live 2026-12-25: six parallel web_search calls, the three the loop guard refused
    # ended first; FIFO marked the first three rows failed and the refused ones ok.
    t = Translator()
    starts = {
        cid: only(t.bus(bus("tool_call_start", agent=AGENT, tool="web_search", tool_call_id=cid)),
                  AG.TOOL_CALL_START)["toolCallId"]
        for cid in ("a", "b", "c", "d")
    }
    def status(cid, success):
        out = t.bus(bus("tool_call_end", agent=AGENT, tool="web_search", tool_call_id=cid,
                        success=success))
        delta = only(out, AG.ACTIVITY_DELTA)
        return delta["messageId"], delta["patch"][0]["value"]

    assert status("d", False) == (starts["d"], "error")
    assert status("a", True) == (starts["a"], "ok")
    assert status("c", False) == (starts["c"], "error")
    assert status("b", True) == (starts["b"], "ok")
    assert not t._tool_open()
    # A backend that numbers each turn's calls from zero reuses an id: ours stay apart.
    again = only(t.bus(bus("tool_call_start", agent=AGENT, tool="web_search", tool_call_id="a")),
                 AG.TOOL_CALL_START)["toolCallId"]
    assert again not in starts.values()


def test_tool_call_end_emits_a_truncated_result():
    t = Translator()
    t.bus(bus("tool_call_start", agent=AGENT, tool="read"))
    out = t.bus(bus("tool_call_end", agent=AGENT, tool="read", result="x" * 5000, success=True))
    result = only(out, AG.TOOL_CALL_RESULT)
    assert len(result["content"]) == TOOL_RESULT_PREVIEW + 1
    assert result["content"].endswith("…")


def test_inference_drives_the_global_avatar_mode():
    t = Translator()
    delta = only(t.bus(bus("inference_start", model="qwen", engine="llama")), AG.STATE_DELTA)
    assert delta["delta"] == [{"op": "replace", "path": "/avatar/mode", "value": "thinking"}]
    # No agent key on inference events, so the indicator is global, never per-thread.
    assert delta["threadId"] == t.session_id
    back = only(t.bus(bus("inference_end", model="qwen")), AG.STATE_DELTA)
    assert back["delta"][0]["value"] == "idle"


def test_research_is_its_own_mode_and_outlives_the_turn_that_started_it():
    """`research ask` takes minutes and the engine's tool call returns as
    soon as the run is accepted, so every "and now what" branch has to fall back
    to `research` rather than idle while one is going.
    """
    t = Translator()
    flag, mode = t.research(True)
    assert flag["delta"] == [{"op": "add", "path": "/researching", "value": True}]
    assert mode["delta"][0]["value"] == "research"

    # A turn during the run still reads thinking, and comes back to research.
    assert only(t.bus(bus("inference_start", model="qwen")), AG.STATE_DELTA)["delta"][0][
        "value"
    ] == "thinking"
    assert only(t.bus(bus("inference_end", model="qwen")), AG.STATE_DELTA)["delta"][0][
        "value"
    ] == "research"

    assert t.research(False)[-1]["delta"][0]["value"] == "idle"


def test_a_tool_call_with_no_speech_puts_the_avatar_to_work():
    t = Translator()
    out = t.bus(bus("tool_call_start", agent=AGENT, tool="shell"))
    assert only(out, AG.STATE_DELTA)["delta"][0]["value"] == "working"


def test_security_events_are_custom_plus_an_impaired_delta():
    t = Translator()
    for name, part in [
        ("security_alert", "security"),
        ("capability_denied", "capability"),
        ("taint_violation", "taint"),
        ("loop_guard_triggered", "loop_guard"),
        ("tool_timeout", "tools"),
        ("agent_budget_exceeded", "budget"),
        ("agent_stall_detected", "liveness"),
    ]:
        out = t.bus(bus(name, agent=AGENT, detail="d"))
        assert only(out, AG.CUSTOM)["name"] == "security.event"
        assert only(out, AG.STATE_DELTA)["delta"] == [
            {"op": "add", "path": f"/impaired/{part}", "value": name}
        ]


def test_channel_messages_never_reach_the_cockpit():
    t = Translator()
    assert t.bus(bus("channel_message_received", agent=AGENT, text="hello")) == []


def test_sense_triage_decision_is_a_senses_row():
    """senses' sense_triage_decided, as its channel publishes it, becomes the
    Senses table's row: score is the urgency, action the decision."""
    t = Translator()
    out = t.bus(bus(
        "sense_triage_decided",
        channel="senses", message_id="7", source="dbus-notify", kind="notification",
        taint="EXTERNAL", subject="Signal", action="react", score=0.72, threshold=0.5,
        reason="battery below 15%", spike=False,
    ))
    custom = only(out, AG.CUSTOM)
    assert custom["name"] == "sense.message"
    assert custom["value"] == {
        "source": "dbus-notify", "subject": "Signal", "kind": "notification",
        "urgency": 0.72, "decision": "react", "reason": "battery below 15%",
    }


def test_approvals_are_custom_and_a_ledger_row():
    t = Translator()
    out = t.bus(bus("approval_requested", agent=AGENT, approval_id="a1", tool="shell"))
    assert only(out, AG.CUSTOM)["name"] == "approval.requested"
    row = only(out, AG.ACTIVITY_SNAPSHOT)
    assert row["activityType"] == "approval"
    assert row["messageId"] == "approval-a1"
    resolved = t.bus(bus("approval_resolved", agent=AGENT, approval_id="a1", decision="allow"))
    assert only(resolved, AG.CUSTOM)["name"] == "approval.resolved"


def test_a2ui_panels_ride_inside_ag_ui():
    t = Translator()
    out = t.bus(bus("a2ui_panel", agent=AGENT, panel={"kind": "form"}))
    assert only(out, AG.CUSTOM)["value"] == {"kind": "form"}


def test_notification_rides_inside_ag_ui_undecided():
    t = Translator()
    out = t.bus(bus(
        "notification", agent=AGENT,
        app_name="Signal", summary="New message", body="Ana: call at 4?", urgency=1,
    ))
    custom = only(out, AG.CUSTOM)
    assert custom["name"] == "notification"
    assert custom["value"] == {
        "app": "Signal", "summary": "New message", "body": "Ana: call at 4?", "urgency": 1,
        "importance": 2, "message": True,
    }


def test_notification_defaults_missing_fields():
    t = Translator()
    out = t.bus(bus("notification", agent=AGENT, summary="Battery low"))
    value = only(out, AG.CUSTOM)["value"]
    assert value == {"app": "", "summary": "Battery low", "body": "", "urgency": 1, "importance": 1}


def test_notification_keeps_the_terminal_it_came_from():
    t = Translator()
    out = t.bus(bus("notification", agent=AGENT, summary="Claude Code", terminal="hai-claude-1"))
    assert only(out, AG.CUSTOM)["value"]["terminal"] == "hai-claude-1"


def test_notification_keeps_the_process_chain_it_came_from():
    t = Translator()
    out = t.bus(bus("notification", agent=AGENT, summary="Build done", pids=[900, 800]))
    assert only(out, AG.CUSTOM)["value"]["pids"] == [900, 800]
    for bad in ([], [900, "800"], [900, True], [1], "900"):
        out = Translator().bus(bus("notification", agent=AGENT, summary="x", pids=bad))
        assert "pids" not in only(out, AG.CUSTOM)["value"]


def test_notification_keeps_the_panel_it_opens_and_nothing_else():
    out = Translator().bus(bus("notification", agent=AGENT, summary="Research finished",
                               open={"surface": "research", "slug": "sky", "talk": "t1", "x": "y"}))
    assert only(out, AG.CUSTOM)["value"]["open"] == {"surface": "research", "slug": "sky",
                                                     "talk": "t1"}
    for bad in ("research", {"slug": "sky"}, {"surface": 3}):
        out = Translator().bus(bus("notification", agent=AGENT, summary="x", open=bad))
        assert "open" not in only(out, AG.CUSTOM)["value"]


def test_an_app_closing_its_card_is_that_notice_seen():
    [ev] = Translator("t").named("notification_closed", {"id": 7})
    assert (ev["name"], ev["value"]) == ("notification.seen", {"id": 7})
    # Only the daemon's own positive ids name a notice.
    for bad in (0, -1, True, "7", None):
        assert Translator("t").named("notification_closed", {"id": bad}) == []


def test_notification_importance_puts_a_direct_message_above_a_group():
    cases = [
        (("Signal", "Ana", "call at 4?", 1), 3),
        (("Signal", "Family", "Ana: call at 4?", 1), 2),
        # Brave's web notifications name the site above the text.
        (("Brave", "Ana", '<a href="https://web.whatsapp.com/">web.whatsapp.com</a>\n\nok', 1), 3),
        (("Brave", "Team", "web.whatsapp.com\n\nAna: ok", 1), 2),
        (("Brave", "Sale", "shop.example\n\n50% off", 1), 1),
        (("Claude Code", "Claude Code", "needs your permission", 1), 1),
        (("Battery", "Battery low", "5%", 2), 3),
        (("Updates", "3 updates", "", 0), 0),
    ]
    assert cases
    for args, want in cases:
        assert importance(*args) == want, args


@pytest.mark.parametrize("app", ["Thunderbird", "Brave", "Evolution", "KMail", "Geary", "Outlook",
                                 "Proton Mail", "Gmail"])
def test_is_mail_names_each_default_mail_client(app):
    body = "mail.google.com\n\nNew mail" if app == "Brave" else "New mail"
    assert is_mail(app, body)


def test_is_mail_leaves_other_apps_alone_and_the_setting_replaces_the_list(monkeypatch):
    assert not is_mail("Signal", "hi") and not is_mail("Brave", "shop.example\n\n50% off")
    monkeypatch.setenv("PRONIS_MAIL_APPS", "mutt")
    assert is_mail("mutt", "x") and not is_mail("Thunderbird", "x")


def test_a_mail_notification_is_quiet_and_a_marked_one_too():
    t = Translator()
    quiet = lambda data: t.bus({"type": "notification", "data": data})[0]["value"].get("quiet")  # noqa: E731
    assert quiet({"app_name": "Thunderbird", "summary": "s", "body": "b"}) is True
    assert quiet({"app_name": "Messages", "summary": "s", "body": "b", "quiet": True}) is True
    assert quiet({"app_name": "Signal", "summary": "s", "body": "b"}) is None


def test_mail_says_whether_a_mail_client_or_the_dashboard_read_it():
    t = Translator()
    value = lambda data: t.bus({"type": "notification", "data": data})[0]["value"]  # noqa: E731
    assert value({"app_name": "Thunderbird", "summary": "s", "body": "b"})["mail"] == "app"
    dashboard = value({"app_name": "me@example.org", "summary": "Ana", "body": "Lunch?",
                       "mail": True})
    assert dashboard["mail"] == "dashboard" and dashboard["quiet"] is True
    assert "mail" not in value({"app_name": "Signal", "summary": "s", "body": "b"})
    # Only `True` from inside the process marks it; any other value is not a claim.
    assert "mail" not in value({"app_name": "x", "summary": "s", "body": "b", "mail": "yes"})


def test_is_work_is_slack_by_app_web_origin_or_bridge_sender():
    assert is_work("Slack", "hi")
    assert is_work("Brave", "app.slack.com\n\nAna: ok")
    assert is_work("Messages", "hi", "slack_u0123")
    assert not is_work("Messages", "hi", "signal_ana")
    assert not is_work("Signal", "slack is down")
    value = Translator().bus({"type": "notification", "data": {
        "app_name": "Messages", "summary": "Ana", "body": "hi", "sender": "slack_u1"}})[0]["value"]
    assert value["work"] is True and value["message"] is True


def test_is_message_names_a_messenger_by_app_or_web_origin():
    assert is_message("Signal", "hi")
    assert is_message("Brave", "web.whatsapp.com\n\nAna: ok")
    assert not is_message("Brave", "shop.example\n\n50% off")
    assert not is_message("Claude Code", "needs your permission")


def test_notification_importance_reads_its_messengers_from_the_environment(monkeypatch):
    monkeypatch.setenv("PRONIS_MESSAGING_APPS", "claude code")
    assert importance("Claude Code", "Claude Code", "needs your permission", 1) == 3
    assert importance("Signal", "Ana", "hi", 1) == 1


def test_telemetry_is_dropped_by_default_and_raw_only_on_request():
    t = Translator()
    for name in ("memory_store", "trace_step", "telemetry_record", "session_start"):
        assert t.bus(bus(name, agent=AGENT)) == []
    debug = Translator(raw=True)
    assert types(debug.bus(bus("telemetry_record", agent=AGENT))) == [AG.RAW]


def test_a_chat_turn_is_one_text_message():
    t = Translator()
    out = t.chat_chunk(chunk("chatcmpl-abc"))
    assert only(out, AG.TEXT_MESSAGE_START)["messageId"] == "chatcmpl-abc"
    body = t.chat_chunk(chunk("chatcmpl-abc", content="hel"))
    assert only(body, AG.TEXT_MESSAGE_CONTENT)["delta"] == "hel"
    tail = t.chat_chunk(chunk("chatcmpl-abc", finish="stop", usage={"total_tokens": 9}))
    assert only(tail, AG.TEXT_MESSAGE_END)["messageId"] == "chatcmpl-abc"
    assert only(tail, AG.RUN_FINISHED)["result"]["usage"] == {"total_tokens": 9}


def test_a_chat_runs_finish_carries_its_answer_without_the_narration():
    # The Activity feed replays runs, not messages: after a reload the finish row is the
    # only place the answer can come back from, and the text before a tool call is narration.
    t = Translator()
    t.chat_chunk(chunk("chatcmpl-abc", content="Let me look."))
    t.named("tool_call_start", {"tool": "today"})
    t.chat_chunk(chunk("chatcmpl-abc", content="You have two meetings."))
    tail = t.chat_chunk(chunk("chatcmpl-abc", finish="stop"))
    assert only(tail, AG.RUN_FINISHED)["result"]["text"] == "You have two meetings."


def test_the_agent_branchs_single_content_chunk_is_a_whole_message():
    # `_handle_agent_stream` without `server.stream_events` sends the answer once.
    t = Translator()
    events = t.chat_chunk(chunk("chatcmpl-one")) + t.chat_chunk(
        chunk("chatcmpl-one", content="the whole answer")
    ) + t.chat_chunk(chunk("chatcmpl-one", finish="stop"))
    assert types(events).count(AG.TEXT_MESSAGE_CONTENT) == 1
    assert only(events, AG.TEXT_MESSAGE_END)


def test_the_chat_run_id_is_the_chatcmpl_id():
    t = Translator()
    started = only(t.chat_start("chatcmpl-xyz"), AG.RUN_STARTED)
    assert started["runId"] == "chatcmpl-xyz"


def test_named_chat_frames_translate_like_bus_events():
    # `stream_bridge._format_named_event` reuses the bus payloads verbatim.
    t = Translator()
    assert only(t.named("agent_turn_start", {"agent": AGENT}), AG.RUN_STARTED)
    assert only(t.named("tool_call_start", {"agent": AGENT, "tool": "search"}), AG.TOOL_CALL_START)


def test_speaking_wins_over_working():
    t = Translator()
    assert only(t.speaking(True), AG.STATE_DELTA)["delta"][0]["value"] == "speaking"
    assert t.bus(bus("tool_call_start", agent=AGENT, tool="shell")) and t._avatar_mode == "speaking"
    assert only(t.speaking(False), AG.STATE_DELTA)["delta"][0]["value"] == "working"


def test_the_reply_finishing_before_its_voice_keeps_the_mode_speaking():
    """The text streams in seconds and the voice reads it for tens more: a run
    finishing (or a new one starting) under the voice must not lower the mode,
    or a page connecting then gets a snapshot that hides its stop button."""
    t = Translator()
    t.chat_start("chatcmpl-one")
    t.speaking(True)
    t.chat_chunk(chunk("chatcmpl-one", content="Said aloud."))
    t.chat_chunk(chunk("chatcmpl-one", finish="stop"))
    assert t._avatar_mode == "speaking"
    t.chat_start("chatcmpl-two")
    assert t._avatar_mode == "speaking"
    assert only(t.speaking(False), AG.STATE_DELTA)["delta"][0]["value"] == "thinking"


def _budget_frame(dial: str, *, fraction: float) -> dict:
    """The two live bodies, with the day's spend moved to `fraction` of the allowance."""
    daily = sources.DAILY_TOKENS[dial]
    spent = {**TOKENS_SPENT_BODY, "tokens_spent": int(daily * fraction)}
    return sources.budget_frame(spent, CLOUD_LEDGER_BODY, dial)


def test_a_budget_frame_lands_on_the_budget_path_as_state():
    t = Translator()
    frame = sources.budget_frame(TOKENS_SPENT_BODY, CLOUD_LEDGER_BODY, "assistant")
    delta = only(t.bus(frame), AG.STATE_DELTA)
    assert delta["delta"] == [{"op": "add", "path": "/budget", "value": frame["data"]}]
    assert delta["threadId"] == t.session_id


def test_the_soft_line_turns_the_budget_terse_and_the_allowance_blocks_it():
    t = Translator()
    normal = only(t.bus(_budget_frame("assistant", fraction=0.0)), AG.STATE_DELTA)
    assert normal["delta"][0]["value"]["mode"] == "normal"
    at_soft_line = _budget_frame("assistant", fraction=sources.SOFT_BUDGET_RATIO)
    soft = only(t.bus(at_soft_line), AG.STATE_DELTA)
    assert soft["delta"][0]["value"]["mode"] == "terse"
    hard = only(t.bus(_budget_frame("assistant", fraction=1.0)), AG.STATE_DELTA)
    assert hard["delta"][0]["value"]["mode"] == "blocked"


def mode_of(events: list[dict]) -> str:
    return only(events, AG.STATE_DELTA)["delta"][0]["value"]


def test_a_busy_terminal_puts_the_avatar_to_work_and_quiet_puts_it_back():
    """The gap this closes: a coding agent in a cockpit terminal runs beside the
    engine, so no engine event mentions it and the orb read idle throughout."""
    t = Translator()
    assert mode_of(t.bus(bus("terminal_activity", busy=True))) == "working"
    # Same reading again says nothing; the orb is already right.
    assert t.bus(bus("terminal_activity", busy=True)) == []
    assert mode_of(t.bus(bus("terminal_activity", busy=False))) == "idle"


def test_a_quiet_terminal_never_overwrites_a_mode_it_did_not_set():
    t = Translator()
    t.bus(bus("terminal_activity", busy=True))
    assert mode_of(t.bus(bus("inference_start", model="qwen"))) == "thinking"
    # The terminal raised "working", the engine then claimed "thinking" — the
    # terminal going quiet under it must not drop the engine's own mode.
    assert t.bus(bus("terminal_activity", busy=False)) == []


def test_a_terminal_going_quiet_leaves_an_open_tool_call_working():
    t = Translator()
    t.bus(bus("terminal_activity", busy=True))
    t.bus(bus("tool_call_start", agent=AGENT, tool="shell"))
    assert t.bus(bus("terminal_activity", busy=False)) == []


def test_an_engine_turn_ending_leaves_a_busy_terminal_working():
    """What put the orb at idle with three coding sessions open: `_terminal`
    fires only on a change, so a turn settling back to `_rest()` under it had
    nothing left to re-raise the orb with."""
    t = Translator()
    t.bus(bus("terminal_activity", busy=True))
    t.bus(bus("inference_start", model="qwen"))
    assert mode_of(t.bus(bus("inference_end", model="qwen"))) == "working"


def _modes(events: list[dict]) -> list[str]:
    return [e["delta"][0]["value"] for e in events if e["type"] == AG.STATE_DELTA]


def test_a_background_turn_ending_does_not_lower_the_orb_under_everything_else():
    """What the owner saw: coding agents running for an hour with the orb at
    idle. A background lane's turn (observe, dream) ends on its own schedule,
    and `_run_finished` named "idle" outright instead of asking what else is
    still going."""
    t = Translator()
    t.bus(bus("terminal_activity", busy=True))
    t.bus(bus("agent_turn_start", agent="observe"))
    assert mode_of(t.bus(bus("agent_turn_end", agent="observe"))) == "working"


def test_one_agent_finishing_leaves_another_agent_thinking():
    t = Translator()
    t.bus(bus("agent_turn_start", agent="observe"))
    t.bus(bus("agent_turn_start", agent="coder"))
    # The first one ending says nothing about the second, which is still open:
    # the run closes, the mode does not move.
    assert not _modes(t.bus(bus("agent_turn_end", agent="observe")))
    assert mode_of(t.bus(bus("agent_turn_end", agent="coder"))) == "idle"


def test_a_research_run_survives_the_turn_that_started_it_ending():
    t = Translator()
    t.research(True)
    # A turn takes the orb for its own while it runs, and hands it back.
    assert mode_of(t.bus(bus("agent_turn_start", agent="observe"))) == "thinking"
    assert mode_of(t.bus(bus("agent_turn_end", agent="observe"))) == "research"
