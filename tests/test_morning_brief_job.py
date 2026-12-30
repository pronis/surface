"""The morning-brief job script: a run whose model context refused as not cleared for `human` work
exits 75, which the composition's runner reads as "wait for the inference box", not a failure."""

import importlib.util
import sys
from pathlib import Path

import httpx
import pytest

from surface import brief, llm

ADDON = Path(__file__).resolve().parents[1] / "addons" / "morning"
# What context answers (`_error` in context/app.py), as test_work_summary copies it.
NOT_CLEARED_BODY = {"error": {
    "message": "hai-local is not cleared for human work; no local model here is cleared for it: "
               "a cloud tier or a bigger box can take it",
    "type": "invalid_request_error", "code": "model_not_cleared"}}


@pytest.fixture
def job(monkeypatch, tmp_path):
    """The script with context refusing every call as not cleared for `human` (its real 422 body)."""
    (tmp_path / "surface").write_text("surface-secret\n")
    monkeypatch.setenv("PRONIS_TOKEN_DIR", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("PRONIS_JOURNAL_DIR", str(tmp_path / "Daily Journal"))
    monkeypatch.setenv(llm.KIND_ENV, "human")
    monkeypatch.delenv(llm.JOB_ENV, raising=False)
    monkeypatch.setattr(llm, "_refusal", None)
    monkeypatch.setattr(llm.httpx, "post", lambda url, **kw: httpx.Response(
        422, json=NOT_CLEARED_BODY, request=httpx.Request("POST", url)))
    monkeypatch.syspath_prepend(str(ADDON))
    spec = importlib.util.spec_from_file_location("morning_brief_script", ADDON / "morning_brief.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    yield module
    sys.modules.pop("morning_brief_script", None)


def test_the_manifest_names_human_work():
    import tomllib

    assert tomllib.loads((ADDON / "jobs.toml").read_text())["jobs"]["morning-brief"]["kind"] == "human"


def test_a_mail_rating_refused_as_not_cleared_exits_waiting(job, monkeypatch, capsys):
    from morning import mail_rank

    def refused(token):
        try:
            brief.chat(token, "s", "u")  # a real model call, refused by context
        except Exception as exc:  # noqa: BLE001 - whatever the call raises, the rating reports it
            raise mail_rank.RankError(f"the model did not answer ({type(exc).__name__})") from exc
    monkeypatch.setattr(mail_rank, "grade", refused)
    assert job.main() == 75
    assert "the mail rating: the model did not answer" in capsys.readouterr().out


def test_a_dawn_text_refused_as_not_cleared_exits_waiting_through_the_real_brief(job, monkeypatch, capsys):
    from morning import mail_rank

    monkeypatch.setattr(mail_rank, "grade", lambda token: {"graded": 0, "unread": 0, "failed": 0,
                                                           "important": 0})
    assert job.main() == 75
    assert "the dawn text:" in capsys.readouterr().out


def test_a_failure_with_no_refusal_behind_it_is_still_a_failure(job, monkeypatch, capsys):
    from morning import mail_rank

    monkeypatch.setattr(mail_rank, "grade", lambda token: {"graded": 0, "unread": 0, "failed": 0,
                                                           "important": 0})
    monkeypatch.setattr(brief, "read", lambda token, part: {"error": "wrong token"})
    assert job.main() == 1
