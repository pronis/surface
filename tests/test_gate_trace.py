"""The gate's file table (`gate-inputs`) and the strace reader that holds it to the truth.

A browser leg is skipped when the files gate-inputs gives it are unchanged since it
passed; `scripts/gate_trace.py` fails a leg that read a tracked file the table leaves out.
The lines below are copied from a real `strace -f -y` run of the window leg (2026-11-18).
"""

from __future__ import annotations

import importlib.util
import pathlib
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("gate_trace", ROOT / "scripts" / "gate_trace.py")
gate_trace = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate_trace)

R = "/repo"
TRACKED = {"window/selftest.py", "src/pronis_surface/terminal.py", "src/pronis_surface/__init__.py",
           "terminal.tmux.conf", "avatar/body.js"}


def parse(text: str):
    return gate_trace.parse(text.strip().splitlines(), pathlib.Path(R), TRACKED)


def test_a_call_split_by_another_process_still_counts():
    # The commonest shape under -f: the stat is cut by another pid's call, then resumed.
    read, _ = parse(f"""
3935427 stat("{R}/src/pronis_surface/__init__.py" <unfinished ...>
3935428 openat(AT_FDCWD</tmp>, "/etc/hosts", O_RDONLY) = 3</etc/hosts>
3935427 <... stat resumed>{{st_mode=S_IFREG|0664, st_size=80, ...}}) = 0
""")
    assert read == {"src/pronis_surface/__init__.py"}


def test_relative_paths_resolve_against_the_calls_directory():
    read, _ = parse(f"""
11 openat(AT_FDCWD<{R}/window>, "../terminal.tmux.conf", O_RDONLY|O_CLOEXEC) = 3<{R}/terminal.tmux.conf>
12 newfstatat(AT_FDCWD<{R}/cockpit>, "../avatar/body.js", {{st_mode=S_IFREG|0644, ...}}, 0) = 0
""")
    assert read == {"terminal.tmux.conf", "avatar/body.js"}


def test_failed_calls_untracked_files_and_bare_relative_paths_do_not_count():
    read, listed = parse(f"""
13 stat("{R}/src/pronis_surface/__init__.abi3.so", 0x7ffd) = -1 ENOENT (No such file or directory)
14 openat(AT_FDCWD<{R}>, "{R}/src/pronis_surface/__pycache__/terminal.cpython-312.pyc", O_RDONLY) = 3
15 execve("./window/selftest.py", ["./window/selftest.py"], 0x7ffd /* 40 vars */) = 0
16 <... stat resumed>{{st_mode=S_IFREG, ...}}) = 0
""")
    assert read == set() and listed == set()


def test_a_directory_listing_is_reported_apart_from_reads():
    read, listed = parse(f"""
17 openat(AT_FDCWD<{R}>, "{R}/src/pronis_surface", O_RDONLY|O_NONBLOCK|O_CLOEXEC|O_DIRECTORY) = 3<{R}/src/pronis_surface>
18 openat(AT_FDCWD<{R}>, "{R}/src/pronis_surface/terminal.py", O_RDONLY|O_CLOEXEC) = 3<{R}/src/pronis_surface/terminal.py>
""")
    assert read == {"src/pronis_surface/terminal.py"} and listed == {"src/pronis_surface"}


def test_every_leg_in_the_table_is_a_gate_leg_and_every_pathspec_matches_a_file():
    # A renamed or deleted file leaves its row matching nothing: the leg would read the new
    # name unkeyed until the trace caught it, and the dead row says nothing.
    rows = gate_trace.table()
    legs = [leg for leg in rows if leg not in ("*", "untraced")]
    assert {"avatar", "avatar/rive", "cockpit", "window"} <= set(legs)
    for leg in legs:
        assert (ROOT / leg / "check.sh").is_file(), f"gate-inputs names {leg}, which has no check.sh"
    assert set(rows.get("untraced", [])) <= set(legs), "an untraced leg has no rows of its own"
    for leg, specs in rows.items():
        if leg == "untraced":
            continue
        for spec in specs:
            if spec.startswith(":(exclude)"):
                continue
            assert gate_trace.files([spec]), f"gate-inputs gives {leg} {spec}, which matches no tracked file"


def test_excludes_take_the_cockpit_checks_out_of_the_window_leg():
    rows = gate_trace.table()
    window = gate_trace.files(gate_trace.pathspecs("window", rows))
    assert "cockpit/app.js" in window and "window/selftest.py" in window
    assert "cockpit/selftest.py" not in window and "avatar/rive/body.riv" not in window
    assert not any(f.startswith("cockpit/fixtures/") for f in window)


def test_which_legs_a_commit_reruns():
    # What the table is for: most of src/ and every doc rerun no browser leg.
    rows = gate_trace.table()
    keyed = {leg: gate_trace.files(gate_trace.pathspecs(leg, rows))
             for leg in ("avatar", "avatar/rive", "cockpit", "window")}

    def rerun(path):
        assert path in gate_trace.files(), f"{path} is not a tracked file"
        return {leg for leg, have in keyed.items() if path in have}

    assert rerun("src/pronis_surface/weather.py") == set()
    assert rerun("docs/ARCHITECTURE.md") == set()
    assert rerun("src/pronis_surface/agui.py") == {"cockpit"}
    assert rerun("src/pronis_surface/terminal.py") == {"window"}
    assert rerun("tests/tui_fixture.py") == {"window"}
    assert rerun("cockpit/selftest.py") == {"cockpit"}
    assert rerun("cockpit/app.js") == {"cockpit", "window"}
    assert rerun("avatar/body.js") == {"avatar", "avatar/rive", "cockpit", "window"}
    assert rerun("gate-inputs") == set(keyed)


def test_the_gate_reads_the_same_pathspecs_as_the_script():
    # .conductor-check's gate_specs is shell, gate_trace.table is Python: both read the one file.
    rows = gate_trace.table()
    for leg in ("cockpit", "window", "avatar/rive"):
        out = subprocess.run(["sh", "-c", f'. /dev/stdin; gate_specs "{leg}"'], cwd=ROOT, text=True,
                             capture_output=True, check=True,
                             input=_function(ROOT / ".conductor-check", "gate_specs")).stdout
        assert out.split() == gate_trace.pathspecs(leg, rows)
    out = subprocess.run(["sh", "-c", '. /dev/stdin; gate_specs integration'], cwd=ROOT, text=True,
                         capture_output=True, check=True,
                         input=_function(ROOT / ".conductor-check", "gate_specs")).stdout
    assert out.strip() == ""


def _function(script: pathlib.Path, name: str) -> str:
    lines = script.read_text().splitlines()
    start = lines.index(f"{name}() {{")
    end = lines.index("}", start)
    return "\n".join(lines[start:end + 1])
