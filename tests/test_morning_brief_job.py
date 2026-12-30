"""The morning-brief job script: a run whose model context refused as not cleared for `human` work
exits 75, which the composition's runner reads as "wait for the inference box", not a failure."""

import importlib.util
import sys
from pathlib import Path

import httpx
import pytest

from surface import brief, day, llm, morning, sources

ADDON = Path(__file__).resolve().parents[1] / "addons" / "morning"
# What context answers (`_error` in context/app.py), as test_work_summary copies it.
NOT_CLEARED_BODY = {"error": {
    "message": "hai-local is not cleared for human work; no local model here is cleared for it: "
               "a cloud tier or a bigger box can take it",
    "type": "invalid_request_error", "code": "model_not_cleared"}}


def _imap(uid):
    """One unread mail as the engine's `/v1/mail/recent` gives it (test_mail_rank's shape)."""
    return {"id": f"imap:<{uid}@y>", "read": False, "body": f"text {uid}", "uid": str(uid),
            "uidvalidity": "9",
            "headers": {"from": f"Sender {uid} <s{uid}@x.org>", "subject": f"Subject {uid}",
                        "date": "Wed, 11 Nov 2026 07:00:00 +0100", "message-id": f"<{uid}@y>"}}


@pytest.fixture
def job(monkeypatch, tmp_path):
    """The script on an empty home with one source for the dawn text, the engine holding no mail
    unless a test puts some there, and context refusing every call as not cleared for `human`
    (its real 422 body). Returns the script module; `job.posts` counts the calls context got."""
    for name in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    (tmp_path / "surface").write_text("surface-secret\n")
    monkeypatch.setenv("PRONIS_TOKEN_DIR", str(tmp_path))
    monkeypatch.setenv("PRONIS_JOURNAL_DIR", str(tmp_path / "Daily Journal"))
    monkeypatch.setenv("PRONIS_CODE_ROOT", str(tmp_path / "code"))
    monkeypatch.setenv("PRONIS_VAULT", str(tmp_path / "vault"))
    monkeypatch.delenv(brief.FILES_ENV, raising=False)
    monkeypatch.delenv("PRONIS_TASKS_FILE", raising=False)
    monkeypatch.delenv("PRONIS_JOB_MODEL", raising=False)
    # One source, so the dawn text has something to go on and asks the model (none asks nothing).
    (tmp_path / "WHY.md").write_text("Ship the gate.")
    monkeypatch.setenv(brief.WHY_ENV, str(tmp_path / "WHY.md"))
    monkeypatch.setattr(brief.morning, "find_profile", lambda root: None)
    monkeypatch.setattr(day, "activity", lambda start, end=None: None)
    monkeypatch.setattr(day.runs, "read", lambda: [])
    monkeypatch.setattr(morning, "THUNDERBIRD", tmp_path / "thunderbird")
    monkeypatch.setattr(sources, "_marked", set())
    monkeypatch.setattr(sources, "_mail", None)
    mail = {"accounts": []}
    monkeypatch.setattr(sources, "engine_mail", lambda config, unread=None: mail)
    monkeypatch.setattr(llm.desk_idle, "unattended", lambda: False)
    monkeypatch.setenv(llm.KIND_ENV, "human")
    monkeypatch.delenv(llm.JOB_ENV, raising=False)
    monkeypatch.setattr(llm, "_refusal", None)
    posts = []

    def refuse(url, **kw):
        posts.append(url)
        return httpx.Response(422, json=NOT_CLEARED_BODY, request=httpx.Request("POST", url))
    monkeypatch.setattr(llm.httpx, "post", refuse)
    monkeypatch.syspath_prepend(str(ADDON))
    spec = importlib.util.spec_from_file_location("morning_brief_script", ADDON / "morning_brief.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.posts, module.mail = posts, mail
    yield module
    sys.modules.pop("morning_brief_script", None)


def test_the_manifest_names_human_work():
    import tomllib

    assert tomllib.loads((ADDON / "jobs.toml").read_text())["jobs"]["morning-brief"]["kind"] == "human"


def test_a_mail_rating_refused_as_not_cleared_exits_waiting_after_one_call(job, capsys):
    from morning import mail_rank

    assert mail_rank.BATCH < 13  # two batches below, so a second call would be a retry or batch 2
    job.mail["accounts"] = [{"name": "me@x.org", "messages": [_imap(uid) for uid in range(1, 14)]}]
    assert job.main() == 75
    assert "the mail rating: no batch could be graded" in capsys.readouterr().out
    # A refusal does not clear in 30 s: neither the batch's retry nor the next batch asks again.
    assert len(job.posts) == 1


def test_a_dawn_text_refused_as_not_cleared_exits_waiting_through_the_real_brief(job, capsys):
    assert job.main() == 75
    assert "the dawn text: the local model did not answer" in capsys.readouterr().out
    assert len(job.posts) == 1  # no mail to rate, so the one call was the dawn text's


def test_a_refusal_after_a_graded_batch_counts_every_batch_left_ungraded(job, monkeypatch, capsys):
    from morning import mail_rank

    refuse = llm.httpx.post

    def first_answers(url, **kw):
        if job.posts:
            return refuse(url, **kw)
        job.posts.append(url)
        answer = "\n".join(f"{n}: 2" for n in range(1, mail_rank.BATCH + 1))
        return httpx.Response(200, json={"choices": [{"message": {"content": answer}}]},
                              request=httpx.Request("POST", url))
    monkeypatch.setattr(llm.httpx, "post", first_answers)
    count = 2 * mail_rank.BATCH + 1  # three batches: one graded, one refused, one never asked
    job.mail["accounts"] = [{"name": "me@x.org", "messages": [_imap(uid) for uid in range(1, count + 1)]}]
    out = mail_rank.grade("tok")
    assert len(job.posts) == 2  # batch one, then batch two's refusal; batch three is never asked
    assert out["graded"] == mail_rank.BATCH and out["failed"] == 2


def test_a_failure_with_no_refusal_behind_it_is_still_a_failure(job, monkeypatch, capsys):
    monkeypatch.setattr(brief, "read", lambda token, part: {"error": "wrong token"})
    assert job.main() == 1
    assert not job.posts
