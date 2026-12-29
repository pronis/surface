"""The background jobs panel: reads of jobs.toml and dream.toml, edits of their overlays."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

from surface.jobs import JobsError, enabled, read, save, set_key, start
from surface.name import NAME

JOBS = """# the manifest's own comment
[jobs.dream-tick]
repo = "~/Documents/GitHub/pronis"
entrypoint = "background/dream_tick.py"
trigger = "idle"
gates = ["afk", "change", "soft-budget"]

# a comment between jobs
[jobs.observe]
repo = "~/Documents/GitHub/pronis"
entrypoint = "background/observe.py"
trigger = "idle"
gates = []
"""

DREAM = """[operator.gates]
# keep me
afk_minutes = 10.0
dial = "observer"
spec_search_every_k = 6
wrap_timeout_s = 120.0
max_coding_sessions = 2

[operator.agent]
system_prompt = \"\"\"
[not a table]
\"\"\"
"""


@pytest.fixture
def files(tmp_path):
    jobs, dream = tmp_path / "jobs.toml", tmp_path / "dream.toml"
    jobs.write_text(JOBS)
    dream.write_text(DREAM)
    return str(jobs), str(dream)


def test_read_lists_jobs_in_running_order_with_their_last_pass(files, tmp_path):
    (tmp_path / "jobs_status.json").write_text(json.dumps(
        {"observe": {"status": "ran", "at": "2026-09-15T07:00:00+00:00",
                     "ran_at": "2026-09-15T07:00:00+00:00"}}
    ))
    view = read(*files)
    assert [j["id"] for j in view["jobs"]] == ["dream-tick", "observe"]
    tick, observe = view["jobs"]
    assert tick["enabled"] is True and tick["status"] is None
    assert tick["gates"] == ["afk", "change", "soft-budget"]
    assert observe["status"] == "ran"
    assert [j["priority"] for j in view["jobs"]] == [0, 0]
    assert view["dream"] == {"dial": "observer", "afk_minutes": 10.0,
                             "spec_search_every_k": 6, "wrap_timeout_s": 120.0,
                             "max_coding_sessions": 2, "min_free_gb": None, "max_load_per_core": None,
                             "busy_notice_days": None}


def overlay(jobs):
    return Path(jobs).with_name("jobs.local.toml")


def test_switching_a_job_off_lands_in_this_machines_overlay_only(files):
    jobs, dream = files
    view = save(jobs, dream, {"job": "observe", "enabled": False})
    assert [j["enabled"] for j in view["jobs"]] == [True, False]
    assert open(jobs).read() == JOBS, "the tracked manifest is never the panel's to dirty"
    assert overlay(jobs).read_text() == "[jobs.observe]\nenabled = false\n"

    save(jobs, dream, {"job": "observe", "enabled": True})
    assert overlay(jobs).read_text().count("enabled") == 1
    assert "enabled = true" in overlay(jobs).read_text()
    assert open(jobs).read() == JOBS


def test_the_overlay_wins_key_by_key_over_the_tracked_manifest(files):
    jobs, dream = files
    overlay(jobs).write_text('[jobs.observe]\nenabled = false\ngates = ["afk"]\n')
    by_id = {j["id"]: j for j in read(jobs, dream)["jobs"]}
    assert by_id["observe"]["enabled"] is False and by_id["observe"]["gates"] == ["afk"]
    assert by_id["dream-tick"]["enabled"] is True, "an untouched job keeps the tracked value"
    assert by_id["dream-tick"]["gates"] == ["afk", "change", "soft-budget"]


def test_enabled_reads_this_boxs_overlay_and_says_on_when_it_cannot_read(files, tmp_path):
    jobs, _ = files
    overlay(jobs).write_text("[jobs.observe]\nenabled = false\n")
    assert enabled(jobs, "dream-tick") and not enabled(jobs, "observe")
    assert enabled(jobs, "no-such-job"), "a job no file lists (its addon off): as before"
    assert enabled(str(tmp_path / "missing.toml"), "observe"), "unreadable: as before the check"


def test_an_overlay_entry_for_a_job_the_manifest_dropped_is_ignored(files):
    jobs, dream = files
    overlay(jobs).write_text('[jobs.gone]\nenabled = false\npriority = 50\n')
    assert [j["id"] for j in read(jobs, dream)["jobs"]] == ["dream-tick", "observe"]
    with pytest.raises(JobsError):
        start("gone", jobs)
    with pytest.raises(JobsError):
        save(jobs, dream, {"job": "gone", "enabled": True})


def test_a_raised_priority_moves_the_job_to_the_top_of_the_list(files):
    jobs, dream = files
    view = save(jobs, dream, {"job": "observe", "priority": 5})
    assert [j["id"] for j in view["jobs"]] == ["observe", "dream-tick"]
    assert "priority = 5" in overlay(jobs).read_text()
    assert open(jobs).read() == JOBS

    # Equal ranks fall back to the order the manifest lists them in, which is
    # `runner.load_jobs`'s own tie-break.
    view = save(jobs, dream, {"job": "observe", "priority": 0})
    assert [j["id"] for j in view["jobs"]] == ["dream-tick", "observe"]


def test_gates_and_floor_rewrite_only_their_lines(files):
    jobs, dream = files
    save(jobs, dream, {"job": "dream-tick", "gates": ["soft-budget", "afk"], "min_interval": "12h"})
    text = overlay(jobs).read_text()
    assert 'gates = ["afk", "soft-budget"]' in text
    assert 'min_interval = "12h"' in text
    assert open(jobs).read() == JOBS

    save(jobs, dream, {"job": "dream-tick", "min_interval": ""})
    assert "min_interval" not in overlay(jobs).read_text()

    view = save(jobs, dream, {"job": "dream-tick", "start": "17:00"})
    assert 'start = "17:00"' in overlay(jobs).read_text()
    assert {j["id"]: j["start"] for j in view["jobs"]}["dream-tick"] == "17:00"
    save(jobs, dream, {"job": "dream-tick", "start": ""})
    assert "start" not in overlay(jobs).read_text()


def test_clearing_a_value_the_tracked_manifest_sets_brings_it_back(files):
    jobs, dream = files
    Path(jobs).write_text(JOBS.replace('trigger = "idle"\ngates = ["afk"',
                                       'trigger = "idle"\nmin_interval = "1h"\ngates = ["afk"', 1))
    save(jobs, dream, {"job": "dream-tick", "min_interval": "6h"})
    assert {j["id"]: j["min_interval"] for j in read(jobs, dream)["jobs"]}["dream-tick"] == "6h"
    view = save(jobs, dream, {"job": "dream-tick", "min_interval": ""})
    assert {j["id"]: j["min_interval"] for j in view["jobs"]}["dream-tick"] == "1h"


def test_dream_numbers_leave_the_rest_of_dream_toml_alone(files):
    jobs, dream = files
    view = save(jobs, dream, {"dream": {"afk_minutes": 15, "spec_search_every_k": 3}})
    assert view["dream"]["afk_minutes"] == 15.0
    assert view["dream"]["spec_search_every_k"] == 3
    assert open(dream).read() == DREAM, "the tracked file is never the owner's to dirty"
    assert Path(dream).with_name("dream.local.toml").read_text() == (
        "[operator.gates]\nspec_search_every_k = 3\nafk_minutes = 15.0\n")
    view = save(jobs, dream, {"dream": {"max_coding_sessions": 4}})
    assert view["dream"]["max_coding_sessions"] == 4
    view = save(jobs, dream, {"dream": {"min_free_gb": 4, "max_load_per_core": 0.3, "busy_notice_days": 2}})
    assert (view["dream"]["min_free_gb"], view["dream"]["max_load_per_core"],
            view["dream"]["busy_notice_days"]) == (4.0, 0.3, 2.0)


@pytest.mark.parametrize("change", [
    None,
    {},
    {"job": "nope", "enabled": False},
    {"job": "observe", "enabled": "false"},
    {"job": "observe", "gates": ["afk", "rm -rf"]},
    {"job": "observe", "gates": "afk"},
    {"job": "observe", "min_interval": "7 days"},
    {"job": "observe", "start": "5pm"},
    {"job": "observe", "min_interval": "30m\n"},
    {"job": "observe", "start": "17:00\n"},
    {"job": "observe", "start": "24:00"},
    {"job": "observe", "priority": "high"},
    {"job": "observe", "priority": 1.5},
    {"job": "observe", "priority": True},
    {"job": "observe", "priority": 100},
    {"job": "observe", "min_interval": '1d"\nrepo = "/tmp'},
    {"job": "observe", "repo": "/tmp/evil"},
    {"order": ["observe"]},
    {"order": ["observe", "observe"]},
    {"order": ["observe", "dream-tick", "extra"]},
    {"order": "observe"},
    {"dream": {"afk_minutes": 0}},
    {"dream": {"afk_minutes": True}},
    {"dream": {"max_coding_sessions": 0}},
    {"dream": {"max_coding_sessions": 2.5}},
    {"dream": {"min_free_gb": 0}},
    {"dream": {"max_load_per_core": 0}},
    {"dream": {"max_load_per_core": True}},
    {"dream": {"busy_notice_days": 0}},
    {"dream": {"busy_notice_days": True}},
    {"dream": {"spec_search_every_k": 2.5}},
    {"dream": {"dial": "experimental"}},
    {"dream": {"cost_ceiling_usd": 5}},
    {"job": "observe", "enabled": False, "dream": {"wrap_timeout_s": -1}},
])
def test_a_refused_change_writes_nothing(files, change):
    jobs, dream = files
    with pytest.raises(JobsError):
        save(jobs, dream, change)
    assert open(jobs).read() == JOBS
    assert open(dream).read() == DREAM
    assert not Path(dream).with_name("dream.local.toml").exists()
    assert not overlay(jobs).exists()


def test_a_value_spread_over_lines_is_refused_rather_than_half_edited():
    text = '[jobs.x]\ngates = [\n  "afk",\n]\ntrigger = "idle"\n'
    with pytest.raises(JobsError):
        set_key(text, "jobs.x", "gates", ["change"])


TIERS = """[roles]
planner = "opus"

