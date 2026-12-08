"""The gate's file table (`gate-inputs`) and the strace reader that holds it to the truth.

A browser leg is skipped when the files gate-inputs gives it are unchanged since it
passed; `scripts/gate_trace.py` fails a leg that read a tracked file the table leaves out.
The lines below are copied from a real `strace -f -y` run of the window leg (2026-11-18).
"""

from __future__ import annotations

import importlib.util
import os
import pathlib
import subprocess
import time

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("gate_trace", ROOT / "scripts" / "gate_trace.py")
gate_trace = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate_trace)

R = "/box/pronis/surface"
TRACKED = {"window/selftest.py", "src/surface/terminal.py", "src/surface/__init__.py",
           "terminal.tmux.conf", "avatar/body.js"}


def parse(text: str):
    return gate_trace.parse(text.strip().splitlines(), pathlib.Path(R), TRACKED)


def test_a_call_split_by_another_process_still_counts():
    # The commonest shape under -f: the stat is cut by another pid's call, then resumed.
    read, *_ = parse(f"""
3935427 stat("{R}/src/surface/__init__.py" <unfinished ...>
3935428 openat(AT_FDCWD</tmp>, "/etc/hosts", O_RDONLY) = 3</etc/hosts>
3935427 <... stat resumed>{{st_mode=S_IFREG|0664, st_size=80, ...}}) = 0
""")
    assert read == {"src/surface/__init__.py"}


def test_relative_paths_resolve_against_the_calls_directory():
    read, *_ = parse(f"""
11 openat(AT_FDCWD<{R}/window>, "../terminal.tmux.conf", O_RDONLY|O_CLOEXEC) = 3<{R}/terminal.tmux.conf>
12 newfstatat(AT_FDCWD<{R}/cockpit>, "../avatar/body.js", {{st_mode=S_IFREG|0644, ...}}, 0) = 0
""")
    assert read == {"terminal.tmux.conf", "avatar/body.js"}


def test_failed_calls_untracked_files_and_bare_relative_paths_do_not_count():
    read, listed, _ = parse(f"""
13 stat("{R}/src/surface/__init__.abi3.so", 0x7ffd) = -1 ENOENT (No such file or directory)
14 openat(AT_FDCWD<{R}>, "{R}/src/surface/__pycache__/terminal.cpython-312.pyc", O_RDONLY) = 3
15 execve("./window/selftest.py", ["./window/selftest.py"], 0x7ffd /* 40 vars */) = 0
16 <... stat resumed>{{st_mode=S_IFREG, ...}}) = 0
""")
    assert read == set() and listed == set()


def test_a_directory_listing_is_reported_apart_from_reads():
    read, listed, _ = parse(f"""
17 openat(AT_FDCWD<{R}>, "{R}/src/surface", O_RDONLY|O_NONBLOCK|O_CLOEXEC|O_DIRECTORY) = 3<{R}/src/surface>
18 openat(AT_FDCWD<{R}>, "{R}/src/surface/terminal.py", O_RDONLY|O_CLOEXEC) = 3<{R}/src/surface/terminal.py>
""")
    assert read == {"src/surface/terminal.py"} and listed == {"src/surface"}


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
            if spec.startswith("../"):
                # Another checkout of the composition, absent on a CI runner for a private addon.
                assert ".." not in spec[3:].split("/"), f"{spec} reaches past the composition"
                continue
            assert gate_trace.files([spec]), f"gate-inputs gives {leg} {spec}, which matches no tracked file"


def test_excludes_take_the_cockpit_checks_out_of_the_window_leg():
    rows = gate_trace.table()
    window = gate_trace.files(gate_trace.inside(gate_trace.pathspecs("window", rows)))
    assert "cockpit/app.js" in window and "window/selftest.py" in window
    assert "cockpit/selftest.py" not in window and "avatar/rive/body.riv" not in window
    assert not any(f.startswith("cockpit/fixtures/") for f in window)


def test_which_legs_a_commit_reruns():
    # What the table is for: most of src/ and every doc rerun no browser leg.
    rows = gate_trace.table()
    keyed = {leg: gate_trace.files(gate_trace.inside(gate_trace.pathspecs(leg, rows)))
             for leg in ("avatar", "avatar/rive", "cockpit", "window")}

    def rerun(path):
        assert path in gate_trace.files(), f"{path} is not a tracked file"
        return {leg for leg, have in keyed.items() if path in have}

    assert rerun("src/surface/weather.py") == set()
    assert rerun("docs/ARCHITECTURE.md") == set()
    assert rerun("src/surface/agui.py") == {"cockpit"}
    assert rerun("src/surface/terminal.py") == {"window"}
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


# strace's own line when a traced process dies between its stop and strace releasing it: the
# kernel answers EIO, strace takes it as fatal and the whole leg ends (surface#11, CI, 2026-12-08).
LOST = "strace: ptrace(PTRACE_LISTEN,pid:6416,sig:0): Input/output error"


def _leg(tmp_path, *runs: tuple[str, int]) -> list[str]:
    """A stand-in for the traced leg: run n prints runs[n]'s stderr line and exits with its code."""
    count = tmp_path / "count"
    count.write_text("0")
    cases = "".join(f'{i}) echo "{err}" >&2; exit {rc};; ' for i, (err, rc) in enumerate(runs))
    script = f'n=$(cat {count}); echo $((n + 1)) >{count}; case $n in {cases}esac; exit 99'
    return ["sh", "-c", script]


