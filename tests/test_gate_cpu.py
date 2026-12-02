"""gate-cpu.sh, which .conductor-check sources: the gate waits for free cores, and gives up
as BUSY rather than grading browser legs on a starved box. Run under sh (dash here), as the
gate runs it."""

import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "gate-cpu.sh"


def sh(body: str, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["sh", "-c", f'. "{SCRIPT}"\n{body}'],
        capture_output=True, text=True, timeout=30,
        env={"PATH": "/usr/bin:/bin", **env},
    )


def test_free_cores_count_only_normal_priority_time():
    # 50 of 1000 ticks went to normal-priority work on a 20-core box: 19 cores are left.
    out = sh('n=20; free_between "100 1000" "150 2000"').stdout.split()
    assert out == ["19.0"]
    # No ticks between the samples measures nothing, so nothing is taken.
    assert sh('n=20; free_between "5 5" "5 5"').stdout.split() == ["20.0"]


def test_a_comma_decimal_locale_reads_free_cores_as_free():
    # nl_BE prints "19,0", which the next awk read as fewer cores than are free (a friend's box,
    # 2026-12-01). en_DK has the same comma and is the one more boxes ship.
    locales = subprocess.run(["locale", "-a"], capture_output=True, text=True).stdout.split()
    comma = next((loc for loc in ("nl_BE.utf8", "en_DK.utf8", "de_DE.utf8") if loc in locales), None)
    if comma is None:
        pytest.skip("no comma-decimal locale installed")
    run = sh('n=20; f=$(free_between "100 1000" "150 2000"); echo "$f"; enough "$f" && echo enough;'
             ' starved "$(stall_percent 0 30000000 100)" && echo starved',
             LC_ALL=comma, GATE_MIN_FREE_CORES="6", GATE_MAX_STALL="0.25")
    assert run.stdout.split() == ["19.0", "enough", "starved"]


def test_cpu_now_counts_niced_time_as_busy(tmp_path):
    # user nice system idle iowait irq softirq steal: the 1000 niced ticks (a zsh `&` job at
    # nice 5) still run before a nice-19 gate, so only idle and iowait are free.
    stat = tmp_path / "stat"
    stat.write_text("cpu  10 1000 20 5000 40 1 2 3 0 0\ncpu0 1 2 3 4 5 6 7 8 0 0\n")
    assert sh(f'cpu_now "{stat}"').stdout.split() == ["1036", "6076"]
    busy, total = map(int, sh("cpu_now").stdout.split())
    assert 0 <= busy <= total and total > 0


def test_wait_returns_once_enough_cores_are_free():
    run = sh('free_cores() { echo 7.5; }; wait_for_cpu; echo "rc=$? free=$free"',
             GATE_MIN_FREE_CORES="6")
    assert run.stdout.split()[-2:] == ["rc=0", "free=7.5"]


def test_wait_gives_up_after_the_budget_and_keeps_the_reading():
    run = sh('free_cores() { echo 0.4; }; wait_for_cpu; echo "rc=$? free=$free"',
             GATE_MIN_FREE_CORES="6", GATE_BUSY_WAIT="0")
    assert run.stdout.split()[-2:] == ["rc=1", "free=0.4"]


def test_the_default_wants_half_the_cores_at_most_six():
    for cores, want in (("4", "2"), ("8", "4"), ("20", "6")):
        run = sh('n=$(nproc); echo "$GATE_MIN_FREE_CORES"', OMP_NUM_THREADS=cores)
        assert run.returncode == 0
        # nproc honours OMP_NUM_THREADS, so the default is computed for that many cores.
        assert run.stdout.split() == [want]


def test_stall_is_read_only_from_a_scope_of_the_gates_own(tmp_path):
    pressure = tmp_path / "cpu.pressure"
    pressure.write_text("some avg10=1.00 avg60=2.00 avg300=3.00 total=4500000\n"
                        "full avg10=0.00 avg60=0.00 avg300=0.00 total=100\n")
    assert sh(f'stall_us "{pressure}"', GATE_SCOPE="1").stdout.split() == ["4500000"]
    # Outside its own scope the cgroup is shared with the session's other processes.
    assert sh(f'stall_us "{pressure}"').stdout == ""
    # A kernel without the file reads as no measurement, not as zero stall.
    assert sh(f'stall_us "{tmp_path}/missing"', GATE_SCOPE="1").stdout == ""


def test_a_failure_is_busy_only_past_the_stall_share():
    # 30 s of waiting in a 100 s run is 30 %.
    assert sh("stall_percent 1000000 31000000 100").stdout.split() == ["30"]
    assert sh("stall_percent 5 5 0").stdout.split() == ["0"]
    verdict = 'if starved {p}; then echo busy; else echo judged; fi'
    assert sh(verdict.format(p=30)).stdout.split() == ["busy"]
    assert sh(verdict.format(p=24)).stdout.split() == ["judged"]
    assert sh(verdict.format(p=10), GATE_MAX_STALL="0.05").stdout.split() == ["busy"]
