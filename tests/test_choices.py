"""The one model picker's lists, its kept pick, and a subscription turn end to end."""

from __future__ import annotations

import json
import sys
import time

import httpx
import pytest

from surface import choices, coding, desk_idle, dreamfile, llm, sources, subscription
from surface.config import COCKPIT, GATEWAY, SURFACE, Config
from surface.gateway import Gateway, _Client
from surface.handlers import models as models_area

LOCAL = [
    {"id": "local:/m/Qwen3-0.6B-Q8_0.gguf", "name": "Qwen3-0.6B-Q8_0.gguf", "active": True},
    {"id": "local:/m/NVIDIA-Nemotron-3-Nano-4B-UD-Q4_K_XL.gguf",
     "name": "NVIDIA-Nemotron-3-Nano-4B-UD-Q4_K_XL.gguf", "active": False},
]
CLOUD = {"configured": True, "local_only": False,
         "routes": [{"id": "cloud:reason", "purpose": "reason", "model": "deepseek/v4"},
                    {"id": "cloud:cheap", "purpose": "cheap", "model": "deepseek/flash"}]}
TIERS = [
    {"name": "ctx-local", "runner": "ctx", "model": "local", "use_for": "", "plans": True},
    {"name": "local", "runner": "omp", "model": "hai/hai-local", "use_for": "", "plans": False},
    {"name": "haiku", "runner": "claude", "model": "haiku", "use_for": "quick", "plans": True},
    {"name": "opus", "runner": "claude", "model": "opus", "use_for": "", "plans": True},
    {"name": "ctx-flash", "runner": "ctx", "model": "deepseek/flash", "use_for": "", "plans": True},
    {"name": "openrouter-coder", "runner": "omp", "model": "x/coder", "use_for": "",
     "plans": False},
    {"name": "ctx-coder", "runner": "ctx", "model": "x/unrouted", "use_for": "", "plans": True},
]


def options(consumer: str, *, cloud: dict = CLOUD) -> list[dict]:
    return choices.model_options(consumer, local=LOCAL, cloud=cloud, tiers=TIERS)


def ids(consumer: str, **kw) -> list[str]:
    return [o["id"] for o in options(consumer, **kw)]


@pytest.mark.parametrize("consumer", choices.CONSUMERS)
def test_every_picker_has_options_each_says_what_it_is_and_none_is_greyed(consumer):
    listed = options(consumer)
    assert listed, f"the {consumer} picker is empty"
    for option in listed:
        assert option["id"] and option["label"]
        assert option["group"] in ("best", "subscription", "local", "cloud", "power")
        # The owner's ask (2026-10-21): what a picker cannot run is left out, not greyed.
        assert "disabled" not in option, option


STATES = {"running", "loaded", "idle", "busy"}
LISTED = [
    {"id": "shared/any", "owned_by": "hai", "pronis_shared": {
        "remote": "hai", "available": True, "any": True, "label": "model-a"}},
    {"id": "shared/friend/model-b", "owned_by": "friend",
     "pronis_shared": {"remote": "friend", "available": True}},
    {"id": "box/tiiny/Q", "owned_by": "tiiny", "pronis_box": {"available": True, "loaded": True}},
    {"id": "shared/hai/local", "owned_by": "hai", "pronis_load": {"waiting": 1},
     "pronis_shared": {"remote": "hai", "own": True, "available": True, "label": "m"}},
]


@pytest.mark.parametrize("consumer", choices.CONSUMERS)
def test_every_option_of_every_picker_has_a_known_state_and_no_tick_in_its_label(consumer):
    listed = [*options(consumer), *choices.shared_options(LISTED)]
    assert len(listed) > 4
    for option in listed:
        assert option.get("state", "idle") in STATES, option
        assert "✓" not in option["label"], option
        assert isinstance(option.get("meta", ""), str) and isinstance(option.get("on", False), bool)
    assert {"running", "busy"} <= {o["state"] for o in listed if "state" in o}


def labels(consumer: str, **kw) -> list[str]:
    return [o["label"] for o in options(consumer, **kw)]


def test_the_header_lists_the_ggufs_by_name_and_each_model_it_can_chat_with_once():
    assert ids("header") == ["none", "on-demand", "sharing", "best", "local:/m/Qwen3-0.6B-Q8_0.gguf",
                             "local:/m/NVIDIA-Nemotron-3-Nano-4B-UD-Q4_K_XL.gguf",
                             "tier:haiku", "tier:opus", "tier:ctx-flash"]
    assert labels("header")[3:] == ["best", "Qwen3 0.6B", "Nemotron 3 Nano 4B", "haiku", "opus", "flash"]
    # A GGUF chats either way; a cloud or subscription model in one completion, for now.
    modes = {o["id"]: o.get("modes") for o in options("header")}
    assert modes["local:/m/Qwen3-0.6B-Q8_0.gguf"] == ["agent", "completion"]
    assert modes["tier:haiku"] == modes["tier:ctx-flash"] == ["completion"]


def test_an_embedding_gguf_is_not_a_model_the_chat_can_load():
    embedder = {"id": "local:/m/nomic-embed-text-v1.5.Q8_0.gguf",
                "name": "nomic-embed-text-v1.5.Q8_0.gguf", "active": False}
    listed = choices.model_options("header", local=[*LOCAL, embedder], cloud=CLOUD, tiers=TIERS)
    assert embedder["id"] not in [o["id"] for o in listed]


