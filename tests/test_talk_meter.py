"""What a Talk answer took (tokens, time, model) is kept on the answer, so the thread and the
talk's file both show it; an answer nobody counted shows nothing."""

from __future__ import annotations

import pytest

from surface import talks
from surface.config import Config
from surface.gateway import Gateway

CONFIG = Config(tokens={"cockpit": "cockpit-token", "surface": "surface-token"})
COUNTED = {"prompt_tokens": 9886, "completion_tokens": 29, "total_tokens": 9915}


async def answered(**finish) -> dict:
    """The saved answer of one turn whose last chunk carries *finish*."""
    async def chat(request, **_):
        yield {"id": "c", "choices": [{"delta": {"content": "ok"}}]}
        yield {"id": "c", "model": "own-local", "choices": [{"delta": {}, "finish_reason": "stop"}],
               **finish}

    gateway = Gateway(CONFIG, chat=chat)
    await gateway.run_chat({"messages": [{"role": "user", "content": "hi"}]})
    reply = talks.load(gateway._talk_id)["messages"][-1]
    assert (reply["role"], reply["content"]) == ("assistant", "ok")
    return reply


async def test_the_answer_keeps_what_the_model_read_and_wrote():
    meter = (await answered(usage=COUNTED, telemetry={"model_name": "Qwen3.6-35B"}))["meter"]
    assert meter.pop("seconds") >= 0
    assert meter == {"read": 9886, "wrote": 29, "model": "Qwen3.6-35B"}


async def test_without_a_named_backend_the_requested_model_is_said():
    assert (await answered(usage=COUNTED))["meter"]["model"] == "own-local"


@pytest.mark.parametrize("usage", [
    None, {"prompt_tokens": 0, "completion_tokens": 0}, {**COUNTED, "estimated": True}])
async def test_an_answer_nobody_counted_carries_no_meter(usage):
    assert "meter" not in await answered(usage=usage)
