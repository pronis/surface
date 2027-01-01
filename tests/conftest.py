import os
import shutil
import socket
import subprocess
import sys
import tempfile
import uuid
from importlib.machinery import PathFinder
from pathlib import Path

import httpx
import pytest

# A bare `pytest` gets what gpu-quiet.sh gives the gate: the tests that start Xvfb and
# test windows would otherwise wake a suspended NVIDIA card (2026-10-16).
os.environ.setdefault("VK_LOADER_DRIVERS_DISABLE", "*nvidia*")
if Path("/usr/share/glvnd/egl_vendor.d/50_mesa.json").is_file():
    os.environ.setdefault("__EGL_VENDOR_LIBRARY_FILENAMES",
                          "/usr/share/glvnd/egl_vendor.d/50_mesa.json")
os.environ.setdefault("GST_REGISTRY", str(Path(os.environ.get(
    "XDG_CACHE_HOME", Path.home() / ".cache")) / "pronis/gate/gst-registry.bin"))


# AF_UNIX paths hold 107 bytes and the tmux and clipboard sockets sit a few directories under tmp_path:
# past this $TMPDIR length they no longer bind, so the run's temp dir (pytest's basetemp, mkdtemp, children) moves to a short private /tmp dir.
LONG_TMPDIR = 40
_SHORT_BASE: list[str] = []


def pytest_configure(config):
    # Only the xdist controller (no workerinput) sets it: workers then get basetemp/popen-gwN from it.
    if not hasattr(config, "workerinput") and len(tempfile.gettempdir()) > LONG_TMPDIR:
        base = tempfile.mkdtemp(prefix="sfc-", dir="/tmp")
        _SHORT_BASE.append(base)
        os.environ["TMPDIR"] = tempfile.tempdir = base
        if config.option.basetemp is None:
            config.option.basetemp = Path(base) / "t"


def pytest_unconfigure(config):
    for base in _SHORT_BASE:  # only the directory this run made
        shutil.rmtree(base, ignore_errors=True)


LIVE_PORTS = {18700, 18701, 18703}  # the box's own gateway, context and llama-server


def _no_live_service(event, args):
    # A test that forgot a fake reached the live context with test tokens: bursts of 401s
    # in its log on every suite run (2026-12-12). Any connect to a live port fails the test.
    if event == "socket.connect" and isinstance(args[1], tuple) and len(args[1]) >= 2 \
            and args[1][0] in ("127.0.0.1", "localhost", "::1") and args[1][1] in LIVE_PORTS:
        _LIVE_HITS.append(args[1][1])
        raise ConnectionRefusedError(f"a test reached the live service on :{args[1][1]}")


_LIVE_HITS: list[int] = []
sys.addaudithook(_no_live_service)


@pytest.fixture
def on_load(monkeypatch):
    """`on_load("surface.jobs", patch)` calls `patch(module)` now if the test has the module loaded, else as it loads.

    This file imports nothing of surface: what it imports, every test depends on, and the map of the tests
    (pronis `background/affected.py`) then runs all of them on almost any edit."""
    patches: dict[str, list] = {}

    class Finder:
        @staticmethod
        def find_spec(name, path=None, target=None):
            spec = PathFinder.find_spec(name, path) if name in patches else None
            if spec and spec.loader:
                load = spec.loader.exec_module

                def exec_module(module):
                    load(module)
                    for patch in patches[name]:
                        patch(module)

                spec.loader.exec_module = exec_module
            return spec

    def register(name, patch):
        patches.setdefault(name, []).append(patch)
        if module := sys.modules.get(name):
            patch(module)

    finders = sys.meta_path
    finders.insert(0, Finder)
    yield register
    finders.remove(Finder)


