import importlib.util
from pathlib import Path

import httpx
import pytest

from surface import brief, llm

# What context answers (`_error` in context/app.py), as test_choices copies it.
NOT_CLEARED_BODY = {"error": {
    "message": "hai-local is not cleared for human work; no local model here is cleared for it: "
               "a cloud tier or a bigger box can take it",
    "type": "invalid_request_error", "code": "model_not_cleared"}}
NAMED_BODY = {"error": {
    "message": "box/tiiny/gemma is not cleared for human work; name a model that is, or send it to a "
               "cloud tier or a bigger box",
    "type": "invalid_request_error", "code": "model_not_cleared"}}

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "chat_review.py"


@pytest.fixture
def refused(monkeypatch, tmp_path):
    """The chat-review job's world with context refusing every call as not cleared for `human`;
    `brief.read` swallows the call's error into an `error` line, so only the exit status read
    from the call itself tells the runner to wait."""
    (tmp_path / "surface").write_text("surface-secret\n")
    monkeypatch.setenv("PRONIS_TOKEN_DIR", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv(llm.KIND_ENV, "human")
    monkeypatch.delenv(llm.JOB_ENV, raising=False)
    monkeypatch.setattr(llm, "_refusal", None)
    monkeypatch.setattr(llm, "_box_gone", lambda token, model: False)
    monkeypatch.setattr(brief, "switched_on", lambda part: True)
    monkeypatch.setattr(brief, "_local_pick", lambda: True)
    monkeypatch.setattr(brief, "_rooms", lambda start, now: {"matrix chat 1": [
        {"at": start + 3600, "who": "Sam", "text": "are you free", "from_me": False},
        {"at": start + 3700, "who": "me", "text": "yes", "from_me": True}]})

    def refuse(body):
        monkeypatch.setattr(llm.httpx, "post", lambda url, **kw: httpx.Response(
            422, json=body, request=httpx.Request("POST", url)))
    spec = importlib.util.spec_from_file_location("chat_review_script", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.refuse = refuse
    return module


def test_a_chat_review_whose_model_was_not_cleared_exits_waiting(refused, capsys):
    refused.refuse(NOT_CLEARED_BODY)
    assert refused.main() == 75
    assert "the local model did not answer (HTTPStatusError)" in capsys.readouterr().out


def test_a_chat_review_naming_a_model_that_is_not_cleared_fails_for_good(refused, monkeypatch, capsys):
    monkeypatch.setenv(llm.JOB_ENV, "box/tiiny/gemma")
    refused.refuse(NAMED_BODY)
    assert refused.main() == 76
    assert "box/tiiny/gemma is not cleared for human work" in capsys.readouterr().out