def test_the_other_pickers_name_the_loaded_gguf_and_keep_only_what_they_can_run():
    # The planner must not write: no omp agent. ctx-coder's model has no route, but a
    # coding run does not need one.
    assert ids("planner") == ["tier:ctx-local", "tier:haiku", "tier:opus", "tier:ctx-flash",
                              "tier:ctx-coder"]
    assert labels("planner")[0] == "Qwen3 0.6B"
    # The Coder always runs an agent.
    assert ids("coder") == ["tier:local", "tier:haiku", "tier:opus", "tier:openrouter-coder"]
    # The brief takes one completion and may not escalate: the loaded GGUF and the subscription.
    assert ids("morning") == ["tier:ctx-local", "tier:haiku", "tier:opus"]
    assert labels("morning") == ["Qwen3 0.6B", "haiku", "opus"]


def test_a_job_picks_among_the_models_of_its_own_mode():
    listed = options("jobs")
    assert [o["id"] for o in listed] == [f"tier:{t['name']}" for t in TIERS]
    by_mode = {}
    for o in listed:
        by_mode.setdefault(o["mode"], []).append(o["label"])
    assert by_mode == {"completion": ["Qwen3 0.6B", "flash", "unrouted"],
                       "agent": ["Qwen3 0.6B", "haiku", "opus", "coder"]}


#: context's "whichever local model is loaded", the owner's box first (boxes.ANY_LOCAL).
ANY_LOCAL = [
    {"name": "ctx-any-local", "runner": "ctx", "model": "any-local", "use_for": "", "plans": True},
    {"name": "any-local", "runner": "omp", "model": "hai/any-local", "use_for": "", "plans": True},
]


def test_a_job_may_pick_whichever_local_model_is_loaded_in_either_mode():
    tiers = [*ANY_LOCAL, *TIERS]
    found = {o["id"]: o for o in choices.model_options("jobs", local=LOCAL, cloud=CLOUD,
                                                       tiers=tiers)}
    for name, mode in (("ctx-any-local", "completion"), ("any-local", "agent")):
        option = found[f"tier:{name}"]
        assert (option["group"], option["mode"], option["label"]) == (
            "local", mode, "any loaded, box first")
    # Beside the loaded GGUF, never folded into it as the same model.
    assert {"tier:ctx-local", "tier:local"} <= set(found)
    # Only the GGUF is the Morning default; the header lists the box's models itself.
    assert choices.local_tier(tiers) == "tier:ctx-local"
    listed = {o["id"] for o in choices.model_options("header", local=LOCAL, cloud=CLOUD,
                                                     tiers=tiers)}
    assert not {"tier:ctx-any-local", "tier:any-local"} & listed
    # Morning takes one completion, and stays local when privacy mode is on.
    for cloud in (CLOUD, {**CLOUD, "configured": False, "local_only": True}):
        morning = [o["id"] for o in choices.model_options("morning", local=LOCAL, cloud=cloud,
                                                          tiers=tiers)]
        assert morning[:2] == ["tier:ctx-local", "tier:ctx-any-local"]
        assert "tier:any-local" not in morning


def test_a_job_on_any_local_asks_context_for_it_with_the_local_tuning(monkeypatch):
    monkeypatch.setenv(llm.JOB_ENV, "ctx-any-local")
    posted = Posted(monkeypatch)
    monkeypatch.setattr(coding, "tiers", lambda argv=None: [*ANY_LOCAL, *TIERS])
    monkeypatch.setattr(llm, "ask", lambda *a, **k: pytest.fail("the lane was asked"))

    assert complete() == "local answer"
    assert posted.bodies[0]["model"] == "any-local"
    assert posted.bodies[0]["frequency_penalty"] == 0.6


def test_a_job_or_morning_on_a_box_model_asks_context_for_it_by_name(monkeypatch):
    monkeypatch.setenv(llm.JOB_ENV, "box/tiiny/Qwen/Qwen3.6-35B-A3B")
    posted = Posted(monkeypatch)
    monkeypatch.setattr(llm, "ask", lambda *a, **k: pytest.fail("the lane was asked"))

    assert complete() == "local answer"
    assert posted.bodies[0]["model"] == "box/tiiny/Qwen/Qwen3.6-35B-A3B"
    assert posted.bodies[0]["frequency_penalty"] == 0.6


def test_a_saved_box_pick_the_box_no_longer_has_falls_back_to_any_local(monkeypatch):
    # 2026-12-12: the Morning pick still named Qwen3.6, deleted from the box; context
    # stopped the running model to start it, and the box was left with no chat model.
    monkeypatch.delenv(llm.JOB_ENV, raising=False)
    choices.write_pick("morning", "box/tiiny/Qwen/Qwen3.6-35B-A3B")
    posted = Posted(monkeypatch)
    posted.boxes = ["box/tiiny/orcarouter/Qwen4-35B-A3B"]

    assert complete(settings=True) == "local answer"
    assert posted.bodies[0]["model"] == "any-local"


def test_a_box_pick_is_kept_when_the_box_list_cannot_be_read(monkeypatch):
    monkeypatch.setenv(llm.JOB_ENV, "box/tiiny/Qwen/Qwen3.6-35B-A3B")
    posted = Posted(monkeypatch)

    def down(url, **kw):
        raise httpx.ConnectError("down")
    monkeypatch.setattr(llm.httpx, "get", down)
    complete()
    assert posted.bodies[0]["model"] == "box/tiiny/Qwen/Qwen3.6-35B-A3B"