@pytest.fixture(autouse=True)
def no_desktop(monkeypatch, on_load, tmp_path):
    """No test reaches the owner's desktop. `_desktop_env` reads DISPLAY from the user manager,
    which holds the real one even when this process has none, so a pane's fixture xclip wrote
    `fixture-selection-text` to the real clipboard. With no names to read it answers {} for
    every caller (panes, notifications, idle). The test process's own display goes too, since a pane
    inherits the tmux server's environment: a bare `pytest` from a desktop shell carries it. A check
    that needs a display starts its own Xvfb."""
    on_load("surface.terminals.tmux", lambda tmux: monkeypatch.setattr(tmux, "DESKTOP_VARS", ()))
    for name in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY"):
        monkeypatch.delenv(name, raising=False)
    # Named, never unset: unset means the running cockpit's socket, which writes the real clipboard.
    monkeypatch.setenv("PRONIS_CLIPBOARD_SOCKET", str(tmp_path / "no-clipboard.sock"))
    # Run from a cockpit tab, the clipboard stand-ins come first on PATH and would answer for the real tools.
    monkeypatch.setenv("PATH", os.pathsep.join(
        d for d in os.environ.get("PATH", "").split(os.pathsep) if Path(d).name != "clipshim"))


@pytest.fixture(autouse=True)
def talk_ceiling_file(monkeypatch, tmp_path):
    """The Talk limit (ceiling.py) is read on every turn and written by the cockpit: never the
    owner's `talk-ceiling.json`. Absent here, which is no limit."""
    path = tmp_path / "talk-ceiling.json"
    monkeypatch.setenv("PRONIS_TALK_CEILING_FILE", str(path))
    return path


@pytest.fixture(autouse=True)
def no_live_context(monkeypatch, on_load):
    """context is a closed port in the suite: a test that wants it fakes it."""
    on_load("surface.llm", lambda llm: monkeypatch.setattr(llm, "CONTEXT_URL", "http://127.0.0.1:9"))
    on_load("surface.sources", lambda sources: monkeypatch.setattr(sources, "CONTEXT_URL", "http://127.0.0.1:9"))


@pytest.fixture(autouse=True)
def no_live_service():
    """The refused connect alone can pass unseen (the code under test reads it as "down"):
    the test fails on it."""
    _LIVE_HITS.clear()
    yield
    assert not _LIVE_HITS, f"this test reached a live service on port(s) {sorted(set(_LIVE_HITS))}"


@pytest.fixture(autouse=True)
def no_outside_root(monkeypatch):
    # library.root() prefers PRONIS_OS_ROOT over the test's soul path: one exported in the shell
    # let the save tests commit their fixtures into a real checkout (2026-12-04).
    monkeypatch.delenv("PRONIS_OS_ROOT", raising=False)


@pytest.fixture(autouse=True)
def no_live_setup(monkeypatch, on_load):
    """Saved browser-site settings start install.sh through the composition's check (setup.web_setup): never
    this box's. A card read in a test started a real run once (2026-12-21); a test that wants it fakes it."""
    def patch(setup):
        async def refused(key, argv=None):
            raise setup.SetupError("the suite starts no setup run")
        monkeypatch.setattr(setup, "web_setup", refused)

    on_load("surface.setup", patch)


@pytest.fixture(autouse=True)
def no_real_companion_install(monkeypatch, tmp_path):
    """Ticking a companion app starts companions.sh in the background (marketplace.start_run): never this box's
    installer, its log or its lock. A test that wants a run names its own script."""
    monkeypatch.setenv("PRONIS_SETUP_COMPANIONS_SCRIPT", "false")
    monkeypatch.setenv("PRONIS_MARKETPLACE_LOG_DIR", str(tmp_path / "marketplace-logs"))
    monkeypatch.setenv("PRONIS_COMPANIONS_LOCK", str(tmp_path / "companions.lock"))


@pytest.fixture(autouse=True)
def talks_in_tmp(monkeypatch, on_load, tmp_path):
    """Every chat turn saves the talk (talks.py): never into the owner's state."""
    on_load("surface.talks", lambda talks: monkeypatch.setattr(talks, "talks_dir", lambda: tmp_path / "talks"))


@pytest.fixture(autouse=True)
def privacy_in_tmp(monkeypatch, on_load, tmp_path):
    """The budget frame reads privacy mode's file (privacy.py): never the owner's."""
    on_load("surface.privacy", lambda privacy: monkeypatch.setattr(privacy, "PRIVACY_FILE", tmp_path / "privacy.env"))


