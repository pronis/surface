import importlib.util
from pathlib import Path

from hai_surface import brief

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "work_summary.py"


def _load():
    spec = importlib.util.spec_from_file_location("work_summary_script", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_job_reports_repositories_and_fails_on_an_error(monkeypatch, capsys, tmp_path):
    (tmp_path / "surface").write_text("surface-secret\n")
    monkeypatch.setenv("HAI_TOKEN_DIR", str(tmp_path))
    job = _load()
    (tmp_path / "job").mkdir()  # not beside the tokens: HAI_TOKEN_DIR reads every file
    report = tmp_path / "job" / "report.txt"
    monkeypatch.setenv("HAI_JOB_REPORT", str(report))
    monkeypatch.setattr(brief, "work", lambda token:
                        {"repos": {"a": "x", "b": "y"}, "written": ["a"]}
                        if token == "surface-secret" else {"repos": {}, "error": "wrong token"})
    asked = []
    monkeypatch.setattr(brief, "read", lambda token, part: asked.append((token, part)) or
                        {"text": "Calm.", "cached": len(asked) > 1})
    assert job.main() == 0
    assert capsys.readouterr().out == ("work-summary: 2 repositories summarised, "
                                       "the reflection written\n")
    assert asked == [("surface-secret", "dusk")]
    # The quiet Activity row hai-os's runner sends: what this run actually wrote.
    assert report.read_text() == "Work summary written for a\nThe evening reflection is written\n"
    report.write_text("")
    monkeypatch.setattr(brief, "work", lambda token: {"repos": {"a": "x"}, "written": []})
    assert job.main() == 0
    assert capsys.readouterr().out.endswith("the reflection kept\n")
    assert report.read_text() == ""
    monkeypatch.setattr(brief, "read", lambda token, part: {"error": "no answer"})
    assert job.main() == 1
    assert capsys.readouterr().out == "work-summary: the reflection: no answer\n"
    monkeypatch.setattr(brief, "work", lambda token: {"repos": {}, "error": "down"})
    assert job.main() == 1
    assert capsys.readouterr().out == "work-summary: down\n"
