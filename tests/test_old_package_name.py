"""`hai_surface` and `hai_morning` stay importable as aliases of `surface` and `morning` (rename plan R2)."""

import subprocess
import sys
import textwrap
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PATH = [str(REPO / "src"), str(REPO / "addons/morning")]


def run(code, *args, module=None, env_path=True):
    cmd = [sys.executable, *(["-m", module] if module else ["-c", textwrap.dedent(code)]), *args]
    env = {"PYTHONPATH": ":".join(PATH)} if env_path else {}
    return subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=REPO, timeout=60)


def test_old_name_is_the_new_module_object():
    done = run("""
        import warnings
        warnings.simplefilter("error")
        import hai_surface.name as old
        import surface.name as new
        assert old is new and new.__spec__.name.startswith("surface"), new.__spec__
        import hai_surface, surface
        assert hai_surface is surface
        from hai_surface.terminals import records
        import surface.terminals.records as real
        assert records is real and real.__spec__.name == "surface.terminals.records"
        import hai_morning.mail_rank as old_m
        import morning.mail_rank as new_m
        assert old_m is new_m and new_m.__spec__.name == "morning.mail_rank"
        print("ok")
    """)
    assert done.returncode == 0 and done.stdout.strip() == "ok", done.stderr


def test_the_plain_names_are_this_repos_packages_not_a_folder_that_shares_the_name():
    # The composition root holds a folder named `surface` and is on sys.path for some code: a namespace package would pass every other check here.
    done = run("""
        import morning, surface
        from pathlib import Path
        for mod, home in ((surface, Path.cwd() / "src" / "surface"), (morning, Path.cwd() / "addons/morning" / "morning")):
            assert mod.__file__ is not None, mod
            assert Path(mod.__file__).resolve().parent == home.resolve(), (mod.__file__, home)
        print("ok")
    """)
    assert done.returncode == 0 and done.stdout.strip() == "ok", done.stderr


def test_a_patch_through_the_old_name_reaches_the_new_one():
    done = run("""
        from unittest import mock
        import surface.name as new
        with mock.patch("hai_surface.name.module_source", lambda: b"patched"):
            assert new.module_source() == b"patched"
        assert new.module_source() != b"patched"
        print("ok")
    """)
    assert done.returncode == 0 and done.stdout.strip() == "ok", done.stderr


def test_python_dash_m_runs_the_new_code_under_both_names():
    old = run(None, "--help", module="hai_surface.jobs")
    new = run(None, "--help", module="surface.jobs")
    assert new.returncode == 0 and "usage:" in new.stdout
    assert old.returncode == new.returncode and old.stdout.replace("hai_surface", "surface") == new.stdout, old.stderr


def test_importing_the_old_name_warns_about_nothing():
    for name in ("hai_surface", "hai_morning"):
        done = run(f"import {name}", env_path=True)
        assert done.returncode == 0 and done.stderr == ""
        done = subprocess.run([sys.executable, "-W", "error", "-c", f"import {name}"], capture_output=True,
                              text=True, env={"PYTHONPATH": ":".join(PATH)}, cwd=REPO, timeout=60)
        assert done.returncode == 0, done.stderr