@pytest.fixture(autouse=True)
def talk_turns_in_tmp(monkeypatch, on_load, tmp_path):
    """A Talk turn writes its run row: never the owner's records."""
    on_load("surface.runs", lambda runs: monkeypatch.setattr(runs, "TALK_TURNS", tmp_path / "talk-turns.jsonl"))


@pytest.fixture(autouse=True)
def job_runs_in_tmp(monkeypatch, on_load, tmp_path):
    """The Jobs panel asks the runner's record which jobs run now: never the owner's."""
    on_load("surface.jobs", lambda jobs: monkeypatch.setattr(jobs, "JOB_RUNS", tmp_path / "job-runs.jsonl"))


@pytest.fixture(autouse=True)
def agent_transcripts_in_tmp(monkeypatch, on_load, tmp_path):
    """The Day panel prices each repository off the agents' transcripts (day.priced):
    never the owner's ~/.claude or ~/.omp."""
    def patch(agent_spend):
        monkeypatch.setattr(agent_spend, "SHARED", agent_spend.AgentSpend(tmp_path / "claude"))
        monkeypatch.setattr(agent_spend, "OMP_HOME", tmp_path / "omp")

    on_load("surface.agent_spend", patch)
    # Past sessions list omp's profiles and the tabs' own session directories too (transcripts.roots).
    monkeypatch.setenv("PRONIS_OMP_PROFILES", str(tmp_path / "omp-profiles"))
    on_load("surface.terminals.records", lambda records: monkeypatch.setattr(records, "STATE_DIR", tmp_path / "state"))


@pytest.fixture(autouse=True)
def no_live_queue(monkeypatch, on_load):
    """No test reaches the live context's queue: the Sharing panel and the model menu both
    read it. A test that wants one sets it."""
    async def down(*_a, **_k):
        raise httpx.ConnectError("refused")

    on_load("surface.sources", lambda sources: monkeypatch.setattr(sources, "guest_queue", down))


@pytest.fixture(autouse=True)
def no_real_systemd(monkeypatch, on_load):
    """The Background panel reads the user's timers and Run now starts a timer's service:
    never the owner's systemd. Unanswered by default; a test that wants timers fakes them."""
    def patch(jobs):
        def refuse(*args):
            raise jobs.JobsError("systemd is not reachable in the suite")

        monkeypatch.setattr(jobs, "_systemctl", refuse)
        # Nor the owner's crontab: none by default; a test that wants lines fakes them.
        monkeypatch.setattr(jobs, "_crontab", lambda: "")

    on_load("surface.jobs", patch)


@pytest.fixture(autouse=True)
def no_real_desktop_idle(monkeypatch, on_load):
    """`shutdown.run` asks the live compositor whether someone is at the desk: never the
    real one, whose typing owner would hold every test's poweroff. Unknown, as on a box
    with no session; a test that wants a person there sets `in_use` itself."""
    on_load("surface.desk_idle", lambda desk_idle: monkeypatch.setattr(desk_idle.Desk, "start", lambda self: None))


@pytest.fixture(autouse=True)
def no_real_speaker(monkeypatch, tmp_path):
    """A plain `Config` speaks, so every chat turn reaches `Speaker.start()`: never
    voice's live venv, which loads Kokoro at several cores per test. A missing
    program is the box that cannot speak; a test that listens sets its own."""
    monkeypatch.setenv("PRONIS_VOICE_SPEAK", str(tmp_path / "no-speaker"))


@pytest.fixture(autouse=True)
def prospects_in_tmp(monkeypatch, on_load, tmp_path):
    """The Morning read reaches the vault and the suggestion store (prospects.py):
    never the owner's."""
    monkeypatch.setenv("PRONIS_VAULT", str(tmp_path / "vault"))
    monkeypatch.delenv("PRONIS_MORNING_LINKS", raising=False)
    # The clash rule reads the calendar cache of the first Thunderbird profile it finds.
    on_load("surface.morning", lambda morning: monkeypatch.setattr(morning, "THUNDERBIRD", tmp_path / "thunderbird"))
    monkeypatch.delenv("PRONIS_THUNDERBIRD_PROFILE", raising=False)