def test_a_model_two_tiers_share_is_listed_once():
    twin = [*TIERS, {"name": "haiku-2", "runner": "claude", "model": "haiku", "plans": True}]
    for consumer in choices.CONSUMERS:
        assert "tier:haiku-2" not in [o["id"] for o in choices.model_options(
            consumer, local=LOCAL, cloud=CLOUD, tiers=twin)], consumer


def test_privacy_mode_leaves_out_every_model_that_would_chat_off_the_box():
    locked = {**CLOUD, "configured": False, "local_only": True}
    assert ids("header", cloud=locked) == [
        "none", "on-demand", "sharing", "best", *[m["id"] for m in LOCAL]]
    assert ids("morning", cloud=locked) == ["tier:ctx-local"]
    # A coding run's cloud tier goes through context, which refuses it itself.
    assert ids("coder", cloud=locked) == ids("coder")


def test_the_loaded_gguf_and_a_friends_model_chat_both_ways():
    assert choices.chat_modes("") == choices.chat_modes("shared/ada-box/Tiny") == (
        "agent", "completion")
    assert choices.chat_modes("tier:haiku") == choices.chat_modes("cloud:reason") == (
        "completion",)


def test_the_local_tier_is_the_one_completion_on_the_loaded_gguf():
    assert choices.local_tier(TIERS) == "tier:ctx-local"
    assert choices.local_tier([t for t in TIERS if t["name"] != "ctx-local"]) == ""


def test_the_on_demand_choice_says_on_when_it_is_on():
    listed = choices.model_options("header", local=[], cloud=CLOUD, tiers=[], on_demand=True)
    assert [o["label"] for o in listed] == ["no model", "load when needed", "share with friends", "best"]
    assert [o.get("on") for o in listed] == [None, True, False, None]


def test_the_transcription_row_needs_a_keyed_box_and_says_on_when_on():
    def row(**kw):
        listed = choices.model_options("header", local=[], cloud=CLOUD, tiers=[], **kw)
        return [o for o in listed if o["id"] == choices.STT]
    assert row() == [] and row(stt=True) == []
    assert row(stt_box="tiiny")[0]["label"] == "transcribe on tiiny"
    assert row(stt_box="tiiny", stt=True)[0]["on"] is True and row(stt_box="tiiny")[0]["on"] is False
    assert row(stt_box="tiiny")[0]["group"] == "power"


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
        self.headers: list[dict] = []
        self.timeouts: list[float] = []
        # What `/v1/models?shared=boxes` lists: the models installed on the owner's boxes.
        self.boxes = ["box/tiiny/Qwen/Qwen3.6-35B-A3B", "box/tiiny/orcarouter/Qwen4-35B-A3B"]
        monkeypatch.setattr(llm.httpx, "post", self.post)
        monkeypatch.setattr(llm.httpx, "get", self.get)

    def get(self, url, *, headers, params, timeout):
        assert params == {"shared": "boxes"}
        return httpx.Response(200, json={"data": [{"id": i} for i in self.boxes]},
                              request=httpx.Request("GET", url))

    def post(self, url, *, headers, json, timeout):  # noqa: A002 - httpx's own name
        self.bodies.append(json)
        self.headers.append(headers)
        self.timeouts.append(timeout)
        return httpx.Response(200, json={"choices": [{"message": {"content": "local answer"}}]},
                              request=httpx.Request("POST", url))


def complete(**kw):
    return llm.complete("t", "sys", "usr", max_tokens=9, timeout=1.0,
                        local_extra={"frequency_penalty": 0.6}, **kw)


def test_with_no_choice_the_request_is_the_local_one_with_its_tuning(monkeypatch):
    monkeypatch.delenv(llm.JOB_ENV, raising=False)
    posted = Posted(monkeypatch)

    assert complete(settings=True) == "local answer"
    assert posted.bodies[0]["model"] == "any-local" and posted.bodies[0]["frequency_penalty"] == 0.6
    assert posted.headers[0][llm.TASK_HEADER] == "surface"


def test_the_local_request_names_its_caller_as_the_task(monkeypatch):
    monkeypatch.delenv(llm.JOB_ENV, raising=False)
    posted = Posted(monkeypatch)

    complete(parent="inbox")
    assert posted.headers[0][llm.TASK_HEADER] == "inbox"


def test_a_call_inside_a_scheduled_job_is_marked_background(monkeypatch):
    monkeypatch.delenv(llm.JOB_ENV, raising=False)
    monkeypatch.setenv(llm.RUNNER_JOB_ENV, "morning-brief")
    posted = Posted(monkeypatch)
    complete(parent="inbox")
    assert posted.headers[0][llm.PRIORITY_HEADER] == "background"
    monkeypatch.delenv(llm.RUNNER_JOB_ENV)
    complete(parent="inbox")
    assert llm.PRIORITY_HEADER not in posted.headers[1]


def test_a_call_inside_a_job_that_names_a_kind_sends_it(monkeypatch):
    monkeypatch.delenv(llm.JOB_ENV, raising=False)
    monkeypatch.setattr(desk_idle, "unattended", lambda: False)
    posted = Posted(monkeypatch)
    monkeypatch.setenv(llm.KIND_ENV, "human")
    complete()
    assert posted.headers[0][llm.KIND_HEADER] == "human"
    # No kind (a chat, a job that names none, an empty export): no header, served as before.
    for unset in (None, ""):
        monkeypatch.delenv(llm.KIND_ENV, raising=False)
        if unset is not None:
            monkeypatch.setenv(llm.KIND_ENV, unset)
        complete()
    assert all(llm.KIND_HEADER not in h for h in posted.headers[1:])


