import importlib.util
from pathlib import Path

from surface import brief, facts, proposals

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


def test_a_run_whose_model_was_not_cleared_exits_waiting_not_failed(monkeypatch, capsys, tmp_path):
    """The model call is swallowed into an `error` line by every caller (brief, week), so the
    exit status must come from the call itself, as the runner reads it."""
    import httpx

    from surface import llm

    (tmp_path / "surface").write_text("surface-secret\n")
    monkeypatch.setenv("PRONIS_TOKEN_DIR", str(tmp_path))
    monkeypatch.setenv(llm.KIND_ENV, "human")
    monkeypatch.setattr(llm, "_refused", False)
    monkeypatch.delenv(llm.JOB_ENV, raising=False)
    body = {"error": {"message": "hai-local is not cleared for human work", "code": llm.NOT_CLEARED}}
    monkeypatch.setattr(llm.httpx, "post", lambda url, **kw: httpx.Response(
        422, json=body, request=httpx.Request("POST", url)))
    job = _load()

    def work(token):
        try:
            llm.complete(token, "s", "u", max_tokens=1, local_extra={}, timeout=1.0)
        except httpx.HTTPError as exc:
            return {"repos": {}, "error": f"the model did not answer ({type(exc).__name__})"}

    monkeypatch.setattr(brief, "work", work)
    assert job.main() == 75
    assert "did not answer" in capsys.readouterr().out
    # The same error from anything else is the failure it always was.
    monkeypatch.setattr(llm, "_refused", False)
    monkeypatch.setattr(brief, "work", lambda token: {"repos": {}, "error": "wrong token"})
    assert job.main() == 1