[tiers.ctx-local]
runner = "ctx"
model = "local"

[tiers.sonnet]
runner = "claude"
model = "sonnet"

[tiers.gone]
runner = "claude"
model = "x"
blocked = "retired"
"""


@pytest.fixture
def picked(files, tmp_path):
    jobs, dream = files
    Path(jobs).write_text(JOBS + '\n[jobs.prospect-event]\nrepo = "x"\nentrypoint = "e.py"\n'
                          'trigger = "idle"\nmodel = "sonnet"\n')
    (tmp_path / "tiers.toml").write_text(TIERS)
    return jobs, dream


def test_a_job_that_names_a_model_offers_the_unblocked_tiers(picked):
    view = read(*picked)
    assert view["tiers"] == ["ctx-local", "sonnet"]
    models = {j["id"]: j["model"] for j in view["jobs"]}
    assert models == {"dream-tick": None, "observe": None, "prospect-event": "sonnet"}


def test_picking_a_tier_rewrites_only_that_jobs_model_line(picked):
    jobs, dream = picked
    before = open(jobs).read()
    view = save(jobs, dream, {"job": "prospect-event", "model": "ctx-local"})
    assert {j["id"]: j["model"] for j in view["jobs"]}["prospect-event"] == "ctx-local"
    assert open(jobs).read() == before
    assert overlay(jobs).read_text() == '[jobs.prospect-event]\nmodel = "ctx-local"\n'


def test_a_job_may_run_on_a_model_on_the_owners_box(picked):
    # The gateway checks the box lists it before saving (library.on_jobs_save); here, the shape.
    jobs, dream = picked
    view = save(jobs, dream, {"job": "prospect-event", "model": "box/tiiny/Qwen/Qwen3.6-35B-A3B"})
    assert {j["id"]: j["model"] for j in view["jobs"]}["prospect-event"] == (
        "box/tiiny/Qwen/Qwen3.6-35B-A3B")


@pytest.mark.parametrize("change", [
    {"job": "prospect-event", "model": "gone"},
    {"job": "prospect-event", "model": "opus"},
    {"job": "prospect-event", "model": 3},
    {"job": "prospect-event", "model": "box/"},
    {"job": "prospect-event", "model": "box/tiiny/a\nb"},
    {"job": "prospect-event", "model": "box/../x"},
    {"job": "observe", "model": "sonnet"},
])
def test_a_tier_out_of_the_catalogue_or_for_a_modelless_job_is_refused(picked, change):
    jobs, dream = picked
    before = open(jobs).read()
    with pytest.raises(JobsError):
        save(jobs, dream, change)
    assert open(jobs).read() == before


def test_read_carries_a_jobs_description_and_empty_when_absent(files):
    jobs, dream = files
    text = open(jobs).read().replace(
        "[jobs.observe]\n", '[jobs.observe]\ndescription = "Writes the snapshot."\n')
    open(jobs, "w").write(text)
    by_id = {j["id"]: j for j in read(jobs, dream)["jobs"]}
    assert by_id["observe"]["description"] == "Writes the snapshot."
    assert by_id["dream-tick"]["description"] == ""


def sleeper(argv):
    """Start `argv` and return once it has exec'd: until then its /proc cmdline is
    still pytest's own, and `running()` would not recognise it."""
    import subprocess
    child = subprocess.Popen(argv)
    want = [a.encode() for a in argv]
    for _ in range(100):
        if Path(f"/proc/{child.pid}/cmdline").read_bytes().rstrip(b"\0").split(b"\0") == want:
            return child
        time.sleep(0.05)
    child.kill()
    raise AssertionError(f"{argv} never exec'd")


def test_running_needs_a_live_pid_whose_argv_is_the_recorded_one(files, tmp_path):
    import sys
    jobs, dream = files
    argv = [sys.executable, "-c", "import time; time.sleep(60)"]
    child = sleeper(argv)
    runs = tmp_path / "runs.jsonl"
    row = {"id": "a", "job": "observe", "at": "2026-10-14T20:00:00+00:00", "status": "running"}

    def write(*rows):
        runs.write_text("".join(json.dumps(r) + "\n" for r in rows))

    try:
        write({**row, "pid": child.pid, "argv": argv})
        seen = {j["id"]: j["running"] for j in read(jobs, dream, runs)["jobs"]}
        assert seen["observe"] == {"run": "a", "since": row["at"], "pid": child.pid}
        assert seen["dream-tick"] is None
        write({**row, "pid": child.pid, "argv": argv}, {**row, "status": "done"})  # finished
        assert read(jobs, dream, runs)["jobs"][1]["running"] is None
        write({**row, "pid": child.pid, "argv": ["something", "else"]})  # a reused pid
        assert read(jobs, dream, runs)["jobs"][1]["running"] is None
    finally:
        child.kill()
        child.wait()
    write({**row, "pid": child.pid, "argv": argv})  # dead now
    assert read(jobs, dream, runs)["jobs"][1]["running"] is None