# What context answers when no model it can reach is cleared for the kind (`_error` in
# context/app.py: {"error": {"message", "code"}}, status 422).
NOT_CLEARED_BODY = {"error": {
    "message": "hai-local is not cleared for human work; no local model here is cleared for it: "
               "a cloud tier or a bigger box can take it",
    "type": "invalid_request_error", "code": "model_not_cleared"}}


NAMED_BODY = {"error": {
    "message": "box/tiiny/gemma is not cleared for human work; name a model that is, or send it to a "
               "cloud tier or a bigger box",
    "type": "invalid_request_error", "code": "model_not_cleared"}}


def _refuse(monkeypatch, status=422, body=None):
    monkeypatch.setattr(llm, "_refusal", None)
    monkeypatch.setattr(llm.httpx, "post", lambda url, **kw: httpx.Response(
        status, json=body or NOT_CLEARED_BODY, request=httpx.Request("POST", url)))


def test_a_refusal_as_not_cleared_ends_the_job_in_the_waiting_status(monkeypatch, capsys):
    monkeypatch.delenv(llm.JOB_ENV, raising=False)
    monkeypatch.setenv(llm.KIND_ENV, "human")
    _refuse(monkeypatch)
    with pytest.raises(httpx.HTTPStatusError):  # callers keep seeing the HTTP error they always did
        complete()
    assert llm.exit_status(1) == llm.NOT_CLEARED_EXIT == 75
    assert capsys.readouterr().out == ""  # waiting is not a complaint
    assert llm.exit_status(0) == 0  # a run that finished is not made to wait


def test_a_refusal_ends_with_the_run_it_belongs_to(monkeypatch):
    monkeypatch.delenv(llm.JOB_ENV, raising=False)
    monkeypatch.setenv(llm.KIND_ENV, "human")
    _refuse(monkeypatch)
    with pytest.raises(httpx.HTTPStatusError):
        complete()
    assert llm.exit_status(1) == 75
    assert llm.exit_status(1) == 1  # read once: another failure is a plain one
    _refuse(monkeypatch)
    with pytest.raises(httpx.HTTPStatusError):
        complete()
    Posted(monkeypatch)  # the box is back: the later call answers, the earlier refusal is moot
    complete()
    assert llm.exit_status(1) == 1


def test_a_model_the_job_names_that_is_not_cleared_fails_with_its_own_status_and_words(monkeypatch, capsys):
    # The Background panel's pick for a job is a named model: context refuses it outright and
    # no box coming back changes that, so the job must not wait behind a "box away" notice.
    monkeypatch.setenv(llm.JOB_ENV, "box/tiiny/gemma")
    monkeypatch.setenv(llm.KIND_ENV, "human")
    monkeypatch.setattr(llm, "_box_gone", lambda token, model: False)
    _refuse(monkeypatch, body=NAMED_BODY)
    with pytest.raises(httpx.HTTPStatusError):
        complete()
    assert llm.exit_status(1) == llm.NOT_CLEARED_NAMED_EXIT == 76
    assert capsys.readouterr().out == (
        "box/tiiny/gemma is not cleared for human work: pick another model in the Background panel "
        "for this job, or clear it in the clearance panel\n")


@pytest.mark.parametrize("status, body", [
    (422, {"error": {"message": "bad body", "code": "invalid_request"}}),
    (422, {"detail": "unprocessable"}),
    (500, NOT_CLEARED_BODY),
])
def test_any_other_refusal_stays_a_plain_failure(monkeypatch, status, body):
    monkeypatch.delenv(llm.JOB_ENV, raising=False)
    monkeypatch.setenv(llm.KIND_ENV, "human")
    _refuse(monkeypatch, status, body)
    with pytest.raises(httpx.HTTPStatusError):
        complete(sleep=lambda s: None)
    assert llm.exit_status(1) == 1


def test_a_stale_refusal_never_outlives_a_call_that_took_another_path(monkeypatch):
    monkeypatch.delenv(llm.JOB_ENV, raising=False)
    monkeypatch.setenv(llm.KIND_ENV, "human")
    monkeypatch.setattr(coding, "tiers", lambda argv=None: TIERS)
    # The cloud lane never reaches context, so an earlier refusal in the process is not its answer.
    choices.write_pick("morning", "tier:haiku")
    _refuse(monkeypatch)
    with pytest.raises(httpx.HTTPStatusError):
        complete()
    monkeypatch.setattr(llm, "ask", lambda tier, prompt, *, parent: {"text": "tier answer"})
    assert complete(settings=True, parent="morning") == "tier answer"
    assert llm.exit_status(1) == 1
    # Nor does a call that never got an HTTP answer at all.
    _refuse(monkeypatch)
    with pytest.raises(httpx.HTTPStatusError):
        complete()

    def down(url, **kw):
        raise httpx.ConnectError("no route")
    monkeypatch.setattr(llm.httpx, "post", down)
    with pytest.raises(httpx.ConnectError):
        complete(sleep=lambda s: None)
    assert llm.exit_status(1) == 1


def test_a_chat_outside_a_job_never_waits_on_a_refusal(monkeypatch):
    monkeypatch.delenv(llm.JOB_ENV, raising=False)
    monkeypatch.delenv(llm.KIND_ENV, raising=False)
    _refuse(monkeypatch)
    with pytest.raises(httpx.HTTPStatusError):
        complete()
    assert llm.exit_status(1) == 1