@pytest.fixture(autouse=True)
def state_in_tmp(monkeypatch, tmp_path):
    """The agenda reads the calendars the composition keeps (calendars.py) from the state folder:
    never the owner's, and no test fetches the network for one."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    # The owner's shell exports the shared talks folder; left set, tests wrote into his Talk list.
    monkeypatch.delenv("PRONIS_TALKS_DIR", raising=False)
    # The morning reads the owner's WHY.md from his home by default (brief.py).
    monkeypatch.setenv("PRONIS_BRIEF_WHY", str(tmp_path / "no-why.md"))
    # The evening review searches the memoryfield (proposals.nearest): never the owner's.
    monkeypatch.setenv("PRONIS_MEMORY_CLI", str(tmp_path / "no-memory"))


@pytest.fixture(autouse=True)
def tour_markers_in_tmp(monkeypatch, tmp_path):
    """Every cockpit's `tour.state` reads the tour marker and writes the first-steps one: never the owner's."""
    monkeypatch.setenv("PRONIS_TOUR_FILE", str(tmp_path / "markers" / "tour-done"))
    monkeypatch.setenv("PRONIS_FIRST_STEPS_FILE", str(tmp_path / "markers" / "first-steps-sent"))


@pytest.fixture(autouse=True)
def dnd_in_tmp(monkeypatch, on_load, tmp_path):
    """The gateway reads do not disturb at start and writes it on a change: never the owner's."""
    on_load("surface.dnd", lambda dnd: monkeypatch.setattr(dnd, "DND_FILE", tmp_path / "state" / "dnd.json"))


@pytest.fixture(autouse=True)
def saved_sessions_in_tmp(monkeypatch, tmp_path):
    """The saved-sessions list defaults to the shared `.hai-shared` folder (transcripts.py),
    which Syncthing carries to the other box: never the owner's."""
    monkeypatch.setenv("PRONIS_SAVED_SESSIONS_FILE", str(tmp_path / "saved-sessions.json"))


@pytest.fixture(autouse=True)
def work_summaries_in_tmp(monkeypatch, tmp_path):
    """The work summaries default to the shared `.hai-shared/work` (brief.py), which
    Syncthing carries to the other box: never the owner's."""
    monkeypatch.setenv("PRONIS_WORK_DIR", str(tmp_path / "work"))


@pytest.fixture(autouse=True)
def pack_up_in_tmp(monkeypatch, tmp_path):
    """The soft shutdown defaults to the owner's Claude Code profile, which his hook reads
    on every prompt (pack_up.py): never the owner's."""
    monkeypatch.setenv("PRONIS_PACK_UP_FILE", str(tmp_path / "pack-up.json"))


@pytest.fixture(autouse=True)
def favorites_in_tmp(monkeypatch, tmp_path):
    """Favourites are read on every Messages notice (favorites.py): never the owner's."""
    monkeypatch.setenv("PRONIS_FAVORITES_FILE", str(tmp_path / "favorites.json"))


@pytest.fixture(autouse=True)
def sharing_in_tmp(monkeypatch, tmp_path):
    """The model menu reads the sharing switch (handlers/sharing.py), and a change writes
    it: never the owner's guest list, nor the friends' boxes he uses."""
    monkeypatch.setenv("PRONIS_SHARING_FILE", str(tmp_path / "sharing.json"))
    monkeypatch.setenv("PRONIS_REMOTES_FILE", str(tmp_path / "remotes.json"))


@pytest.fixture(autouse=True)
def boxes_in_tmp(monkeypatch, on_load, tmp_path):
    """Every setup read looks for a box on the USB link and may write boxes.json and a
    key: never the owner's ~/.config/pronis, and no test shells out to `ip` or asks an address."""
    monkeypatch.setenv("PRONIS_BOXES_FILE", str(tmp_path / "boxes.json"))
    monkeypatch.setenv("PRONIS_BOX_KEY_DIR", str(tmp_path / "box-keys"))
    on_load("surface.boxes", lambda boxes: monkeypatch.setattr(boxes, "_peers", lambda: []))


