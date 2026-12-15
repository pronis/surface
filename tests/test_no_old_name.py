"""No tracked file says `hai` (rename plan F7b) except where it is data or a live name.

A hit is a line where `hai` stands as a word, a prefix or a suffix (`pronis`, `HAI_X`, `x-hai-`,
`hai_context`, `.hai-shared`, `haiStore`), in any case, or a file path that does; `hair`, `hairline`
and `haiku` are other words. Each ALLOWED row names the files it covers, the lines it forgives and
why; a line outside every row fails the test.
"""

from __future__ import annotations

import re
import subprocess
from fnmatch import fnmatch
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OLD = re.compile(r"(?<![A-Za-z])(?:(?i:hai)(?![A-Za-z])|hai(?=[A-Z])|Hai(?=[A-Z]))|haictl")

ALLOWED: list[tuple[str, str, str]] = [
    ("src/surface/terminals/serve.py", r"@hai-os",
     "the composition's cd token a cockpit page loaded before the rename still sends"),
    ("tests/test_terminal_serve.py", r"@hai-os", "the same old token, tested"),
    ("src/surface/terminals/tmux.py", r"HAI_",
     "a cockpit server started before the rename holds settings as HAI_X; each is copied to its"
     " PRONIS_ name for the panes built from it"),
    ("src/surface/shutdown.py", r"\"HAI_\"",
     "the root's local.env keeps its old key until the box runs setup, which renames it"),
    ("tests/test_pronis_env.py", r"HAI_SHUTDOWN_", "the same old key, tested"),
    ("tests/test_no_old_name.py", r".", "this list names what it forgives"),
    ("docs/plans/*", r".", "history"),
    ("PROGRESS.md", r".", "history"),
    ("BATCH.md", r".", "history"),
    # The old names kept for one release (plan F9), each removed with its shim at R7.
    ("cockpit/legacy-names.js", r".", "the old page globals, aliased to the new ones for add-on panels and texting's panel"),
    ("tests/test_legacy_names.py", r"hai|Hai", "tests of those aliases"),
    ("window/pages.py", r"hai", "the window still answers the `hai` message handler a page loaded before the rename posts to"),
    ("window/messages.py", r"hai", "the old Cinny start page, handlers and globals texting's panel may still use until it is on the new names"),
    ("window/kwin.py", r"hai-", "unloads the KWin scripts an older window loaded under their `hai-` ids"),
    ("window/cinnamon.py", r"hai", "retires the keybinding entry an older window wrote"),
    ("window/pick_path.py", r"hai", "the old class and folders, read until the box ran setup"),
    ("src/surface/pick_path.py", r"hai", "the old per-service folders, read until the box ran setup"),
    ("cockpit/*.js", r"\bhai\.|\"hai\"", "the browser-storage migration and the old handler name"),
    ("omp-hai-*", r"omp-hai", "the link an old setup's `~/.omp/profiles/door/agent/` links point at, until setup reruns; goes with R7"),
    ("CLAUDE.md", r"`hai`|`hai\.<x>`|`omp-hai`|`claude-hai`", "the old message handler, storage keys and terminal ids, read until R7"),
    ("window/shared.py", r"haiToken", "the token also under its old global, for a start page from before the rename"),
    ("tests/test_window.py", r"haiToken", "the token also under its old global, for a start page from before the rename"),
    ("docs/ARCHITECTURE.md", r"profiles/hai", "the omp profile folder an older setup made, linked to the new one"),
    ("tests/test_store_migration.py", r"`hai\.<x>`", "the old browser keys, migrated"),
    ("omp-theme-hai.json", r"omp-theme-hai", "the same kind of old-name link"),
    ("omp-*-models.yml", r"`hai` provider", "the provider prefix context recognises until R7"),
    ("src/surface/marketplace.py", r"hai-companions", "the failure line a companions.sh from before the rename wrote"),
    ("tests/test_marketplace.py", r"hai-companions", "tests of that line"),
    ("src/surface/terminals/tmux.py", r"omp-hai|claude-hai|`hai-`", "the old launcher ids and session prefix a saved tab or a live session still carries"),
    ("tests/test_terminal_*.py", r"omp-hai|claude-hai|hai-omp-door|hai-\{old\}|hai-claude-shared", "tests of those old ids and the session names an older surface minted"),
    # The private window <-> texting contract.
    # Per-service data paths and state.
    ("*", r"\.local/(state|share)/hai-|\.cache/hai-|\.hai-shared|hai-gate|hai/(companions\.lock|saved-sessions\.json)|\.hai\b", "per-service data directories on boxes that arrived before the rename; the move is a setup step"),
    ("*", r"DEFAULT_SERVER = \"hai\"|\"tailnet\".*hai|node `hai`", "the tailnet node is named hai"),
    ("*", r"x-hai-task|X-HAI-BUSY|PRODID:-//HAI OS", "stored request headers and calendar events keep the spelling they were written with"),
    ("*", r"hai\.(layout|token|phase|post|dawn|messages|\$|\w+\.(draft|base))|hai-(theme|mode|play-view|talk-filter)|`hai\.\$\{", "browser storage keys, migrated by keyboard.js"),
    ("cockpit/keyboard.js", r"hai\.", "the one place that moves old browser keys to the new ones"),
    ("*", r"hai-claude-\d|hai-cat-\d|hai-omp-\d|hai-bash-\d|hai-classic-\d|hai-\d|hai-<key>|hai-<profile>|@hai_(state|session)|hai-prefill|OLD_SOCKETS|RENAMED_PROFILES|\"door\": \"hai\"|socket `hai`|hai-<", "tmux session names, options and socket an older surface minted; read until R7"),
    ("*", r"hai/(own|any|box|hai|shared)|hai-local|hai/\w|hai:", "provider/model prefix and card id kept until R7"),
    ("*", r"hai-coder|hai-mirror-|50-hai-panel|hai-panel-switched|custom-hai-window|Hai-window|hai-window|hai-popup|hai-focus|hai-toast|hai-ask|hai-openbox-|hai-window-state-", "compositor/WM rule ids, branch prefixes and unit names other repos or boxes match by name"),
    ("*", r"HAI OS|Work/Plans/HAI|Hai OS RULEBOOK", "the app name already written on stored notices (read beside the new one), the owner's vault path and the rulebook note the root names"),
    ("window/shared.py", r"hai-(voice|window)-toggle\"|HAI (voice|window) toggle", "what an older window bound its keys under: `kde.bind` moves a key off it, else KDE refuses the new one"),
    ("tests/test_kde.py", r"hai-voice-toggle|HAI voice toggle|hai voice|\"HAI\"", "tests of that move"),
    ("integration/*", r"hai-integration", "scratch names"),
    ("tests/*", r"hai-[a-z]+-\"|hai-test-|hai-tmux-|hai-(shell|bg|cat|claude|CAT)|not-hai-prefixed|-L hai|tmux-1000/hai|\"hai\"\)?$|'hai'|profiles / \"hai\"|\"hai/~/x\"|`hai`|old `hai`", "tests of the names an older surface minted: sessions, socket and omp profile folder"),
    ("tests/*", r"hai/|\"hai\"|hai-chat|hai-demo|/hai/\"|\"remote\": \"hai\"|owned_by\": \"hai", "provider prefix kept until R7, fixture folders and tailnet node"),
    ("tests/*", r"hai-surface|hai_voice|hai-research\.service|hai-estimate|hai-mirror|/home/hai-|hai-\{slug\}|hai_tray|hai-os/surface|hai-work", "fixtures: an older checkout's names, units and calendar paths a box may still carry"),
    ("tests/*", r"x-hai-token|HAI_|\"HAI\"|HAI approval|hai_argv|HostName|\"hai\.(terminal|mode)|hai-surface-feed", "tests that the old spelling is no longer read or still written by the old unit"),
    ("tests/test_sharing.py", r"hai", "the tailnet node a shared model is reached through is named hai"),
    ("tests/test_terminal_orphan.py", r"x/hai", "the old tmux socket name"),
    ("tests/test_transcripts.py", r"hai-omp-|profiles / \"hai\"|\"hai\":|`hai`", "an older surface's tab folders and the omp profile folder"),
    ("tests/test_terminal_serve.py", r"hai-os", "the folder an older checkout was renamed from stays a link"),
    ("src/surface/privacy.py", r"HAI_CONTEXT_LOCAL_ONLY", "privacy mode only refuses, so the panel reads the old spelling as context does"),
    ("tests/test_privacy.py", r"HAI_CONTEXT_LOCAL_ONLY|_hai_line", "privacy mode only refuses, so the panel reads the old spelling as context does"),
    ("tests/test_day.py", r"hai-os", "the folder an older checkout was renamed from stays a link"),
    ("tests/test_tailnet.py", r"hai", "the tailnet node is named hai"),
    ("tests/test_brief.py", r"hai-surface", "fixture repo name"),
    ("tests/test_pronis_env.py", r"HAI", "asserts the old names are read by nothing"),
    ("tests/test_window_rename.py", r"HAI", "asserts the old name is absent"),
    ("tests/support/*", r"hai", "fixtures and the browser-storage migration check"),
    ("src/surface/*", r"`hai`|hai/|\(\?:hai-\)\?|\(hai/\)|hai-os calendar|hai-\{slug\}|\"hai-\"", "provider prefix and profile link kept until R7; older tmux names; calendar collection path"),
    ("cockpit/selftest.py", r"hai", "selftest fixtures for the names above"),
]