def test_a_background_call_waits_out_a_box_turn_before_its_own_timeout(monkeypatch):
    # 2026-12-13: work-summary's one call waited in context's gate behind a coding lane's
    # 5 to 7 minute calls and the box's equal rest; its 300 s ran out in the queue three times,
    # each retry rejoining the back, and the model never saw it.
    monkeypatch.delenv(llm.JOB_ENV, raising=False)
    monkeypatch.setenv(llm.RUNNER_JOB_ENV, "work-summary")
    posted = Posted(monkeypatch)
    complete()
    # Two turns ahead at most: the call running (a box cuts a reply at 600 s) and its rest
    # (context's `REST_MAX_S`, 300 s), then the lane's next request queued before this one.
    assert llm.BOX_TURN_S >= 2 * (600 + 300)
    assert posted.timeouts[0] == 1.0 + llm.BOX_TURN_S
    monkeypatch.delenv(llm.RUNNER_JOB_ENV)
    monkeypatch.setattr(desk_idle, "unattended", lambda: False)
    complete()
    assert posted.timeouts[1] == 1.0


@pytest.mark.parametrize("idle, marked", [(True, True), (False, False), (None, False)])
def test_a_call_with_nobody_at_the_desktop_is_marked_background(idle, marked, monkeypatch):
    # An open Morning page wrote the new day's text at 04:00 as the owner's own request, which
    # cut a coding agent's reply on the model box (2026-12-11).
    monkeypatch.delenv(llm.JOB_ENV, raising=False)
    monkeypatch.delenv(llm.RUNNER_JOB_ENV, raising=False)
    desk = desk_idle.Desk(dict)
    desk._state = idle
    monkeypatch.setattr(desk_idle, "_shared", desk)
    posted = Posted(monkeypatch)
    complete(parent="morning")
    assert (posted.headers[0].get(llm.PRIORITY_HEADER) == "background") is marked


def test_a_call_someone_waits_on_is_never_background_with_nobody_at_the_desktop(monkeypatch):
    # 2026-12-11: an `@claude` call typed on the phone waited its whole 120 s timeout as
    # background work behind a running job, because nobody was at the desktop.
    monkeypatch.delenv(llm.JOB_ENV, raising=False)
    monkeypatch.delenv(llm.RUNNER_JOB_ENV, raising=False)
    desk = desk_idle.Desk(dict)
    desk._state = True
    monkeypatch.setattr(desk_idle, "_shared", desk)
    posted = Posted(monkeypatch)
    complete(waited_on=True)
    assert llm.PRIORITY_HEADER not in posted.headers[0]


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
if "--list-tiers" in sys.argv:
    print(json.dumps({"tiers": [{"name": "haiku", "runner": "claude", "model": "haiku"},
                                {"name": "ctx-flash", "runner": "ctx", "model": "deepseek/flash"},
                                {"name": "ctx-coder", "runner": "ctx", "model": "x/unrouted"}]}))
    sys.exit(0)
prompt = sys.stdin.read()
tier = sys.argv[sys.argv.index("--ask") + 1]
print(json.dumps({"ok": True, "text": "answered " + tier + ": " + prompt, "tier": tier,
    "runner": "claude", "cost_usd": 0.001, "seconds": 1.0,
    "rate_limits": {"five_hour": {"used": %(used)s, "resets_at": %(reset)s}},
    "parent": os.environ.get("PRONIS_RUN_PARENT")}))