@pytest.fixture(autouse=True)
def inbox_in_tmp(monkeypatch, on_load, tmp_path):
    """Every notification a test raises is offered to the Inbox (inbox.py): never the
    owner's store or remembered facts, never the live model, and a due draft is not
    waited for."""
    monkeypatch.setenv("PRONIS_INBOX_DIR", str(tmp_path / "inbox"))
    monkeypatch.setenv("PRONIS_FACTS_PATH", str(tmp_path / "memory_facts.jsonl"))
    monkeypatch.setenv("PRONIS_BRIDGES_FILE", str(tmp_path / "bridges"))
    on_load("surface.handlers.inbox", lambda inbox_area: monkeypatch.setattr(inbox_area, "INBOX_SETTLE_S", 0.0))

    def no_model(*_args, **_kwargs):
        raise RuntimeError("no local model in the suite")

    on_load("surface.inbox", lambda inbox: monkeypatch.setattr(inbox, "chat", no_model))


# The terminal tests' isolation, asked for by name (a file's `pytestmark`), never autouse:
# an autouse tmux socket would start a server for every test in the suite.
@pytest.fixture
def _terminal_state(monkeypatch, tmp_path):
    """The record of what was open is a real file in the composition root; no
    test may write there, and each one starts with nothing remembered."""
    from surface.terminals import records as terminal_records

    monkeypatch.setattr(terminal_records, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(socket, "gethostname", lambda: "box-a")
    # The owner's live dial would opt the shell in (`table.shell_opted_in`).
    monkeypatch.setenv("PRONIS_SURFACE_DREAM_TOML", str(tmp_path / "no-dream.toml"))


@pytest.fixture
def _tmux_test_socket(monkeypatch, request):
    """Every test's tmux traffic goes to a socket of its own, never `-L hai`,
    so a bug here can never reach, or need to clean up, a real session. tmux
    keeps no state between sessions with different `-L` names, so a random
    one per test is also test isolation for free.

    The socket directory is private too (`TMUX_TMPDIR`), so no test can unlink or
    replace a file in the owner's `/tmp/tmux-<uid>/`, and the server starts in no
    systemd scope: a real scope per test left ~30 "the composition terminal tmux server"
    units in the owner's user manager. `@pytest.mark.real_scope` keeps the scope
    for the one test whose subject it is.
    """
    from surface.terminals import tmux as terminal_tmux

    name = f"hai-test-{uuid.uuid4().hex[:10]}"
    # Short: a unix socket path is capped near 107 bytes, which a pytest tmp_path can exceed.
    tmux_tmp = Path(tempfile.mkdtemp(prefix="hai-tmux-"))
    monkeypatch.setattr(terminal_tmux, "TMUX_SOCKET", name)
    monkeypatch.setenv("TMUX_TMPDIR", str(tmux_tmp))
    if not request.node.get_closest_marker("real_scope"):
        monkeypatch.setattr(terminal_tmux, "SCOPE_RUN", ())
    yield
    subprocess.run(["tmux", "-L", name, "kill-server"], capture_output=True, timeout=5,
                   env={**os.environ, "TMUX_TMPDIR": str(tmux_tmp)})
    shutil.rmtree(tmux_tmp, ignore_errors=True)


@pytest.fixture
def table(tmp_path):
    from surface.terminals import table as terminal_table
    from tests.support.terminal_kit import TABLE

    path = tmp_path / "terminals.toml"
    path.write_text(TABLE)
    return terminal_table.load_table(path)


@pytest.fixture(autouse=True)
def unsafe_flag_in_tmp(monkeypatch, tmp_path):
    """The unsafe dial's unlock flag is the box owner's: a test sees it locked unless it writes
    this file itself, never the real ~/.config/pronis/unsafe-unlocked."""
    monkeypatch.setenv("PRONIS_UNSAFE_UNLOCK_FILE", str(tmp_path / "unsafe-unlocked"))


@pytest.fixture
def unsafe_unlocked(unsafe_flag_in_tmp, tmp_path):
    """The box where `pronis trust unlock-unsafe` has been run."""
    (tmp_path / "unsafe-unlocked").write_text("unlocked\n")
