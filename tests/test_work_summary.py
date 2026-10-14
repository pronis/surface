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
    assert job.main() == 0
    assert capsys.readouterr().out == "work-summary: 2 repositories summarised\n"
    monkeypatch.setattr(brief, "work", lambda token: {"repos": {}, "error": "down"})
    assert job.main() == 1
    assert capsys.readouterr().out == "work-summary: down\n"