"""


@pytest.fixture
def lane(monkeypatch, tmp_path):
    """The coding lane as a script: what `llm.ask` runs, the argv and env it really gets."""
    def make(used: float = 0.3, reset: float | None = None) -> None:
        script = tmp_path / "lane.py"
        script.write_text(FAKE_LANE % {"used": used, "reset": reset or time.time() + 3600})
        monkeypatch.setenv("PRONIS_CODER_CLI", f"{sys.executable} {script}")
    make()
    return make


def config(tmp_path, **kw) -> Config:
    toml = tmp_path / "dream.toml"
    toml.write_text('[operator]\ndial = "assistant"\n')
    return Config(tokens={GATEWAY: "g", SURFACE: "s", COCKPIT: "c"}, dream_toml=str(toml), **kw)


def ledger(local_only: bool = False) -> httpx.MockTransport:
    return httpx.MockTransport(lambda _r: httpx.Response(
        200, json={"configured": True, "local_only": local_only, "routes": []}))


async def turn(cfg: Config, transport=None, tier: str = "haiku") -> list[dict]:
    request = {"model": f"tier:{tier}", "messages": [{"role": "user", "content": "hi"}]}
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



async def test_a_cloud_tier_chats_by_escalating_on_the_route_that_serves_its_model(lane, tmp_path):
    seen = []

    def answer(request):
        if request.method == "GET":
            return httpx.Response(200, json={"configured": True, "local_only": False,
                                             "routes": CLOUD["routes"]})
        seen.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "via cloud"}}]})
    # The lane is never run: only the gateway may drive a cloud model, and it escalates.
    frames = await turn(config(tmp_path), httpx.MockTransport(answer), tier="ctx-flash")
    assert frames[0]["choices"][0]["delta"]["content"] == "via cloud"
    assert seen[0].headers["x-pronis-escalate"] == "cheap"
    assert seen[0].headers["authorization"] == "Bearer g"
    with pytest.raises(RuntimeError, match="no context route serves x/unrouted"):
        await turn(config(tmp_path), httpx.MockTransport(answer), tier="ctx-coder")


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


async def test_only_the_coder_pickers_name_the_runner_executable(gateway, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("MISE_DATA_DIR", str(tmp_path / "mise"))
    monkeypatch.setenv("PATH", str(tmp_path / "path"))
    monkeypatch.setattr(coding, "USER_BIN", (tmp_path / ".bun/bin", tmp_path / ".local/bin"))
    monkeypatch.setattr(coding, "read_env", lambda name: None)
    gw = gateway()

    async def notes():
        menu = (await models_area.model_menu(gw))["choices"]
        return {key: {o["id"]: o.get("meta") for o in picker["options"]}
                for key, picker in menu.items()}

    missing = await notes()
    assert missing["coder"]["tier:local"] == "omp not found"
    assert missing["planner"]["tier:haiku"] == "claude not found"
    assert not missing["planner"]["tier:ctx-local"]
    assert not missing["jobs"]["tier:haiku"]
    assert not missing["header"]["tier:haiku"]
    for binary in (tmp_path / ".local/bin/omp", tmp_path / "path/claude"):
        binary.parent.mkdir(parents=True)
        binary.touch(mode=0o755)
    found = await notes()
    assert found["coder"]["tier:local"] == "omp found"
    assert found["planner"]["tier:haiku"] == "claude found"
    assert found["coder"].keys() == missing["coder"].keys()

    (tmp_path / ".local/bin/omp").unlink()
    installed = tmp_path / "mise/installs/github-can1357-oh-my-pi/latest/omp"
    installed.parent.mkdir(parents=True)
    installed.touch(mode=0o755)
    assert coding.runner_notes()["omp"] == "omp found"
    blocked = tmp_path / ".bun/bin/omp"
    blocked.parent.mkdir(parents=True)
    blocked.touch(mode=0o644)
    assert coding.runner_notes()["omp"] == "omp not found"

    monkeypatch.setattr(coding, "read_env", lambda name: "custom-lane")
    assert not (await notes())["coder"]["tier:local"]


async def test_a_subscription_pick_is_kept_across_a_restart_and_a_local_pick_clears_it(
        gateway, monkeypatch):
    first = gateway()
    menu = await first.select_model(_Client(COCKPIT), {"model": "tier:haiku"})
    assert menu["selected"] == "tier:haiku"

    assert gateway()._pick == "tier:haiku", "a second gateway reads what the first kept"
    assert choices.read_pick("header") == "tier:haiku"

    async def loaded():
        return None
    monkeypatch.setattr("surface.models.loaded_model", loaded)
    monkeypatch.setattr("surface.models.select_none", lambda: _value(None))
    await first.select_model(_Client(COCKPIT), {"model": "none"})
    assert gateway()._pick == ""


async def test_only_a_tier_that_answers_without_tools_may_be_picked_for_the_header(gateway):
    first = gateway()
    for bad in ("tier:openrouter-coder", "tier:local", "tier:ctx-coder", "tier:nothing"):
        with pytest.raises(ValueError):
            await first.select_model(_Client(COCKPIT), {"model": bad})
    assert first._pick == ""
    await first.select_model(_Client(COCKPIT), {"model": "tier:ctx-flash"})
    assert first._pick == "tier:ctx-flash"


async def test_the_local_tier_in_the_header_is_the_loaded_gguf_not_a_kept_pick(
        gateway, monkeypatch):
    async def loaded():
        return "/m/Qwen3-0.6B-Q8_0.gguf"
    monkeypatch.setattr("surface.models.loaded_model", loaded)
    first = gateway()
    await first.select_model(_Client(COCKPIT), {"model": "tier:haiku"})
    menu = await first.select_model(_Client(COCKPIT), {"model": "tier:ctx-local"})
    assert first._pick == "" and choices.read_pick("header") == ""
    # A pick saved before the header listed GGUFs (2026-10-21) reads as the loaded one.
    assert menu["selected"] == menu["choices"]["header"]["selected"] == menu["gguf"]


async def test_the_menu_carries_every_pickers_list_and_morning_keeps_its_own_pick(gateway):
    first = gateway()
    await first.select_morning_model(_Client(COCKPIT), {"model": "tier:opus"})
    menu = await models_area.model_menu(first)

    assert set(menu["choices"]) == set(choices.CONSUMERS)
    assert menu["choices"]["morning"]["selected"] == "tier:opus"
    assert menu["choices"]["header"]["selected"] == menu["selected"]
    for bad in ("cloud:reason", "tier:ctx-flash"):
        with pytest.raises(ValueError):
            await first.select_morning_model(_Client(COCKPIT), {"model": bad})
    with pytest.raises(PermissionError):
        await first.select_morning_model(_Client(SURFACE), {"model": "local"})
    await first.select_morning_model(_Client(COCKPIT), {"model": "local"})
    assert choices.read_pick("morning") == ""
    # No Morning pick shows as the local tier, which is the request the brief always sent.
    menu = await models_area.model_menu(first)
    assert menu["choices"]["morning"]["selected"] == "tier:ctx-local"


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


def test_a_corrupt_settings_file_is_never_overwritten_by_a_pick(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    path = choices.state_file("morning")
    path.parent.mkdir(parents=True)
    path.write_text("{half", encoding="utf-8")

    with pytest.raises(choices.ChoiceError):
        choices.write_pick("morning", "cloud:reason", key="mode")
    assert path.read_text(encoding="utf-8") == "{half"


# -- llm.complete: a request the owner's cut is asked again ------------------------

def _cut_posts(monkeypatch, answers):
    sent = []

    def post(url, **kw):
        sent.append(kw)
        status, code, wait = answers[min(len(sent), len(answers)) - 1]
        body = ({"error": {"message": "m", "type": "invalid_request_error", "code": code}}
                if status == 503 else {"choices": [{"message": {"content": "late answer"}}]})
        return httpx.Response(status, json=body, headers={"Retry-After": wait},
                              request=httpx.Request("POST", url))

    monkeypatch.setattr(llm.httpx, "post", post)
    return sent


def test_a_cut_completion_waits_retry_after_and_posts_again(monkeypatch):
    monkeypatch.delenv(llm.JOB_ENV, raising=False)
    sent = _cut_posts(monkeypatch, [(503, "owner_first", "7"), (200, "", "0")])
    slept = []
    assert complete(sleep=slept.append) == "late answer"
    assert slept == [7.0] and len(sent) == 2


def test_a_completion_cut_every_time_raises_after_the_last_try(monkeypatch):
    monkeypatch.delenv(llm.JOB_ENV, raising=False)
    sent = _cut_posts(monkeypatch, [(503, "owner_first", "7")])
    slept = []
    with pytest.raises(httpx.HTTPStatusError):
        complete(sleep=slept.append)
    assert len(sent) == llm.CUT_TRIES and len(slept) == llm.CUT_TRIES - 1


def test_a_503_that_is_not_a_cut_is_not_posted_again(monkeypatch):
    monkeypatch.delenv(llm.JOB_ENV, raising=False)
    sent = _cut_posts(monkeypatch, [(503, "box_busy", "7"), (200, "", "0")])
    with pytest.raises(httpx.HTTPStatusError):
        complete(sleep=lambda s: pytest.fail("slept"))
    assert len(sent) == 1


@pytest.mark.parametrize("fault", [
    httpx.ReadTimeout("timed out"), httpx.ConnectError("refused"),
    httpx.RemoteProtocolError("closed"), 500, 502, 504])
def test_a_completion_that_met_a_restart_or_a_timeout_is_posted_again_after_a_wait(
        monkeypatch, fault):
    """context restarted under a morning brief (500, ConnectError) or the box's queue outlasted
    the read timeout: the next call served it (2026-12-12)."""
    monkeypatch.delenv(llm.JOB_ENV, raising=False)
    sent = []

    def post(url, **kw):
        sent.append(kw)
        if len(sent) == 1:
            if isinstance(fault, int):
                return httpx.Response(fault, json={}, request=httpx.Request("POST", url))
            raise fault
        return httpx.Response(200, json={"choices": [{"message": {"content": "late answer"}}]},
                              request=httpx.Request("POST", url))

    monkeypatch.setattr(llm.httpx, "post", post)
    slept = []
    assert complete(sleep=slept.append) == "late answer"
    assert slept == [llm.TRANSIENT_WAITS_S[0]] and len(sent) == 2


def test_a_completion_that_fails_every_time_raises_after_the_last_try(monkeypatch):
    monkeypatch.delenv(llm.JOB_ENV, raising=False)

    def post(url, **kw):
        raise httpx.ReadTimeout("timed out")

    monkeypatch.setattr(llm.httpx, "post", post)
    slept = []
    with pytest.raises(httpx.ReadTimeout):
        complete(sleep=slept.append)
    assert slept == list(llm.TRANSIENT_WAITS_S)


def test_a_resting_box_tells_its_rows_when_the_rest_ends_and_how_many_wait():
    """context's queue route says each USB box's rest left and the requests waiting it out
    (`pace`); the model menu shows them on that box's group. Rows of other groups are untouched,
    and a box that is not resting and has nobody waiting adds nothing."""
    rows = [
        {"id": "box/tiiny/Qwen3-8B", "label": "Qwen3-8B", "kind": "box", "group": "tiiny"},
        {"id": "box/tiiny-2/Arete", "label": "Arete", "kind": "box", "group": "tiiny-2"},
        {"id": "shared/hai/box/tiiny/Ornith", "label": "Ornith", "kind": "box", "group": "hai"},
        {"id": "shared/friend/model-b", "label": "model-b", "kind": "shared", "group": "shared"},
    ]
    queue = {"boxes": {
        "tiiny": {"owner_requests": 0, "pace": {"busy": False, "waiting": 2, "rest_s": 40.0}},
        "tiiny-2": {"owner_requests": 0, "pace": {"busy": False, "waiting": 0, "rest_s": 0.0}},
    }}
    out = choices.box_rest(rows, queue, now=1000.0)
    assert out[0] == {**rows[0], "rest_until": 1040.0, "waiting": 2}
    assert out[1:] == rows[1:]
    assert choices.box_rest(rows, {}, now=1000.0) == rows
    assert choices.box_rest(rows, {"boxes": {"tiiny": {"pace": {"rest_s": "x"}}}}, now=1.0) == rows
    held = {"boxes": {"tiiny": {"held_until": 1600.0, "gap_waiting": 1,
                                "pace": {"busy": True, "waiting": 0, "rest_s": 0.0}}}}
    assert choices.box_rest(rows, held, now=1000.0)[0] == {**rows[0], "held_until": 1600.0,
                                                          "gap_waiting": 1}
    over = {"boxes": {"tiiny": {"held_until": 900.0, "gap_waiting": 0}}}  # a hold that lapsed
    assert choices.box_rest(rows, over, now=1000.0) == rows


def test_a_picked_model_whose_server_idled_out_says_selected_not_loaded():
    """The owner, 2026-12-09: Nemotron read "loaded" while llama-server was stopped for idle
    and nothing sat on the GPU. Picked is not loaded; only a running server is."""
    picked = {"id": "local:/m/N.gguf", "name": "N.gguf", "active": True}

    def row(**state):
        return next(o for o in choices.model_options("header", local=[{**picked, **state}],
                                                     cloud=CLOUD, tiers=TIERS)
                    if o["id"] == picked["id"])

    asleep, up = row(resident=False), row(resident=True)
    assert (asleep["state"], asleep["meta"]) == ("idle", "selected · loads on use")
    assert (up["state"], up["meta"]) == ("running", "loaded")


# The shapes context emits: boxes.py `_listing` (box rows, or one `gone` row), own.py `_listing`
# (`shared/<node>/...` with `own`), and a friend's door with `pronis_load`.
def _box(model, loaded, box="tiiny"):
    return {"id": f"box/{box}/{model}", "owned_by": box,
            "pronis_box": {"box": box, "available": True, "loaded": loaded, "chat": True}}


def _gone(reason, box="tiiny"):
    return {"id": f"box/{box}", "owned_by": box,
            "pronis_box": {"box": box, "available": False, "reason": reason}}


def test_the_box_says_which_model_is_loaded_even_when_the_pick_is_another():
    now = choices.box_now([_box("Qwen/Qwen3-8B", False), _box("Qwen/Qwen3-14B", True)])
    assert now == {"tiiny": {"state": "ok", "text": "loaded now: Qwen3-14B",
                             "loaded": ["box/tiiny/Qwen/Qwen3-14B"], "names": ["Qwen3-14B"]}}


def test_a_box_with_nothing_loaded_says_so():
    now = choices.box_now([_box("Qwen/Qwen3-8B", False), _box("Qwen/Qwen3-14B", False)])
    assert now == {"tiiny": {"state": "none", "text": "nothing loaded now", "loaded": []}}


# Every reason context writes for a box or friend that offers nothing (boxes.py `gone`, remotes.py
# `_ask`), copied as written, with what the picker should call it.
REASONS = [
    ("not answering; is it plugged in?", "down"),
    ("offline (that box is off, or Tailscale is off on this one)", "down"),
    ("did not answer in time", "down"),
    ("blocked by privacy mode", "off"),
    ("shares no model right now", "off"),
    ("no key yet; paste it in Setup", "fault"),
    ("its key was refused; paste it again in Setup", "fault"),
    ("has no chat model installed", "fault"),
    ("lists no model", "fault"),
    ("answered with something that is not a model list", "fault"),
    ("is starting up or locked; give it a few minutes, then run `tiiny login` in a terminal", "fault"),
]


@pytest.mark.parametrize(("reason", "state"), REASONS)
def test_a_box_that_offers_nothing_says_context_s_reason_as_written(reason, state):
    box = choices.box_now([_gone(reason)])
    friend = choices.box_now([{"id": "shared/ada", "owned_by": "ada",
                               "pronis_shared": {"remote": "ada", "available": False, "reason": reason}}])
    assert box == {"tiiny": {"state": state, "text": reason, "loaded": []}}
    assert friend == {"ada": {"state": state, "text": reason, "loaded": []}}


def test_an_own_computer_names_its_box_model_and_its_own_answer():
    listed = [
        {"id": "shared/hai/local", "pronis_shared": {"remote": "hai", "own": True,
                                                       "available": True, "loaded": True, "label": "Nemo-4B"}},
        {"id": "shared/hai/box/tiiny/Qwen/Qwen3-8B",
         "pronis_shared": {"remote": "hai", "own": True, "available": True, "loaded": True}},
        {"id": "shared/hai/box/tiiny/Qwen/Qwen3-14B",
         "pronis_shared": {"remote": "hai", "own": True, "available": True, "loaded": False}},
    ]
    assert choices.box_now(listed)["hai"] == {
        "state": "ok", "text": "loaded now: Nemo-4B, Qwen3-8B",
        "loaded": ["shared/hai/local", "shared/hai/box/tiiny/Qwen/Qwen3-8B"],
        "names": ["Nemo-4B", "Qwen3-8B"]}


def test_a_friends_box_is_read_from_its_load_word_and_is_silent_without_one():
    friend = lambda model, **load: {"id": f"shared/ada/{model}", "owned_by": "ada",  # noqa: E731
                                    "pronis_shared": {"remote": "ada", "available": True}, **load}
    now = choices.box_now([friend("Tiny-1B", pronis_load={"loaded": True, "waiting": 0}),
                           friend("Small-2B", pronis_load={"loaded": False, "waiting": 0})])
    assert now == {"ada": {"state": "ok", "text": "loaded now: Tiny-1B",
                           "loaded": ["shared/ada/Tiny-1B"], "names": ["Tiny-1B"]}}
    assert choices.box_now([friend("Tiny-1B")]) == {}  # an older door: no word, no guess


def test_an_unreachable_box_does_not_hide_a_reachable_one():
    now = choices.box_now([_gone("not answering; is it plugged in?", "old"), _box("Q", True)])
    assert now["old"]["state"] == "down" and now["tiiny"]["state"] == "ok"


def test_an_own_computer_without_a_label_is_still_named_beside_its_id():
    listed = [{"id": "shared/hai/local", "pronis_shared": {"remote": "hai", "own": True,
                                                            "available": True, "loaded": True}}]
    now = choices.box_now(listed)["hai"]
    assert now["names"] == ["this computer"] and len(now["names"]) == len(now["loaded"])