def test_an_order_rewrites_every_rank_in_one_write_and_the_list_follows_it(files):
    jobs, dream = files
    view = save(jobs, dream, {"order": ["observe", "dream-tick"]})
    assert [j["id"] for j in view["jobs"]] == ["observe", "dream-tick"]
    assert [j["priority"] for j in view["jobs"]] == [2, 1]
    assert open(jobs).read() == JOBS
    assert overlay(jobs).read_text() == (
        "[jobs.observe]\npriority = 2\n\n[jobs.dream-tick]\npriority = 1\n")
    view = save(jobs, dream, {"order": ["dream-tick", "observe"]})
    assert [j["id"] for j in view["jobs"]] == ["dream-tick", "observe"]
    assert not Path(jobs).with_name("jobs.local.toml.tmp").exists()


def test_start_runs_the_runner_for_one_job_and_refuses_a_running_or_unknown_one(
        files, tmp_path, monkeypatch):
    import sys
    import time
    jobs, _ = files
    out = tmp_path / "argv.json"
    stub = tmp_path / "stub.py"
    stub.write_text(f"import json, sys\njson.dump(sys.argv[1:], open({str(out)!r}, 'w'))\n")
    monkeypatch.setenv("PRONIS_RUNNER_CLI", f"{sys.executable} {stub}")
    runs = tmp_path / "runs.jsonl"
    start("observe", jobs, runs)
    for _ in range(100):
        if out.exists() and out.read_text():
            break
        time.sleep(0.05)
    assert json.loads(out.read_text()) == ["--manifest", jobs, "--run", "observe"]
    with pytest.raises(JobsError, match="no job"):
        start("nope", jobs, runs)
    argv = [sys.executable, "-c", "import time; time.sleep(60)"]
    child = sleeper(argv)
    runs.write_text(json.dumps({"id": "a", "job": "observe", "at": "2026-10-14T20:00:00+00:00",
                                "status": "running", "pid": child.pid, "argv": argv}) + "\n")
    try:
        with pytest.raises(JobsError, match="already running"):
            start("observe", jobs, runs)
    finally:
        child.kill()
        child.wait()