def test_a_leg_strace_lost_track_of_runs_once_more(tmp_path, capsys):
    cmd = _leg(tmp_path, (LOST, 1), ("", 0))
    assert gate_trace.run_traced(cmd) == 0
    assert (tmp_path / "count").read_text().strip() == "2"
    assert "WARN" in capsys.readouterr().out


def test_a_leg_that_fails_on_its_own_is_not_run_again(tmp_path):
    cmd = _leg(tmp_path, ("FAIL: the page did not load", 1), ("", 0))
    assert gate_trace.run_traced(cmd) == 1
    assert (tmp_path / "count").read_text().strip() == "1"


def test_strace_losing_track_twice_fails_the_leg(tmp_path):
    cmd = _leg(tmp_path, (LOST, 1), (LOST, 1), ("", 0))
    assert gate_trace.run_traced(cmd) == 1
    assert (tmp_path / "count").read_text().strip() == "2"


def test_a_leg_that_passed_with_a_process_lost_runs_once_more(tmp_path):
    # Its trace is missing whatever that process read, so a pass judged on it proves nothing.
    cmd = _leg(tmp_path, (LOST, 0), ("", 0))
    assert gate_trace.run_traced(cmd) == 0
    assert (tmp_path / "count").read_text().strip() == "2"


def test_a_process_the_leg_left_behind_does_not_hold_its_verdict(monkeypatch):
    monkeypatch.setattr(gate_trace, "STDERR_GRACE", 0.2)
    started = time.monotonic()
    assert gate_trace.run_traced(["sh", "-c", "sleep 3 & exit 0"]) == 0
    assert time.monotonic() - started < 1.5


def test_a_read_outside_this_repository_is_kept_apart():
    # The cockpit leg reads the composition's NAME, catalogue and the addons' pages (2026-12-08).
    read, _, beyond = parse(f"""
19 openat(AT_FDCWD<{R}>, "{R}/../NAME", O_RDONLY|O_CLOEXEC) = 3</box/pronis/NAME>
20 newfstatat(AT_FDCWD<{R}/cockpit>, "../../machine/addons/catalogue.toml", {{st_mode=S_IFREG|0644, ...}}, 0) = 0
21 newfstatat(AT_FDCWD<{R}>, "{R}/../texting", {{st_mode=S_IFDIR|0755, ...}}, 0) = 0
22 openat(AT_FDCWD<{R}>, "{R}/../engine/.venv/lib/site.py", O_RDONLY) = 3
23 openat(AT_FDCWD<{R}>, "/etc/hosts", O_RDONLY) = 3
24 stat("{R}/../texting/addon.toml", 0x7ffd) = -1 ENOENT (No such file or directory)
25 openat(AT_FDCWD<{R}>, "{R}/avatar/body.js", O_RDONLY) = 3
""")
    assert read == {"avatar/body.js"}
    assert beyond == {"../NAME", "../machine/addons/catalogue.toml"}


def test_an_outside_row_covers_its_file_or_its_folder():
    beyond = {"../NAME", "../texting/cockpit/messages.js", "../docs/blueprint.json"}
    assert gate_trace.uncovered(beyond, ["../NAME", "../texting/cockpit"], pathlib.Path(R)) == ["../docs/blueprint.json"]


def test_an_outside_row_linked_out_of_the_composition_is_skipped(tmp_path):
    # A worktree beside links to a checkout's files: ../NAME resolves elsewhere, as parse's reads do.
    (tmp_path / "composition" / "repo").mkdir(parents=True)
    (tmp_path / "composition" / "NAME").symlink_to(tmp_path / "checkout" / "NAME")
    root = tmp_path / "composition" / "repo"
    assert gate_trace.uncovered({"../docs/a.md"}, ["../NAME"], root) == ["../docs/a.md"]


def test_an_outside_row_keys_the_leg_on_its_content(tmp_path):
    # .conductor-check's outside_sums: a changed byte or a missing file changes the key.
    fn = _function(ROOT / ".conductor-check", "outside_sums")
    (tmp_path / "addon").mkdir()
    (tmp_path / "addon" / "page.js").write_text("a")

    def key():
        return subprocess.run(["sh", "-c", '. /dev/stdin; outside_sums addon gone'], cwd=tmp_path, text=True,
                              capture_output=True, check=True, input=fn).stdout

    first = key()
    assert "page.js" in first and "absent gone" in first
    (tmp_path / "addon" / "page.js").write_text("b")
    assert key() != first
    # A symlinked page is keyed on what it points at.
    (tmp_path / "elsewhere.js").write_text("c")
    (tmp_path / "addon" / "linked.js").symlink_to(tmp_path / "elsewhere.js")
    linked = key()
    assert "linked.js" in linked
    (tmp_path / "elsewhere.js").write_text("d")
    assert key() != linked


@pytest.mark.parametrize("var", ["PRONIS_MESSAGES_DIR", "HAI_MESSAGES_DIR"])
def test_the_texting_rows_follow_the_messages_dir(tmp_path, var):
    # cockpit/selftest.py reads the texting addon there when it is set (pronis_env: either name), so the key must too.
    fn = _function(ROOT / ".conductor-check", "outside_sums")
    (tmp_path / "moved").mkdir()
    (tmp_path / "moved" / "addon.toml").write_text("name = 'texting'")
    environ = {k: v for k, v in os.environ.items() if not k.endswith("_MESSAGES_DIR")}
    out = subprocess.run(["sh", "-c", ". /dev/stdin; outside_sums ../hai-texting/addon.toml"], cwd=tmp_path,
                         text=True, capture_output=True, check=True, input=fn,
                         env={**environ, var: str(tmp_path / "moved")}).stdout
    assert str(tmp_path / "moved" / "addon.toml") in out and "absent" not in out