def tracked() -> list[str]:
    done = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT, capture_output=True, text=True, check=True,
    )
    return done.stdout.splitlines()


def forgiven(path: str, line: str) -> bool:
    return any(fnmatch(path, glob) and re.search(rx, line) for glob, rx, _ in ALLOWED)


def hits() -> list[tuple[str, int, str]]:
    """Every place that says `hai`, as (file, line number, text); line 0 is the path itself."""
    found = []
    for path in tracked():
        try:
            text = (ROOT / path).read_text(encoding="utf-8")
        except (UnicodeDecodeError, FileNotFoundError, IsADirectoryError):
            text = ""
        found += [(path, n, line) for n, line in enumerate([path, *text.splitlines()]) if OLD.search(line)]
    assert len(found) > 100  # an empty list would pass both tests
    return found


def test_nothing_says_hai_beyond_the_allowed_rows() -> None:
    found = [f"{path}:{n}: {line.strip()[:110]}" for path, n, line in hits() if not forgiven(path, line)]
    assert not found, f"{len(found)} places still say hai:\n" + "\n".join(found[:60])


def test_every_allowed_row_still_covers_something() -> None:
    found = hits()
    stale = [(glob, rx) for glob, rx, _ in ALLOWED
             if not any(fnmatch(path, glob) and re.search(rx, line) for path, _, line in found)]
    assert not stale, f"a row that forgives nothing is stale: {stale}"
