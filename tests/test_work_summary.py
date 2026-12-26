import importlib.util
from pathlib import Path

import httpx
import pytest

from surface import brief, day, facts, llm, proposals

# What context answers (`_error` in context/app.py), as test_choices copies it.
NOT_CLEARED_BODY = {"error": {
    "message": "hai-local is not cleared for human work; no local model here is cleared for it: "
               "a cloud tier or a bigger box can take it",
    "type": "invalid_request_error", "code": "model_not_cleared"}}

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "work_summary.py"


def _load():
    spec = importlib.util.spec_from_file_location("work_summary_script", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_job_reports_repositories_and_fails_on_an_error(monkeypatch, capsys, tmp_path):
    (tmp_path / "surface").write_text("surface-secret\n")
    monkeypatch.setenv("PRONIS_TOKEN_DIR", str(tmp_path))
    job = _load()
    (tmp_path / "job").mkdir()  # not beside the tokens: PRONIS_TOKEN_DIR reads every file
    report = tmp_path / "job" / "report.txt"
    monkeypatch.setenv("PRONIS_JOB_REPORT", str(report))
    graded = []
    monkeypatch.setattr(facts, "grade", lambda ask: graded.append(ask("s", "fact")) or 3)
    monkeypatch.setattr(proposals, "review", lambda ask: 1)
    monkeypatch.setattr(brief, "chat", lambda token, system, user: f"{token}:{user}")
    monkeypatch.setattr(brief, "work", lambda token:
                        {"repos": {"a": "x", "b": "y"}, "written": ["a"]}
                        if token == "surface-secret" else {"repos": {}, "error": "wrong token"})
    asked = []
    monkeypatch.setattr(brief, "read", lambda token, part: asked.append((token, part)) or
                        {"text": "Calm.", "cached": len(asked) > 1})
    assert job.main() == 0
    assert capsys.readouterr().out == ("work-summary: 2 repositories summarised, "
                                       "the reflection written, 3 facts graded, "
                                       "1 changes reviewed\n")
    assert graded == ["surface-secret:fact"]  # the grading asks the model as `surface`
    assert asked == [("surface-secret", "dusk")]
    # The quiet Activity row the composition's runner sends: what this run actually wrote.
    assert report.read_text() == "Work summary written for a\nThe evening reflection is written\n"
    report.write_text("")
    graded = []
    monkeypatch.setattr(facts, "grade", lambda ask: graded.append(ask("s", "fact")) or 3)
    monkeypatch.setattr(proposals, "review", lambda ask: 1)
    monkeypatch.setattr(brief, "chat", lambda token, system, user: f"{token}:{user}")
    monkeypatch.setattr(brief, "work", lambda token: {"repos": {"a": "x"}, "written": []})
    assert job.main() == 0
    assert capsys.readouterr().out.endswith(
        "the reflection kept, 3 facts graded, 1 changes reviewed\n")
    assert report.read_text() == ""
    def down(ask):
        raise TimeoutError("timed out")
    monkeypatch.setattr(proposals, "review", down)
    assert job.main() == 1
    assert capsys.readouterr().out == "work-summary: the memory review: TimeoutError: timed out\n"
    monkeypatch.setattr(brief, "read", lambda token, part: {"error": "no answer"})
    assert job.main() == 1
    assert capsys.readouterr().out == "work-summary: the reflection: no answer\n"
    graded = []
    monkeypatch.setattr(facts, "grade", lambda ask: graded.append(ask("s", "fact")) or 3)
    monkeypatch.setattr(proposals, "review", lambda ask: 1)
    monkeypatch.setattr(brief, "chat", lambda token, system, user: f"{token}:{user}")
    monkeypatch.setattr(brief, "work", lambda token: {"repos": {}, "error": "down"})
    assert job.main() == 1
    assert capsys.readouterr().out == "work-summary: down\n"


@pytest.fixture
def refused(monkeypatch, tmp_path):
    """A briefing job's world with context refusing every call as not cleared for `human`
    (its real 422 body); the repositories are the only thing faked."""
    (tmp_path / "surface").write_text("surface-secret\n")
    monkeypatch.setenv("PRONIS_TOKEN_DIR", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("PRONIS_CODE_ROOT", str(tmp_path / "code"))
    monkeypatch.setenv("PRONIS_JOURNAL_DIR", str(tmp_path / "Daily Journal"))
    monkeypatch.setenv(llm.KIND_ENV, "human")
    monkeypatch.delenv(llm.JOB_ENV, raising=False)
    monkeypatch.setattr(llm, "_refusal", None)
    monkeypatch.setattr(llm.httpx, "post", lambda url, **kw: httpx.Response(
        422, json=NOT_CLEARED_BODY, request=httpx.Request("POST", url)))
    monkeypatch.setattr(day, "commits", lambda root, since, until=None: [
        {"repo": "r", "subjects": ["feat: a", "fix: b"], "notes": ["", ""],
         "changed": {"files": 1, "added": 1, "removed": 0}}])
    return _load()


def test_a_briefing_whose_model_was_not_cleared_exits_waiting_through_the_real_brief(refused, capsys):
    """`brief.work` swallows the call's error into an `error` line, so the exit status has to come
    from the call itself, as the runner reads it."""
    assert refused.main() == 75
    assert "the local model did not answer (HTTPStatusError)" in capsys.readouterr().out


def test_a_refusal_in_the_memory_review_waits_too(refused, monkeypatch, capsys):
    monkeypatch.setattr(brief, "work", lambda token: {"repos": {}})
    monkeypatch.setattr(brief, "read", lambda token, part: {"cached": True})
    monkeypatch.setattr(facts, "grade", lambda ask: ask("s", "fact"))
    assert refused.main() == 75
    assert "the memory review: HTTPStatusError" in capsys.readouterr().out


def test_a_failure_with_no_refusal_behind_it_is_still_a_failure(refused, monkeypatch, capsys):
    monkeypatch.setattr(brief, "work", lambda token: {"repos": {}, "error": "wrong token"})
    assert refused.main() == 1
