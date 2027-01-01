"""The shared setup (conftest.py) keeps every test off the owner's files without loading surface itself."""
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent

PROBE = '''
import importlib
import os
import sys

import pytest


def test_nothing_of_surface_is_loaded():
    assert not [name for name in sys.modules if name.split(".")[0] == "surface"]


@pytest.mark.parametrize("when", ["as it loads", "already loaded"])
def test_each_module_is_redirected(when, tmp_path, monkeypatch):
    def get(name):
        return importlib.import_module(f"surface.{name}")

    assert ("surface.jobs" in sys.modules) == (when == "already loaded")
    for name, attribute in (("talks", "talks_dir"), ("privacy", "PRIVACY_FILE"), ("runs", "TALK_TURNS"), ("jobs", "JOB_RUNS"),
                            ("agent_spend", "OMP_HOME"), ("terminals.records", "STATE_DIR"), ("morning", "THUNDERBIRD"), ("dnd", "DND_FILE")):
        value = getattr(get(name), attribute)
        assert (value() if callable(value) else value).is_relative_to(tmp_path), name
    assert tmp_path in get("agent_spend").SHARED._root.parents
    assert get("llm").CONTEXT_URL == get("sources").CONTEXT_URL == "http://127.0.0.1:9"
    assert get("morning").PROFILE_ENV not in os.environ
    assert get("terminals.tmux").DESKTOP_VARS == ()
    assert get("boxes")._peers() == [] and get("jobs")._crontab() == ""
    assert get("handlers.inbox").INBOX_SETTLE_S == 0
    assert get("desk_idle").Desk.start(None) is None
    with pytest.raises(get("jobs").JobsError):
        get("jobs")._systemctl("list-timers")
    with pytest.raises(RuntimeError, match="no local model"):
        get("inbox").chat()
    for refused, error in ((get("setup").web_setup("key"), get("setup").SetupError), (get("sources").guest_queue(), Exception)):
        with pytest.raises(error, match="no setup run|refused"):
            refused.send(None)
'''


def test_the_setup_loads_no_module_and_redirects_each_as_it_loads(tmp_path):
    (tmp_path / "test_probe.py").write_text(PROBE)
    run = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "tests.conftest", "--rootdir", tmp_path,
                          tmp_path / "test_probe.py"], cwd=HERE.parent, capture_output=True, text=True, timeout=120,
                         env={k: v for k, v in os.environ.items() if not k.startswith("PYTEST")} | {"PRONIS_THUNDERBIRD_PROFILE": "/nowhere"})
    assert "3 passed" in run.stdout, run.stdout + run.stderr


def test_every_value_the_setup_redirects_is_in_the_probe():
    setup = (HERE / "conftest.py").read_text()
    modules = re.findall(r'^    on_load\("surface\.([\w.]+)"', setup, re.M)
    assert len(modules) == setup.count("    on_load(") > 10, "a module named another way is not seen here"
    autouse = setup.partition("# The terminal tests' isolation")[0]
    values = re.findall(r'monkeypatch\.setattr\((?!socket)[\w.]+, "(\w+)"', autouse)
    assert len(values) > len(modules)
    assert not {name for name in modules if f'"{name}"' not in PROBE} | {name for name in values if name not in PROBE}