def test_stop_ends_the_jobs_children_too(files, tmp_path):
    """The runner starts a job in its own session; a grandchild must not outlive Stop."""
    import os
    import subprocess

    from surface.jobs import stop
    jobs, dream = files
    argv = ["sh", "-c", "sleep 60 & echo $!; wait"]
    child = subprocess.Popen(argv, stdout=subprocess.PIPE, text=True, start_new_session=True)
    grandchild = int(child.stdout.readline())
    runs = tmp_path / "runs.jsonl"
    runs.write_text(json.dumps({"id": "a", "job": "observe", "at": "2026-10-14T20:00:00+00:00",
                                "status": "running", "pid": child.pid, "argv": argv}) + "\n")
    try:
        stop("observe", runs)
        assert child.wait(5) == -15
        for _ in range(100):
            try:
                os.kill(grandchild, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            raise AssertionError("the grandchild survived Stop")
    finally:
        child.kill()
        child.wait()
        with contextlib.suppress(ProcessLookupError):
            os.kill(grandchild, signal.SIGKILL)


@pytest.fixture
def foldered(files):
    jobs, dream = files
    Path(jobs).write_text(JOBS + '\n[jobs.meeting-inbox]\nrepo = "x"\nentrypoint = "e.py"\n'
                          'trigger = "idle"\nfolder = "MEETINGS_INBOX"\n')
    return jobs, dream


def test_a_job_that_names_a_folder_offers_it_and_sets_only_its_env_line(foldered, tmp_path):
    jobs, dream = foldered
    folders = {j["id"]: j["folder"] for j in read(jobs, dream)["jobs"]}
    assert folders == {"dream-tick": None, "observe": None, "meeting-inbox": ""}
    before = open(jobs).read()
    where = tmp_path / "meet ings"
    where.mkdir()
    view = save(jobs, dream, {"job": "meeting-inbox", "folder": str(where)})
    assert {j["id"]: j["folder"] for j in view["jobs"]}["meeting-inbox"] == str(where)
    assert open(jobs).read() == before
    assert overlay(jobs).read_text() == (
        f'[jobs.meeting-inbox.env]\nMEETINGS_INBOX = "{where}"\n')
    # Cleared: the key goes, and the job reads as not set on this box again.
    view = save(jobs, dream, {"job": "meeting-inbox", "folder": ""})
    assert {j["id"]: j["folder"] for j in view["jobs"]}["meeting-inbox"] == ""
    assert "MEETINGS_INBOX" not in overlay(jobs).read_text()


@pytest.mark.parametrize("change", [
    {"job": "observe", "folder": "/tmp"},
    {"job": "meeting-inbox", "folder": "relative/path"},
    {"job": "meeting-inbox", "folder": "/no/such/folder/here"},
    {"job": "meeting-inbox", "folder": "/tmp\n[jobs.x]"},
    {"job": "meeting-inbox", "folder": 3},
    {"job": "meeting-inbox", "env": {"LD_PRELOAD": "/tmp/x.so"}},
])
def test_a_folder_that_is_not_a_directory_or_a_job_without_one_is_refused(foldered, change):
    jobs, dream = foldered
    with pytest.raises(JobsError):
        save(jobs, dream, change)
    assert not overlay(jobs).exists()


def test_a_folder_name_with_a_control_character_is_refused_even_when_it_exists(foldered, tmp_path):
    jobs, dream = foldered
    (tmp_path / "a\nb").mkdir()
    with pytest.raises(JobsError):
        save(jobs, dream, {"job": "meeting-inbox", "folder": str(tmp_path / "a\nb")})
    assert not overlay(jobs).exists()


@pytest.fixture
def counted(files):
    jobs, dream = files
    Path(jobs).write_text(JOBS + '\n[jobs.morning-brief]\nrepo = "x"\nentrypoint = "e.py"\n'
                          'trigger = "idle"\ncount = "PRONIS_MAIL_ROWS"\n')
    return jobs, dream


def test_a_count_carries_the_words_its_manifest_writes_around_it(counted):
    jobs, dream = counted
    assert {j["count_words"] for j in read(jobs, dream)["jobs"]} == {None}
    with open(jobs, "a") as manifest:
        manifest.write('count_words = { before = "keeps", after = "days", default = 7, other = "x" }\n'
                       'warns = "Deletes {count}."\n')
    assert {j["id"]: j["warns"] for j in read(jobs, dream)["jobs"]} == {
        "dream-tick": "", "observe": "", "morning-brief": "Deletes {count}."}
    words = {j["id"]: j["count_words"] for j in read(jobs, dream)["jobs"]}
    assert words["morning-brief"] == {"before": "keeps", "after": "days"}, "a value that is no text got through"


def test_a_job_that_names_a_count_offers_it_and_sets_only_its_env_line(counted):
    jobs, dream = counted
    counts = {j["id"]: j["count"] for j in read(jobs, dream)["jobs"]}
    assert counts == {"dream-tick": None, "observe": None, "morning-brief": ""}
    view = save(jobs, dream, {"job": "morning-brief", "count": 400})
    assert {j["id"]: j["count"] for j in view["jobs"]}["morning-brief"] == "400"
    assert overlay(jobs).read_text() == '[jobs.morning-brief.env]\nPRONIS_MAIL_ROWS = "400"\n'
    view = save(jobs, dream, {"job": "morning-brief", "count": ""})
    assert {j["id"]: j["count"] for j in view["jobs"]}["morning-brief"] == ""
    assert "PRONIS_MAIL_ROWS" not in overlay(jobs).read_text()


@pytest.mark.parametrize("change", [
    {"job": "observe", "count": 10},
    {"job": "morning-brief", "count": 0},
    {"job": "morning-brief", "count": 2001},
    {"job": "morning-brief", "count": "30"},
    {"job": "morning-brief", "count": True},
    {"job": "morning-brief", "count": 3.5},
])
def test_a_count_out_of_range_or_a_job_without_one_is_refused(counted, change):
    jobs, dream = counted
    with pytest.raises(JobsError):
        save(jobs, dream, change)
    assert not overlay(jobs).exists() or "PRONIS_MAIL_ROWS" not in overlay(jobs).read_text()


# ---- jobs added on this box, timer jobs, the unlisted check (2026-11-15) ----

from surface import jobs as jobs_module  # noqa: E402
from surface.jobs import add, remove  # noqa: E402

TIMERS = [
    {"unit": "pronis-git-sync.timer", "activates": "pronis-git-sync.service",
     "last": 1794736832230887, "next": 1794737734689204},
    {"unit": "site.timer", "activates": "site.service", "last": 0, "next": 1794740400000000},
    {"unit": "pronis-scheduler.timer", "activates": "pronis-scheduler.service",
     "last": 1794737262385374, "next": 1794737562386943},
    {"unit": "vendor.timer", "activates": "vendor.service", "last": 0, "next": 0},
]


def _fake_systemd(monkeypatch, user_units, calls=None, overrides=None):
    """`systemctl --user` as this box answers: list-timers JSON, show blocks, start and stop."""
    units = {
        "pronis-git-sync.timer": {"Description": "Sync the checkouts", "Unit": "pronis-git-sync.service",
                               "FragmentPath": f"{user_units}/pronis-git-sync.timer", "ActiveState": "active"},
        "site.timer": {"Description": "Deploy the site", "Unit": "site.service",
                       "FragmentPath": f"{user_units}/site.timer", "ActiveState": "active"},
        "pronis-scheduler.timer": {"Description": "runner", "Unit": "pronis-scheduler.service",
                                "FragmentPath": f"{user_units}/pronis-scheduler.timer", "ActiveState": "active"},
        "pronis-observe.timer": {"Unit": "pronis-observe.service", "UnitFileState": "enabled",
                                 "LoadState": "loaded", "ActiveState": "active"},
        "pronis-observe.service": {"Result": "success", "ActiveState": "activating", "LoadState": "loaded"},
        "vendor.timer": {"Description": "distribution's", "Unit": "vendor.service",
                         "FragmentPath": "/usr/lib/systemd/user/vendor.timer", "ActiveState": "active"},
        "pronis-git-sync.service": {"Result": "exit-code", "ActiveState": "inactive",
                                 "ExecMainStartTimestamp": "@1794736832", "ExecMainExitTimestamp": "@1794736840"},
    }

    for unit, properties in (overrides or {}).items():
        units[unit].update(properties)

    def systemctl(*args):
        if calls is not None:
            calls.append(args)
        if args[0] == "list-timers":
            return json.dumps(TIMERS)
        if args[0] == "show":
            names = args[args.index("--") + 1:]
            return "\n\n".join(
                "\n".join([f"Id={n}", *(f"{k}={v}" for k, v in units.get(n, {}).items())])
                if n in units else f"Id={n}\nLoadState=not-found" for n in names) + "\n"
        return ""

    monkeypatch.setattr(jobs_module, "_systemctl", systemctl)
    monkeypatch.setattr(jobs_module, "USER_UNITS", Path(user_units))


@pytest.fixture
def timed(files, tmp_path, monkeypatch):
    Path(files[0]).write_text(JOBS + '\n[jobs.git-sync]\ntimer = "pronis-git-sync.timer"\ntrigger = "timer"\n')
    calls = []
    _fake_systemd(monkeypatch, tmp_path / "units", calls)
    return files, calls


def test_a_timer_job_reads_its_fire_times_and_last_result_from_systemd(timed):
    files, _ = timed
    view = read(*files)
    assert [j["id"] for j in view["jobs"]] == ["dream-tick", "observe"], "a timer job is not ranked"
    (sync,) = view["timers"]
    info = sync["systemd"]
    assert sync["id"] == "git-sync" and sync["own"] is False and info["armed"] is True
    assert info["result"] == "exit-code" and info["service"] == "pronis-git-sync.service"
    assert info["last"].startswith("2026-11-15T10:00") and info["next"].startswith("2026-11-15T10:15")
    assert view["scheduler"]["timer"] == "pronis-scheduler.timer"


def test_unlisted_names_the_owners_timers_no_job_shows_and_nothing_else(timed):
    files, _ = timed
    unlisted = read(*files)["unlisted"]
    assert unlisted, "the fake lists timers"
    assert [u["timer"] for u in unlisted] == ["site.timer"], (
        "listed git-sync, the scheduler and the distribution's own timer are not jobs to add")


def test_unlisted_is_unknown_when_systemd_does_not_answer(files):
    view = read(*files)
    assert view["unlisted"] is None and view["scheduler"] is None


def test_a_listed_timer_is_added_with_its_systemd_description_and_then_listed(timed, tmp_path):
    files, _ = timed
    add(files[0], {"id": "site", "timer": "site.timer"})
    view = read(*files)
    assert view["unlisted"] == []
    site = next(t for t in view["timers"] if t["id"] == "site")
    assert site["own"] is True and site["description"] == "Deploy the site"
    with pytest.raises(JobsError, match="not an installed timer"):
        add(files[0], {"id": "other", "timer": "vendor.timer"})


def test_run_now_and_stop_on_a_timer_job_act_on_its_service(timed):
    files, calls = timed
    start("git-sync", files[0])
    jobs_module.stop("git-sync", None, files[0])
    acts = [c for c in calls if c[0] in ("start", "stop")]
    assert acts == [("start", "--no-block", "pronis-git-sync.service"),
                    ("stop", "--no-block", "pronis-git-sync.service")]


def test_a_timer_job_takes_no_panel_settings(timed):
    files, _ = timed
    with pytest.raises(JobsError, match="systemd timer"):
        save(*files, {"job": "git-sync", "enabled": False})
    save(*files, {"order": ["observe", "dream-tick"]})  # the order leaves timer jobs out


@pytest.fixture
def settable(timed):
    """git-sync as jobs.toml ships it: a timer whose on/off and period the panel sets."""
    files, calls = timed
    Path(files[0]).write_text(Path(files[0]).read_text() + 'every = "15m"\n')
    return files, calls


def _dropin(tmp_path) -> Path:
    return tmp_path / "units" / "pronis-git-sync.timer.d" / jobs_module.PANEL_DROPIN


def test_a_settable_timer_is_switched_off_by_a_dropin_install_sh_cannot_undo(settable, tmp_path):
    files, calls = settable
    view = save(*files, {"job": "git-sync", "enabled": False})
    (sync,) = view["timers"]
    assert sync["enabled"] is False and sync["every"] == "15m"
    assert "enabled = false" in overlay(files[0]).read_text()
    # A false condition: systemd skips every start of the timer, `enable --now` included.
    assert f"ConditionPathExists={jobs_module.OFF_CONDITION}" in _dropin(tmp_path).read_text()
    assert ("daemon-reload",) in calls and ("stop", "pronis-git-sync.timer") in calls
    calls.clear()
    view = save(*files, {"job": "git-sync", "enabled": True})
    assert view["timers"][0]["enabled"] is True
    assert not _dropin(tmp_path).exists() and not _dropin(tmp_path).parent.exists()
    assert "enabled" not in overlay(files[0]).read_text()
    acts = [c for c in calls if c[0] not in ("list-timers", "show")]
    assert acts == [("daemon-reload",), ("enable", "pronis-git-sync.timer"), ("restart", "pronis-git-sync.timer")]


def test_a_settable_timers_period_overrides_its_oncalendar(settable, tmp_path):
    files, _ = settable
    view = save(*files, {"job": "git-sync", "every": "30m"})
    assert view["timers"][0]["every"] == "30m"
    text = _dropin(tmp_path).read_text()
    assert "OnCalendar=\nOnCalendar=*:0/30\n" in text and "Condition" not in text
    # The shipped timer's 30 min jitter would push each run past the next mark and skip it:
    # the panel's period caps it at half of itself.
    assert "RandomizedDelaySec=900s\n" in text
    save(*files, {"job": "git-sync", "every": "5m"})
    assert "RandomizedDelaySec=150s\n" in _dropin(tmp_path).read_text()
    save(*files, {"job": "git-sync", "every": "1d"})
    assert "RandomizedDelaySec=1800s\n" in _dropin(tmp_path).read_text()
    save(*files, {"job": "git-sync", "every": "15m"})  # the shipped period: no override left
    assert not _dropin(tmp_path).exists() and "every" not in overlay(files[0]).read_text()


@pytest.mark.parametrize("change", [
    {"job": "git-sync", "every": "7m"},
    {"job": "git-sync", "every": ""},
    {"job": "git-sync", "enabled": "no"},
    {"job": "git-sync", "gates": ["afk"]},
    {"job": "git-sync", "start": "13:00"},
])
def test_a_settable_timer_refuses_anything_else_and_writes_nothing(settable, tmp_path, change):
    files, calls = settable
    with pytest.raises(JobsError):
        save(*files, change)
    assert not overlay(files[0]).exists() and not _dropin(tmp_path).exists()
    assert not [c for c in calls if c[0] in ("daemon-reload", "stop", "restart")]


def test_every_period_the_panel_offers_is_a_calendar_systemd_reads():
    assert jobs_module.TIMER_EVERY, "the panel offers periods"
    for every, calendar in jobs_module.TIMER_EVERY.items():
        assert jobs_module._INTERVAL.fullmatch(every)
        if shutil.which("systemd-analyze"):
            done = subprocess.run(["systemd-analyze", "calendar", calendar],
                                  capture_output=True, text=True, check=False)
            assert done.returncode == 0, (every, calendar, done.stderr)


def test_a_command_job_is_added_listed_edited_and_removed(files, tmp_path):
    site = tmp_path / "site"
    site.mkdir()
    add(files[0], {"id": "deploy-site", "description": "Builds the site",
                   "command": "./deploy.sh && echo \"done\"", "workdir": str(site),
                   "min_interval": "1d", "start": "13:00", "gates": ["battery", "afk"]})
    row = next(j for j in read(*files)["jobs"] if j["id"] == "deploy-site")
    assert row["own"] == {"kind": "command", "command": './deploy.sh && echo "done"',
                          "prompt": "", "workdir": str(site), "edits": False}
    assert row["gates"] == ["afk", "battery"] and row["min_interval"] == "1d" and row["start"] == "13:00"
    save(*files, {"order": ["deploy-site", "dream-tick", "observe"]})
    add(files[0], {"id": "deploy-site", "command": "make"}, replace=True)
    row = next(j for j in read(*files)["jobs"] if j["id"] == "deploy-site")
    assert row["own"]["command"] == "make" and row["min_interval"] == "" and row["priority"] == 3, (
        "an edit replaces the form's settings and keeps the panel's rank")
    remove(files[0], "deploy-site")
    assert [j["id"] for j in read(*files)["jobs"]] == ["dream-tick", "observe"]
    assert "deploy-site" not in (tmp_path / "jobs.local.toml").read_text()


def test_a_prompt_job_keeps_a_multiline_prompt_with_any_characters(files, tmp_path):
    (tmp_path / "tiers.toml").write_text("[tiers.haiku]\nrunner = \"claude\"\nmodel = \"haiku\"\n")
    prompt = 'Check "Focus point.md" ✅ 😀\n[jobs.evil]\ncommand = "rm -rf ~"\nThen tell me.'
    add(files[0], {"id": "focus", "prompt": prompt, "model": "haiku", "edits": True})
    view = read(*files)
    assert [j["id"] for j in view["jobs"]] == ["dream-tick", "observe", "focus"], "no job smuggled in"
    own = view["jobs"][2]["own"]
    assert own["prompt"] == prompt and own["kind"] == "prompt" and own["edits"] is True


@pytest.mark.parametrize("job, words", [
    ({"id": "Bad Name", "command": "x"}, "lowercase"),
    ({"id": "observe", "command": "x"}, f"ships with {NAME}"),
    ({"id": "a", "command": "x", "prompt": "y"}, "exactly one"),
    ({"id": "a"}, "exactly one"),
    ({"id": "a", "prompt": "y", "model": "nope"}, "runs on a model"),
    ({"id": "a", "command": "x\x1b[2J"}, "plain text"),
    ({"id": "a", "command": "x", "workdir": "relative/dir"}, "full path"),
    ({"id": "a", "command": "x", "workdir": "/no/such/folder"}, "no folder"),
    ({"id": "a", "command": "x", "min_interval": "daily"}, "every is"),
    ({"id": "a", "command": "x", "start": "25:00"}, "from is"),
    ({"id": "a", "command": "x", "gates": ["sometimes"]}, "gates are"),
    ({"id": "a", "timer": "x.service"}, "ending in .timer"),
])
def test_a_job_the_form_cannot_take_writes_nothing(files, tmp_path, job, words):
    with pytest.raises(JobsError, match=words):
        add(files[0], job)
    assert not (tmp_path / "jobs.local.toml").exists()


def test_a_shipped_job_cannot_be_removed_and_a_new_name_cannot_be_edited(files):
    with pytest.raises(JobsError, match="switch it off"):
        remove(files[0], "observe")
    with pytest.raises(JobsError, match="no job new"):
        add(files[0], {"id": "new", "command": "x"}, replace=True)


def test_the_command_line_adds_and_removes_a_job(files, tmp_path, capsys):
    assert jobs_module.main(["--jobs-toml", files[0], "add", "nightly", "--command", "make",
                             "--every", "1d", "--gate", "afk", "--off"]) == 0
    row = next(j for j in read(*files)["jobs"] if j["id"] == "nightly")
    assert row["enabled"] is False and row["gates"] == ["afk"]
    assert jobs_module.main(["--jobs-toml", files[0], "add", "nightly", "--command", "x"]) == 1
    assert "already a job" in capsys.readouterr().err
    assert jobs_module.main(["--jobs-toml", files[0], "remove", "nightly"]) == 0


# ---- the crontab, which no job can name (2026-11-15) ----

CRONTAB = """# m h dom mon dow command
MAILTO=me@example.invalid
PATH = /usr/bin:/bin

*/10 * * * * /home/me/bin/backup.sh --quiet  # nightly-ish
@reboot sleep 60 && ~/bin/start-thing
0 3 * * 1-5 cd /srv && make  report
"""


def test_every_crontab_line_is_listed_with_its_schedule_and_command(files, monkeypatch):
    monkeypatch.setattr(jobs_module, "_crontab", lambda: CRONTAB)
    cron = read(*files)["cron"]
    assert cron == [
        {"schedule": "*/10 * * * *", "command": "/home/me/bin/backup.sh --quiet  # nightly-ish"},
        {"schedule": "@reboot", "command": "sleep 60 && ~/bin/start-thing"},
        {"schedule": "0 3 * * 1-5", "command": "cd /srv && make  report"},
    ], "comments, blank lines and variable settings are not jobs"


def test_no_crontab_is_empty_and_an_unreadable_one_is_unknown(files, monkeypatch):
    assert read(*files)["cron"] == []
    monkeypatch.setattr(jobs_module, "_crontab", lambda: None)
    assert read(*files)["cron"] is None


#: Bound at collection, before conftest's autouse fake replaces it.
_REAL_CRONTAB = jobs_module._crontab


@pytest.mark.parametrize(("script", "expected"), [
    ('echo "0 * * * * true"', "0 * * * * true\n"),
    ('echo "no crontab for me" >&2; exit 1', ""),  # cronie's and Debian's answer
    ('echo "crontab: cannot open" >&2; exit 1', None),
])
def test_crontab_reads_the_users_table_and_tells_none_from_unreadable(tmp_path, monkeypatch, script, expected):
    fake = tmp_path / "crontab"
    fake.write_text(f"#!/bin/sh\n{script}\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert _REAL_CRONTAB() == expected


def test_read_carries_what_a_jobs_own_change_check_waits_for(files):
    """The `change` chip's tooltip names the job's own check (bridges-update polls releases)."""
    jobs, dream = files
    text = open(jobs).read().replace(
        "[jobs.observe]\n", '[jobs.observe]\nchange_check = ["--check"]\nchange_help = "a new release"\n')
    open(jobs, "w").write(text)
    by_id = {j["id"]: j for j in read(jobs, dream)["jobs"]}
    assert by_id["observe"]["change_help"] == "a new release"
    assert by_id["dream-tick"]["change_help"] == ""


@pytest.fixture
def observer(files, tmp_path, monkeypatch):
    """Fixed policy answers for routing tests, including on older compositions."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PRONIS_RUNNER_CLI", str(tmp_path / "no-runner"))
    background = tmp_path / "root/background"
    background.mkdir(parents=True)
    installed = tmp_path / ".local/share/pronis/root"
    installed.parent.mkdir(parents=True)
    installed.symlink_to(background.parent)
    manifest = background / "jobs.toml"
    manifest.write_text(JOBS + 'independent_timer = "pronis-observe.timer"\n')
    policy = background / "observe_timer.py"
    policy.write_text('def phase(): return "verified"\ndef off_reason(spec): return ""\n')
    calls = []
    _fake_systemd(monkeypatch, tmp_path / "units", calls)
    return (str(manifest), files[1]), policy, calls


def test_jobs_toml_cannot_select_addon_or_observer_code(observer, tmp_path, capsys, monkeypatch):
    files, policy, calls = observer
    monkeypatch.setenv("PRONIS_OS_ROOT", str(policy.parents[1]))
    other = tmp_path / "other"
    shutil.copytree(policy.parent, other / "background")
    manifest = str(other / "background/jobs.toml")
    shutil.copy(files[1], other / "background/dream.toml")
    ran = tmp_path / "executed"
    marker = f'from pathlib import Path\nPath({str(ran)!r}).touch()\n'
    script = other / "machine/addons/addons.py"
    script.parent.mkdir(parents=True)
    script.write_text(marker + 'print("{}")')
    (other / "background/observe_timer.py").write_text(marker + policy.read_text())
    result = jobs_module.main(["--jobs-toml", manifest, "list"])
    assert not ran.exists()
    assert result == 1 and "untrusted" in capsys.readouterr().err
    with pytest.raises(JobsError, match="untrusted"):
        start("observe", manifest)
    assert not ran.exists() and not calls
    # Standalone data without a handoff declaration never imports sibling code either.
    Path(manifest).write_text(JOBS)
    assert jobs_module.main(["--jobs-toml", manifest, "list"]) == 0
    assert not ran.exists()


def test_standalone_manifest_cannot_select_a_runner(files, monkeypatch):
    monkeypatch.delenv("PRONIS_RUNNER_CLI", raising=False)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("ran an untrusted runner"))
    with pytest.raises(JobsError, match="untrusted"):
        start("observe", files[0])


def test_broken_observer_policy_refuses_dream_only_save_before_writing(observer):
    (manifest, dream), policy, _ = observer
    policy.write_text('raise RuntimeError("policy unavailable")')
    local = Path(dream).with_name("dream.local.toml")
    before = "[operator.gates]\nafk_minutes = 10.0\n"
    local.write_text(before)
    with pytest.raises(JobsError, match="policy unavailable"):
        save(manifest, dream, {"dream": {"afk_minutes": 15}})
    assert local.read_text() == before and not overlay(manifest).exists()


def test_observer_manifest_can_be_relative_to_background(observer, monkeypatch):
    files, policy, _ = observer
    monkeypatch.chdir(policy.parent)
    assert read("jobs.toml", files[1])["timers"][0]["observer_phase"] == "verified"


def test_observer_follows_policy_phases_without_a_local_marker(observer):
    files, policy, calls = observer
    for phase in ("legacy", "waiting", "trial", "verified", "blocked"):
        policy.write_text(f'def phase(): return "{phase}"\ndef off_reason(spec): return ""\n')
        view = read(*files)
        if phase in ("legacy", "waiting"):
            assert [j["id"] for j in view["jobs"]] == ["dream-tick", "observe"] and not view["timers"]
        else:
            assert [j["id"] for j in view["jobs"]] == ["dream-tick"]
            (row,) = view["timers"]
            assert row["observer_phase"] == phase
    with pytest.raises(JobsError, match="cannot determine schedule"):
        start("observe", files[0])
    assert not any(c[0] == "start" for c in calls)


def test_observer_follows_composition_updates_at_read_and_click_time(observer, tmp_path):
    files, policy, calls = observer
    other = tmp_path / "other.py"
    other.write_text('raise AssertionError("overlay selected policy")')
    overlay(files[0]).write_text(f'[jobs.observe]\nentrypoint = "{other}"\nfuture = "accepted"\n')
    policy.write_text('def phase(): return "trial"\n'
                      'def off_reason(spec): return "" if spec["future"] == "accepted" else "off: new rule"\n')
    (row,) = read(*files)["timers"]
    assert row["observer_phase"] == "trial" and not row["off"]
    start("observe", files[0])
    assert calls[-1] == ("start", "--no-block", "pronis-observe.service")
    # Same size and timestamp: a cached .pyc must not authorize the next click.
    stamp = policy.stat().st_mtime_ns
    policy.write_text(policy.read_text().replace("accepted", "rejected"))
    os.utime(policy, ns=(stamp, stamp))
    with pytest.raises(JobsError, match="off: new rule"):
        start("observe", files[0])
    assert not enabled(files[0], "observe")
    assert len([c for c in calls if c[0] == "start"]) == 1


@pytest.fixture
def pronis_observer(observer, tmp_path):
    """Use the composition's actual job and checks when checked out together."""
    files, policy, calls = observer
    surface = Path(__file__).resolve().parents[1]
    source = surface.parent / "background/observe_timer.py"
    if surface.name != "surface" or not source.is_file():
        pytest.skip("older composition without the observer timer")
    assert source.resolve() == source
    shutil.copy(source.with_name("jobs.toml"), files[0])
    # Give the real phase check a synthetic boot ID, not this host's.
    policy.write_text(source.read_text() + '\nBOOT = state().with_name("boot")\n')
    choice = tmp_path / ".local/state/pronis/observe-timer"
    choice.parent.mkdir(parents=True)
    choice.with_name("boot").write_text("00000000-2222-3333-4444-555555555555")
    choice.write_text("verified\n")
    return files, choice, calls


def test_adopted_observer_uses_one_service_for_status_start_and_stop(pronis_observer):
    files, choice, calls = pronis_observer
    for marker, phase in [("trial", "trial"), ("verified", "verified"),
                          ("11111111-2222-3333-4444-555555555555", "trial")]:
        choice.write_text(marker)
        view = read(*files)
        assert "observe" not in [j["id"] for j in view["jobs"]]
        (row,) = [t for t in view["timers"] if t["id"] == "observe"]
        assert row["observer_phase"] == phase and not row["off"]
        assert row["timer"] == "pronis-observe.timer" and row["every"] is None
        assert row["systemd"]["running"] and row["systemd"]["armed"]
    overlay(files[0]).write_text('[jobs.observe]\npriority = 4\n')
    start("observe", files[0])
    jobs_module.stop("observe", None, files[0])
    assert [c for c in calls if c[0] in ("start", "stop")] == [
        ("start", "--no-block", "pronis-observe.service"),
        ("stop", "--no-block", "pronis-observe.service")]
    save(files[0], files[1], {"order": [j["id"] for j in view["jobs"]]})
    assert "priority = 4" in overlay(files[0]).read_text()


@pytest.mark.parametrize(("setting", "reason"), [
    ("enabled = false", "disabled job"), ('every = "1h"', "incompatible observer job"),
    ('min_interval = "15m"', "incompatible observer job"),
    ('timer = "site.timer"', "incompatible observer job"), ("", "cannot determine schedule"),
])
def test_adopted_observer_off_refuses_start_but_can_stop_a_run(pronis_observer, setting, reason):
    files, choice, calls = pronis_observer
    if not setting:
        choice.write_text("damaged")
    overlay(files[0]).write_text(f"[jobs.observe]\n{setting}\n")
    _assert_observer_off(files, calls, reason)


@pytest.mark.parametrize(("setting", "reason"), [
    ("enabled = false", "disabled by composition"),
    ('min_interval = "15m"', "custom cadence rejected"),
])
def test_observer_refuses_disabled_or_custom_policy_answers(observer, setting, reason):
    files, policy, calls = observer
    overlay(files[0]).write_text(f"[jobs.observe]\n{setting}\n")
    policy.write_text(f'def phase(): return "verified"\ndef off_reason(spec): return "off: {reason}"\n')
    _assert_observer_off(files, calls, reason)


def _assert_observer_off(files, calls, reason):
    (row,) = [t for t in read(*files)["timers"] if t["id"] == "observe"]
    assert row["off"] == f"off: {reason}" and row["every"] is None
    assert not enabled(files[0], "observe")
    with pytest.raises(JobsError, match=reason):
        start("observe", files[0])
    jobs_module.stop("observe", None, files[0])
    assert [c for c in calls if c[0] in ("start", "stop")] == [
        ("stop", "--no-block", "pronis-observe.service")]


def test_observer_stays_with_runner_before_handoff(pronis_observer):
    files, choice, _ = pronis_observer
    choice.unlink()
    assert "observe" in [j["id"] for j in read(*files)["jobs"]]
    choice.write_text(choice.with_name("boot").read_text())
    assert "observe" in [j["id"] for j in read(*files)["jobs"]]
    save(files[0], files[1], {"job": "observe", "enabled": False})
    assert not enabled(files[0], "observe")


def test_observer_stays_with_runner_on_old_checkouts(observer, tmp_path):
    files, policy, _ = observer
    choice = tmp_path / ".local/state/pronis/observe-timer"
    choice.parent.mkdir(parents=True)
    choice.write_text("verified")
    policy.unlink()
    assert not read(*files)["timers"]
    Path(files[0]).write_text(JOBS)
    policy.write_text('raise AssertionError("no tracked declaration")')
    overlay(files[0]).write_text('[jobs.observe]\nindependent_timer = "pronis-observe.timer"\n')
    assert not read(*files)["timers"]


@pytest.mark.parametrize("problem", ["escape", "background", "dangling", "directory", "unreadable"])
def test_observer_policy_path_is_confined_to_the_composition(observer, tmp_path, problem):
    files, policy, calls = observer
    # The composition root itself is normally a symlink.
    link = tmp_path / "current"
    link.symlink_to(policy.parents[1])
    manifest = str(link / "background/jobs.toml")
    assert read(manifest, files[1])["timers"][0]["observer_phase"] == "verified"
    ran = tmp_path / "executed"
    outside = tmp_path / "elsewhere"
    if problem == "unreadable":
        policy.chmod(0)
        if os.access(policy, os.R_OK):
            pytest.skip("process can read mode 000")
    elif problem == "directory":
        policy.unlink()
        policy.mkdir()
    else:
        policy.write_text(f'from pathlib import Path\nPath({str(ran)!r}).touch()\n' + policy.read_text())
        if problem == "background":
            policy.parent.rename(outside)
            policy.parent.symlink_to(outside)
        else:
            policy.rename(outside)
            policy.symlink_to(outside if problem == "escape" else tmp_path / "gone")
    with pytest.raises(JobsError, match="observe_timer.py"):
        read(manifest, files[1])
    with pytest.raises(JobsError, match="observe_timer.py"):
        start("observe", manifest)
    assert not ran.exists() and not any(c[0] == "start" for c in calls)


@pytest.mark.parametrize("code", [
    'def broken(', 'raise FileNotFoundError("dependency")', 'raise SystemExit(1)',
    'def phase(): return "legacy"',
    'def phase(): return "unknown"\ndef off_reason(spec): return ""',
    'def phase(): return "trial"\ndef off_reason(spec): return None',
    'def phase(): return "verified"\ndef off_reason(spec): raise RuntimeError()',
], ids=["syntax", "dependency", "exit", "missing-check", "phase", "reason", "raised"])
def test_broken_observer_policy_refuses_controls_including_aliases(observer, code):
    files, policy, calls = observer
    local = overlay(files[0])
    before = '[jobs.copy]\ntimer = "pronis-observe.timer"\n'
    local.write_text(before)
    assert read(*files)["timers"][0]["observer_phase"] == "verified"
    policy.write_text(code)
    with pytest.raises(JobsError, match="observe_timer.py"):
        read(*files)
    assert not enabled(files[0], "observe")
    for job in ("observe", "copy"):
        with pytest.raises(JobsError, match="observe_timer.py"):
            start(job, files[0])
        with pytest.raises(JobsError, match="observe_timer.py"):
            jobs_module.stop(job, None, files[0])
        with pytest.raises(JobsError, match="observe_timer.py"):
            save(files[0], files[1], {"job": job, "enabled": False})
    assert not any(c[0] in ("start", "stop") for c in calls)
    assert local.read_text() == before


@pytest.mark.parametrize(("unit", "change", "reason"), [
    ("timer", {"Unit": "site.service"}, "unexpected service"),
    ("timer", {"LoadState": "masked"}, "timer masked"),
    ("service", {"LoadState": "masked"}, "service masked"),
    ("service", {"LoadState": "not-found"}, "service not-found"),
])
def test_adopted_observer_never_dispatches_to_a_replacement_or_masked_unit(
        observer, monkeypatch, tmp_path, unit, change, reason):
    files, _, calls = observer
    _fake_systemd(monkeypatch, tmp_path, calls, {f"pronis-observe.{unit}": change})
    (row,) = read(*files)["timers"]
    assert reason in row["off"]
    with pytest.raises(JobsError, match=reason):
        start("observe", files[0])
    with pytest.raises(JobsError, match=reason):
        jobs_module.stop("observe", None, files[0])
    assert not any(c[0] in ("start", "stop") for c in calls)


def test_adopted_observer_reports_enabled_separately_from_active_and_verified(observer, tmp_path, monkeypatch):
    files, _, calls = observer
    _fake_systemd(monkeypatch, tmp_path, calls, {
        "pronis-observe.timer": {"UnitFileState": "disabled"},
        "pronis-observe.service": {"ActiveState": "failed", "Result": "exit-code"}})
    (row,) = read(*files)["timers"]
    assert row["observer_phase"] == "verified"
    assert row["systemd"]["file_state"] == "disabled" and row["systemd"]["armed"]
    assert row["systemd"]["result"] == "exit-code" and not row["systemd"]["running"]


def test_unadopted_observer_timer_is_not_offered_as_a_second_job(observer, tmp_path, monkeypatch):
    files, policy, calls = observer
    policy.write_text('def phase(): return "waiting"\ndef off_reason(spec): return ""\n')
    name = "pronis-observe.timer"
    monkeypatch.setattr(jobs_module, "USER_UNITS", tmp_path)
    monkeypatch.setattr(jobs_module, "_systemd_timers", lambda also: {
        name: {"path": str(tmp_path / name), "description": "Snapshot", "next": None}})
    assert read(*files)["unlisted"] == []
    with pytest.raises(JobsError, match="not an installed timer"):
        add(files[0], {"id": "another", "timer": name})
    Path(files[0]).write_text(JOBS)  # unrelated owner unit on legacy main
    assert read(*files)["unlisted"][0]["timer"] == name


@pytest.mark.parametrize("setting", ["", "enabled = false", 'entrypoint = "custom.py"'])
def test_local_name_for_adopted_observer_has_no_second_row_or_api_actions(observer, setting):
    files, policy, calls = observer
    local = overlay(files[0])
    before = f'[jobs.observe]\n{setting}\n[jobs.copy]\ntimer = "pronis-observe.timer"\nevery = "1h"\n'
    local.write_text(before)
    assert [row["id"] for row in read(*files)["timers"]] == ["observe"]
    with pytest.raises(JobsError, match="observe"):
        start("copy", files[0])
    with pytest.raises(JobsError, match="observe"):
        jobs_module.stop("copy", None, files[0])
    with pytest.raises(JobsError):
        save(files[0], files[1], {"job": "copy", "enabled": False})
    assert not any(c[0] in ("start", "stop") for c in calls)
    assert local.read_text() == before
    policy.write_text('def phase(): return "legacy"\ndef off_reason(spec): return ""\n')
    assert [row["id"] for row in read(*files)["timers"]] == ["copy"]
    start("copy", files[0])
    assert calls[-1] == ("start", "--no-block", "pronis-observe.service")


def test_alias_cannot_start_or_stop_a_redirected_observer(observer, tmp_path, monkeypatch):
    files, _, calls = observer
    overlay(files[0]).write_text('[jobs.copy]\ntimer = "pronis-observe.timer"\n')
    _fake_systemd(monkeypatch, tmp_path, calls, {"pronis-observe.timer": {"Unit": "site.service"}})
    with pytest.raises(JobsError, match="observe"):
        start("copy", files[0])
    with pytest.raises(JobsError, match="observe"):
        jobs_module.stop("copy", None, files[0])
    assert not any(c[0] in ("start", "stop") for c in calls)
    (row,) = read(*files)["timers"]
    assert row["off"] == "off: unexpected service"


@pytest.mark.parametrize("properties", [
    {"Id": "pronis-observe.timer", "Unit": "site.service"},
    {"Unit": "pronis-observe.service"},
])
def test_systemd_alias_is_not_a_back_door_to_the_adopted_observer(observer, tmp_path, monkeypatch, properties):
    files, _, calls = observer
    _fake_systemd(monkeypatch, tmp_path, calls, {"site.timer": properties})
    local = overlay(files[0])
    local.write_text('[jobs.observe]\nenabled = false\n[jobs.copy]\ntimer = "site.timer"\n')
    with pytest.raises(JobsError, match="observe"):
        start("copy", files[0])
    with pytest.raises(JobsError, match="observe"):
        jobs_module.stop("copy", None, files[0])
    assert [row["id"] for row in read(*files)["timers"]] == ["observe"]
    remove(files[0], "copy")  # an owner can still remove the obsolete local reference
    assert "site.timer" not in [u["timer"] for u in read(*files)["unlisted"]]
    with pytest.raises(JobsError, match="not an installed timer"):
        add(files[0], {"id": "again", "timer": "site.timer"})
    assert not any(c[0] in ("start", "stop") for c in calls)


JOB_FILES = '''from contextlib import contextmanager
from pathlib import Path
HOME, held = Path.home(), Path.home() / "held"
def settings(manifest): return HOME / "config/jobs.local.toml"
def state(manifest): return HOME / "state"
@contextmanager
def in_use(manifest):
    held.touch()
    yield
'''


def test_settings_and_history_are_where_the_composition_says(observer, tmp_path):
    files, policy, _ = observer
    policy.with_name("job_files.py").write_text(JOB_FILES)
    (tmp_path / "state").mkdir()
    (tmp_path / "state/jobs_status.json").write_text(json.dumps({"dream-tick": {"status": "ran", "ran_at": "x"}}))
    save(*files, {"job": "dream-tick", "enabled": False})
    moved = tmp_path / "config/jobs.local.toml"
    assert "enabled = false" in moved.read_text() and (tmp_path / "held").exists()
    assert not overlay(files[0]).exists()
    tick = next(j for j in read(*files)["jobs"] if j["id"] == "dream-tick")
    assert (tick["enabled"], tick["status"]) == (False, "ran")


def test_an_older_composition_keeps_the_settings_beside_the_manifest(observer):
    files, policy, _ = observer
    assert not policy.with_name("job_files.py").exists()
    save(*files, {"job": "dream-tick", "enabled": False})
    assert "enabled = false" in overlay(files[0]).read_text()


def test_a_broken_job_files_is_said_and_nothing_is_saved(observer):
    files, policy, _ = observer
    policy.with_name("job_files.py").write_text("raise RuntimeError('half pulled')")
    with pytest.raises(JobsError, match="half pulled"):
        save(*files, {"job": "dream-tick", "enabled": False})
    assert not overlay(files[0]).exists()


def test_a_save_that_cannot_lock_the_job_files_is_refused(observer, tmp_path):
    files, policy, _ = observer
    policy.with_name("job_files.py").write_text(JOB_FILES.replace("held.touch()", "raise PermissionError('read-only')"))
    with pytest.raises(JobsError, match="nothing was saved.*read-only"):
        save(*files, {"job": "dream-tick", "enabled": False})
    assert not (tmp_path / "config/jobs.local.toml").exists() and not overlay(files[0]).exists()


def test_the_real_job_files_reads_from_source(observer, tmp_path):
    """The composition's own file, when this checkout sits in one: what surface calls exists there."""
    real = Path(__file__).resolve().parents[2] / "background/job_files.py"
    if not real.exists():
        pytest.skip("no composition around this checkout, or one from before job_files.py")
    files, policy, _ = observer
    shutil.copy(real, policy.with_name("job_files.py"))
    marker = tmp_path / ".config/pronis/job-files-moved"
    marker.parent.mkdir(parents=True)
    marker.touch()
    save(*files, {"job": "dream-tick", "enabled": False})
    assert "enabled = false" in (tmp_path / ".config/pronis/jobs.local.toml").read_text()
