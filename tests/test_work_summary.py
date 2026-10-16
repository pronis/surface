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
    monkeypatch.setattr(brief, "work", lambda token: {"repos": {"a": "x", "b": "y"}}
                        if token == "surface-secret" else {"repos": {}, "error": "wrong token"})
    asked = []
    monkeypatch.setattr(brief, "read", lambda token, part: asked.append((token, part)) or
                        {"text": "Calm.", "cached": len(asked) > 1})
    assert job.main() == 0
    assert capsys.readouterr().out == ("work-summary: 2 repositories summarised, "
                                       "the reflection written\n")
    assert asked == [("surface-secret", "dusk")]
    assert job.main() == 0
    assert capsys.readouterr().out.endswith("the reflection kept\n")
    monkeypatch.setattr(brief, "read", lambda token, part: {"error": "no answer"})
    assert job.main() == 1
    assert capsys.readouterr().out == "work-summary: the reflection: no answer\n"
    monkeypatch.setattr(brief, "work", lambda token: {"repos": {}, "error": "down"})
    assert job.main() == 1
    assert capsys.readouterr().out == "work-summary: down\n"
