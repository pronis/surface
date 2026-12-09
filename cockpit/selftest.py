"""Grades the cockpit page: a real browser, a real click, eleven surfaces asserted.

The gate runs this before `uv sync`, so nothing here may import a dependency —
the transport is a stdlib WebSocket server, and the events it serves are the
real `Translator` + `SurfaceState` (both stdlib) fed the fake bus frames the
pytest suite uses. What is faked is OpenJarvis (and, for the senses panel,
Spec 2's ingest contract shape — never senses/'s own code; likewise the a2ui
panel below stands in for R3's research operator, which has not landed),
never the surface's own code.

Drive-by-CDP rather than `--dump-dom`: the page’s eleven surfaces only exist
after a socket round-trip, and `--virtual-time-budget` fast-forwards timers
past it.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))

from surface.pronis_env import env as read_env  # noqa: E402

#: The prospecting addon's checkout (its cockpit panel is served the way the real cockpit
#: server serves /addons/*). Without it the page has no Prospects panel, Events/News tabs or
#: Sources link, and every assertion about them is skipped, never weakened.
PROSPECTS = Path(read_env("HAI_PROSPECTS_DIR") or HERE.parents[1] / "hai-prospects")
HAVE_PROSPECTS = any((PROSPECTS / n).is_file() for n in ("addon.toml", "hai-addon.toml"))
# Every theme the window menu offers (model.js THEMES), the default (the first) last, and every
# look, each theme in each mode, the default dark last, so the shots after a loop are of the
# page as it boots.
_THEMES = re.search(r"export const THEMES = \[(.*?)\];", (HERE / "model.js").read_text(), re.S)
assert _THEMES, "model.js lost its THEMES list"
_IDS = re.findall(r'id: "([\w-]+)"', _THEMES.group(1))
THEME_IDS = _IDS[1:] + _IDS[:1]
assert len(THEME_IDS) > 1, THEME_IDS
LOOKS = [f"{t}-light" for t in THEME_IDS] + [f"{t}-dark" for t in THEME_IDS]
# The Marketplace's screenshots: the themes share its layout, so one in each mode is enough.
MARKET_LOOKS = [f"{_IDS[0]}-light", f"{_IDS[0]}-dark"]
# Every face the window saves (window/shared.py FACE_NAMES): the menu draws a button for each.
_FACES = re.search(r"FACE_NAMES = \((.*?)\)", (HERE.parent / "window" / "shared.py").read_text())
assert _FACES, "window/shared.py lost its FACE_NAMES"
FACE_NAMES = re.findall(r'"(\w+)"', _FACES.group(1))
assert len(FACE_NAMES) > 1, FACE_NAMES


def look_js(look):
    """The page script that puts on one of LOOKS, as the window menu would."""
    theme, mode = look.rsplit("-", 1)
    return (f"document.documentElement.dataset.theme = {json.dumps(theme)};"
            + ("document.documentElement.dataset.mode = 'light'" if mode == "light"
               else "delete document.documentElement.dataset.mode"))
PROSPECTS_FILES = ("prospects.html", "prospects.js", "prospects.css")
PROSPECTS_PANEL = {"addon": "prospects", "id": "prospects", "category": "Background",
                   "html": "/addons/prospects/prospects.html",
                   "js": "/addons/prospects/prospects.js",
                   "css": "/addons/prospects/prospects.css"}


#: The Messages addon's checkout (hai-texting): the dock button and the #chat dialog are its
#: `place = "page"` panel, served like /addons/*. Without it the page has no Messages and every
#: assertion about them is skipped, never weakened; `MESSAGES_SERVED` is the switch the last
#: leg flips to see the page with the addon off and on.
MESSAGES = Path(read_env("HAI_MESSAGES_DIR") or HERE.parents[1] / "hai-texting")
HAVE_MESSAGES = any((MESSAGES / n).is_file() for n in ("addon.toml", "hai-addon.toml"))
MESSAGES_FILES = ("messages.html", "messages.js", "messages.css")
MESSAGES_PANEL = {"addon": "messages", "id": "messages", "category": "Messages", "place": "page",
                  "html": "/addons/messages/messages.html",
                  "js": "/addons/messages/messages.js",
                  "css": "/addons/messages/messages.css"}
MESSAGES_SERVED = [True]
#: How many times the page asked which addon panels there are (the last leg waits on it).
PANELS_ASKED = [0]


def skip_messages(what: str) -> None:
    print(f"skip messages {what}: the addon checkout is absent ({MESSAGES})", flush=True)


def skip_prospects(what: str) -> None:
    print(f"skip prospects {what}: the addon checkout is absent ({PROSPECTS})", flush=True)

from surface.agui import EventType as AG  # noqa: E402
from surface.agui import event  # noqa: E402
from surface.layout import validate as layout_validate  # noqa: E402
from surface.name import NAME  # noqa: E402
from surface.name import module_source as name_module  # noqa: E402
from surface.state import SurfaceState  # noqa: E402
from surface.translate import Translator  # noqa: E402


class QuietServer(ThreadingHTTPServer):
    """A browser drops connections it no longer needs; the stock server printed a traceback
    for each, hundreds of lines in a gate log that hid the one that mattered."""

    daemon_threads = True

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError)):
            super().handle_error(request, client_address)


def free_port() -> int:
    """A port nothing holds right now, so two gates on one box never share one."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


PORT = free_port()
DEBUG_PORT = free_port()
# Nothing listens here: the offline leg below points the page at it to stand in
# for a box whose gateway is down. Held bound, never listening, for the whole
# run: released, the kernel handed it to the window leg's stub gateway running
# beside this one, and the page found a live socket there (2026-10-07).
_DEAD = socket.socket()
_DEAD.bind(("127.0.0.1", 0))
DEAD_PORT = _DEAD.getsockname()[1]
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
LONG_RESULT = "the crawler returned " + "x" * 900

# The fake event source: one finished run with a price, one that errors, a tool
# call whose result the surface truncates, a degraded part, two approvals.
FRAMES = [
    ("agent_turn_start", {"agent": "atlas", "agent_name": "atlas", "run_id": "run-alpha"}),
    ("workflow_node_start", {"agent": "atlas", "node": "plan"}),
    ("tool_call_start", {"agent": "atlas", "tool": "web.search",
                         "arguments": {"query": "ag-ui protocol event taxonomy"}}),
    ("tool_call_end", {"agent": "atlas", "tool": "web.search", "success": True,
                       "result": LONG_RESULT, "latency": 0.42}),
    ("workflow_node_end", {"agent": "atlas", "node": "plan"}),
    ("agent_turn_end", {"agent": "atlas", "status": "ok", "duration": 12.4,
                        "cost": 0.0143, "tokens": 18422}),
    ("agent_turn_start", {"agent": "scribe", "agent_name": "scribe", "run_id": "run-beta"}),
    ("tool_timeout", {"agent": "scribe", "tool": "shell.run", "timeout": 30}),
    ("agent_tick_error", {"agent": "scribe", "error": "tool shell.run timed out"}),
    ("approval_requested", {"agent": "atlas", "approval_id": "a-1", "tool": "shell.run",
                            "risk": "high", "arguments": "rm -rf ~/Documents/scratch"}),
    # The engine's own shape, as `/v1/approvals/pending` serializes a row and
    # `poll_approvals` hands it on: the tool and the arguments live in `payload`
    # and the id is `id`, not `approval_id`. The row above keeps the flat shape
    # a bus event carries, so both readings are covered.
    ("approval_requested", {"id": "a-2", "action_type": "agent_permission_prompt",
                            "description": "scribe asks to run mail.send", "tier": "high",
                            "payload": {"agent": "scribe", "tool": "mail.send",
                                        "arguments": "to: mail.alex@example.org",
                                        "preview": "To Ana:\nsee you at noon"}}),
    # hai-senses' triage decision as its channel publishes it: the Senses row.
    ("sense_triage_decided", {"channel": "senses", "source": "dbus-notify", "kind": "toast",
                              "taint": "EXTERNAL", "subject": "upower", "action": "react", "score": 0.72,
                              "threshold": 0.5, "spike": False,
                              "reason": "battery below 15% while a run is in flight"}),
    # A drop (hidden until asked) and a repeat of the react (folded into its row).
    ("sense_triage_decided", {"channel": "senses", "source": "activitywatch", "kind": "window",
                              "taint": "TRUSTED", "subject": "firefox", "action": "drop", "score": 0.05,
                              "threshold": 0.3, "spike": False,
                              "reason": "activitywatch/window scored 0.05, under 0.30"}),
    ("sense_triage_decided", {"channel": "senses", "source": "dbus-notify", "kind": "toast",
                              "taint": "EXTERNAL", "subject": "upower", "action": "react", "score": 0.72,
                              "threshold": 0.5, "spike": False,
                              "reason": "battery below 15% while a run is in flight"}),
    # Spec 1's a2ui.panel channel, first fed a research-note shape: R3 (research
    # operator) is not built yet, so this stands in for its formatter, built to
    # the note shape Spec 5 already commits to — cited claims, unverifiable ones
    # marked UNVERIFIED, confidence attached — over the generic component catalog.
    ("a2ui_panel", {"agent": "atlas", "panel": {
        "component": "panel",
        "children": [
            {"component": "heading", "props": {"text": "local LLM eval frameworks"}},
            {"component": "list", "children": [
                {"component": "listItem", "children": [{"component": "claim",
                    "props": {"confidence": 0.86, "source": "lm-evaluation-harness"},
                    "children": [{"component": "text", "props": {
                        "text": "lm-evaluation-harness is the most cited open eval "
                                "runner for local models."}},
                        {"component": "badge", "props": {"text": "conf 0.86"}}]}]},
                {"component": "listItem", "children": [{"component": "claim",
                    "props": {"unverified": True},
                    "children": [{"component": "text", "props": {
                        "text": "Most teams eval on held-out prompts, not public "
                                "benchmarks."}},
                        {"component": "badge", "props": {"text": "UNVERIFIED"}}]}]},
            ]},
        ],
    }}),
    # The gateway's budget poll (sources.budget_frame), one frame: the day's
    # spend against the dial's allowance, and hai-context's cloud ledger.
    ("budget", {"day": "2026-09-07", "tokens_spent": 18422, "dial": "assistant", "unsafe_unlocked": False,
                "daily_tokens": 150000, "unlimited": False,
                "soft_ratio": 0.8, "mode": "normal",
                # The level's three caps, with the day one edited by the owner
                # — the panel must show that box as his and the other two as
                # the level's preset. The bar is the day cap.
                "caps": {"per_task_usd": 0.25, "per_day_usd": 2.0,
                         "per_month_usd": 20.0},
                "caps_set_here": ["per_day_usd"],
                "cap_fields": ["per_task_usd", "per_day_usd", "per_month_usd"],
                # $0.31 fenced plus the $1.20 of runs the fence never saw.
                "daily_usd": 2.0, "spent_usd": 1.51, "usd_mode": "normal",
                "spent_month_usd": 5.4,
                "cloud": {"spent_today_usd": 0.31, "spent_this_month_usd": 4.2,
                          "configured": True, "allow_auto": False},
                # What the box spent driving agents itself, and what the owner's
                # own sessions would have cost. The runs line prints the whole
                # figure; only its unfenced part is in the headline above, and
                # the agents line is outside the day's budget entirely.
                "runs": {"spent_today_usd": 1.53, "spent_this_month_usd": 1.53,
                         "unfenced_today_usd": 1.20, "unfenced_this_month_usd": 1.20,
                         "runs_today": 6, "chat_today": 3, "chat_list_price_today_usd": 0.0412,
                         "chat_list_price_month_usd": 0.9},
                "subscription": {"limit_percent": 80, "windows": {
                    "five_hour": {"used": 0.45, "resets_at": 4102444800},
                    "seven_day": {"used": 0.33, "resets_at": 4102444800}}},
                "agents": {"spent_today_usd": 114.24, "spent_this_month_usd": 2057.87,
                           "unpriced": []}}),
]

# PAGE_FORMAT.md: structure (authored once) + data model (ticked separately).
# The valid page's {path} bindings resolve against this once STATE_DELTA seeds it.
PAGE_DATA = {
    "cpu": {"percent": 12}, "ram": {"percent": 63},
    "services": [{"name": "gateway"}, {"name": "voice"}],
}
PAGE_FIXTURE = {
    "component": "page", "props": {"title": "System status"},
    "children": [
        {"component": "section", "props": {"heading": "Host"}, "children": [
            {"component": "statRow", "children": [
                {"component": "stat", "props": {
                    "label": "CPU", "value": {"path": "/page_data/cpu/percent"}, "unit": "%"}},
                {"component": "stat", "props": {
                    "label": "RAM", "value": {"path": "/page_data/ram/percent"}, "unit": "%"}},
            ]},
        ]},
        {"component": "section", "props": {"heading": "Services"}, "children": [
            {"component": "list", "props": {"each": "/page_data/services"}, "children": [
                {"component": "text", "props": {"text": {"path": "name"}}},
            ]},
        ]},
    ],
}
# A rewrite that fumbles it the way a small model sometimes will: an unknown
# component, a {path} that resolves to nothing, and a bare string where a node
# belongs — each must degrade to a placeholder, never blank the CPU stat beside it.
BROKEN_PAGE_FIXTURE = {
    "component": "page", "props": {"title": "System status"},
    "children": [
        {"component": "section", "props": {"heading": "Host"}, "children": [
            {"component": "statRow", "children": [
                {"component": "stat", "props": {
                    "label": "CPU", "value": {"path": "/page_data/cpu/percent"}, "unit": "%"}},
                {"component": "stat", "props": {
                    "label": "Ghost", "value": {"path": "/page_data/does/not/exist"}, "unit": "%"}},
                {"component": "widget-does-not-exist", "props": {"label": "nope"}},
                "not-an-object",
            ]},
        ]},
    ],
}

# The research page's canned answers — hai-research is not spawned here (no
# dependency crosses into this fake), so this stands in for the two reads
# research.js drives on its own: the list it asks for on socket open, and the
# read it asks for when a row is clicked. The panel value is the same shape
# panel.panel() produces (a2ui-catalog.json's "panel"/"heading"/"text"), so it
# renders through the identical a2uiNode this file already grades above.
# Past coding sessions, as transcripts.sessions() lists them: a Claude Code
# subagent is never a row of its own but rides under the session that spawned
# it, and the cockpit leg grades that a click folds those out.
TRANSCRIPT_LIST = {"sessions": [
    {"agent": "claude-code", "id": "f8503e97", "project": "/home/someone/code", "launcher": "claude",
     "title": "Autostart configuration", "at": 2_000_000, "megabytes": 0.1, "subagents": [
         {"id": "agent-a1", "title": "Analyze chat chunk 1", "kind": "general-purpose",
          "at": 2_000_000},
         {"id": "agent-a2", "title": None, "kind": None, "at": 2_000_000}]},
]}
TRANSCRIPT_ASKS: list[dict] = []
TRANSCRIPT_LIST_ASKS: list[dict] = []
TRANSCRIPT_DELETE_ASKS: list[dict] = []
#: The ids the fake gateway holds saved for later, as transcripts.save keeps them.
TRANSCRIPT_SAVED: list[str] = []
#: The terminal heading's self-compact setting, as the fake gateway keeps it.
COMPACT: dict = {"on": True, "tokens": 170_000}
#: The power drawer's soft shutdown, as the fake gateway keeps it (pack_up.py's shape).
PACKUP: dict = {"at": "19:00", "hour": "19:00", "hooked": True}
#: Every message the fake terminal socket received that carried a `launch` or a `cd`.
TERMINAL_LAUNCH_MSGS: list[dict] = []
#: Every `library.ask` the fake gateway received, and the prefill its answer names (library.ask's shape).
ASK_FRAMES: list[dict] = []
#: Every `tour.state` the page sent, and whether the fake gateway's box has had its welcome tour
#: (handlers/speech.py keeps one file per box; done until a leg says otherwise, so the cue
#: lights in no other leg).
TOUR_STATES: list[dict] = []
TOUR_DONE: list[bool] = [True]
#: Every `tour.say` the page sent (tour.js): a tour step written into the live talk.
TOUR_FRAMES: list[dict] = []
#: Every `library.share` and `library.reveal` the fake gateway received; SHARE_ANSWERS holds the
#: `library.shared` values it hands out in turn (an empty list answers with a saved path).
SHARE_FRAMES: list[dict] = []
REVEAL_FRAMES: list[dict] = []
SHARE_ANSWERS: list[dict] = []
ASK_PROMPT = "Read /tmp/asks/blueprint-20261118-090000.md and answer the question at its top."
#: The terminal row's save button beside stop, and the past session's saved star.
SAVE_STATE = (
    "(() => { const b = document.getElementById('terminal-save');"
    " const s = document.getElementById('terminal-stop');"
    " const r = b.getBoundingClientRect(), q = s.getBoundingClientRect();"
    " return {text: b.textContent, disabled: b.disabled, hidden: b.hidden,"
    "  left: r.right <= q.left, sameHeight: Math.abs(r.height - q.height) < 1,"
    "  hit: document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === b,"
    "  star: !!document.querySelector('#history .session-saved')}; })()")
HISTORY_ROWS = ("[...document.querySelectorAll('#history .session')]"
                ".map(r => [r.classList.contains('subagent'),"
                " r.querySelector('.session-title').textContent])")
RESEARCH_LIST = {"pages": [
    {"slug": "local-llm-eval", "title": "local LLM eval frameworks",
     "updated": "2026-09-10T09:00:00", "status": "proposal", "claims": 2, "questions": 1},
]}
RESEARCH_PANEL = {
    "component": "panel",
    "children": [
        {"component": "heading", "props": {"text": "local LLM eval frameworks"}},
        {"component": "text", "props": {
            "text": "lm-evaluation-harness is the most cited open eval runner."}},
    ],
}
# The Talk panel's past conversations (talks.py's listing shape), and every
# talk.new / talk.open / talk.delete the page sends: talk.js only asks, the gateway switches.
TALK_LIST = {"current": "aaaaaaaaaaaa", "talks": [
    {"id": "aaaaaaaaaaaa", "title": "plan the week", "updated": "2026-10-09T09:00:00",
     "count": 4},
    {"id": "bbbbbbbbbbbb", "title": "why is the orb grey", "updated": "2026-10-08T18:00:00",
     "count": 2, "local_only": True, "unread": True,
     "source": {"kind": "jarvis", "network": "whatsapp", "room": "family"}},
]}
TALK_ASKS: list[dict] = []
TALK_ANSWERING: list[bool] = []

RESEARCH_READ = {
    "slug": "local-llm-eval", "title": "local LLM eval frameworks",
    "updated": "2026-09-10T09:00:00", "panel": RESEARCH_PANEL,
    "markdown": "# local LLM eval frameworks\n\n"
                "lm-evaluation-harness is the most cited open eval runner.",
}

posted: list[str] = []
# Every policy.bar / policy.rule the fake gateway receives, and the policy it
# answers with — the engine's GET /v1/policy shape (gate.js), mutated by a bar
# write so the page can only move its lit position on the answer.
policy_frames: list[dict] = []
# Every {type:"addons.change"} the page sends: a switch on the setup card's new-addons step, or its dismiss.
addons_change_frames: list[dict] = []
#: addons.py's row shape (machine/addons/addons.py rows()): two the box never addressed, one it did.
ADDON_ROWS = [
    {"id": "alpha", "name": "Alpha notes", "description": "Keeps short notes next to your day.",
     "default": False, "enabled": False, "new": True, "installed": True, "slots": ["knowledge"],
     "tier": "supported", "error": None, "image": "/addons/alpha/shot.png", "art": "/addon-art/alpha.webp", "stability": "experimental"},
    {"id": "beta", "name": "Beta radar", "description": "Watches a feed for you.",
     "default": True, "enabled": True, "new": True, "installed": True, "slots": ["background"],
     "tier": "community", "error": None, "image": "/addons/beta/shot.png", "art": "/addon-art/beta.webp", "docs": True, "stability": "stable",
     "warning": "Beta radar reads feeds as you.",
     # addons.py about(): what the downloaded folder says of itself.
     "about": {"size": 437724135, "created": "2026-08-31", "updated": "2026-11-29", "version": "46bfebd"},
     "includes": ["A feed server", "A bridge per feed"], "uses": ["Docker"],
     "adds": {"panels": [{"id": "radar", "category": "monitor"}], "jobs": [{"id": "radar-scan", "description": "Scans a feed"}],
              "units": ["hai-radar.service"], "tools": ["radar_search"]},
     "requires": {"addons": ["alpha"], "apps": ["tailscale"]},
     # hai-os addons.py rows(): present before a clone; alpha above has neither (an older hai-os sends none).
     "brings": [{"id": "actual", "label": "Actual Budget", "installed": False, "image": None}],
     "needs": [{"id": "tailscale", "label": "Tailscale", "installed": False, "image": None}],
     "suggests": [{"id": "obsidian", "label": "Obsidian", "installed": False, "image": "/companion-images/obsidian.png"},
                  {"id": "activitywatch", "label": "ActivityWatch", "installed": False, "image": None},
                  {"id": "zotero", "label": "Zotero", "installed": False, "image": None},
                  {"id": "thunderbird", "label": "Thunderbird", "installed": True, "image": None}]},
    {"id": "gamma", "name": "Gamma desk", "description": None,
     "default": False, "enabled": False, "new": False, "installed": True, "slots": ["surface"],
     "tier": "supported", "error": None, "image": None, "art": None, "download": "1.7 GB",
     "brings": [{"id": "voice", "label": "Voice", "installed": False, "image": None},
                {"id": "mic", "label": "Mic Kit", "installed": True, "image": None}],
     "suggests": []},
]

#: The Marketplace's background apply (marketplace.py `_RUNS`) as the fake gateway plays it: the beta addon
#: is switched on or off by a press, `polls` counts the page's `addons.run` asks, and the third one answers done.
BETA = {"on": True, "polls": 0}
RUN_ASKS: list[dict] = []
DOC_ASKS: list[dict] = []
#: What `stack.check` says restarts: the Marketplace shows its restart control when it names hai-gateway.
STACK_RESTARTING = ["hai-surface"]


def current_rows() -> list[dict]:
    return [{**r, "enabled": BETA["on"]} if r["id"] == "beta" else r for r in ADDON_ROWS]


#: The companion apps as the fake gateway plays them (companions.py `read` rows): while non-empty, the
#: `setup` answer carries a companions step offering them, and a `companions.install` changes them.
APP_ROWS: list[dict] = []
#: Every `companions.install` the page sent.
APP_INSTALLS: list[dict] = []
#: The companions run (marketplace.py `_RUNS["companions"]`, plan 9e-A): `queue` holds (id, update) in
#: order, the head being installed; each `addons.run` poll moves it one step through STEPS, and past the
#: last the app is installed and current, or, when APP_FAILS names it, recorded in `failed` (id: reason) and
#: the queue goes on. `hold` freezes it where it stands (window/marketshot.py's pictures).
APP_RUN = {"queue": [], "step": 0, "state": "idle", "error": None, "hold": False, "failed": {}}
#: id: reason for the apps whose next install fails (marketplace.py records companions.sh's FAIL line).
APP_FAILS: dict[str, str] = {}
APP_STEPS = [("download", 0.0), ("download", 0.45), ("download", 0.9), ("unpack", None), ("setup", None)]
APP_TOTAL = 87_500_000


def app_run_value() -> dict:
    """The companions run as an `addons.run` answer carries it: state, error, `current` and `queue`."""
    current = None
    if APP_RUN["queue"] and APP_RUN["state"] == "running":
        app, update = APP_RUN["queue"][0]
        phase, part = APP_STEPS[APP_RUN["step"]]
        current = {"id": app, "update": update, "phase": phase,
                   "bytes": int(APP_TOTAL * part) if part is not None else None,
                   "total": APP_TOTAL if phase == "download" else None}
    return {"state": APP_RUN["state"], "error": APP_RUN["error"], "current": current,
            "queue": [a for a, _ in APP_RUN["queue"][1:]], "failed": dict(APP_RUN["failed"]),
            "waiting": APP_RUN.get("waiting", False)}


def app_poll() -> None:
    """One poll's worth of the companions run: the next step, or the head app installed."""
    if APP_RUN["hold"] or APP_RUN["state"] != "running" or not APP_RUN["queue"]:
        return
    if APP_RUN["step"] + 1 < len(APP_STEPS):
        APP_RUN["step"] += 1
        return
    app, _ = APP_RUN["queue"].pop(0)
    if app in APP_FAILS:
        APP_RUN["failed"][app] = APP_FAILS.pop(app)
        APP_RUN["error"] = APP_RUN["error"] or f"companions.sh --only {app} exited 1"
    for row in APP_ROWS:
        if row["id"] == app and app not in APP_RUN["failed"]:
            row.update(installed=True, outdated=False)
    APP_RUN["step"] = 0
    if not APP_RUN["queue"]:
        APP_RUN["state"] = "failed" if APP_RUN["error"] else "done"


def apps_step() -> dict:
    return {"id": "companions", "label": "companion apps", "ok": all(r["installed"] for r in APP_ROWS),
            "missing": [r["id"] for r in APP_ROWS if not r["installed"]], "detail": "", "blocking": False,
            "fix": None, "chosen": [r["id"] for r in APP_ROWS if r["installed"]], "options": APP_ROWS}


#: Mirrors setup_state._new_addons: only the rows this box never addressed. Added to the card
#: inside its own check, not in SETUP_VIEW: the card sits absolute under the header, and with this
#: step open from the start it grew past the viewport and scrolled the header away from every
#: earlier header check.
ADDONS_STEP = {"id": "addons", "label": "new addons", "ok": False, "missing": ["Alpha notes", "Beta radar"],
               "detail": "2 not looked at yet: switch any on or off, or keep them as they are",
               "blocking": False, "fix": None,
               "options": [{k: r[k] for k in ("id", "name", "description", "enabled", "installed")}
                           for r in ADDON_ROWS if r["new"]]}

# Every {type:"setup.apply"} the page sends: the keys the owner ticked.
setup_apply_frames: list[dict] = []
# Every {type:"setup.messages"} the page sends: the owner's Messages answer.
setup_messages_frames: list[dict] = []
# Every {type:"setup.other"} the page sends: "Do you already have a Matrix account?" (B11).
setup_other_frames: list[dict] = []
# Every {type:"setup.companions"} the page sends: the card's and the Marketplace's Save and install.
setup_companions_frames: list[dict] = []
#: While on, the fake gateway refuses an `omp` launch as hai-surface does on a box
#: without omp (tmux._create_session), naming the companion that installs it.
OMP_MISSING = {"on": False}
#: Set once the owner has chosen their own server: the check then asks the Matrix-account
#: question, and `other` carries the answer once given (setup_state._messages).
SETUP_OWN = {"on": False, "other": None}
# tailnet.read, answered only once the dots' leg turns it on: the Messages leg
# before it grades the button with no tailnet partner around.
#: The Sharing panel's fake: what {type:"sharing"} is answered with (handlers/sharing.py `view`),
#: changed by sharing.set the way the real handler would; every login and host is made up.
_USED = {"prompt_tokens": 700, "completion_tokens": 300, "requests": 4, "searches": 3}
SHARING_VIEW = {
    "on": True, "policy": "finish", "models": ["Tiny-Model-1B"], "usage_error": "",
    "max_tokens": 4096, "max_body_bytes": 4 * 1024 * 1024, "requests_per_login": 1,
    "priority": "strict", "background_yield": "everyone", "owner_first": False, "owner_swap": False, "guest_turn_after": 3,
    "queue_wait_s": 600, "queue_error": "",
    "queue": {"card": {"owner_requests": 1, "running": "ada@example.test",
                       "waiting": ["bo@example.test"]},
              "boxes": {"tiiny": {"owner_requests": 0, "running": None, "waiting": []}}},
    "loaded": "Tiny-Model-1B", "reach": {"name": "box.tailnet.test", "port": 18710},
    "boxes": ["tiiny"], "own_boxes": ["tiiny"],
    "remotes": {"ada-box": "https://ada-box.tail0.ts.net:18710",
                "bo-box": "https://bo-box.tail0.ts.net:18710"}, "remotes_error": "",
    "tailnet_error": "",
    "guests": {"ada@example.test": {"daily_tokens": 5000, "today": _USED, "tailnet": "admitted",
                                    "last_30_days": {**_USED, "requests": 40}},
               "bo@example.test": {"daily_tokens": 800, "tailnet": "blocked",
                                   "today": {"prompt_tokens": 0, "completion_tokens": 0,
                                             "requests": 0},
                                   "last_30_days": {"prompt_tokens": 0, "completion_tokens": 0,
                                                    "requests": 0}}},
}
#: What {type:"models.shared"} is answered with: one friend's model, one friend offline (left
#: out of the menu, its reason in the status the Sharing panel shows), and the owner's own
#: Tiiny on USB, a group of its own, plugged in since the page connected and still keyless.
SHARED_BUSY_UNTIL = (datetime.now(UTC) + timedelta(hours=3)).replace(second=0, microsecond=0)
SHARED_VIEW = {"options": [
    {"id": "box/tiiny/Qwen/Qwen3-8B", "label": "Qwen3-8B", "kind": "box", "group": "tiiny",
     "state": "running", "meta": "loaded", "hint": "loaded on your tiiny: it answers right away", "modes": ["agent", "completion"],
     # choices.box_rest: the box rests for an hour from now, one request waits it out
     "rest_until": time.time() + 3600, "waiting": 1},
    {"id": "shared/ada-box/Tiny-Model-1B", "label": "Tiny-Model-1B", "kind": "shared",
     "group": "shared", "meta": "ada-box", "hint": "answers on ada-box's box", "modes": ["completion"]},
], "status": {"ada-box": "", "bo-box": "offline", "tiiny": ""},
    # choices.shared_load's shape: bo-box is offline and sent no `hai_load`, so it has none.
    "load": {"ada-box": {"models": [{"id": "Tiny-Model-1B", "loaded": True},
                                    {"id": "Small-Model-2B", "loaded": False}],
                         "waiting": 2, "busy_until": SHARED_BUSY_UNTIL.isoformat()}},
    "boxes": [{"name": "tiiny", "url": "http://172.16.7.177", "keyed": False}]}
#: The clearance section's fake (handlers/clearance.py): the rows the three hai-os tools would
#: print for the made-up models above, changed by clearance.set/reset the way capabilities.py would.
clearance_frames: list[dict] = []
_NO_CODE = ["research", "reasoning", "human", "memory"]
_ALL = ["code", "research", "reasoning", "human", "memory"]
_HERE = "this computer"
CLEARANCE_ROWS = {
    "local/Lucy-Q8_0": {"name": "Lucy-Q8_0", "label": "Lucy", "where": _HERE, "loaded": False,
                        "size_bytes": 1_800_000_000, "kinds": ["research"], "source": "yours",
                        "params_b": 1.7, "outclassed": False, "measured": None},
    "local/NVIDIA-Nemotron-3-Nano-4B-UD-Q4_K_XL": {
        "name": "NVIDIA-Nemotron-3-Nano-4B-UD-Q4_K_XL", "label": "Nemotron 3 Nano 4B", "where": _HERE,
        "loaded": True, "size_bytes": 2_900_000_000, "kinds": ["human", "memory"], "source": "table",
        "params_b": 4.0, "outclassed": True, "measured": None},
    "local/Qwen3-0.6B-Q8_0": {"name": "Qwen3-0.6B-Q8_0", "label": "Qwen3 0.6B", "where": _HERE,
                              "loaded": False, "size_bytes": 640_000_000, "kinds": [], "source": "size",
                              "params_b": 0.6, "outclassed": False, "measured": None},
    "box/tiiny/Qwen/Qwen3.6-35B-A3B": {
        "name": "Qwen/Qwen3.6-35B-A3B", "label": "Qwen3.6-35B-A3B", "where": "tiiny", "loaded": True,
        "size_bytes": None, "kinds": list(_ALL), "source": "size", "params_b": 35.0, "outclassed": False,
        "measured": {"setups": {"agent/told": {"code": {"runs": 11, "passes": 8}}},
                     "verdict": "not enough runs to clear for code (need 20)", "suggested": None}},
    "box/tiiny/Qwen/Qwen3.8-27B": {
        "name": "Qwen/Qwen3.8-27B", "label": "Qwen3.8-27B", "where": "tiiny", "loaded": False,
        "size_bytes": 17_000_000_000, "kinds": list(_ALL), "source": "size", "params_b": 27.0,
        "outclassed": True, "measured": None},
    "box/tiiny/ornith-ai/Ornith-1.5-35B-A3B-Turbo": {
        "name": "ornith-ai/Ornith-1.5-35B-A3B-Turbo", "label": "Ornith-1.5-35B-A3B-Turbo",
        "where": "tiiny", "loaded": False, "size_bytes": None, "kinds": ["code", "reasoning"],
        "source": "size", "params_b": 35.0, "outclassed": False, "measured": None},
    "box/tiiny/hexgrad/Kokoro-82M": {
        "name": "hexgrad/Kokoro-82M", "label": "Kokoro-82M", "where": "tiiny", "loaded": False,
        "size_bytes": None, "chat": False, "kinds": [], "source": None, "params_b": None,
        "outclassed": False, "measured": None},
}
CLEARANCE_RUN = {"stamp": "20261122-190000", "state": "queued", "start": "2026-11-23T02:00:00+01:00",
                 "box": "tiiny", "models": ["Qwen/Qwen3.6-35B-A3B"], "tasks": 12}
#: estimate.py's `show`: what the fake answers every read with, the verdict and a proposal per model.
CLEARANCE_ESTIMATE = {"state": "done", "stamp": "20261123-100000", "model": "DeepSeek V4 Pro",
                      "finished": "2026-11-23 10:42",
                      "verdict": "Your laptop's 4B is a good talker and rememberer and nothing more; the Tiiny's "
                                 "35B and 27B models do every kind of work, so the 27B is a fallback only. "
                                 "Add a coding benchmark for the 35B.",
                      "proposals": {
                          "local/Lucy-Q8_0": {"kinds": ["research"], "keep": True, "why": "small, built for look-ups"},
                          "local/Qwen3-0.6B-Q8_0": {"kinds": [], "keep": False,
                                                    "why": "too small for any job here"},
                          "box/tiiny/Qwen/Qwen3.8-27B": {"kinds": ["research", "reasoning"], "keep": True,
                                                          "why": "the 35B does all of this; kept as a fallback"}},
                      "research": {
                          "local/Lucy-Q8_0": {"ok": True, "digest": "A 1.7B model tuned for web search.",
                                              "claims": [{"text": "t", "url": "https://docs.example.test/lucy"},
                                                         {"text": "u", "url": "https://docs.example.test/lucy"},
                                                         {"text": "v", "url": "javascript:alert(1)"}]}}}


def clearance_state(message: dict, **extra) -> dict:
    return {"kinds": list(_ALL), "models": json.loads(json.dumps(CLEARANCE_ROWS)),
            "runs": [CLEARANCE_RUN], "estimate": json.loads(json.dumps(CLEARANCE_ESTIMATE)),
            "errors": {}, **extra}


sharing_frames: list[dict] = []
#: How many models.shared asks the fake answers with an error first, as the gateway does while
#: hai-context restarts.
shared_failures = [0]
TAILNET = {"on": False}
#: Every people.open frame the fake /matrix socket heard, and its one answer.
people_frames: list[dict] = []
PEOPLE_ERROR = "No Matrix account of theirs is known here yet."
TAILNET_VIEW = {
    "server": {"name": "hai", "known": True, "online": True, "last_seen": None},
    "others": [{"who": "here", "host": "pc", "online": True, "last_seen": None,
                "servers": ["pc.tail.test", "phone.tail.test"],
                "matrix": "@here:pc.tail.test"},
               {"who": "away", "host": "lap", "online": False,
                "last_seen": "2026-10-15T09:00:00Z", "servers": ["lap.tail.test"]}],
    "commits": [{"who": "Newest", "repo": "hai-os", "at": "2026-10-15T09:00:00+00:00",
                 "sha": "b" * 40, "subject": "newer"},
                {"who": "Older", "repo": "hai-os", "at": "2026-10-14T09:00:00+00:00",
                 "sha": "a" * 40, "subject": "older"}],
}
# Every {type:"dial"} the page sends.
dial_frames: list[dict] = []
POLICY_VIEW = {
    "context": "autonomous",
    "bars": {"interactive": "write", "autonomous": "write", "headless": "read"},
    "choices": ["none", "read", "write", "network", "destructive"],
    "classes": ["read", "write", "network", "install", "destructive"],
    "rules": [{"permission_key": "agent_tool_call:bash:network", "decision": "always_approve",
               "times_approved": 1, "times_denied": 0, "last_updated": "", "notes": ""}],
}
# The first {type:"policy"} is answered as the gateway does when the engine is
# not up yet (the boot race): the page must ask again, not keep an empty bar.
POLICY_DOWN = {"left": 1}
GATE_CLICK = "document.querySelector('#gate-bar [data-bar=network]').click()"
#: What the fake gateway answers a recording with. Two different strings on
#: purpose: the page must show the partial and then *replace* it with the
#: final, which one string could not tell apart from the partial never being
#: overwritten.
VOICE_PARTIAL = "THE QUICK BROWN"
VOICE_FINAL = "the quick brown fox"

# Every {type:"voice"} frame the fake gateway receives, in order — the same
# spot `posted` fills for the approvals REST, so the header mic's click leg can
# assert it produced the same wire shape avatar/mic.js's compose-box caller does.
voice_frames: list[dict] = []
# Every shutdown.* frame the fake gateway receives, and whether it is armed:
# the power button's leg asserts the first click asks and sends nothing.
shutdown_frames: list[dict] = []
shutdown_schedule: dict = {}  # the daily times the page last sent (shutdown.schedule)
# Every {type:"dnd.set"} the page sent; the fake gateway keeps the switch as dnd.py does.
dnd_frames: list[dict] = []
# Every {type:"stack.down"} the page sent: the header's "Shut down HAI OS" button.
stack_frames: list[dict] = []
# What the fake gateway answers `stack.check` with: the work a forced restart would cut.
STACK_CUTS: list[str] = []
SHUTDOWN_BUSY = "hai-claude-1"
#: The cockpit's own gateway socket while it is connected, so a request handled
#: on another thread can push an event at it — which is what a global hotkey is,
#: seen from the page. One page per run, hence one slot.
PAGE_SOCKET: list = [None]
# Every {type:"layout.save"} message the fake gateway receives, in order —
# what layout.js's save() leg reads back to prove the document it sent
# arrived intact, the same way `posted` proves an approval REST call did.
layout_frames: list[dict] = []
# Every {type:"notification.open"} the page sent: a notice row clicked is read.
notice_opens: list[dict] = []
# Every {type:"research.read"} the page sent: a research notice double-clicked.
research_reads: list[dict] = []
# Every {type:"matrix.opened"} the page sent: Messages opened, the unread dot let go.
matrix_opens: list[dict] = []
# Every {type:"library.save"} the face's editor sent, the index the fake answers
# a {type:"library"} with, and the two files it will hand over. `library.py` and
# `soul.py` are what really produce these shapes; here the constitution only has
# to be long enough to edit, and the CLAUDE.md only has to be prose.
library_frames: list[dict] = []
SOUL_VIEW = {
    "id": "soul", "editable": True,
    "path": "/tmp/SOUL.md", "title": "SOUL.md", "max_chars": 12000, "drift": True,
    "text": "# SOUL.md — constitution\n\n## The owner's rulebook\n\nKeep the source.\n",
}
CLAUDE_VIEW = {
    "id": "claude", "editable": True, "path": "/tmp/CLAUDE.md", "title": "CLAUDE.md",
    "max_chars": 0, "drift": False,
    # Hard-wrapped the way the real files are: one paragraph over two lines, a
    # code span broken across them, a bullet with an indented continuation,
    # and a table right under the bullet.
    "text": ("# hai-os\n\nCompose, never import. The engine's `[memory]\n"
             "default_backend` names the backend.\n\n- one bullet\n  wrapped onto two\n"
             "| Job | Model |\n| --- | :-: |\n| `prospect-event` | sonnet |\n| news | local |\n"),
}
LIBRARY_INDEX = {"tabs": [
    {"id": "how-to", "title": "How-to", "groups": [
        {"title": "Keep it running", "entries": [
            {"id": "backup", "title": "Back up and restore", "blurb": "What to save",
             "editable": True},
        ]},
    ]},
    {"id": "documentation", "title": "Documentation", "groups": [
        {"title": "By subject", "entries": [
            {"id": "talk-and-models", "title": "Talk and models",
             "blurb": "The conversation and the models", "editable": True, "hub": ""},
        ]},
        {"title": "How it is put together", "entries": [
            {"id": "readme", "title": "README.md", "blurb": "What HAI OS is", "editable": True},
            # A sub page: its hub links it, so the list leaves it out, while the research
            # panel's `?` (drawn from this same index) still opens it.
            {"id": "research", "title": "Research", "blurb": "Web questions into cited pages",
             "editable": True, "panels": ["research"], "hub": "talk-and-models"},
            {"id": "prospects", "title": "Prospecting", "blurb": "Events and news it found",
             "editable": True, "panels": ["prospects"]},
            {"id": "memory", "title": "Memory", "blurb": "What the box remembers",
             "editable": True, "panels": ["memory", "knowledge", "vault"]},
            {"id": "trust", "title": "Trust", "blurb": "What asks, what costs",
             "editable": True, "panels": ["trust", "approvals"]},
            # Beside the terminal's own maximise button, graded by HEADING_UNDER_CONTROLS.
            {"id": "terminal", "title": "The terminal", "blurb": "Launchers and tabs",
             "editable": True, "panels": ["terminal"]},
            # Mirrors library.py's real entry (D.73): the chat button's dialog
            # carries data-surface="messages" for this doc button the same way
            # every grid panel does.
            {"id": "messages", "title": "Messages",
             "blurb": "Encrypted chat between the people on the tailnet",
             "editable": True, "panels": ["messages"]},
        ]},
    ]},
    {"id": "instructions", "title": "Instructions", "groups": [
        {"title": "This box runs on", "entries": [
            {"id": "soul", "title": "SOUL.md", "blurb": "The constitution", "editable": True},
        ]},
        {"title": "Coding agents run on", "entries": [
            {"id": "claude", "title": "CLAUDE.md", "blurb": "The composition", "editable": True},
        ]},
    ]},
]}
# The blueprint as the gateway sends it: kind "blueprint", its JSON as the text. The real data, so the
# drawing, the inspector's library links and Ask an AI's Markdown are the ones the owner gets.
BLUEPRINT_JSON = HERE.parents[1] / "docs" / "hai-os-blueprint.json"
#: The addons' catalogue (hai-os), whose names the Marketplace cards must each fit on one line.
CATALOGUE_TOML = HERE.parents[1] / "machine" / "addons" / "catalogue.toml"
PAGE_VIEW = {
    "id": "blueprint", "editable": False, "path": str(BLUEPRINT_JSON),
    "title": "HAI OS — Blueprint", "max_chars": 0, "drift": False, "kind": "blueprint",
    "text": BLUEPRINT_JSON.read_text(encoding="utf-8"),
}
# The handbook in its vocabulary: an article of labelled sections and one library link. The script and
# the handler are what a hostile file would carry; the page must rebuild the markup without them.
HANDBOOK_VIEW = {
    "id": "handbook", "editable": True, "path": "/tmp/pronis.html",
    "title": f"{NAME} — Documentation", "max_chars": 0, "drift": False, "kind": "html",
    "text": '<article class="doc" data-title="HAI OS">'
            '<section id="what" data-label="What it is"><h2>What HAI OS is</h2>'
            '<p onclick="window.__hostile = 1">A box that works for its owner. <a data-doc="soul">SOUL.md</a> is its constitution.</p>'
            '<script>window.__hostile = 1</script></section>'
            '<section id="parts" data-label="The parts"><h2>The parts</h2><p>Each part has a job.</p></section>'
            '<section id="rules" data-label="The rules"><h2>The rules</h2><p>Hard stops come first.</p></section>'
            '</article>',
}
PROSPECT_VIEW = {
    "id": "prospect", "editable": True, "path": "/tmp/prospect.toml",
    "title": "prospect.toml", "max_chars": 0, "drift": False, "kind": "text",
    "text": 'interests = ["ransomware this week", "CVE exploit"]\n',
}
DREAMING_VIEW = {
    "id": "dreaming", "editable": True, "path": "/tmp/dreaming.md", "rel": "docs/dreaming.md",
    "title": "Dreaming", "max_chars": 0, "drift": False, "kind": "markdown",
    "text": "# Dreaming\n\nWhile the owner is away from the machine, HAI OS can do quiet work.\n\n"
            "On Windows, see [the WSL page](windows.md#on-windows-use-wsl2).\n\n"
            "## What it does\n\nIt files notes; see [when it runs](#when-it-runs).\n\n### Notes\n\nA page a night.\n\n"
            "## When it runs\n\nAfter an hour away.\n",
}
#: A document no library entry names, opened from the link above: read-only (library._linked).
LINKED_VIEW = {
    "id": "docs/windows.md", "editable": False, "path": "/tmp/windows.md", "rel": "docs/windows.md",
    "title": "HAI OS and Windows", "max_chars": 0, "drift": False, "kind": "markdown",
    "text": "# HAI OS and Windows\n\nUse WSL2.\n",
}
RESEARCH_DOC_VIEW = {
    "id": "research", "editable": True, "path": "/tmp/research.md",
    "title": "Research", "max_chars": 0, "drift": False, "kind": "markdown",
    "text": "# Research\n\nA web question becomes a page of cited claims.\n",
}
FACTS_VIEW = {
    "id": "facts", "editable": True, "path": "/tmp/memory_facts.jsonl", "rel": None,
    "title": "Remembered facts", "max_chars": 0, "drift": False, "kind": "text",
    "text": "Works from Brussels\n",
}
LIBRARY_FILES = {"facts": FACTS_VIEW, "soul": SOUL_VIEW, "claude": CLAUDE_VIEW, "blueprint": PAGE_VIEW,
                 "handbook": HANDBOOK_VIEW, "prospect": PROSPECT_VIEW, "dreaming": DREAMING_VIEW,
                 "research": RESEARCH_DOC_VIEW, "docs/windows.md": LINKED_VIEW}
# Every jobs.save the background panel sent, and the view the fake answers with.
jobs_frames: list[dict] = []
#: What the fake gateway answers {type:"models"} with (gateway.model_menu's shape, `choices` being
#: choices.py's lists per picker). `model_frames` is every picker request the page sent; the fake
#: applies model.select and brief.model so the next answer shows the pick.
_TIER_OPTS = [
    {"id": "tier:ctx-local", "label": "local", "kind": "local", "group": "local"},
    {"id": "tier:ctx-flash", "label": "glm-5.3-flash", "kind": "cloud", "group": "cloud"},
    {"id": "tier:haiku", "label": "haiku", "kind": "subscription", "group": "subscription"},
    {"id": "tier:sonnet", "label": "sonnet", "kind": "subscription", "group": "subscription"},
    {"id": "tier:opus", "label": "opus", "kind": "subscription", "group": "subscription"},
]
#: The jobs picker's options carry the mode each tier runs in; an agent tier is listed too, and
#: the picker keeps a job to the mode its own tier has (model-select.js `keepMode`).
_JOB_OPTS = [*({**o, "mode": "completion"} for o in _TIER_OPTS),
             {"id": "tier:local", "label": "local agent", "kind": "local", "group": "local",
              "mode": "agent"}]
_GGUF_OPTS = [
    {"id": "local:/m/Qwen3-0.6B-Q8_0.gguf", "label": "Qwen3 0.6B", "kind": "local",
     "group": "local", "modes": ["agent", "completion"], "state": "running", "meta": "loaded"},
    {"id": "local:/m/Nemotron-4B.gguf", "label": "Nemotron 4B", "kind": "local",
     "group": "local", "modes": ["agent", "completion"], "state": "idle", "meta": "loads on pick"},
]
_HEADER_OPTS = [
    {"id": "none", "label": "no model", "kind": "power", "group": "power"},
    {"id": "on-demand", "label": "load when needed", "kind": "power", "group": "power", "on": False},
    {"id": "sharing", "label": "share with friends", "kind": "power", "group": "power", "on": False},
    # Listed by the gateway only with a keyed box; this one is the owner's tiiny, keyed.
    {"id": "stt", "label": "transcribe on tiiny", "kind": "power", "group": "power", "on": False},
    *_GGUF_OPTS,
    *({**o, "modes": ["completion"]} for o in _TIER_OPTS[1:]),
]
MODELS_VIEW = {
    "local": [{"id": "local:/m/Qwen3-0.6B-Q8_0.gguf", "name": "Qwen3-0.6B-Q8_0.gguf",
               "label": "Qwen3 0.6B", "active": True},
              {"id": "local:/m/Nemotron-4B.gguf", "name": "Nemotron-4B.gguf",
               "label": "Nemotron 4B", "active": False}],
    "cloud": {"configured": True, "routes": []},
    "selected": "tier:ctx-local", "gguf": "local:/m/Qwen3-0.6B-Q8_0.gguf",
    "on_demand": False,
    "chat": {"mode": "agent", "modes": ["agent", "completion"]},
    "voice": {"on": True, "box": True, "stt": False},
    "tools": {"all": [{"name": "docs", "about": "Search this system's own documentation.", "group": "knowledge"},
                      {"name": "mail", "about": "The owner's mail.", "group": "system"},
                      {"name": "calendar_add_event", "about": "Add an event.", "group": "Google/Calendar"},
                      {"name": "calendar_next_meeting", "about": "The next meeting.", "group": "Google/Calendar"},
                      {"name": "gmail_draft", "about": "Draft a mail.", "group": "Google/Gmail"}], "off": []},
    "thinking": {"chat": False, "research": False},
    "choices": {
        "header": {"selected": "local:/m/Qwen3-0.6B-Q8_0.gguf", "options": _HEADER_OPTS},
        "planner": {"selected": "", "options": _TIER_OPTS},
        "coder": {"selected": "", "options": _TIER_OPTS},
        "jobs": {"selected": "", "options": _JOB_OPTS},
        "morning": {"selected": "tier:ctx-local", "options": _TIER_OPTS},
    },
}
model_frames: list[dict] = []
#: Jobs the page added through jobs.add, by id, as jobs.py's rows: the fake's only state.
jobs_added: dict[str, dict] = {}
# The view the fake last answered a change with. The page re-asks every 60 s; a read that
# answered JOBS_VIEW afresh would undo the change on the page, which the real gateway never does.
jobs_answered: list[dict] = []
JOBS_VIEW = {
    "gates": ["afk", "change", "battery", "signed-in", "soft-budget"],
    "jobs": [
        {"id": "dream-tick", "trigger": "idle", "enabled": True, "gates": ["afk", "change"],
         "min_interval": "", "priority": 0, "status": "skipped (change)",
         "at": None, "ran_at": None},
        {"id": "observe", "trigger": "idle", "enabled": True, "gates": [],
         "min_interval": "", "priority": 0, "status": "ran", "at": None, "ran_at": None,
         "running": {"run": "observe-1", "since": "2026-10-14T20:05:00+00:00", "pid": 1},
         # A job that names a folder gets the folder line (jobs.py's `folder`).
         "folder": "~/meetings",
         "config": {"id": "prospect", "title": "prospect.toml",
                    "focus": ["ransomware this week", "CVE exploit"]}},
        # A job that declares a model gets the tier picker (jobs.py's `model`), and one
        # that names a count the count line, here not set on this box (jobs.py's `count`).
        {"id": "prospect-event", "trigger": "idle", "enabled": False, "gates": ["afk"],
         "count": "",
         "min_interval": "7d", "start": "17:00", "priority": 0, "status": "skipped (disabled)",
         "at": None, "ran_at": None, "model": "sonnet",
         "description": "Weekly, finds events worth your time."},
    ],
    "tiers": ["ctx-local", "haiku", "sonnet", "opus"],
    # Run by systemd (jobs.py `timers`), the scheduler's own line, and one installed timer
    # no job shows (`unlisted`): the check the panel carries.
    "timers": [{"id": "git-sync", "timer": "hai-git-sync.timer", "description": "Syncs the checkouts.",
                "known": True, "own": False, "enabled": True, "every": "15m",
                "systemd": {"timer": "hai-git-sync.timer", "service": "hai-git-sync.service",
                            "armed": True, "last": "2026-11-15T10:00:00+00:00",
                            "next": "2099-01-01T00:00:00+00:00", "result": "exit-code",
                            "running": False, "since": None, "ended": "2026-11-15T10:00:08+00:00"}}],
    "timer_every": ["5m", "15m", "30m", "1h"],
    "unlisted": [{"timer": "site.timer", "description": "Deploy the site", "next": None}],
    "cron": [{"schedule": "0 3 * * *", "command": "~/bin/backup.sh --quiet"}],
    "scheduler": {"timer": "hai-scheduler.timer", "service": "hai-scheduler.service", "armed": True,
                  "last": "2026-11-15T10:00:00+00:00", "next": "2099-01-01T00:00:00+00:00",
                  "result": "success", "running": False},
    "dream": {"dial": "observer", "afk_minutes": 10.0, "spec_search_every_k": 6,
              "wrap_timeout_s": 120.0, "max_coding_sessions": 2},
}
#: What the fake gateway answers {type:"inbox"} with (inbox.py's View): a waiting
#: thread from someone the owner put first with a draft, one the model is still
#: drafting, and one already handled. Markup in a message proves it renders as
#: text. `inbox_frames` is every inbox.* request the page sent; the fake applies
#: drafts, done and reopen to INBOX_STATE so the next answer shows them.
_NOW = time.time()
INBOX_VIEW = {
    "waiting": 2,
    "threads": [
        {"id": 7, "app": "Signal", "who": "Grace", "state": "waiting", "priority": True,
         "about": "", "known": ["Grace runs the Friday <b>book</b> club."],
         "messages": [{"at": _NOW - 3600, "text": "Are we still on for <b>Friday</b>?"},
                      {"at": _NOW - 3000, "text": "Thursday works too.", "from_me": True},
                      {"at": _NOW - 600,
                       "text": "Great, see you then <img src=x onerror=alert(1)>"}],
         "draft": "See you Friday!", "drafting": False, "edited": False, "draft_error": None,
         "stale": False, "replied_text": None, "first_at": _NOW - 3600, "last_at": _NOW - 600,
         "open": {"kind": "desktop"}},
        {"id": 8, "app": "Signal", "who": "Book club", "state": "waiting", "priority": False,
         "messages": [{"at": _NOW - 300, "text": "Who brings the cake?"}],
         "draft": None, "drafting": True, "edited": False, "draft_error": None,
         "stale": False, "replied_text": None, "first_at": _NOW - 300, "last_at": _NOW - 300,
         "open": {"kind": "desktop"}},
        {"id": 3, "app": "Thunderbird Mail", "who": "Linus", "state": "replied",
         "priority": False, "messages": [{"at": _NOW - 86400, "text": "Patch attached."}],
         "draft": None, "drafting": False, "edited": False, "draft_error": None,
         "stale": False, "replied_text": "Thanks, merged.", "first_at": _NOW - 86400,
         "last_at": _NOW - 80000, "open": {"kind": None}},
    ],
    "apps": [
        {"name": "HAI OS", "on": False, "draft": False, "installed": False, "messaging": False,
         "seen": 12, "last_at": _NOW - 60},
        {"name": "Thunderbird Mail", "on": True, "draft": False, "installed": True,
         "messaging": False, "seen": 4, "last_at": _NOW - 80000},
        {"name": "Signal", "on": True, "draft": True, "installed": True, "messaging": True,
         "seen": 9, "last_at": _NOW - 300},
    ],
    "people": ["Grace"],
    "draft_enabled": True,
}
INBOX_STATE = json.loads(json.dumps(INBOX_VIEW))
inbox_frames: list[dict] = []


def inbox_answer(message: dict) -> tuple[str, dict]:
    """The fake gateway's inbox.*: the request applied to INBOX_STATE, answered."""
    kind = message["type"]
    if kind != "inbox":
        inbox_frames.append(message)
    if kind == "inbox.open":
        return "inbox.opened", {"ok": True, "how": "desktop"}
    threads = {t["id"]: t for t in INBOX_STATE["threads"]}
    thread = threads.get(message.get("id"))
    if kind == "inbox.prefs":
        INBOX_STATE["apps"] = [
            {**a, **next((p for p in message["apps"] if p["name"] == a["name"]), {})}
            for a in INBOX_STATE["apps"]]
        INBOX_STATE["people"] = list(message["people"])
    elif kind == "inbox.draft" and thread:
        thread.update(draft=message["text"], edited=True)
    elif kind == "inbox.redraft" and thread:
        thread.update(drafting=True, draft=None)
    elif kind == "inbox.done" and thread:
        thread.update(state=message["how"], replied_text=message.get("text"))
    elif kind == "inbox.reopen" and thread:
        thread.update(state="waiting", replied_text=None)
    elif kind == "inbox.about":
        for t in INBOX_STATE["threads"]:
            if t["who"].lower() == str(message.get("who")).lower():
                t["about"] = " ".join(str(message.get("text")).split())
    elif kind != "inbox":
        return "inbox.read", {"error": f"no such thread {message.get('id')!r}"}
    INBOX_STATE["waiting"] = sum(t["state"] == "waiting" for t in INBOX_STATE["threads"])
    return "inbox.read", json.loads(json.dumps(INBOX_STATE))


def _ago(hours: float) -> str:
    return (datetime.now(UTC) - timedelta(hours=hours)).isoformat()


#: What the fake gateway answers {type:"morning"} with (morning.py's shape): two
#: offline inboxes with one message each since last night — three hours at most,
#: inside "since last night" at any hour — one older, and one account Thunderbird
#: does not keep offline, so the brief, both sections and the note all render.
MORNING_VIEW = {
    "owner": "Ada",
    "mail": {"profile": True, "accounts": [
        {"name": "ada@one.example", "offline": True, "synced": _ago(0), "messages": [
            {"from": "Grace", "subject": "Compiler notes", "date": _ago(1), "read": False},
            {"from": "Linus", "subject": "Old thread", "date": _ago(72), "read": False},
        ]},
        {"name": "ada@two.example", "offline": True, "synced": _ago(0), "messages": [
            {"from": "<b>Mallory</b>", "subject": "<img src=x onerror=alert(1)>",
             "date": _ago(3), "read": False,
             "body": "Dear Ada,\n<script>alert(1)</script><b>bold</b>",
             "mark": {"connector": "imap", "account": "ada@two.example", "uid": "41",
                      "uidvalidity": "7"}},
        ]},
        {"name": "ada@three.example", "offline": False, "synced": None, "messages": []},
        # Connected to the engine, whose login it refused.
        {"name": "ada@four.example", "source": "engine", "offline": False, "synced": None,
         "messages": []},
        # Connected and answering, at a provider whose calendar the page can add.
        {"name": "ada@gmx.example.net", "source": "engine", "offline": True,
         "synced": _ago(0), "messages": []},
    ], "calendar_domains": ["gmx.example.net"]},
    "today": {"events": [{"title": "Birthday", "all_day": True, "start": None, "end": None},
                         {"title": "<i>Standup</i>", "all_day": False,
                          "start": "09:00", "end": "09:15",
                          "details": {"description": "Notes <img src=x> end", "calendar": "Work",
                                      "response": "tentative"}}],
              "tasks": [{"text": "renew passport", "due": "2026-10-01", "overdue": True}],
              # The calendars HAI OS keeps: the fake gateway edits this list in place.
              "calendars": []},
    "weather": {"temp": 18, "sky": "drizzle", "high": 23, "low": 15, "rain": 100,
                "sunset": "19:07"},
    # prospects.read's shape: a model's markup and a hostile link prove both render inert.
    "prospects": {"pending": [
        {"id": "p1", "title": "<b>BruSec</b> meetup", "url": "https://brusec.example/",
         "date": "2026-10-20", "start": "19:00", "where": "Brussels", "cost": "free",
         "score": 9, "why": "<i>your</i> meetup", "status": "pending",
         "clash": "Dinner 18:30"},
        {"id": "p2", "title": "Serres Royales", "url": "javascript:alert(1)",
         "date": "2026-10-25", "score": 7, "status": "pending"}],
        "accepted": [{"id": "a1", "title": "Royal Palace", "url": "https://palace.example/",
                      "date": "2026-10-30", "status": "accepted"}]},
    "links": [{"label": "Instructions", "library": "instructions"},
              {"label": "Tasks", "href": "obsidian://open?vault=v&file=Focus%20point.md"}],
    # morning.py's `inbox`: the Inbox's waiting threads, as "Waiting on you" lists them.
    "inbox": {"waiting": 2, "threads": [
        {"id": 7, "app": "Signal", "who": "Grace", "since": _NOW - 3600,
         "preview": "Great, see you then <img src=x onerror=alert(1)>"},
        {"id": 8, "app": "Signal", "who": "Book club", "since": _NOW - 300,
         "preview": "Who brings the cake?"}]},
}
#: The answers the page sent the fake gateway ({type:"prospects.answer"}).
PROSPECT_ANSWERS: list[tuple[str, str]] = []

#: The Prospects page's canned answers (prospects_panel.py's shapes): a model's markup and a
#: hostile link prove both render inert; the edits the page sends land in PROSPECT_ASKS and
#: change PROSPECT_SOURCES the way the real files would.
PROSPECT_SOURCES = {
    "sources": [
        {"id": "s1aaaa11", "url": "https://agenda.example/events", "kind": "page", "for": "events",
         "tag": "HIGH", "last_checked": "2026-10-14", "last_new": 2, "total_new": 9, "error": None},
        {"id": "s2bbbb22", "url": "https://feed.example/rss", "kind": "rss", "for": "news",
         "tag": "MEDIUM", "last_checked": None, "last_new": 0, "total_new": 0,
         "error": "<b>boom</b>"}],
    "categories": {"music": {"reserved": 2, "threshold": 6}},
    "report": {"run": "2026-10-14", "scored": 5, "kept": 2, "added": 1,
               "sources": [{"id": "s1aaaa11", "url": "https://agenda.example/events",
                            "kind": "page", "outcome": "fetched", "error": None, "chunks": 3,
                            "candidates": 6, "new": 2}],
               "searches": [{"query": "jazz Brussels", "results": 8, "pages": 3, "candidates": 4}],
               "notes": ["search was capped at 10 queries"]}}
PROSPECT_LOG = {"total": 3, "events": [
    {"id": "e1", "title": "<b>Jazz</b> night", "url": "https://jazz.example/", "date": "2026-10-20",
     "start": "21:00", "end": "23:00", "where": "Brussels", "score": 9, "category": "music",
     "why": "<i>your</i> taste", "kept": True, "source": "https://agenda.example/events",
     "status": "pending", "upcoming": True, "clash": "Dinner 20:00"},
    {"id": "e2", "title": "Hostile", "url": "", "date": "2026-10-22", "start": "", "end": "",
     "where": "", "score": 6, "category": "tech", "why": "meh", "kept": True, "source": "",
     "status": "accepted", "upcoming": True},
    {"id": "e3", "title": "Low score", "url": "https://low.example/", "date": "2026-10-23",
     "start": "", "end": "", "where": "", "score": 2, "category": "", "why": "off topic",
     "kept": False, "source": "", "status": "", "upcoming": True}]}
#: prospects_panel.calendar's shape: a calendar event, a suggestion accepted into it, an empty day.
PROSPECT_CALENDAR = {"profile": True, "unreadable": ["Work <b>live</b>"], "days": [
    {"date": "2026-10-20", "events": [
        {"title": "<b>Dinner</b>", "all_day": False, "start": "18:30", "end": "20:00",
         "suggested": False, "details": {"location": "Rue <i>Haute</i> 1", "calendar": "Home"}},
        {"title": "Royal Palace", "all_day": False, "start": "19:00", "end": "21:00",
         "suggested": True, "url": "https://palace.example/", "clash": "Dinner 18:30"}]},
    {"date": "2026-10-21", "events": []},
    {"date": "2026-10-22", "events": [
        {"title": "Holiday", "all_day": True, "start": None, "end": None, "suggested": False}]}]}
PROSPECT_NEWS = {"total": 3, "feeds": [
    {"url": "https://feed.example/rss", "graded": 12, "kept": 2, "average": 5.5, "status": "kept"}],
    "items": [
    {"url": "https://n.example/a", "title": "<b>Big</b> story", "feed": "https://feed.example/rss",
     "published": "", "graded": "2026-10-14", "score": 9, "why": "<i>fits</i> you", "kept": True,
     "same_as": ""},
    {"url": "javascript:alert(1)", "title": "Again", "feed": "https://feed.example/rss",
     "published": "", "graded": "2026-10-14", "score": 6, "why": "same", "kept": False,
     "same_as": "Big story"},
    {"url": "https://n.example/old", "title": "Older", "feed": "https://feed.example/rss",
     "published": "", "graded": "2026-10-12", "score": 4, "why": "meh", "kept": False,
     "same_as": ""}]}
PROSPECT_NEWS["drawer"] = {"day": "2026-10-14", "today": True,
                           "items": PROSPECT_NEWS["items"][:2]}
PROSPECT_ASKS: list[dict] = []


#: What the fake gateway answers {type:"setup"} with: a box whose installer
#: What the fake gateway answers {type:"day"} with (day.py's shape), and the
#: texts the page asked it to save as journal entries.
DAY_VIEW = {
    "commits": [{"repo": "hai-os", "subjects": ["feat: one", "fix: two"],
                 "notes": ["why one", ""], "changed": {"files": 3, "added": 40, "removed": 2},
                 "cost": {"paid_usd": 0.25, "subscription_usd": 12.4, "local_tokens": 1500}},
                {"repo": "loci", "subjects": ["docs: three"], "notes": [""],
                 "changed": {"files": 1, "added": 5, "removed": 0}}],
    "activity": {"active_s": 3 * 3600 + 300, "apps": [["konsole", 7200], ["brave", 3600]],
                 "titles": [["konsole: hai-os", 5400]]},
    "runs": {"count": 1, "cost_usd": 0.25},
    "journal": {"on": True, "written": False, "text": ""},
}
JOURNAL_SAVES: list[str] = []
#: The saves it was asked for into an earlier day's note, whole ({text, base, date}).
PAST_JOURNAL_SAVES: list[dict] = []
#: The texts it asked to save as the day's objective, the morning's section.
OBJECTIVE_SAVES: list[str] = []
#: Today's note as the fake gateway keeps it ({type:"journal.read"}): what the page
#: saved into it, or what a leg typed there as the owner would in Obsidian.
TODAY_NOTE = {"journal": "", "objective": ""}
#: The order the page asked for its journal note and the morning in.
READ_ORDER: list[str] = []
#: The accounts the page asked the fake gateway to connect ({type:"mail.connect"}).
MAIL_CONNECTS: list[dict] = []
MAIL_DISMISSES: list[dict] = []
CALENDAR_ASKS: list[dict] = []
#: The messages the page asked the fake gateway to mark read ({type:"mail.seen"}).
MAIL_SEEN: list[dict] = []
#: What the fake gateway answers {type:"work"} with (brief.work's shape); loci has
#: no summary yet, so its newest subject stands in. Markup proves it renders as text.
WORK_VIEW = {"date": "2026-10-07", "overall": "Two repos <b>moved</b>.",
             "repos": {"hai-os": "One and two <img src=x> landed."}}
#: What the fake gateway answers {type:"memory.review"} with (facts.py's shape),
#: and the lists the page asked it to archive. One fact is markup, to prove it
#: renders as text.
MEMORY_VIEW = {
    "today": [
        {"text": "Prefers <b>dark</b> roast <img src=x onerror=alert(1)>", "chars": 52,
         "source": "auto", "trust": "auto", "action": "keep", "why": ""},
        {"text": "Dentist is tomorrow at nine", "chars": 27, "source": "auto",
         "trust": "auto", "action": "archive", "why": "reads as transient"},
    ],
    "total": 8, "chars": 412,
}
MEMORY_ARCHIVES: list[list[str]] = []
#: What the fake gateway answers {type:"proposals.list"} with (machine/proposals.py's shape):
#: an applied skill whose diff is long enough to collapse, a pending repo change, an applied page,
#: an applied skill made on another box (only Keep), a pending drafted skill (Approve and share), and a
#: pending skill offered from kit (no share: it is shared already). Markup in a title and a diff line proves
#: they render as text. `PROPOSAL_ACTS` is what the page sent.
SKILL_DIFF = "\n".join(
    ["--- a/skills/tea/SKILL.md", "+++ b/skills/tea/SKILL.md", "@@ -0,0 +1,50 @@"]
    + [f"+line {n} <img src=x onerror=alert(1)>" for n in range(48)] + ["-gone"])
PROPOSALS_VIEW = {"host": "box", "proposals": [
    {"id": "repo-20261012T180000-bbbbbbbb", "at": "2026-10-12T18:00:00Z", "host": "box",
     "kind": "repo", "state": "pending", "title": "Merge hai-coder/run-7",
     "why": "The coding lane finished a goal.", "diff": "@@ -1 +1 @@\n-old\n+new\n",
     "change": {"type": "branch"}},
    {"id": "skill-20261012T090000-aaaaaaaa", "at": "2026-10-12T09:00:00Z", "host": "box",
     "kind": "skill", "state": "applied", "title": "Skill <b>tea</b>",
     "why": "Learned from two runs.", "diff": SKILL_DIFF, "change": {"type": "files"},
     "review": {"junk": True, "text": "Fifty copies of one <i>line</i>, no instructions."}},
    {"id": "skill-20261012T080000-dddddddd", "at": "2026-10-12T08:00:00Z", "host": "otherbox",
     "kind": "skill", "state": "applied", "title": "Skill from the other box",
     "why": "Drafted there.", "diff": "+x\n", "change": {"type": "files"}},
    {"id": "page-20261012T100000-cccccccc", "at": "2026-10-12T10:00:00Z", "host": "box",
     "kind": "page", "state": "applied", "title": "A measured number",
     "why": "Learned.", "diff": "+n\n", "change": {"type": "page"}},
    {"id": "skill-20261012T190000-eeeeeeee", "at": "2026-10-12T19:00:00Z", "host": "box",
     "kind": "skill", "state": "pending", "title": "html-to-md",
     "why": "drafted for: convert HTML", "diff": "+steps\n", "change": {"type": "files"}},
    {"id": "skill-20261012T200000-ffffffff", "at": "2026-10-12T20:00:00Z", "host": "box",
     "kind": "skill", "state": "pending", "title": "pdf-tables", "source": "kit",
     "why": "shared through kit", "diff": "+rows\n", "change": {"type": "files"},
     "offered": "plugins/learned/skills/pdf-tables"},
]}
PROPOSAL_ACTS: list[tuple[str | None, str]] = []
PROPOSALS_ACTED: set[str | None] = set()
#: What the fake gateway answers {type:"brief"} with (brief.py's shape), per
#: part, and the asks it saw. Markup in every text proves they render as text.
BRIEF = {
    "dawn": {"part": "dawn", "date": "2000-01-01",
             "text": "Begin with <b>the gate</b>, then the mail.",
             "quote": {"text": "Dig <i>within</i>.", "author": "Ada <u>L.</u>",
                       "work": "Notes <s>1</s>"}},
    "dusk": {"part": "dusk", "date": "2000-01-01",
             "text": "The gate moved; <img src=x onerror=alert(1)> the mail did not."},
    "chats": {"part": "chats", "date": "2000-01-01",
              "text": "whatsapp chat 1: Bob asks you for <b>the invoice</b>."},
    "conduct": {"part": "conduct", "date": "2000-01-01",
                "text": "You left <b>Bob</b> waiting since 14:02."},
    "week": {"part": "week", "date": "2000-01-01",
             "text": "You spent the week on <b>the launch</b>."},
}
BRIEF_ASKS: list[dict] = []
#: The chat parts' ticks as sent ({type:"brief.switch"}).
BRIEF_SWITCHES: list[dict] = []
#: Earlier days (the arrows under the clock): the fake keeps something for yesterday only,
#: so the day before has nothing kept. `PAST_ASKS` is every request that named a date.
PAST_KINDS = {"morning": "morning.read", "day": "day.read", "brief": "brief.read",
              "work": "work.read", "memory.review": "memory.reviewed"}
PAST_ASKS: list[dict] = []
YESTERDAY = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
TWO_DAYS_AGO = (datetime.now() - timedelta(days=2)).strftime("%Y-%m-%d")
PAST_TEXT = "Yesterday <b>held</b> the gate."
PAST_NOTE = "Kept <i>that</i> night."


#: The week the fake hands a past day's Week button.
PAST_WEEK = "You spent that week on the past."
#: What a past day's chat buttons are handed: that morning's Needs you, that day's How you chatted.
PAST_CHATS = "Ana waited on you that morning."
PAST_CONDUCT = "You answered everyone that day."


def past_view(message: dict) -> dict:
    """The fake gateway's answer for a request carrying a `date` (gateway.py's past-day shapes)."""
    when, kept = message["date"], message["date"] == YESTERDAY
    kind = message["type"]
    if kind == "morning":
        return {**MORNING_VIEW, "date": when, "mail": {"profile": False, "accounts": []},
                "weather": None, "prospects": {"pending": [], "accepted": []},
                "today": {"events": [{"title": "Past standup", "all_day": True, "start": None,
                                      "end": None}] if kept else [], "tasks": []}}
    if kind == "day":
        return {**DAY_VIEW, "date": when, "journal": {"on": True, "written": kept,
                                                      "text": PAST_NOTE if kept else ""},
                "commits": [{"repo": "hai-os", "subjects": ["past: one"], "notes": [""],
                             "changed": {"files": 1, "added": 2, "removed": 0}}] if kept else [],
                "activity": None, "runs": {"count": 0, "cost_usd": 0}}
    if kind == "brief":
        if kept and message["part"] == "dusk":
            return {"part": "dusk", "date": when, "text": PAST_TEXT, "cached": True}
        if message["part"] == "week":
            return {"part": "week", "date": when, "text": PAST_WEEK, "cached": True}
        if kept and message["part"] in ("chats", "conduct"):
            return {"part": message["part"], "date": when, "chats": 12, "cached": True,
                    "text": PAST_CHATS if message["part"] == "chats" else PAST_CONDUCT}
        return {"part": message["part"], "date": when, "absent": True}
    if kind == "work":
        return {"date": when, "repos": {}, "overall": ""}
    return {**MEMORY_VIEW, "date": when, "today": []}
#: The texts the owner rewrote a part to ({type:"brief.edit"}), as sent.
BRIEF_EDITS: list[dict] = []

#: never finished (machine/install/setup_state.py's own shape). One blocking
#: step and one that is not, so the banner's two different treatments — a red
#: chip that raises it, and the model backend named with its own command —
#: are both on screen in the same run.
SETUP_VIEW = {
    "checked": "2026-09-16T09:00:00+00:00",
    "root": "/home/box/Documents/GitHub/hai-os",
    "launcher": "install",
    "done": False,
    "steps": [
        {"id": "repositories", "label": "checkouts", "ok": True, "missing": [],
         "detail": "8/8 in /home/box/Documents/GitHub/hai-os", "blocking": True, "fix": None},
        {"id": "tokens", "label": "tokens", "ok": False, "missing": ["cockpit"],
         "detail": "8/9 principals", "blocking": True, "fix": None},
        {"id": "engine", "label": "engine config", "ok": False,
         "missing": ["require_auth", "sandboxed"], "blocking": True, "fix": None,
         "detail": "14/16 keys — any local process can answer an approval",
         "options": [
             {"id": "require_auth", "table": "security",
              "why": "any local process can answer an approval",
              "lines": {"require_auth": "true"}},
             {"id": "sandboxed", "table": "security.approval_policy",
              "why": "the coder lane's sandboxed runs ask you about every call",
              "lines": {"sandboxed": '"destructive"'}},
         ]},
        {"id": "model", "label": "model backend", "ok": False, "missing": ["llama-server"],
         "detail": "no model behind the proxy", "blocking": False,
         "fix": "/home/box/Documents/GitHub/hai-os/machine/install/model-backend.sh"},
        # Mirrors setup_state._messages on a box that has not answered (D.76).
        {"id": "messages", "label": "messages", "ok": False, "missing": ["a choice"],
         "detail": "chat between HAI OS boxes is off until you choose", "blocking": False,
         "fix": None, "chosen": None,
         "options": [
             {"id": "off", "why": "no chat server on this box; nothing reachable"},
             {"id": "own", "why": "your box runs its own encrypted chat server (recommended)"},
             {"id": "friend", "why": "sign in to an account on a friend's box (not built yet)"},
         ]},
    ],
}

def own_view():
    """SETUP_VIEW on a box that chose its own server (setup_state._messages)."""
    answered = SETUP_OWN["other"] is not None
    step = {"id": "messages", "label": "messages", "ok": answered,
            "missing": [] if answered else ["an answer"],
            "detail": "your own chat server", "blocking": False, "fix": None,
            "chosen": None, "other": SETUP_OWN["other"],
            "options": SETUP_VIEW["steps"][-1]["options"]}
    return {**SETUP_VIEW, "steps": [*SETUP_VIEW["steps"][:-1], step]}


#: Set while the fake gateway leaves the morning's mail and texts unanswered,
#: so what a reload shows can only be the copy the page kept from before.
MORNING_HELD = threading.Event()

#: Set once the setup leg's installer tab has finished: the re-check the page
#: sends off that answers with a box whose every step is ok.
SETUP_FINISHED = threading.Event()
#: With SETUP_FINISHED: the companions step answered "none" while an app is absent.

# Every {type:"chat"} frame the fake gateway receives, in order — what the voice
# leg reads to prove stopping the microphone sent the transcript as a turn
# rather than leaving it in the compose box.
chat_frames: list[dict] = []
# Every {type:"chat.regenerate"} frame, for the regenerate leg.
regen_frames: list[dict] = []
#: What the fake gateway's /matrix socket says when Messages is off.
MATRIX_OFF_REASON = "Messages is not set up on this box."
#: What the fake /matrix socket answers `bridges.list` with: one connected, one that
#: needs the ban acknowledgement, one that cannot be connected, and one installed whose
#: bridge keeps stopping for want of its own key (gateway bridges.py shape).
BRIDGE_ROWS = [
    {"key": "signal", "name": "Signal", "risk": "low", "warning": "Linked like Signal Desktop.",
     "source": "https://signal.org/legal/", "note": "", "needs": "", "reason": "",
     "installable": True, "login_command": "login", "enabled": True, "bot": "@signalbot:box"},
    {"key": "discord", "name": "Discord", "risk": "high", "warning": "Accounts get banned.",
     "source": "https://discord.com/terms", "note": "", "needs": "", "reason": "",
     "installable": True, "login_command": "login", "enabled": False, "bot": "",
     "briefing": {
         "sees": "Discord would see automated activity on your user account.",
         "bans": "Discord's help article says automating a user account is against its rules "
                 "(https://support.discord.com/hc/en-us/articles/115002192352-Automated-user-accounts-self-bots).",
         "triggers": "Any automation of a user account.",
         "we_do": "The bridge listens only on this box and logs only warnings.",
         "stored": "The bridge keeps its database, bridge.db, in the bridges folder.",
         "if_wrong": "Run <b>hai-texting matrix bridges disable discord</b> on this box."}},
    {"key": "imessage", "name": "iMessage", "risk": "unavailable", "warning": "x",
     "source": "https://example.test", "note": "", "needs": "", "reason": "its bridge needs a Mac",
     "installable": False, "login_command": "login", "enabled": False, "bot": ""},
    {"key": "telegram", "name": "Telegram", "risk": "low", "warning": "Its client API.",
     "source": "https://core.telegram.org/api/terms", "note": "",
     "needs": "Telegram requires your own api_id and api_hash.", "reason": "",
     "installable": True, "login_command": "login", "enabled": True, "bot": "@telegrambot:box",
     "credentials": ["api_id", "api_hash"], "missing": ["api_id", "api_hash"],
     "broken": 'the bridge keeps stopping (Configuration error error="api_hash is required")'},
]


def gate_layout() -> dict:
    """What this check serves as `layout-default.json`: a frozen fixture.

    The legs grade layout mechanics on named pages and panels (the long Board,
    its text boxes, history on the Cockpit page), which the owner's own shipped
    arrangement no longer carries since 2026-10-12; tests/test_layout.py checks
    the real shipped file instead."""
    doc = json.loads((HERE / "fixtures" / "layout-gate.json").read_text())
    if not HAVE_PROSPECTS:
        # The fixture keeps its Prospects page; a box without the addon has no such panel.
        doc["pages"] = [p for p in doc["pages"] if p["id"] != "prospects"]
    return doc


# Phase 3's layout leg: a document the shipped layout-default.json's own
# pages/ids/rows, so every other assertion below (the five mode buttons, which
# surface lives on which page, a page's row-fit) still holds against it, but
# with two of the cockpit page's panels swapped — different from the default,
# and cheap to assert with a text read of their gs-x/gs-y attributes, which is
# the proof that this document rendered rather than the shipped file.
TEST_LAYOUT = gate_layout()
_cockpit_items = next(p for p in TEST_LAYOUT["pages"] if p["id"] == "cockpit")["items"]
_talk = next(i for i in _cockpit_items if i["surface"] == "talk")
_activity = next(i for i in _cockpit_items if i["surface"] == "activity")
_talk["x"], _activity["x"] = _activity["x"], _talk["x"]
# The fixture places every panel somewhere; the add picker's last group is the
# panels on no page, so one is taken off the Board (no leg reads it there) to
# give that group a member.
UNPLACED = "managed"
_board_items = next(p for p in TEST_LAYOUT["pages"] if p["id"] == "board")["items"]
_board_items.remove(next(i for i in _board_items if i["surface"] == UNPLACED))
assert not any(i["surface"] == UNPLACED for p in TEST_LAYOUT["pages"] for i in p["items"])
# A layout arranged before text boxes existed: its bands carry no words at all.
# Stripping them here is the owner's own stored file, and what the board must
# still read is the shipped document's words rather than five boxes saying
# "Text". Whichever band the shipped board carries words for, never a name
# written down here: the board's bands are renamed and rearranged as the
# dashboard changes (`band-running` was dropped from it), and a name in this
# file turns that into a StopIteration at import that takes the gate with it.
SHIPPED_BAND = next(
    i for i in next(p for p in gate_layout()["pages"] if p["id"] == "board")["items"]
    if i["surface"].startswith("band-") and i.get("title"))
BAND = SHIPPED_BAND["surface"]
_band = next(i for i in next(p for p in TEST_LAYOUT["pages"] if p["id"] == "board")["items"]
             if i["surface"] == BAND)
_band.pop("title", None)
_band.pop("subtitle", None)

# The cached-layout leg: what the fake answers {type:"layout"} with, and a gate
# it waits on first, so that leg can hold the answer back and grade what the
# page paints from its own copy in the meantime. Every other leg leaves both as
# they are here: TEST_LAYOUT, answered at once.
LAYOUT_ANSWER = [TEST_LAYOUT]
LAYOUT_GATE = threading.Event()
LAYOUT_GATE.set()
# The page_frames entry of each socket a layout answer went out on, once sent.
LAYOUT_SERVED: list[list[str]] = []
# Every typed frame each page connection sent, in order, one list per
# connection — the proof the layout is asked for before anything slower.
page_frames: list[list[str]] = []

# What the save leg sends, and the exact document `layout_frames` must show
# arrived: its own single page proves nothing along the way silently dropped
# or reshaped it.
SAVE_TEST_DOC = {
    "version": 1, "columns": 12,
    "pages": [{"id": "saved", "title": "Saved", "rows": 4, "cellHeight": 38,
               "items": [{"surface": "system", "x": 0, "y": 0, "w": 4, "h": 4}]}],
}

# A scripted reply for the compose box: the same {id, choices:[{delta,
# finish_reason}]} shape sources.chat_frames yields off the real SSE wire, fed
# straight to the real Translator.chat_start/chat_chunk — no upstream needed
# to grade what the page does with it.
CHAT_REPLY_ID = "chatcmpl-selftest"
CHAT_REPLY_FRAMES = [
    {"id": CHAT_REPLY_ID, "choices": [{"delta": {"role": "assistant"}, "finish_reason": None}]},
    # The bold opens in one delta and closes in the next: the bubble is redrawn from the whole reply.
    {"id": CHAT_REPLY_ID, "choices": [{"delta": {"content": "hai says **hi"}, "finish_reason": None}]},
    {"id": CHAT_REPLY_ID, "choices": [{"delta": {"content": " back**."}, "finish_reason": None}]},
    {"id": CHAT_REPLY_ID, "choices": [{"delta": {}, "finish_reason": "stop"}]},
]
# The tool call a Talk turn makes, in the `/v1/agents/events` shape the engine's
# chat agent publishes it in (recorded live 2026-11-03: agent "orchestrator").
TOOL_CALL_START_BUS = {"type": "tool_call_start", "data": {
    "agent": "orchestrator", "tool": "research",
    "arguments": {"question": "hello hai", "depth": "extended"}}}
TOOL_CALL_END_BUS = {"type": "tool_call_end", "data": {
    "agent": "orchestrator", "tool": "research", "success": True,
    "result": "Researching 'hello hai' in the places it matches."}}
#: Set by the reload leg: the next connection attaches in the middle of a Talk turn.
MID_TURN: list[bool] = []
# A page reloaded after Stop: the gateway's truth has the reply closed as stopped.
STOPPED_TURN: list[bool] = []


def reasoning(delta: str, exchange: int = 7) -> dict:
    return {"type": "chat_reasoning", "data": {"exchange": exchange, "delta": delta}}


# Every node of the Talk thread in order: a bubble's role, or a tool row's name and state.
def researching_frame(on: bool) -> bytes:
    return json.dumps(Translator("thread-selftest").flag("researching", on)[0]).encode()


# The answer buttons (compose.js) are controls, not thread: the regenerate leg grades them.
TALK_THREAD = """[...document.querySelectorAll('#transcript > :not(.msg-actions)')].map(n =>
  n.classList.contains('msg-tool')
    ? {tool: n.querySelector('.msg-tool-name').textContent,
       args: n.querySelector('.msg-tool-args').textContent,
       state: n.querySelector('.msg-tool-state').textContent,
       result: n.querySelector('.msg-tool-result').textContent,
       open: n.open}
    : n.classList.contains('msg-said') ? {said: n.textContent}
    : {role: n.classList.contains('msg-user') ? 'user' : 'assistant',
       note: n.classList.contains('msg-note'),
       stopped: n.classList.contains('stopped'), text: n.textContent})"""


# -- the stdlib WebSocket wire ----------------------------------------------


def card_png(width: int = 64, height: int = 36) -> bytes:
    """A 64x36 solid PNG: a card's picture that really decodes, so naturalWidth tells loaded from broken.
    An addon's illustration is served 32x18, so the width also tells which picture a view chose."""
    import struct
    import zlib

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    rows = b"".join(b"\x00" + b"\x20\x90\xb0" * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def send_frame(sock: socket.socket, payload: bytes, *, mask: bool, opcode: int = 0x1) -> None:
    header = bytearray([0x80 | opcode])
    flag = 0x80 if mask else 0
    n = len(payload)
    if n < 126:
        header.append(flag | n)
    elif n < 65536:
        header.append(flag | 126)
        header += struct.pack("!H", n)
    else:
        header.append(flag | 127)
        header += struct.pack("!Q", n)
    if mask:
        key = os.urandom(4)
        header += key
        payload = bytes(b ^ key[i % 4] for i, b in enumerate(payload))
    sock.sendall(bytes(header) + payload)


def recv_frame(stream) -> tuple[int, bytes] | None:
    """One message: Chromium splits a large send (the shared blueprint, ~130 KB) into continuation
    frames, which are joined here; a control frame between them is not expected."""
    first = None
    data = b""
    while True:
        head = stream.read(2)
        if len(head) < 2:
            return None
        opcode = head[0] & 0x0F
        masked = head[1] & 0x80
        n = head[1] & 0x7F
        if n == 126:
            n = struct.unpack("!H", stream.read(2))[0]
        elif n == 127:
            n = struct.unpack("!Q", stream.read(8))[0]
        key = stream.read(4) if masked else b""
        part = stream.read(n)
        if masked:
            part = bytes(b ^ key[i % 4] for i, b in enumerate(part))
        data += part
        if first is None:
            first = opcode
        if head[0] & 0x80:
            return first, data


def accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()


# -- the fake OpenJarvis + static root --------------------------------------


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    static = {
        "/": "index.html", "/index.html": "index.html",
        "/app.js": "app.js", "/gateway.js": "gateway.js",
        "/style.css": "style.css", "/modes.js": "modes.js",
        "/layout.js": "layout.js", "/layout-default.json": "layout-default.json",
        "/edit.js": "edit.js", "/keyboard.js": "keyboard.js",
        "/snapshot.js": "snapshot.js", "/terminal.js": "terminal.js", "/tip.js": "tip.js",
        "/bench.png": "bench.png",
        # xterm is vendored rather than fetched: the page has no build step and
        # no network, and a terminal that only renders online is not a terminal.
        "/vendor/xterm.js": "vendor/xterm.js", "/vendor/xterm.css": "vendor/xterm.css",
        "/vendor/xterm-addon-fit.js": "vendor/xterm-addon-fit.js",
        "/vendor/gridstack-all.js": "vendor/gridstack-all.js",
        "/vendor/gridstack.min.css": "vendor/gridstack.min.css",
        "/data/doctor.json": "fixtures/doctor-last.json",
        "/data/snapshot-gate.json": "fixtures/snapshot-gate.json",
        "/fixtures/gate-mono.ttf": "fixtures/DejaVuSansMono.ttf",
        "/a2ui-catalog.json": "a2ui-catalog.json",
        # The avatar body is embedded from the sibling avatar/ dir (BODY-PLAN.md),
        # reached in production through the cockpit/avatar symlink; served here by
        # path since this handler is a fixed whitelist, not a directory walk.
        "/avatar/body.js": "../avatar/body.js",
        "/avatar/state.js": "../avatar/state.js",
        "/avatar/mic.js": "../avatar/mic.js",
        "/reader.js": "reader.js",
        "/docpage.js": "docpage.js",
        "/docpage.css": "docpage.css",
        "/share.js": "share.js",
        "/blueprint.js": "blueprint.js",
        "/blueprint.css": "blueprint.css",
        "/research.js": "research.js",
        "/overlay.js": "overlay.js",
        "/addons.js": "addons.js",
        "/marketplace.js": "marketplace.js",
        "/tour.js": "tour.js",
        "/tour-steps.js": "tour-steps.js",
        "/tour.css": "tour.css",
        "/companions.js": "companions.js",
        "/seam.js": "seam.js",
        "/drawer.js": "drawer.js",
        "/drawer.css": "drawer.css",
        "/talk.js": "talk.js",
        "/jobs.js": "jobs.js",
        "/model-select.js": "model-select.js",
        "/gate.js": "gate.js",
        "/coder.js": "coder.js",
        "/calendars.js": "calendars.js",
        "/morning.js": "morning.js",
        "/morning.css": "morning.css",
        "/proposals.js": "proposals.js",
        "/proposals.css": "proposals.css",
        "/inbox.js": "inbox.js",
        "/inbox.css": "inbox.css",
        "/header.js": "header.js",
        "/microphone.js": "microphone.js",
        "/a2ui.js": "a2ui.js",
        "/senses.js": "senses.js",
        "/stream.js": "stream.js",
        "/approvals.js": "approvals.js",
        "/tailnet.js": "tailnet.js",
        "/sharing.js": "sharing.js",
        "/clearance.js": "clearance.js",
        "/library.js": "library.js",
        "/history.js": "history.js",
        "/setup.js": "setup.js",
        "/health.js": "health.js",
        "/replay.js": "replay.js",
        "/trust.js": "trust.js",
        "/ledger.js": "ledger.js",
        "/answering.js": "answering.js",
        "/compose.js": "compose.js",
        "/dock.js": "dock.js",
        "/wire.js": "wire.js",
        "/model.js": "model.js",
    }
    types = {".html": "text/html", ".js": "text/javascript",
             ".mjs": "text/javascript",
             ".css": "text/css", ".json": "application/json",
             ".wasm": "application/wasm", ".ttf": "font/ttf",
             ".png": "image/png"}

    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:
        path = self.path.split("?")[0]
        if path == "/ws":
            return self.websocket()
        # terminal.js builds its own GATEWAY from the same ?gw= the page was
        # opened with (here "ws://127.0.0.1:{PORT}/ws") plus "/terminal" —
        # a different path from the main socket above, not a second query
        # param, so it has to be routed here rather than reusing websocket().
        if path == "/ws/terminal":
            return self.terminal_websocket()
        if path == "/ws/matrix":
            return self.matrix_websocket()
        if path in RELAYED:
            # The global hotkey, faithfully: something outside the page asks the
            # gateway to toggle the microphone, and the page learns of it as an
            # event rather than as a key it could have seen. Written straight to
            # the page's own socket from this request's thread, which is safe
            # only because that socket's own loop is parked on a read whenever
            # this is called.
            # ponytail: no write lock on the fake's socket; add one if this ever
            # has to fire while the page is mid-exchange.
            if PAGE_SOCKET[0] is None:
                return self.send_error(409)
            send_frame(PAGE_SOCKET[0], json.dumps(RELAYED[path]).encode(), mask=False)
            self.send_response(204)
            self.end_headers()
            return None
        if path == "/a2ui-catalog.json":
            # Deliberate reorder: the a2ui.page CUSTOM frame goes out over the
            # socket right after connect, well under this delay, so the page
            # always arrives before the catalog does — the race loadCatalog()
            # must survive, made to fire every run instead of by luck.
            time.sleep(1.5)
        if path == "/addons/panels.json":
            PANELS_ASKED[0] += 1
            return self.addon(json.dumps([*([PROSPECTS_PANEL] if HAVE_PROSPECTS else []),
                                          *([MESSAGES_PANEL] if HAVE_MESSAGES and MESSAGES_SERVED[0]
                                            else [])]).encode(), "application/json")
        if path in ("/addons/alpha/shot.png", "/addons/beta/shot.png", "/companion-images/obsidian.png"):
            return self.addon(card_png(), "image/png")
        if path in ("/addon-art/alpha.webp", "/addon-art/beta.webp"):
            return self.addon(card_png(32, 18), "image/png")
        if path.startswith("/addons/messages/") and HAVE_MESSAGES and MESSAGES_SERVED[0] \
                and path.rsplit("/", 1)[1] in MESSAGES_FILES:
            file = path.rsplit("/", 1)[1]
            return self.addon((MESSAGES / "cockpit" / file).read_bytes(),
                              self.types[Path(file).suffix])
        if path.startswith("/addons/prospects/") and HAVE_PROSPECTS \
                and path.rsplit("/", 1)[1] in PROSPECTS_FILES:
            file = path.rsplit("/", 1)[1]
            return self.addon((PROSPECTS / "cockpit" / file).read_bytes(),
                              self.types[Path(file).suffix])
        name = self.static.get(path)
        if path == "/name.js":  # the real server's answer, from the one NAME file
            name, body = "name.js", name_module()
        elif name is None:
            return self.send_error(404)
        else:
            body = (json.dumps(gate_layout()).encode() if path == "/layout-default.json"
                    else (HERE / name).read_bytes())
        self.send_response(200)
        self.send_header("Content-Type", self.types[Path(name).suffix])
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def addon(self, body: bytes, kind: str) -> None:
        # The real server wants the token; addons.js reads it before app.js has stored the
        # ?token= this gate loads with, so a first load sends none: only a wrong one is refused.
        if self.headers.get("x-hai-token") not in (None, "", "selftest"):
            return self.send_error(401)
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        # The approvals REST the gateway answers on: /v1/approvals/{id}/approve|deny.
        parts = self.path.strip("/").split("/")
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        if len(parts) == 4 and parts[:2] == ["v1", "approvals"] and parts[3] in ("approve", "deny"):
            posted.append(self.path)
            body = json.dumps({"status": parts[3], "id": parts[2]}).encode()
            self.send_response(200)
        else:
            body = b"{}"
            self.send_response(404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def websocket(self) -> None:
        self.wfile.write(
            b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            b"Sec-WebSocket-Accept: " + accept_key(self.headers["Sec-WebSocket-Key"]).encode()
            + b"\r\n\r\n"
        )
        self.wfile.flush()
        # Entry and socket are published together, so the newest entry is the
        # newest socket's: a check that drops PAGE_SOCKET[0] knows whose frames to read.
        seen: list[str] = []
        page_frames.append(seen)
        PAGE_SOCKET[0] = self.connection
        translator = Translator("thread-selftest")
        state = SurfaceState()
        # A page reloaded mid-turn: the gateway's truth has a reply open and two tools
        # on it, one done and one running, and the feed still holds their events.
        replayed: list[dict] = []
        if MID_TURN:
            for ev in [event(AG.TEXT_MESSAGE_START, translator.session_id,
                             messageId="reply-open", role="assistant"),
                       *translator.bus(TOOL_CALL_START_BUS), *translator.bus(TOOL_CALL_END_BUS),
                       *translator.bus(TOOL_CALL_START_BUS),
                       *translator.bus(reasoning("the page reloads ")),
                       *translator.flag("chat_turn", True)]:
                state.apply(ev)
            replayed = [{**ev, "replay": True} for ev in state.feed]
        if STOPPED_TURN:
            for ev in [event(AG.TEXT_MESSAGE_START, translator.session_id,
                             messageId="reply-stopped", role="assistant"),
                       *translator.bus(TOOL_CALL_START_BUS),
                       event(AG.CUSTOM, translator.session_id, name="talk.stopped",
                             value={"id": "reply-stopped"}),
                       event(AG.TEXT_MESSAGE_END, translator.session_id,
                             messageId="reply-stopped"),
                       event(AG.CUSTOM, translator.session_id, name="talk.note",
                             value={"text": "Research failed: timed out"})]:
                state.apply(ev)
        out = state.snapshot(translator.session_id) + replayed
        if MID_TURN:
            # Before FRAMES: any tool they start closes the row being written.
            out.extend(translator.bus(reasoning("in mid thought")))
        for name, data in FRAMES:
            out.extend(translator.named(name, data))
        # PAGE_FORMAT.md: the data model arrives as an ordinary STATE_DELTA (the
        # same wire every other surface's live values already use), the page
        # structure as its own CUSTOM event — two pieces, sent independently,
        # never touching each other's turf.
        out.append(event(AG.STATE_DELTA, translator.session_id,
                          delta=[{"op": "replace", "path": "/page_data", "value": PAGE_DATA}]))
        out.extend(translator.named("a2ui_page", {"page": PAGE_FIXTURE}))
        if MID_TURN:
            # What the turn does after the attach: the running tool ends, a new one starts.
            out.extend(translator.bus(TOOL_CALL_END_BUS) + translator.bus(TOOL_CALL_START_BUS))
            out.extend(translator.bus(reasoning("a new step", 8)))
        for ev in out:
            send_frame(self.connection, json.dumps(ev).encode(), mask=False)
        # R8: a fake stand-in for the gateway's session log — one session, the
        # exact sequence just sent, so the replay panel has something real to load.
        session_log = {translator.session_id: out}
        while True:
            frame = recv_frame(self.rfile)
            if frame is None or frame[0] == 0x8:
                return
            if frame[0] == 0x9:
                send_frame(self.connection, frame[1], mask=False, opcode=0xA)
                continue
            try:
                message = json.loads(frame[1])
            except ValueError:
                continue
            if message.get("type"):
                seen.append(message["type"])
            if message.get("type") in ("chat.regenerate", "voice.say"):
                regen_frames.append(message)
                continue
            if message.get("type") == "chat.stop":
                # Mirrors Gateway._close_stopped on the reply the reload left open.
                for ev in [event(AG.CUSTOM, translator.session_id, name="talk.stopped",
                                 value={"id": "reply-open"}),
                           event(AG.TEXT_MESSAGE_END, translator.session_id,
                                 messageId="reply-open"),
                           *translator.flag("chat_turn", False)]:
                    send_frame(self.connection, json.dumps(ev).encode(), mask=False)
                continue
            if message.get("type") == "chat":
                chat_frames.append(message)
                if STOPPED_TURN:
                    continue
                # Mirrors Gateway.run_chat: the user's own turn goes out first,
                # as its own TEXT_MESSAGE_START/CONTENT/END, then chat_start on
                # the first reply frame, then every frame through chat_chunk.
                incoming = message.get("messages") or []
                if incoming:
                    text = str(incoming[-1].get("content", ""))
                    message_id = f"user-{uuid.uuid4().hex[:12]}"
                    for ev in [
                        event(AG.TEXT_MESSAGE_START, translator.session_id,
                              messageId=message_id, role="user"),
                        event(AG.TEXT_MESSAGE_CONTENT, translator.session_id,
                              messageId=message_id, delta=text),
                        event(AG.TEXT_MESSAGE_END, translator.session_id, messageId=message_id),
                    ]:
                        send_frame(self.connection, json.dumps(ev).encode(), mask=False)
                for i, frame in enumerate(CHAT_REPLY_FRAMES):
                    if i == 0:
                        for ev in translator.chat_start(str(frame["id"])):
                            send_frame(self.connection, json.dumps(ev).encode(), mask=False)
                    for ev in translator.chat_chunk(frame):
                        send_frame(self.connection, json.dumps(ev).encode(), mask=False)
                    if i == 0:
                        # As live: the reply bubble is open, then the agent's tools
                        # arrive off the engine's bus on its own thread, no run id.
                        for ev in (translator.bus(TOOL_CALL_START_BUS)
                                   + translator.bus(TOOL_CALL_END_BUS)):
                            send_frame(self.connection, json.dumps(ev).encode(), mask=False)
                # PAGE_FORMAT.md's other half of the gate: a whole-page rewrite,
                # sent once the valid page's round-trip has already been graded,
                # fumbled the way a small model sometimes will.
                for ev in translator.named("a2ui_page", {"page": BROKEN_PAGE_FIXTURE}):
                    send_frame(self.connection, json.dumps(ev).encode(), mask=False)
                continue
            if message.get("type") == "sessions":
                reply = {"type": "CUSTOM", "name": "session.list",
                         "value": {"sessions": list(session_log)}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "replay":
                session_id = message.get("sessionId")
                reply = {"type": "CUSTOM", "name": "session.replay",
                         "value": {"sessionId": session_id,
                                   "events": session_log.get(session_id, [])}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "voice":
                # The header-button leg reads this list directly rather than off
                # anything drawn on the page — but the page's *own* display of a
                # recording is graded too, so this answers the way the real
                # gateway does (surface/voice.py): the growing hypothesis
                # while the chunks are still arriving, the accurate transcript
                # at the end frame.
                first_chunk = "chunk" in message and not any(
                    f.get("chunk") for f in voice_frames)
                voice_frames.append(message)
                if first_chunk:
                    name, text = "voice.partial", VOICE_PARTIAL
                elif message.get("end"):
                    name, text = "voice.transcript", VOICE_FINAL
                else:
                    continue
                send_frame(self.connection,
                           json.dumps({"type": "CUSTOM", "name": name,
                                       "value": {"text": text}}).encode(),
                           mask=False)
                continue
            if message.get("type") == "layout":
                LAYOUT_GATE.wait(20)
                reply = {"type": "CUSTOM", "name": "layout.read",
                         "value": {"layout": LAYOUT_ANSWER[0]}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                LAYOUT_SERVED.append(seen)
                continue
            if message.get("type") in ("inbox", "inbox.prefs", "inbox.draft", "inbox.redraft",
                                       "inbox.done", "inbox.reopen", "inbox.open", "inbox.about"):
                name, value = inbox_answer(message)
                reply = {"type": "CUSTOM", "name": name, "value": value}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") in ("models", "model.select", "brief.model", "coding.run",
                                       "subscription.limit", "chat.mode", "thinking.set",
                                       "voice.set", "voice.stt", "tools.set", "wake.set"):
                if message["type"] != "models":
                    model_frames.append(message)
                if message["type"] == "model.select" and message["model"].startswith("local:"):
                    MODELS_VIEW["gguf"] = message["model"]
                if message["type"] == "model.select" and message["model"] == "sharing":
                    pass  # the gateway flips the switch and keeps the pick (gateway.select_model)
                elif message["type"] == "model.select":
                    MODELS_VIEW["choices"]["header"]["selected"] = message["model"]
                    # The gateway's rule: a GGUF runs both ways, anything else completes only.
                    both = message["model"].startswith("local:")
                    MODELS_VIEW["chat"]["modes"] = (
                        ["agent", "completion"] if both else ["completion"])
                    if not both:
                        MODELS_VIEW["chat"]["mode"] = "completion"
                if (message["type"] == "chat.mode"
                        and message["mode"] in MODELS_VIEW["chat"]["modes"]):
                    MODELS_VIEW["chat"]["mode"] = message["mode"]
                if message["type"] == "thinking.set":
                    MODELS_VIEW["thinking"][message["lane"]] = message["on"]
                if message["type"] == "voice.set":
                    MODELS_VIEW["voice"]["on"] = message["on"]
                if message["type"] == "tools.set":
                    MODELS_VIEW["tools"]["off"] = message["off"]
                if message["type"] == "wake.set" and "phrase" in message:
                    MODELS_VIEW["voice"]["wake_phrase"] = message["phrase"].strip().lower()
                if message["type"] == "voice.stt":
                    MODELS_VIEW["voice"]["stt"] = message["on"]
                    stt_row = next(o for o in _HEADER_OPTS if o["id"] == "stt")
                    stt_row["on"] = message["on"]
                if message["type"] == "brief.model":
                    MODELS_VIEW["choices"]["morning"]["selected"] = message["model"]
                view = json.loads(json.dumps(MODELS_VIEW))
                name, value = "models.list", view
                if message["type"] == "coding.run":
                    name, value = "coding.error", {"error": "the fake lane runs nothing"}
                if message["type"] == "subscription.limit":
                    name, value = "subscription.saved", {"limit_percent": message.get("percent")}
                reply = {"type": "CUSTOM", "name": name, "value": value}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") in ("jobs", "jobs.save", "jobs.stop", "jobs.start",
                                       "jobs.add", "jobs.remove"):
                if message["type"] == "jobs.add":
                    jobs_frames.append(message)
                    job = message.get("job") or {}
                    if job.get("command") or job.get("prompt"):
                        jobs_added[job["id"]] = {
                            "id": job["id"], "trigger": "idle", "enabled": True,
                            "gates": job.get("gates", []), "min_interval": job.get("min_interval", ""),
                            "start": job.get("start", ""), "priority": 0, "status": None,
                            "at": None, "ran_at": None, "description": job.get("description", ""),
                            "own": {"kind": "command" if job.get("command") else "prompt",
                                    "command": job.get("command", ""), "prompt": job.get("prompt", ""),
                                    "workdir": job.get("workdir", ""), "edits": bool(job.get("edits"))}}
                if message["type"] == "jobs.remove":
                    jobs_frames.append(message)
                    jobs_added.pop(message.get("job"), None)
                view = json.loads(json.dumps(JOBS_VIEW))
                view["jobs"] += [json.loads(json.dumps(j)) for j in jobs_added.values()]
                if message["type"] == "jobs" and jobs_answered:
                    view = json.loads(json.dumps(jobs_answered[-1]))
                name = "jobs.saved" if message["type"] in ("jobs.add", "jobs.remove") else "jobs.read"
                if message["type"] in ("jobs.stop", "jobs.start"):
                    jobs_frames.append(message)
                    name = "jobs.saved"
                if message["type"] == "jobs.save":
                    jobs_frames.append(message)
                    change = message.get("change") or {}
                    # jobs.py's order: first in the list gets the highest rank.
                    for rank, job_id in zip(range(len(change.get("order", [])), 0, -1),
                                            change.get("order", []), strict=True):
                        for job in view["jobs"]:
                            if job["id"] == job_id:
                                job["priority"] = rank
                    for job in view["jobs"]:
                        if job["id"] != change.get("job"):
                            continue
                        if "enabled" in change:
                            job["enabled"] = change["enabled"]
                        if "priority" in change:
                            job["priority"] = change["priority"]
                        if "start" in change:
                            job["start"] = change["start"]
                        if "model" in change:
                            job["model"] = change["model"]
                    for timer in view["timers"]:
                        if timer["id"] == change.get("job"):
                            timer.update({k: change[k] for k in ("enabled", "every") if k in change})
                    # jobs.py answers in running order, so the page must take the
                    # order it is given rather than the one it drew before.
                    view["jobs"].sort(key=lambda job: -job["priority"])
                    name = "jobs.saved"
                if message["type"] != "jobs":
                    jobs_answered[:] = [view]
                reply = {"type": "CUSTOM", "name": name, "value": view}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") in ("policy", "policy.bar", "policy.rule"):
                if message["type"] == "policy.bar":
                    policy_frames.append(message)
                    POLICY_VIEW["bars"][message["context"]] = message["bar"]
                elif message["type"] == "policy.rule":
                    policy_frames.append(message)
                value = POLICY_VIEW
                if message["type"] == "policy" and POLICY_DOWN["left"]:
                    POLICY_DOWN["left"] -= 1
                    value = {"error": "All connection attempts failed"}
                reply = {"type": "CUSTOM", "name": "policy.read", "value": value}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "setup.messages":
                # Gateway.choose_messages: stored, then the check re-read.
                setup_messages_frames.append(message)
                reply = {"type": "CUSTOM", "name": "setup.read",
                         "value": {**SETUP_VIEW, "chosen": message.get("choice")}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "addons":
                # Like marketplace.read: the rows and where the background runs stand.
                reply = {"type": "CUSTOM", "name": "addons.read", "value": {"addons": current_rows(), **(
                    {"run": {"addons": {"state": "idle", "error": None}, "companions": app_run_value()}}
                    if APP_RUN["state"] == "running" else {})}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "addons.run":
                RUN_ASKS.append(message)
                if message.get("kind") == "companions":
                    app_poll()
                    state = "idle"
                else:
                    BETA["polls"] += 1
                    state = "done" if BETA["polls"] >= 3 else "running"
                companions = app_run_value()
                if message.get("log") and message.get("kind") == "companions":
                    companions["log"] = "$ companions.sh --only obsidian\nobsidian: checksum mismatch\n"
                value = {"run": {"addons": {"state": state, "error": None,
                                            **({"log": "$ clone\n$ apply\nbeta radar: units linked\n"} if message.get("log") else {})},
                                 "companions": companions}}
                reply = {"type": "CUSTOM", "name": "addons.run", "value": value}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "addons.doc":
                DOC_ASKS.append(message)
                # Each addon's own page, named after it: a page for the wrong addon then shows as the wrong name.
                name = next((r["name"] for r in current_rows() if r["id"] == message.get("id")), message.get("id"))
                reply = {"type": "CUSTOM", "name": "library.file",
                         "value": {"id": f"addon:{message.get('id')}", "title": name, "path": f"{name} documentation",
                                   "kind": "markdown", "editable": False,
                                   "text": f"# {name}\n\nThe {name} page says how to use it."}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "tour.say":
                TOUR_FRAMES.append(message)
                continue
            if message.get("type") == "tour.state":
                TOUR_STATES.append(message)
                if message.get("done") is True:
                    TOUR_DONE[0] = True
                reply = {"type": "CUSTOM", "name": "tour.state", "value": {"done": TOUR_DONE[0]}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "addons.change":
                addons_change_frames.append(message)
                # A dismiss succeeds; a switch is refused, so the card's refusal line is exercised
                # without the apply terminal a real success starts.
                if message.get("action") != "dismiss" and message.get("ids") == ["beta"]:
                    # A success: stored, the rows re-read, and the apply running in the background (no terminal).
                    BETA.update(on=message.get("action") == "enable", polls=0)
                    value = {"addons": current_rows(), "changed": True,
                             "run": {"addons": {"state": "running", "error": None},
                                     "companions": {"state": "idle", "error": None}}}
                else:
                    value = ({"addons": current_rows(), "dismissed": message.get("ids")}
                             if message.get("action") == "dismiss"
                             else {"addons": current_rows(), "error": "alpha: no addon.toml in /box/hai-alpha"})
                reply = {"type": "CUSTOM", "name": "addons.read", "value": value}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "companions.install":
                # marketplace.py's install: a known id only, queued on the companions run, answered with the runs.
                APP_INSTALLS.append(message)
                if not APP_ROWS or any(r["id"] == message.get("id") for r in APP_ROWS):
                    APP_RUN["failed"].pop(message["id"], None)
                    if APP_RUN["state"] != "running":
                        APP_RUN.update(state="running", error=None, step=0, queue=[])
                    if all(a != message["id"] for a, _ in APP_RUN["queue"]):
                        APP_RUN["queue"].append((message["id"], message.get("update") is True))
                reply = {"type": "CUSTOM", "name": "addons.run",
                         "value": {"run": {"addons": {"state": "idle", "error": None}, "companions": app_run_value()}}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "setup.companions":
                setup_companions_frames.append(message)
                ids = message.get("ids") or []
                if ids:
                    APP_RUN.update(state="running", error=None, step=0, queue=[(i, False) for i in ids])
                # The card is told what was chosen (it follows the run); the Marketplace asked for `background`.
                view = {**SETUP_VIEW, **({"companions_chosen": ids} if message.get("background") is not True else {})}
                reply = {"type": "CUSTOM", "name": "setup.read", "value": view}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "setup.other":
                setup_other_frames.append(message)
                SETUP_OWN["other"] = message.get("choice") == "yes"
                reply = {"type": "CUSTOM", "name": "setup.read", "value": own_view()}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "setup.apply":
                setup_apply_frames.append(message)
                applied = {"applied": message.get("keys"), "gateway": "restarting"}
                reply = {"type": "CUSTOM", "name": "setup.read",
                         "value": {**SETUP_VIEW, "applied": applied}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "dial":
                # Gateway.turn_dial, then the budget republish behind it. Partner
                # stands for an engine older than the sandboxed context; any other
                # click is a clean one.
                dial_frames.append(message)
                value = {"dial": message.get("dial")}
                if message.get("dial") == "partner":
                    value["error"] = ("partner set, but the engine kept its bar for "
                                      "sandboxed (engine answered 422)")
                reply = {"type": "CUSTOM", "name": "dial.saved", "value": value}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                for ev in translator.named(*next(f for f in FRAMES if f[0] == "budget")):
                    send_frame(self.connection, json.dumps(ev).encode(), mask=False)
                continue
            if message.get("type") == "shutdown.schedule":
                shutdown_schedule.update(at=message.get("at"), wake=message.get("wake"))
                message = {"type": "shutdown"}
            if message.get("type") in ("shutdown", "shutdown.arm", "shutdown.cancel"):
                # Mirrors shutdown.Watch.status: armed, one tab still working.
                if message["type"] != "shutdown":
                    shutdown_frames.append(message)
                armed = bool(shutdown_frames) and shutdown_frames[-1]["type"] == "shutdown.arm"
                value = ({"armed": True, "minutes": 5, "busy": [SHUTDOWN_BUSY],
                          "seconds_left": None} if armed else {"armed": False, "minutes": 5})
                value.update({k: v for k, v in shutdown_schedule.items() if v})
                reply = {"type": "CUSTOM", "name": "shutdown.read", "value": value}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if str(message.get("type", "")).startswith("clearance"):
                kind = message["type"]
                extra = {}
                if kind != "clearance":
                    clearance_frames.append(message)
                if kind == "clearance.set":
                    CLEARANCE_ROWS[message["model"]].update(kinds=message["kinds"], source="yours")
                elif kind == "clearance.reset":
                    CLEARANCE_ROWS[message["model"]].update(kinds=list(_NO_CODE), source="default")
                elif kind == "clearance.remove" and CLEARANCE_ROWS[message["model"]]["loaded"]:
                    extra = {"error": f"tiiny did not remove {message['model']}: it is running"}
                elif kind == "clearance.remove":
                    gone = CLEARANCE_ROWS.pop(message["model"])
                    extra = {"done": {"removed": message["model"], "freed_bytes": gone["size_bytes"]}}
                elif kind == "clearance.estimate.cost":
                    extra = {"judged": message["model"], "done": {
                        "model": message["model"], "cloud": True, "models": 6, "calls": 7,
                        "reserve_usd": 0.42, "minutes": 9}}
                elif kind == "clearance.estimate.start":
                    extra = {"started": message["model"], "done": {"stamp": "20261123-110000", "unit": "u"}}
                elif kind == "clearance.cost":
                    extra = {"models_costed": message["bench"], "done": {
                        "tasks": 12, "tasks_requested": 20, "tasks_available": 12, "repeats": 2,
                        "cells": 24, "hours": 4.0,
                        "absent": ["load_seconds_per_model: none timed yet"]}}
                reply = {"type": "CUSTOM", "name": "clearance.state",
                         "value": clearance_state(message, **extra)}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") in ("sharing", "sharing.set", "models.shared"):
                if message["type"] == "models.shared":
                    sharing_frames.append(message)
                    value = SHARED_VIEW
                    if shared_failures[0]:
                        shared_failures[0] -= 1
                        value = {"error": "All connection attempts failed"}
                    reply = {"type": "CUSTOM", "name": "models.shared", "value": value}
                else:
                    if message["type"] == "sharing.set":
                        sharing_frames.append(message)
                        for key in ("on", "policy", "priority", "background_yield", "owner_first", "owner_swap", "models", "boxes", "max_tokens",
                                    "max_body_bytes", "requests_per_login",
                                    "guest_turn_after", "queue_wait_s"):
                            if key in message:
                                SHARING_VIEW[key] = message[key]
                        if "add_guest" in message:
                            SHARING_VIEW["guests"][message["add_guest"]] = {
                                "daily_tokens": message["daily_tokens"], "today": _USED,
                                "last_30_days": _USED}
                        if "pick_models" in message:
                            SHARING_VIEW["guests"][message["guest"]]["pick_models"] = message["pick_models"]
                        SHARING_VIEW["guests"].pop(message.get("remove_guest"), None)
                        if "add_remote" in message:
                            SHARING_VIEW["remotes"][message["add_remote"]] = message["url"]
                        SHARING_VIEW["remotes"].pop(message.get("remove_remote"), None)
                    reply = {"type": "CUSTOM", "name": "sharing.state",
                             "value": json.loads(json.dumps(SHARING_VIEW))}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "tailnet":
                if TAILNET["on"]:
                    reply = {"type": "CUSTOM", "name": "tailnet.read", "value": TAILNET_VIEW}
                    send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "stack.check":
                reply = {"type": "CUSTOM", "name": "stack.check",
                         "value": {"restarting": list(STACK_RESTARTING), "cuts": list(STACK_CUTS)}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") in ("stack.down", "stack.refresh"):
                stack_frames.append(message)
                continue
            if message.get("type") == "dnd.set":
                dnd_frames.append(message)
                value = {"on": bool(message.get("on"))}
                for reply in ({"type": "CUSTOM", "name": "dnd.read", "value": value},
                              {"type": "dnd", "on": value["on"]}):
                    send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "setup":
                view = own_view() if SETUP_OWN["on"] else SETUP_VIEW
                if SETUP_FINISHED.is_set():
                    view = {**SETUP_VIEW, "done": True,
                            "steps": [{**st, "ok": True} for st in SETUP_VIEW["steps"]]}
                if APP_ROWS:
                    view = {**view, "steps": [*view["steps"], apps_step()]}
                reply = {"type": "CUSTOM", "name": "setup.read", "value": view}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("date") and message.get("type") in PAST_KINDS:
                PAST_ASKS.append(message)
                reply = {"type": "CUSTOM", "name": PAST_KINDS[message["type"]],
                         "value": past_view(message)}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") in ("morning", "brief") and MORNING_HELD.is_set():
                continue
            if message.get("type") == "morning":
                READ_ORDER.append("morning")
                reply = {"type": "CUSTOM", "name": "morning.read", "value": MORNING_VIEW}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "mail.seen":
                MAIL_SEEN.append(message)
                continue
            if message.get("type") in ("calendars.add", "calendars.remove", "calendars.copy"):
                CALENDAR_ASKS.append(message)
                kept = MORNING_VIEW["today"]["calendars"]
                if message["type"] == "calendars.add" and message.get("account"):
                    kept.append({"id": f"dav0{len(CALENDAR_ASKS):04d}", "name": message["name"],
                                 "host": "caldav.example", "kind": "caldav",
                                 "account": message["account"],
                                 "collections": ["Personal", "Events"],
                                 "fetched": "2026-10-14T08:05:00+00:00", "error": None})
                elif message["type"] == "calendars.add":
                    bad = "broken" in message["address"]
                    kept.append({"id": f"c0ffee{len(CALENDAR_ASKS):02d}", "name": message["name"],
                                 "host": "calendar.example", "kind": "ical", "copy_into": None,
                                 "fetched": None if bad else "2026-10-14T08:05:00+00:00",
                                 "error": "the server answered 404" if bad else None})
                elif message["type"] == "calendars.copy":
                    for c in kept:
                        if c["id"] == message["id"]:
                            c["copy_into"] = ({"account": message["account"],
                                               "calendar": message["calendar"]}
                                              if message["account"] else None)
                else:
                    kept[:] = [c for c in kept if c["id"] != message["id"]]
                reply = {"type": "CUSTOM", "name": "calendars.list", "value": {"calendars": kept}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "prospects.answer":
                PROSPECT_ANSWERS.append((message["id"], message["status"]))
                for e in PROSPECT_LOG["events"]:
                    if e["id"] == message["id"]:
                        e["status"] = message["status"]
                left = [e for e in MORNING_VIEW["prospects"]["pending"] if e["id"] != message["id"]]
                reply = {"type": "CUSTOM", "name": "prospects.read",
                         "value": {**MORNING_VIEW["prospects"], "pending": left}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") in ("prospects.sources", "prospects.log", "prospects.news",
                                       "prospects.calendar"):
                reply = {"type": "CUSTOM", "name": message["type"], "value": {
                    "prospects.sources": PROSPECT_SOURCES, "prospects.log": PROSPECT_LOG,
                    "prospects.news": PROSPECT_NEWS,
                    "prospects.calendar": PROSPECT_CALENDAR}[message["type"]]}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if str(message.get("type")).startswith("prospects.source.") \
                    or message.get("type") == "prospects.categories.update":
                PROSPECT_ASKS.append(message)
                listed = PROSPECT_SOURCES["sources"]
                if message["type"] == "prospects.source.add":
                    listed.append({"id": "s3cccc33", "url": message["url"], "kind": "page",
                                   "for": message["for"], "tag": message["tag"],
                                   "last_checked": None, "last_new": 0, "total_new": 0,
                                   "error": None})
                elif message["type"] == "prospects.source.update":
                    next(s for s in listed if s["id"] == message["id"])["tag"] = message["tag"]
                elif message["type"] == "prospects.source.remove":
                    listed[:] = [s for s in listed if s["id"] != message["id"]]
                elif message.get("remove"):
                    PROSPECT_SOURCES["categories"].pop(message["name"], None)
                else:
                    PROSPECT_SOURCES["categories"][message["name"]] = {
                        "reserved": message["reserved"], "threshold": message["threshold"]}
                reply = {"type": "CUSTOM", "name": "prospects.sources", "value": PROSPECT_SOURCES}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "mail.connect":
                MAIL_CONNECTS.append(message)
                reply = {"type": "CUSTOM", "name": "mail.connected",
                         "value": {"account": message.get("email"), "connected": True}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "mail.dismiss":
                MAIL_DISMISSES.append(message)
                reply = {"type": "CUSTOM", "name": "mail.dismissed", "value": {"dismissed": message.get("key")}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "mail.rank":
                # The model's pick: the old thread, so ranking visibly reorders.
                linus = MORNING_VIEW["mail"]["accounts"][0]["messages"][1]
                keys = [f"{linus['date']}|{linus['from']}|{linus['subject']}"]
                reply = {"type": "CUSTOM", "name": "mail.ranked", "value": {"keys": keys}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "work":
                reply = {"type": "CUSTOM", "name": "work.read", "value": WORK_VIEW}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "day":
                reply = {"type": "CUSTOM", "name": "day.read", "value": DAY_VIEW}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "memory.review":
                reply = {"type": "CUSTOM", "name": "memory.reviewed", "value": MEMORY_VIEW}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "proposals.list":
                reply = {"type": "CUSTOM", "name": "proposals.listed", "value": PROPOSALS_VIEW}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "proposals.act":
                PROPOSAL_ACTS.append((message.get("id"), message["action"]))
                gone = {message.get("id")} | ({p["id"] for p in PROPOSALS_VIEW["proposals"]
                                               if p["state"] == "applied"}
                                              if message["action"] == "keep-applied" else set())
                PROPOSALS_ACTED.update(gone)
                left = [p for p in PROPOSALS_VIEW["proposals"] if p["id"] not in PROPOSALS_ACTED]
                reply = {"type": "CUSTOM", "name": "proposals.listed",
                         "value": {**PROPOSALS_VIEW, "proposals": left}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "memory.archive":
                MEMORY_ARCHIVES.append(message.get("texts"))
                left = [f for f in MEMORY_VIEW["today"] if f["text"] not in message["texts"]]
                reply = {"type": "CUSTOM", "name": "memory.archived", "restored": False,
                         "value": {**MEMORY_VIEW, "today": left, "moved": 1}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "brief":
                BRIEF_ASKS.append(message)
                # The date is today's, as the page compares it to its own clock.
                today = time.strftime("%Y-%m-%d")
                reply = {"type": "CUSTOM", "name": "brief.read",
                         "value": {**BRIEF[message.get("part")], "date": today}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "brief.switch":
                BRIEF_SWITCHES.append(message)
                part = message["part"]
                value = ({**BRIEF[part], "date": time.strftime("%Y-%m-%d")} if message["on"]
                         else {"part": part, "date": time.strftime("%Y-%m-%d"), "off": True})
                reply = {"type": "CUSTOM", "name": "brief.read", "value": value}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "brief.edit":
                BRIEF_EDITS.append(message)
                reply = {"type": "CUSTOM", "name": "brief.read",
                         "value": {**BRIEF[message["part"]], "text": message["text"],
                                   "date": time.strftime("%Y-%m-%d")}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "journal.read":
                READ_ORDER.append("journal.read")
                reply = {"type": "CUSTOM", "name": "journal.read", "value": {
                    "date": time.strftime("%Y-%m-%d"),
                    "journal": {"on": True, "written": True, "text": TODAY_NOTE["journal"]},
                    "objective": {"on": True, "text": TODAY_NOTE["objective"]}}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "journal.save" and message.get("date"):
                PAST_JOURNAL_SAVES.append(message)
                reply = {"type": "CUSTOM", "name": "journal.saved",
                         "value": {"note": f"{message['date']}.md", "created": False}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "journal.save":
                (OBJECTIVE_SAVES if message.get("section") == "objective"
                 else JOURNAL_SAVES).append(message.get("text"))
                TODAY_NOTE[message.get("section") or "journal"] = message.get("text", "").strip()
                reply = {"type": "CUSTOM", "name": "journal.saved",
                         "value": {"note": "2026-10-07.md", "created": True}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "talk.delete":
                # Answered as gateway.delete_talk does: the list without it, the
                # opened talk still current (the leg deletes after opening bbbb).
                TALK_ASKS.append(message)
                reply = {"type": "CUSTOM", "name": "talk.list", "value": {
                    "current": "bbbbbbbbbbbb",
                    "talks": [t for t in TALK_LIST["talks"] if t["id"] != message.get("id")]}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") in ("talk.list", "talk.new", "talk.open"):
                if message["type"] != "talk.list":
                    TALK_ASKS.append(message)
                current = message.get("id") or TALK_LIST["current"]
                reply = {"type": "CUSTOM", "name": "talk.list",
                         "value": {**TALK_LIST, "current": current}}
                jarvis = any(t["id"] == message.get("id") and t.get("answering") for t in TALK_LIST["talks"])
                if message["type"] == "talk.open" and (TALK_ANSWERING or jarvis):
                    # Mirrors chat.switch_talk during an answer: the live talk stays current.
                    reply["value"] = {**TALK_LIST, "view": {"id": message["id"], "messages": [
                        {"role": "user", "content": "saved question"},
                        {"role": "assistant", "content": "saved answer"}]}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "transcripts":
                TRANSCRIPT_LIST_ASKS.append(message)
                # As the gateway: a deleted session is gone from every list asked for after it.
                gone = {(a.get("agent"), a.get("id")) for a in TRANSCRIPT_DELETE_ASKS}
                reply = {"type": "CUSTOM", "name": "transcript.list", "value": {**TRANSCRIPT_LIST, "sessions": [
                    s for s in TRANSCRIPT_LIST["sessions"] if (s["agent"], s["id"]) not in gone]}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "transcript":
                TRANSCRIPT_ASKS.append(message)
                continue
            if message.get("type") == "transcript.save":
                sid = message.get("id")
                TRANSCRIPT_SAVED[:] = [i for i in TRANSCRIPT_SAVED if i != sid] + (
                    [sid] if message.get("on") is not False else [])
                reply = {"type": "CUSTOM", "name": "transcript.saved",
                         "value": {"saved": list(TRANSCRIPT_SAVED)}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") in ("packup", "packup.set"):
                if message["type"] == "packup.set":
                    at = message.get("at")
                    PACKUP["at"] = f"{at[:2]}:00" if at else None
                    PACKUP["hour"] = PACKUP["at"] or PACKUP["hour"]
                reply = {"type": "CUSTOM", "name": "packup.state", "value": dict(PACKUP)}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") in ("compact", "compact.set"):
                if message["type"] == "compact.set":
                    COMPACT.update(on=message.get("on") is not False, tokens=message.get("tokens"))
                reply = {"type": "CUSTOM", "name": "compact.state", "value": dict(COMPACT)}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "transcript.delete":
                TRANSCRIPT_DELETE_ASKS.append(message)
                reply = {"type": "CUSTOM", "name": "transcript.deleted",
                         "value": {"agent": message.get("agent"), "id": message.get("id")}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "research.list":
                reply = {"type": "CUSTOM", "name": "research.list", "value": RESEARCH_LIST}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "research.read":
                research_reads.append(message)
                reply = {"type": "CUSTOM", "name": "research.read", "value": RESEARCH_READ}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "library":
                reply = {"type": "CUSTOM", "name": "library.index", "value": LIBRARY_INDEX}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "library.read":
                view = LIBRARY_FILES.get(message.get("id"))
                reply = {"type": "CUSTOM", "name": "library.file",
                         "value": view or {"error": "no such file in the library"}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "library.ask":
                ASK_FRAMES.append(message)
                reply = {"type": "CUSTOM", "name": "library.asked",
                         "value": {"id": message.get("id"), "prompt": ASK_PROMPT,
                                   "path": "/tmp/asks/blueprint-20261118-090000.md"}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "library.share":
                SHARE_FRAMES.append(message)
                value = SHARE_ANSWERS.pop(0) if SHARE_ANSWERS else {
                    "id": message.get("id"),
                    "path": f"/tmp/Downloads/hai-os-{message.get('id')}-20261125-120000.html"}
                reply = {"type": "CUSTOM", "name": "library.shared", "value": value}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "library.reveal":
                REVEAL_FRAMES.append(message)
                reply = {"type": "CUSTOM", "name": "library.revealed", "value": {}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "library.save":
                # Mirrors library.write(): answers with the file as it now
                # stands, which is what re-baselines the editor's Save button.
                library_frames.append(message)
                saved = {**LIBRARY_FILES[message.get("id")], "text": message.get("text"),
                         "drift": False}
                if saved.get("max_chars"):
                    saved["personas"] = "owner    SOUL.md, USER.md"
                reply = {"type": "CUSTOM", "name": "library.saved", "value": saved}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") == "notification.open":
                notice_opens.append(message)
                continue
            if message.get("type") == "matrix.opened":
                matrix_opens.append(message)
                continue
            if message.get("type") == "layout.save":
                # Mirrors layout.py's write(): answers with the document it
                # was handed, standing in for the real store's validate().
                layout_frames.append(message)
                reply = {"type": "CUSTOM", "name": "layout.saved",
                         "value": {"layout": message.get("layout")}}
                send_frame(self.connection, json.dumps(reply).encode(), mask=False)
                continue
            if message.get("type") != "approval":
                continue
            # The answer leaves as REST, exactly as the gateway does it, and the
            # resolution comes back as the bus event any other client would see.
            url = f"http://127.0.0.1:{PORT}/v1/approvals/{message['id']}/{message['decision']}"
            urllib.request.urlopen(  # noqa: S310 - loopback, this process
                urllib.request.Request(url, data=b"{}", method="POST"), timeout=5
            ).read()
            for ev in translator.named("approval_resolved", {
                "agent": "atlas", "approval_id": message["id"],
                "decision": message["decision"], "tool": "shell.run",
            }):
                send_frame(self.connection, json.dumps(ev).encode(), mask=False)

    def matrix_websocket(self) -> None:
        # matrix_tunnel.py's "off" answer: the page sends its token, hears why
        # Messages is unavailable, and the socket closes.
        self.wfile.write(
            b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            b"Sec-WebSocket-Accept: " + accept_key(self.headers["Sec-WebSocket-Key"]).encode()
            + b"\r\n\r\n"
        )
        self.wfile.flush()
        recv_frame(self.rfile)
        # Ready, then answer the Connect view's one request; anything else hears "off".
        send_frame(self.connection, json.dumps(
            {"type": "matrix.ready", "userId": "@owner:box", "deviceId": "D"}).encode(), mask=False)
        got = recv_frame(self.rfile)
        frame = json.loads(got[1]) if got and got[0] == 0x1 else {}
        if frame.get("op") == "bridges.list":
            send_frame(self.connection, json.dumps(
                {"id": frame["id"], "result": BRIDGE_ROWS}).encode(), mask=False)
        elif frame.get("op") == "people.open":
            people_frames.append(frame)
            send_frame(self.connection, json.dumps(
                {"id": frame["id"], "error": PEOPLE_ERROR}).encode(), mask=False)
        else:
            send_frame(self.connection, json.dumps(
                {"type": "matrix.off", "reason": MATRIX_OFF_REASON}).encode(), mask=False)
        send_frame(self.connection, b"\x03\xe8", mask=False, opcode=0x8)

    def terminal_websocket(self) -> None:
        # Same upgrade, a much smaller wire: one launcher is enough for the
        # modes leg to click it and let terminal.js build a real xterm
        # instance — screen() runs synchronously inside that click, before
        # this fake server says anything else — which is the only way to
        # prove its ResizeObserver actually fires after the panel is
        # reparented onto the coding page, rather than trusting the CSS by eye.
        #
        # It speaks the several-sessions protocol because the page now opens
        # one socket per tab and expects `sessions` to reach every one of them:
        # a fake that answered only the socket that asked would let a page that
        # never listens for a broadcast pass.
        self.wfile.write(
            b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            b"Sec-WebSocket-Accept: " + accept_key(self.headers["Sec-WebSocket-Key"]).encode()
            + b"\r\n\r\n"
        )
        self.wfile.flush()
        send_frame(self.connection, json.dumps(
            {"launchers": [{"key": "omp", "title": "omp"}, {"key": "cat", "title": "cat"},
                           {"key": "omp-cloud", "title": "omp-cloud", "prefill": True},
                           {"key": "omp-hai", "title": "omp-hai", "prefill": True},
                           {"key": "claude", "title": "claude", "prefill": True,
                            "installed": False, "install": "claude"}]}
        ).encode(), mask=False)
        # The directory row, the same shape terminal.py sends: the page must
        # build its hops from this and from nothing it knows on its own.
        send_frame(self.connection, json.dumps(TERMINAL_DIRS).encode(), mask=False)
        with TERMINAL_LOCK:
            TERMINAL_CLIENTS.append(self.connection)
            send_frame(self.connection, json.dumps(_terminal_sessions()).encode(), mask=False)
        try:
            self._terminal_loop()
        finally:
            with TERMINAL_LOCK:
                if self.connection in TERMINAL_CLIENTS:
                    TERMINAL_CLIENTS.remove(self.connection)

    def _terminal_loop(self) -> None:
        while True:
            frame = recv_frame(self.rfile)
            if frame is None or frame[0] == 0x8:
                return
            if frame[0] == 0x9:
                send_frame(self.connection, frame[1], mask=False, opcode=0xA)
                continue
            try:
                msg = json.loads(frame[1])
            except (ValueError, TypeError):
                continue
            if not isinstance(msg, dict):
                continue
            # Every size the page tells the far end, in arrival order: the
            # reopen leg's proof that no half-laid-out panel ever reaches tmux.
            size = msg.get("resize") or (
                [msg["cols"], msg["rows"]] if "cols" in msg and "rows" in msg else None)
            if size:
                with TERMINAL_LOCK:
                    TERMINAL_SIZES.append(list(size))
            if "launch" in msg or "cd" in msg or "open_dir" in msg or "open_file" in msg:
                TERMINAL_LAUNCH_MSGS.append(msg)
            if isinstance(msg.get("open_dir") or msg.get("open_file"), str):
                send_frame(self.connection, json.dumps(
                    {"opened": msg.get("open_dir") or msg["open_file"]}).encode(), mask=False)
                continue
            if isinstance(msg.get("cd"), str):
                send_frame(self.connection, json.dumps({
                    "cwd": msg["cd"], "up": True, "dirs": ["hai-os"],
                }).encode(), mask=False)
                continue
            if isinstance(msg.get("launch"), str):
                key = msg["launch"]
                if key == "omp" and OMP_MISSING["on"]:
                    send_frame(self.connection, json.dumps({
                        "error": "could not start omp: omp is not installed on this computer",
                        "install": "omp",
                    }).encode(), mask=False)
                    continue
                with TERMINAL_LOCK:
                    taken = {s["name"] for s in TERMINAL_STATE}
                    n = 1
                    while f"hai-{key}-{n}" in taken:
                        n += 1
                    name = f"hai-{key}-{n}"
                    # Every fake session waits on the owner, so the row has a
                    # dot to draw (terminal.py's `state`).
                    TERMINAL_STATE.append({"name": name, "key": key, "title": key,
                                           "state": "waiting", "cwd": TERMINAL_DIRS["cwd"]})
                    if msg.get("resume"):
                        # What the resumed pane reports back (`@hai_session`).
                        TERMINAL_STATE[-1]["session_id"] = msg["resume"]
                send_frame(self.connection, json.dumps(
                    {"started": key, "session": name, "title": key}
                ).encode(), mask=False)
                # The screen a real coding agent draws: SGR any-event mouse
                # reporting on (Claude Code turns it on at startup), then more
                # lines than fit, so the pane has scrollback to reach.
                filler = "".join(f"line {i}\r\n" for i in range(1, 201))
                send_frame(self.connection, json.dumps(
                    {"output": f"\x1b[H\x1b[2J\x1b[?1003h\x1b[?1006hstarted {name}\r\n{filler}"}
                ).encode(), mask=False)
                _terminal_broadcast()
                continue
            if isinstance(msg.get("attach"), str):
                name = msg["attach"]
                with TERMINAL_LOCK:
                    live = next((s for s in TERMINAL_STATE if s["name"] == name), None)
                if live is None:
                    send_frame(self.connection, json.dumps(
                        {"error": f"{name!r} is not live"}
                    ).encode(), mask=False)
                    continue
                send_frame(self.connection, json.dumps(
                    {"attached": name, "key": live["key"], "title": live["title"]}
                ).encode(), mask=False)
                # History first, then the live stream: the page must write both
                # without clearing between them or a reopened tab loses it all.
                send_frame(self.connection, json.dumps(
                    {"output": f"replayed {name}\r\n"}
                ).encode(), mask=False)
                continue
            if isinstance(msg.get("stop"), str):
                name = msg["stop"]
                with TERMINAL_LOCK:
                    TERMINAL_STATE[:] = [s for s in TERMINAL_STATE if s["name"] != name]
                send_frame(self.connection, json.dumps({"stopped": name}).encode(), mask=False)
                _terminal_broadcast()
                continue
            if isinstance(msg.get("input"), str):
                with TERMINAL_LOCK:
                    TERMINAL_INPUTS.append(msg["input"])
                send_frame(self.connection, json.dumps(
                    {"output": msg["input"].replace("\n", "\r\n")}
                ).encode(), mask=False)
            if isinstance(msg.get("paste_image"), dict):
                # Real refusal/save logic is terminal.py's, already proven in
                # tests/test_terminal_serve.py; this fake only has to remember it
                # arrived, so the coding-mode leg can assert the page actually
                # sent one rather than silently pasting the image as text.
                with TERMINAL_LOCK:
                    TERMINAL_PASTES.append(msg["paste_image"])


#: What the fake gateway answers the terminal's first directory question with.
TERMINAL_DIRS = {"cwd": "/home/owner/Documents", "up": True, "dirs": ["GitHub", "private"],
                 "used": {"private": 2}}

#: The sessions the fake gateway is holding, and every socket watching them.
#: Terminals outlive the socket that started them now, so this lives beside the
#: handler rather than inside it — a per-connection copy would make every tab
#: see a different set and hide exactly the bug the tab row can have.
TERMINAL_STATE: list[dict] = []
TERMINAL_CLIENTS: list = []
TERMINAL_LOCK = threading.Lock()
#: Every keystroke frame the page sent, in arrival order.
TERMINAL_INPUTS: list[str] = []
#: Every `paste_image` this fake has seen, in arrival order — the coding-mode
#: leg's proof that a synthesised image paste left the page as this message
#: rather than being swallowed as an ordinary text paste.
TERMINAL_PASTES: list[dict] = []
#: Every [cols, rows] a launch, attach or resize carried, in arrival order.
TERMINAL_SIZES: list[list[int]] = []


def _terminal_sessions() -> dict:
    """The frame's shape. Callers hold TERMINAL_LOCK; it is not re-entrant."""
    return {"sessions": [dict(s) for s in TERMINAL_STATE]}


def _terminal_broadcast() -> None:
    """Every socket hears it, not just the one that caused it."""
    with TERMINAL_LOCK:
        frame = json.dumps(_terminal_sessions()).encode()
        watching = list(TERMINAL_CLIENTS)
    for conn in watching:
        # A tab whose socket has already gone must not stop the others from
        # hearing that a session appeared or ended.
        try:
            send_frame(conn, frame, mask=False)
        except OSError:
            pass


def _terminal_drop_all() -> None:
    """What a gateway restart does to the page: every `/terminal` socket closes
    at once, while the sessions behind them live on."""
    with TERMINAL_LOCK:
        watching = list(TERMINAL_CLIENTS)
    for conn in watching:
        try:
            send_frame(conn, struct.pack("!H", 1012), mask=False, opcode=0x8)
            conn.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


def _terminal_output(text: str) -> None:
    """Live pane output on every `/terminal` socket, as tmux would stream it."""
    frame = json.dumps({"output": text}).encode()
    with TERMINAL_LOCK:
        watching = list(TERMINAL_CLIENTS)
    for conn in watching:
        try:
            send_frame(conn, frame, mask=False)
        except OSError:
            pass


#: What the fake writes to the page's socket when asked from outside it: the
#: hotkey's relay, and the box starting and stopping to talk.
RELAYED = {
    "/selftest/voice-toggle": {"type": "CUSTOM", "name": "voice.toggle", "value": {}},
    "/selftest/speaking-on": {"type": "CUSTOM", "name": "voice.speaking", "value": {"on": True}},
    "/selftest/speaking-off": {"type": "CUSTOM", "name": "voice.speaking", "value": {"on": False}},
}


def relay(path: str) -> None:
    urllib.request.urlopen(  # noqa: S310 - loopback, this process
        f"http://127.0.0.1:{PORT}{path}", timeout=5
    ).read()


def hotkey_press() -> None:
    """Press the global hotkey: the gateway is asked from outside the page.

    The compositor's binding runs `hai-surface --voice-toggle`, which is a
    process the page never hears about — so this is a request from outside it
    too, not a key synthesised into it.
    """
    relay("/selftest/voice-toggle")


# -- the browser, over CDP ---------------------------------------------------


class CDP:
    def __init__(self, url: str) -> None:
        host, _, rest = url.removeprefix("ws://").partition("/")
        hostname, _, port = host.partition(":")
        self.sock = socket.create_connection((hostname, int(port)), timeout=20)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall(
            f"GET /{rest} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\n"
            f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n".encode()
        )
        self.stream = self.sock.makefile("rb")
        while self.stream.readline() not in (b"\r\n", b""):
            pass
        self.next_id = 0
        self.errors: list[str] = []

    def call(self, method: str, **params):
        self.next_id += 1
        send_frame(self.sock, json.dumps(
            {"id": self.next_id, "method": method, "params": params}
        ).encode(), mask=True)
        while True:
            try:
                frame = recv_frame(self.stream)
            except TimeoutError as exc:
                # A bare socket traceback names no step; the method does, and
                # that is the difference between "the harness is slow" and "the
                # page hung on this one call".
                raise RuntimeError(f"devtools never answered {method} in 20s") from exc
            if frame is None:
                raise RuntimeError(f"devtools closed during {method}")
            opcode, data = frame
            if opcode == 0x9:
                send_frame(self.sock, data, mask=True, opcode=0xA)
                continue
            if opcode not in (0x1, 0x2):
                continue
            message = json.loads(data)
            if message.get("method") == "Runtime.exceptionThrown":
                detail = message["params"]["exceptionDetails"]
                # `text` is only "Uncaught"; the error itself is in the exception.
                self.errors.append(" ".join(filter(None, (
                    detail.get("text", ""),
                    detail.get("exception", {}).get("description", ""),
                    detail.get("url", "")))))
            if message.get("id") != self.next_id:
                continue
            if "error" in message:
                raise RuntimeError(f"{method}: {message['error']}")
            return message["result"]

    def evaluate(self, expression: str):
        result = self.call("Runtime.evaluate", expression=expression,
                           returnByValue=True, awaitPromise=True)
        return result["result"].get("value")

    def evaluate_across_reload(self, expression: str):
        """evaluate for a poll that spans a reload: None while the old document
        is being replaced, so `until` asks the new one instead of the run dying."""
        try:
            return self.evaluate(expression)
        except RuntimeError as e:
            if "Inspected target navigated or closed" not in str(e):
                raise
            return None

    def key(self, key: str, code: str, *, text: str = "", modifiers: int = 0) -> None:
        for kind in ("keyDown", "keyUp"):
            self.call("Input.dispatchKeyEvent", type=kind, key=key, code=code,
                      text=text if kind == "keyDown" else "", modifiers=modifiers)

    def click(self, x: float, y: float) -> None:
        for kind in ("mousePressed", "mouseReleased"):
            self.call("Input.dispatchMouseEvent", type=kind, x=x, y=y,
                      button="left", clickCount=1)

    def drag(self, x: float, y: float, dx: float, dy: float, steps: int = 4) -> None:
        self.call("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y,
                  button="left", clickCount=1)
        for i in range(1, steps + 1):
            self.call("Input.dispatchMouseEvent", type="mouseMoved", x=x + dx * i / steps,
                      y=y + dy * i / steps, button="left", buttons=1)
        self.call("Input.dispatchMouseEvent", type="mouseReleased", x=x + dx, y=y + dy,
                  button="left", clickCount=1)

    def double_click(self, x: float, y: float) -> None:
        for count in (1, 2):
            for kind in ("mousePressed", "mouseReleased"):
                self.call("Input.dispatchMouseEvent", type=kind, x=x, y=y,
                          button="left", clickCount=count)


#: The tool row carrying LONG_RESULT, scrolled into view: where to click it (its
#: label), what its text holds, and whether that text is readable where it sits:
#: it starts inside the list's box, right of the label, and the list has nothing
#: to scroll sideways onto.
TOOL_ROW = """(() => {
  const li = [...document.querySelectorAll('#stream .row.kind-tool')]
    .find(r => r.querySelector('.preview').textContent.startsWith('the crawler'));
  if (!li) return null;
  li.scrollIntoView({block: 'center', behavior: 'instant'});
  const p = li.querySelector('.preview'), b = li.querySelector('.label').getBoundingClientRect();
  const s = li.parentElement, pr = p.getBoundingClientRect(), sr = s.getBoundingClientRect();
  return {x: b.x + 20, y: b.y + b.height / 2, text: p.textContent,
          open: li.classList.contains('open'),
          readable: pr.width > 0 && pr.left >= b.right && pr.right <= sr.right + 1
                    && s.scrollWidth <= s.clientWidth + 1};
})()"""


# Clicks the first plain row that is not the tool row (no notice, so no read is
# sent) and answers whether it is now open; null when there is none.
OTHER_ROW_CLICK = """(() => {
  const li = [...document.querySelectorAll('#stream .row:not(.kind-notice):not(.to-terminal)')]
    .find(r => !r.querySelector('.preview').textContent.startsWith('the crawler'));
  if (!li) return null;
  li.click();
  return li.classList.contains('open');
})()"""


# Each activity row's mark: its text ("svg" for a notice's drawn icon), and per
# notice the importance, colour and spoken name; an error's and an approval's
# colour stand for red and amber.
ROW_MARKS = """(() => {
  const tags = [...document.querySelectorAll('#stream .row > .tag')]
    .map(t => t.querySelector('svg') ? {textContent: 'svg'} : t);
  const colour = (k) => { const t = document.querySelector(`#stream .kind-${k} > .tag`);
    return t && getComputedStyle(t).color; };
  return {text: tags.map(t => t.textContent), error: colour('error'), approval: colour('approval'),
          notice: [...document.querySelectorAll('#stream .kind-notice')].map(r => {
            const t = r.querySelector('.tag');
            return {rank: r.dataset.rank, color: getComputedStyle(t).color,
                    label: t.getAttribute('aria-label')}; })};
})()"""


# How many rows the stream holds per text of the "Replay" app's notices,
# " (seen)" appended to a dimmed one's.
REPLAY_ROWS = """(() => {
  const n = {};
  for (const r of document.querySelectorAll('#stream .kind-notice')) {
    if (r.querySelector('.label').textContent !== 'Replay') continue;
    const k = r._bodies.join(' / ') + (r.classList.contains('seen') ? ' (seen)' : '');
    n[k] = (n[k] || 0) + 1;
  }
  return n;
})()"""

# Whether the newest notice from a terminal is marked seen (null: none yet).
TERMINAL_NOTICE = """(() => {
  const r = [...document.querySelectorAll('#stream .kind-notice')].find(r => r._terminal);
  return r ? r.classList.contains('seen') : null;
})()"""

# Whether each approval row from a terminal is marked seen (empty: none yet).
STREAM_ANCHOR = """(async () => {
  const m = await import('./stream.js');
  const s = document.getElementById('stream');
  const made = [];
  const push = (label) => made.push(m.pushRow('tool', label, 'x', Date.now(), null, 1));
  const frames = () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  for (let i = 0; i < 40; i++) push('filler' + i);
  await frames();
  const out = {h: s.scrollHeight, c: s.clientHeight};
  if (s.scrollHeight < s.clientHeight + 300) out.err = 'the stream does not scroll';
  else {
    s.scrollTop = 200;
    await frames();
    const box = s.getBoundingClientRect().top;
    const first = [...s.children].find((r) => r.getBoundingClientRect().bottom > box);
    const before = first.getBoundingClientRect().top;
    for (let i = 0; i < 5; i++) push('late' + i);
    await new Promise((r) => setTimeout(r));
    out.moved = first.getBoundingClientRect().top - before;
    out.top = s.scrollTop;
  }
  for (const li of made) li.remove();
  s.scrollTop = 0;
  return out;
})()"""
TERMINAL_APPROVALS = """[...document.querySelectorAll('#stream .kind-approval')]
  .filter(r => r._terminal).map(r => r.classList.contains('seen'))"""

# The approval rows' state and the colour of their mark: an answer lands on
# the request's own row (app.js approvalOutcome), which turns green.
APPROVAL_ROWS = """[...document.querySelectorAll('#stream .kind-approval')]
  .filter(r => r._terminal).map(r => ({
  resolved: r.classList.contains('resolved'), text: r._full,
  color: getComputedStyle(r.querySelector('.tag')).color }))"""

# What the page's --ok token computes to, for a colour to be graded against.
OK_COLOR = """(() => { const i = document.createElement('i'); i.style.color = 'var(--ok)';
  document.body.append(i); const c = getComputedStyle(i).color; i.remove(); return c; })()"""

# Every double-clickable kind's row and what its double-click shows: the mode
# the page lands on and the surface it flashed.
def dblclick_row(selector: str) -> str:
    return f"""(() => {{
  const li = document.querySelector({json.dumps(selector)});
  if (!li) return null;
  for (const j of document.querySelectorAll('.jump')) j.classList.remove('jump');
  li.dispatchEvent(new MouseEvent('dblclick', {{ bubbles: true }}));
  return {{ mode: document.body.dataset.mode,
           jumped: document.querySelector('.jump')?.dataset.surface || null }};
}})()"""

# The notices marked seen, and how bright the first one's mark settles: its
# fade is a transition, which a headless page under load may not tick.
SEEN_ROWS = """(() => {
  const seen = [...document.querySelectorAll('#stream .kind-notice.seen')];
  const tag = seen.length ? seen[0].querySelector('.tag') : null;
  if (tag) tag.style.transition = 'none';
  return {seen: seen.map(r => r.querySelector('.label').textContent),
          dim: tag ? Number(getComputedStyle(tag).opacity) : null};
})()"""


SUMMARY = """(() => {
  const rows = [...document.querySelectorAll('#stream .row')].map(r => ({
    kind: r.dataset.kind,
    label: r.querySelector('.label').textContent,
    preview: r.querySelector('.preview').textContent,
    labelShown: r.querySelector('.label').checkVisibility(),
  }));
  return {
    link: document.getElementById('link').dataset.link,
    stripClass: document.getElementById('strip').className,
    chips: [...document.querySelectorAll('#strip .chip.bad')].map(c => c.dataset.part || c.textContent),
    missing: [...document.querySelectorAll('#strip .chip.warn')].map(c => c.dataset.part),
    missingLabel: document.querySelector('#strip .chip-label.warn')?.textContent || null,
    voiceDetail: document.querySelector('#strip .chip[data-part="voice"] i')?.textContent || null,
    setup: {
      hidden: document.getElementById('setup').hidden,
      cls: document.getElementById('setup').className,
      chips: [...document.querySelectorAll('#setup .chip')].map(c => c.textContent),
      buttons: [...document.querySelectorAll('#setup button')].map(b => b.textContent),
    },
    rows,
    ledger: [...document.querySelectorAll('#ledger-body tr')].map(tr =>
      [...tr.children].map(td => td.textContent)),
    totals: [document.getElementById('total-tokens').textContent,
             document.getElementById('total-cost').textContent],
    // One per approval waiting: a card can be both in the Approvals panel and floated.
    approvals: [...new Set([...document.querySelectorAll('.approval')].map(a => a.dataset.approval))],
    approvalTitles: [...document.querySelectorAll('.approval h3')].map(h => h.textContent),
    approvalMessages: [...document.querySelectorAll('.approval .message')].map(m => m.textContent),
    // The last column is the clock at arrival: graded for its shape only.
    senses: [...document.querySelectorAll('#senses-body tr')].map(tr =>
      [...tr.children].map((td, i) => i === 4 ? /^\\d\\d:\\d\\d/.test(td.textContent) : td.textContent)),
    sensesTip: document.querySelector('#senses-body tr')?.title ?? null,
    sensesDrops: document.getElementById('senses-drops').textContent,
    panels: [...document.querySelectorAll('#panels .a2ui-panel')].map(p => ({
      headings: [...p.querySelectorAll('.a2ui-heading')].map(h => h.textContent),
      claims: [...p.querySelectorAll('.a2ui-claim')].map(c => ({
        unverified: c.dataset.unverified || null,
        confidence: c.dataset.confidence || null,
        text: c.textContent,
      })),
      unknown: p.querySelectorAll('.a2ui-unknown').length,
    })),
    page: {
      stats: [...document.querySelectorAll('#page .a2ui-stat')].map(s => ({
        label: s.dataset.label || null, unit: s.dataset.unit || null,
        text: s.textContent, unresolved: s.dataset.unresolved || null,
      })),
      texts: [...document.querySelectorAll('#page .a2ui-text')].map(t => t.textContent),
      listed: [...document.querySelectorAll('#page .a2ui-list > li > .a2ui-text')].map(t => t.textContent),
      unknown: document.querySelectorAll('#page .a2ui-unknown').length,
      unknownComponents: document.querySelectorAll('#page [data-unknown-component]').length,
      errors: document.querySelectorAll('#page .a2ui-error').length,
      roundTrip: window.__cockpit ? JSON.stringify(window.__cockpit.page) : null,
    },
    gate: {
      lit: [...document.querySelectorAll('#gate-bar .lit')].map(s => s.dataset.bar),
      rules: [...document.querySelectorAll('.gate-rule')].map(r => r.dataset.key),
      classes: document.getElementById('gate-classes').textContent,
      note: document.getElementById('gate-note').textContent,
    },
    trust: {
      dial: [...document.querySelectorAll('#trust-dial .lit')].map(s => s.dataset.dial),
      pct: document.getElementById('trust-fill').dataset.pct || null,
      barClass: document.getElementById('trust-bar').className,
      tokens: document.getElementById('trust-tokens').textContent,
      mode: document.getElementById('trust-mode').textContent,
      cloud: document.getElementById('trust-cloud').textContent,
      runs: document.getElementById('trust-runs').textContent,
      agents: document.getElementById('trust-agents').textContent,
      subscription: document.getElementById('trust-subscription').textContent,
      subLimit: document.getElementById('trust-sub-limit').value,
      // The dial sits in the heading, clear of its "?", and the heading names no day.
      head: (() => {
        const h = document.querySelector('.trust-panel > h2'), d = document.getElementById('trust-dial');
        const q = h.querySelector('.doc-btn'), dr = d.getBoundingClientRect();
        return {inHead: h.contains(d), words: [...d.children].map(s => s.textContent),
                clear: !q || dr.right <= q.getBoundingClientRect().left,
                dated: /[0-9]{4}-[0-9]{2}-[0-9]{2}/.test(h.textContent)};
      })(),
      spend: document.getElementById('trust-spend').textContent,
      softHidden: document.getElementById('trust-soft').hidden,
      caps: [...document.querySelectorAll('#trust-caps input[data-cap]')].map(
        i => [i.dataset.cap, i.value, i.classList.contains('set'), i.disabled]),
      capsNote: document.getElementById('trust-caps-note').textContent,
      // The side column squeezes panels, so every line this panel gained has
      // to be shown to have fitted: text in the DOM below the fold reads as
      // a passing assertion and an invisible number.
      clipped: (() => {
        const panel = document.querySelector('.trust-panel');
        // The last line in the panel, whichever it is: an anchor named here by
        // id goes stale the moment a line is added or moved (the counted day
        // was this anchor until it moved into the heading, where it could
        // never be clipped and the check could never fail).
        const lines = panel.querySelectorAll('.trust-line');
        const last = lines[lines.length - 1].getBoundingClientRect();
        return Math.round(last.bottom - panel.getBoundingClientRect().bottom);
      })(),
    },
    replaySessions: [...document.querySelectorAll('#replay-session option')]
      .map(o => o.value).filter(Boolean),
    replayMax: document.getElementById('replay-scrubber').max,
    replayText: document.getElementById('replay-event').textContent,
    transcript: [...document.querySelectorAll('#transcript .msg')].map(m => ({
      role: m.classList.contains('msg-user') ? 'user' : 'assistant',
      text: m.textContent,
    })),
  };
})()"""

#: The preview is the real element on the real grid, so this reads it the way
#: the eye does — is it placed, where, and is it wearing the provisional look —
#: and then asks the document whether it leaked into what gets saved.
PREVIEW_STATE = """(() => {
  const el = document.querySelector('[data-surface="history"]');
  const node = el && el.gridstackNode;
  const page = window.HaiLayout.pages.find(p => p.id === document.body.dataset.mode);
  return {
    on: !!node && !el.hidden && el.classList.contains('edit-preview'),
    cell: node ? {x: String(node.x), y: String(node.y)} : null,
    inDoc: page.items.some(i => i.surface === 'history'),
  };
})()"""


#: The middle of the first free cell below every panel on a long page, in
#: viewport pixels — null when it is scrolled out of sight, since a hover
#: cannot reach a cell that is not on screen.
TAIL_CELL_CENTER = """(() => {
  const g = document.getElementById('grid'), gs = g.gridstack;
  const box = g.getBoundingClientRect();
  const cell = gs.getCellHeight(), col = gs.cellWidth();
  const y = box.top + (gs.engine.getRow() + 0.5) * cell;
  if (y < 0 || y > window.innerHeight) return null;
  return {x: box.left + col / 2, y};
})()"""

#: The middle of the first one-row panel on screen, to hover it.
SHORT_ITEM_CENTER = """(() => {
  const el = [...document.querySelectorAll('.grid-stack-item')]
    .find((e) => !e.hidden && e.gridstackNode && e.gridstackNode.h === 1);
  if (!el) return null;
  const r = el.getBoundingClientRect();
  return {x: r.left + r.width / 2, y: r.top + r.height / 2};
})()"""

#: The first one-row panel on screen, with the two controls that share its
#: right-hand edge, as plain rectangles: left/right/top/bottom in page pixels.
SHORT_ITEM_CORNERS = """(() => {
  const box = (el) => {
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return {l: r.left, r: r.right, t: r.top, b: r.bottom};
  };
  const el = [...document.querySelectorAll('.grid-stack-item')]
    .find((e) => !e.hidden && e.gridstackNode && e.gridstackNode.h === 1);
  if (!el) return null;
  return {
    surface: el.dataset.surface,
    del: box(el.querySelector(':scope > .edit-del')),
    handle: box(el.querySelector(':scope > .ui-resizable-se')),
  };
})()"""

#: Every panel on screen carrying a documentation button, with that button, its
#: remove "x" (null outside edit mode) and the panel itself as rectangles.
#: WebKitGTK lays a 21px overlay scrollbar over a scroller's right edge that
#: takes every click under it. A panel's scroller is its body, below the
#: heading (layout.js put()), so the panel itself must never overflow: that is
#: what keeps the strip off the heading's controls. The headless browser draws
#: no scrollbar, so this reads the overflow rather than clicking through it.
CORNER_CONTROLS = """(() => {
  const box = (el) => {
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return r.width > 0 ? {l: r.left, r: r.right, t: r.top, b: r.bottom} : null;
  };
  return [...document.querySelectorAll('section[data-surface]')]
    .filter((e) => box(e) && box(e.querySelector(':scope > h2 > .doc-btn')))
    .map((e) => ({
      surface: e.dataset.surface, panel: box(e), editing: 'edit' in document.body.dataset,
      doc: box(e.querySelector(':scope > h2 > .doc-btn')),
      del: box(e.querySelector(':scope > .edit-del')),
      overflows: e.scrollHeight > e.clientHeight,
    }));
})()"""

def corner_trouble(panels: list[dict], editing: bool) -> str | None:
    """What keeps a panel's corner controls from being clicked, or None."""
    if not panels:
        return "no panel on screen carries a documentation button"
    for p in panels:
        if p["editing"] != editing:
            return f"measured with edit mode {'off' if editing else 'on'}: {p}"
        if p["overflows"]:
            return (f"{p['surface']} scrolls as a whole, so its scrollbar runs over "
                    f"the heading: only its .panel-body may scroll: {p}")
        edge = p["panel"]["r"]
        named = [("?", p["doc"])] + ([("×", p["del"])] if editing else [])
        for name, r in named:
            if not r:
                return f"{p['surface']}'s {name} is not on screen: {p}"
            if r["r"] > edge:
                return (f"{p['surface']}'s {name} reaches into the scrollbar's strip: "
                        f"right {r['r']:.0f}, strip from {edge:.0f}")
        if editing:
            a, b = p["doc"], p["del"]
            if a["l"] < b["r"] and b["l"] < a["r"] and a["t"] < b["b"] and b["t"] < a["b"]:
                return f"{p['surface']}'s ? and × overlap: ? {a}, × {b}"
            # One row of controls on the heading's own line, one size: a ×
            # hanging a few pixels under the ? beside it reads as a stray mark.
            mid = lambda r: (r["t"] + r["b"]) / 2  # noqa: E731
            if abs(mid(a) - mid(b)) > 1 or (a["r"] - a["l"]) != (b["r"] - b["l"]):
                return f"{p['surface']}'s ? and × are not one row of one size: ? {a}, × {b}"
    return None


#: Every panel whose heading runs under its own × or ? in edit mode, as
#: [surface, right edge of the heading's words and chips, left edge of the
#: first control]. A heading's contents are flex items the absolutely placed
#: × knows nothing about, so a narrow panel slides its count or chip beneath it.
HEADING_UNDER_CONTROLS = """(() => {
  const out = [];
  for (const el of document.querySelectorAll('#grid > .grid-stack-item')) {
    if (el.hidden) continue;
    const del = el.querySelector(':scope > .edit-del');
    const h2 = el.matches('h2') ? el : el.querySelector(':scope > h2');
    const d = del && del.getBoundingClientRect();
    if (!h2 || !d || !d.width) continue;
    let right = 0;
    for (const n of h2.childNodes) {
      if (n === del || n.classList?.contains('doc-btn')) continue;
      let r = null;
      if (n.nodeType === 3 && n.textContent.trim()) {
        const range = document.createRange();
        range.selectNodeContents(n);
        r = range.getBoundingClientRect();
      } else if (n.nodeType === 1) {
        r = n.getBoundingClientRect();
      }
      if (!r || !r.width || r.bottom <= d.top || r.top >= d.bottom) continue;
      right = Math.max(right, r.right);
    }
    const doc = h2.querySelector(':scope > .doc-btn')?.getBoundingClientRect();
    const limit = doc && doc.width ? doc.left : d.left;
    if (right > limit) out.push([el.dataset.surface, Math.round(right), Math.round(limit)]);
  }
  return out;
})()"""


def send_expr(text: str) -> str:
    return f"""(() => {{
      document.getElementById('compose-input').value = {json.dumps(text)};
      document.getElementById('compose-form').requestSubmit();
      return true;
    }})()"""

# Text is the right tool for this one: gs-x/gs-y are plain attributes
# GridStack writes on the surface element itself, and reading them is the
# proof the stored document (talk/activity swapped) rendered, not the
# shipped default (where talk is x:0 and activity is x:3).
LAYOUT_RECTS = """(() => {
  const rect = (surface) => {
    const el = document.querySelector(`[data-surface="${surface}"]`);
    return el && { x: el.getAttribute('gs-x'), y: el.getAttribute('gs-y') };
  };
  return { talk: rect('talk'), activity: rect('activity') };
})()"""

#: Every panel on screen whose painted rectangle is not the one its cell in
#: the page's document works out to, as [surface, wanted, painted] (left, top,
#: width, height), computed here from the document and the page's box rather
#: than read off anything layout.js wrote; `gs` is whether a GridStack is live
#: on the grid, `rects` every panel's painted rectangle from the grid's corner,
#: for comparing two moments. Null before a page has rendered at all.
PLACEMENT = """(() => {
  const page = window.HaiLayout.pages.find((p) => p.id === document.body.dataset.mode);
  if (!page) return null;
  const g = document.getElementById('grid'), box = g.getBoundingClientRect();
  const gap = parseFloat(getComputedStyle(g).marginTop);
  const col = box.width / 12;
  const cell = page.rows
    ? (document.querySelector('main').clientHeight - 2 * gap) / page.rows
    : page.cellHeight || window.HaiLayout.doc.cellHeight || 38;
  const off = [], rects = {};
  for (const it of page.items) {
    const el = document.querySelector(`[data-surface="${it.surface}"]`);
    const r = el.getBoundingClientRect(), m = parseFloat(getComputedStyle(el).marginLeft);
    const got = [r.left, r.top, r.width, r.height];
    const want = [box.left + it.x * col + m, box.top + it.y * cell + m,
                  it.w * col - 2 * m, it.h * cell - 2 * m];
    // From the grid's corner: the header above it can rewrap between reads.
    rects[it.surface] = [got[0] - box.left, got[1] - box.top, got[2], got[3]];
    if (want.some((v, i) => Math.abs(v - got[i]) > 1)) off.push([it.surface, want, got]);
  }
  return {gs: !!g.gridstack, off, rects};
})()"""


# The cached-layout leg's read: where talk sits on screen and in layout.js's
# copy (the shipped default has it at x:0, TEST_LAYOUT at x:3), what the page
# posted to the window, and how many mode buttons the strip holds.
CACHE_STATE = """(() => {
  let copy = null;
  try { copy = JSON.parse(localStorage.getItem('pronis.layout')); } catch {}
  const page = copy && copy.pages && copy.pages.find((p) => p.id === 'cockpit');
  const item = page && page.items.find((i) => i.surface === 'talk');
  const el = document.querySelector('[data-surface="talk"]');
  return {
    search: location.search,
    talk: el && el.getAttribute('gs-x'),
    cachedTalk: item ? item.x : null,
    posted: window.__posted || [],
    modes: document.querySelectorAll('#modes button[data-mode]').length,
  };
})()"""


#: The page's latest Escape claim among everything it posted to the window:
#: terminal.js posts `{project}` every 5 s, so the last message alone may not be one.
KEYBOARD_CLAIM = "window.__kb.findLast((m) => 'keyboard' in m)?.keyboard || ''"

#: How many `{osk: true}` a tap on each kind of element posts to the window:
#: a text field, the inside of an xterm, and a button. Built and dropped here so
#: the count does not hang on which panels the fixture layout holds.
OSK_ASKS = """(() => {
  const asks = () => window.__kb.filter((m) => m.osk === true).length;
  const tap = (host, target = host) => {
    document.body.append(host);
    const before = asks();
    target.dispatchEvent(new PointerEvent("pointerup", {bubbles: true, pointerType: "touch"}));
    host.remove();
    return asks() - before;
  };
  const term = document.createElement("div");
  term.className = "xterm";
  const screen = term.appendChild(document.createElement("canvas"));
  return {field: tap(document.createElement("input")), terminal: tap(term, screen),
          button: tap(document.createElement("button"))};
})()"""


#: What the face's editor looks like once it is open: the constitution's text,
#: whether the vault-drift line was drawn, and whether Save is armed. The drift
#: line is a direct child of the body; the status line lives in the foot.
SOUL_OPEN = """(() => {
  const area = document.querySelector('#reader .reader-edit');
  if (!area) return null;
  const drift = document.querySelector('#reader .reader-body > .reader-note');
  const status = document.querySelector('#reader .reader-foot .reader-note');
  return {
    text: area.value,
    drift: !!drift && /drifted/.test(drift.textContent),
    disabled: document.querySelector('#reader .reader-save').disabled,
    status: status ? status.textContent : "",
  };
})()"""


#: The library index as the page drew it: the tab labels, which one is on, and
#: the rows the visible pane is offering. A hidden pane's rows are in the
#: document, so this reads only the pane that is not hidden.
LIBRARY_OPEN = """(() => {
  const tabs = [...document.querySelectorAll('#reader .reader-tab')];
  if (!tabs.length) return null;
  const pane = [...document.querySelectorAll('#reader .reader-pane')].find((p) => !p.hidden);
  return {
    tabs: tabs.map((t) => t.textContent),
    active: tabs.filter((t) => t.classList.contains('on')).map((t) => t.textContent),
    rows: pane ? [...pane.querySelectorAll('.reader-row-title')].map((r) => r.textContent) : [],
    // How much of its pane's width the widest row takes: a row capped short of
    // the dialog wraps its blurb while the space beside it sits empty.
    span: pane ? Math.max(0, ...[...pane.querySelectorAll('.reader-row')].map((r) =>
      r.getBoundingClientRect().width)) / pane.getBoundingClientRect().width : 0,
  };
})()"""


#: The reader's visible text, for a failure message.
READER_TEXT = "document.querySelector('#reader').innerText.slice(0, 300)"


def click_real(cdp, selector: str, text: str = "") -> str:
    """Press the first element matching `selector` (whose text includes `text`) by real coordinates, once
    the hit test lands on it at the same point across two polls. '' on success, else what was missing."""
    probe = ("(() => { const el = [...document.querySelectorAll(" + json.dumps(selector) + ")].find((e) => e.getClientRects().length"
             " && e.textContent.includes(" + json.dumps(text) + ")); if (!el) return null; el.scrollIntoView({block: 'center'}); const r = el.getBoundingClientRect();"
             " const x = Math.round(r.x + r.width / 2), y = Math.round(r.y + r.height / 2);"
             " const hit = document.elementFromPoint(x, y);"
             " return {x, y, hit: hit === el || el.contains(hit),"
             " under: hit && (hit.tagName + '.' + (hit.getAttribute('class') || '') + ' ' + (hit.closest('[data-slot]')?.dataset.slot || ''))}; })()")
    last = [None]

    def stable():
        now = cdp.evaluate(probe)
        ok = bool(now and now["hit"] and last[0] == now)
        last[0] = now
        return ok

    if not until(stable, bool, 5):
        return f"{selector!r} {text!r} was not clickable: {last[0]}"
    cdp.click(last[0]["x"], last[0]["y"])
    return ""


def library_click_expr(selector: str, text: str) -> str:
    """Click the tab or row whose label is `text`, the way a hand would."""
    return (
        f"(() => {{ const el = [...document.querySelectorAll({json.dumps(selector)})]"
        f".find((e) => e.textContent.includes({json.dumps(text)}));"
        f" if (!el) return {json.dumps(text)} + ' is not in the library';"
        " el.click(); return ''; })()"
    )


def soul_edit_expr(text: str) -> str:
    """Type into the constitution and press Save, the way a hand would: the
    input event is what re-arms the button, so setting `value` alone would
    prove nothing about the editor's own gate."""
    return (
        "(() => { const a = document.querySelector('#reader .reader-edit');"
        f" a.value = {json.dumps(text)}; a.dispatchEvent(new Event('input'));"
        " const b = document.querySelector('#reader .reader-save');"
        " if (b.disabled) return 'Save stayed disabled after an edit';"
        " b.click(); return ''; })()"
    )


def save_expr(doc: dict) -> str:
    return f"(() => window.HaiLayout.save({json.dumps(doc)}))()"


#: What is actually on top at a point — `getBoundingClientRect` answers where a
#: control is, never whether anything is stacked over it (the setup card is,
#: over the approvals panel). Takes the point as %s, %s.
TOPMOST = """(() => {
  const e = document.elementFromPoint(%s, %s);
  if (!e) return null;
  const s = document.getElementById('setup');
  const r = s && !s.hidden && s.getBoundingClientRect();
  return {tag: e.tagName, cls: e.className, id: e.id,
          setup: r && {x: r.x, y: r.y, right: r.right, bottom: r.bottom}};
})()"""

#: Every visible control under a root (selector as %s) that something else
#: covers at its own centre: a control drawn but not clickable. Bounding boxes
#: and text never show it; only what the hit test lands on does.
COVERED = """(() => {
  const out = [];
  let seen = 0;
  for (const el of document.querySelectorAll(%s)) {
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height || getComputedStyle(el).visibility === 'hidden') continue;
    seen++;
    const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
    if (hit !== el && !el.contains(hit))
      out.push({control: el.id || el.className || el.tagName,
                under: hit && (hit.id || hit.className || hit.tagName)});
  }
  return {seen, out};
})()"""

#: Pairs of visible elements (selector as %s) whose boxes intersect, neither
#: inside the other: one drawn over the other even where both stay clickable
#: (the music deck ran under the chat button, which still took the click).
OVERLAPPING = """(() => {
  const els = [...document.querySelectorAll(%s)].filter(el => {
    const r = el.getBoundingClientRect();
    return r.width && r.height && getComputedStyle(el).visibility !== 'hidden';
  });
  const out = [];
  for (let i = 0; i < els.length; i++) for (let j = i + 1; j < els.length; j++) {
    const a = els[i], b = els[j];
    if (a.contains(b) || b.contains(a)) continue;
    const r = a.getBoundingClientRect(), q = b.getBoundingClientRect();
    if (r.x < q.right && q.x < r.right && r.y < q.bottom && q.y < r.bottom)
      out.push([a.id || a.className, b.id || b.className]);
  }
  return {seen: els.length, out};
})()"""

#: Click the setup card's own × and wait for it to go. False when the card is
#: not showing a dismiss button at all; True when it is gone (or was already).
DISMISS_SETUP = """(() => {
  const b = document.querySelector('#setup .setup-dismiss');
  if (!b) return null;
  const r = b.getBoundingClientRect();
  return {x: r.x + r.width / 2, y: r.y + r.height / 2};
})()"""

#: The approvals floated into #notify-stack on a page without the panel, and
#: where each one's Approve is, newest first as the page draws them.
NOTICES = """(() => ({
  mode: document.body.dataset.mode,
  panel: !document.querySelector('[data-surface="approvals"]').hidden,
  ids: [...document.querySelectorAll('#approval-notices .approval')].map(a => a.dataset.approval),
  approve: [...document.querySelectorAll('#approval-notices .approval button.approve')].map(b => {
    const r = b.getBoundingClientRect();
    return {x: r.x + r.width / 2, y: r.y + r.height / 2};
  }),
}))()"""

#: The notice cards floated into #notify-stack (stream.js toastNotice): each one's
#: body, and the centre of the newest.
NOTICE_TOASTS = """(() => {
  const all = [...document.querySelectorAll('#notice-toasts .notice-toast')];
  const r = all[0] && all[0].getBoundingClientRect();
  return {bodies: all.map(c => c.querySelector('.body').textContent),
          x: r && r.x + r.width / 2, y: r && r.y + r.height / 2};
})()"""

#: The shown terminal's centre, its maximise button, and whether it holds the
#: keyboard.
TERM_FOCUS = """(() => {
  const s = document.querySelector('#terminal-screen .term-tab:not([hidden]) .xterm-screen');
  const m = document.getElementById('terminal-max').getBoundingClientRect();
  const r = s && s.getBoundingClientRect();
  const a = document.activeElement;
  return {x: r && r.width && r.x + r.width / 2, y: r && r.y + r.height / 2,
          mx: m.x + m.width / 2, my: m.y + m.height / 2,
          focused: document.getElementById('terminal-screen').contains(a),
          active: a && (a.tagName + '.' + a.className)};
})()"""

BUTTON = """(() => {
  // The one on screen: the Approvals panel may sit on no page, its cards floated instead.
  const b = [...document.querySelectorAll('.approval button.approve')].find((x) => x.checkVisibility());
  if (!b) return null;
  const r = b.getBoundingClientRect();
  return {x: r.x + r.width / 2, y: r.y + r.height / 2, label: b.textContent};
})()"""

# Text alone cannot prove a control is reachable rather than merely present and
# stacked under something else — these are what the layout leg reads instead.
HEAD_RECTS = """(() => {
  const rectOf = (id) => {
    const el = document.getElementById(id);
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return {x: r.x, y: r.y, right: r.right, width: r.width, height: r.height,
            inHeader: !!el.closest('header')};
  };
  const mode = document.querySelector('#modes button[data-mode]');
  const m = mode && mode.getBoundingClientRect();
  // The pencil is in the window menu: the row's own button is the menu's.
  return {win: rectOf('head-win'), mic: rectOf('head-mic'), dnd: rectOf('head-dnd'), dock: rectOf('dock'),
          mode: m && {y: m.y, height: m.height}};
})()"""
HEAD_MIC_CENTER = """(() => {
  const r = document.getElementById('head-mic').getBoundingClientRect();
  return {x: r.x + r.width / 2, y: r.y + r.height / 2};
})()"""
# The pencil lives in the window menu (index.html #head-win-menu): opened by a click, as
# the hover would, before its place is read.
HEAD_EDIT_CENTER = """(() => {
  if (document.getElementById('head-win-menu').hidden) document.getElementById('head-win').click();
  const r = document.getElementById('head-edit').getBoundingClientRect();
  return {x: r.x + r.width / 2, y: r.y + r.height / 2};
})()"""
HEAD_MENU_CLOSE = """(() => {
  if (!document.getElementById('head-win-menu').hidden) document.getElementById('head-win').click();
})()"""


def press_pencil(cdp) -> dict:
    """Edit mode's pencil pressed where the owner presses it: the menu opened, the pencil
    clicked, the menu closed and the pointer moved off it, so its hover holds nothing open."""
    pos = cdp.evaluate(HEAD_EDIT_CENTER)
    cdp.click(pos["x"], pos["y"])
    cdp.evaluate(HEAD_MENU_CLOSE)
    cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=0, y=0)
    return pos
POWER_STATE = """(() => {
  const b = document.getElementById('head-power'), l = document.getElementById('head-power-label');
  const br = b.getBoundingClientRect(), lr = l.getBoundingClientRect();
  const hit = l.hidden ? null
    : document.elementFromPoint(lr.x + lr.width / 2, lr.y + lr.height / 2);
  return {button: {cx: br.x + br.width / 2, cy: br.y + br.height / 2, bottom: br.bottom,
                   right: br.right, groupRight: b.parentElement.getBoundingClientRect().right},
          label: {top: lr.top, left: lr.left, right: lr.right},
          viewport: document.documentElement.clientWidth,
          text: l.textContent, hidden: l.hidden, armed: b.classList.contains('armed'),
          clipped: l.scrollWidth > l.clientWidth + 1, onTop: hit === l,
          at: hit && hit !== l ? `${hit.tagName}#${hit.id}.${hit.className}` : null,
          color: getComputedStyle(l).color, fill: getComputedStyle(l).backgroundColor};
})()"""
TOASTS_AND_SAY = "[window.__toasts, document.getElementById('dock-say').textContent]"
DND_STATE = """(() => {
  const b = document.getElementById('head-dnd'), r = b.getBoundingClientRect();
  const hit = (id) => { const o = document.getElementById(id).getBoundingClientRect();
    return r.left < o.right && o.left < r.right && r.top < o.bottom && o.top < r.bottom; };
  return {cx: r.x + r.width / 2, cy: r.y + r.height / 2, w: r.width,
          on: b.classList.contains('on'), pressed: b.getAttribute('aria-pressed'),
          color: getComputedStyle(b).color, amber: (p => { p.style.color = 'rgb(var(--amber))';
            document.body.append(p); const c = getComputedStyle(p).color; p.remove(); return c; })(document.createElement('i')),
          touches: {music: hit('head-music'), power: hit('head-power')}};
})()"""
HEAD_MIC_STATE = ("(() => ({recording: document.getElementById('head-mic')"
                   ".classList.contains('recording')}))()")
#: The line under the face, which is where a recording is read from across the
#: room — the compose box holds the same words, but small and at the far edge.
DOCK_SAY = "(() => document.getElementById('dock-say').textContent)()"
#: Cleared and blurred by hand once the voice leg has graded it: a focused
#: textarea swallows the single-key mode switches the palette leg presses
#: further down.
COMPOSE_VALUE = "(() => document.getElementById('compose-input').value)()"
SEND_LABEL = "document.getElementById('compose-send').textContent"
PRESS_SEND = "document.getElementById('compose-send').click()"
SET_COMPOSE = "document.getElementById('compose-input').value = %s"
COMPOSE_ENTER = ("document.getElementById('compose-input').dispatchEvent(new KeyboardEvent('keydown',"
                 " {key: 'Enter', bubbles: true}))")
RESEARCH_STOPS = ("['compose-stop-research', 'research-stop'].map(id =>"
                  " getComputedStyle(document.getElementById(id)).display)")
CLEAR_COMPOSE = ("(() => { const b = document.getElementById('compose-input');"
                 " b.value = ''; b.blur(); return document.activeElement.tagName; })()")
EDIT_STATE = "(() => (document.body.dataset.edit || null))()"
#: The inline fields edit mode opened for a rename or a text box, their
#: values, and whether one of them holds the keyboard; null when none is open.
INLINE_FIELDS = """(() => {
  const f = [...document.querySelectorAll('.edit-inline input')];
  return f.length ? {n: f.length, values: f.map((i) => i.value),
                     focused: f.includes(document.activeElement)} : null;
})()"""
#: prompt() blocks WebKitGTK's renderer main thread and freezes the cockpit
#: window; the headless browser would survive one, so the stub counts calls.
STUB_PROMPT = ("window.__prompted = 0;"
               " window.prompt = () => { window.__prompted++; return null; }; null")

# Text is the right tool here too: gs-x/gs-y are plain attributes GridStack
# writes on the item itself, and this is the owner's own hard requirement —
# deleting one item must leave every other item's rectangle untouched
# (float:true, LAYOUT.md) — read straight off them, hidden items excluded
# since a page's own set changes are what this whole leg is grading.
ITEM_RECTS = """(() => {
  const out = {};
  for (const el of document.querySelectorAll('.grid-stack-item')) {
    if (el.hidden) continue;
    out[el.dataset.surface] = {x: el.getAttribute('gs-x'), y: el.getAttribute('gs-y')};
  }
  return out;
})()"""
# The history panel's own delete "x": cockpit's layout (TEST_LAYOUT) sits it
# at x9/y9, boxed in above by the ledger panel, below by replay and left by
# trust, so the hole it leaves has exactly one shape to grow back into —
# which is what makes "click the plus, add it back" a check with one right
# answer instead of an approximate one.
HISTORY_DEL = """(() => {
  const el = document.querySelector('[data-surface="history"]');
  const b = el && el.querySelector('.edit-del');
  if (!b) return null;
  const r = b.getBoundingClientRect();
  return {x: r.x + r.width / 2, y: r.y + r.height / 2};
})()"""
# The exact pixel centre of the cell history just vacated, off GridStack's
# own cellWidth()/getCellHeight() — the same math edit.js itself uses to
# place its "+", so a real mouse move can land on the same cell it would.
HOLE_CENTER = """(() => {
  const g = document.getElementById('grid').gridstack;
  const r = document.getElementById('grid').getBoundingClientRect();
  const cw = g.cellWidth(), ch = g.getCellHeight();
  return {x: r.left + 9 * cw + cw / 2, y: r.top + 9 * ch + ch / 2};
})()"""
GRID_SETTLED = """(() => {
  const g = document.getElementById('grid');
  return Math.abs(g.getBoundingClientRect().height - parseFloat(g.style.height)) < 1;
})()"""
ADD_BTN_CENTER = """(() => {
  const b = document.getElementById('edit-add');
  if (b.hidden) return null;
  const r = b.getBoundingClientRect();
  return {x: r.x + r.width / 2, y: r.y + r.height / 2};
})()"""
#: Which cell the "+" is currently drawn over, and how far down the deepest
#: panel reaches — a "+" anywhere above that row says nothing about whether a
#: panel can be added below everything.
ADD_BELOW_CELL = """(() => {
  const b = document.getElementById('edit-add');
  if (b.hidden) return null;
  const gs = document.getElementById('grid').gridstack;
  const r = b.getBoundingClientRect();
  const cell = gs.getCellFromPixel({left: r.x + r.width / 2, top: r.y + r.height / 2}, true);
  return {x: cell.x, y: cell.y, deep: gs.engine.getRow()};
})()"""
#: A text box's pencil: on screen in edit mode, and standing right of the words
#: it edits rather than floating over them like the panel "x".
BAND_PEN = f"""(() => {{
  const el = document.querySelector('[data-surface="{BAND}"]');
  const pen = el && el.querySelector('.edit-text');
  if (!pen) return null;
  const r = pen.getBoundingClientRect();
  const words = el.querySelector('span') || el;
  return {{l: r.left, w: r.width, h: r.height, wordsRight: words.getBoundingClientRect().right}};
}})()"""
PICKER_ITEMS = """(() => {
  const p = document.getElementById('edit-picker');
  if (p.hidden) return null;
  return [...p.children].filter((li) => !li.matches('.picker-group')).map((li) => li.textContent);
})()"""
#: The picker as the owner reads it: each heading with the entries under it, in
#: order, an entry as [label, the category its dim suffix names]. Entries above
#: the first heading go under null.
PICKER_GROUPS = """(() => {
  const p = document.getElementById('edit-picker');
  if (p.hidden) return null;
  const groups = [[null, []]];
  for (const li of p.children) {
    if (li.matches('.picker-group')) groups.push([li.textContent, []]);
    else groups[groups.length - 1][1].push([li.textContent, li.dataset.category || null]);
  }
  return groups[0][1].length ? groups : groups.slice(1);
})()"""
#: Each grid panel's picker label against the category its section declares,
#: read with edit.js's own label rule (the heading's first text node).
PANEL_CATEGORIES = """(() => Object.fromEntries([...document.querySelectorAll('#grid > [data-category]')]
  .map((el) => {
    const h2 = el.querySelector('h2');
    const t = [...(h2.querySelector(':scope > .h2-title') || h2).childNodes]
      .find((n) => n.nodeType === Node.TEXT_NODE);
    return [t ? t.textContent.trim() : el.dataset.surface, el.dataset.category];
  })))()"""
# The picker overflows past its own max-height once enough surfaces are
# unplaced (every board tile, on a fresh cockpit page, is): a raw rect on an
# entry scrolled out of that clip would click whatever real content sits at
# that page position instead, so this scrolls it into view first — what a
# real pointer would need too, not a fake-test-only step.
PICK_ENTRY = """((label) => {
  const p = document.getElementById('edit-picker');
  if (p.hidden) return null;
  const li = [...p.children].find((li) => !li.matches('.picker-group') && li.textContent === label);
  if (!li) return null;
  li.scrollIntoView({block: 'nearest'});
  const r = li.getBoundingClientRect();
  return {x: r.x + r.width / 2, y: r.y + r.height / 2};
})"""

LOAD_REPLAY = "(() => { document.getElementById('replay-load').click(); return true; })()"
# Loading a replay opens the reader over the page. An open <dialog> makes
# everything behind it inert, so the check reads it and then closes it — the
# clicks that follow would otherwise land on nothing and report the page broken.
READER = """(() => {
  const d = document.getElementById('reader');
  return {open: d.open, title: document.getElementById('reader-title').textContent,
          turns: d.querySelectorAll('.turn').length};
})()"""
CLOSE_READER = "(() => { document.getElementById('reader-close').click(); return true; })()"

# Every section the socket fills, keyed by one id inside it. This is the roster
# both probes below and the closing count read, so a new surface is added here
# once, not in three places.
MODE_IDS = ["strip", "transcript", "stream", "page", "approvals", "senses-body",
            "panels", "ledger-body", "trust-dial", "replay-scrubber",
            "terminal-screen", "research-list", "jobs-list",
            *(["prospects-sources-list"] if HAVE_PROSPECTS else []), "inbox-list"]

# The mode shell's one table, keyed by the id the socket fills inside each
# panel — the expectation below is derived from this, never written out a
# second time. Phase 2 moved that table off data-modes and into layout.js's
# fetched document: 'strip' lives in <header>, never a GridStack item, so it
# is on every page by construction; every other id's nearest [data-surface]
# names the layout item, and the pages that carry that surface are what
# 'visible' is checked against. Visible means it has a box: hidden panels
# keep their content and their id but no layout.
#: How the Today panel's stage sits: `line` the day line spanning the stage and drawn at
#: its own size (no stretched canvas), `centred` the block under the heading centred to
#: within 24px (the stage's top gap against the last shown row's bottom gap), `clear`
#: the time centred in the stage and above the line, the handles right of it and inside
#: the stage, a shown quote left of it.
DAWN_FIT = """(() => { const st = document.querySelector('.dawn-stage'),
  b = st.getBoundingClientRect(),
  c = document.getElementById('day-line'), cb = c.getBoundingClientRect(),
  core = st.querySelector('.dawn-core').getBoundingClientRect(),
  hd = document.getElementById('drawer-handles').getBoundingClientRect(),
  q = document.getElementById('direction-quote').getBoundingClientRect(),
  body = st.parentElement.getBoundingClientRect(),
  shown = [...st.parentElement.children].filter((c) => c.checkVisibility()
    && getComputedStyle(c).position !== 'absolute'),
  last = shown[shown.length - 1].getBoundingClientRect(),
  above = b.top - body.top, below = body.bottom - last.bottom;
  return {w: cb.width, canvas: c.width, above, below,
   line: cb.width >= b.width - 26 && Math.abs(c.width - cb.width * devicePixelRatio) <= 1,
   centred: Math.abs(above - below) <= 24,
   clear: Math.abs((core.left + core.right) / 2 - (b.left + b.right) / 2) <= 2
    && core.bottom <= cb.top && hd.left >= core.right && hd.right <= b.right + 1
    && (!q.width || q.right <= core.left)}; })()"""


MODE_TABLE = """(() => {
  const ids = """ + json.dumps(MODE_IDS) + """;
  const pages = window.HaiLayout.pages;
  const allPageIds = pages.map(p => p.id);
  const table = {};
  for (const id of ids) {
    if (id === 'strip') { table[id] = allPageIds; continue; }
    const surface = document.getElementById(id).closest('[data-surface]')?.dataset.surface;
    table[id] = surface
      ? pages.filter(p => p.items.some(it => it.surface === surface)).map(p => p.id)
      : null;
  }
  return {
    table,
    buttons: [...document.querySelectorAll('#modes button[data-mode]')].map(b => {
      const r = b.getBoundingClientRect();
      return {mode: b.dataset.mode, x: r.x + r.width / 2, y: r.y + r.height / 2};
    }),
  };
})()"""

MODE_STATE = """(() => ({
  mode: document.body.dataset.mode,
  stored: localStorage.getItem('pronis.mode'),
  active: [...document.querySelectorAll('#modes button.active')].map(b => b.dataset.mode),
  visible: """ + json.dumps(MODE_IDS) + """
    .filter(id => document.getElementById(id).getClientRects().length > 0),
  panels: [...document.querySelectorAll('#panels .a2ui-heading')].map(h => h.textContent),
}))()"""

SCRUB_TO_START = """(() => {
  const s = document.getElementById('replay-scrubber');
  s.value = 0;
  s.dispatchEvent(new Event('input'));
  return document.getElementById('replay-event').textContent;
})()"""


#: Holds the first `sessions` frame of each WebSocket opened after it runs (and every frame
#: behind it on that socket, so a socket keeps its own order) until `__releaseLists()`;
#: `__playReads` is what the history's first ▶/↗ button read after each change to its rows.
HOLD_FIRST_LIST = """(() => {
  const native = Object.getOwnPropertyDescriptor(WebSocket.prototype, 'onmessage');
  const Base = WebSocket, held = [];
  window.__playReads = [];
  new MutationObserver(() => window.__playReads.push(
    document.querySelector('#history .session-play')?.textContent)).observe(
    document.getElementById('history'), {childList: true, subtree: true});
  window.WebSocket = class extends Base {
    constructor(...a) {
      super(...a);
      let queue = null, seen = false;
      Object.defineProperty(this, 'onmessage', {configurable: true, get: () => native.get.call(this),
        set: (f) => native.set.call(this, f && ((ev) => {
          if (queue) { queue.push(ev); return; }
          if (!seen && String(ev.data).includes('"sessions"')) {
            seen = true; queue = [ev]; held.push(() => { const q = queue; queue = null; q.reduce((p, e) => p.then(() => f.call(this, e)), Promise.resolve()); });
            return;
          }
          f.call(this, ev);
        }))});
    }
  };
  window.__releaseLists = () => { window.WebSocket = Base; const n = held.length; held.splice(0).forEach((r) => r()); return n; };
})()"""


def until(fn, want, seconds=20.0):
    deadline = time.time() + seconds
    value, pause = None, 0.02
    while time.time() < deadline:
        value = fn()
        if value is not None and want(value):
            return value
        # Most answers land within a frame or two: poll fast first, then back off to a quarter second.
        time.sleep(pause)
        pause = min(pause * 2, 0.25)
    return value


def until_none(fn, seconds=20.0):
    """until for a thing that should go away: None once it has, else its last value.
    `until` skips None as "not answered yet", so waiting there for None sat out the whole
    timeout on every pass (six checks, 28 s a run, 2026-12-07). Not for a poll that spans a
    reload, where None means the old page is gone, not the thing."""
    deadline = time.time() + seconds
    value, pause = fn(), 0.02
    while value is not None and time.time() < deadline:
        time.sleep(pause)
        pause = min(pause * 2, 0.25)
        value = fn()
    return value


def dismiss_setup(cdp) -> bool:
    """Close the setup card the way the owner does, with its own ×. A box that
    was never finished raises it on every load and it floats over the page's
    top-right corner, so anything clicked there is clicked on the card instead.
    True once the card is gone, False if it offered no × to click.

    The × is waited for, as the card draws only once the gateway relays the setup state;
    two loaded gates failed here (2026-12-02) before the two cases were told apart."""
    pos = until(lambda: cdp.evaluate(DISMISS_SETUP), lambda p: True)
    if not pos:
        return False
    for _ in range(3):
        cdp.click(pos["x"], pos["y"])
        gone = until(lambda: cdp.evaluate(
            "(() => document.getElementById('setup').hidden)()"), lambda v: v is True, 3)
        if gone is True:
            return True
        # A click on the × left the card up once in some 27 integration runs (2026-12-02),
        # cause not caught: say what was under the click, then click where the × is now.
        print("the setup card stayed after a click on its ×: clicked, × now, under the click:",
              pos, cdp.evaluate(DISMISS_SETUP), cdp.evaluate(
            "(() => { const p = " + json.dumps(pos) + "; const e = document.elementFromPoint(p.x, p.y);"
            " return [e && (e.id || e.className || e.tagName), e && e.closest('#setup') !== null,"
            " [...document.querySelectorAll('#setup .chip b')].map(b => b.textContent),"
            " document.getElementById('notify-stack')?.children.length]; })()"))
        pos = cdp.evaluate(DISMISS_SETUP)
        if not pos:
            return True
    print("the setup card's × was clicked three times, and the card stayed")
    return False


def chrome_binary() -> str:
    """Playwright's headless shell, and the reason every launch says --no-sandbox.

    Measured 2026-09-08 on this box: kernel.apparmor_restrict_unprivileged_userns
    is 1, so only a binary with an AppArmor profile (/etc/apparmor.d/chrome, i.e.
    /usr/bin/google-chrome) may open an unprivileged user namespace. Nothing under
    ~/.cache has a profile, so this binary's own sandbox aborts before it paints —
    exit 133 here, 134 for the full chromium, with or without the GPU flags.
    Dropping the flag does not harden the check, it disables it.
    """
    # Every launch inherits this: Chromium's Vulkan loader otherwise opens the NVIDIA
    # driver and wakes a suspended card it never renders on (gpu-quiet.sh, 2026-10-16).
    os.environ.setdefault("VK_LOADER_DRIVERS_DISABLE", "*nvidia*")
    cache = Path.home() / ".cache/ms-playwright"
    found = sorted(cache.glob("chromium_headless_shell-*/chrome-headless-shell-linux64/"
                              "chrome-headless-shell"))
    if not found:
        sys.exit("FAIL: chrome-headless-shell not found under ~/.cache/ms-playwright")
    return str(found[-1])


def main() -> int:
    server = QuietServer(("127.0.0.1", PORT), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()

    profile = tempfile.mkdtemp(prefix="cockpit-profile-")
    shot = Path(tempfile.gettempdir()) / "cockpit-selftest.png"
    browser = subprocess.Popen(
        [chrome_binary(), "--headless=old", "--no-sandbox", "--disable-crash-reporter",
         # A check plays the morning music; it must never reach the speakers. Nor the box's
         # sound server at all: a fake output still runs the mic's audio callbacks, where
         # PipeWire stuck in D state starved them ("no voice frame", 2026-11-1x).
         "--mute-audio", "--disable-audio-output",
         # Skia's software raster, not GL emulated by swiftshader: the page draws no WebGL,
         # and swiftshader cost ~3 s a frame at load 20, more than half the leg (2026-11-18).
         "--ozone-platform=headless", "--disable-gpu", "--hide-scrollbars",
         # A headless profile has no getUserMedia permission prompt to answer
         # and no real microphone either; these two make the mic leg exercise
         # avatar/mic.js's real capture path against a synthesized device
         # rather than skip it or hang waiting on a dialog that never appears.
         "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream",
         "--window-size=1440,900", f"--user-data-dir={profile}",
         f"--remote-debugging-port={DEBUG_PORT}",
         "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        target = until(lambda: devtools_target(), lambda v: bool(v), 20)
        if not target:
            return fail("devtools never came up")
        cdp = CDP(target)
        cdp.call("Page.enable")
        cdp.call("Runtime.enable")
        # At DOMContentLoaded no layout has resolved yet (layout.js waits on a
        # fetch and the gateway's answer), so every panel still sits in plain
        # document flow: any of them visible then is the stacked, unplaced
        # dashboard the owner saw flash before the real one. It runs in every
        # later document too, and not every page the run opens has a #grid.
        # layout.js keeps the last layout the gateway confirmed and paints it
        # before the next answer; every leg but the cached-layout one grades a
        # load without that copy, since the fake's saves and reads never agree
        # (a real gateway answers what it saved). That leg also records what the
        # page posts to the window, and whether the grid was placed by then.
        cdp.call("Page.addScriptToEvaluateOnNewDocument", source="""
          // Morning's first-open-of-the-day redirect depends on the clock;
          // every leg here grades the page as if today had already begun.
          try { localStorage.setItem("pronis.dawn", new Date().toDateString()); } catch {}
          // ...and as the morning, whatever the hour: the evening is graded on its own.
          try { localStorage.setItem("pronis.phase", "dawn"); } catch {}
          // The Messages iframe is about:blank until Cinny loads and inherits this
          // origin: only the top page may wipe the layout copy.
          if (window.top !== window) {
          } else if (!location.search.includes("keep-layout")) {
            try { localStorage.removeItem("pronis.layout"); } catch {}
          } else {
            window.__posted = [];
            window.webkit = {messageHandlers: {hai: {postMessage: (m) => window.__posted.push(
              {...m, grid: !!document.querySelector("#grid.grid-stack [data-surface][gs-x]")})}}};
          }
          document.addEventListener("DOMContentLoaded", () => {
            // swiftshader redraws a backdrop-filter over the whole window on
            // the CPU for every screenshot: with the reader open one took
            // over 20s and the next devtools call timed out. The blur is
            // decoration nothing here grades.
            const calm = document.createElement("style");
            calm.textContent = "*, *::backdrop { backdrop-filter: none !important; }";
            document.head.append(calm);
            // The page's monospace resolves to whatever font the box has installed, and the
            // header's fold steps flipped between two boxes' gates: every box grades one file.
            const mono = document.createElement("style");
            mono.textContent = '@font-face { font-family: "Gate Mono";'
              + ' src: url("/fixtures/gate-mono.ttf"); }'
              + ' :root { --mono: "Gate Mono", monospace !important; }';
            document.head.append(mono);
            const grid = document.getElementById("grid");
            if (!grid) return;
            window.__preLayoutVisible = [...grid.children]
              .filter((el) => el.getClientRects().length
                && getComputedStyle(el).visibility !== "hidden")
              .map((el) => el.dataset.surface || el.id || el.tagName);
          });""")
        # `mode=cockpit` explicitly: this run grades the nine socket-fed
        # surfaces, and the page now opens on `board` (the tiles hai-os's
        # observability snapshot fills, which need no gateway). A surface
        # outside the current mode is hidden, so the mode the test needs is
        # the test's to ask for rather than the page's default to supply.
        cdp.call("Page.navigate",
                 url=f"http://127.0.0.1:{PORT}/?gw=ws://127.0.0.1:{PORT}/ws"
                     "&token=selftest&mode=cockpit&answer-timeout=10000&poll-ms=300")
        before = until(lambda: cdp.evaluate(SUMMARY),
                       lambda s: len(s["approvals"]) == 2 and len(s["rows"]) >= 8
                       and len(s["senses"]) >= 1 and len(s["panels"]) >= 1
                       and len(s["page"]["stats"]) >= 2
                       # Graded after the side column's refit: see integration/selftest.py.
                       and s["trust"]["clipped"] <= 0
                       # Each panel's frame lands on its own; under load one (trust)
                       # arrived after the rest had and was graded empty.
                       and not check_render(s))
        problems = check_render(before) + check_page_valid(before) + cdp.errors
        if problems:
            return fail("; ".join(problems), before)
        # The drops button shows the hidden drop row, and a second press hides it again.
        drops = cdp.evaluate("""(() => { const b = document.getElementById('senses-drops');
          const rows = () => [...document.querySelectorAll('#senses-body tr')].map(
            tr => tr.children[3].textContent);
          b.click(); const shown = [rows(), b.textContent];
          b.click(); return [shown, [rows(), b.textContent]]; })()""")
        if drops != [[["react ×2", "drop"], "hide drops"], [["react ×2"], "1 dropped"]]:
            return fail(f"senses drops toggle wrong: {drops}")
        unplaced = cdp.evaluate("window.__preLayoutVisible")
        if unplaced is None or unplaced:
            return fail(f"panels painted before the layout placed them: {unplaced}")

        # Phase 3: the page asked the gateway for the owner's layout and
        # rendered that document, not the shipped default — proven by the
        # two panels TEST_LAYOUT swapped landing at their swapped rectangles.
        rects = until(lambda: cdp.evaluate(LAYOUT_RECTS),
                      lambda r: r["talk"] and r["talk"]["x"] != "0", 5)
        want = {"talk": {"x": "3", "y": "0"}, "activity": {"x": "0", "y": "0"}}
        if rects != want:
            return fail(f"page rendered the default layout, not the stored one: "
                        f"got {rects}, wanted {want}")
        # And asked for it first: the gateway answers one connection's frames
        # in order, so anything asked before it delays the whole dashboard.
        typed = until(lambda: list(page_frames[-1]), lambda f: "transcripts" in f, 5)
        if not typed or typed[0] != "layout":
            return fail(f"the layout was not the first thing the page asked the gateway: {typed}")

        # A page is drawn where its document says, and stays there through the
        # refit that follows a page switch a frame later: Research leaves a
        # hole under Memory, and a refit that repacks the grid (GridStack
        # compacts on any maxRow it is handed) slides a panel into it. In edit
        # mode that repacked page is what gets saved. Research, not Setup: Setup
        # is a long page (rows 0, scrolled), and this leg is about a fitted one.
        cdp.evaluate("document.querySelector('#modes button[data-mode=\"research\"]').click()")
        time.sleep(0.5)  # past the two animation frames showPage waits to refit
        # Under load the header's last refit landed past 3s, every panel 3px low (2026-10-23).
        placed = until(lambda: cdp.evaluate(PLACEMENT), lambda p: p and p["off"] == [], 20)
        if not placed or placed["off"] != []:
            return fail(f"Research's panels are not where its document puts them: "
                        f"{placed and placed['off']}")
        # GridStack's layout cost is paid only in edit mode (layout.js
        # setEditing): outside it, CSS places the page. Entering starts one and
        # leaving drops it, and the panels land back exactly where they were.
        if placed["gs"]:
            return fail("GridStack is running outside edit mode")
        cdp.evaluate("document.getElementById('head-edit').click()")
        # Settled, not first read: edit mode's header buttons rewrap the
        # header and the page refits a frame later.
        editing = until(lambda: cdp.evaluate(PLACEMENT),
                        lambda p: p["gs"] and p["off"] == [], 3)
        if not editing["gs"] or editing["off"] != []:
            return fail("entering edit mode did not hand Research to GridStack in place: "
                        f"{editing}")
        # A panel stretched below a fitted page's rows, the way the owner puts
        # one under the others to scroll down to it, leaves rows and the cell
        # height alone: growing rows to cover it squeezed every panel on the
        # page into the window instead (the Coding page, rows 12 to 17).
        excursion = cdp.evaluate("""(() => {
          const page = window.HaiLayout.pages.find((p) => p.id === "research");
          const it = page.items.find((i) => i.y + i.h === page.rows);
          const el = document.querySelector(`[data-surface="${it.surface}"]`);
          const g = document.getElementById("grid").gridstack, before = page.rows;
          const cell = g.getCellHeight();
          g.update(el, {h: it.h + 5});
          const grown = {rows: page.rows, cell: g.getCellHeight(),
                         deep: Math.max(...page.items.map((i) => i.y + i.h))};
          g.update(el, {h: it.h});
          return {before, cell, grown, after: page.rows};
        })()""")
        rows_before = excursion["before"]
        grown = excursion["grown"]
        if (grown["deep"] != rows_before + 5 or grown["rows"] != rows_before
                or grown["cell"] != excursion["cell"] or excursion["after"] != rows_before):
            return fail(f"a panel stretched below Research's rows squeezed the page: {excursion}")
        # The stretch animated #grid's height; leaving mid-animation reads the
        # panels 3px off where they come to rest.
        until(lambda: cdp.evaluate(GRID_SETTLED), lambda v: v, 5)
        cdp.evaluate("document.getElementById('head-edit').click()")
        # Within a pixel: GridStack's teardown leaves sub-pixel drift (6 ->
        # 6.0019) that no eye sees and an exact compare fails on.
        def back_in_place(p: dict) -> bool:
            return p["rects"].keys() == placed["rects"].keys() and all(
                abs(x - y) <= 1 for k in placed["rects"]
                for x, y in zip(p["rects"][k], placed["rects"][k], strict=True))

        # Settled, as on entering: under the gate's load the header's refit
        # after leaving landed after the first read, every panel 3px low.
        left = until(lambda: cdp.evaluate(PLACEMENT),
                     lambda p: not p["gs"] and back_in_place(p), 5)
        if left["gs"]:
            return fail("GridStack is still running after leaving edit mode")
        if not back_in_place(left):
            return fail(f"leaving edit mode moved Research's panels: "
                        f"{placed['rects']} -> {left['rects']}")
        # Leaving edit mode saves the document (edit.js persistNow); drained
        # here so the save leg below reads only the frame it sends itself.
        until(lambda: layout_frames, lambda f: bool(f), 5)
        layout_frames.clear()
        cdp.evaluate("document.querySelector('#modes button[data-mode=\"cockpit\"]').click()")
        until(lambda: cdp.evaluate("document.body.dataset.mode"), lambda m: m == "cockpit", 5)

        # An activity row's text starts beside its label, inside the panel, and
        # holds its 300-char cap; a click opens it onto the whole text, and a
        # second click closes it again.
        # On a page with Activity the setup card floats over the top of its rows (#notify-stack);
        # the rows are graded with the cards out of the way, as the Prospects controls are,
        # until the model legs read the card's key field (below).
        # The card keeps to that column, below the heading: wider, it covered the Stop of the
        # terminal beside Activity (owner, 2026-12-08).
        in_column = ("(() => { const s = document.getElementById('setup').getBoundingClientRect();"
                     " const a = document.querySelector('[data-surface=activity]');"
                     " const p = a.getBoundingClientRect(), h = a.querySelector(':scope > h2').getBoundingClientRect();"
                     " return s.width > 0 && s.left >= p.left && s.right <= p.right && s.top >= h.bottom; })()")
        column = until(lambda: cdp.evaluate(in_column), bool, 5)
        if not column:
            return fail("the setup card is not in the Activity panel's column, below its heading")
        shot.with_name("cockpit-setup-activity.png").write_bytes(
            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        # Dragged by its head, the card goes where it is dropped and the place is saved; a
        # double-click on the head puts it back in the column (owner, 2026-12-08).
        card = ("(() => { const r = document.getElementById('setup').getBoundingClientRect(),"
                " l = document.querySelector('#setup .setup-head .chip-label').getBoundingClientRect();"
                " return {left: r.left, top: r.top, x: l.left + l.width / 2, y: l.top + l.height / 2,"
                " saved: localStorage.getItem('pronis.setup.place')}; })()")
        start = cdp.evaluate(card)
        dx, dy = (-200 if start["left"] > 300 else 200), 150
        cdp.drag(start["x"], start["y"], dx, dy)
        moved = until(lambda: cdp.evaluate(card), lambda c: c["saved"], 5)
        if (not moved["saved"] or abs(moved["left"] - start["left"] - dx) > 2
                or abs(moved["top"] - start["top"] - dy) > 2):
            return fail(f"dragging the setup card by its head did not move it {dx},{dy} and save "
                        f"the place: {start} -> {moved}")
        shot.with_name("cockpit-setup-moved.png").write_bytes(
            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        cdp.double_click(moved["x"], moved["y"])
        back = until(lambda: cdp.evaluate(in_column), bool, 5)
        if not back or cdp.evaluate(card)["saved"]:
            hit = cdp.evaluate(f"(() => {{ const e = document.elementFromPoint({moved['x']}, {moved['y']});"
                               " return e && e.closest('#setup .setup-head') ? 'head' : e && e.outerHTML.slice(0, 80); })()")
            return fail("a double-click on the moved setup card's head did not put it back in "
                        f"the Activity panel's column and forget its place: {cdp.evaluate(card)}, hit {hit}")
        cdp.evaluate("document.getElementById('notify-stack').style.display = 'none'")
        row = cdp.evaluate(TOOL_ROW)
        if not row or not row["readable"] or len(row["text"]) != 301:
            return fail("the tool row's text does not start inside the narrow activity "
                        f"panel: {row and {**row, 'text': len(row['text'])}}")
        cdp.click(row["x"], row["y"])
        row = until(lambda: cdp.evaluate(TOOL_ROW), lambda v: v and v["open"], 5)
        if not row or row["text"] != LONG_RESULT:
            return fail(f"clicking the tool row did not show its whole result: {row}")
        cdp.click(row["x"], row["y"])
        row = until(lambda: cdp.evaluate(TOOL_ROW), lambda v: v and not v["open"], 5)
        if not row or len(row["text"]) != 301:
            return fail(f"a second click did not close the tool row: {row}")
        # One row open at a time: opening another closes the tool row.
        cdp.click(row["x"], row["y"])
        until(lambda: cdp.evaluate(TOOL_ROW), lambda v: v and v["open"], 5)
        other = cdp.evaluate(OTHER_ROW_CLICK)
        row = until(lambda: cdp.evaluate(TOOL_ROW), lambda v: v and not v["open"], 5)
        if not other or not row or row["open"]:
            return fail(f"opening another row left the tool row open: {other} {row}")
        cdp.evaluate(OTHER_ROW_CLICK)  # and closed again, leaving the stream as it was

        # A row's kind is a one-glyph mark, never the word, and a notice's
        # colour is its importance (translate.importance): one notice per level,
        # the most important sent first so the newest row is not urgent. New
        # mail the dashboard read itself (translate: mail "dashboard") goes
        # first of all: an inbox tray, and the mail toggle's alone.
        send_frame(PAGE_SOCKET[0], json.dumps(
            {"type": "CUSTOM", "name": "notification", "timestamp": time.time(),
             "value": {"app": "me@example.org", "summary": "Ana", "body": "Lunch?",
                       "importance": 0, "id": 99, "mail": "dashboard", "quiet": True}}
        ).encode(), mask=False)
        for level in (3, 2, 1, 0):
            send_frame(PAGE_SOCKET[0], json.dumps(
                {"type": "CUSTOM", "name": "notification", "timestamp": time.time(),
                 "value": {"app": f"app{level}", "summary": f"level {level}", "body": "",
                           "importance": level, "id": 100 + level,
                           # app2 is a messenger's (translate.is_message): a bubble,
                           # and its app takes a click (dbus_daemon.invoke_default);
                           # app1 is work (translate.is_work): a briefcase.
                           **({"message": True, "action": "default"} if level == 2 else {}),
                           **({"message": True, "work": True} if level == 1 else {})}}
            ).encode(), mask=False)
        marks = until(lambda: cdp.evaluate(ROW_MARKS), lambda m: m and len(m["notice"]) == 5, 5)
        if not marks or len(marks["notice"]) != 5:
            return fail(f"five notices did not each get a row: {marks}")
        by_level = {n["rank"]: n for n in marks["notice"]}
        colours = {n["color"] for n in marks["notice"]}
        if (any(len(t) != 1 and t != "svg" for t in marks["text"]) or len(colours) != 4
                or by_level["3"]["color"] != marks["error"]
                or by_level["2"]["color"] != marks["approval"]
                or "for you" not in by_level["3"]["label"]
                or not by_level["2"]["label"].startswith("message")
                or not by_level["1"]["label"].startswith("work message")
                or not any(n["label"].startswith("new mail in the dashboard, to me@example.org")
                           for n in marks["notice"])):
            return fail(f"the activity marks do not tell kind and importance apart: {marks}")
        # A notice's icon only names its sender on hover: clicking it neither
        # reads the notice (which moved or hid it) nor opens it (owner's report).
        icon = ("(() => { const r = [...document.querySelectorAll('#stream .kind-notice:not(.seen)')]"
                ".find((r) => r.querySelector('.label').textContent === 'app3');"
                " const b = r.querySelector('.tag').getBoundingClientRect();"
                " return {x: b.x + b.width / 2, y: b.y + b.height / 2,"
                " tag: document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2)"
                "?.closest('.tag') === r.querySelector('.tag')}; })()")
        spot = cdp.evaluate(icon)
        if not spot or not spot["tag"]:
            return fail(f"app3's notice icon is not clickable: {spot}")
        cdp.click(spot["x"], spot["y"])
        time.sleep(0.5)
        after = cdp.evaluate("(() => { const r = [...document.querySelectorAll('#stream .kind-notice')]"
                             ".find((r) => r.querySelector('.label').textContent === 'app3');"
                             " return r && {seen: r.classList.contains('seen'),"
                             " open: r.classList.contains('open')}; })()")
        if after != {"seen": False, "open": False}:
            return fail(f"clicking a notice's icon did something: {after}")
        # The toggles beside the sort, one per kind and each on its own: with
        # the others off only that kind stays, plus the rows no toggle owns
        # (an error, a sense); the count follows what shows.
        shown = ("[...document.querySelectorAll('#stream .row')].filter(r => r.checkVisibility())"
                 ".map(r => r.dataset.kind)"
                 ".concat([document.getElementById('stream-count').textContent])")
        kinds = ("(() => { const own = ['run', 'step', 'tool', 'say', 'approval'];"
                 " const cat = r => r.dataset.notice === 'work' ? 'work'"
                 " : r.dataset.notice === 'message' ? 'messages'"
                 " : r.dataset.notice === 'mail' ? 'mail'"
                 " : r.dataset.notice === 'terminal' || own.includes(r.dataset.kind) ? 'agents'"
                 " : r.dataset.kind === 'notice' ? 'notices' : 'other';"
                 " const v = [...document.querySelectorAll('#stream .row')]"
                 ".filter(r => r.checkVisibility());"
                 " return {cats: [...new Set(v.map(cat))].sort(),"
                 " kinds: [...new Set(v.map(r => r.dataset.kind))],"
                 " n: v.length, count: document.getElementById('stream-count').textContent,"
                 " on: [...document.querySelectorAll('#stream-filter button')]"
                 ".filter(b => b.getAttribute('aria-pressed') === 'true')"
                 ".map(b => b.dataset.filter)}; })()")
        toggle = "document.querySelector('#stream-filter button[data-filter=\"{}\"]').click()"
        everything = cdp.evaluate(shown)
        # Each toggle is its icon alone: the word is the hover and the spoken name.
        pills = cdp.evaluate("[...document.querySelectorAll('#stream-filter button')].map(b =>"
                             " [!!b.querySelector('svg'), b.textContent.trim(),"
                             " b.getAttribute('aria-label'),"
                             " b.getAttribute('aria-pressed')])")
        lit = [[True, "", n, "true"] for n in ("work", "messages", "mail", "notices", "agents")]
        if pills != lit:
            return fail(f"the Activity toggles are not five lit icons: {pills}")
        start = cdp.evaluate(kinds)
        if not start or not {"agents", "mail", "messages", "notices", "work"} <= set(start["cats"]):
            return fail(f"the fixture lacks a row of each kind to toggle: {start}")

        def only(name):
            want = sorted({name} | ({"other"} & set(start["cats"])))
            return lambda v: (v and v["cats"] == want and v["on"] == [name]
                              and v["count"] == str(v["n"]))

        for name in ("work", "mail", "notices", "agents"):
            cdp.evaluate(toggle.format(name))
        got = until(lambda: cdp.evaluate(kinds), only("messages"), 5)
        if not only("messages")(got):
            return fail(f"messages alone did not leave the messages: {got}")
        # Each page's Activity keeps its own toggles: Coding's still shows
        # every kind, and coming back finds Cockpit's on the messages alone.
        filter_on = ("[document.body.dataset.mode,"
                     " [...document.querySelectorAll('#stream-filter button')]"
                     ".filter(b => b.getAttribute('aria-pressed') === 'true')"
                     ".map(b => b.dataset.filter)]")
        mode_btn = "document.querySelector('#modes button[data-mode=\"{}\"]').click()"
        for mode, want in (("coding", ["work", "messages", "mail", "notices", "agents"]),
                           ("cockpit", ["messages"])):
            cdp.evaluate(mode_btn.format(mode))
            seen = until(lambda: cdp.evaluate(filter_on), lambda v, m=mode, w=want: v == [m, w], 5)
            if seen != [mode, want]:
                return fail(f"the {mode} page's Activity did not keep its own toggles: {seen}")
        # One kind hidden comes back as that kind, not as the old cycling
        # button's choice of the same name ("messages" once hid the other two).
        for name in ("work", "mail", "notices", "agents", "messages"):
            cdp.evaluate(toggle.format(name))
        for mode, want in (("coding", ["work", "messages", "mail", "notices", "agents"]),
                           ("cockpit", ["work", "mail", "notices", "agents"])):
            cdp.evaluate(mode_btn.format(mode))
            seen = until(lambda: cdp.evaluate(filter_on), lambda v, m=mode, w=want: v == [m, w], 5)
            if seen != [mode, want]:
                return fail(f"messages alone hidden did not come back as such on {mode}: {seen}")
        for name in ("messages", "work", "mail", "notices", "agents"):
            cdp.evaluate(toggle.format(name))
        cdp.evaluate(toggle.format("messages"))
        cdp.evaluate(toggle.format("notices"))
        got = until(lambda: cdp.evaluate(kinds), only("notices"), 5)
        if not only("notices")(got):
            return fail(f"notices alone did not leave the other notices: {got}")
        cdp.evaluate(toggle.format("notices"))
        cdp.evaluate(toggle.format("agents"))
        got = until(lambda: cdp.evaluate(kinds), only("agents"), 5)
        if not only("agents")(got) or not {"run", "tool"} <= set(got["kinds"]):
            return fail(f"agents alone did not leave the agents' rows: {got}")
        cdp.evaluate(toggle.format("agents"))
        cdp.evaluate(toggle.format("work"))
        got = until(lambda: cdp.evaluate(kinds), only("work"), 5)
        if not only("work")(got):
            return fail(f"work alone did not leave the work messages: {got}")
        cdp.evaluate(toggle.format("work"))
        cdp.evaluate(toggle.format("mail"))
        got = until(lambda: cdp.evaluate(kinds), only("mail"), 5)
        if not only("mail")(got):
            return fail(f"mail alone did not leave the mail: {got}")
        for name in ("work", "messages", "notices", "agents"):
            cdp.evaluate(toggle.format(name))
        if until(lambda: cdp.evaluate(shown), lambda v: v == everything, 5) != everything:
            return fail("the toggles did not come back to every row")
        # A notice's line is its icon and its text: the app's name is the hover.
        label = cdp.evaluate("(() => { const r = document.querySelector('#stream .kind-notice');"
                             " return [r.querySelector('.label').checkVisibility(),"
                             " r.querySelector('.tag').getAttribute('aria-label')]; })()")
        if not label or label[0] or " from app" not in label[1]:
            return fail(f"a notice still shows its app's name beside the icon: {label}")
        # The line under the face holds the most personal notice not yet seen.
        top = until(lambda: cdp.evaluate(DOCK_SAY), lambda t: t == "app3: level 3", 5)
        if top != "app3: level 3":
            return fail(f"the line does not hold the highest-ranked notice: {top!r}")
        # Seen where it was sent: app3 closed its own card (the daemon's id for
        # it), so that row alone dims. The cockpit coming on screen ("before")
        # is not reading a row, and dims none.
        for seen in ({"before": time.time() + 60}, {"id": 103}):
            send_frame(PAGE_SOCKET[0], json.dumps(
                {"type": "CUSTOM", "name": "notification.seen", "value": seen}).encode(),
                mask=False)
        faded = until(lambda: cdp.evaluate(SEEN_ROWS), lambda f: f and f["seen"], 5)
        if not faded or faded["seen"] != ["app3"] or not faded["dim"] < 0.5:
            return fail(f"only the notice its app closed should have dimmed: {faded}")
        # Seeing it hands the line to the next notice down, never leaves it up.
        top = until(lambda: cdp.evaluate(DOCK_SAY), lambda t: t == "app2: level 2", 5)
        if top != "app2: level 2":
            return fail(f"a seen notice kept the line under the face: {top!r}")

        # The heading's switch re-sorts the list by priority (a notice for the
        # owner, approvals, errors and security first) and back to newest
        # first, keeping every row.
        order = ("[...document.querySelectorAll('#stream .row')]"
                 ".map(r => r.dataset.kind + ':' + r.dataset.rank)")
        newest = cdp.evaluate(order)
        urgent = {k for k in newest or [] if k.endswith(":3")}
        if not newest or not urgent or newest[0] in urgent:
            return fail(f"the fixture's stream cannot show a priority sort: {newest}")
        cdp.evaluate("document.getElementById('stream-sort').click()")
        ranked = until(lambda: cdp.evaluate(order), lambda v: v and v[0] in urgent, 5)
        if sorted(ranked) != sorted(newest) or ranked[0] not in urgent \
                or cdp.evaluate("document.getElementById('stream-sort').textContent") != "priority":
            return fail(f"sorting by priority did not lead with what needs the owner: {ranked}")
        # Unread next: the notices not yet seen lead. app0, the newest, turns
        # seen while the list is sorted so, and drops behind app1, app2 and the
        # dashboard's mail, the oldest notice still unseen.
        notices = ("[...document.querySelectorAll('#stream .row')]"
                   ".filter(r => r.dataset.kind === 'notice')"
                   ".map(r => r.querySelector('.label').textContent"
                   " + (r.classList.contains('seen') ? ':seen' : ''))")
        cdp.evaluate("document.getElementById('stream-sort').click()")
        send_frame(PAGE_SOCKET[0], json.dumps(
            {"type": "CUSTOM", "name": "notification.seen", "value": {"id": 100}}).encode(),
            mask=False)
        want = ["app1", "app2", "me@example.org", "app0:seen", "app3:seen"]
        unread = until(lambda: cdp.evaluate(notices), lambda v: v == want, 5)
        sort_label = cdp.evaluate("document.getElementById('stream-sort').textContent")
        if unread != want or sort_label != "unread" or cdp.evaluate(order)[0] != "notice:1":
            return fail(f"sorting by unread did not lead with the unseen notices: {unread}")
        cdp.evaluate("document.getElementById('stream-sort').click()")
        back = until(lambda: cdp.evaluate(order), lambda v: v == newest, 5)
        if back != newest:
            return fail(f"sorting back to newest did not restore the order: {back} != {newest}")
        # Scrolled down, a new row at the top leaves the row being read where
        # it was: WebKitGTK has no scroll anchoring, so the list jumped a row
        # per event under the owner's wheel (stream.js keeps the place itself).
        held = cdp.evaluate(STREAM_ANCHOR)
        if not held or held.get("err") or abs(held["moved"]) > 1 or held["top"] <= 200:
            return fail(f"a new row moved the Activity list under the reader: {held}")
        # A notice clicked is read: app1's row dims and the gateway is told, by
        # key only, so the app that sent it is not clicked too.
        cdp.evaluate("[...document.querySelectorAll('#stream .kind-notice')]"
                     ".find((r) => r.querySelector('.label').textContent === 'app1').click()")
        read = until(lambda: cdp.evaluate(notices), lambda v: "app1:seen" in (v or []), 5)
        until(lambda: notice_opens, bool, 5)
        if ("app1:seen" not in (read or []) or "app2" not in read or len(notice_opens) != 1
                or "id" in notice_opens[0] or not notice_opens[0].get("key")):
            return fail(f"clicking a notice did not mark it read: {read} {notice_opens}")
        # Mark all read: every notice dims at once, and one frame carries the
        # keys of those not yet seen, never an id (no app is clicked).
        unseen = [n for n in read if not n.endswith(":seen")]
        cdp.evaluate("document.getElementById('stream-read').click()")
        all_read = until(lambda: cdp.evaluate(notices),
                         lambda v: v and all(n.endswith(":seen") for n in v), 5)
        until(lambda: len(notice_opens) > 1, bool, 5)
        last = notice_opens[-1] if len(notice_opens) > 1 else {}
        if (not unseen or not all_read or not all(n.endswith(":seen") for n in all_read)
                or "id" in last or len(last.get("keys") or []) != len(unseen)):
            return fail(f"mark all read left a notice or sent the wrong keys: {all_read} {last}")
        # A double-click opens where the row came from: for an app's notice, its
        # id goes to the gateway (which clicks the app); the row toggles once.
        spot = cdp.evaluate("(() => { const r = [...document.querySelectorAll("
                            "'#stream .kind-notice')].find((r) => r.querySelector('.label')"
                            ".textContent === 'app2'); r.scrollIntoView({block: 'center'});"
                            " const b = r.querySelector('.preview').getBoundingClientRect();"
                            " return {x: b.x + 5, y: b.y + b.height / 2}; })()")
        sent = len(notice_opens)
        cdp.double_click(spot["x"], spot["y"])
        until(lambda: len(notice_opens) > sent, bool, 5)
        opened = notice_opens[-1] if len(notice_opens) > sent else {}
        app2_open = cdp.evaluate("[...document.querySelectorAll('#stream .kind-notice')]"
                                 ".find((r) => r.querySelector('.label').textContent === 'app2')"
                                 ".classList.contains('open')")
        if len(notice_opens) != sent + 1 or opened.get("id") != 102 or not app2_open:
            return fail(f"double-clicking app2 did not open it once: {opened} open={app2_open}")
        # A bridged message (gateway announce_message) carries its Cinny route: a
        # double-click hands it to Messages, and the app is not clicked.
        send_frame(PAGE_SOCKET[0], json.dumps(
            {"type": "CUSTOM", "name": "notification", "timestamp": time.time(),
             "value": {"app": "Messages", "summary": "Room", "body": "Ana (WA): hi",
                       "message": True, "importance": 2, "cinny": "/home/%21r%3Ab/%24e/"}}
        ).encode(), mask=False)
        cdp.evaluate("window.openMessages = (p) => { window.__opened = p; }")
        spot = until(lambda: cdp.evaluate(
            "(() => { const r = [...document.querySelectorAll('#stream .kind-notice')]"
            ".find((r) => r.querySelector('.label').textContent === 'Messages');"
            " if (!r) return null; r.scrollIntoView({block: 'center'});"
            " const b = r.querySelector('.preview').getBoundingClientRect();"
            " return {x: b.x + 5, y: b.y + b.height / 2}; })()"), bool, 5)
        sent = len(notice_opens)
        cdp.double_click(spot["x"], spot["y"])
        routed = until(lambda: cdp.evaluate("window.__opened || null"), bool, 5)
        if routed != "/home/%21r%3Ab/%24e/" or any("id" in m for m in notice_opens[sent:]):
            return fail(f"double-clicking a Messages row did not open Messages: {routed}")
        # One from before the gateway sent routes still opens Messages, on no chat.
        send_frame(PAGE_SOCKET[0], json.dumps(
            {"type": "CUSTOM", "name": "notification", "timestamp": time.time(),
             "value": {"app": "Messages", "summary": "Old", "body": "Bo (WA): yo",
                       "message": True, "importance": 2}}).encode(), mask=False)
        cdp.evaluate("window.__opened = null")
        spot = until(lambda: cdp.evaluate(
            "(() => { const r = [...document.querySelectorAll('#stream .kind-notice')]"
            ".find((r) => r._line === 'Messages: Old \u2014 Bo (WA): yo');"
            " if (!r) return null; r.scrollIntoView({block: 'center'});"
            " const b = r.querySelector('.preview').getBoundingClientRect();"
            " return {x: b.x + 5, y: b.y + b.height / 2}; })()"), bool, 5)
        cdp.double_click(spot["x"], spot["y"])
        routed = until(lambda: cdp.evaluate("window.__opened || null"), bool, 5)
        if routed != "/home/":
            return fail(f"double-clicking a routeless Messages row did not open Messages: {routed}")
        # A calendar reminder carries its meeting's link (reminders.py): a double-click
        # hands it to the browser (the window's new-window policy), clicking no app.
        send_frame(PAGE_SOCKET[0], json.dumps(
            {"type": "CUSTOM", "name": "notification", "timestamp": time.time(),
             "value": {"app": "Calendar", "summary": "Standup \u2014 online",
                       "body": "Starts in 10 min", "importance": 1,
                       "url": "https://meet.google.com/abc-defg-hij"}}).encode(), mask=False)
        cdp.evaluate("window.__links = []; window.open = (...a) => { window.__links.push(a); }")
        spot = until(lambda: cdp.evaluate(
            "(() => { const r = [...document.querySelectorAll('#stream .kind-notice')]"
            ".find((r) => r.querySelector('.label').textContent === 'Calendar');"
            " if (!r) return null; r.scrollIntoView({block: 'center'});"
            " const b = r.querySelector('.preview').getBoundingClientRect();"
            " return {x: b.x + 5, y: b.y + b.height / 2}; })()"), bool, 5)
        sent = len(notice_opens)
        cdp.double_click(spot["x"], spot["y"])
        links = until(lambda: cdp.evaluate("window.__links"), bool, 5)
        if (links != [["https://meet.google.com/abc-defg-hij", "_blank", "noopener"]]
                or any("id" in m for m in notice_opens[sent:])):
            return fail(f"double-clicking a calendar reminder did not open its link: {links}")
        # A quiet notice (a group, mail, do not disturb) is the Activity row and
        # nothing more: no toast through the avatar's bridge, no orange line at
        # the top. A loud one sent first proves both would have shown.
        cdp.evaluate("window.__toasts = [];"
                     " window.showToast = (...a) => window.__toasts.push(a[1]); null")
        send_frame(PAGE_SOCKET[0], json.dumps(
            {"type": "CUSTOM", "name": "notification", "timestamp": time.time(),
             "value": {"app": "Messages", "summary": "Loud", "body": "Ana: pop up",
                       "message": True, "importance": 3}}).encode(), mask=False)
        loud = until(lambda: cdp.evaluate(TOASTS_AND_SAY),
                     lambda v: "Loud" in v[0], 5)
        if not loud or "Loud" not in loud[1]:
            return fail(f"a loud notice did not toast and take the top line: {loud}")
        send_frame(PAGE_SOCKET[0], json.dumps(
            {"type": "CUSTOM", "name": "notification", "timestamp": time.time(),
             "value": {"app": "Messages", "summary": "Hush", "body": "Ana: group chatter",
                       "message": True, "importance": 3, "quiet": True}}).encode(), mask=False)
        row = until(lambda: cdp.evaluate(
            "[...document.querySelectorAll('#stream .kind-notice')]"
            ".some((r) => r._line === 'Messages: Hush \u2014 Ana: group chatter')"), bool, 5)
        after = cdp.evaluate(TOASTS_AND_SAY)
        if not row or "Hush" in after[0] or "Hush" in after[1] or "Loud" not in after[1]:
            return fail(f"a quiet notice popped up or took the top line, or lost its row: "
                        f"row={row} {after}")
        # The × left of the track reads the notice on the orange line, by key, as a
        # click on its row would; with nothing left for the line it goes away.
        cross = ("(() => { const b = document.getElementById('deck-read'),"
                 " r = b.getBoundingClientRect(), x = r.x + r.width / 2, y = r.y + r.height / 2;"
                 " return {shown: b.checkVisibility(), x, y,"
                 " hit: document.elementFromPoint(x, y) === b}; })()")
        spot = cdp.evaluate(cross)
        if not spot or not spot["shown"] or not spot["hit"]:
            return fail(f"the orange line's × is hidden or covered: {spot}")
        # The notice reads on the same line as its × and the music (owner, 2026-11-25: it sat high).
        say_mid = cdp.evaluate("(() => { const r = document.getElementById('dock-say').getBoundingClientRect();"
                               " return r.y + r.height / 2; })()")
        if abs(say_mid - spot["y"]) > 1:
            return fail(f"the orange line's notice is off its ×'s centreline: {say_mid} vs {spot['y']}")
        shot.with_name("cockpit-notice-cross.png").write_bytes(
            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        sent = len(notice_opens)
        cdp.click(spot["x"], spot["y"])
        until(lambda: len(notice_opens) > sent, bool, 5)
        loud_seen = cdp.evaluate("[...document.querySelectorAll('#stream .kind-notice')]"
                                 ".find((r) => r._line?.includes('Loud')).classList.contains('seen')")
        said = until(lambda: cdp.evaluate(DOCK_SAY), lambda t: "Loud" not in t, 5)
        if (not loud_seen or len(notice_opens) != sent + 1 or not notice_opens[-1].get("key")
                or "Loud" in said or cdp.evaluate(cross)["shown"] != bool(said)):
            return fail(f"the × did not read the orange line's notice: seen={loud_seen} "
                        f"said={said!r} {notice_opens[sent:]}")
        # Notices from one sender are one row, newest first, until that row is
        # seen: Sal three times, Xav once, Sal again is two rows, not five.
        for who, body in (("Sal", "a"), ("Sal", "b"), ("Sal", "c"), ("Xav", "x"), ("Sal", "d")):
            send_frame(PAGE_SOCKET[0], json.dumps(
                {"type": "CUSTOM", "name": "notification", "timestamp": time.time(),
                 "value": {"app": "Messages", "summary": who, "body": body,
                           "message": True, "importance": 3, "quiet": True}}).encode(), mask=False)
        runs = ("[...document.querySelectorAll('#stream .kind-notice')]"
                ".filter((r) => ['Sal', 'Xav'].includes(r._group?.split('\\n')[1]))"
                ".map((r) => r._full)")
        want = ["Sal ×4 — d\nc\nb\na", "Xav — x"]
        grouped = until(lambda: cdp.evaluate(runs), lambda v: v == want, 5)
        if grouped != want:
            return fail(f"a run of notices from one sender did not become one row: {grouped}")
        # Clicking the run reads every message in it: one frame with all four keys.
        sent = len(notice_opens)
        cdp.evaluate("[...document.querySelectorAll('#stream .kind-notice')]"
                     ".find((r) => r._full.startsWith('Sal ×4')).click()")
        until(lambda: len(notice_opens) > sent, bool, 5)
        opened = notice_opens[-1] if len(notice_opens) > sent else {}
        if len(opened.get("keys") or []) != 4:
            return fail(f"clicking a run did not read all of its messages: {opened}")
        # Seen, the run is closed: Sal's next message starts a row of its own.
        send_frame(PAGE_SOCKET[0], json.dumps(
            {"type": "CUSTOM", "name": "notification", "timestamp": time.time(),
             "value": {"app": "Messages", "summary": "Sal", "body": "e",
                       "message": True, "importance": 3, "quiet": True}}).encode(), mask=False)
        want = ["Sal — e", "Sal ×4 — d\nc\nb\na", "Xav — x"]
        grouped = until(lambda: cdp.evaluate(runs), lambda v: v == want, 5)
        if grouped != want:
            return fail(f"a message after its run was seen joined the run: {grouped}")
        # The rows' packing is graded by eye: overlap and spacing are not text.
        box = cdp.evaluate("(() => { const r = document.querySelector("
                           "'section[data-surface=\"activity\"]').getBoundingClientRect();"
                           " return {x: r.x, y: r.y, width: r.width, height: r.height,"
                           " scale: 1}; })()")
        (Path(tempfile.gettempdir()) / "cockpit-activity.png").write_bytes(base64.b64decode(
            cdp.call("Page.captureScreenshot", format="png", clip=box)["data"]))

        # window.HaiLayout.save() sends {type:"layout.save"} and the document
        # must arrive at the gateway intact — nothing here calls save() yet
        # except this leg, standing in for Phase 4's editor.
        saved_ok = cdp.evaluate(save_expr(SAVE_TEST_DOC))
        if not saved_ok:
            return fail(f"window.HaiLayout.save() reported failure: {saved_ok}")
        # The send is synchronous on the page's side, the arrival is not: this
        # waits for the frame the way every other wire assertion here does.
        until(lambda: layout_frames, lambda f: bool(f), 5)
        if not layout_frames or layout_frames[-1].get("layout") != SAVE_TEST_DOC:
            return fail(f"layout.save did not arrive at the fake gateway intact: {layout_frames}")

        # The face is the handle on what the box runs under. `library.py` and
        # `soul.py` are graded against the disk by the unit tests; what only a
        # browser can grade is that a click on the avatar opens the index, that
        # the three tabs show and hide their own groups, that a CLAUDE.md renders
        # rather than opening a textarea until Edit is pressed, and that Save
        # puts the typed text on the wire.
        # window.py takes Escape off the toplevel unless the page claims the
        # keyboard, so the claim is what keeps one press inside the overlay
        # instead of collapsing the whole cockpit behind it. There is no
        # WebKitGTK here; the handler it would post to is what gets recorded.
        cdp.evaluate(
            "window.__kb = []; window.webkit = {messageHandlers: {hai: {postMessage:"
            " (m) => window.__kb.push(m)}}}; null")
        # Under XWayland KWin cannot see a focused field, so the page asks the
        # window for the on-screen keyboard on a tap into one (`kde.show_keyboard`),
        # and never on a tap on a button, or a touch on a button would open it.
        osk = cdp.evaluate(OSK_ASKS)
        if osk != {"field": 1, "terminal": 1, "button": 0}:
            return fail(f"the page asked for the on-screen keyboard on the wrong taps: {osk}")
        cdp.evaluate("document.getElementById('avatar-canvas').click(); null")
        index = until(lambda: cdp.evaluate(LIBRARY_OPEN), lambda v: bool(v and v.get("rows")), 5)
        claim = until(lambda: cdp.evaluate(KEYBOARD_CLAIM),
                      lambda v: v == "claim", 5)
        if claim != "claim":
            return fail(f"the open reader never claimed Escape from the window: {claim!r}")
        if not index or index.get("tabs") != ["How-to", "Documentation", "Instructions"]:
            return fail(f"a click on the face did not open the library: {index}")
        how_to_rows = ["Back up and restore"]
        if index.get("active") != ["How-to"] or index.get("rows") != how_to_rows:
            return fail(f"the library did not open on the how-to guides alone: {index}")
        if index.get("span", 0) < 0.95:
            return fail(f"the library's rows stop short of the dialog's width: {index}")
        # Whether the index is readable — the rows one line each, nothing
        # overlapping the tab strip — is a question only an image answers.
        time.sleep(0.3)  # the dialog's own fade, settled before the shot
        library_shot = shot.with_name("cockpit-library.png")
        library_png = base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"])
        library_shot.write_bytes(library_png)
        if len(library_png) < 20000:
            return fail(f"the library painted blank: {len(library_png)}B ({library_shot})")
        missed = cdp.evaluate(library_click_expr("#reader .reader-tab", "Documentation"))
        if missed:
            return fail(missed)
        docs = cdp.evaluate(LIBRARY_OPEN)
        if not docs or docs.get("active") != ["Documentation"]:
            return fail(f"the Documentation tab did not come forward: {docs}")
        if docs.get("rows") != ["Talk and models", "README.md", "Prospecting", "Memory",
                                "Trust", "The terminal", "Messages"]:
            return fail(f"the Documentation tab did not show its hubs and unhubbed files: {docs}")
        missed = cdp.evaluate(library_click_expr("#reader .reader-tab", "How-to"))
        if missed:
            return fail(missed)

        # The blueprint is drawn natively in the reader (no frame, no Markdown): the module the
        # Marketplace's tab mounts, on the real data, full window with one slim row of chrome.
        # (It is not listed: the Marketplace's Blueprint tab holds it, library.py `hidden`.)
        cdp.evaluate("document.dispatchEvent(new CustomEvent('pronis:library',"
                     " {detail: {id: 'blueprint', title: 'HAI OS — Blueprint'}}))")
        drawn = until(
            lambda: cdp.evaluate(
                "(() => { const b = document.querySelector('#reader-body .reader-blueprint.blueprint');"
                " return b ? {frame: !!document.querySelector('#reader-body iframe'),"
                " md: !!document.querySelector('#reader-body .md-h'),"
                " parts: b.querySelectorAll('.bp-lg[data-slot]').length,"
                " top: b.getBoundingClientRect().top,"
                " nav: !!document.querySelector('#reader .reader-head > .reader-nav .reader-back')} : null; })()"),
            lambda v: bool(v) and v["parts"] > 0, 5)
        if not drawn or not drawn.get("parts"):
            return fail(f"the blueprint was not drawn natively in the reader: {drawn}")
        if drawn["frame"] or drawn["md"]:
            return fail(f"the blueprint went through a frame or the Markdown renderer: {drawn}")
        # A page fills the window; the index it came from is the overlay again.
        reader_box = ("(() => { const r = document.getElementById('reader')"
                      ".getBoundingClientRect(); return {w: r.width, h: r.height,"
                      " vw: innerWidth, vh: innerHeight}; })()")
        page_box = until(lambda: cdp.evaluate(reader_box),
                         lambda b: (b["w"], b["h"]) == (b["vw"], b["vh"]), 5)
        if (page_box["w"], page_box["h"]) != (page_box["vw"], page_box["vh"]):
            return fail(f"the blueprint did not open full window: {page_box}")
        # Its chrome is one slim row (back, name, Close), so the page starts near the top.
        if not drawn["nav"] or drawn["top"] > 48:
            return fail(f"a page's chrome took more than one slim row above it: {drawn}")
        # A page's own link to a library entry opens it: the inspector of the Alignment part links SOUL.md.
        reader_title = "document.getElementById('reader-title').textContent"
        missed = click_real(cdp, "#reader-body .bp-svg g.cl[data-slot=alignment]")
        if missed:
            return fail(missed)
        missed = click_real(cdp, "#reader-body .bp-i-docs .bp-link[data-doc=soul]")
        if missed:
            return fail(missed)
        opened = until(lambda: cdp.evaluate(reader_title), lambda v: v == "SOUL.md", 5)
        if opened != "SOUL.md":
            return fail(f"a details link inside the blueprint did not open its entry: {opened!r}")
        # Polled: the reader draws its back row a moment after the entry opens.
        # A link followed from a page goes back to that page, not to the index.
        missed = until(lambda: cdp.evaluate(library_click_expr("#reader .reader-back", "‹ Back")),
                       lambda v: v == "", 5)
        if missed:
            return fail(f"after the followed link (blueprint): {missed}; reader: {cdp.evaluate(READER_TEXT)!r}")
        reopened = until(lambda: cdp.evaluate(reader_title), lambda v: v == "HAI OS — Blueprint", 5)
        if reopened != "HAI OS — Blueprint":
            return fail(f"Back from a followed link did not reopen the blueprint: {reopened!r}")
        # Past the reader's open animation: read at its first frame the box was 0.75 of the
        # window (1080x774 of 1440x900), every one of 70 logged reds.
        page_box = until(lambda: cdp.evaluate(reader_box),
                         lambda b: (b["w"], b["h"]) == (b["vw"], b["vh"]), 5)
        if (page_box["w"], page_box["h"]) != (page_box["vw"], page_box["vh"]):
            return fail(f"the reopened page did not fill the window: {page_box}")
        if not until(lambda: cdp.evaluate("!!document.querySelector('#reader-body .reader-blueprint.blueprint .bp-lg')"),
                     bool, 5):
            return fail("Back did not draw the blueprint again")

        # Every part's hover card keeps its lines inside its own box. The card docked beside a
        # part once also matched the cockpit's `.dock` (the face's row: flex), which laid its lines
        # side by side, up to 104px past its right edge; the shared standalone file has no such rule.
        # Headless Chrome reports no hover, and the blueprint shows no card without one.
        cdp.evaluate("(() => { const real = window.matchMedia.bind(window); window.__realMatchMedia = real;"
                     " window.matchMedia = (q) => (/hover:\\s*hover/.test(q) ? {matches: true, media: q} : real(q)); })()")
        part_spot = (
            "(id => { for (const g of document.querySelectorAll(`#reader-body .bp-svg [data-slot=\"${id}\"]`)) {"
            " const r = g.getBoundingClientRect();"
            " for (let fx = 0.1; fx < 1; fx += 0.1) for (let fy = 0.2; fy < 1; fy += 0.3) {"
            "  const x = r.x + r.width * fx, y = r.y + r.height * fy;"
            "  if (x > 0 && y > 0 && x < innerWidth && y < innerHeight"
            "   && document.elementFromPoint(x, y)?.closest('[data-slot]')?.dataset.slot === id) return {x, y}; } }"
            " return null; })")
        card_spill = (
            "(id => { const t = document.querySelector('#reader-body .bp-tip.show');"
            " if (!t || !t.textContent.trim()) return null; const r = t.getBoundingClientRect(), g = document.createRange();"
            " g.selectNodeContents(t);"
            " const over = Math.max(0, ...[...g.getClientRects()].map(q => q.right - r.right));"
            " return {id, over: Math.round(over), scroll: t.scrollWidth - t.clientWidth,"
            " title: t.querySelector('.t-n')?.textContent ?? ''}; })")
        parts = cdp.evaluate("[...new Set([...document.querySelectorAll('#reader-body .bp-svg [data-slot]')]"
                             ".map(g => g.dataset.slot))]")
        if not parts:
            return fail("the blueprint's drawing has no parts to hover")
        hovered = []
        for part in parts:
            cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=1, y=1)
            until(lambda: cdp.evaluate("!document.querySelector('#reader-body .bp-tip.show')"), bool, 3)
            spot =until(lambda part=part: cdp.evaluate(f"{part_spot}({json.dumps(part)})"), bool, 3)
            if not spot:
                continue  # drawn under the fold or covered: the parts that are hovered are checked
            cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=spot["x"], y=spot["y"])
            card = until(lambda part=part: cdp.evaluate(f"{card_spill}({json.dumps(part)})"), bool, 3)
            if not card:
                return fail(f"hovering the blueprint's {part} part showed no card")
            if card["over"] > 1 or card["scroll"] > 1:
                return fail(f"the {part} part's hover card runs past its own edge: {card}")
            hovered.append(part)
        cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=1, y=1)
        cdp.evaluate("window.matchMedia = window.__realMatchMedia")
        if len(hovered) < len(parts) // 2:
            return fail(f"only {hovered} of the blueprint's parts {parts} could be hovered")

        # Share on the blueprint's bar: one file with the module, its data and the selection, saved by the gateway.
        del SHARE_FRAMES[:], REVEAL_FRAMES[:], SHARE_ANSWERS[:]
        share_btn = "#reader-body .bp-tools .share button"
        status_expr = "document.querySelector('#reader-body .bp-tools .share-status').textContent"
        missed = click_real(cdp, share_btn, "Share")
        if missed:
            return fail(missed)
        sent = until(lambda: list(SHARE_FRAMES), lambda v: len(v) == 1, 5)
        if not sent or sent[0].get("id") != "blueprint":
            return fail(f"the blueprint's Share did not reach the gateway under its id: {sent and [m.get('id') for m in sent]}"
                        f" (its line reads {cdp.evaluate(status_expr)!r})")
        html = sent[0].get("html", "")
        for want, what in (("<!doctype html>", "start with a doctype"), (":root {", "carry the theme's tokens"),
                           ("--bg:", "carry the background token"), ("mountBlueprint(", "mount the blueprint"),
                           ("<script type=\"module\">", "carry its module inline")):
            if (want not in html) if what != "start with a doctype" else (not html.startswith(want)):
                return fail(f"the shared blueprint did not {what}: {html[:200]!r}")
        if "standalone: true" not in html and '"standalone": true' not in html:
            return fail("the shared blueprint was not mounted standalone")
        if not re.search(r'state: "[^"]*"', html):
            return fail("the shared blueprint carried no selection state")
        if "@import" in html or "<link" in html:
            return fail("the shared blueprint fetches a stylesheet")
        saved = until(lambda: cdp.evaluate(status_expr),
                      lambda v: v == "Saved as hai-os-blueprint-20261125-120000.html in /tmp/Downloads", 5)
        if saved != "Saved as hai-os-blueprint-20261125-120000.html in /tmp/Downloads":
            return fail(f"the blueprint's Share did not say where it saved: {saved!r}")
        missed = click_real(cdp, share_btn, "Show")
        if missed:
            return fail(f"Show was not offered after the save: {missed}")
        if until(lambda: list(REVEAL_FRAMES), lambda v: len(v) == 1, 5) != [{"type": "library.reveal"}]:
            return fail(f"Show did not send library.reveal: {REVEAL_FRAMES}")
        SHARE_ANSWERS.append({"error": "the Downloads folder is read-only"})
        missed = click_real(cdp, share_btn, "Share")
        if missed:
            return fail(missed)
        refused = until(lambda: cdp.evaluate(status_expr), lambda v: v.startswith("Not saved"), 5)
        if refused != "Not saved: the Downloads folder is read-only":
            return fail(f"a refused share was not drawn on its control: {refused!r}")

        missed = until(lambda: cdp.evaluate(library_click_expr("#reader .reader-back", "All files")),
                       lambda v: v == "", 5)
        if missed:
            return fail(missed)
        from_page = until(lambda: cdp.evaluate(LIBRARY_OPEN),
                          lambda v: bool(v and v.get("rows")), 5)
        if not from_page or from_page.get("active") != ["How-to"]:
            return fail(f"back from a How-to page did not return to its tab: {from_page}")
        index_box = cdp.evaluate(reader_box)
        if index_box["w"] >= index_box["vw"]:
            return fail(f"the library index kept the page's full window: {index_box}")

        # The name's letters reach a keyboard user too: a keyboard focus on the name draws the same
        # help the pointer gets. A key first, so Chrome counts the focus as the keyboard's (:focus-visible).
        cdp.evaluate("document.getElementById('reader').close()")
        time.sleep(0.3)  # Chrome's own pointerover for what the dialog uncovered; after the focus it ends the help
        cdp.key("Shift", "ShiftLeft")
        cdp.evaluate("document.querySelector('#link .brand').focus()")
        tip_text = until(lambda: cdp.evaluate(
            "(() => { const t = document.getElementById('tip');"
            " return document.activeElement?.matches('#link .brand') && t?.classList.contains('on')"
            " ? t.textContent : ''; })()"), lambda v: "Notices, Interprets, Serves" in (v or ""), 5)
        if "Personal Reasoning Orchestrator" not in (tip_text or ""):
            return fail(f"Tab onto the name did not spell out its letters: {tip_text!r}")
        cdp.evaluate("document.activeElement.blur()")

        # The name top left is the way to the introduction, before any panel. It is drawn natively:
        # the handbook's article, a section list beside it, and a link that opens a library entry.
        cdp.evaluate("document.getElementById('link').click()")
        doc_state = ("(() => { const a = document.querySelector('#reader-body .doc-page article.doc');"
                     " return {title: document.getElementById('reader-title').textContent,"
                     " frame: !!document.querySelector('#reader-body iframe'),"
                     " drawn: !!a && a.textContent.includes('What HAI OS is'),"
                     " nav: [...document.querySelectorAll('#reader-body .doc-page nav.doc-nav a')].map((x) => x.textContent),"
                     " hostile: document.querySelectorAll('#reader-body script, #reader-body [onclick]').length,"
                     " ran: window.__hostile === 1}; })()")
        intro = until(lambda: cdp.evaluate(doc_state), lambda v: v.get("drawn"), 5)
        if not intro or intro.get("title") != f"{NAME} — Documentation":
            return fail(f"the hai title did not open the documentation page: {intro}")
        if intro["frame"]:
            return fail(f"the documentation page was framed: {intro}")
        if intro["nav"] != ["What it is", "The parts", "The rules"]:
            return fail(f"the documentation page's section list is not one link per section: {intro}")
        # The file came off a disk: its script and handler attribute are rebuilt away, never reaching the DOM.
        if intro["hostile"] or intro["ran"]:
            return fail(f"markup outside the page's vocabulary reached the cockpit: {intro}")
        if "click" not in (cdp.evaluate("document.getElementById('link').title") or ""):
            return fail("the hai title does not say it opens anything")
        missed = click_real(cdp, "#reader-body .doc-page a[data-doc=soul]", "SOUL.md")
        if missed:
            return fail(missed)
        if until(lambda: cdp.evaluate(reader_title), lambda v: v == "SOUL.md", 5) != "SOUL.md":
            return fail("the handbook's library link did not open SOUL.md")
        missed = until(lambda: cdp.evaluate(library_click_expr("#reader .reader-back", "‹ Back")),
                       lambda v: v == "", 5)
        if missed:
            return fail(f"after the followed link (handbook): {missed}; reader: {cdp.evaluate(READER_TEXT)!r}")
        if until(lambda: cdp.evaluate(reader_title), lambda v: v == f"{NAME} — Documentation", 5) \
                != f"{NAME} — Documentation":
            return fail("Back from the handbook's link did not reopen the handbook")

        # Share on the reader's heading row: the page without scripts, its library link as words.
        del SHARE_FRAMES[:], REVEAL_FRAMES[:], SHARE_ANSWERS[:]
        share_btn = "#reader .reader-head .share button"
        status_expr = "document.querySelector('#reader .reader-head .share-status').textContent"
        missed = until(lambda: click_real(cdp, share_btn, "Share"), lambda v: v == "", 5)
        if missed:
            return fail(missed)
        sent = until(lambda: list(SHARE_FRAMES), lambda v: len(v) == 1, 5)
        if not sent or sent[0].get("id") != "handbook":
            return fail(f"the handbook's Share did not reach the gateway under its id: {sent and [m.get('id') for m in sent]}"
                        f" (its line reads {cdp.evaluate(status_expr)!r})")
        html = sent[0].get("html", "")
        if not html.startswith("<!doctype html>") or ":root {" not in html or "--bg:" not in html:
            return fail(f"the shared handbook is not one themed document: {html[:200]!r}")
        if "What HAI OS is" not in html or 'class="doc-nav"' not in html or "The rules" not in html:
            return fail("the shared handbook lost its text or its section list")
        if "<script" in html or "onclick" in html:
            return fail("the shared handbook carries a script or a handler")
        if f"SOUL.md, in the {NAME} library" not in html or "data-doc" in html:
            return fail("the shared handbook's library link did not become text")
        saved = until(lambda: cdp.evaluate(status_expr), lambda v: v.startswith("Saved"), 5)
        if saved != "Saved as hai-os-handbook-20261125-120000.html in /tmp/Downloads":
            return fail(f"the handbook's Share did not say where it saved: {saved!r}")
        SHARE_ANSWERS.append({"error": "the Downloads folder is read-only"})
        missed = click_real(cdp, share_btn, "Share")
        if missed:
            return fail(missed)
        refused = until(lambda: cdp.evaluate(status_expr), lambda v: v.startswith("Not saved"), 5)
        if refused != "Not saved: the Downloads folder is read-only":
            return fail(f"a refused handbook share was not drawn on its control: {refused!r}")
        missed = until(lambda: cdp.evaluate(library_click_expr("#reader .reader-back", "All files")),
                       lambda v: v == "", 5)
        if missed:
            return fail(missed)
        if not until(lambda: cdp.evaluate(LIBRARY_OPEN), lambda v: bool(v and v.get("rows")), 5):
            return fail("back from the documentation page did not return to the library")

        # A CLAUDE.md renders as prose first, and Edit is the way to write it.
        missed = cdp.evaluate(library_click_expr("#reader .reader-tab", "Instructions"))
        if missed:
            return fail(missed)
        missed = cdp.evaluate(library_click_expr("#reader .reader-row", "CLAUDE.md"))
        if missed:
            return fail(missed)
        read_only = until(
            lambda: cdp.evaluate(
                "(() => { const r = document.getElementById('reader-body');"
                " const p = r.querySelectorAll('.md-p');"
                " return {md: !!r.querySelector('.md-h'), edit: !!r.querySelector('.reader-edit'),"
                " back: !!r.querySelector('.reader-back'), paras: p.length,"
                " code: [...r.querySelectorAll('.md-p .md-inline')].map((c) => c.textContent),"
                " items: [...r.querySelectorAll('.md-list li')].map((li) => li.textContent),"
                " table: [...r.querySelectorAll('.md-table tr')].map((tr) =>"
                "   [...tr.cells].map((c) => c.tagName + ':' + c.textContent)),"
                " cellCode: r.querySelectorAll('.md-table td .md-inline').length,"
                " width: p.length ? p[0].getBoundingClientRect().width : 0,"
                " room: r.clientWidth - 37}; })()"),
            lambda v: bool(v and v.get("md")), 5)
        if not read_only or read_only.get("edit"):
            return fail(f"a CLAUDE.md opened as source before Edit was pressed: {read_only}")
        # A hard-wrapped source line is not a paragraph break, and prose takes
        # the reader's whole width rather than a column down its left half.
        if read_only.get("paras") != 1 or read_only.get("code") != ["[memory] default_backend"]:
            return fail(f"a wrapped paragraph rendered line by line: {read_only}")
        if read_only.get("items") != ["one bullet wrapped onto two"]:
            return fail(f"a wrapped bullet split from its continuation: {read_only}")
        if read_only.get("table") != [["TH:Job", "TH:Model"], ["TD:prospect-event", "TD:sonnet"],
                                      ["TD:news", "TD:local"]] or read_only.get("cellCode") != 1:
            return fail(f"a Markdown table did not render as a table: {read_only}")
        if read_only.get("width", 0) < read_only.get("room", 0):
            return fail(f"the reader's prose does not fill its width: {read_only}")
        if not read_only.get("back"):
            return fail("a file opened from the library with no way back to it")
        shot.with_name("cockpit-library-file.png").write_bytes(
            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        missed = cdp.evaluate(library_click_expr("#reader .reader-bar .reader-back", "Edit"))
        if missed:
            return fail(f"a CLAUDE.md rendered with no Edit: {missed}")
        source = until(lambda: cdp.evaluate(SOUL_OPEN), lambda v: bool(v and v.get("text")), 5)
        if not source or source.get("text") != CLAUDE_VIEW["text"]:
            return fail(f"Edit did not open the CLAUDE.md's source: {source}")
        # Save shares the top row with the way back, both on screen and pressable at once.
        top_row = until(lambda: cdp.evaluate(
            "(() => { const at = (s) => { const e = document.querySelector(s);"
            " const r = e.getBoundingClientRect();"
            " return {top: Math.round(r.top), hit: document.elementFromPoint(r.left + r.width / 2,"
            " r.top + r.height / 2) === e}; };"
            " return {back: at('#reader .reader-back'), save: at('#reader .reader-save'),"
            " area: at('#reader .reader-edit')}; })()"),
            lambda v: v["back"]["hit"] and v["save"]["hit"], 5)
        if (not (top_row["back"]["hit"] and top_row["save"]["hit"])
                or abs(top_row["back"]["top"] - top_row["save"]["top"]) > 2
                or top_row["save"]["top"] >= top_row["area"]["top"]):
            return fail(f"the editor's Save and its way back are not one reachable row: {top_row}")
        if "/" in cdp.evaluate("document.querySelector('#reader .reader-count').textContent"):
            return fail("a file no prompt reads was counted against a cap")
        edited_claude = CLAUDE_VIEW["text"] + "- a rule typed in the cockpit\n"
        refused = cdp.evaluate(soul_edit_expr(edited_claude))
        if refused:
            return fail(refused)
        until(lambda: library_frames, lambda f: bool(f), 5)
        if not library_frames or library_frames[-1] != {
                "type": "library.save", "id": "claude", "text": edited_claude}:
            return fail(f"the CLAUDE.md save did not arrive intact: {library_frames}")
        saved = until(lambda: cdp.evaluate(SOUL_OPEN),
                      lambda v: bool(v and v.get("status").startswith("Saved")), 5)
        if not saved or saved.get("status") != "Saved" or not saved.get("disabled"):
            return fail(f"the CLAUDE.md save did not settle: {saved}")
        missed = until(lambda: cdp.evaluate(library_click_expr("#reader .reader-back", "All files")),
                       lambda v: v == "", 5)
        if missed:
            return fail(missed)
        back = until(lambda: cdp.evaluate(LIBRARY_OPEN), lambda v: bool(v and v.get("rows")), 5)
        if not back or back.get("active") != ["Instructions"] or "SOUL.md" not in back["rows"]:
            return fail(f"back from CLAUDE.md did not return to the Instructions tab: {back}")

        missed = cdp.evaluate(library_click_expr("#reader .reader-row", "SOUL.md"))
        if missed:
            return fail(missed)
        opened = until(lambda: cdp.evaluate(SOUL_OPEN), lambda v: bool(v and v.get("text")), 5)
        if not opened or opened.get("text") != SOUL_VIEW["text"]:
            return fail(f"the constitution did not open editable from the library: {opened}")
        if not opened.get("drift"):
            return fail("the editor drew no drift line for a vault rulebook that has one")
        if not opened.get("disabled"):
            return fail("Save was armed on a constitution nobody had edited yet")
        edited = SOUL_VIEW["text"] + "Build only what is needed.\n"
        refused = cdp.evaluate(soul_edit_expr(edited))
        if refused:
            return fail(refused)
        until(lambda: library_frames, lambda f: bool(f) and f[-1].get("id") == "soul", 5)
        if library_frames[-1].get("text") != edited:
            return fail(f"library.save did not arrive at the fake gateway intact: {library_frames}")
        saved = until(lambda: cdp.evaluate(SOUL_OPEN),
                      lambda v: bool(v and v.get("status").startswith("Saved")), 5)
        if not saved or "owner    SOUL.md" not in saved.get("status", ""):
            return fail(f"the editor never reported which personas the save rewrote: {saved}")
        cdp.evaluate("document.getElementById('reader-close').click(); null")
        freed = until(lambda: cdp.evaluate(KEYBOARD_CLAIM),
                      lambda v: v == "free", 5)
        if freed != "free":
            return fail(f"the closed reader never gave Escape back to the window: {freed!r}")

        # The header controls: reachable (inside <header>, left of the face
        # and never under it), and each wired to the thing it names rather than
        # painted and inert. The mic leg drives avatar/mic.js's real capture
        # path — the fake-device flags on the browser stand in for a microphone
        # headless Chrome does not have — so what lands in voice_frames is the
        # same {type:"voice"} shape a real utterance produces, not a stub.
        rects = cdp.evaluate(HEAD_RECTS)
        head_problems = []
        dock_rect = rects.get("dock")
        for name in ("win", "mic"):
            r = rects.get(name)
            if not r:
                head_problems.append(f"#head-{name} not found")
                continue
            if not r["inHeader"]:
                head_problems.append(f"#head-{name} is not inside <header>")
            if not dock_rect or r["right"] > dock_rect["x"] + 0.5:
                head_problems.append(
                    f"#head-{name} overlaps or sits right of #dock: {r} vs {dock_rect}")
        # The window menu is nearest the face and do not disturb sits left of the mic, as the owner
        # swapped them back (2026-11-28): the face's neighbour is the button for the whole interface.
        win_r, mic_r, dnd_r = rects.get("win"), rects.get("mic"), rects.get("dnd")
        if win_r and mic_r and dnd_r and not (dnd_r["right"] <= mic_r["x"] and mic_r["right"] <= win_r["x"]):
            head_problems.append(f"the head controls are not do not disturb, mic, window menu: {rects}")
        # One row, not two: the buttons carry the same gestures as the mode
        # strip beside them and read as one band with it. They used to be
        # centred on the face instead, which is taller than the header's row
        # and overhangs it, so they sat visibly low.
        mode_rect = rects.get("mode")
        if not mode_rect:
            head_problems.append("no #modes button to align the head controls against")
        else:
            mid = mode_rect["y"] + mode_rect["height"] / 2
            for name in ("win", "mic"):
                r = rects.get(name)
                if r and abs(r["y"] + r["height"] / 2 - mid) > 1.5:
                    head_problems.append(
                        f"#head-{name} is off the mode strip's centreline: "
                        f"{r['y'] + r['height'] / 2} vs {mid}")
        if head_problems:
            return fail("; ".join(head_problems), rects)

        mic_pos = cdp.evaluate(HEAD_MIC_CENTER)
        cdp.click(mic_pos["x"], mic_pos["y"])
        # "recording" paints only once getUserMedia resolves, the same slow
        # device start the frame check below waits 20s for.
        recording = until(lambda: cdp.evaluate(HEAD_MIC_STATE), lambda s: s["recording"], 20)
        if not recording or not recording["recording"]:
            return fail(f"clicking #head-mic did not paint it recording: {recording}")
        # A ScriptProcessor block is 4096 frames at 16kHz, so the first chunk is
        # ~256ms behind the click — when the synthesized device is already
        # producing. Headless takes its time starting that device under load,
        # and a 5s ceiling here was the gate's most frequent false red.
        got = until(lambda: len(voice_frames), lambda n: n > 0, 20)
        if not got:
            return fail("clicking #head-mic sent no voice frame to the fake gateway")
        chunk = voice_frames[0]
        if chunk.get("type") != "voice" or chunk.get("rate") != 16000 or "chunk" not in chunk:
            return fail(f"header mic's frame shape wrong: {chunk}")
        # While it is still recording: the growing hypothesis, on the line under
        # the face rather than only in the compose box at the far edge.
        partial = until(lambda: cdp.evaluate(DOCK_SAY),
                        lambda t: t == f"Heard: {VOICE_PARTIAL}", 5)
        if partial != f"Heard: {VOICE_PARTIAL}":
            return fail(f"the partial never reached the said line: {partial!r}")
        # A line longer than the header stops, with its ellipsis, short of the
        # music deck hanging over its right end, a long track name included.
        clear = cdp.evaluate(
            "(() => { const say = document.getElementById('dock-say');"
            " const was = [say.textContent, document.getElementById('deck-title').textContent];"
            " say.textContent = 'Network Management: '.repeat(40);"
            " document.getElementById('deck-title').textContent = 'A long track name '.repeat(8);"
            " const s = say.getBoundingClientRect(),"
            "  d = document.getElementById('deck').getBoundingClientRect();"
            " [say.textContent, document.getElementById('deck-title').textContent] = was;"
            " return {say: s.right, deck: d.left}; })()")
        # Graded across, never by row: the impaired strip here pushes the line
        # below the deck, and with an empty strip it rises level with it.
        if not clear["say"] or clear["say"] > clear["deck"]:
            return fail(f"a long said line runs under the music deck: {clear}")
        cdp.click(mic_pos["x"], mic_pos["y"])
        stopped = until(lambda: cdp.evaluate(HEAD_MIC_STATE), lambda s: not s["recording"], 5)
        if not stopped or stopped["recording"]:
            return fail(f"clicking #head-mic again did not stop it: {stopped}")
        ended = until(lambda: any(f.get("end") for f in voice_frames), lambda v: v, 5)
        if not ended:
            return fail(f"stopping the header mic never sent the end frame: {voice_frames[-3:]}")
        mic_frames = len(voice_frames)

        # Stopping the microphone is the send: the transcript leaves as a turn
        # on its own, and the box it passed through is empty behind it.
        sent = until(lambda: [f for f in chat_frames
                              if str((f.get("messages") or [{}])[-1].get("content", ""))
                              == VOICE_FINAL],
                     lambda f: f, 5)
        if not sent:
            return fail(f"the transcript never left as a chat turn: {chat_frames[-3:]}")
        box = until(lambda: cdp.evaluate(COMPOSE_VALUE), lambda v: v == "", 5)
        if box != "":
            return fail(f"the compose box kept the transcript after sending it: {box!r}")
        focus = cdp.evaluate(CLEAR_COMPOSE)
        if focus == "TEXTAREA":
            return fail("the compose box kept focus after the voice leg cleared it")

        # F10 is the same toggle without the pointer, and the only keyboard way
        # to start a recording: pressed from the page, twice, it must both start
        # and stop the same microphone the button drives.
        frames_before_f10 = len(voice_frames)
        cdp.key("F10", "F10")
        f10_on = until(lambda: cdp.evaluate(HEAD_MIC_STATE), lambda s: s["recording"], 20)
        if not f10_on or not f10_on["recording"]:
            return fail(f"F10 did not start a recording: {f10_on}")
        cdp.key("F10", "F10")
        f10_off = until(lambda: cdp.evaluate(HEAD_MIC_STATE), lambda s: not s["recording"], 5)
        if not f10_off or f10_off["recording"]:
            return fail(f"F10 again did not stop the recording: {f10_off}")
        if not until(lambda: len(voice_frames), lambda n: n > frames_before_f10, 5):
            return fail("F10's recording sent no voice frame to the fake gateway")
        cdp.evaluate(CLEAR_COMPOSE)

        # The global hotkey reaches the page as an event, not as a key: the
        # compositor runs `hai-surface --voice-toggle`, the gateway relays it,
        # and the page must drive the same microphone the key and the button do.
        hotkey_press()
        hot_on = until(lambda: cdp.evaluate(HEAD_MIC_STATE), lambda s: s["recording"], 5)
        if not hot_on or not hot_on["recording"]:
            return fail(f"a relayed voice.toggle did not start a recording: {hot_on}")
        hotkey_press()
        hot_off = until(lambda: cdp.evaluate(HEAD_MIC_STATE), lambda s: not s["recording"], 5)
        if not hot_off or hot_off["recording"]:
            return fail(f"a second relayed voice.toggle did not stop it: {hot_off}")
        cdp.evaluate(CLEAR_COMPOSE)

        # The deck's genre menu picks the playlist on any page, and Auto gives it back.
        pick_genre = ("(v => { const s = document.getElementById('deck-genre'); s.value = v;"
                      " s.dispatchEvent(new Event('change'));"
                      " return {title: document.getElementById('deck-title').textContent,"
                      "  kept: localStorage.getItem('pronis.genre')}; })(%s)")
        synth = cdp.evaluate(pick_genre % json.dumps("coding"))
        space = cdp.evaluate(pick_genre % json.dumps("research"))
        auto = cdp.evaluate(pick_genre % json.dumps(""))
        synth_titles = {"Hypnotic Synth Arpeggios", "Beauty Flow", "Hypnothis"}
        space_titles = {"Space Ambient", "Space 1990", "Dreams Become Real", "Numinous Shine"}
        if (synth["title"] not in synth_titles or synth["kept"] != "coding"
                or space["title"] not in space_titles or auto["kept"] is not None):
            return fail(f"the genre menu did not switch the music: {synth} {space} {auto}")

        # Shut down after last activity: the first click only asks, and the
        # question is read in full, orange, under the controls; the second arms,
        # a third cancels. The question was once cut off beside the button.
        def power_state() -> dict:
            return cdp.evaluate(POWER_STATE)
        power = power_state()
        cdp.click(power["button"]["cx"], power["button"]["cy"])
        asked = until(power_state, lambda p: "Click again" in p["text"], 5)
        problems = []
        if "Click again" not in asked["text"] or asked["hidden"]:
            problems.append(f"the first click drew no question: {asked}")
        if asked["clipped"]:
            problems.append(f"the question is cut off: {asked['text']!r}")
        if asked["label"]["top"] < asked["button"]["bottom"]:
            problems.append(f"the question is not under the button: {asked}")
        if asked["label"]["left"] < 0 or asked["label"]["right"] > asked["viewport"]:
            problems.append(f"the question runs off the page: {asked['label']}")
        if not asked["onTop"]:
            problems.append("something covers the question")
        if abs(asked["label"]["right"] - asked["button"]["groupRight"]) > 1:
            problems.append(f"the question does not hang from its button: {asked}")
        if asked["fill"] in ("transparent", "rgba(0, 0, 0, 0)"):
            problems.append("the question has no background of its own")
        if asked["color"] != "rgb(217, 119, 87)":
            problems.append(f"the question is not orange: {asked['color']}")
        if shutdown_frames:
            problems.append(f"the first click armed without asking: {shutdown_frames}")
        if problems:
            return fail("; ".join(problems), asked)
        cdp.click(power["button"]["cx"], power["button"]["cy"])
        armed = until(power_state, lambda p: p["armed"] and p["text"] == "shutdown armed", 5)
        if [f["type"] for f in shutdown_frames] != ["shutdown.arm"] or not armed["armed"]:
            return fail(f"the second click did not arm: {shutdown_frames} {armed}")
        if armed["text"] != "shutdown armed":
            return fail(f"armed with a tab busy, the label is not a plain 'shutdown armed': "
                        f"{armed['text']!r}")
        # The label against its button, graded by eye: where it hangs is not text.
        (Path(tempfile.gettempdir()) / "cockpit-header-power.png").write_bytes(base64.b64decode(
            cdp.call("Page.captureScreenshot", format="png", clip={
                "x": armed["button"]["right"] - 420, "y": 0, "width": 440,
                "height": armed["button"]["bottom"] + 60, "scale": 1})["data"]))
        cdp.click(power["button"]["cx"], power["button"]["cy"])
        off = until(power_state, lambda p: not p["armed"] and p["hidden"], 5)
        if shutdown_frames[-1]["type"] != "shutdown.cancel" or off["armed"] or not off["hidden"]:
            return fail(f"a click while armed did not cancel: {shutdown_frames} {off}")

        # The daily times drawer: the caret beside the power button opens it, it stays open
        # (no hover needed) with every control on top and on the page, and the caret closes it.
        times_state = """(() => {
          const t = document.getElementById('head-times-toggle'), d = document.getElementById('head-times');
          const tr = t.getBoundingClientRect(), dr = d.getBoundingClientRect();
          return {cx: tr.x + tr.width / 2, cy: tr.y + tr.height / 2, bottom: tr.bottom,
                  expanded: t.getAttribute('aria-expanded'), shown: getComputedStyle(d).visibility,
                  opacity: getComputedStyle(d).opacity,
                  box: {top: dr.top, left: dr.left, right: dr.right, bottom: dr.bottom},
                  viewport: document.documentElement.clientWidth,
                  kept: localStorage.getItem('pronis.timesOpen')};
        })()"""
        times = cdp.evaluate(times_state)
        if times["expanded"] != "false" or times["shown"] != "hidden":
            return fail(f"the times drawer is open before the caret was pressed: {times}")
        cdp.click(times["cx"], times["cy"])
        opened = until(lambda: cdp.evaluate(times_state),
                       lambda t: t["shown"] == "visible" and t["opacity"] == "1", 5)
        problems = []
        if opened["expanded"] != "true" or opened["shown"] != "visible" or opened["kept"] != "1":
            problems.append(f"the caret did not open the drawer: {opened}")
        if opened["box"]["top"] < opened["bottom"]:
            problems.append(f"the drawer is not under the caret: {opened}")
        if opened["box"]["left"] < 0 or opened["box"]["right"] > opened["viewport"]:
            problems.append(f"the drawer runs off the page: {opened['box']}")
        # Away from the caret: the drawer stayed open on hover alone before.
        cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=5, y=opened["box"]["bottom"] + 200)
        inside = cdp.evaluate(COVERED % json.dumps("#head-times input, #head-times .time-switch, #head-times-toggle"))
        if not inside or inside["seen"] < 3 or inside["out"]:
            problems.append(f"a times control is hidden or covered with the drawer open: {inside}")
        # The soft shutdown row: shown from the gateway's answer, a change sends packup.set,
        # the field takes the whole hour back, the switch turns it off keeping the hour, and a
        # click on the dimmed hour turns it back on at that hour.
        soft_state = """(() => {
          const r = document.getElementById('time-soft-row'), i = document.getElementById('time-soft');
          return {hidden: r.hidden, value: i.value, off: r.classList.contains('off'),
                  checked: document.getElementById('time-soft-switch').getAttribute('aria-checked')};
        })()"""
        soft = until(lambda: cdp.evaluate(soft_state), lambda s: s["value"] == "19:00", 5)
        if soft["hidden"] or soft["value"] != "19:00" or soft["off"]:
            problems.append(f"the soft shutdown row does not show the stored hour: {soft}")
        cdp.evaluate("(() => { const i = document.getElementById('time-soft');"
                     " i.value = '21:30'; i.dispatchEvent(new Event('change')); })()")
        soft = until(lambda: cdp.evaluate(soft_state), lambda s: s["value"] == "21:00", 5)
        if soft["value"] != "21:00" or PACKUP["at"] != "21:00":
            problems.append(f"a soft shutdown change did not round-trip as a whole hour: {soft} {PACKUP}")
        cdp.evaluate("document.getElementById('time-soft-switch').click()")
        soft = until(lambda: cdp.evaluate(soft_state), lambda s: s["off"], 5)
        if not soft["off"] or soft["value"] != "21:00" or soft["checked"] != "false" or PACKUP["at"] is not None:
            problems.append(f"the switch did not turn the soft shutdown off keeping its hour: {soft} {PACKUP}")
        cdp.evaluate("document.getElementById('time-soft').click()")
        soft = until(lambda: cdp.evaluate(soft_state), lambda s: not s["off"], 5)
        if soft["off"] or soft["checked"] != "true" or PACKUP["at"] != "21:00":
            problems.append(f"a click on the dimmed hour did not bring the soft shutdown back at 21:00: {soft} {PACKUP}")
        cdp.evaluate("(() => { const i = document.getElementById('time-soft');"
                     " i.value = '19:00'; i.dispatchEvent(new Event('change')); })()")
        until(lambda: cdp.evaluate(soft_state), lambda s: s["value"] == "19:00", 5)
        # Every row says what it does on a hover of its name: the rows are display: contents grid
        # cells, which once gave the help no box to sit under, so it never showed.
        for row in ("time-at", "time-wake", "time-soft"):
            name = cdp.evaluate("(() => { const l = document.getElementById(" + json.dumps(row) + ").closest('label');"
                                " const g = document.createRange(); g.selectNodeContents(l.firstChild);"
                                " const r = g.getBoundingClientRect(); return {x: r.x + 6, y: r.y + r.height / 2}; })()")
            cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=name["x"], y=name["y"])
            shown = until(lambda: cdp.evaluate(
                "(() => { const t = document.getElementById('tip'); if (!t || !t.classList.contains('on')) return null;"
                " const r = t.getBoundingClientRect(); return {text: t.textContent, top: r.top, left: r.left}; })()"),
                lambda t: bool(t), 3)
            if not shown or not shown["text"].startswith("Every day at this time" if row != "time-soft" else "From this hour") \
                    or shown["top"] < name["y"]:
                problems.append(f"hovering the {row} row's name shows no help under it: {shown}")
            # Rest on the drawer's own edge (no help there): out in the page it lands on a later leg's row.
            cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=opened["box"]["left"] + 2, y=opened["box"]["top"] + 2)
        # Switching Auto shut down on says once what it does, and closing the drawer marks it read.
        explain = """(() => { const e = document.getElementById('time-explain'); return {hidden: e.hidden, text: e.textContent,
                     checked: document.querySelector('.time-switch[data-for=time-at]').getAttribute('aria-checked')}; })()"""
        cdp.evaluate("document.querySelector('.time-switch[data-for=time-at]').click()")
        said = until(lambda: cdp.evaluate(explain), lambda e: not e["hidden"], 5)
        if said["hidden"] or said["checked"] != "true" or "quiet for 5 min" not in said["text"] \
                or shutdown_schedule.get("at") != "20:00":
            problems.append(f"switching Auto shut down on did not say it waits for quiet: {said} {shutdown_schedule}")
        if problems:
            return fail("; ".join(problems), opened)
        (Path(tempfile.gettempdir()) / "cockpit-header-times.png").write_bytes(base64.b64decode(
            cdp.call("Page.captureScreenshot", format="png", clip={
                "x": max(0, opened["box"]["right"] - 440), "y": 0, "width": 440,
                "height": opened["box"]["bottom"] + 20, "scale": 1})["data"]))
        cdp.click(opened["cx"], opened["cy"])
        closed = until(lambda: cdp.evaluate(times_state), lambda t: t["shown"] == "hidden", 5)
        if closed["expanded"] != "false" or closed["shown"] != "hidden" or closed["kept"] != "":
            return fail(f"the caret did not close the drawer: {closed}")
        # A press outside the drawer closes it too; one inside it (on a time) keeps it open.
        cdp.click(opened["cx"], opened["cy"])
        until(lambda: cdp.evaluate(times_state), lambda t: t["shown"] == "visible", 5)
        cdp.evaluate("document.getElementById('time-at').dispatchEvent(new PointerEvent('pointerdown', {bubbles: true}))")
        if cdp.evaluate(times_state)["expanded"] != "true":
            return fail("a press on a time inside the drawer closed it")
        cdp.evaluate("document.body.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true}))")
        outside = until(lambda: cdp.evaluate(times_state), lambda t: t["shown"] == "hidden", 5)
        if outside["expanded"] != "false" or outside["shown"] != "hidden":
            return fail(f"a press outside the drawer did not close it: {outside}")
        # The same for the window menu a click pinned open: a press inside keeps it, outside closes it.
        menu_open = "!document.getElementById('head-win-menu').hidden"
        cdp.evaluate("document.getElementById('head-win').click()")
        cdp.evaluate("document.querySelector('#head-win-menu button').dispatchEvent(new PointerEvent('pointerdown', {bubbles: true}))")
        if not cdp.evaluate(menu_open):
            return fail("the window menu did not stay pinned open through a press inside it")
        cdp.evaluate("document.body.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true}))")
        if not until(lambda: not cdp.evaluate(menu_open), bool, 5):
            return fail("a press outside the pinned window menu did not close it")
        said = until(lambda: cdp.evaluate(explain), lambda e: e["hidden"], 5)
        if not said["hidden"] or cdp.evaluate("localStorage.getItem('pronis.autoShutdownExplained')") != "1":
            return fail(f"the Auto shut down note is still shown after the drawer closed: {said}")
        cdp.evaluate("document.querySelector('.time-switch[data-for=time-at]').click()")
        until(lambda: cdp.evaluate(explain), lambda e: e["checked"] == "false", 5)

        # Do not disturb: the button sits clear of the music and power buttons, a
        # click asks the gateway for the flip and lights from the gateway's answer,
        # and a second click turns it off again.
        def dnd_state() -> dict:
            return cdp.evaluate(DND_STATE)
        dnd = dnd_state()
        crowded = [n for n in ("music", "power") if dnd["touches"][n]]
        if crowded or not dnd["w"]:
            return fail(f"the do-not-disturb button overlaps {crowded} or has no size: {dnd}")
        cdp.click(dnd["cx"], dnd["cy"])
        # Waits for the colour too: buttons fade theirs over --t, so the first lit frame is still grey.
        lit = until(dnd_state, lambda d: d["on"] and d["color"] == d["amber"], 5)
        if [f.get("on") for f in dnd_frames] != [True] or not lit["on"] or lit["pressed"] != "true":
            return fail(f"pressing do-not-disturb did not turn it on: {dnd_frames} {lit}")
        # Lit amber, not the teal of the other pressed buttons, whose rule outranked it once.
        if lit["color"] != lit["amber"]:
            return fail(f"do-not-disturb on is not amber: {lit}")
        # The header with the button lit, graded by eye: overlap is not text.
        head = cdp.evaluate("(() => { const r = document.querySelector('header')"
                            ".getBoundingClientRect(); return {x: r.x, y: r.y, width: r.width,"
                            " height: r.height + 40, scale: 1}; })()")
        (Path(tempfile.gettempdir()) / "cockpit-header-dnd.png").write_bytes(base64.b64decode(
            cdp.call("Page.captureScreenshot", format="png", clip=head)["data"]))
        cdp.click(dnd["cx"], dnd["cy"])
        unlit = until(dnd_state, lambda d: not d["on"], 5)
        if [f.get("on") for f in dnd_frames] != [True, False] or unlit["on"]:
            return fail(f"pressing do-not-disturb again did not turn it off: {dnd_frames} {unlit}")
        # Hovering the window menu's button shows every theme as a swatch of its own colours,
        # the one in use pressed; a swatch is that theme. A browser tab has no faces row: the
        # face is the window's (window/pages.py set_face), saved per box.
        def theme_menu():
            return cdp.evaluate(
                "(() => { const m = document.getElementById('head-themes');"
                " return {shown: m.getBoundingClientRect().height > 0,"
                " faces: document.getElementById('head-faces').getBoundingClientRect().height,"
                " items: [...m.querySelectorAll('.theme-swatch')].map(b => { const r = b.getBoundingClientRect();"
                " return [b.dataset.theme, b.getAttribute('aria-pressed'), r.x + r.width / 2, r.y + r.height / 2,"
                " getComputedStyle(b.querySelector('circle')).fill, getComputedStyle(b.querySelector('path')).fill,"
                " b.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2))]; }),"
                " modes: [...document.querySelectorAll('#head-win-menu [data-mode]')].map(b => { const r = b.getBoundingClientRect();"
                " return [b.dataset.mode, b.getAttribute('aria-pressed'), r.x + r.width / 2, r.y + r.height / 2,"
                " b.textContent.trim(), b.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)),"
                " r.right <= document.getElementById('head-win-menu').getBoundingClientRect().right]; }),"
                " theme: document.documentElement.dataset.theme || '',"
                " mode: document.documentElement.dataset.mode || 'dark',"
                " stored: window.haiStore.get('hai-mode'),"
                " slack: (() => { const w = document.getElementById('head-win-menu'), shown = (n) => n.getBoundingClientRect().width > 0,"
                " lines = [...w.children].filter((c) => !c.classList.contains('menu-break') && shown(c)),"
                " widest = Math.max(...lines.map((l) => Math.max(...[...l.children].filter(shown)"
                ".map((b) => b.getBoundingClientRect().right)) - l.getBoundingClientRect().left));"
                " return Math.round(w.clientWidth - 12 - widest); })(),"
                " ground: getComputedStyle(document.documentElement).getPropertyValue('--bg').trim()}; })()")
        spot = cdp.evaluate("(() => { const b = document.getElementById('head-win'), r = b.getBoundingClientRect();"
                            " const x = r.x + r.width / 2, y = r.y + r.height / 2;"
                            " return b.contains(document.elementFromPoint(x, y)) ? {x, y} : null; })()")
        if not spot:
            return fail("the window menu's button is covered at the full width")
        cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=spot["x"], y=spot["y"])
        listed = until(theme_menu, lambda m: m["shown"], 3)
        # As wide as its widest line, no wider: the menu has no empty space at its right.
        if listed["slack"] != 0:
            return fail(f"the window menu is {listed['slack']} px wider than its widest line")
        if (not listed["shown"] or listed["faces"] or listed["theme"] != THEME_IDS[-1]
                or sorted(i[0] for i in listed["items"]) != sorted(THEME_IDS)
                or [i[0] for i in listed["items"] if i[1] == "true"] != [listed["theme"]]
                or not all(i[6] for i in listed["items"])
                or len({(i[4], i[5]) for i in listed["items"]}) != len(listed["items"])):
            return fail(f"the window menu does not show each theme as its own swatch, clear: {listed}")
        (Path(tempfile.gettempdir()) / "cockpit-header-themes.png").write_bytes(base64.b64decode(
            cdp.call("Page.captureScreenshot", format="png", clip={
                "x": listed["items"][0][2] - 40, "y": 0, "width": 220,
                "height": listed["items"][-1][3] + 24, "scale": 2})["data"]))
        start_theme = listed["theme"]
        other = next(i for i in listed["items"] if i[0] != start_theme)
        cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=other[2], y=other[3])
        cdp.click(other[2], other[3])
        if until(lambda: theme_menu()["theme"], lambda t: t == other[0], 3) != other[0]:
            return fail(f"clicking the {other[0]} swatch did not switch to it: {theme_menu()}")
        back = next(i for i in theme_menu()["items"] if i[0] == start_theme)
        if back[4] != listed["items"][[i[0] for i in listed["items"]].index(start_theme)][4]:
            return fail(f"a swatch changed colour with the theme: {back} {listed}")
        cdp.click(back[2], back[3])
        if until(lambda: theme_menu()["theme"], lambda t: t == start_theme, 3) != start_theme:
            return fail(f"clicking the {start_theme} swatch did not switch back: {theme_menu()}")
        # Light or dark: one switch of two named halves before the swatches, dark pressed at boot.
        # Light brightens the ground, redraws the swatches in their light colours, is kept for
        # the next load, and Dark puts back exactly what was there.
        if ([m[:2] + [m[4]] for m in listed["modes"]] != [["light", "false", "Light"], ["dark", "true", "Dark"]]
                or listed["mode"] != "dark" or not all(m[5] and m[6] for m in listed["modes"])
                or (listed["modes"][-1][3], listed["modes"][-1][2]) >= (listed["items"][0][3], listed["items"][0][2])):
            return fail(f"the window menu has no clear light/dark switch before the swatches: {listed}")
        cdp.click(listed["modes"][0][2], listed["modes"][0][3])
        lit = until(theme_menu, lambda m: m["mode"] == "light", 3)
        if (lit["mode"] != "light" or lit["stored"] != "light" or lit["ground"] == listed["ground"]
                or [m[1] for m in lit["modes"]] != ["true", "false"] or lit["theme"] != start_theme
                or [i[4] for i in lit["items"]] == [i[4] for i in listed["items"]]):
            return fail(f"the Light half did not light the page, its swatches and the stored mode: {lit}")
        time.sleep(0.4)  # the buttons' colour transition, or the picture is half dark
        (Path(tempfile.gettempdir()) / "cockpit-header-themes-light.png").write_bytes(base64.b64decode(
            cdp.call("Page.captureScreenshot", format="png", clip={
                "x": lit["modes"][0][2] - 60, "y": 0, "width": 260,
                "height": lit["items"][-1][3] + 24, "scale": 2})["data"]))
        cdp.click(lit["modes"][1][2], lit["modes"][1][3])
        dark = until(theme_menu, lambda m: m["mode"] == "dark", 3)
        if (dark["mode"] != "dark" or dark["stored"] != "dark" or dark["ground"] != listed["ground"]
                or [i[4] for i in dark["items"]] != [i[4] for i in listed["items"]]):
            return fail(f"the Dark half did not put the dark look back: {dark} {listed}")
        cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=0, y=400)

        # The GPU dot (gpu.py): one frame per state, as the gateway would send it. It sits
        # left of the model picker, moves with the state, and its aria-label is its hover text.
        rings: dict[str, str] = {}
        for state, frame in (
                ("off", {"card": "suspended", "since": None, "busy": False,
                         "holders": []}),
                ("idle", {"card": "active", "since": time.time() - 90, "busy": False,
                          "holders": [
                              {"pid": 7, "name": "llama-server (local model)", "kind": "model"}],
                          "box": [{"name": "tiiny", "state": "running",
                                   "text": "tiiny: Qwen3.6-35B-A3B loaded"}]}),
                ("busy", {"card": "active", "since": time.time() - 90, "busy": True, "holders": [
                              {"pid": 7, "name": "llama-server (local model)", "kind": "model"}],
                          "asked": ["morning", "context"],
                          "box": [{"name": "tiiny", "state": "running", "busy": True,
                                   "text": "tiiny: Qwen3.6-35B-A3B loaded, working"}]}),
                ("other", {"card": "active", "since": time.time() - 3700, "busy": False,
                           "holders": [
                               {"pid": 9, "name": "chrome-headless-shell", "kind": "other"}],
                           "box": [{"name": "tiiny", "state": "down",
                                    "text": "tiiny: not answering; is it plugged in?"}]})):
            dot = cdp.evaluate(
                "(() => { window.__renderGpu(" + json.dumps({"type": "gpu.state", **frame})
                + "); const d = document.getElementById('gpu-dot'),"
                " r = d.getBoundingClientRect(),"
                " p = document.querySelector('.model-pick').getBoundingClientRect();"
                " return {state: d.dataset.state, label: d.getAttribute('aria-label'),"
                " title: d.title, box: d.dataset.box || '', ring: getComputedStyle(d).outlineColor,"
                " outline: getComputedStyle(d).outlineStyle, anim: getComputedStyle(d).animationName, right: r.right, left: p.left, w: r.width,"
                " hit: document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === d};"
                " })()")
            if not dot or dot["state"] != state or not dot["label"] or dot["w"] < 4 \
                    or dot["right"] > dot["left"] or not dot["hit"] \
                    or dot["label"] != dot["title"].replace("\n", ", "):
                return fail(f"the GPU dot is wrong for {state}: {dot!r}")
            if frame["holders"] and frame["holders"][0]["name"] not in dot["label"]:
                return fail(f"the GPU dot does not name its holder for {state}: {dot!r}")
            # The ring: grey for a model loaded on the box, teal while it serves a request.
            want = {"idle": "loaded", "busy": "working"}.get(state, "")
            if dot["anim"] != "none":
                return fail(f"the GPU dot moves for {state} (the owner wants it still): {dot!r}")
            if dot["box"] != want or any(b["text"] not in dot["label"]
                                         for b in frame.get("box", [])):
                return fail(f"the GPU dot does not show the box for {state}: {dot!r}")
            if (dot["outline"] != "none") != bool(want):
                return fail(f"the GPU dot's ring is drawn wrong for {state}: {dot!r}")
            rings[state] = dot["ring"]
            if frame.get("asked") and "asked by morning, context" not in dot["label"]:
                return fail(f"the GPU dot does not name who asked the model: {dot!r}")
            if state in ("off", "idle", "busy", "other"):
                head = cdp.evaluate("(() => { const r = document.querySelector('header')"
                                    ".getBoundingClientRect(); return {x: r.x, y: r.y,"
                                    " width: r.width, height: r.height + 8, scale: 1}; })()")
                (Path(tempfile.gettempdir()) / f"gpu-dot-{state}.png").write_bytes(
                    base64.b64decode(cdp.call("Page.captureScreenshot", format="png",
                                              clip=head)["data"]))
        if rings["idle"] == rings["busy"]:
            return fail(f"a loaded box and a working box draw the same ring: {rings!r}")
        cdp.evaluate("window.__renderGpu({type: 'gpu.state', card: 'suspended', holders: []})")

        edit_pos = press_pencil(cdp)
        edit_on = cdp.evaluate(EDIT_STATE)
        if edit_on != "on":
            return fail(f"clicking #head-edit did not set body[data-edit]: {edit_on!r}")

        # A page is renamed in a field of its own, in the strip, never through
        # prompt(): Escape puts the name back, Enter keeps and saves it.
        cdp.evaluate(STUB_PROMPT)

        def rename_setup(title: str, key: str) -> str | None:
            # The page's pencil is the advertised way in, and only the page on
            # screen shows one, so the page is picked first.
            cdp.evaluate(
                "document.querySelector('#modes button[data-mode=\"setup\"]').click(); null")
            pen = "#modes button[data-mode=\"setup\"] .edit-text-page"
            if not cdp.evaluate(f"document.querySelector({json.dumps(pen)}).offsetWidth > 0"):
                return "the page on screen shows no pencil to rename it with"
            cdp.evaluate(f"document.querySelector({json.dumps(pen)}).click(); null")
            field = until(lambda: cdp.evaluate(INLINE_FIELDS), lambda f: f["focused"], 3)
            if not field or not field["focused"]:
                return (f"the page's pencil opened no field to rename it in: {field}, "
                        f"prompt() called {cdp.evaluate('window.__prompted')}x")
            cdp.evaluate(f"document.activeElement.value = {json.dumps(title)}; null")
            cdp.key(key, key)
            if until(lambda: cdp.evaluate(INLINE_FIELDS) or False, lambda f: f is False, 3):
                return f"{key} left the rename field open"
            return None

        page_title = ("(() => ({title: window.HaiLayout.pages.find(p => p.id === 'setup').title,"
                      " button: document.querySelector('#modes button[data-mode=\"setup\"]')"
                      ".textContent}))()")
        missed = rename_setup("Setups", "Escape")
        named = cdp.evaluate(page_title)
        if missed or named["title"] != "Setup":
            return fail(missed or f"Escape did not put the page's name back: {named}")
        if not cdp.evaluate(EDIT_STATE):
            return fail("Escape in the rename field left edit mode as well")
        missed = rename_setup("Setups", "Enter")
        named = cdp.evaluate(page_title)
        if missed or named["title"] != "Setups" or "Setups" not in named["button"]:
            return fail(missed or f"Enter did not rename the page: {named}")

        def _saved_title(frames):
            doc = frames[-1]["layout"] if frames else {}
            return any(p.get("title") == "Setups" for p in doc.get("pages", []))

        if not _saved_title(until(lambda: layout_frames, _saved_title, 5) or []):
            return fail("the renamed page never reached the gateway")
        missed = rename_setup("Setup", "Enter")
        if missed or cdp.evaluate(page_title)["title"] != "Setup":
            return fail(missed or "renaming the page back did not take")
        # The legs below work on the cockpit page, where this leg started.
        cdp.evaluate("document.querySelector('#modes button[data-mode=\"cockpit\"]').click(); null")

        # Switching pages in edit mode removes and makes widgets, which fires
        # GridStack's "change"; edit.js once synced that into the page being
        # LEFT, replacing its items with the new page's and saving them.
        page_items = ("JSON.stringify(Object.fromEntries(['setup', 'cockpit'].map(id => "
                      "[id, window.HaiLayout.pages.find(p => p.id === id).items])))")

        def go_page(mode: str) -> str | None:
            cdp.evaluate(f"document.querySelector('#modes button[data-mode=\"{mode}\"]')"
                         ".click(); null")
            landed = until(lambda: cdp.evaluate(
                "document.body.dataset.mode + ':' + !!window.HaiLayout.placing"),
                lambda v: v == f"{mode}:false", 5)
            until(lambda: cdp.evaluate(GRID_SETTLED), lambda v: v, 5)
            return None if landed == f"{mode}:false" else f"never settled on {mode}: {landed}"

        flipped = cdp.evaluate(page_items)
        snap = json.loads(flipped)
        if not snap["setup"] or not snap["cockpit"] or len(snap["setup"]) < 2:
            return fail(f"the gate layout gives setup/cockpit too few items to compare: {flipped}")
        # GridStack only fires "change" when a placement moves another panel, so
        # each page's second panel is put on its first one's cell in memory: the
        # pile-up pushes one of them, which is what a real page does with a
        # stale or crowded layout. The snapshot is taken after that.
        cdp.evaluate("(() => { for (const id of ['setup', 'cockpit']) {"
                     " const it = window.HaiLayout.pages.find(p => p.id === id).items;"
                     " it[1].x = it[0].x; it[1].y = it[0].y; } })()")
        flipped = cdp.evaluate(page_items)
        for there, back in (("setup", "cockpit"), ("cockpit", "setup")):
            missed = go_page(there) or go_page(back)
            if missed:
                return fail(missed)
            now = cdp.evaluate(page_items)
            if now != flipped:
                return fail(f"switching to {there} and back in edit mode rewrote a page's "
                            f"items: before {flipped}, after {now}")
        # Put the two pages back as the fixture had them for the legs below.
        cdp.evaluate(f"(() => {{ const s = {json.dumps(snap)};"
                     " for (const id of ['setup', 'cockpit'])"
                     " window.HaiLayout.pages.find(p => p.id === id).items = s[id]; })()")
        missed = go_page("setup") or go_page("cockpit")
        if missed:
            return fail(missed)

        # The owner's pages are panels wall to wall, each with a long list of its
        # own: in edit mode the wheel over one must move the page, or the empty
        # rows below cannot be reached. And the grip shows on the panel under the
        # pointer even while GridStack's own hover is held by another panel whose
        # mouseout never came (2026-11-16: only a clicked panel could be resized).
        talk = cdp.evaluate("""(() => {
          const t = document.querySelector('[data-surface=talk]');
          const b = [...t.querySelectorAll('*')].find(e => e.getClientRects().length && /auto|scroll/.test(getComputedStyle(e).overflowY));
          if (!b) return null;
          const d = document.createElement('div');
          d.id = 'wheel-filler'; d.style.cssText = 'height:5000px;min-height:5000px;flex:none';
          b.append(d); window.__talkScroller = b; document.querySelector('main').scrollTop = 0;
          const r = t.getBoundingClientRect();
          return {x: r.x + r.width / 2, y: r.y + r.height / 2, overflows: b.scrollHeight > b.clientHeight};
        })()""")
        if not talk or not talk["overflows"]:
            return fail(f"talk has no scroller to fill for the edit-mode wheel check: {talk}")
        cdp.call("Input.dispatchMouseEvent", type="mouseWheel", x=talk["x"], y=talk["y"],
                 deltaX=0, deltaY=300)
        wheeled = until(lambda: cdp.evaluate(
            "[document.querySelector('main').scrollTop, window.__talkScroller.scrollTop]"),
            lambda v: v[0] > 0, 3)
        if not wheeled or wheeled[0] <= 0 or wheeled[1] != 0:
            return fail(f"the wheel over a panel in edit mode did not scroll the page "
                        f"(main, panel scrollTop): {wheeled}")
        cdp.evaluate("document.querySelector('main').scrollTop = 0; null")
        cdp.evaluate("document.querySelector('[data-surface=ledger]')"
                     ".dispatchEvent(new MouseEvent('mouseover', {bubbles: true})); null")
        cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=talk["x"], y=talk["y"])
        grip = until(lambda: cdp.evaluate(
            "getComputedStyle(document.querySelector('[data-surface=talk] > .ui-resizable-handle'))"
            ".display"), lambda v: v == "block", 3)
        if grip != "block":
            return fail(f"the panel under the pointer shows no resize grip in edit mode: {grip!r}")
        cdp.evaluate("document.getElementById('wheel-filler').remove();"
                     " document.querySelector('[data-surface=ledger]')"
                     ".dispatchEvent(new MouseEvent('mouseout', {bubbles: true})); null")
        cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=0, y=0)

        # Phase 4: deleting a panel must leave every other one exactly where
        # it was (float:true) — the owner's hard requirement, checked against
        # every other item's own gs-x/gs-y rather than trusted by eye.
        before_del = cdp.evaluate(ITEM_RECTS)
        if "history" not in before_del:
            return fail(f"history is not on the cockpit page to delete: {before_del}")
        del_btn = cdp.evaluate(HISTORY_DEL)
        if not del_btn:
            return fail("history's own delete × is not on screen in edit mode")
        cdp.click(del_btn["x"], del_btn["y"])
        after_del = until(lambda: cdp.evaluate(ITEM_RECTS), lambda r: "history" not in r, 5)
        if after_del is None or "history" in after_del:
            return fail(f"clicking history's × did not remove it: {after_del}")
        kept = {k: v for k, v in before_del.items() if k != "history"}
        if after_del != kept:
            return fail(f"deleting history moved another panel: before {kept}, after {after_del}")

        # The "+" only appears over a cell GridStack itself calls empty —
        # hovering the exact hole history left is what proves that, then a
        # real click opens the picker and a real click on it places history
        # back, the same two clicks the owner would make.
        # A refit that grows the edit tail animates the grid's height for .3s,
        # and GridStack's getCellFromPixel divides that live height by its
        # row count: a hover mid-transition lands rows below the hole.
        until(lambda: cdp.evaluate(GRID_SETTLED), lambda v: v, 5)
        hole = cdp.evaluate(HOLE_CENTER)
        cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=hole["x"], y=hole["y"])
        add_btn = until(lambda: cdp.evaluate(ADD_BTN_CENTER), lambda r: r, 5)
        if not add_btn:
            return fail("no '+' appeared over the hole history left")
        cdp.click(add_btn["x"], add_btn["y"])
        labels = until(lambda: cdp.evaluate(PICKER_ITEMS), lambda v: v, 5)
        if not labels or "Past sessions" not in labels:
            return fail(f"history is not offered back in the picker: {labels}")
        # Grouped under category headings in edit.js's order, the panels on no
        # page last (still naming their category), and the Text box after them.
        groups = cdp.evaluate(PICKER_GROUPS)
        heads = [g[0] for g in groups]
        want_heads = ["Your day", "Ask hai", "Coding agents", "Trust and spend",
                      "Memory and input", "Background", "System", "Not on any page"]
        if heads != want_heads:
            return fail(f"the picker's headings are not the categories in order: {heads}")
        by_head = dict(groups)
        if ["Past sessions", None] not in by_head["Coding agents"]:
            return fail(f"history is not under Coding agents: {groups}")
        # The Marketplace is on no page by design: it opens on top from the header and the setup card.
        if by_head["Not on any page"][:-1] != [["Managed agents", "Trust and spend"], ["Marketplace", "System"]]:
            return fail(f"the panels on no page are not alone in the last group, with their category: {groups}")
        if by_head["Not on any page"][-1] != ["Text box", None]:
            return fail(f"the Text box is not the picker's last entry: {groups}")
        category = cdp.evaluate(PANEL_CATEGORIES)
        misplaced = [(h, e[0]) for h, entries in groups if h != "Not on any page"
                     for e in entries if category.get(e[0]) != h or e[1] is not None]
        if misplaced:
            return fail(f"entries listed under another category than their own: {misplaced}")
        # Headings, dim suffix and the scrollbar gutter are graded by eye.
        shot.with_name("cockpit-picker.png").write_bytes(
            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        foot = cdp.evaluate("(() => { const p = document.getElementById('edit-picker');"
                            " p.scrollTop = p.scrollHeight; const r = p.getBoundingClientRect();"
                            " return [r.top, r.bottom, innerHeight]; })()")
        shot.with_name("cockpit-picker-end.png").write_bytes(
            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        cdp.evaluate("document.getElementById('edit-picker').scrollTop = 0")
        if foot[0] < 0 or foot[1] > foot[2]:
            return fail(f"the picker runs off the window (top, bottom, window height): {foot}")
        # Edit mode's wheel moves the page, but over the open picker it scrolls the
        # picker's own list (2026-11-17: the page moved under the owner's pointer).
        over = cdp.evaluate("(() => { const p = document.getElementById('edit-picker');"
                            " document.querySelector('main').scrollTop = 0;"
                            " const r = p.getBoundingClientRect();"
                            " return {x: r.x + r.width / 2, y: r.y + r.height / 2,"
                            " overflows: p.scrollHeight > p.clientHeight}; })()")
        if not over["overflows"]:
            return fail(f"the picker does not overflow, so its wheel cannot be graded: {over}")
        cdp.call("Input.dispatchMouseEvent", type="mouseWheel", x=over["x"], y=over["y"],
                 deltaX=0, deltaY=120)
        wheeled = until(lambda: cdp.evaluate(
            "[document.getElementById('edit-picker').scrollTop,"
            " document.querySelector('main').scrollTop]"), lambda v: v[0] > 0, 3)
        if wheeled[0] <= 0 or wheeled[1] != 0:
            return fail(f"the wheel over the picker did not scroll the picker alone "
                        f"(picker, main scrollTop): {wheeled}")
        cdp.evaluate("document.getElementById('edit-picker').scrollTop = 0")
        # The "+" is a toggle: a second click on the cell that opened the list
        # is how the owner puts it away without picking anything.
        cdp.click(add_btn["x"], add_btn["y"])
        still_open = until(lambda: cdp.evaluate(PICKER_ITEMS), lambda v: False, 2)
        if still_open is not None:
            return fail(f"clicking the same '+' again left the picker open: {still_open}")
        cdp.click(add_btn["x"], add_btn["y"])
        labels = until(lambda: cdp.evaluate(PICKER_ITEMS), lambda v: v, 5)
        if not labels or "Past sessions" not in labels:
            return fail(f"the picker did not reopen on the same '+': {labels}")
        # A surface outside #grid (the Messages overlay) once ghosted into the
        # engine on preview, so every later preview fitted 1x1: hover every
        # entry, then the first again, and its box must not have changed.
        if "Messages" in labels:
            return fail(f"the picker offers the Messages overlay, which is not a panel: {labels}")
        preview_box = ("(() => { const el = document.querySelector('.edit-preview');"
                       " return el && [el.getAttribute('gs-w'), el.getAttribute('gs-h')]; })()")

        def hover_box(label):
            at = until(lambda: cdp.evaluate(f"({PICK_ENTRY})({json.dumps(label)})"), lambda r: r, 5)
            if not at:
                return None
            cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=at["x"], y=at["y"])
            return until(lambda: cdp.evaluate(preview_box), lambda v: v, 3)

        first_box = hover_box(labels[0])
        if not first_box:
            return fail(f"hovering '{labels[0]}' previewed nothing: {first_box}")
        for label in labels[1:]:
            hover_box(label)
        again = hover_box(labels[0])
        if again != first_box:
            return fail(f"previewing every entry changed the first one's box: "
                        f"{first_box} then {again}")
        entry = until(lambda: cdp.evaluate(f"({PICK_ENTRY})('Past sessions')"), lambda r: r, 5)
        if not entry:
            return fail(f"'Past sessions' is listed but its own entry never resolved: {labels}")
        # Hovering a name in the picker previews the panel itself, in place,
        # at the size picking it would give it — and it must stay a preview:
        # on the grid to look at, out of the document until the click.
        cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=entry["x"], y=entry["y"])
        shown = until(lambda: cdp.evaluate(PREVIEW_STATE), lambda v: v and v["on"], 5)
        if not shown or not shown["on"]:
            return fail(f"hovering 'Past sessions' previewed nothing: {shown}")
        if shown["cell"] != before_del["history"]:
            return fail(f"the preview is not where the panel would land: {shown['cell']}, "
                        f"wanted {before_del['history']}")
        if shown["inDoc"]:
            return fail("a preview reached the page's own items — it must not be saved")
        cdp.call("Input.dispatchMouseEvent", type="mouseMoved",
                 x=entry["x"], y=entry["y"] - 40)
        gone = until(lambda: cdp.evaluate(PREVIEW_STATE), lambda v: v and not v["on"], 5)
        if not gone or gone["on"]:
            return fail(f"the preview outlived the pointer leaving its name: {gone}")
        cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=entry["x"], y=entry["y"])
        until(lambda: cdp.evaluate(PREVIEW_STATE), lambda v: v and v["on"], 5)
        cdp.click(entry["x"], entry["y"])
        readded = until(lambda: cdp.evaluate(ITEM_RECTS), lambda r: "history" in r, 5)
        if not readded or readded.get("history") != before_del["history"]:
            return fail(f"history did not land back on its old cell: {readded}, "
                        f"wanted {before_del['history']}")

        # What actually reached the fake gateway: layout.py's own validate()
        # is the real contract (this file's fake server only echoes), and the
        # surface reads exactly where the click put it, not just present. The
        # delete above sent its own frame first, so this waits for the later
        # one the re-add sent, not just any frame that differs from the save
        # leg's document.
        def _saved_history(frames):
            doc = frames[-1]["layout"] if frames else None
            page = next((p for p in (doc or {}).get("pages", [])
                        if p.get("id") == "cockpit"), None)
            return any(i.get("surface") == "history" for i in (page or {}).get("items", []))

        until(lambda: layout_frames, _saved_history, 5)
        saved = layout_frames[-1]["layout"] if layout_frames else None
        try:
            layout_validate(saved)
        except Exception as exc:
            return fail(f"edit.js produced a document layout.py's validate() refuses: {exc}")
        saved_cockpit = next((p for p in saved["pages"] if p["id"] == "cockpit"), None)
        saved_history = next(
            (i for i in (saved_cockpit or {}).get("items", []) if i["surface"] == "history"), None)
        if not saved_history or (saved_history["x"], saved_history["y"]) != (9, 9):
            return fail(f"history did not round-trip to the gateway at x9/y9: {saved_history}")

        # What throws away the owner's work asks first: one click arms it, a
        # second does it. A page's own × is a few pixels wide beside its name,
        # and Restore is an icon beside Fit that replaces every page there is.
        def center_of(selector):
            return cdp.evaluate(
                f"(() => {{ const r = document.querySelector({json.dumps(selector)})"
                ".getBoundingClientRect();"
                " return {x: r.x + r.width / 2, y: r.y + r.height / 2}; })()")

        page_ids = "window.HaiLayout.pages.map(p => p.id)"
        pages_before = cdp.evaluate(page_ids)
        plus = center_of("#modes .edit-page-add")
        cdp.click(plus["x"], plus["y"])
        added = until(lambda: cdp.evaluate(page_ids),
                      lambda ids: len(ids) == len(pages_before) + 1, 5)
        if not added or len(added) != len(pages_before) + 1:
            return fail(f"the strip's + added no page: {added}")
        new_page = added[-1]
        page_x = f'#modes button[data-mode="{new_page}"] .edit-del-page'
        # The new page can tip the header into a fit step a frame later (six pages at 1440 have
        # room for every ×, seven do not), which moves the ×: it is read once it holds still.
        x_at, settled = center_of(page_x), time.monotonic() + 3
        while time.monotonic() < settled:
            time.sleep(0.2)
            again = center_of(page_x)
            if again == x_at:
                break
            x_at = again
        cdp.click(x_at["x"], x_at["y"])
        armed_x = cdp.evaluate(f"(() => {{ const x = document.querySelector({json.dumps(page_x)});"
                               f" return {{ids: {page_ids}, armed: x?.classList.contains('armed'),"
                               " hint: x && getComputedStyle(x, '::after').content}; })()")
        if new_page not in armed_x["ids"] or not armed_x["armed"]:
            return fail(f"one click on a page's × deleted it rather than asking: {armed_x}")
        # Red alone read as nothing happening: the armed × has to say what the
        # second click does, and to which page, since the strip may show only digits.
        if armed_x["hint"] != '"click again to delete Untitled"':
            return fail(f"an armed page × does not say to click again: {armed_x}")
        cdp.click(x_at["x"], x_at["y"])
        left = until(lambda: cdp.evaluate(page_ids), lambda ids: new_page not in ids, 5)
        if left != pages_before:
            return fail(f"a second click on the armed × did not delete the page: {left}")
        until(lambda: cdp.evaluate("document.body.dataset.mode"), lambda m: m == "cockpit", 5)

        frames_before_restore = len(layout_frames)
        restore = center_of("#edit-restore")
        cdp.click(restore["x"], restore["y"])
        time.sleep(0.5)
        if len(layout_frames) != frames_before_restore:
            return fail("one click on Restore sent the shipped layout rather than asking first")
        if not cdp.evaluate("document.getElementById('edit-restore').classList.contains('armed')"):
            return fail("one click on Restore did not arm it")
        # The 3 s timer runs on the page's main thread, where swiftshader was
        # measured painting one frame for 2.8 s; it fired 7.9 s after the click.
        disarmed = until(lambda: cdp.evaluate(
            "document.getElementById('edit-restore').classList.contains('armed')"),
            lambda a: a is False, 15)
        if disarmed is not False:
            return fail("an armed Restore never disarmed on its own")

        # The edit-mode screenshot is the only way to know the × and the
        # frame it sits on are actually reachable rather than drawn under
        # something else — a text assertion cannot see z-order or overlap.
        edit_shot = shot.with_name("cockpit-edit.png")
        edit_png = base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"])
        edit_shot.write_bytes(edit_png)
        if len(edit_png) < 20000:
            return fail(f"edit mode painted blank: {len(edit_png)}B ({edit_shot})")

        # The page-kind switch, on the Board because the Board is the long page:
        # turning a page that runs dozens of rows down into one that fits the
        # window has to carry its panels with it. A flat row count would leave
        # everything below the new floor hanging past it, and layout.py refuses
        # a document like that outright — so the whole save would be lost, not
        # just this page. Switching back has to make it long again.
        cdp.key("2", "Digit2", text="2")
        until(lambda: cdp.evaluate(MODE_STATE), lambda st: st.get("mode") == "board", 5)
        # The background panel: the jobs the gateway listed, one switch each, and
        # a flip of that switch leaving as a jobs.save the gateway can apply.
        jobs_rows = until(
            lambda: cdp.evaluate("[...document.querySelectorAll('#jobs-list .job b')]"
                                 ".map(b => b.textContent)"),
            lambda ids: ids == ["dream-tick", "observe", "prospect-event"], 5)
        if jobs_rows != ["dream-tick", "observe", "prospect-event"]:
            return fail(f"the background panel did not list the jobs: {jobs_rows}")
        # A list longer than the panel scrolls inside its body only: the gate cells' hidden
        # names (absolute) once escaped the body and made the panel scroll too, so a click
        # scrolled the heading away over empty space (2026-12-02).
        # Measured on its own page (Setup), wide: on a page not shown it has no size at all.
        cdp.evaluate("document.querySelector('#modes button[data-mode=\"setup\"]').click(); null")
        scrollers = until(lambda: cdp.evaluate("""(() => {
          const panel = document.querySelector('[data-surface="jobs"]'), body = panel.querySelector('.panel-body');
          const list = document.querySelector('#jobs-list'), row = list.querySelector('.job-gate-name').closest('.job');
          const clones = Array.from({length: 30}, () => list.appendChild(row.cloneNode(true)));
          // Wide: a list under 600px shows the gate names in the flow, not absolute.
          list.style.width = '700px';
          const got = {body: body.scrollHeight > body.clientHeight, panel: panel.scrollHeight - panel.clientHeight};
          list.style.width = '';
          clones.forEach((c) => c.remove());
          return got;
        })()"""), lambda s: s and s["body"], 5)
        # A running timer row keeps its status readable and its buttons inside the panel:
        # "running since … Stop Run now" once squeezed the status to nothing, its hidden text
        # wrapping a word a line (a tall blank row) and Run now past the edge (2026-12-02).
        running = json.loads(json.dumps(JOBS_VIEW))
        running["timers"][0]["systemd"].update(running=True, since=time.time())
        timer_row = cdp.evaluate("""(async (running, same) => {
          const jobs = await import('./jobs.js');
          jobs.jobsRead(running);
          const host = document.querySelector('#jobs-timers');
          host.style.width = '520px';
          const row = host.querySelector('.job-timer'), status = row.querySelector('.job-status');
          const got = {stop: !!row.querySelector('.job-running'), over: row.scrollWidth - row.clientWidth,
                       status: Math.round(status.getBoundingClientRect().width)};
          host.style.width = '';
          jobs.jobsRead(same);
          return got;
        })(""" + json.dumps(running) + ", " + json.dumps(JOBS_VIEW) + ")")
        cdp.key("2", "Digit2", text="2")
        until(lambda: cdp.evaluate(MODE_STATE), lambda st: st.get("mode") == "board", 5)
        if scrollers != {"body": True, "panel": 0}:
            return fail(f"a long jobs list scrolls the panel as well as its body: {scrollers}")
        if not timer_row or not timer_row["stop"] or timer_row["over"] > 0 or timer_row["status"] < 150:
            return fail(f"a running timer row squeezes its status or runs past the panel: {timer_row}")
        # An answer that changes one row repaints that row only: every row under it stays
        # in place, never taken out and put back, since WebKitGTK scrolled the panel to its
        # top on such a run of moves (Run now on git-sync, 2026-12-02). Then the list as it was.
        changed = json.loads(json.dumps(JOBS_VIEW))
        changed["jobs"][0]["status"] = "ran"
        moved = cdp.evaluate("""(async (changed, same) => {
          const jobs = await import('./jobs.js');
          const list = document.querySelector('#jobs-list');
          const seen = {removed: 0, moved: 0};
          const watch = new MutationObserver(() => {});
          watch.observe(list, {childList: true});
          jobs.jobsRead(changed);
          for (const m of watch.takeRecords()) for (const n of m.removedNodes) {
            seen.removed += 1;
            if (n.isConnected) seen.moved += 1;
          }
          watch.disconnect();
          jobs.jobsRead(same);
          return seen;
        })(""" + json.dumps(changed) + ", " + json.dumps(JOBS_VIEW) + ")")
        if not moved or not moved["removed"] or moved["moved"]:
            return fail(f"an answer changing dream-tick moved the rows under it: {moved}")
        # Each gate cell's hover says what that gate asks, not only its name.
        tips = cdp.evaluate("Object.fromEntries([...document.querySelector('#jobs-list .job')"
                            ".querySelectorAll('.job-gates button.job-gate')]"
                            ".map(c => [c.textContent, c.title || c.dataset.tip]))")
        if len(tips or {}) != 5 or "10 minutes" not in tips.get("afk", "") \
                or any("gate says yes" in t for t in tips.values()):
            return fail(f"the gate chips do not explain their gates: {tips}")
        cdp.evaluate("document.querySelector('#jobs-list .job input[type=checkbox]').click()")
        until(lambda: jobs_frames, bool, 5)
        want_change = {"job": "dream-tick", "enabled": False}
        if not jobs_frames or jobs_frames[-1].get("change") != want_change:
            return fail(f"switching dream-tick off sent no jobs.save: {jobs_frames}")
        jobs_off = until(
            lambda: cdp.evaluate("document.querySelector('#jobs-list .job').className"),
            lambda c: "off" in c, 5)
        if "off" not in (jobs_off or ""):
            return fail(f"the saved answer did not repaint dream-tick as off: {jobs_off!r}")
        # The list is the priority and the numbers stay hidden: no rank field
        # anywhere. The order moves by the grip alone, the arrow buttons gone (2026-11-26).
        shown = cdp.evaluate("""(() => ({
          ranks: document.querySelectorAll('#jobs-list input.job-rank').length,
          arrows: document.querySelectorAll('#jobs-list .job-move button').length,
          grips: [...document.querySelectorAll('#jobs-list .job')].map(
            r => r.querySelector('.job-move .job-grip')?.tabIndex),
        }))()""")
        if shown != {"ranks": 0, "arrows": 0, "grips": [0, 0, 0]}:
            return fail(f"the jobs panel shows a priority number, an arrow or no focusable grip: {shown}")
        # The up arrow key on observe's grip sends the whole new order, and the answer's
        # order is what the list redraws in. (dream-tick was switched off just above, which
        # does not move it.) The rows the move leaves alone stay the same nodes:
        # rebuilding the whole panel on every save read as the page redrawing.
        cdp.evaluate("""(() => {
          for (const n of document.querySelectorAll('#jobs-list > *, #jobs-timers > *, #jobs-head > *'))
            n.dataset.before = '1';
          const grip = [...document.querySelectorAll('#jobs-list .job')]
            .find(r => r.querySelector('b').textContent === 'observe').querySelector('.job-grip');
          grip.focus();
          grip.dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowUp', bubbles: true}));
        })()""")
        want_rank = {"order": ["observe", "dream-tick", "prospect-event"]}
        until(lambda: jobs_frames[-1].get("change"), lambda c: c == want_rank, 5)
        if jobs_frames[-1].get("change") != want_rank:
            return fail(f"moving observe up sent no whole order: {jobs_frames[-1]}")
        ranked = until(
            lambda: cdp.evaluate("[...document.querySelectorAll('#jobs-list .job b')]"
                                 ".map(b => b.textContent)"),
            lambda ids: ids == ["observe", "dream-tick", "prospect-event"], 5)
        kept = cdp.evaluate("""[...document.querySelectorAll(
            '#jobs-list > *, #jobs-timers > *, #jobs-head > *')].map(n =>
          (n.querySelector('b, h3, h4')?.textContent || n.className) + ':' + (n.dataset.before || ''))""")
        # dream-tick alone is new: the fake's answer forgets the switch-off above.
        want_kept = {"General:1", "observe:1", "dream-tick:", "prospect-event:1"}
        if not kept or not want_kept <= set(kept) or any(not k.endswith(":1") for k in kept
                                                         if k not in want_kept):
            return fail(f"moving one job rebuilt rows it did not change: {kept}")
        # Up on the first row and down on the last send nothing: the next frame is the
        # shift move below. Shift with an arrow sends the job to the top or the bottom, not
        # one place; the round trip leaves the order the checks below expect.
        frames_before = len(jobs_frames)
        cdp.evaluate("""(() => { const g = [...document.querySelectorAll('#jobs-list .job-grip')];
          g[0].dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowUp', bubbles: true}));
          g.at(-1).dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowDown', bubbles: true})); })()""")
        for key, want in (("ArrowUp", ["prospect-event", "observe", "dream-tick"]),
                          ("ArrowDown", ["observe", "dream-tick", "prospect-event"])):
            cdp.evaluate(f"""(() => {{
              const row = [...document.querySelectorAll('#jobs-list .job')]
                .find(r => r.querySelector('b').textContent === 'prospect-event');
              row.querySelector('.job-grip').dispatchEvent(
                new KeyboardEvent('keydown', {{key: '{key}', bubbles: true, shiftKey: true}}));
            }})()""")
            moved = until(
                lambda: cdp.evaluate("[...document.querySelectorAll('#jobs-list .job b')]"
                                     ".map(b => b.textContent)"),
                lambda ids, want=want: ids == want, 5)
            if moved != want or jobs_frames[-1].get("change") != {"order": want}:
                return fail(f"shift-arrow did not send prospect-event to the end: {moved}")
        if len(jobs_frames) != frames_before + 2:
            return fail("up on the first row or down on the last sent an order:"
                        f" {jobs_frames[frames_before:]}")
        # General settings stand alone at the top; the dream numbers sit right
        # above the dream job they steer, not in a footer.
        blocks = cdp.evaluate("""[...document.querySelectorAll('#jobs-list > :not(.job-colhead)')].map(n =>
          n.classList.contains('job') ? n.querySelector('b').textContent
          : n.querySelector('h3').textContent + ':' + [...n.querySelectorAll('input')]
            .map(i => i.value).join(','))""")
        if blocks != ["General:10,2", "observe", "Dreaming:6,120", "dream-tick", "prospect-event"]:
            return fail("the jobs panel's blocks are not General, then Dreaming"
                        f" above dream-tick: {blocks}")
        # A general number leaves as a dream-knob save naming that key.
        cdp.evaluate("""(() => { const i = document.querySelector('#jobs-list .job-general input');
          i.value = '15'; i.dispatchEvent(new Event('change')); })()""")
        want_afk = {"dream": {"afk_minutes": 15}}
        until(lambda: jobs_frames[-1].get("change"), lambda c: c == want_afk, 5)
        if jobs_frames[-1].get("change") != want_afk:
            return fail(f"editing 'away for' sent no afk_minutes save: {jobs_frames[-1]}")
        # The start time sits beside the interval, shows the manifest's value,
        # and a change leaves as a jobs.save naming it.
        starts = cdp.evaluate("[...document.querySelectorAll('#jobs-list .job')]"
                              ".map(r => [r.querySelector('b').textContent,"
                              " r.querySelector('input.job-start').value])")
        if sorted(starts) != [["dream-tick", ""], ["observe", ""], ["prospect-event", "17:00"]]:
            return fail(f"the jobs panel did not show each job's start time: {starts}")
        cdp.evaluate("""(() => {
          const row = [...document.querySelectorAll('#jobs-list .job')]
            .find(r => r.querySelector('b').textContent === 'prospect-event');
          const at = row.querySelector('input.job-start');
          at.value = '18:30';
          at.dispatchEvent(new Event('change'));
        })()""")
        want_start = {"job": "prospect-event", "start": "18:30"}
        until(lambda: jobs_frames[-1].get("change"), lambda c: c == want_start, 5)
        if jobs_frames[-1].get("change") != want_start:
            return fail(f"setting a start time sent no jobs.save: {jobs_frames[-1]}")
        # The folder line: only on the job that names a folder, showing this box's
        # path, and a change leaves as a jobs.save naming it.
        folders = cdp.evaluate("[...document.querySelectorAll('#jobs-list input.job-folder')]"
                               ".map(i => [i.closest('.job').querySelector('b').textContent,"
                               " i.value])")
        if folders != [["observe", "~/meetings"]]:
            return fail(f"the folder line is not on observe alone: {folders}")
        cdp.evaluate("""(() => { const i = document.querySelector('#jobs-list input.job-folder');
          i.value = ' ~/Documents/meetings '; i.dispatchEvent(new Event('change')); })()""")
        want_folder = {"job": "observe", "folder": "~/Documents/meetings"}
        until(lambda: jobs_frames[-1].get("change"), lambda c: c == want_folder, 5)
        if jobs_frames[-1].get("change") != want_folder:
            return fail(f"setting a folder sent no jobs.save: {jobs_frames[-1]}")
        # The count line likewise: a number leaves as a number, an emptied box as "".
        counts = cdp.evaluate("[...document.querySelectorAll('#jobs-list input.job-count')]"
                              ".map(i => [i.closest('.job').querySelector('b').textContent,"
                              " i.value, i.placeholder])")
        if counts != [["prospect-event", "", "30"]]:
            return fail(f"the count line is not on prospect-event alone, empty: {counts}")
        for typed, want in (("400", 400), ("", "")):
            cdp.evaluate("((v) => { const i = document.querySelector('#jobs-list input.job-count');"
                         " i.value = v; i.dispatchEvent(new Event('change')); })(" + json.dumps(typed) + ")")
            want_count = {"job": "prospect-event", "count": want}
            until(lambda w=want_count: jobs_frames[-1].get("change"), lambda c, w=want_count: c == w, 5)
            if jobs_frames[-1].get("change") != want_count:
                return fail(f"setting the count to {typed!r} sent no jobs.save: {jobs_frames[-1]}")
        # Graded by eye: the start field's place beside the interval is layout, not text.
        # The panel sits on one page only: open each in turn until it has a box.
        box = cdp.evaluate("""(() => { const p = document.querySelector('[data-surface=jobs]');
          for (const b of document.querySelectorAll('#modes button[data-mode]')) {
            if (p.getClientRects().length) break;
            b.click();
          }
          p.scrollIntoView({block: 'center'}); const r = p.getBoundingClientRect();
          return {x: r.x, y: r.y, width: r.width, height: Math.min(r.height, 520)}; })()""")
        shot.with_name("cockpit-jobs-start.png").write_bytes(base64.b64decode(
            cdp.call("Page.captureScreenshot", format="png", clip={**box, "scale": 1})["data"]))
        # At every width the page's zoom can leave the panel: the grip sits on the name's
        # line, and Run now ends at the row's right edge. A merge once dropped the row's
        # CSS and the arrows stood alone above the name, Run now at the left (2026-11-11).
        for width in (1000, 740, 660, 560, 380):
            rows = cdp.evaluate("""((w) => { const list = document.querySelector('#jobs-list');
              list.style.width = w + 'px';
              const mid = (n) => { const r = n.getBoundingClientRect(); return (r.top + r.bottom) / 2; };
              return [...list.querySelectorAll('.job')].map(r => [r.querySelector('b').textContent,
                Math.round(Math.abs(mid(r.querySelector('.job-move')) - mid(r.querySelector('.job-switch')))),
                Math.round(r.getBoundingClientRect().right
                  - r.querySelector('.job-actions').getBoundingClientRect().right)]); })("""
                               + str(width) + ")")
            shot.with_name(f"cockpit-jobs-{width}.png").write_bytes(base64.b64decode(
                cdp.call("Page.captureScreenshot", format="png", clip={**box, "scale": 1})["data"]))
            if len(rows) != 3 or any(off > 2 or gap > 2 for _, off, gap in rows):
                return fail(f"at {width}px a job row's grip left the name's line or Run now"
                            f" left the right edge ([job, off line px, gap to right px]): {rows}")
            # Wide, the gate names are said once in the header and each row's dot sits under
            # its name (at 660 the last pass drops under the name, the columns stay);
            # narrow, the header goes and each cell shows its own name.
            cols = cdp.evaluate("""(() => { const list = document.querySelector('#jobs-list');
              const xs = (n) => [...n.querySelectorAll('.job-gate')].map(c => {
                const r = c.getBoundingClientRect(); return Math.round(r.left + r.width / 2); });
              const head = list.querySelector('.job-colhead');
              return {head: head.getClientRects().length ? xs(head) : null,
                rows: [...list.querySelectorAll('.job')].map(xs),
                named: [...list.querySelectorAll('.job .job-gate-name')]
                  .every(n => n.getBoundingClientRect().width > 4),
                // A running job's Stop never runs under Run now.
                clash: [...list.querySelectorAll('.job-state button')].filter(s => {
                  const a = s.getBoundingClientRect(), r = s.closest('.job')
                    .querySelector('.job-actions').getBoundingClientRect();
                  return a.right > a.left && a.right > r.left && a.bottom > r.top && a.top < r.bottom;
                }).length}; })()""")
            if cols["clash"]:
                return fail(f"at {width}px a running job's Stop runs under Run now: {cols}")
            if width >= 600:
                if not cols["head"] or len(cols["head"]) != 5 \
                        or any(r != cols["head"] for r in cols["rows"]) or cols["named"]:
                    return fail(f"at {width}px the gate dots are not under the header's names: {cols}")
            elif cols["head"] is not None or not cols["named"]:
                return fail(f"at {width}px the header stayed or a gate lost its name: {cols}")
        cdp.evaluate("document.querySelector('#jobs-list').style.width = ''")
        # A row dragged by its grip: the rows it passes step up into its place, and the
        # drop sends the whole order; dragged back, the list is as it was. A real mouse, held once
        # mid-way for the picture.
        def grips():
            return cdp.evaluate("""Object.fromEntries([...document.querySelectorAll('#jobs-list > .job')]
              .map(r => { const g = r.querySelector('.job-grip').getBoundingClientRect(),
                b = r.getBoundingClientRect();
                return [r.dataset.job, [g.left + g.width / 2, g.top + g.height / 2, b.top, b.bottom]]; }))""")
        # One line per row and the header at the panel's top, so every grip is on screen.
        cdp.evaluate("""(() => { const l = document.querySelector('#jobs-list'); l.style.width = '1000px';
          l.querySelector('.job-colhead').scrollIntoView({block: 'start'}); })()""")
        drag_names = "[...document.querySelectorAll('#jobs-list .job b')].map(b => b.textContent)"
        drag_order = cdp.evaluate(drag_names)
        drag_top, drag_end = drag_order[0], drag_order[-1]
        spots = grips()
        list_top = "Math.round(document.querySelector('#jobs-list').getBoundingClientRect().top)"
        rest_top = cdp.evaluate(list_top)
        x, y = spots[drag_top][:2]
        cdp.call("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y, button="left", clickCount=1)
        for i in range(1, 5):
            cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=x,
                     y=y + (spots[drag_end][3] + 4 - y) * i / 4, button="left", buttons=1)
        marked = cdp.evaluate("[...document.querySelectorAll('#jobs-list > .job:not(.dragging)')]"
                              ".filter(r => r.style.transform.startsWith('translateY(-')).map(r => r.dataset.job)")
        shot.with_name("cockpit-jobs-drag.png").write_bytes(base64.b64decode(
            cdp.call("Page.captureScreenshot", format="png", clip={**box, "scale": 1})["data"]))
        cdp.call("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=spots[drag_end][3] + 4,
                 button="left", clickCount=1)
        # The drop moves nothing above the list (a "saving…" line once pushed it all down).
        dropped_top = cdp.evaluate(list_top)
        placed = cdp.evaluate(drag_names)
        want = drag_order[1:] + [drag_top]
        dropped = until(lambda: cdp.evaluate(drag_names), lambda ids: ids == want, 5)
        if marked != drag_order[1:] or dropped != want or placed != want or dropped_top != rest_top \
                or jobs_frames[-1].get("change") != {"order": want}:
            return fail(f"dragging {drag_top} below the last job: slid {marked}, order {placed} at the drop"
                        f" and {dropped} after the answer, list top {rest_top} then {dropped_top},"
                        f" sent {jobs_frames[-1].get('change')}")
        spots = grips()
        cdp.drag(*spots[drag_top][:2], 0, spots[want[0]][2] + 4 - spots[drag_top][1])
        dropped = until(lambda: cdp.evaluate(drag_names), lambda ids: ids == drag_order, 5)
        if dropped != drag_order or cdp.evaluate("document.querySelectorAll('#jobs-list .dragging, .jobs.sorting,"
                                           " #jobs-list > .job[style*=translate]').length"):
            return fail(f"dragging {drag_top} back to the top left {dropped} or a drag mark behind")
        # From the keyboard: a real down arrow on the focused grip moves its job one place and
        # the grip keeps the focus, so a second press moves it on; up brings it back.
        cdp.evaluate(f"document.querySelector('#jobs-list .job[data-job=\"{drag_top}\"] .job-grip').focus()")
        for key, code, want in (("ArrowDown", 40, [drag_order[1], drag_top, *drag_order[2:]]),
                                ("ArrowUp", 38, drag_order)):
            for kind in ("rawKeyDown", "keyUp"):
                cdp.call("Input.dispatchKeyEvent", type=kind, key=key, code=key,
                         windowsVirtualKeyCode=code)
            moved = until(lambda: cdp.evaluate(drag_names), lambda ids, want=want: ids == want, 5)
            focus = cdp.evaluate("document.activeElement.closest('.job')?.dataset.job")
            if moved != want or focus != drag_top or jobs_frames[-1].get("change") != {"order": want}:
                return fail(f"{key} on {drag_top}'s grip left {moved}, the focus on {focus!r},"
                            f" sent {jobs_frames[-1].get('change')}")
        cdp.evaluate("document.querySelector('#jobs-list').style.width = ''")
        # The column names stay in view while the jobs scroll under them: the panel is
        # wide enough for the header, cut short and scrolled to the last runner job, and the header is still what sits at its top.
        stuck = cdp.evaluate("""(() => { const head = document.querySelector('#jobs-list .job-colhead');
          const body = head.closest('.panel-body'); body.style.maxHeight = '160px';
          head.parentElement.style.width = '1000px';
          const last = [...document.querySelectorAll('#jobs-list .job')].pop();
          last.scrollIntoView({block: 'end'});
          const r = head.getBoundingClientRect(), x = r.left + 60, y = r.top + r.height / 2;
          const hit = document.elementFromPoint(x, y), b = body.getBoundingClientRect();
          const out = {scrolled: body.scrollTop,
            top: Math.round(r.top - body.getBoundingClientRect().top),
            hit: !!(hit && hit.closest('.job-colhead')),
            lastShown: last.getBoundingClientRect().top >= b.top
              && last.getBoundingClientRect().bottom <= b.bottom + 2};
          body.style.maxHeight = ''; body.scrollTop = 0; head.parentElement.style.width = '';
          return out; })()""")
        if not stuck["scrolled"] or not stuck["lastShown"] or not stuck["hit"] or abs(stuck["top"]) > 24:
            return fail(f"scrolled to the last job, the column names left the panel's top: {stuck}")
        cdp.key("2", "Digit2", text="2")
        until(lambda: cdp.evaluate(MODE_STATE), lambda st: st.get("mode") == "board", 5)
        # The tier picker: shown only on the job that declares a model, and a pick
        # leaves as a jobs.save naming that tier.
        pickers = cdp.evaluate("[...document.querySelectorAll('#jobs-list select.job-model')]"
                               ".map(s => [s.closest('.job').querySelector('b').textContent,"
                               " s.value, [...s.options].map(o => o.value)])")
        # A completion-mode job lists the completion tiers only: the agent tier is left out.
        if pickers != [["prospect-event", "tier:sonnet",
                        ["tier:ctx-local", "tier:ctx-flash", "tier:haiku", "tier:sonnet",
                         "tier:opus"]]]:
            return fail(f"the model picker is not on prospect-event alone: {pickers}")
        # A job that calls no model shows nothing for it: no label, no "no model".
        # A disabled job's skip reason is left to its dimmed row, and the
        # runner's pass time to the hover.
        quiet = cdp.evaluate("""[...document.querySelectorAll('#jobs-list .job')].map(r => [
          r.querySelector('b').textContent,
          [...r.querySelectorAll('.job-floor')].some(n => n.textContent === 'model'),
          r.querySelector('.job-status').textContent])""")
        if quiet != [["dream-tick", False, "skipped (change) · never ran"], ["observe", False, "ran"],
                     ["prospect-event", True, "never ran"]] \
                or "no model" in cdp.evaluate("document.querySelector('#jobs-list').textContent"):
            return fail(f"the jobs panel still shows noise: {quiet}")
        cdp.evaluate("(() => { const s = document.querySelector('#jobs-list select.job-model');"
                     " s.value = 'tier:haiku'; s.dispatchEvent(new Event('change')); })()")
        picked = until(lambda: jobs_frames[-1].get("change"),
                       lambda c: c == {"job": "prospect-event", "model": "haiku"}, 5)
        if picked != {"job": "prospect-event", "model": "haiku"}:
            return fail(f"picking a tier sent no jobs.save naming it: {picked}")
        # The one picker, everywhere: a pick in the header, each of the Coder's two menus and the
        # Morning page's leaves as the message that picker owns, with the value it listed.
        sels = ("#model-select", "#coder-planner", "#coder-coder", "#direction-model")
        offered = cdp.evaluate("[" + ",".join(
            f"[...document.querySelector('{q}').options].map(o => o.value)" for q in sels) + "]")
        # One list everywhere, in one order: local, cloud, the subscription last (2026-10-21).
        tiers = ["tier:ctx-local", "tier:ctx-flash", "tier:haiku", "tier:sonnet", "tier:opus"]
        ggufs = ["local:/m/Qwen3-0.6B-Q8_0.gguf", "local:/m/Nemotron-4B.gguf"]
        if offered != [["none", "on-demand", "sharing", "stt", *ggufs, *tiers[1:]], ["", *tiers],
                       ["", *tiers], tiers]:
            return fail(f"the pickers did not list what the gateway sent each: {offered}")
        disabled = cdp.evaluate("[...document.querySelectorAll('#model-select option,"
                                " #coder-planner option, #coder-coder option,"
                                " #direction-model option, #jobs-list select.job-model option')]"
                                ".filter(o => o.disabled).length")
        if disabled != 0:
            return fail(f"a picker greyed {disabled} options instead of leaving them out")
        local = cdp.evaluate("(() => { const s = document.querySelector('#model-select');"
                             " return [s.value,"
                             " [...s.querySelectorAll('optgroup[label=local] option')]"
                             ".map(o => o.textContent)]; })()")
        if local != [ggufs[0], ["Qwen3 0.6B", "Nemotron 4B"]]:
            return fail(f"the header picker did not list the GGUFs on disk by name: {local}")
        if cdp.evaluate("document.querySelector('#gguf-select')") is not None:
            return fail("the separate GGUF menu is still on the page")

        # The compose box's switch: both ways, each press one chat.mode message, and the button
        # shows what the gateway answered with.
        mode = ("(() => { const b = document.querySelector('#compose-mode');"
                " return [b.textContent, b.getAttribute('aria-pressed'), b.disabled]; })()")
        model_frames.clear()
        if cdp.evaluate(mode) != ["agent", "true", False]:
            return fail(f"the chat switch did not open on agent: {cdp.evaluate(mode)}")
        for want_mode, want_state in (("completion", ["one completion", "false", False]),
                                      ("agent", ["agent", "true", False])):
            cdp.evaluate("document.querySelector('#compose-mode').click()")
            # The frame too: the page can draw the state before its frame is sent.
            state = until(lambda: cdp.evaluate(mode), lambda v, w=want_state, m=want_mode: v == w
                          and model_frames[-1:] == [{"type": "chat.mode", "mode": m}], 5)
            if state != want_state or model_frames[-1] != {"type": "chat.mode", "mode": want_mode}:
                return fail(f"pressing the chat switch to {want_mode}: {state}, {model_frames}")

        # The thinking switch: the chat button and the research checkbox each send one
        # thinking.set for their own lane and draw what the gateway answered.
        think = ("(() => { const b = document.querySelector('#compose-think'),"
                 " c = document.querySelector('#research-think');"
                 " return [b.getAttribute('aria-pressed'), b.disabled, c.checked]; })()")
        model_frames.clear()
        for press, want_frame, want_state in (
                ("#compose-think", {"type": "thinking.set", "lane": "chat", "on": True},
                 ["true", False, False]),
                ("#research-think", {"type": "thinking.set", "lane": "research", "on": True},
                 ["true", False, True]),
                ("#compose-think", {"type": "thinking.set", "lane": "chat", "on": False},
                 ["false", False, True])):
            cdp.evaluate(f"document.querySelector('{press}').click()")
            # A checkbox is checked on the click itself, before its frame goes out.
            state = until(lambda: cdp.evaluate(think), lambda v, w=want_state, f=want_frame: v == w
                          and model_frames[-1:] == [f], 5)
            if state != want_state or model_frames[-1] != want_frame:
                return fail(f"pressing {press}: {state}, {model_frames}")

        # The speak switch: each press one voice.set, the button drawing what came back.
        speak = "document.querySelector('#compose-voice').getAttribute('aria-pressed')"
        model_frames.clear()
        for want in (False, True):
            cdp.evaluate("document.querySelector('#compose-voice').click()")
            state = until(lambda: cdp.evaluate(speak), lambda v, w=want: v == str(w).lower()
                          and model_frames[-1:] == [{"type": "voice.set", "on": w}], 5)
            if state != str(want).lower() or model_frames[-1] != {"type": "voice.set", "on": want}:
                return fail(f"pressing speak to {want}: {state}, {model_frames}")

        # Talk's tools menu: the button opens the list, filed in groups (Google, then Calendar
        # and Gmail inside it). An untick sends tools.set with that name off and the button
        # counts what is left; a group's box switches every tool under it and reads half-ticked
        # when only some are on; all on clears it. Boxes in page order: calendar_add_event,
        # calendar_next_meeting, gmail_draft, docs, mail; groups: Google, Calendar, Gmail,
        # Knowledge, System (1 ticked, 0.5 half, 0 not).
        tools = ("(() => { const q = (s) => document.querySelector(s);"
                 " return [q('#compose-tools').textContent,"
                 " q('#compose-tools-menu').matches(':popover-open'),"
                 " [...document.querySelectorAll('#compose-tools-list input[value]')].map((b) => b.checked),"
                 " [...document.querySelectorAll('#compose-tools-list .tools-group-box')]"
                 ".map((b) => b.indeterminate ? 0.5 : b.checked ? 1 : 0),"
                 # a group's box sits in its fold's heading and must not fold or unfold it
                 " [...document.querySelectorAll('#compose-tools-list .tools-group')].some((g) => g.open)]; })()")
        group_box = ("[...document.querySelectorAll('#compose-tools-list .tools-group > summary')]"
                     ".find((s) => s.textContent.startsWith({name})).querySelector('input')")
        model_frames.clear()
        cdp.evaluate("document.querySelector('#compose-tools').click()")
        state = until(lambda: cdp.evaluate(tools), lambda v: v[1] and v[2] == [True] * 5, 5)
        if state != ["tools", True, [True] * 5, [1, 1, 1, 1, 1], False]:
            return fail(f"opening the tools menu: {state}")
        for press, off, label, boxes, groups in (
            ("document.querySelector('#compose-tools-list input[value=mail]')", ["mail"],
             "tools 4/5", [True, True, True, True, False], [1, 1, 1, 1, 0]),
            (group_box.format(name=json.dumps("Google")),
             ["calendar_add_event", "calendar_next_meeting", "gmail_draft", "mail"],
             "tools 1/5", [False, False, False, True, False], [0, 0, 0, 1, 0]),
            (group_box.format(name=json.dumps("Calendar")), ["gmail_draft", "mail"],
             "tools 3/5", [True, True, False, True, False], [0.5, 1, 0, 1, 0]),
            ("document.querySelector('#compose-tools-menu [data-all=on]')", [],
             "tools", [True] * 5, [1, 1, 1, 1, 1]),
        ):
            cdp.evaluate(f"{press}.click()")
            want = {"type": "tools.set", "off": off}
            state = until(lambda: cdp.evaluate(tools), lambda v, w=want, t=label: v[0] == t
                          and model_frames[-1:] == [w], 5)
            if state != [label, True, boxes, groups, False] or model_frames[-1:] != [want]:
                return fail(f"tools menu after {press}: {state}, {model_frames[-1:]}, wanted {off}")
        cdp.evaluate("document.querySelector('#compose-tools-menu').hidePopover()")

        # Talk's research switch: on, the chat-only switches give way to deep and think,
        # which press the Research panel's own boxes, and Send hands the text to its form.
        rmode = ("(() => { const q = (s) => document.querySelector(s);"
                 " return [q('#compose-research').getAttribute('aria-pressed'),"
                 " q('#compose-mode').hidden, q('#compose-think').hidden,"
                 " q('#compose-deep').hidden, q('#compose-rthink').hidden,"
                 " q('#compose-input').placeholder]; })()")
        cdp.evaluate("document.querySelector('#compose-research').click()")
        state = until(lambda: cdp.evaluate(rmode), lambda v: v and v[0] == "true", 5)
        if state != ["true", True, True, False, False, "Ask a research question…"]:
            return fail(f"turning Talk's research switch on: {state}")
        cdp.evaluate("document.querySelector('#compose-deep').click()")
        deep = cdp.evaluate("[document.querySelector('#research-deep').checked,"
                            " document.querySelector('#compose-deep').getAttribute('aria-pressed')]")
        if deep != [True, "true"]:
            return fail(f"Talk's deep did not tick the Research panel's box: {deep}")
        cdp.evaluate("document.querySelector('#compose-deep').click()")
        cdp.evaluate("(() => { const i = document.querySelector('#compose-input');"
                     " i.value = 'what is a gate'; document.querySelector('#compose-form').requestSubmit(); })()")
        ran = until(lambda: list(page_frames[-1]), lambda f: "research.run" in f, 5)
        if "research.run" not in ran or "chat" in ran[-3:]:
            return fail(f"Send in research mode did not start a research run: {ran[-5:]}")
        noted = cdp.evaluate("[...document.querySelectorAll('#transcript .msg-note')].map((n) => n.textContent).pop()")
        if not noted or "what is a gate" not in noted:
            return fail(f"Send in research mode wrote no note in the talk: {noted}")
        # The fake gateway never answers a run: its error frees the form for the legs after.
        send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "research.error",
                                               "value": {"error": "selftest"}}).encode(), mask=False)
        cdp.evaluate("document.querySelector('#compose-research').click()")
        state = until(lambda: cdp.evaluate(rmode), lambda v: v and v[0] == "false", 5)
        if state != ["false", False, False, True, True, "Message hai…"]:
            return fail(f"turning Talk's research switch off: {state}")
        # "hey jarvis" fills the box while Talk's page is hidden: shown again, its line is whole.
        cdp.evaluate("document.dispatchEvent(new CustomEvent('pronis:jump', {detail: {surface: 'talk'}}))")
        until(lambda: cdp.evaluate("!!document.querySelector('#compose-input').offsetParent"), bool, 5)
        # "hey jarvis" is the Voice addon's: the composer choice is hidden until an addons.read says voice is on.
        wake_shown = "(() => { const w = document.querySelector('#compose-wake');" \
                     " return !!w.offsetParent && !w.hidden; })()"
        if cdp.evaluate(wake_shown):
            return fail("the hey jarvis choice shows with the Voice addon off")
        shot.with_name("cockpit-wake-off.png").write_bytes(
            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        voice_row = {"id": "voice", "name": "Voice", "description": "Wake word.", "default": False,
                     "enabled": True, "new": False, "installed": True, "slots": ["voice"],
                     "tier": "supported", "error": None}
        send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "addons.read",
                   "value": {"addons": ADDON_ROWS + [voice_row]}}).encode(), mask=False)
        if not until(lambda: cdp.evaluate(wake_shown), bool, 5):
            return fail("the hey jarvis choice does not appear when the Voice addon is on")
        shot.with_name("cockpit-wake-on.png").write_bytes(
            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        # The pen swaps the choice for a field; Enter sends the phrase and the choice reads it back.
        model_frames.clear()
        cdp.evaluate("document.querySelector('#compose-wake-edit').click()")
        editing = "(() => { const f = document.querySelector('#compose-wake-phrase');" \
                  " return [!!f.offsetParent, document.activeElement === f," \
                  " document.querySelector('#compose-wake').hidden]; })()"
        if until(lambda: cdp.evaluate(editing), lambda v: v == [True, True, True], 5) != [True, True, True]:
            return fail(f"the wake pen does not open the phrase field: {cdp.evaluate(editing)}")
        shot.with_name("cockpit-wake-phrase.png").write_bytes(
            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        cdp.evaluate("(() => { const f = document.querySelector('#compose-wake-phrase'); f.value = 'OK Computer';"
                     " f.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true})); })()")
        label = "document.querySelector('#compose-wake option[value=\"4\"]').textContent"
        if until(lambda: cdp.evaluate(label), lambda v: v == "ok computer: 4 s", 5) != "ok computer: 4 s" \
                or {"type": "wake.set", "phrase": "OK Computer"} not in model_frames \
                or not cdp.evaluate(wake_shown):
            return fail(f"saving the wake phrase: {cdp.evaluate(label)!r}, {model_frames}")
        print("ok wake      the pen edits the phrase, the choice reads it back", flush=True)
        send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "addons.read",
                   "value": {"addons": ADDON_ROWS + [{**voice_row, "enabled": False}]}}).encode(), mask=False)
        if until(lambda: cdp.evaluate(wake_shown), lambda v: v is False, 5) is not False:
            return fail("the hey jarvis choice stays after the Voice addon is switched off")
        print("ok wake      hey jarvis choice follows the Voice addon row (off, on, off again)", flush=True)
        cdp.evaluate("(() => { const i = document.querySelector('#compose-input');"
                     " i.closest('.panel').style.display = 'none';"
                     " i.value = 'hello'; i.dispatchEvent(new Event('input')); })()")
        until(lambda: cdp.evaluate("document.querySelector('#compose-input').clientHeight"),
              lambda h: h == 0, 5)
        cdp.evaluate("document.querySelector('#compose-input').closest('.panel').style.display = ''")
        fit = until(lambda: cdp.evaluate(
            "(() => { const i = document.querySelector('#compose-input');"
            " return [i.clientHeight, i.scrollHeight]; })()"),
            lambda v: v and v[0] >= v[1] > 20, 5)
        if not (fit and fit[0] >= fit[1] > 20):
            return fail(f"Talk's box filled while hidden is cut once shown: {fit}")
        cdp.evaluate(CLEAR_COMPOSE)
        # A long spoken question outgrows the box: it scrolls to the newest words.
        for name, value in (("sense.listening", {"active": True}),
                            ("voice.partial", {"text": "word " * 400})):
            send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": name,
                                                   "value": value}).encode(), mask=False)
        tail = until(lambda: cdp.evaluate(
            "(() => { const i = document.querySelector('#compose-input');"
            " return [i.scrollTop + i.clientHeight, i.scrollHeight]; })()"),
            lambda v: v and v[1] > 400 and v[0] >= v[1] - 2, 5)
        if not (tail and tail[1] > 400 and tail[0] >= tail[1] - 2):
            return fail(f"a long spoken question does not show its newest words: {tail}")
        send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "sense.listening",
                                               "value": {"active": False}}).encode(), mask=False)

        def pick_in(query, value):
            cdp.evaluate(f"(() => {{ const s = document.querySelector('{query}');"
                         f" s.value = '{value}';"
                         " s.dispatchEvent(new Event('change')); })()")
        model_frames.clear()
        pick_in("#model-select", "tier:haiku")
        pick_in("#direction-model", "tier:opus")
        until(lambda: len(model_frames) >= 2, bool, 5)
        # A model that only completes leaves the switch on completion, disabled with its
        # reason.
        only = until(lambda: cdp.evaluate(mode),
                     lambda v: v == ["one completion", "false", True], 5)
        if only != ["one completion", "false", True]:
            return fail(f"a completion-only model left the chat switch usable: {only}")
        pick_in("#model-select", "local:/m/Nemotron-4B.gguf")
        until(lambda: len(model_frames) >= 3, bool, 5)
        if model_frames[:3] != [{"type": "model.select", "model": "tier:haiku"},
                                {"type": "brief.model", "model": "tier:opus"},
                                {"type": "model.select", "model": "local:/m/Nemotron-4B.gguf"}]:
            return fail(f"the header, Morning and GGUF picks sent the wrong messages: "
                        f"{model_frames}")
        settled = until(lambda: cdp.evaluate(
            "[document.querySelector('#model-select').value,"
            " document.querySelector('#direction-model').value,"
            " document.querySelector('#model-select').disabled]"),
            lambda v: v == ["local:/m/Nemotron-4B.gguf", "tier:opus", False], 5)
        if settled != ["local:/m/Nemotron-4B.gguf", "tier:opus", False]:
            return fail(f"a pick did not stay on the menu the gateway answered with: {settled}")
        # Sharing: the friends' models are fetched when the header menu opens (never before),
        # listed directly below the local ones, an unavailable one left out (D.90); a
        # pick leaves as the shared id, and the switch row leaves as `sharing` and keeps the pick.
        if sharing_frames:
            return fail("the friends' models were asked for before the menu opened: "
                        f"{sharing_frames}")
        # The drawn menu (model-select.js): a real click on the button opens it and asks for the
        # friends' models; the listbox is on screen and holds the own box's row once they arrive;
        # ArrowDown then Enter picks the next row, which leaves as the message the header owns and
        # sets the hidden select; Escape closes it with the focus back on the button.
        btn_js = "document.querySelector('#model-select').nextElementSibling"
        # The header button draws no dot: the GPU dot beside it already says what this
        # computer and its box run, and two dots side by side read as one thing twice.
        shown = cdp.evaluate(f"(() => {{ const d = {btn_js}.querySelector('.model-dot');"
                             " return !!d && getComputedStyle(d).display !== 'none'; })()")
        if shown:
            return fail("the header's model button draws a dot beside the GPU dot")
        rect = cdp.evaluate(f"(() => {{ const r = {btn_js}.getBoundingClientRect();"
                            " return [r.left + r.width / 2, r.top + r.height / 2]; })()")
        cdp.click(*rect)
        until(lambda: sharing_frames, bool, 5)
        menu_js = ("(() => { const l = document.querySelector('.model-menu [role=listbox]');"
                   " if (!l) return null; const r = l.getBoundingClientRect();"
                   " return {rows: [...l.querySelectorAll('[role=option]')].map(o => o.textContent),"
                   " expanded: " + btn_js + ".getAttribute('aria-expanded'),"
                   " inside: r.left >= 0 && r.top >= 0 && r.right <= innerWidth"
                   " && r.bottom <= innerHeight,"
                   " active: !!document.getElementById("
                   "document.activeElement.getAttribute('aria-activedescendant'))}; })()")
        drawn = until(lambda: cdp.evaluate(menu_js),
                      lambda v: v and any("Qwen3-8B" in r for r in v["rows"]), 5)
        if not drawn or drawn["expanded"] != "true" or not drawn["inside"] or not drawn["active"] \
                or not any(r.startswith("Nemotron 4B") for r in drawn["rows"]):
            return fail(f"clicking the model button did not draw a usable listbox: {drawn}")
        model_frames.clear()
        cdp.key("ArrowDown", "ArrowDown")
        cdp.key("Enter", "Enter", text="\r")
        sent = until(lambda: model_frames, bool, 5)
        now = cdp.evaluate("document.querySelector('#model-select').value")
        if not sent or sent != [{"type": "model.select", "model": now}] \
                or now == "local:/m/Nemotron-4B.gguf" or cdp.evaluate(menu_js) is not None:
            return fail(f"ArrowDown + Enter sent {sent} with the select at {now!r}")
        until(lambda: not cdp.evaluate("document.querySelector('#model-select').disabled"), bool, 5)
        pick_in("#model-select", "local:/m/Nemotron-4B.gguf")
        until(lambda: cdp.evaluate("[document.querySelector('#model-select').value,"
                                   " document.querySelector('#model-select').disabled]"),
              lambda v: v == ["local:/m/Nemotron-4B.gguf", False], 5)
        # The Tiiny's row is chosen for this opening: it carries a hint, as the owner's did.
        tiiny = "box/tiiny/Qwen/Qwen3-8B"
        pick_in("#model-select", tiiny)
        until(lambda: cdp.evaluate("[document.querySelector('#model-select').value,"
                                   " document.querySelector('#model-select').disabled]"),
              lambda v: v == [tiiny, False], 5)
        model_frames.clear()
        cdp.click(*rect)
        until(lambda: cdp.evaluate(menu_js), bool, 5)
        # Opening shows no hover card on the chosen row (the owner saw it as a stuck hover); a
        # pointer resting on a row with a hint shows it.
        tip_js = "!document.querySelector('.model-menu .model-tip').hidden"
        shown = until(lambda: cdp.evaluate(tip_js), bool, 0.8)
        hint_at = cdp.evaluate(
            "(() => { const r = document.querySelector('.model-menu .model-row.active');"
            " const b = r.getBoundingClientRect();"
            " return [b.left + b.width / 2, b.top + b.height / 2]; })()")
        cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=hint_at[0], y=hint_at[1] - 2)
        cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=hint_at[0], y=hint_at[1])
        rested = until(lambda: cdp.evaluate(tip_js), bool, 3)
        if shown or not rested:
            return fail(f"the hover card was {'on at open' if shown else 'never shown on a rest'}")
        # The box's group header says its rest and its queue, and the rest counts down while open.
        rest_js = ("(() => { const e = document.querySelector('.model-menu .model-group-state');"
                   " return e && e.textContent; })()")
        first = until(lambda: cdp.evaluate(rest_js), bool, 5)
        later = until(lambda: cdp.evaluate(rest_js), lambda v: v and v != first, 3)
        if not first or not re.fullmatch(r"resting \d+:\d\d · 1 waiting", first) or later == first:
            return fail(f"the box's group does not count its rest down: {first!r} then {later!r}")
        cdp.key("Escape", "Escape")
        closed = until(lambda: cdp.evaluate("[!document.querySelector('.model-menu'),"
                                            f" document.activeElement === {btn_js}]"),
                       lambda v: v == [True, True], 5)
        if closed != [True, True] or model_frames:
            return fail(f"Escape did not close the menu onto its button quietly: {closed} {model_frames}")
        pick_in("#model-select", "local:/m/Nemotron-4B.gguf")
        until(lambda: cdp.evaluate("[document.querySelector('#model-select').value,"
                                   " document.querySelector('#model-select').disabled]"),
              lambda v: v == ["local:/m/Nemotron-4B.gguf", False], 5)
        print("ok picker    the drawn menu opens by click, picks by keyboard, closes on Escape",
              flush=True)
        shared_js = ("(() => { const g ="
                     " document.querySelector('#model-select optgroup[label=shared]');"
                     " return g && [g.previousElementSibling.label, [...g.children].map(o =>"
                     " [o.textContent, o.value, o.disabled, o.title])]; })()")
        shared_group = until(lambda: cdp.evaluate(shared_js), bool, 5)
        if shared_group != ["tiiny", [
                ["Tiny-Model-1B", "shared/ada-box/Tiny-Model-1B", False,
                 "answers on ada-box's box"]]]:
            return fail(f"the Shared group is not below the own box's as sent: {shared_group}")
        # The owner's own box is a group of its own directly below the local models, and the
        # menu's answer finding it keyless puts the key field on the setup card at once.
        box_js = ("(() => { const g ="
                  " document.querySelector('#model-select optgroup[label=tiiny]');"
                  " return g && [g.previousElementSibling.label, [...g.children].map(o =>"
                  " [o.textContent, o.value, o.title])]; })()")
        box_group = until(lambda: cdp.evaluate(box_js), bool, 5)
        if box_group != ["local", [["Qwen3-8B", "box/tiiny/Qwen/Qwen3-8B",
                                    "loaded on your tiiny: it answers right away"]]]:
            return fail(f"the Tiiny's group is not below the local models as sent: {box_group}")
        # Clearance: the Local model panel lists every model of this computer and the Tiiny the
        # moment the page connects (no menu opened), the estimator bar then the benchmark bar come
        # first, each row has a switch per kind and a benchmark tick, and Queue stays locked until
        # a cost of the ticked benchmark exists.
        clr_js = ("(() => { const r = document.querySelector('#board-clearance');"
                  " const q = (sel) => r.querySelector(sel);"
                  " return {kinds: r.querySelectorAll('input[data-kind]').length,"
                  " rows: r.querySelectorAll('.clearance-model').length,"
                  " boxes: [...r.querySelectorAll('.clearance-box-line')].map(e => e.textContent),"
                  " first: [...r.children].map(e => e.className).filter(c => /clearance-(judge|bench)/.test(c)),"
                  " ticks: [...r.querySelectorAll('input[data-bench]')].map(e => [e.disabled, e.parentNode.title]),"
                  " sources: [...r.querySelectorAll('.clearance-source')].map(e => e.firstChild.textContent),"
                  " rate: [...r.querySelectorAll('.clearance-rate')].map(e => e.textContent),"
                  " words: [...r.querySelectorAll('.clearance-nojob,.clearance-outclassed')].map(e => e.textContent),"
                  " queue: q('#clearance-queue') && q('#clearance-queue').disabled,"
                  " benchtitle: q('.clearance-bench') && q('.clearance-bench').title,"
                  " cost: q('.clearance-cost') && q('.clearance-cost').textContent}; })()")
        cdp.evaluate("document.querySelector('#clearance-at').value = '02:00';"
                     "document.querySelector('#clearance-at')"
                     ".dispatchEvent(new Event('input'))")
        clr = until(lambda: cdp.evaluate(clr_js), lambda v: bool(v and v["kinds"] >= 30), 5)
        if not clr or clr["kinds"] != 30 or clr["rows"] != 7:
            return fail(f"the clearance panel did not draw a switch per kind per model: {clr}")
        # Under this computer's line (from the snapshot, graded where the snapshot loads), one line
        # per box says what it runs.
        if clr["boxes"] != ["tiiny: Qwen3.6-35B-A3B"]:
            return fail(f"the top of the model panel does not say what each machine runs: {clr}")
        if clr["first"] != ["clearance-bar clearance-judge", "clearance-bar clearance-bench"]:
            return fail(f"the estimator bar and the benchmark bar are not first, in that order: {clr['first']}")
        if [t[0] for t in clr["ticks"]] != [True, True, True, False, False, False] or not all(
                "runs on a model box; this model is on this computer" in t[1] for t in clr["ticks"][:3]):
            return fail(f"a model off the boxes has its benchmark tick enabled, or says no reason: {clr['ticks']}")
        if sorted(set(clr["sources"])) != ["built-in table", "by its size (each kind needs a smallest size)",
                                           "set by you"]:
            return fail(f"the clearance sources are not said in plain words: {clr['sources']}")
        if clr["rate"] != ["agent/told, code: 8/11 (73%), needs 20 runs to judge"]:
            return fail(f"the measured rate line is wrong: {clr['rate']}")
        if clr["words"] != [
                "a bigger model you have does all of this; it is only a fallback",
                "cleared for nothing: it has no job here",
                "a bigger model you have does all of this; it is only a fallback"]:
            return fail(f"the outclassed and no-job lines are wrong: {clr['words']}")
        if "35B model takes about 5 hours" not in clr["benchtitle"] or "only when the box is idle" not in clr[
                "benchtitle"]:
            return fail(f"the benchmark's explanation is not in the bar's hover: {clr['benchtitle']}")
        if clr["queue"] is not True or not clr["cost"].startswith("Press Cost first"):
            return fail(f"Queue is not locked before a cost: {clr}")
        cdp.evaluate("document.querySelector('#board-clearance input[data-bench]:not(:disabled)').click()")
        until(lambda: cdp.evaluate("document.querySelector('#clearance-cost').disabled"),
              lambda v: v is False, 5)
        clearance_frames.clear()
        cdp.evaluate("document.querySelector('#clearance-cost').click()")
        until(lambda: cdp.evaluate("document.querySelector('#clearance-queue').disabled"),
              lambda v: v is False, 5)
        if clearance_frames != [{"type": "clearance.cost", "bench": ["Qwen/Qwen3.6-35B-A3B"], "tasks": 20}]:
            return fail(f"the cost sent {clearance_frames}")
        said = cdp.evaluate("document.querySelector('.clearance-cost').textContent")
        if "24 runs, about 4 hours" not in said or "load_seconds_per_model" not in said:
            return fail(f"the cost does not say its numbers and what is unmeasured: {said}")
        clearance_frames.clear()
        cdp.evaluate("document.querySelector('#board-clearance input[data-kind=code]').click()")
        until(lambda: clearance_frames, bool, 5)
        if (clearance_frames[0]["type"], clearance_frames[0]["model"], clearance_frames[0]["kinds"]) != (
                "clearance.set", "local/Lucy-Q8_0", ["code", "research"]):
            return fail(f"a switch sent {clearance_frames}")
        cdp.evaluate("document.querySelector('#board-clearance input[data-kind=code]').click()")
        until(lambda: len(clearance_frames) == 2, bool, 5)  # the switch back: the fake keeps "research"
        time.sleep(0.5)
        # The estimator: a done estimate shows its verdict and a proposal per model.
        est_js = ("(() => { const r = document.querySelector('#board-clearance');"
                  " return {verdict: (r.querySelector('.clearance-fleet-verdict') || {}).textContent,"
                  " by: [...r.querySelectorAll('.clearance-verdict-box .trust-line')].map(e => e.textContent),"
                  " lines: [...r.querySelectorAll('.clearance-suggest summary > span')].map(e => e.textContent),"
                  " folded: [...r.querySelectorAll('.clearance-suggest, .clearance-verdict-fold')].filter(e => e.open).length,"
                  " rest: (r.querySelector('.clearance-fleet-rest') || {}).textContent,"
                  " uses: r.querySelectorAll('.clearance-use').length,"
                  " button: r.querySelector('#judge-button').textContent,"
                  " options: [...r.querySelectorAll('#judge-model option')].map(o => [o.value, o.textContent]),"
                  " selected: r.querySelector('#judge-model').value,"
                  " title: r.querySelector('#judge-button').title}; })()")
        est = cdp.evaluate(est_js)
        if est["by"] != ["judged by DeepSeek V4 Pro at 2026-11-23 10:42"] or "fallback only." not in est["verdict"] \
                or "benchmark" in est["verdict"] or est["rest"] != "Add a coding benchmark for the 35B.":
            return fail(f"the verdict is not its first sentence with the rest folded: {est}")
        if est["lines"] != ["suggested: research · keep",
                            "suggested: nothing · could be removed",
                            "suggested: research, reasoning · keep"] or est["folded"] != 0:
            return fail(f"the proposals under the model rows are wrong or open: {est['lines']} {est['folded']}")
        # A fold opens on its line, shows the reason, the research and each source once (a
        # non-web url dropped), and stays open across the re-render the next answer causes.
        lucy_js = ("(() => { const d = document.querySelector('#board-clearance "
                   "[data-model=\"local/Lucy-Q8_0\"] .clearance-suggest');"
                   " return d && {open: d.open, why: (d.querySelector('.clearance-why') || {}).textContent,"
                   " found: (d.querySelector('.clearance-found') || {}).textContent,"
                   " links: [...d.querySelectorAll('.clearance-sources a')].map(a => [a.textContent, a.href])}; })()")
        cdp.evaluate("document.querySelector('#board-clearance [data-model=\"local/Lucy-Q8_0\"] .clearance-suggest summary').click()")
        lucy = until(lambda: cdp.evaluate(lucy_js), lambda v: bool(v and v["open"]), 5)
        if lucy != {"open": True, "why": "small, built for look-ups", "found": "On the web: A 1.7B model tuned for web search.",
                    "links": [["docs.example.test", "https://docs.example.test/lucy"]]}:
            return fail(f"a model's fold does not open on its reason and research: {lucy}")
        if est["uses"] != 1:  # two proposals equal the kinds already set: nothing to apply
            return fail(f"'use this' is not offered exactly where a proposal differs: {est['uses']}")
        if est["options"][0] != ["cheap", "DeepSeek V4.1 Flash (cloud)"] or est["options"][1][0] != "reason" or (
                est["options"][-1] != ["local", "this computer's model"]) or est["selected"] != "cheap":
            return fail(f"the picker beside the button is wrong: {est['options']}")
        # Picking a box model that is not running would load it and evict the one in use.
        if [v for v, _ in est["options"] if v.startswith("box/")] != ["box/tiiny/Qwen/Qwen3.6-35B-A3B"]:
            return fail(f"the picker offers a box model that is not running: {est['options']}")
        if "nothing changes until you apply it" not in est["title"] or est["button"] != "Judge my models":
            return fail(f"the estimator button or its hover is wrong: {est}")
        clearance_frames.clear()
        cdp.evaluate("document.querySelector('.clearance-use').click()")
        until(lambda: clearance_frames, bool, 5)
        if clearance_frames != [{"type": "clearance.set", "model": "box/tiiny/Qwen/Qwen3.8-27B",
                                 "kinds": ["research", "reasoning"]}]:
            return fail(f"'use this' sent {clearance_frames}")
        # The answer re-rendered the panel: Lucy's fold is still open, and the press did not open the 27B's.
        opened = until(lambda: cdp.evaluate("[...document.querySelectorAll('#board-clearance .clearance-suggest')]"
                                            ".filter(d => d.open).map(d => d.closest('[data-model]').dataset.model)"),
                       lambda v: v == ["local/Lucy-Q8_0"], 5)
        if opened != ["local/Lucy-Q8_0"]:
            return fail(f"the open folds did not survive the re-render, or 'use this' opened one: {opened}")
        CLEARANCE_ROWS["box/tiiny/Qwen/Qwen3.8-27B"].update(kinds=list(_ALL), source="size")
        # The Board is not the page on screen and its model panel is two rows tall and scrolls:
        # lift the panel out for the picture, then put it back where it was. The picture is
        # narrow on purpose (the panel is about 3 of 12 grid columns wide).
        lift = ("(() => { const p = document.querySelector('[data-surface=model]');"
                " window.__home = [p.parentNode, p.nextSibling]; document.body.append(p);"
                " p.style.cssText = 'position:fixed;top:20px;left:30px;width:430px;"
                "height:1900px;z-index:99;display:flex;flex-direction:column;background:var(--panel)'; })()")
        cdp.evaluate(lift)
        time.sleep(0.3)
        cdp.call("Emulation.setDeviceMetricsOverride", width=520, height=1960, deviceScaleFactor=1,
                 mobile=False)
        time.sleep(0.3)
        shot.with_name("cockpit-clearance.png").write_bytes(
            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        # Remove: the first press only arms (it says what will go and how big it is), the second
        # press sends; a running model's armed text says it will be refused.
        rm_js = ("(m) => { const b = document.querySelector(`#board-clearance [data-remove=\"${m}\"]`);"
                 " return b && [b.textContent, b.classList.contains('armed')]; }")
        target = "box/tiiny/Qwen/Qwen3.8-27B"
        clearance_frames.clear()
        cdp.evaluate(f"document.querySelector('#board-clearance [data-remove=\"{target}\"]').click()")
        armed = until(lambda: cdp.evaluate(f"({rm_js})({json.dumps(target)})"), lambda v: bool(v and v[1]), 5)
        if clearance_frames or armed != [
                "press again to delete Qwen3.8-27B (17.0 GB) from the tiiny", True]:
            return fail(f"the first press did not only arm: {armed} {clearance_frames}")
        shot.with_name("cockpit-clearance-armed.png").write_bytes(
            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        running = "box/tiiny/Qwen/Qwen3.6-35B-A3B"
        cdp.evaluate(f"document.querySelector('#board-clearance [data-remove=\"{running}\"]').click()")
        said = until(lambda: cdp.evaluate(f"({rm_js})({json.dumps(running)})"), lambda v: bool(v and v[1]), 5)
        if "it is running, so this will be refused" not in said[0] or clearance_frames:
            return fail(f"a running model's armed button does not say it will be refused: {said}")
        # A refused remove says why on the model's own row, where the owner pressed, not only atop the panel.
        cdp.evaluate(f"document.querySelector('#board-clearance [data-remove=\"{running}\"]').click()")
        refused_js = (f"document.querySelector('#board-clearance [data-model=\"{running}\"] "
                      ".clearance-refused')?.textContent")
        refused = until(lambda: cdp.evaluate(refused_js), bool, 5)
        if refused != f"tiiny did not remove {running}: it is running":
            return fail(f"a refused remove does not say why on its row: {refused!r}")
        clearance_frames.clear()
        cdp.evaluate(f"document.querySelector('#board-clearance [data-remove=\"{target}\"]').click()")
        until(lambda: cdp.evaluate(f"({rm_js})({json.dumps(target)})"), lambda v: bool(v and v[1]), 5)
        cdp.evaluate(f"document.querySelector('#board-clearance [data-remove=\"{target}\"]').click()")
        until(lambda: clearance_frames, bool, 5)
        if clearance_frames != [{"type": "clearance.remove", "model": target}]:
            return fail(f"the second press did not send exactly one remove: {clearance_frames}")
        gone = until_none(lambda: cdp.evaluate(f"({rm_js})({json.dumps(target)})"), 5)
        if gone is not None:
            return fail("the removed model's row is still drawn")
        # The arm falls back by itself after a few seconds.
        survivor = "box/tiiny/ornith-ai/Ornith-1.5-35B-A3B-Turbo"
        cdp.evaluate(f"document.querySelector('#board-clearance [data-remove=\"{survivor}\"]').click()")
        until(lambda: cdp.evaluate(f"({rm_js})({json.dumps(survivor)})"), lambda v: bool(v and v[1]), 5)
        back = until(lambda: cdp.evaluate(f"({rm_js})({json.dumps(survivor)})"),
                     lambda v: bool(v and not v[1]), 8)
        if back != ["remove", False]:
            return fail(f"an armed remove did not fall back to 'remove': {back}")
        # Judge my models: the first press asks the cost and arms, the second starts.
        clearance_frames.clear()
        cdp.evaluate("document.querySelector('#judge-button').click()")
        armed_text = until(lambda: cdp.evaluate("document.querySelector('#judge-button').textContent"),
                           lambda v: v.startswith("press again"), 5)
        if armed_text != "press again: 7 calls, up to $0.42 (cloud), about 9 min" or clearance_frames != [
                {"type": "clearance.estimate.cost", "model": "cheap"}]:
            return fail(f"the first press did not ask the cost and arm: {armed_text} {clearance_frames}")
        CLEARANCE_ESTIMATE.update(state="running", step="researching Qwen3.8-27B (2 of 5)")
        cdp.evaluate("document.querySelector('#judge-button').click()")
        until(lambda: len(clearance_frames) == 2, bool, 5)
        if clearance_frames[1] != {"type": "clearance.estimate.start", "model": "cheap"}:
            return fail(f"the second press did not start the judgement: {clearance_frames}")
        running_text = until(lambda: cdp.evaluate("document.querySelector('#judge-button').textContent"),
                             lambda v: v.startswith("judging"), 5)
        if running_text != "judging: researching Qwen3.8-27B (2 of 5)":
            return fail(f"the running button does not say the step: {running_text}")
        CLEARANCE_ESTIMATE.update(state="done")
        cdp.call("Emulation.clearDeviceMetricsOverride")
        cdp.evaluate("(() => { const p = document.querySelector('[data-surface=model]');"
                     " p.style.cssText = ''; window.__home[0].insertBefore(p, window.__home[1]); })()")
        # The setup card again, set aside since the Activity legs (above).
        cdp.evaluate("document.getElementById('notify-stack').style.display = ''")
        key_field = until(lambda: cdp.evaluate(
            "(() => { const f = document.querySelector("
            "'#setup [data-box=tiiny] input[type=password]');"
            " return !!f && f.checkVisibility(); })()"), bool, 5)
        if not key_field:
            return fail("a keyless box found on menu open put no key field on the setup card")
        # The header clips an open list, so the picture is of a copy shown whole on the page.
        grab = cdp.evaluate(
            "(() => { const c = document.querySelector('#model-select').cloneNode(true);"
            " c.id = 'shot-copy'; c.size = 10; Object.assign(c.style, {position: 'fixed',"
            " left: '24px', top: '70px', width: '340px', zIndex: 99999});"
            " document.body.appendChild(c); const r = c.getBoundingClientRect();"
            " return {x: r.x, y: r.y, width: r.width, height: r.height}; })()")
        shot.with_name("cockpit-model-shared.png").write_bytes(base64.b64decode(
            cdp.call("Page.captureScreenshot", format="png",
                     clip={**grab, "scale": 1})["data"]))
        cdp.evaluate("document.getElementById('shot-copy').remove()")
        cdp.evaluate("document.querySelector('#model-select').size = 0")
        model_frames.clear()
        pick_in("#model-select", "shared/ada-box/Tiny-Model-1B")
        until(lambda: model_frames, bool, 5)
        picked_shared = until(lambda: cdp.evaluate(
            "document.querySelector('#model-select').value"),
            lambda v: v == "shared/ada-box/Tiny-Model-1B", 5)
        if model_frames != [{"type": "model.select", "model": "shared/ada-box/Tiny-Model-1B"}] \
                or picked_shared != "shared/ada-box/Tiny-Model-1B":
            return fail(f"picking a friend's model sent {model_frames}, shows {picked_shared}")
        model_frames.clear()
        pick_in("#model-select", "sharing")
        until(lambda: model_frames, bool, 5)
        kept = until(lambda: cdp.evaluate("document.querySelector('#model-select').value"),
                     lambda v: v == "shared/ada-box/Tiny-Model-1B", 5)
        if model_frames != [{"type": "model.select", "model": "sharing"}] \
                or kept != "shared/ada-box/Tiny-Model-1B":
            return fail(f"the sharing switch sent {model_frames} and left the pick at {kept}")
        # The transcription switch, the row beside the other two: listed (group-less, like them),
        # one press sends voice.stt on, the tick follows the answer and the pick stays.
        stt_js = ("(() => { const o = [...document.querySelector('#model-select').options]"
                  ".find(o => o.value === 'stt'); return o ? [o.textContent, o.parentElement.tagName]"
                  " : null; })()")
        if cdp.evaluate(stt_js) != ["transcribe on tiiny", "SELECT"]:
            return fail(f"the menu did not list the transcription row: {cdp.evaluate(stt_js)}")
        model_frames.clear()
        pick_in("#model-select", "stt")
        until(lambda: model_frames, bool, 5)
        on_js = ("document.querySelector('#model-select option[value=stt]').dataset.on")
        ticked = until(lambda: cdp.evaluate(on_js), lambda v: v == "true", 5)
        kept = cdp.evaluate("document.querySelector('#model-select').value")
        if model_frames != [{"type": "voice.stt", "on": True}] \
                or ticked != "true" \
                or kept != "shared/ada-box/Tiny-Model-1B":
            return fail(f"the transcription row sent {model_frames}, shows {ticked}, pick {kept}")
        pick_in("#model-select", "local:/m/Nemotron-4B.gguf")
        until(lambda: cdp.evaluate("document.querySelector('#model-select').value"),
              lambda v: v == "local:/m/Nemotron-4B.gguf", 5)
        # The Sharing panel sits at the bottom of Setup, a long page you scroll down: the panel
        # reads what the gateway sent, each control leaves as the message that owns it, and the
        # Trust panel says who the model is lent to.
        cdp.evaluate("document.querySelector('#modes button[data-mode=setup]').click()")
        cdp.evaluate("document.querySelector('[data-surface=sharing]').scrollIntoView()")
        scrolled = until(lambda: cdp.evaluate("document.querySelector('main').scrollTop"),
                         lambda v: v > 0, 5)
        if not scrolled:
            return fail("Setup did not scroll down to the Sharing panel")
        guests_js = ("[...document.querySelectorAll('#sharing-guests .sharing-guest')].map(r =>"
                     " [r.dataset.login, r.textContent, r.querySelector('.sharing-cap input').value])")
        rows = until(lambda: cdp.evaluate(guests_js), bool, 5)
        if [r[0] for r in rows] != ["ada@example.test", "bo@example.test"] \
                or "today 1,000 tokens, 4 requests, 3 searches" not in rows[0][1] \
                or "30 days 1,000 tokens, 40 requests" not in rows[0][1] \
                or rows[1][2] != "800" or "tokens a day" not in rows[1][1] \
                or "tailnet: admitted on 18710" not in rows[0][1] \
                or "tailnet: not admitted on 18710 — add a grant in the Tailscale admin console" \
                not in rows[1][1]:
            return fail(f"the Sharing panel did not list each guest with their use: {rows}")
        trust_line = cdp.evaluate("document.getElementById('trust-sharing').textContent")
        if trust_line != "Sharing with 2 people; finish policy; Tiny-Model-1B":
            return fail(f"the Trust panel's sharing line reads {trust_line!r}")
        if "egress record" not in cdp.evaluate(
                "document.getElementById('trust-sharing').title"):
            return fail("the Trust panel does not say friends' boxes are in the egress record")
        # A listed guest's cap is edited in place, and "no cap" sends null: no remove and re-add.
        sharing_frames.clear()
        cdp.evaluate("""(() => { const box = document.querySelector(
            '#sharing-guests [data-login="bo@example.test"] .sharing-cap input[type=number]');
          box.value = '1200'; box.dispatchEvent(new Event('change')); })()""")
        until(lambda: sharing_frames, bool, 5)
        if sharing_frames != [{"type": "sharing.set", "add_guest": "bo@example.test",
                               "daily_tokens": 1200}]:
            return fail(f"editing a guest's cap sent {sharing_frames}")
        sharing_frames.clear()
        cdp.evaluate("document.querySelector('#sharing-guests [data-login=\"bo@example.test\"]"
                     " .sharing-cap input[type=checkbox]').click()")
        until(lambda: sharing_frames, bool, 5)
        unlimited = until(lambda: cdp.evaluate(
            "(() => { const i = document.querySelector('#sharing-guests [data-login=\"bo@example.test\"]"
            " .sharing-cap input[type=number]'); return [i.disabled, i.value]; })()"),
            lambda v: v == [True, ""], 5)
        if sharing_frames != [{"type": "sharing.set", "add_guest": "bo@example.test",
                               "daily_tokens": None}] or unlimited != [True, ""]:
            return fail(f"no cap sent {sharing_frames}; the cap box reads {unlimited}")
        sharing_frames.clear()
        cdp.evaluate("document.querySelector('#sharing-policy [data-policy=stop]').click()")
        until(lambda: sharing_frames, bool, 5)
        lit = until(lambda: cdp.evaluate(
            "document.querySelector('#sharing-policy .lit')?.dataset.policy"),
            lambda v: v == "stop", 5)
        if sharing_frames != [{"type": "sharing.set", "policy": "stop"}] or lit != "stop":
            return fail(f"choosing the stop policy sent {sharing_frames} and lit {lit}")
        sharing_frames.clear()
        cdp.evaluate("""(() => { document.getElementById('sharing-login').value = 'cy@example.test';
          document.getElementById('sharing-cap').value = '250';
          document.getElementById('sharing-form').requestSubmit(); })()""")
        until(lambda: sharing_frames, bool, 5)
        if sharing_frames != [{"type": "sharing.set", "add_guest": "cy@example.test",
                               "daily_tokens": 250}]:
            return fail(f"adding a guest sent {sharing_frames}")
        added = until(lambda: cdp.evaluate(guests_js), lambda r: len(r) == 3, 5)
        sharing_frames.clear()
        cdp.evaluate("document.querySelector('#sharing-guests [data-login=\"cy@example.test\"]"
                     " .gate-remove').click()")
        until(lambda: sharing_frames, bool, 5)
        if sharing_frames != [{"type": "sharing.set", "remove_guest": "cy@example.test"}] \
                or not until(lambda: cdp.evaluate(guests_js), lambda r: len(r) == 2, 5):
            return fail(f"removing a guest sent {sharing_frames}; panel had {added}")
        # The door's limits: shown as the file holds them (the body cap in MB), and only the
        # ones the owner changed leave, so a hand-edited byte count the MB box rounds is kept.
        limits_js = ("['sharing-max-tokens', 'sharing-max-mb', 'sharing-at-once']"
                     ".map(id => document.getElementById(id).value)")
        shown = until(lambda: cdp.evaluate(limits_js), lambda v: v == ["4096", "4", "1"], 5)
        if shown != ["4096", "4", "1"]:
            return fail(f"the Sharing panel's limits read {shown}, not the file's defaults")
        sharing_frames.clear()
        cdp.evaluate("""(() => { document.getElementById('sharing-max-tokens').value = '2048';
          document.getElementById('sharing-at-once').value = '2';
          document.getElementById('sharing-limits').requestSubmit(); })()""")
        until(lambda: sharing_frames, bool, 5)
        if sharing_frames != [{"type": "sharing.set", "max_tokens": 2048,
                               "requests_per_login": 2}] \
                or until(lambda: cdp.evaluate(limits_js), lambda v: v == ["2048", "4", "2"],
                         5) != ["2048", "4", "2"]:
            return fail(f"saving the limits sent {sharing_frames}")
        # The queue: one line per model, logins only, and the owner's priority switch: the turn
        # count is open only for turns, and each control leaves as the message that owns it.
        queue_js = ("[...document.querySelectorAll('#sharing-queue .sharing-queue-line')]"
                    ".map(l => l.textContent)")
        queue = until(lambda: cdp.evaluate(queue_js), bool, 5)
        if queue != ["This computer: you (1 request); ada@example.test answering; waiting: "
                     "bo@example.test", "tiiny: idle"]:
            return fail(f"the Sharing panel's queue reads {queue}")
        turn_js = "document.getElementById('sharing-turn-after').disabled"
        if cdp.evaluate(turn_js) is not True:
            return fail("the turn count is open under the strict priority")
        sharing_frames.clear()
        cdp.evaluate("document.querySelector('#sharing-priority [data-priority=turns]').click()")
        until(lambda: sharing_frames, bool, 5)
        note = until(lambda: cdp.evaluate(
            "document.getElementById('sharing-priority-note').textContent"),
            lambda v: v.startswith("Turns"), 5)
        if sharing_frames != [{"type": "sharing.set", "priority": "turns"}] \
                or note != "Turns: a friend goes after 3 of your requests." \
                or cdp.evaluate(turn_js) is not False:
            return fail(f"choosing turns sent {sharing_frames}, note {note!r}")
        # Background jobs' setting: three choices, the file's lit, each leaving as its own key.
        yield_js = ("[...document.querySelectorAll('#sharing-yield span')].map(s =>"
                    " [s.textContent, s.classList.contains('lit')])")
        if cdp.evaluate(yield_js) != [["everyone", True], ["only you", False], ["nobody", False]]:
            return fail(f"the background setting reads {cdp.evaluate(yield_js)}")
        sharing_frames.clear()
        cdp.evaluate("document.querySelector('#sharing-yield [data-yield=owner]').click()")
        until(lambda: sharing_frames, bool, 5)
        yield_lit = until(lambda: cdp.evaluate(yield_js), lambda v: v[1][1], 5)
        if sharing_frames != [{"type": "sharing.set", "background_yield": "owner"}] \
                or yield_lit != [["everyone", False], ["only you", True], ["nobody", False]]:
            return fail(f"choosing only you sent {sharing_frames}, panel {yield_lit}")
        # The owner-first switch: off as the file says, one press sends the bool, the note follows.
        of_js = ("[document.getElementById('sharing-owner-first').checked,"
                 " document.getElementById('sharing-owner-first-note').textContent]")
        if cdp.evaluate(of_js)[0] is not False or not cdp.evaluate(of_js)[1].startswith("Off"):
            return fail(f"the owner-first switch reads {cdp.evaluate(of_js)} for a file without it")
        sharing_frames.clear()
        cdp.evaluate("document.getElementById('sharing-owner-first').click()")
        until(lambda: sharing_frames, bool, 5)
        of_now = until(lambda: cdp.evaluate(of_js), lambda v: v[0] is True and v[1].startswith("On"), 5)
        if sharing_frames != [{"type": "sharing.set", "owner_first": True}] or not of_now:
            return fail(f"pressing the owner-first switch sent {sharing_frames}, panel {of_now}")
        sharing_frames.clear()
        cdp.evaluate("document.getElementById('sharing-owner-first').click()")
        until(lambda: sharing_frames, bool, 5)
        if sharing_frames != [{"type": "sharing.set", "owner_first": False}]:
            return fail(f"pressing the owner-first switch again sent {sharing_frames}")
        # The owner-swap switch, the same way: off by default, one press sends the bool.
        os_js = ("[document.getElementById('sharing-owner-swap').checked,"
                 " document.getElementById('sharing-owner-swap-note').textContent]")
        if cdp.evaluate(os_js)[0] is not False or not cdp.evaluate(os_js)[1].startswith("Off"):
            return fail(f"the owner-swap switch reads {cdp.evaluate(os_js)} for a file without it")
        sharing_frames.clear()
        cdp.evaluate("document.getElementById('sharing-owner-swap').click()")
        until(lambda: sharing_frames, bool, 5)
        os_now = until(lambda: cdp.evaluate(os_js), lambda v: v[0] is True and v[1].startswith("On"), 5)
        if sharing_frames != [{"type": "sharing.set", "owner_swap": True}] or not os_now:
            return fail(f"pressing the owner-swap switch sent {sharing_frames}, panel {os_now}")
        sharing_frames.clear()
        cdp.evaluate("document.getElementById('sharing-owner-swap').click()")
        until(lambda: sharing_frames, bool, 5)
        wait = cdp.evaluate("document.getElementById('sharing-queue-min').value")
        if wait != "10":
            return fail(f"the longest wait reads {wait!r} minutes, not 10")
        sharing_frames.clear()
        cdp.evaluate("""(() => { document.getElementById('sharing-turn-after').value = '5';
          document.getElementById('sharing-queue-min').value = '2.5';
          document.getElementById('sharing-limits').requestSubmit(); })()""")
        until(lambda: sharing_frames, bool, 5)
        if sharing_frames != [{"type": "sharing.set", "guest_turn_after": 5,
                               "queue_wait_s": 150}]:
            return fail(f"saving the turn count and the wait sent {sharing_frames}")
        # The friends' boxes used: each with the state the menu's last ask saw, added and
        # removed as the message that owns the file, and "check" asking as the menu does.
        remotes_js = ("[...document.querySelectorAll('#sharing-remotes .sharing-guest')].map(r =>"
                      " [r.dataset.remote, r.querySelector('.sharing-used').textContent])")
        boxes = until(lambda: cdp.evaluate(remotes_js), bool, 5)
        if boxes != [["ada-box", "lending a model"], ["bo-box", "unavailable: offline"]]:
            return fail(f"the Sharing panel's friends' boxes read {boxes}")
        # What a friend's box says it is doing: the loaded model in words, the count waiting and
        # a declared busy-until in the owner's local time. A door with no `hai_load`, or one
        # declaring nothing, shows nothing extra and never "free".
        load_js = ("[...document.querySelectorAll('#sharing-remotes .sharing-guest')].map(r =>"
                   " [r.dataset.remote, (r.querySelector('.sharing-load') || {}).textContent])")
        want = ("Tiny-Model-1B (loaded now), Small-Model-2B · 2 waiting · busy until "
                f"{SHARED_BUSY_UNTIL.astimezone().strftime('%H:%M')} (about 3 h)")
        seen = until(lambda: cdp.evaluate(load_js), bool, 5)
        if seen != [["ada-box", want], ["bo-box", None]]:
            return fail(f"the friends' boxes' load reads {seen}, not {want!r} then nothing")
        keep = SHARED_VIEW["load"]
        for hai_load, shown in (
                ({}, None),
                ({"ada-box": {"models": [{"id": "Tiny-Model-1B", "loaded": False}], "waiting": 0}},
                 "Tiny-Model-1B · nobody waiting")):
            SHARED_VIEW["load"] = hai_load
            cdp.evaluate("document.getElementById('sharing-remote-check').click()")
            seen = until(lambda: cdp.evaluate(load_js)[0][1], lambda v, shown=shown: v == shown, 5)
            if seen != shown or any(w in (seen or "") for w in ("free", "busy")):
                return fail(f"a friend's box with load {hai_load} reads {seen!r}, not {shown!r}")
        SHARED_VIEW["load"] = keep
        cdp.evaluate("document.getElementById('sharing-remote-check').click()")
        until(lambda: cdp.evaluate(load_js)[0][1], lambda v: v == want, 5)
        # Layout is graded by eye: the friends' rows on their own, the loaded line under the name.
        cdp.evaluate("document.querySelector('#modes button[data-mode=setup]').click();"
                     "document.getElementById('sharing-remotes').scrollIntoView()")
        region = cdp.evaluate("(() => { const r = document.getElementById('sharing-remotes')"
                              ".getBoundingClientRect(); return {x: r.x, y: r.y,"
                              " width: r.width, height: r.height}; })()")
        shot.with_name("cockpit-sharing-remotes.png").write_bytes(base64.b64decode(
            cdp.call("Page.captureScreenshot", format="png", clip={**region, "scale": 1})["data"]))
        # The owner's own box is lent as one more local model, its tick leaving as `boxes`.
        own_js = ("[...document.querySelectorAll('#sharing-boxes label')].map(l =>"
                  " [l.textContent, l.querySelector('input').checked])")
        own = until(lambda: cdp.evaluate(own_js), bool, 5)
        if own != [[" share the model running on your tiiny", True]]:
            return fail(f"the Sharing panel's own box reads {own}")
        sharing_frames.clear()
        cdp.evaluate("document.querySelector('#sharing-boxes input').click()")
        until(lambda: sharing_frames, bool, 5)
        unticked = until(lambda: cdp.evaluate(own_js), lambda v: v and not v[0][1], 5)
        if sharing_frames != [{"type": "sharing.set", "boxes": []}] or unticked[0][1]:
            return fail(f"unticking the Tiiny sent {sharing_frames}, panel reads {unticked}")
        sharing_frames.clear()
        cdp.evaluate("""(() => { document.getElementById('sharing-remote-name').value = 'cy-box';
          document.getElementById('sharing-remote-url').value = 'cy-box.tail0.ts.net';
          document.getElementById('sharing-remote-form').requestSubmit(); })()""")
        until(lambda: sharing_frames, bool, 5)
        if sharing_frames != [{"type": "sharing.set", "add_remote": "cy-box",
                               "url": "cy-box.tail0.ts.net"}] \
                or not until(lambda: cdp.evaluate(remotes_js), lambda r: len(r) == 3, 5):
            return fail(f"adding a friend's box sent {sharing_frames}")
        sharing_frames.clear()
        cdp.evaluate("document.querySelector('#sharing-remotes [data-remote=\"cy-box\"]"
                     " button').click()")
        until(lambda: sharing_frames, bool, 5)
        if sharing_frames != [{"type": "sharing.set", "remove_remote": "cy-box"}] \
                or not until(lambda: cdp.evaluate(remotes_js), lambda r: len(r) == 2, 5):
            return fail(f"removing a friend's box sent {sharing_frames}")
        sharing_frames.clear()
        cdp.evaluate("document.getElementById('sharing-remote-check').click()")
        until(lambda: sharing_frames, bool, 5)
        if sharing_frames != [{"type": "models.shared"}]:
            return fail(f"the check button sent {sharing_frames}")
        sharing_frames.clear()
        cdp.evaluate("document.getElementById('sharing-on').click()")
        until(lambda: sharing_frames, bool, 5)
        off_line = until(lambda: cdp.evaluate(
                             "document.getElementById('trust-sharing').textContent"),
                         lambda v: v == "Not sharing", 5)
        if sharing_frames != [{"type": "sharing.set", "on": False}] or off_line != "Not sharing":
            return fail(f"switching sharing off sent {sharing_frames}, Trust reads {off_line!r}")
        cdp.evaluate("document.getElementById('sharing-on').click()")
        until(lambda: cdp.evaluate("document.getElementById('trust-sharing').textContent"),
              lambda v: v.startswith("Sharing"), 5)
        # Cards and the setup popup float over the page; the pictures are of the panels.
        cdp.evaluate("document.querySelectorAll('#setup, .approval').forEach("
                     "e => e.style.visibility = 'hidden')")
        # Trust lives on Coding, the Sharing panel on Setup; the panel goes last, so the overlap
        # check below still reads it on screen.
        for name, query, mode in (("trust", "[data-surface=trust]", "coding"),
                                  ("panel", "[data-surface=sharing]", "setup")):
            cdp.evaluate(f"document.querySelector('#modes button[data-mode={mode}]').click()")
            cdp.evaluate(f"document.querySelector('{query}').scrollIntoView()")
            region = cdp.evaluate(
                "(() => { const r = document.querySelector('" + query
                + "').getBoundingClientRect();"
                " return {x: r.x, y: r.y, width: r.width, height: r.height}; })()")
            shot.with_name(f"cockpit-sharing-{name}.png").write_bytes(base64.b64decode(
                cdp.call("Page.captureScreenshot", format="png",
                         clip={**region, "scale": 1})["data"]))
        cdp.evaluate("document.querySelectorAll('#setup, .approval').forEach("
                     "e => e.style.visibility = '')")
        overlapped = cdp.evaluate(OVERLAPPING % json.dumps(
            "#sharing-form input, #sharing-form button"))
        if not overlapped or overlapped["seen"] != 3 or overlapped["out"]:
            return fail(f"the Sharing form's controls overlap: {overlapped}")
        overlapped = cdp.evaluate(OVERLAPPING % json.dumps(
            "#sharing-limits input, #sharing-limits button"))
        if not overlapped or overlapped["seen"] != 6 or overlapped["out"]:
            return fail(f"the Sharing limits' controls overlap: {overlapped}")
        cdp.evaluate("document.querySelector('#modes button[data-mode=board]').click()")
        # Placement is graded by eye: a picker beside its neighbour is not a text assertion.
        def grab(name, query):
            region = cdp.evaluate(
                "(() => { const r = document.querySelector('" + query + "')"
                ".getBoundingClientRect();"
                " return {x: r.x, y: r.y, width: r.width, height: r.height}; })()")
            shot.with_name(f"cockpit-model-{name}.png").write_bytes(base64.b64decode(
                cdp.call("Page.captureScreenshot", format="png",
                         clip={**region, "scale": 1})["data"]))
        grab("header", "header")
        cdp.evaluate("""(() => { const f = document.querySelector('#compose-form');
          for (const b of document.querySelectorAll('#modes button[data-mode]')) {
            if (f.getClientRects().length) break;
            b.click();
          }
          f.scrollIntoView({block: 'center'}); })()""")
        grab("compose", ".panel.chat")
        cdp.key("1", "Digit1", text="1")
        until(lambda: cdp.evaluate(MODE_STATE), lambda st: st.get("mode") == "morning", 5)
        grab("morning", "#direction")
        cdp.key("2", "Digit2", text="2")
        until(lambda: cdp.evaluate(MODE_STATE), lambda st: st.get("mode") == "board", 5)
        model_frames.clear()
        # The Coder's menus live in the form the launcher row's "coder" button opens.
        opened = cdp.evaluate("(() => { document.getElementById('terminal-coder').click();"
                              " return !document.getElementById('coder-form').hidden; })()")
        if not opened:
            return fail("the launcher row's coder button did not open the coder form")
        # Graded by eye like the pickers above: the form on its line under the launcher row.
        cdp.evaluate("document.dispatchEvent(new CustomEvent('pronis:jump', {detail: {surface: 'terminal'}}))")
        until(lambda: cdp.evaluate("document.getElementById('coder-form').getClientRects().length"), bool, 5)
        grab("coder", ".terminal-panel")
        pick_in("#coder-planner", "tier:opus")
        pick_in("#coder-coder", "tier:sonnet")
        cdp.evaluate("(() => { document.getElementById('coder-goal').value = 'g';"
                     " document.getElementById('coder-repo').value = '/r';"
                     " document.getElementById('coder-form').requestSubmit(); })()")
        until(lambda: model_frames, bool, 5)
        if [(f.get("planner"), f.get("coder"), f.get("web")) for f in model_frames] != [("opus", "sonnet", False)]:
            return fail(f"the Coder's picks did not leave as bare tier names: {model_frames}")
        model_frames.clear()
        cdp.evaluate("(() => { const i = document.getElementById('trust-sub-limit');"
                     " i.value = '60'; i.dispatchEvent(new Event('change')); })()")
        until(lambda: model_frames, bool, 5)
        if model_frames != [{"type": "subscription.limit", "percent": 60}]:
            return fail(f"typing a subscription limit sent the wrong message: {model_frames}")
        if ranked != ["observe", "dream-tick", "prospect-event"]:
            return fail(f"the saved answer did not reorder the jobs panel: {ranked}")
        # What a job does is the hover help on its name, and only on a job that says.
        descs = cdp.evaluate("[...document.querySelectorAll('#jobs-list .job-switch')]"
                             ".filter(l => l.title || l.dataset.tip)"
                             ".map(l => [l.querySelector('b').textContent,"
                             " l.title || l.dataset.tip])")
        if descs != [["prospect-event", "Weekly, finds events worth your time."]]:
            return fail(f"the jobs panel's names did not carry what prospect-event does: {descs}")
        if cdp.evaluate("document.querySelector('#jobs-list .job-desc')") is not None:
            return fail("the jobs panel still prints a description line under the job")
        # Pointing at the name draws it in #tip.
        back = cdp.evaluate("document.body.dataset.mode")
        cdp.evaluate("document.querySelector('#modes button[data-mode=setup]').click()")
        name_js = ("(() => { const b = [...document.querySelectorAll('#jobs-list .job-switch b')]"
                   ".find(b => b.textContent === 'prospect-event');"
                   " if (!b.checkVisibility()) return null;"
                   " b.scrollIntoView({block: 'center'});"
                   " const r = b.getBoundingClientRect();"
                   " return {x: r.left + r.width / 2, y: r.top + r.height / 2}; })()")
        name_at = until(lambda: cdp.evaluate(name_js), bool, 5)
        if not name_at:
            return fail("the jobs panel's prospect-event is not on the Setup page")
        # The page switch can still move the name after the first read: aim again on every poll.
        def hover_tip():
            at = cdp.evaluate(name_js) or name_at
            cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=at["x"], y=at["y"])
            return cdp.evaluate("(() => { const t = document.getElementById('tip');"
                                " return t?.classList.contains('on') ? t.textContent : null; })()")
        # 15s, not 5: under the gate's parallel legs the tip's 450ms timer has missed 5s twice.
        shown = until(hover_tip, lambda t: t == "Weekly, finds events worth your time.", 15)
        at = cdp.evaluate(name_js) or name_at
        under = cdp.evaluate(f"(() => {{ const e = document.elementFromPoint({at['x']}, {at['y']});"
                             " return e ? `${e.tagName}.${e.className}` : null; })()")
        cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=0, y=0)
        cdp.evaluate(f"document.querySelector('#modes button[data-mode={back}]').click()")
        if shown != "Weekly, finds events worth your time.":
            return fail(f"hovering a job's name did not show what it does: {shown} "
                        f"(under the pointer: {under})")
        # A running job says since when and stops in two clicks: the first only
        # arms the button, nothing leaves the page until the second.
        running_rows = cdp.evaluate(
            "[...document.querySelectorAll('#jobs-list .job-running')]"
            ".map(n => [n.closest('.job').querySelector('b').textContent,"
            " /^running since \\d\\d:\\d\\d/.test(n.textContent),"
            " n.querySelector('button').textContent])")
        if running_rows != [["observe", True, "Stop"]]:
            return fail(f"the jobs panel did not show observe running with a Stop: {running_rows}")
        # Run now: on every job that is not running, one click, and it leaves
        # as jobs.start naming that job; the running job's button is off.
        run_now = cdp.evaluate(
            "[...document.querySelectorAll('#jobs-list .job')].map(r =>"
            " [r.querySelector('b').textContent,"
            " [...r.querySelectorAll('.job-actions button')]"
            ".find(b => b.textContent === 'Run now').disabled])")
        if sorted(run_now) != [["dream-tick", False], ["observe", True], ["prospect-event", False]]:
            return fail(f"Run now is not on every job and off on the running one: {run_now}")
        cdp.evaluate("""[...document.querySelectorAll('#jobs-list .job')]
          .find(r => r.querySelector('b').textContent === 'prospect-event')
          .querySelector('.job-actions button').click()""")
        started = until(lambda: jobs_frames[-1], lambda f: f.get("type") == "jobs.start", 5)
        if started != {"type": "jobs.start", "job": "prospect-event"}:
            return fail(f"Run now did not send jobs.start for its job: {started}")
        # Not `before`: the strip leg's result goes by that name until the closing lines.
        jobs_sent = len(jobs_frames)
        click_stop = ("document.querySelector('#jobs-list .job-running button').click();"
                      " document.querySelector('#jobs-list .job-running button').textContent")
        armed_text = cdp.evaluate(click_stop)
        if armed_text != "Click again to stop" or len(jobs_frames) != jobs_sent:
            return fail(f"the first Stop click did not only arm: {armed_text!r}")
        cdp.evaluate("document.querySelector('#jobs-list .job-running button').click()")
        stopped = until(lambda: jobs_frames[-1], lambda f: f.get("type") == "jobs.stop", 5)
        if stopped != {"type": "jobs.stop", "job": "observe"}:
            return fail(f"the second Stop click did not send jobs.stop: {stopped}")
        # Timers systemd runs (git sync) are listed under the runner's jobs, with their last
        # result and Run now; an installed timer no job shows is offered with Add (2026-11-15).
        timer_rows = cdp.evaluate(
            "[...document.querySelectorAll('#jobs-timers .job-timer')].map(r =>"
            " [r.querySelector('b').textContent, r.querySelector('.job-status').textContent,"
            " r.querySelector('.job-status').classList.contains('bad')])")
        if not timer_rows or timer_rows[0][0] != "git-sync" or "last run failed (exit-code)" not in timer_rows[0][1] \
                or "next in" not in timer_rows[0][1] or not timer_rows[0][2]:
            return fail(f"the timer section did not show git-sync's failed run: {timer_rows}")
        cdp.evaluate("[...document.querySelectorAll('#jobs-timers .job-timer button')]"
                     ".find(b => b.textContent === 'Run now').click()")
        sent = until(lambda: jobs_frames[-1], lambda f: f.get("job") == "git-sync", 5)
        if sent != {"type": "jobs.start", "job": "git-sync"}:
            return fail(f"Run now on a timer job did not send jobs.start: {sent}")
        # git sync's own switch and period (2026-11-15): each leaves as one jobs.save, and the
        # answer redraws the row from what the gateway read back.
        cdp.evaluate("(() => { const s = document.querySelector('#jobs-timers .job-timer select');"
                     " s.value = '30m'; s.dispatchEvent(new Event('change')); })()")
        sent = until(lambda: jobs_frames[-1], lambda f: f.get("type") == "jobs.save", 5)
        if sent != {"type": "jobs.save", "change": {"job": "git-sync", "every": "30m"}}:
            return fail(f"git sync's period did not leave as jobs.save: {sent}")
        cdp.evaluate("document.querySelector('#jobs-timers .job-timer input[type=checkbox]').click()")
        sent = until(lambda: jobs_frames[-1], lambda f: f.get("change", {}).get("enabled") is False, 5)
        if sent != {"type": "jobs.save", "change": {"job": "git-sync", "enabled": False}}:
            return fail(f"git sync's switch did not leave as jobs.save: {sent}")
        off = until(lambda: cdp.evaluate(
            "(() => { const r = document.querySelector('#jobs-timers .job-timer');"
            " return [r.classList.contains('off'), r.querySelector('.job-status').textContent]; })()"),
            lambda v: v and v[0], 5)
        if not off or not off[0] or not off[1].startswith("off"):
            return fail(f"git sync switched off did not draw as off: {off}")
        cdp.evaluate("document.querySelector('#jobs-timers .job-unlisted button').click()")
        sent = until(lambda: jobs_frames[-1], lambda f: f.get("type") == "jobs.add", 5)
        if sent != {"type": "jobs.add", "job": {"id": "site", "timer": "site.timer"}}:
            return fail(f"Add on an unlisted timer did not send jobs.add: {sent}")
        # A crontab line is listed with its schedule; its Add opens the form holding its command.
        cdp.evaluate("document.querySelector('#jobs-timers .job-cron button').click()")
        prefilled = until(lambda: cdp.evaluate(
            "document.querySelector('#jobs-add textarea')?.value"), lambda v: v, 5)
        if prefilled != "~/bin/backup.sh --quiet":
            return fail(f"Add on a crontab line did not open the form with its command: {prefilled!r}")
        cdp.evaluate("[...document.querySelectorAll('#jobs-add button')]"
                     ".find(b => /cancel/i.test(b.textContent))?.click()")
        line = cdp.evaluate("document.querySelector('#jobs-head .job-scheduler').textContent")
        if "runner passes every 5 minutes" not in (line or ""):
            return fail(f"the runner's line is missing: {line!r}")
        # Add a job: the form sends one jobs.add with what was typed and closes on the answer;
        # the new row says what it runs, and its Remove takes two clicks.
        cdp.evaluate("[...document.querySelectorAll('#jobs-head button')]"
                     ".find(b => b.textContent === 'Add a job').click()")
        cdp.evaluate("""(() => {
          const f = document.querySelector('#jobs-add form');
          const set = (el, v) => { el.value = v; el.dispatchEvent(new Event('input')); };
          set(f.querySelector('#job-form-id'), 'deploy-site');
          set(f.querySelector('textarea'), './deploy.sh');
          set(f.querySelector('input[placeholder="every pass"]'), '1d');
          [...f.querySelectorAll('.job-gates button')].find(b => b.textContent === 'afk').click();
          f.requestSubmit();
        })()""")
        sent = until(lambda: jobs_frames[-1], lambda f: f.get("type") == "jobs.add"
                     and f["job"].get("id") == "deploy-site", 5)
        want_job = {"id": "deploy-site", "description": "", "workdir": "", "start": "",
                    "min_interval": "1d", "gates": ["afk"], "command": "./deploy.sh"}
        if sent != {"type": "jobs.add", "job": want_job}:
            return fail(f"the Add form did not send the typed job: {sent}")
        own = until(lambda: cdp.evaluate(
            "(() => { const r = [...document.querySelectorAll('#jobs-list .job')]"
            ".find(r => r.querySelector('b').textContent === 'deploy-site');"
            " return r && !document.querySelector('#jobs-add form')"
            " ? r.querySelector('.job-own').textContent : null; })()"), lambda t: t is not None, 5)
        if own != "runs./deploy.shin ~EditRemove":
            return fail(f"the added job's row or the closed form is wrong: {own!r}")
        # A job of the owner's own carries Edit and Remove besides Run now: at every width
        # each button stays inside the row and off the switch, gates and timings (Edit ran
        # off the right edge in WebKit, over the timings in Chrome, 2026-12-07).
        # Measured on a shown panel: hidden, every box is 0 wide and nothing can spill.
        cdp.evaluate("""(() => { const p = document.querySelector('[data-surface=jobs]');
          for (const b of document.querySelectorAll('#modes button[data-mode]')) {
            if (p.getClientRects().length) break;
            b.click();
          } })()""")
        for width in (1000, 740, 660, 560):
            spill = cdp.evaluate("""((w) => { const list = document.querySelector('#jobs-list');
              list.style.width = w + 'px';
              const r = [...list.querySelectorAll('.job')]
                .find(r => r.querySelector('b').textContent === 'deploy-site');
              if (r.getBoundingClientRect().width < 100) return ['the row is not shown'];
              const right = r.getBoundingClientRect().right;
              const others = [...r.querySelectorAll('.job-switch, .job-gate, .job-when input')]
                .map(n => n.getBoundingClientRect());
              const hit = (a, o) => a.left < o.right - 1 && a.right > o.left + 1
                && a.top < o.bottom - 1 && a.bottom > o.top + 1;
              return [...r.querySelectorAll('button:not(.job-gate)')].filter(b => {
                const a = b.getBoundingClientRect();
                return a.right > right + 1 || others.some(o => hit(a, o)); })
                .map(b => b.textContent); })("""
                                 + str(width) + ")")
            if spill:
                return fail(f"at {width}px the added job's buttons run off the row: {spill}")
        cdp.evaluate("document.querySelector('#jobs-list').style.width = ''")
        remove = ("[...[...document.querySelectorAll('#jobs-list .job')]"
                  ".find(r => r.querySelector('b').textContent === 'deploy-site')"
                  ".querySelectorAll('button')].find(b => /Remove|remove/.test(b.textContent))")
        sent_before = len(jobs_frames)
        armed_text = cdp.evaluate(f"(() => {{ const b = {remove}; b.click(); return {remove}.textContent; }})()")
        if armed_text != "Click again to remove" or len(jobs_frames) != sent_before:
            return fail(f"the first Remove click did not only arm: {armed_text!r}")
        cdp.evaluate(f"{remove}.click()")
        sent = until(lambda: jobs_frames[-1], lambda f: f.get("type") == "jobs.remove", 5)
        if sent != {"type": "jobs.remove", "job": "deploy-site"}:
            return fail(f"the second Remove click did not send jobs.remove: {sent}")
        # A job steered by a config file says what it looks for, and its Edit
        # opens that file as source in the library's own editor.
        focus = cdp.evaluate("[...document.querySelectorAll('#jobs-list .job')]"
                             ".map(r => r.textContent).find(t => t.includes('looks for'))")
        if not focus or "ransomware this week · CVE exploit" not in focus:
            return fail(f"the jobs panel did not show observe's focus: {focus!r}")
        cdp.evaluate("[...document.querySelectorAll('#jobs-list button')]"
                     ".find(b => b.textContent === 'Edit focus').click()")
        opened = until(
            lambda: cdp.evaluate("(() => { const r = document.querySelector('#reader');"
                                 " const a = r.querySelector('.reader-edit');"
                                 " return a && r.open ? a.value : null; })()"),
            lambda v: v is not None, 5)
        if opened != PROSPECT_VIEW["text"]:
            return fail(f"Edit focus did not open prospect.toml in the editor: {opened!r}")
        cdp.evaluate("document.querySelector('#reader').close()")
        # Home's All facts opens the store in the editor; emptying it forgets every
        # fact, a real edit, so Save takes it, armed on the first click.
        cdp.evaluate("document.querySelector('#memory [data-doc=\"facts\"]').click()")
        until(lambda: cdp.evaluate("(() => { const a = document.querySelector('#reader .reader-edit');"
                                   " return a ? a.value : null; })()"),
              lambda v: v == FACTS_VIEW["text"], 5)
        sent_before = len(library_frames)
        emptied = cdp.evaluate(
            "(() => { const a = document.querySelector('#reader .reader-edit');"
            " const s = document.querySelector('#reader .reader-save');"
            " a.value = ''; a.dispatchEvent(new Event('input'));"
            " const enabled = !s.disabled; s.click();"
            " return {enabled, armed: s.textContent}; })()")
        if emptied != {"enabled": True, "armed": "Click again to empty it"} \
                or len(library_frames) != sent_before:
            return fail(f"an emptied facts store was not savable on a second click: {emptied!r}")
        cdp.evaluate("document.querySelector('#reader .reader-save').click()")
        sent = until(lambda: library_frames[-1] if len(library_frames) > sent_before else None,
                     lambda f: bool(f), 5)
        if sent != {"type": "library.save", "id": "facts", "text": "", "base": FACTS_VIEW["text"]}:
            return fail(f"the emptied facts save did not arrive intact: {sent!r}")
        cdp.evaluate("document.querySelector('#reader').close()")
        # The Dream tick block opens its explanation in the same reader.
        cdp.evaluate("[...document.querySelectorAll('#jobs-list button')]"
                     ".find(b => b.textContent === 'How dreaming works').click()")
        explained = until(
            lambda: cdp.evaluate("(() => { const r = document.querySelector('#reader');"
                                 " return r.open ? document.getElementById('reader-body')"
                                 ".textContent : null; })()"),
            lambda t: bool(t) and "quiet work" in t, 5)
        if not explained or "quiet work" not in explained:
            return fail(f"How dreaming works did not open the dreaming page: {explained!r}")
        # A page with sections opens on a contents list of its headings; each section
        # folds under its own, and a contents link or a `#heading` link unfolds and shows it.
        outlined = cdp.evaluate(
            "(() => { const r = document.getElementById('reader-body');"
            " const secs = [...r.querySelectorAll(':scope > details.md-section')];"
            " const toc = [...r.querySelectorAll('.md-toc a')];"
            " const out = {toc: toc.map((a) => a.textContent), open: secs.map((d) => d.open),"
            "  first: r.querySelector(':scope > .md-toc + details') === secs[0]};"
            " if (secs.length !== 2) return out;"
            " secs[0].querySelector('summary').click(); out.folded = !secs[0].open;"
            " toc[0].click(); out.reopened = secs[0].open;"
            # Room below the last section, so the link can bring it to the top of the reader.
            " r.style.paddingBottom = '2000px';"
            " secs[1].open = false; [...r.querySelectorAll('.md-p a')].find((a) => a.textContent === 'when it runs').click();"
            " out.anchored = secs[1].open; out.top = Math.round(secs[1].querySelector('summary')"
            "  .getBoundingClientRect().top - r.getBoundingClientRect().top);"
            " r.style.paddingBottom = ''; r.scrollTop = 0; return out; })()")
        if outlined.get("toc") != ["What it does", "Notes", "When it runs"] or outlined.get("open") != [True, True] \
                or not outlined.get("first"):
            return fail(f"a page with sections did not open on its contents and unfolded sections: {outlined!r}")
        if not (outlined.get("folded") and outlined.get("reopened") and outlined.get("anchored")) \
                or abs(outlined.get("top", 99)) > 2:
            return fail(f"a section did not fold, or a contents or #heading link did not unfold and show it: {outlined!r}")
        # A relative link to a document the library does not list opens it in the
        # same reader, resolved against the page's own path, with no Edit.
        cdp.evaluate("document.querySelector('#reader-body a[data-doc]').click()")
        linked = until(
            lambda: cdp.evaluate("(() => { const r = document.querySelector('#reader');"
                                 " return r.open ? {text: document.getElementById('reader-body').textContent,"
                                 " buttons: [...r.querySelectorAll('.reader-back')].map(b => b.textContent),"
                                 " url: location.hash} : null; })()"),
            lambda v: bool(v) and "Use WSL2" in v["text"], 5)
        if not linked or "Use WSL2" not in linked["text"]:
            return fail(f"a relative link did not open the linked document: {linked!r}")
        if "Edit" in linked["buttons"] or linked["url"]:
            return fail(f"a linked document offered Edit or navigated the page: {linked!r}")
        # Its button goes back to the file the link was in, and only from there to the index.
        if "‹ Back" not in linked["buttons"]:
            return fail(f"a followed link's file offered no way back to its page: {linked!r}")
        cdp.evaluate("[...document.querySelectorAll('#reader .reader-back')]"
                     ".find(b => b.textContent === '‹ Back').click()")
        returned = until(
            lambda: cdp.evaluate("(() => { const r = document.querySelector('#reader');"
                                 " return r.open ? {text: document.getElementById('reader-body').textContent,"
                                 " buttons: [...r.querySelectorAll('.reader-back')].map(b => b.textContent)}"
                                 " : null; })()"),
            lambda v: bool(v) and "quiet work" in v["text"], 5)
        if not returned or "quiet work" not in returned["text"] or "‹ All files" not in returned["buttons"]:
            return fail(f"Back did not return to the dreaming page, then offer All files: {returned!r}")
        cdp.evaluate("document.querySelector('#reader').close()")
        # The Inbox: the fixture's threads as cards (strangers' markup as text,
        # the owner's own reply marked), an edit leaving once as inbox.draft, and
        # the approve button copying the edited reply, sending inbox.done and
        # opening the app. A push asks again; a Morning row lands on the card.
        inbox_js = ("(() => ({cards: [...document.querySelectorAll('#inbox-list .inbox-card')]"
                    ".map(c => c.querySelector('.inbox-who').textContent),"
                    " handled: [...document.querySelectorAll('#inbox-handled-list .inbox-who')]"
                    ".map(w => w.textContent),"
                    " count: document.getElementById('inbox-count').textContent,"
                    " injected: document.querySelectorAll('#inbox img, #inbox-list b b').length,"
                    " texts: [...document.querySelectorAll('#inbox-list .inbox-msg-text')]"
                    ".map(t => t.textContent),"
                    " mine: [...document.querySelectorAll("
                    "'#inbox-list .inbox-msg.me .inbox-msg-who')]"
                    ".map(w => w.textContent),"
                    " replies: [...document.querySelectorAll('#inbox-list .inbox-reply')]"
                    ".map(r => [r.value, r.placeholder, r.readOnly]),"
                    " approve: [...document.querySelectorAll('#inbox-list .inbox-approve')]"
                    ".map(b => [b.textContent, b.disabled]),"
                    " apps: [...document.querySelectorAll('#inbox-apps .inbox-switch b')]"
                    ".map(b => b.textContent),"
                    " waiting: [...document.querySelectorAll("
                    "'#waiting-list .waiting-row .mail-from')]"
                    ".map(w => w.textContent),"
                    " tab: document.querySelector('#modes button[data-mode=\"board\"]')"
                    "?.dataset.waiting || null}))()")
        inbox = until(lambda: cdp.evaluate(inbox_js),
                      lambda v: v["cards"] == ["Grace", "Book club"], 5)
        if inbox["cards"] != ["Grace", "Book club"] or inbox["handled"] != ["Linus"] \
                or inbox["count"] != "2":
            return fail(f"the inbox panel did not list the fixture's threads: {inbox}")
        if inbox["injected"] \
                or "Great, see you then <img src=x onerror=alert(1)>" not in inbox["texts"]:
            return fail(f"a message's markup was rendered as HTML in the inbox: {inbox}")
        if inbox["mine"] != ["You"]:
            return fail(f"the owner's own earlier reply is not marked as his: {inbox}")
        if inbox["replies"] != [["See you Friday!", "Write a reply…", False],
                                ["", "Drafting with the local model…", True]]:
            return fail(f"the drafts are not in their reply boxes: {inbox['replies']}")
        if inbox["approve"] != [["Copy reply & open Signal", False],
                                ["Copy reply & open Signal", True]]:
            return fail(f"the approve buttons are not armed by their drafts: {inbox['approve']}")
        if inbox["apps"][:1] != ["Signal"] \
                or sorted(inbox["apps"]) != ["HAI OS", "Signal", "Thunderbird Mail"]:
            return fail(f"the inbox's app list is not messaging apps first: {inbox['apps']}")
        if inbox["waiting"] != ["Grace", "Book club"] or inbox["tab"] != "2":
            return fail(f"the waiting count or Waiting on you did not follow the inbox: {inbox}")
        cdp.evaluate("[...document.querySelectorAll('#inbox-apps .inbox-pref')]"
                     ".find(r => r.querySelector('b').textContent === 'HAI OS')"
                     ".querySelector('.inbox-switch input').click()")
        prefs = until(lambda: [f for f in inbox_frames if f["type"] == "inbox.prefs"], bool, 5)
        hai_os = next((a for a in (prefs[-1]["apps"] if prefs else [])
                       if a["name"] == "HAI OS"), None)
        if not prefs or hai_os != {"name": "HAI OS", "on": True, "draft": False} \
                or prefs[-1]["people"] != ["Grace"]:
            return fail(f"switching HAI OS on sent no inbox.prefs: {prefs}")
        # "Count on the page tab" unticked: the tab's count goes at once, and the
        # choice leaves with the next inbox.prefs. Read in the click's own turn, before
        # the fake gateway's answer (which carries no choice) repaints.
        sent = len(prefs)
        untab = cdp.evaluate(
            "(() => { const box = [...document.querySelectorAll('#inbox-people .inbox-switch')]"
            ".find(l => l.textContent === 'Count on the page tab')?.querySelector('input');"
            " if (!box || !box.checked) return 'missing or unticked';"
            " box.click(); return document.querySelector('#modes button[data-mode=\"board\"]')"
            "?.dataset.waiting || null; })()")
        prefs = until(lambda: [f for f in inbox_frames if f["type"] == "inbox.prefs"],
                      lambda v: len(v) > sent, 5)
        if untab is not None or len(prefs) <= sent or prefs[-1].get("tab_count") is not False:
            return fail(f"unticking Count on the page tab left the count or sent no choice: "
                        f"{untab!r} {prefs[-1:]}")
        edited = "See you Friday at 8 <3"
        cdp.evaluate("(() => { const r = document.querySelector("
                     "'#inbox-list .inbox-card[data-id=\"7\"] .inbox-reply');"
                     " r.value = " + json.dumps(edited) + ";"
                     " r.dispatchEvent(new Event('input'));"
                     " r.dispatchEvent(new Event('change')); })()")
        drafts = until(lambda: [f for f in inbox_frames if f["type"] == "inbox.draft"], bool, 5)
        if drafts != [{"type": "inbox.draft", "id": 7, "text": edited}]:
            return fail(f"editing the draft did not leave once as inbox.draft: {drafts}")
        # The edit's answer repaints the card: type the note into the card that stays.
        until(lambda: cdp.evaluate("document.querySelector('#inbox-list"
                                   " .inbox-card[data-id=\"7\"] .inbox-reply')?.value"),
              lambda v: v == edited, 5)
        note_js = ("document.querySelector('#inbox-list .inbox-card[data-id=\"7\"] "
                   ".inbox-about-note')")
        typed = cdp.evaluate(f"(() => {{ const n = {note_js}; if (!n) return 'no field';"
                             " n.value = 'my sister'; n.dispatchEvent(new Event('change'));"
                             " return n.value; })()")
        abouts = until(lambda: [f for f in inbox_frames if f["type"] == "inbox.about"], bool, 5)
        if abouts != [{"type": "inbox.about", "who": "Grace", "text": "my sister"}]:
            return fail(f"a note about Grace did not leave once as inbox.about: {abouts}"
                        f" (the field: {typed!r})")
        known = until(lambda: cdp.evaluate(
            "[...document.querySelectorAll("
            "'#inbox-list .inbox-card[data-id=\"7\"] .inbox-known li')]"
            ".map(li => li.textContent)"), bool, 5)
        if known != ["Grace runs the Friday <b>book</b> club."]:
            return fail(f"the remembered facts about Grace are not listed as text: {known}")
        cdp.evaluate("(() => { window.__copied = []; Object.defineProperty(navigator, 'clipboard',"
                     " {configurable: true, value: {writeText: (t) => { window.__copied.push(t);"
                     " return Promise.resolve(); }}}); })()")
        cdp.evaluate("document.querySelector("
                     "'#inbox-list .inbox-card[data-id=\"7\"] .inbox-approve').click()")
        done = until(lambda: [f for f in inbox_frames if f["type"] in ("inbox.done", "inbox.open")],
                     lambda v: len(v) == 2, 5)
        if done != [{"type": "inbox.done", "id": 7, "how": "replied", "text": edited},
                    {"type": "inbox.open", "id": 7}]:
            return fail("approving did not send inbox.done with the edited reply,"
                        f" then open: {done}")
        copied = cdp.evaluate("window.__copied")
        if copied != [edited]:
            return fail(f"approving did not copy the edited reply: {copied}")
        after = until(lambda: cdp.evaluate(inbox_js), lambda v: v["cards"] == ["Book club"], 5)
        if after["cards"] != ["Book club"] or "Grace" not in after["handled"] \
                or after["waiting"] != ["Book club"] or after["tab"] != "1":
            return fail(f"the replied thread did not move under Handled: {after}")
        asked = page_frames[-1].count("inbox")
        send_frame(PAGE_SOCKET[0], json.dumps({"type": "inbox.changed", "waiting": 1}).encode(),
                   mask=False)
        if until(lambda: page_frames[-1].count("inbox"), lambda n: n > asked, 5) <= asked:
            return fail("an inbox.changed push did not ask for the inbox again")
        # From the Morning page's row to the card, on the page that holds the panel.
        cdp.evaluate("document.querySelector('#modes button[data-mode=\"morning\"]').click()")
        until(lambda: cdp.evaluate("document.body.dataset.mode"), lambda m: m == "morning", 5)
        # Mail and Waiting on you are toggles: each list on or off, never both off.
        shown_js = "['mail-list', 'waiting-list'].map(id => !document.getElementById(id).hidden)"
        tab_js = "document.querySelector('#mail-tabs [data-tab=\"{}\"]').click()"
        seen = [cdp.evaluate(shown_js)]
        for name in ("waiting", "mail", "waiting", "mail"):
            cdp.evaluate(tab_js.format(name))
            seen.append(cdp.evaluate(shown_js))
        # mail only; both; waiting only; the last one refused; both again.
        if seen != [[True, False], [True, True], [False, True], [False, True], [True, True]]:
            return fail(f"the Mail toggles did not show and hide their lists: {seen}")
        cdp.evaluate("document.querySelector('#waiting-list .waiting-row').click()")
        landed = until(lambda: cdp.evaluate(
            "({mode: document.body.dataset.mode, found: !!document.querySelector("
            "'#inbox-list .inbox-card[data-id=\"8\"].found')})"),
            lambda v: v["mode"] == "board" and v["found"], 5)
        if landed != {"mode": "board", "found": True}:
            return fail(f"a Waiting on you row did not open its thread in the Inbox: {landed}")
        cdp.evaluate("[...document.querySelectorAll('#inbox-handled-list .inbox-done-row')]"
                     ".find(r => r.querySelector('.inbox-who').textContent === 'Grace')"
                     ".querySelector('.inbox-reopen').click()")
        reopened = until(lambda: cdp.evaluate(inbox_js),
                         lambda v: v["cards"] == ["Grace", "Book club"], 5)
        if reopened["cards"] != ["Grace", "Book club"] \
                or inbox_frames[-1] != {"type": "inbox.reopen", "id": 7}:
            return fail(f"Reopen did not put the thread back with the waiting ones: {reopened}")
        # A layout with no Inbox panel draws no Waiting on you: its rows would open nothing.
        waiting_js = ("[document.getElementById('mail-tabs').hidden,"
                      " document.getElementById('waiting-list').childElementCount]")
        relayout_js = ("document.dispatchEvent(new CustomEvent('pronis:layout',"
                       " {detail: {pages: window.HaiLayout.pages}}))")
        cdp.evaluate("window._keptPages = window.HaiLayout.pages;"
                     " window.HaiLayout.pages = window._keptPages.map((p) =>"
                     " ({...p, items: p.items.filter((i) => i.surface !== 'inbox')}));" + relayout_js)
        dropped = until(lambda: cdp.evaluate(waiting_js), lambda v: v[0], 5)
        cdp.evaluate("window.HaiLayout.pages = window._keptPages;" + relayout_js)
        back = until(lambda: cdp.evaluate(waiting_js), lambda v: not v[0] and v[1] > 0, 5)
        if dropped != [True, 0] or back[0] or back[1] < 1:
            return fail(f"Waiting on you did not follow the Inbox panel in and out of the layout "
                        f"(tabs hidden, rows): without {dropped}, with {back}")
        cdp.evaluate("document.getElementById('inbox-prefs').open = true;"
                     " document.getElementById('inbox-handled').open = true;"
                     " document.querySelector('[data-surface=\"inbox\"]').scrollIntoView()")
        time.sleep(0.3)
        inbox_shot = shot.with_name("cockpit-selftest-inbox.png")
        inbox_shot.write_bytes(base64.b64decode(
            cdp.call("Page.captureScreenshot", format="png")["data"]))
        cdp.evaluate("document.getElementById('inbox-prefs').open = false;"
                     " document.getElementById('inbox-handled').open = false;"
                     " document.querySelector('main').scrollTop = 0")
        print("ok inbox     2 waiting cards + 1 handled, prefs saved, edit sent as inbox.draft, "
              "approve copied it, sent inbox.done replied and opened Signal, a push re-asked, "
              f"a Waiting on you row landed on its card, Reopen put it back, "
              f"no Inbox panel hides Waiting on you ({inbox_shot})",
              flush=True)
        # A panel the library names (`panels` in library.py) carries a button on
        # its heading that opens that document in the same reader.
        doc_btn = until(lambda: cdp.evaluate(
            "document.querySelector('[data-surface=\"research\"] > h2 > .doc-btn')"
            "?.getAttribute('aria-label') || ''"), lambda v: v == "Documentation: Research", 5)
        if doc_btn != "Documentation: Research":
            return fail(f"the research panel carries no documentation button: {doc_btn!r}")
        cdp.evaluate("document.querySelector('[data-surface=\"research\"] > h2 > .doc-btn')"
                     ".click()")
        documented = until(
            lambda: cdp.evaluate("(() => { const r = document.querySelector('#reader');"
                                 " return r.open ? document.getElementById('reader-body')"
                                 ".textContent : null; })()"),
            lambda t: bool(t) and "cited claims" in t, 5)
        if not documented or "cited claims" not in documented:
            return fail(f"the research doc button did not open the research doc: {documented!r}")
        cdp.evaluate("document.querySelector('#reader').close()")
        # A panel on top (overlay.js): any [data-open-panel] lifts that panel into a
        # dialog of its own, Close puts it back exactly where it stood.
        where = ("(() => { const s = document.querySelector('section[data-surface=\"research\"]');"
                 " return {parent: s.parentElement.id || s.parentElement.tagName, hidden: s.hidden,"
                 " cls: s.className, lifted: !!s.closest('dialog.lift[open]')}; })()")
        placed = cdp.evaluate(where)
        cdp.evaluate("(() => { const b = document.createElement('button'); b.id = 'lift-probe';"
                     " b.dataset.openPanel = 'research'; document.body.append(b); b.click(); })()")
        lifted = until(lambda: cdp.evaluate(where), lambda v: v["lifted"], 5)
        if not lifted["lifted"]:
            return fail(f"data-open-panel did not lift the research panel: {lifted!r}")
        covered = cdp.evaluate(COVERED % json.dumps("dialog.lift .lift-close, dialog.lift h2 .doc-btn,"
                                                    " dialog.lift #research-ask"))
        if not covered or covered["seen"] < 3 or covered["out"]:
            return fail(f"a control on the lifted research panel is covered: {covered!r}")
        shot.with_name("cockpit-selftest-lift.png").write_bytes(
            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        close_js = ("(() => { const b = document.querySelector('dialog.lift .lift-close');"
                    " const r = b.getBoundingClientRect(), x = r.x + r.width / 2, y = r.y + r.height / 2;"
                    " return document.elementFromPoint(x, y) === b ? [x, y] : null; })()")
        box = until(lambda: cdp.evaluate(close_js) and cdp.evaluate(close_js), bool, 5)
        if not box:
            return fail("the lifted panel's Close never came under its own centre")
        cdp.click(*box)
        # `open` drops before the dialog's close event puts the panel back: wait for the panel.
        back = until(lambda: cdp.evaluate(where), lambda v: v == placed, 5)
        if back != placed or cdp.evaluate("document.querySelectorAll('dialog.lift').length"):
            return fail(f"closing the lifted panel did not put it back: {placed!r} -> {back!r}")
        cdp.evaluate("document.getElementById('lift-probe').remove()")
        # A surface on no page (Research, Prospects in the owner's layout): a jump to it, an
        # Activity notice's or the palette's, lifts it instead of doing nothing.
        cdp.evaluate("(() => { const s = document.createElement('section'); s.className = 'panel';"
                     " s.dataset.surface = 'lift-orphan'; s.innerHTML = '<h2>orphan</h2>';"
                     " document.body.append(s); window.haiPanels.register(s);"
                     " document.dispatchEvent(new CustomEvent('pronis:jump',"
                     " {detail: {surface: 'lift-orphan'}})); })()")
        orphan = until(lambda: cdp.evaluate(
            "document.querySelector('dialog.lift[open]')?.dataset.panel ?? null"),
            lambda v: v == "lift-orphan", 5)
        cdp.evaluate("window.haiPanels.close('lift-orphan');"
                     " document.querySelector('[data-surface=\"lift-orphan\"]')?.remove()")
        if orphan != "lift-orphan":
            return fail(f"a jump to a surface on no page did not lift it: {orphan}")
        # Closed and opened again in one go (a row clicked right after Close): it stays open.
        again = cdp.evaluate("new Promise((r) => { const p = window.haiPanels; p.open('research');"
                             " p.close('research'); p.open('research');"
                             " setTimeout(() => r(document.querySelector('dialog.lift[open]')"
                             "?.dataset.panel ?? null), 200); })")
        cdp.evaluate("window.haiPanels.close('research')")
        if again != "research":
            return fail(f"a panel closed then opened at once did not stay open: {again}")
        print("ok lift      data-open-panel lifts a panel on top, Close puts it back, "
              "a jump to a surface on no page lifts it, a close then open stays open", flush=True)
        # The run ledger sits on no page: the Background heading's "runs" opens it on top.
        cdp.evaluate("document.getElementById('jobs-runs').click()")
        runs = until(lambda: cdp.evaluate(
            "document.querySelector('dialog.lift[open]')?.dataset.panel ?? null"),
            lambda v: v == "ledger", 5)
        cdp.evaluate("window.haiPanels.close('ledger')")
        if runs != "ledger":
            return fail(f"the Background heading's runs did not open the run ledger on top: {runs}")
        print("ok runs      the Background heading's runs opens the run ledger on top", flush=True)
        # Messages (D.73): the chat button sits immediately left of #tailnet,
        # its own sibling rather than nested inside that [hidden] span, so it
        # stays visible with no tailnet partner — and its dialog carries
        # data-surface="messages", so the library's doc button (above) finds
        # it on `section[data-surface] > h2` the same way every grid panel's
        # heading does.
        if HAVE_MESSAGES:
            chat_btn = cdp.evaluate(
                "(() => { const b = document.getElementById('chat-toggle'),"
                " t = document.getElementById('tailnet');"
                " if (!b || !t) return null;"
                " const vis = getComputedStyle(b).display !== 'none'"
                " && getComputedStyle(b).visibility !== 'hidden';"
                " return {label: b.getAttribute('aria-label'), visible: vis,"
                " beforeTailnet: b.nextElementSibling === t, tailnetHidden: t.hidden}; })()")
            if not chat_btn or chat_btn.get("label") != "Messages" or not chat_btn.get("visible") \
                    or not chat_btn.get("beforeTailnet") or not chat_btn.get("tailnetHidden"):
                return fail(
                    f"the chat button is not left of #tailnet, or hidden with it: {chat_btn!r}")
        else:
            skip_messages("the dock button")
        covered = cdp.evaluate(COVERED % json.dumps(
            "header button, header input, header select:not([data-drawn]), header .gpu-dot"))
        if not covered or covered["seen"] < 5 or covered["out"]:
            return fail(f"a header control is covered by another one: {covered!r}")
        overlapping = cdp.evaluate(OVERLAPPING % json.dumps(
            "header button, header input, header select:not([data-drawn]), header .deck-track, header .gpu-dot,"
            " header .strip"))
        if not overlapping or overlapping["seen"] < 5 or overlapping["out"]:
            return fail(f"two header controls are drawn over each other: {overlapping!r}")
        # The window is resizable down to 480px: in a small one the mode strip ran
        # under the face's controls (header.js fitHeader), in edit mode or not.
        editing = cdp.evaluate("!!document.body.dataset.edit")
        # The table below holds only in the gate's own font; a fallback is the box's font again.
        gate_font = until(lambda: cdp.evaluate(
            "[[...document.fonts].some(f => f.family.replace(/\"/g, '') === 'Gate Mono'"
            " && f.status === 'loaded'), getComputedStyle(document.body).fontFamily]"),
            lambda v: v and v[0] and v[1].startswith('"Gate Mono"'), 5)
        if not gate_font or not gate_font[0] or not gate_font[1].startswith('"Gate Mono"'):
            return fail(f"the gate's font did not load, so the header fit is the box's: {gate_font}")
        # The fit step each width reaches, measured on the gate's seven pages (six without the
        # prospecting addon), re-measured on 2026-11-24 when refresh, the pencil and the Marketplace's +
        # left the row for the window menu: every step now arrives at a narrower width. Edit mode
        # has its fit and restore buttons beside the menu, so it gives way a step sooner at some
        # widths; 680 to 840 are where the settings fold so the digits stay beside the face (step
        # 3, before any row of their own), and 320 (under the window's 480 floor, a phone) is the
        # one width where the pages fold in normal mode, never in edit mode. Step 4 is retired:
        # the window's controls sit behind their own menu at every width. Re-measured on
        # 2026-11-25 when the theme button left the row for the window menu: edit mode at 840
        # now takes a step less, and with six pages so do 680, and 800 and 880 in edit mode.
        # Normal mode at 800 takes step 1 with seven pages too (24px to spare, 2026-11-26).
        # Re-measured on 2026-11-27 when the system's name got three letters wider:
        # normal mode at 800 and edit mode at 840 take one step more, edit mode at 760 folds as at 680.
        FIT = {(False, 1440): "", (False, 1100): "1", (False, 1000): "1", (False, 880): "1",
               (False, 840): "1", (False, 800): "2", (False, 760): "2", (False, 680): "3",
               (False, 600): "6", (False, 540): "6", (False, 450): "6", (False, 400): "6",
               (False, 320): "7",
               (True, 1440): "1", (True, 1100): "1", (True, 1000): "1", (True, 880): "2",
               (True, 840): "3", (True, 800): "3", (True, 760): "6", (True, 680): "6",
               (True, 600): "6", (True, 540): "6", (True, 450): "6", (True, 400): "6",
               (True, 320): "6"}
        if not HAVE_PROSPECTS:
            # Six pages, no Prospects button in the strip: 800 has room for one step less, and edit
            # mode needs no step at all at 1440. Re-measured on 2026-12-07 for the wider name.
            FIT.update({(False, 800): "1", (True, 1440): ""})
        def hit_state(selector):
            """Centre of `selector` hit-tested: is the element (or a child) what a click hits."""
            return cdp.evaluate(
                f"(() => {{ const x = document.querySelector({json.dumps(selector)});"
                " if (!x || !x.checkVisibility()) return null;"
                " const r = x.getBoundingClientRect();"
                " const h = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);"
                " return {x: r.x + r.width / 2, y: r.y + r.height / 2, hit: !!h && x.contains(h),"
                " by: h && (h.id || h.className || h.tagName)}; })()")

        def reachable(selector):
            got = until(lambda: hit_state(selector), lambda v: v["hit"], 3)
            return got if got and got["hit"] else None

        def window_fold_check(step, clicks=True):
            """The window's controls sit behind #head-win at every step, the small (folded)
            header included: hovering opens the menu, leaving closes it, a click pins it and
            a second click unpins it. The small orb and hide are shown only inside the
            window, so a browser grades shut down; it is not clicked, it ends the page."""
            state = cdp.evaluate(
                "(() => { const q = id => document.getElementById(id);"
                " return {wrapHidden: q('head-win-wrap').hidden,"
                " inMenu: ['head-refresh', 'head-edit', 'head-market', 'head-full', 'head-mini',"
                " 'head-minimise', 'head-stop'].map(i => q('head-win-menu').contains(q(i)))}; })()")
            if state["wrapHidden"] or not all(state["inMenu"]):
                return f"the window menu at step {step} does not hold its seven controls: {state!r}"
            button = reachable("#head-win")
            if not button:
                return f"the window menu button is missing or covered at step {step}"
            if not clicks:
                return None
            shown = "document.getElementById('head-stop').checkVisibility()"
            def away():
                cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=0, y=button["y"] + 300)
            away()
            if until(lambda: cdp.evaluate(shown), lambda v: v is False, 3) is not False:
                return f"the window menu shows with the pointer away at step {step}"
            cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=button["x"], y=button["y"])
            if until(lambda: cdp.evaluate(shown), lambda v: v is True, 3) is not True:
                return f"hovering the window menu button did not open its menu at step {step}"
            # Refresh, last on the menu's first line, sits right under the button.
            under = cdp.evaluate("(() => { const r = document.getElementById('head-refresh')"
                                 ".getBoundingClientRect(); return r.x + r.width / 2; })()")
            if abs(under - button["x"]) > 8:
                return f"the refresh button is not under the window menu button at step {step}: {under} vs {button['x']}"
            # A pointer that slips off the menu on its way to a far button finds it still open.
            away()
            if cdp.evaluate(shown) is not True:
                return f"the window menu closed the moment the pointer left it at step {step}"
            cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=button["x"], y=button["y"])
            # The pointer travels down across the gap into the menu, which stays open.
            stop = cdp.evaluate("(() => { const r = document.getElementById('head-stop')"
                                ".getBoundingClientRect(); return {x: r.x + r.width / 2,"
                                " y: r.y + r.height / 2}; })()")
            for k in range(1, 9):
                cdp.call("Input.dispatchMouseEvent", type="mouseMoved",
                         x=button["x"] + (stop["x"] - button["x"]) * k / 8,
                         y=button["y"] + (stop["y"] - button["y"]) * k / 8)
            if not reachable("#head-stop"):
                return (f"#head-stop is not reachable through the hover menu at step {step}:"
                        f" {hit_state('#head-stop')!r}")
            away()
            if until(lambda: cdp.evaluate(shown), lambda v: v is False, 3) is not False:
                return f"the window menu stayed open once the pointer left at step {step}"
            cdp.click(button["x"], button["y"])
            away()
            if until(lambda: cdp.evaluate(shown), lambda v: v is True, 3) is not True:
                return "a click on the window menu button did not keep its menu open"
            cdp.click(button["x"], button["y"])
            away()
            if until(lambda: cdp.evaluate(shown), lambda v: v is False, 3) is not False:
                return "a second click on the window menu button did not close it"
            return None

        def fold_check(step, clicks=True):
            """Step 3+ moves three controls behind #head-more; below it they sit in the face.
            Leaves the menu open for the screenshot at step 3+; close_fold() shuts it."""
            state = cdp.evaluate(
                "(() => { const q = id => document.getElementById(id), menu = q('head-more-menu');"
                " const opts = [...q('model-select').options].map(o => [o.textContent,"
                " o.dataset.full || o.textContent]);"
                " return {wrapHidden: q('head-more-wrap').hidden,"
                " inMenu: ['head-dnd', 'head-power', 'gpu-dot']"
                ".map(i => menu.contains(q(i))), labelIn: menu.contains(q('head-power-label')),"
                " opts}; })()")
            opts = state and state["opts"]
            if not opts or not any(" " in full for _, full in opts):
                return f"the header's model options have no multi-word name to grade: {opts!r}"
            if step < 3:
                if not state["wrapHidden"] or any(state["inMenu"]) or state["labelIn"]:
                    return f"the controls menu is in use at step {step}: {state!r}"
                if any(text != full for text, full in opts):
                    return f"model names are cut at step {step}: {opts!r}"
                return None
            if state["wrapHidden"] or not all(state["inMenu"]) or not state["labelIn"]:
                return f"step {step} did not fold the three controls into the menu: {state!r}"
            if any(text != full.split(" ")[0] for text, full in opts):
                return f"model names are not cut to their first word at step {step}: {opts!r}"
            button = reachable("#head-more")
            # tip.js parks a hovered element's title in data-tip, and the pointer rests where
            # the last click left it, often on this button once the width changes.
            if not button or not cdp.evaluate(
                    "(b => !!(b.title || b.dataset.tip))(document.getElementById('head-more'))"
                    " && !!document.getElementById('head-more').getAttribute('aria-label')"):
                return f"the menu button is missing, covered or unnamed at step {step}: {button!r}"
            cdp.click(button["x"], button["y"])
            if until(lambda: cdp.evaluate("!document.getElementById('head-more-menu').hidden"),
                     lambda v: v is True, 3) is not True:
                return "the menu button did not open the menu"
            if clicks:
                # A refit at the same step (a class flip in the strip) restarts the walk at step 0,
                # which unfolds the controls: the menu must come back open, or a click's refit
                # shut it under the pointer.
                cdp.evaluate("document.querySelector('#modes button').classList.add('refit-probe')")
                time.sleep(0.5)
                cdp.evaluate("document.querySelector('#modes button').classList.remove('refit-probe')")
                if until(lambda: cdp.evaluate("!document.getElementById('head-more-menu').hidden"),
                         lambda v: v is True, 3) is not True:
                    return f"a refit at step {step} closed the open menu"
                # A refit while the button is held waits for its release: it moved the pressed
                # button out of the menu and back, and the click never came.
                spot = reachable("#head-dnd")
                if not spot:
                    return f"#head-dnd is not reachable in the open menu at step {step}"
                sent = len(dnd_frames)
                press = {"x": spot["x"], "y": spot["y"], "button": "left", "clickCount": 1}
                cdp.call("Input.dispatchMouseEvent", type="mousePressed", **press)
                cdp.evaluate("window.haiMoved = 0; new MutationObserver(() => window.haiMoved++)"
                             ".observe(document.getElementById('head-more-menu'), {childList: true});"
                             " document.querySelector('#modes button').classList.add('refit-probe')")
                time.sleep(0.4)
                moved = cdp.evaluate("window.haiMoved")
                cdp.call("Input.dispatchMouseEvent", type="mouseReleased", **press)
                cdp.evaluate("document.querySelector('#modes button').classList.remove('refit-probe')")
                clicked = until(lambda: len(dnd_frames), lambda n: n == sent + 1, 3)
                if moved or clicked != sent + 1:
                    return (f"a refit during a held click in the menu moved its buttons ({moved})"
                            f" or lost the click ({clicked - sent} do-not-disturb frames)")
                # The page flips what it last drew: pressed again before the reply lands, it asks
                # for on twice and leaves the switch lit for every later header grade.
                if not until(lambda: cdp.evaluate(DND_STATE)["on"], bool, 3):
                    return f"do-not-disturb never drew on after the held click at step {step}"
                spot = reachable("#head-dnd")
                if not spot:
                    return f"#head-dnd left the menu after a held click at step {step}"
                cdp.click(spot["x"], spot["y"])  # and off again
                if (until(lambda: len(dnd_frames), lambda n: n == sent + 2, 3) != sent + 2
                        or dnd_frames[-1].get("on") is not False
                        or until(lambda: cdp.evaluate(DND_STATE)["on"], lambda on: not on, 3)):
                    return f"do-not-disturb did not turn off again in the menu at step {step}"
            for selector in ("#head-dnd", "#head-power", "#gpu-dot"):
                if not reachable(selector):
                    return (f"{selector} is not reachable once the menu is open at step {step}:"
                            f" {hit_state(selector)!r}")
            if not cdp.evaluate("(document.getElementById('gpu-dot').title"
                                " || document.getElementById('gpu-dot').dataset.tip || '') !== ''"):
                return "the GPU dot lost its tooltip when it moved into the menu"
            covered_menu = cdp.evaluate(COVERED % json.dumps(
                "#head-more-menu button, #head-more-menu .gpu-dot"))
            if not covered_menu or covered_menu["seen"] < 3 or covered_menu["out"]:
                return f"a control in the open menu is covered: {covered_menu!r}"
            if not clicks:
                return None
            # The moved nodes keep their handlers: DND tells the gateway each time.
            sent = len(dnd_frames)
            for n in range(2):
                spot = reachable("#head-dnd")
                if not spot:
                    seen = cdp.evaluate("[document.querySelector('header').dataset.tight,"
                                        " document.getElementById('head-more-menu').hidden]")
                    return (f"#head-dnd stopped being reachable while clicking in the menu"
                            f" (click {n}): {hit_state('#head-dnd')!r}, step/menu hidden {seen!r}")
                cdp.click(spot["x"], spot["y"])
                time.sleep(0.2)
            if until(lambda: len(dnd_frames), lambda n: n == sent + 2, 3) != sent + 2:
                return f"two do-not-disturb clicks in the menu sent {len(dnd_frames) - sent}"
            return None

        def close_fold():
            button = hit_state("#head-more")
            if button and cdp.evaluate("!document.getElementById('head-more-menu').hidden"):
                cdp.click(button["x"], button["y"])
                until(lambda: cdp.evaluate("document.getElementById('head-more-menu').hidden"),
                      lambda v: v is True, 3)

        def palette_check(step):
            state = cdp.evaluate(
                "(() => { const k = document.querySelector('#palette-open kbd');"
                " const on = document.querySelector('#modes button.active kbd');"
                " return {kbd: k.textContent, open: on && on.textContent,"
                " shown: [...document.querySelectorAll('#modes button[data-mode]')]"
                ".filter(b => b.checkVisibility()).length}; })()")
            if step < 7:
                if state["kbd"] != "⌘K" or not state["shown"]:
                    return f"palette button changed before step 7 ({step}): {state!r}"
                return None
            if not state["open"] or state["kbd"] != state["open"] or state["shown"]:
                return f"step 7 did not fold the pages into the palette button: {state!r}"
            spot = reachable("#palette-open")
            if not spot:
                return "the palette button is covered or hidden at step 7"
            cdp.click(spot["x"], spot["y"])
            if until(lambda: cdp.evaluate("document.getElementById('palette').open"),
                     lambda v: v is True, 3) is not True:
                return "the palette button did not open the page palette at step 7"
            cdp.evaluate("document.activeElement?.blur();"
                         " document.getElementById('palette').close()")
            return None

        clicked_steps = set()
        for edit, narrow in sorted(FIT):
            # The pointer leaves the header first: the last width's clicks left it on the fold's
            # button, where the theme button lands once unfolded, and its hover list then hung
            # over the deck's line (the intermittent "drawn over each other" at 760px).
            cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=0, y=400)
            # The last width's step is marked stale, so the wait below sees only this width's
            # fit: it once read 760's "2" at 800 before the refit landed on "1", and the table's
            # wrong "2" there passed only when the read beat the refit.
            cdp.evaluate("document.querySelector('header').dataset.tight = 'stale'")
            cdp.evaluate("document.body.dataset.edit = 'on'" if edit
                         else "delete document.body.dataset.edit")
            cdp.call("Emulation.setDeviceMetricsOverride", width=narrow, height=700,
                     deviceScaleFactor=1, mobile=False)
            squeezed = until(lambda: cdp.evaluate(OVERLAPPING % json.dumps(
                "header h1, header button, header select:not([data-drawn]), header .gpu-dot")),
                lambda v: v and v["seen"] >= 5 and not v["out"], 3)
            # A refit after a width or edit change lands a frame later: wait for the step the
            # table wants, then the check below re-asserts it on what comes back.
            want = FIT.get((edit, narrow))
            tight = until(lambda: cdp.evaluate(
                "document.querySelector('header').dataset.tight || ''"),
                lambda v, want=want: want is None or v == want, 3)
            # Edit mode shows the digits as the rest does and shrinks the same way
            # down to them, so each × names the page it deletes: a digit alone does
            # not. Its + is only text, and the steps' zero font size once left it an
            # empty box.
            strip = None if narrow not in (1440, 600) else until(lambda: cdp.evaluate(
                "[...document.querySelectorAll('#modes button[data-mode]')].map(b =>"
                " [b.querySelector('kbd').checkVisibility(),"
                " b.querySelector('.edit-del-page')?.dataset.page ?? null,"
                " [...b.childNodes].filter(n => n.nodeType === 3).map(n => n.textContent)"
                ".join('').trim(), (x => { if (!x || !x.checkVisibility()) return true;"
                " const r = x.getBoundingClientRect();"
                " return document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === x;"
                " })(b.querySelector('.edit-del-page'))])"),
                lambda v: v and all(k for k, *_ in v), 3)
            plus = cdp.evaluate(
                "(() => { const a = document.querySelector('#modes .edit-page-add');"
                " return a && a.checkVisibility() ? getComputedStyle(a).fontSize : null; })()")
            # Once the header is tight, edit mode keeps only the open page's ×, so a page is deleted
            # by opening it first; a × on every page is what once pushed edit mode a step past
            # normal mode. With room to spare (six pages at 1440) every page keeps its ×.
            dels = None if not edit else until(lambda: cdp.evaluate(
                "(() => { const xs = [...document.querySelectorAll('#modes .edit-del-page')];"
                " const on = document.querySelector('#modes button.active .edit-del-page');"
                " const hit = x => { if (!x || !x.checkVisibility()) return false;"
                " const r = x.getBoundingClientRect();"
                " return document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === x; };"
                " return {total: xs.length, open: hit(on),"
                " others: xs.filter(x => x !== on && x.checkVisibility()).length}; })()"),
                lambda v, tight=tight: v and v["open"] and v["others"] == (0 if tight else v["total"] - 1), 3)
            step = int(tight or 0)
            # The click protocols depend on the fit step, not the width: each (edit, step) gets
            # them once, every width still gets the layout checks and its screenshot.
            clicks = (edit, step) not in clicked_steps
            clicked_steps.add((edit, step))
            fold_error = (window_fold_check(step, clicks) or fold_check(step, clicks)
                          or palette_check(step))
            # The header and its open fold, graded by eye: the checks above read layout, not pixels.
            head = cdp.evaluate(
                "(() => { const b = [document.querySelector('header'),"
                " document.getElementById('head-more-menu')].filter(e => e && e.checkVisibility())"
                ".map(e => e.getBoundingClientRect().bottom);"
                " return {x: 0, y: 0, width: innerWidth, height: Math.max(...b) + 8, scale: 1}; })()")
            shot.with_name(f"cockpit-header-{narrow}{'-edit' if edit else ''}.png").write_bytes(
                base64.b64decode(cdp.call("Page.captureScreenshot", format="png",
                                          clip=head)["data"]))
            close_fold()
            if tight != FIT.get((edit, narrow), tight):
                return fail(f"at {narrow}px{' in edit mode' if edit else ''} the header took step"
                            f" {tight!r}, not {FIT[(edit, narrow)]!r}")
            if edit and tight == "5":
                return fail(f"edit mode gave the page names a row of their own at {narrow}px:"
                            f" it shows digits as normal mode does")
            if edit and int(tight or 0) > 6:
                return fail(f"edit mode folded the pages at {narrow}px (step {tight!r}): its"
                            f" pencils and × need the buttons")
            # Under the window's 480px floor the title meets the model picker whatever folds;
            # the narrow width is there to reach step 7, which edit mode never takes.
            if narrow >= 480 and (
                    not squeezed or squeezed["seen"] < 5 or squeezed["out"]):
                return fail(f"at {narrow}px{' in edit mode' if edit else ''} two header controls"
                            f" are drawn over each other: {squeezed!r} (step {tight!r})")
            if fold_error:
                return fail(fold_error)
            if edit and (not dels or dels["total"] < 2 or not dels["open"]
                         or dels["others"] != (0 if tight else dels["total"] - 1)):
                return fail(f"at {narrow}px in edit mode (step {tight!r}) the open page's × is not"
                            f" reachable, or the others' are {'shown' if tight else 'hidden'}: {dels!r}")
            if strip is not None and (not strip or not all(
                    k and (not edit or page == name and hit) for k, page, name, hit in strip)):
                return fail(f"at {narrow}px{' in edit mode' if edit else ''} the page strip is"
                            f" not showing digits with each × naming its page: step {tight!r},"
                            f" {strip!r}")
            if strip is not None and edit and plus in (None, "0px"):
                return fail(f"at {narrow}px in edit mode the strip's + shows no label: {plus!r}")
        # Once, not per width: each clear relaid the whole dashboard at 1440px only for the
        # next width to replace it.
        cdp.call("Emulation.clearDeviceMetricsOverride")
        cdp.evaluate("document.body.dataset.edit = 'on'" if editing
                     else "delete document.body.dataset.edit")
        if HAVE_MESSAGES:
            chat_doc_btn = until(lambda: cdp.evaluate(
                "document.querySelector('[data-surface=\"messages\"] > h2 > .doc-btn')"
                "?.getAttribute('aria-label') || ''"), lambda v: v == "Documentation: Messages", 5)
            if chat_doc_btn != "Documentation: Messages":
                return fail(f"the messages panel carries no documentation button: {chat_doc_btn!r}")
            cdp.evaluate("document.getElementById('chat-toggle').click()")
            chat_open = until(
                lambda: cdp.evaluate("document.getElementById('chat').open"), lambda v: v is True, 5)
            if chat_open is not True:
                return fail("the chat button did not open the messages dialog")
            # Opening Messages lets the unread dot go, and a message landing while it
            # is on screen is seen already: no dot, another matrix.opened instead.
            if not until(lambda: len(matrix_opens), lambda n: n == 1, 5):
                return fail(f"opening Messages did not tell the gateway: {matrix_opens}")
            send_frame(PAGE_SOCKET[0], json.dumps({"type": "matrix.unread", "count": 1}).encode(),
                       mask=False)
            if until(lambda: len(matrix_opens), lambda n: n == 2, 5) != 2 or cdp.evaluate(
                    "document.getElementById('chat-toggle').hasAttribute('data-unread')"):
                return fail(f"a message landing in open Messages lit the dot: {matrix_opens}")
            covered = cdp.evaluate(COVERED % json.dumps("#chat button"))
            if not covered or covered["seen"] < 2 or covered["out"]:
                return fail(f"a messages dialog button is covered by another one: {covered!r}")
            shot.with_name("cockpit-selftest-chat.png").write_bytes(
                base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
            # Connect a network (B3): the list renders from the stubbed bridges.list, a
            # high-risk entry's Connect stays off until the box is ticked, an unavailable
            # one is disabled with its reason.
            cdp.evaluate("document.getElementById('chat-connect').click()")
            rows = until(lambda: cdp.evaluate(
                "[...document.querySelectorAll('#connect .connect-row')].map(b => [b.dataset.net,"
                " b.disabled, b.querySelector('.risk').textContent,"
                " b.textContent.includes('Connected')])"),
                lambda v: bool(v), 5)
            if rows != [["signal", False, "Low risk", True], ["discord", False, "High risk", False],
                        ["imessage", True, "Unavailable", False],
                        ["telegram", False, "Low risk", True]]:
                return fail(f"the connect list is wrong: {rows!r}")
            # A bridge that keeps stopping says why in its row, and one missing its own key
            # offers the key form instead of Open: two fields, Save off until both are filled.
            keyed = cdp.evaluate(
                "(() => { const li = document.querySelector('#connect [data-net=telegram]')"
                ".parentElement;"
                " return [li.querySelector('.connect-why.bad')?.textContent,"
                " [...li.querySelectorAll('.connect-act')].map(b => b.textContent)]; })()")
            if keyed != ['the bridge keeps stopping (Configuration error error="api_hash is required")',
                         ["Add your key"]]:
                return fail(f"the telegram row does not say why it is down or offer the key: {keyed!r}")
            cdp.evaluate("document.querySelector('[data-focus=\"telegram:act\"]').click()")
            form = cdp.evaluate(
                "(() => { const g = document.querySelector('.connect-go'),"
                " f = [...document.querySelectorAll('#connect [data-credential]')];"
                " const set = (i, v) => { i.value = v; i.dispatchEvent(new Event('input')); };"
                " const off = g.disabled; set(f[0], '2040123'); const half = g.disabled;"
                " set(f[1], '0123456789abcdef0123456789abcdef');"
                " return [f.map(i => [i.dataset.credential, i.type]), g.textContent, off, half,"
                " g.disabled]; })()")
            if form != [[["api_id", "text"], ["api_hash", "password"]], "Save and start",
                        True, True, False]:
                return fail(f"the key form is wrong: {form!r}")
            shot.with_name("cockpit-selftest-connect-key.png").write_bytes(
                base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
            cdp.evaluate("document.querySelector('.connect-back').click()")
            until(lambda: cdp.evaluate("document.querySelectorAll('#connect .connect-row').length"),
                  lambda v: v == 4, 5)
            shot.with_name("cockpit-selftest-connect.png").write_bytes(
                base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
            cdp.evaluate("document.querySelector('#connect [data-net=discord]').click()")
            gate = cdp.evaluate("(() => { const g = document.querySelector('.connect-go'),"
                                " a = document.getElementById('connect-ack'),"
                                " link = document.querySelector('#connect a');"
                                " const off = g.disabled; a.click(); return [off, g.disabled,"
                                " link.target, link.rel]; })()")
            if gate != [True, False, "_blank", "noopener"]:
                return fail(f"the high-risk Connect is not gated by its checkbox: {gate!r}")
            # The briefing (B9): six labelled sections before Install, a URL in the text becomes
            # a link element, and markup in the text stays text.
            brief = cdp.evaluate("(() => { const b = document.querySelector('.connect-briefing');"
                                 " return [[...b.querySelectorAll('h5')].map(h => h.textContent),"
                                 " [...b.querySelectorAll('a')].map(a => a.href),"
                                 " b.querySelectorAll('b').length,"
                                 " b.textContent.includes('<b>hai-texting')]; })()")
            if brief != [["What the service sees", "Reported bans", "What triggers trouble",
                          f"What {NAME} does", "What is kept on this box", "If it goes wrong"],
                         ["https://support.discord.com/hc/en-us/articles/115002192352-Automated-user-accounts-self-bots"],
                         0, True]:
                return fail(f"the connect detail view does not show the briefing: {brief!r}")
            shot.with_name("cockpit-selftest-briefing.png").write_bytes(
                base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
            # Cinny is not served here: the dialog's only job on open is to point its
            # frame at Cinny's start page (integration/cinny_panel.py proves the sign-in).
            chat_src = until(
                lambda: cdp.evaluate("document.getElementById('chat-frame').getAttribute('src')"),
                lambda v: bool(v), 5)
            if chat_src != "http://127.0.0.1:18708/hai-start.html":
                return fail(f"the chat dialog did not point its frame at Cinny: {chat_src!r}")
            if cdp.errors:
                return fail(f"opening the messages panel logged a console error: {cdp.errors}")
            # Escape closes it for free (a native <dialog> cancels on Escape with
            # no code of this page's own) — proven directly against a real key
            # press rather than the close button, since that is the one path
            # nothing else here would catch a regression in.
            cdp.call("Input.dispatchKeyEvent", type="keyDown", key="Escape", code="Escape",
                     windowsVirtualKeyCode=27, nativeVirtualKeyCode=27)
            cdp.call("Input.dispatchKeyEvent", type="keyUp", key="Escape", code="Escape",
                     windowsVirtualKeyCode=27, nativeVirtualKeyCode=27)
            chat_closed = until(
                lambda: cdp.evaluate("document.getElementById('chat').open"), lambda v: v is False, 10)
            if chat_closed is not False:
                return fail("Escape did not close the messages dialog")
            # A real click on the backdrop beside the panel closes it too, as #reader's does.
            cdp.evaluate("document.getElementById('chat-toggle').click()")
            if until(lambda: cdp.evaluate("document.getElementById('chat').open"),
                     lambda v: v is True, 5) is not True:
                return fail("the chat button did not reopen the messages dialog")
            beside = cdp.evaluate("(() => { const r = document.querySelector('#chat .chat-panel')"
                                  ".getBoundingClientRect(); return [r.left / 2, r.top / 2]; })()")
            if not beside or max(beside) < 2:
                return fail(f"the messages panel leaves no backdrop to click: {beside!r}")
            for kind in ("mousePressed", "mouseReleased"):
                cdp.call("Input.dispatchMouseEvent", type=kind, x=beside[0], y=beside[1],
                         button="left", clickCount=1)
            if until(lambda: cdp.evaluate("document.getElementById('chat').open"),
                     lambda v: v is False, 5) is not False:
                return fail("a click beside the messages panel did not close it")
        else:
            skip_messages("dialog, connect list and documentation button")
        cdp.evaluate("document.querySelector('[data-surface=\"jobs\"]').scrollIntoView()")
        time.sleep(0.3)
        jobs_png = base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"])
        jobs_shot = shot.with_name("cockpit-selftest-jobs.png")
        jobs_shot.write_bytes(jobs_png)
        cdp.evaluate("(() => { document.querySelector('main').scrollTop = 0; })()")
        # The owner's standing requirement, on the page that carries it and
        # before this leg starts changing that page's shape: a long page runs
        # past the fold and scrolls.
        # A text box carries no words of its own: what it reads comes from the
        # layout item, or — this stored document's case, and every layout
        # arranged before text boxes existed — from the shipped document.
        band = cdp.evaluate(
            "(() => { const el = document.querySelector('[data-surface=\"" + BAND + "\"]');"
            " const item = window.HaiLayout.pages.find(p => p.id === 'board')"
            "   .items.find(i => i.surface === '" + BAND + "');"
            " return {text: el.firstChild.textContent.trim(),"
            "  sentence: el.querySelector('span') && el.querySelector('span').textContent.trim(),"
            "  item}; })()")
        if band["item"].get("title") is not None:
            return fail(f"the stored layout was meant to carry no words for this band: {band}")
        if (band["text"], band["sentence"]) != (SHIPPED_BAND["title"], SHIPPED_BAND["subtitle"]):
            return fail(f"a text box with no words of its own lost the shipped ones: {band}")

        fresh = cdp.evaluate("(() => { const m = document.querySelector('main');"
                             " return {sh: m.scrollHeight, ch: m.clientHeight}; })()")
        if fresh["sh"] <= fresh["ch"]:
            return fail(f"the shipped Board does not run past the fold: {fresh}")

        tail_probe = ("(() => { const g = document.getElementById('grid'), gs = g.gridstack;"
                      " const deep = gs.engine.getRow();"
                      " return {deep, rows: gs.getRow(), cell: gs.getCellHeight(),"
                      "  free: gs.isAreaEmpty(0, deep + 1, 1, 1),"
                      "  h: g.getBoundingClientRect().height}; })()")

        def tail_room(seconds=5):
            # The rect settles a frame or two after the row count does (the
            # grid animates its own height), so this waits for the painted
            # height rather than reading it on the tick the rows changed.
            return until(lambda: cdp.evaluate(tail_probe),
                         lambda t: t["h"] >= t["rows"] * t["cell"], seconds)

        # Leaving and re-entering edit mode on a page whose cell height does
        # not change is the case GridStack will not repaint on its own:
        # cellHeight() only recomputes the container when the height itself
        # moved, so the tail rows would exist to the arithmetic and nowhere on
        # the page.
        for _ in range(2):
            press_pencil(cdp)
        cycled = tail_room()
        if (not cycled or cycled["rows"] <= cycled["deep"]
                or cycled["h"] < cycled["rows"] * cycled["cell"]):
            return fail(f"re-entering edit mode left the long page without its tail: {cycled}")

        # A one-row panel is barely taller than the "x" itself, so its two
        # controls — remove, top-right, and GridStack's own resize handle,
        # bottom-right — land on the same few pixels unless the "x" steps
        # aside. Overlap is geometry, not something a text assertion or a
        # screenshot's byte count can see, so the two rectangles are compared.
        # GridStack hides a resize handle until the pointer is on the item
        # (ui-resizable-autohide), so an unhovered handle measures as nothing
        # and any overlap check against it would pass on air.
        band = cdp.evaluate(SHORT_ITEM_CENTER)
        if not band:
            return fail("no one-row panel on the Board to check its controls against")
        cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=band["x"], y=band["y"])
        corners = until(lambda: cdp.evaluate(SHORT_ITEM_CORNERS),
                        lambda c: c and c["handle"] and c["handle"]["r"] > c["handle"]["l"], 5)
        if not corners or not corners["handle"] or corners["handle"]["r"] <= corners["handle"]["l"]:
            return fail(f"a hovered one-row panel shows no resize handle in edit mode: {corners}")
        del_r, grip = corners["del"], corners["handle"]
        overlaps = (del_r["l"] < grip["r"] and grip["l"] < del_r["r"]
                    and del_r["t"] < grip["b"] and grip["t"] < del_r["b"])
        if overlaps:
            return fail(f"{corners['surface']} is one row tall and its × sits on its "
                        f"resize handle: × {del_r}, handle {grip}")
        trouble = corner_trouble(cdp.evaluate(CORNER_CONTROLS), editing=True)
        if trouble:
            return fail(f"in edit mode, {trouble}")
        # The window is resizable down to 480px, and a panel a third of a
        # 1000px window is narrower than the System heading and its chip: the
        # heading has to make room for the controls rather than run beneath.
        cdp.call("Emulation.setDeviceMetricsOverride", width=1000, height=700,
                 deviceScaleFactor=1, mobile=False)
        under = until(lambda: cdp.evaluate(HEADING_UNDER_CONTROLS), lambda u: u == [], 3)
        cdp.call("Emulation.clearDeviceMetricsOverride")
        if under != []:
            return fail(f"at 1000px a heading runs under its × or ?: {under}")

        # A text box is written from a control the page shows, not from a
        # double-click nothing advertises: the pencil has to be on screen in
        # edit mode and stand right of the words it edits.
        pen = cdp.evaluate(BAND_PEN)
        if not pen or pen["w"] <= 0 or pen["h"] <= 0:
            return fail(f"a text box shows no pencil in edit mode: {pen}")
        if pen["l"] < pen["wordsRight"]:
            return fail(f"the text box's pencil is not right of its words: {pen}")
        band_edit_shot = shot.with_name("cockpit-board-edit.png")
        band_edit_shot.write_bytes(
            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))

        # And the tail is usable, not just present: the "+" has to come up over
        # a cell below everything, which is the whole point of the room being
        # there — adding downwards, the way adding sideways already worked.
        cdp.evaluate("(() => { document.querySelector('main').scrollTop = 1e6; })()")
        below = until(lambda: cdp.evaluate(TAIL_CELL_CENTER), lambda r: r, 5)
        if not below:
            return fail("the row below the Board's deepest panel is off screen")
        cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=below["x"], y=below["y"])
        add_below = until(lambda: cdp.evaluate(ADD_BELOW_CELL), lambda r: r, 5)
        if not add_below or add_below["y"] < add_below["deep"]:
            return fail(f"no '+' over the empty row below the Board's panels: "
                        f"hovered {below}, got {add_below}")

        # Text boxes are one "Text box" entry, never one line per spare
        # heading, and picking it twice would make two boxes: this picks it
        # once and reads a fresh `text-…` surface off the grid and the save.
        texts_before = {k for k in cdp.evaluate(ITEM_RECTS) if k.startswith("text-")}
        add_btn = cdp.evaluate(ADD_BTN_CENTER)
        cdp.click(add_btn["x"], add_btn["y"])
        labels = until(lambda: cdp.evaluate(PICKER_ITEMS), lambda v: v, 5)
        if not labels or labels.count("Text box") != 1:
            return fail(f"the picker does not offer exactly one 'Text box': {labels}")
        if any(lbl.startswith(("text-", "band-")) for lbl in labels):
            return fail(f"the picker lists text boxes one by one again: {labels}")
        entry = until(lambda: cdp.evaluate(f"({PICK_ENTRY})('Text box')"), lambda r: r, 5)
        cdp.click(entry["x"], entry["y"])
        added = until(lambda: {k for k in cdp.evaluate(ITEM_RECTS) if k.startswith("text-")},
                      lambda s: len(s - texts_before) == 1, 5)
        if not added or len(added - texts_before) != 1:
            return fail(f"picking 'Text box' did not place one new text box: {added}")
        new_text = next(iter(added - texts_before))

        def _saved_text(frames):
            doc = frames[-1]["layout"] if frames else None
            page = next((p for p in (doc or {}).get("pages", []) if p.get("id") == "board"), None)
            return any(i.get("surface") == new_text for i in (page or {}).get("items", []))

        if not _saved_text(until(lambda: layout_frames, _saved_text, 5) or []):
            return fail(f"the new text box {new_text} never reached the gateway")
        try:
            layout_validate(layout_frames[-1]["layout"])
        except Exception as exc:
            return fail(f"adding a text box produced a layout validate() refuses: {exc}")
        # Its pencil opens its two lines as fields in the box itself, never
        # through prompt(); Enter writes both into the item and saves.
        cdp.evaluate(STUB_PROMPT)
        cdp.evaluate(f"document.querySelector('[data-surface=\"{new_text}\"] .edit-text')"
                     ".click(); null")
        field = until(lambda: cdp.evaluate(INLINE_FIELDS), lambda f: f["focused"], 3)
        if not field or field["n"] != 2 or not field["focused"]:
            return fail(f"the text box's pencil opened no title and sentence fields: {field}, "
                        f"prompt() called {cdp.evaluate('window.__prompted')}x")
        cdp.evaluate("(() => { const [t, s] = document.querySelectorAll('.edit-inline input');"
                     " t.value = 'Queued'; s.value = 'what waits on the owner'; })()")
        cdp.key("Enter", "Enter")
        written = until(
            lambda: cdp.evaluate(
                "(() => { const it = window.HaiLayout.pages.find(p => p.id === 'board')"
                f".items.find(i => i.surface === '{new_text}');"
                f" const el = document.querySelector('[data-surface=\"{new_text}\"]');"
                " return {title: it.title, subtitle: it.subtitle, text: el.textContent,"
                "  open: !!document.querySelector('.edit-inline')}; })()"),
            lambda w: w["title"] == "Queued" and not w["open"], 3)
        if (not written or written["open"] or written["subtitle"] != "what waits on the owner"
                or "Queued" not in written["text"]):
            return fail(f"Enter in the text box's fields did not write it: {written}")

        # Taken back off with its own "x", so the Fit leg below measures the
        # Board it was written against rather than one this leg made deeper.
        text_del = cdp.evaluate(
            f"(() => {{ const b = document.querySelector("
            f"'[data-surface=\"{new_text}\"] .edit-del');"
            " if (!b) return null; b.scrollIntoView({block: 'nearest'});"
            " const r = b.getBoundingClientRect();"
            " return {x: r.x + r.width / 2, y: r.y + r.height / 2}; })()")
        if not text_del:
            return fail(f"the new text box {new_text} shows no delete 'x' in edit mode")
        cdp.click(text_del["x"], text_del["y"])
        gone = until(lambda: cdp.evaluate(ITEM_RECTS), lambda r: new_text not in r, 5)
        if gone is None or new_text in gone:
            return fail(f"the new text box {new_text} did not come back off the Board: {gone}")
        cdp.evaluate("(() => { document.querySelector('main').scrollTop = 0; })()")

        board_deep = cdp.evaluate(
            "(() => { const p = window.HaiLayout.pages.find(p => p.id === 'board');"
            " return Math.max(...p.items.map(i => i.y + i.h)); })()")
        def head_btn(btn_id):
            return cdp.evaluate(
                f"(() => {{ const r = document.getElementById('{btn_id}')"
                ".getBoundingClientRect();"
                " return {x: r.x + r.width / 2, y: r.y + r.height / 2}; })()")

        cell_height = "(() => document.getElementById('grid').gridstack.getCellHeight())()"
        fit_btn = head_btn("edit-fit")
        cdp.click(fit_btn["x"], fit_btn["y"])
        fitted = until(
            lambda: cdp.evaluate("window.HaiLayout.pages.find(p => p.id === 'board').rows"),
            lambda v: bool(v), 5)
        if fitted != board_deep:
            return fail(f"the Board fitted to {fitted} rows, not the {board_deep} its "
                        f"deepest panel needs — panels below that are past the floor")
        # Every column lands on the floor, not just the deepest one: a panel
        # with nothing beneath it in its own columns grows down to the last row.
        short = cdp.evaluate(
            "(() => { const its = window.HaiLayout.pages.find(p => p.id === 'board').items;"
            " return its.filter(a => !its.some(o => o !== a && o.y >= a.y + a.h"
            " && o.x < a.x + a.w && a.x < o.x + o.w)).map(a => [a.surface, a.y + a.h]); })()")
        if not short or any(bottom != fitted for _, bottom in short):
            return fail(f"Fit left a column short of the floor at row {fitted}: {short}")

        def _saved_board_rows(frames):
            doc = frames[-1]["layout"] if frames else None
            page = next((p for p in (doc or {}).get("pages", []) if p.get("id") == "board"), None)
            return bool(page) and page.get("rows") == fitted

        until(lambda: layout_frames, _saved_board_rows, 5)
        fitted_doc = layout_frames[-1]["layout"] if layout_frames else None
        try:
            layout_validate(fitted_doc)
        except Exception as exc:
            return fail(f"fitting the Board produced a document validate() refuses: {exc}")
        # Fit is a one-time squeeze, not a ceiling: maxRow never comes back, so
        # a fitted page in edit mode still carries tail room below its deepest
        # panel — no separate control needed to get back to scrollable.
        fitted_cell = cdp.evaluate(cell_height)
        tail = tail_room()
        if tail["rows"] <= tail["deep"] or not tail["free"]:
            return fail(f"a fitted page in edit mode has no room below its panels: {tail}")
        if tail["h"] < tail["rows"] * fitted_cell:
            return fail(f"the grid does not stand as tall as the rows it counts: {tail}")
        # A text box is written from a control the page shows, not from a
        # double-click nothing advertises: the pencil has to be on screen in
        # edit mode and stand right of the words it edits.
        pen = cdp.evaluate(BAND_PEN)
        if not pen or pen["w"] <= 0 or pen["h"] <= 0:
            return fail(f"a text box shows no pencil in edit mode: {pen}")
        if pen["l"] < pen["wordsRight"]:
            return fail(f"the text box's pencil is not right of its words: {pen}")
        band_edit_shot = shot.with_name("cockpit-board-edit.png")
        band_edit_shot.write_bytes(
            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))

        # And the tail is usable, not just present: the fit's own squeeze
        # leaves the page exactly window-height, but the tail room past it
        # is what makes a fitted page scroll too, the same as a long one.
        scrolls = until(
            lambda: cdp.evaluate("(() => { const m = document.querySelector('main');"
                                 " return {sh: m.scrollHeight, ch: m.clientHeight}; })()"),
            lambda r: r["sh"] > r["ch"], 5)
        if not scrolls or scrolls["sh"] <= scrolls["ch"]:
            return fail(f"a fitted Board's tail room does not scroll: {scrolls}")
        # Entering edit mode on a page already fitted, with no refit of its
        # own to follow, has to bring the tail too: without it the owner
        # could not scroll until a page switch refit the grid.
        # The way out sits in the row, right left of the window menu: one click leaves.
        leave = cdp.evaluate("""(() => { const b = document.getElementById('edit-leave');
          const w = document.getElementById('head-win-wrap');
          if (!b || !b.checkVisibility()) return null;
          const r = b.getBoundingClientRect(), cx = r.x + r.width / 2, cy = r.y + r.height / 2;
          return {x: cx, y: cy, next: b.nextElementSibling === w,
                  hit: document.elementFromPoint(cx, cy)?.closest('#edit-leave') === b}; })()""")
        if not leave or not leave["next"] or not leave["hit"]:
            return fail(f"edit mode's own pencil is not right left of the window menu: {leave!r}")
        cdp.click(leave["x"], leave["y"])
        if until_none(lambda: cdp.evaluate(EDIT_STATE), 3) is not None:
            return fail("the pencil beside the window menu did not leave edit mode")
        cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=0, y=0)
        press_pencil(cdp)
        reentered = until(
            lambda: cdp.evaluate("(() => { const m = document.querySelector('main');"
                                 " return {edit: document.body.dataset.edit || null,"
                                 "  sh: m.scrollHeight, ch: m.clientHeight}; })()"),
            lambda r: r["edit"] and r["sh"] > r["ch"], 5)
        if not reentered or not reentered["edit"] or reentered["sh"] <= reentered["ch"]:
            return fail(f"re-entering edit mode on a fitted Board left nothing to scroll: "
                        f"{reentered}")
        cdp.key("6", "Digit6", text="6")
        until(lambda: cdp.evaluate(MODE_STATE), lambda st: st.get("mode") == "cockpit", 5)

        # edit.js's own buttons (.edit-only) join #head-controls on the left
        # of the window menu, so the pencil that left edit mode is still under the
        # pointer that entered it.
        edit_pos_now = press_pencil(cdp)
        if edit_pos_now != edit_pos:
            return fail(f"#head-edit moved in edit mode: {edit_pos} -> {edit_pos_now}")
        edit_off = cdp.evaluate(EDIT_STATE)
        if edit_off is not None:
            return fail(f"clicking #head-edit again did not clear body[data-edit]: {edit_off!r}")
        trouble = corner_trouble(cdp.evaluate(CORNER_CONTROLS), editing=False)
        if trouble:
            return fail(trouble)

        # Compose box: send a turn, the streamed reply renders as it arrives.
        # The fake gateway piggybacks the broken-page rewrite on this same
        # reply (PAGE_FORMAT.md), sent well after the valid page's round-trip
        # was already graded above.
        cdp.evaluate(send_expr("hello hai"))
        chatted = until(lambda: cdp.evaluate(SUMMARY),
                        lambda s: len(s["transcript"]) >= 2 and s["page"]["unknown"] >= 1
                        and s["transcript"][-2] == {"role": "user", "text": "hello hai"}
                        # The whole reply, not the first chunk: the bubble exists before the
                        # stream ends, and a grade taken then reads '' or 'hai says **hi'.
                        and s["transcript"][-1] == {"role": "assistant", "text": "hai says hi back."}, 10)
        if not chatted or len(chatted["transcript"]) < 2:
            return fail("compose send never rendered a reply", chatted)
        # The last two bubbles, not the first two: every voice leg above sends a
        # turn of its own now, so this exchange sits at the end of the transcript.
        if chatted["transcript"][-2] != {"role": "user", "text": "hello hai"}:
            return fail(f"user bubble wrong: {chatted['transcript'][-2]}")
        if chatted["transcript"][-1] != {"role": "assistant", "text": "hai says hi back."}:
            return fail(f"assistant bubble wrong: {chatted['transcript'][-1]}")
        bold = cdp.evaluate("[...document.querySelectorAll('#transcript .msg-assistant')].at(-1)"
                            "?.querySelector('strong')?.textContent")
        if bold != "hi back":
            return fail(f"the reply's Markdown was not drawn across its deltas: {bold!r}")
        # A reply not yet begun shows dots; one that ended empty does not.
        dots = cdp.evaluate("""(() => { const b = document.createElement('div');
          b.className = 'msg msg-assistant'; document.getElementById('transcript').append(b);
          const before = getComputedStyle(b, '::before').content;
          // Frozen one step in, the box is 1ch wide: the dots must stay on one line.
          const pin = document.createElement('style');
          pin.textContent = '#transcript .msg-assistant::before { animation-play-state: paused; animation-delay: -0.3s; }';
          document.head.append(pin); const tall = b.offsetHeight;
          b.textContent = 'x'; const line = b.offsetHeight; b.textContent = ''; pin.remove();
          b.classList.add('ended'); const after = getComputedStyle(b, '::before').content;
          b.remove(); return [before, after, tall <= line]; })()""")
        if dots != ['"..."', "none", True]:
            return fail(f"an empty reply bubble does not show its waiting dots: {dots}")
        # A list row's date: the clock alone today, "Yesterday" for yesterday, the year only
        # when it is not this one, nothing for a missing date.
        dates = cdp.evaluate("""import('./reader.js').then(({shortWhen}) => {
          const now = new Date(2026, 10, 3, 18, 0), at = (...a) => new Date(...a).toISOString();
          return [shortWhen(at(2026, 10, 3, 9, 5), now), shortWhen(at(2026, 10, 2, 23, 0), now),
                  shortWhen(at(2026, 9, 9, 9, 0), now), shortWhen(at(2025, 9, 9, 9, 0), now),
                  shortWhen("", now)]; })""")
        today = (dates or [""])[0].replace("AM", "").replace("PM", "")
        if not dates or len(dates) != 5 or "05" not in today or any(c.isalpha() for c in today) \
                or not dates[1].startswith("Yesterday ") or "2026" in dates[2] \
                or "2025" not in dates[3] or dates[4] != "":
            return fail(f"a list row's short date is wrong: {dates}")
        # The turn's tool call sits in the thread between the question and the answer.
        # What it said before the call, heard aloud, is a dim line just above the row.
        thread = until(lambda: cdp.evaluate(TALK_THREAD),
                       lambda t: len(t) >= 4 and t[-2].get("state") == "done", 5)
        if not thread or len(thread) < 4 or thread[-4].get("role") != "user" \
                or "hi back" not in thread[-3].get("said", "") \
                or thread[-1].get("role") != "assistant" or thread[-2].get("tool") != "research" \
                or "extended" not in thread[-2].get("args", "") \
                or thread[-2].get("state") != "done" or "Researching" not in thread[-2]["result"]:
            return fail(f"the turn's tool call is not drawn in the thread: {(thread or [])[-4:]}")
        # A tool called after the reply began moves the text before it, the model narrating
        # its step (state.py drop_narration), into a dim line above that row: heard aloud, so
        # shown, but the history keeps the answer only. An older talk's snapshot still cuts on `at`.
        cut = cdp.evaluate("""import('./compose.js').then((c) => {
          const shape = (nodes) => nodes.filter(n => !n.classList.contains('msg-actions')).map(n => n.classList.contains('msg-tool')
            ? 'tool:' + n.querySelector('.msg-tool-name').textContent
            : (getComputedStyle(n).display === 'none' ? 'hidden:' : n.classList.contains('msg-said') ? 'said:' : 'text:') + n.textContent);
          const t = document.getElementById('transcript'), before = t.children.length;
          c.addBubble('cut-live', 'assistant', ''); c.talkReplyOpened('cut-live');
          c.appendBubble('cut-live', 'Let me look.'); const cuts = [c.toolCallStarted('cut-t1', 'today')];
          c.toolCallDone('cut-t1', 'ok'); cuts.push(c.toolCallStarted('cut-t0', 'today'));
          c.toolCallDone('cut-t0', 'ok'); c.appendBubble('cut-live', ' Found it.');
          cuts.push(c.toolCallStarted('cut-t2', 'today')); c.toolCallDone('cut-t2', 'ok');
          c.appendBubble('cut-live', 'Done.'); c.talkReplyClosed('cut-live'); c.msgNodes.get('cut-live').classList.add('ended');
          const added = [...t.children].slice(before), live = shape(added);
          added.forEach(n => n.remove());
          const box = document.createElement('div'); t.append(box);
          c.drawThread(box, [{id: 'cut-snap', role: 'assistant', content: 'Let me look. Found it.',
            tools: [{id: 'a', name: 'thinking', kind: 'thinking', args: '', result: 'hm', at: 0},
                    {id: 'b', name: 'today', args: '{}', result: 'ok', at: 12, said: 'Checking.'}]}]);
          const snap = shape([...box.children]); box.remove();
          return {live, snap, said: c.saidSoFar('cut-live'), cuts}; })""")
        # `cuts`: app.js clears the dock's line only on a call that cut narration out.
        if cut != {"live": ["said:Let me look.", "tool:today", "tool:today", "said:Found it.",
                            "tool:today", "text:Done."],
                   "snap": ["tool:thinking", "text:Let me look.", "said:Checking.", "tool:today",
                            "text:Found it."],
                   "said": "Done.", "cuts": [True, False, True]}:
            return fail(f"a tool called mid-reply keeps the narration before it: {cut}")
        # Text boxes wrap, so none may scroll sideways: at WebKit's fractional zooms a rounded
        # pixel drew a horizontal bar on the compose field.
        sideways = cdp.evaluate("""[...document.querySelectorAll('textarea')]
          .map(t => [t.id, getComputedStyle(t).overflowX])""")
        if not sideways or any(x != "hidden" for _, x in sideways):
            return fail(f"a text box can scroll sideways: {sideways}")
        page_problems = check_page_broken(chatted)
        if page_problems:
            return fail("; ".join(page_problems), chatted["page"])

        # An existing engine config's missing keys are ticks on the card: the
        # button stays off until one is ticked, and sends exactly the ticked ids.
        ticks = cdp.evaluate(
            "[...document.querySelectorAll('#setup .setup-option b')].map(b => b.textContent)")
        if ticks != ["require_auth", "sandboxed"]:
            return fail(f"the engine config's keys are not offered as ticks: {ticks}")
        if not cdp.evaluate("document.querySelector('#setup .setup-add').disabled"):
            return fail("Add ticked is live with nothing ticked")
        cdp.evaluate("document.querySelectorAll('#setup .setup-option input')[1].click()")
        cdp.evaluate("document.querySelector('#setup .setup-add').click()")
        note = until(lambda: cdp.evaluate(
            "[...document.querySelectorAll('#setup .setup-note')].map(p => p.textContent)"),
            lambda v: isinstance(v, list) and any(t.startswith("added") for t in v), 5)
        if [f.get("keys") for f in setup_apply_frames] != [["sandboxed"]]:
            return fail(f"Add ticked sent the wrong keys: {setup_apply_frames}")
        if not note or "added sandboxed · gateway restarting" not in note:
            return fail(f"the card did not say what was added: {note}")
        if cdp.evaluate("[...document.querySelectorAll('#setup .setup-option input')]"
                        ".some(i => i.checked)"):
            return fail("a key that was added is still drawn ticked")
        print("ok setup     a ticked engine key sent alone, and the card said so", flush=True)
        # New addons: the step lists only the unaddressed ones with their switch pre-set, a flip sends
        # the Marketplace's own change, a refusal is said on the card, and "Keep as is" dismisses both.
        SETUP_VIEW["steps"].insert(-1, ADDONS_STEP)
        cdp.evaluate("document.querySelector('#setup .setup-again').click()")
        until(lambda: cdp.evaluate("document.querySelectorAll('#setup .setup-addon').length"), bool, 5)
        rows = cdp.evaluate("[...document.querySelectorAll('#setup .setup-addon')].map(r => "
                            "[r.dataset.addon, r.querySelector('b').textContent, r.querySelector('input').checked,"
                            " r.querySelector('i').textContent])")
        if rows != [["alpha", "Alpha notes", False, "Keeps short notes next to your day."],
                    ["beta", "Beta radar", True, "Watches a feed for you."]]:
            return fail(f"the new-addons step is not listed with its switches: {rows}")
        # A list longer than the screen scrolls on its own and "Keep as is" stays clickable under it
        # (it once sat at the bottom of the scrolled list, out of view until scrolled to).
        keep_hit = cdp.evaluate(
            "(() => { const list = document.querySelector('#setup .setup-addons');"
            " for (let i = 0; i < 30; i++) { const c = list.lastElementChild.cloneNode(true);"
            " c.classList.add('gate-filler'); list.append(c); }"
            " const keep = document.querySelector('#setup .setup-addons + .setup-save');"
            " const r = keep && keep.getBoundingClientRect();"
            " const hit = r && document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === keep;"
            " return [hit, list.scrollHeight > list.clientHeight]; })()")
        shot.with_name("cockpit-setup-addons-long.png").write_bytes(
            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        cdp.evaluate("document.querySelectorAll('#setup .gate-filler').forEach(c => c.remove())")
        if keep_hit != [True, True]:
            return fail(f"Keep as is is not clickable under a long new-addons list (hit, scrolls): {keep_hit}")
        shot.with_name("cockpit-setup-addons.png").write_bytes(
            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        cdp.evaluate("document.querySelector('#setup .setup-addon[data-addon=alpha] input').click()")
        said = until(lambda: cdp.evaluate(
            "[...document.querySelectorAll('#setup .setup-note')].map(p => p.textContent)"),
            lambda v: isinstance(v, list) and any("no addon.toml" in t for t in v), 5)
        if addons_change_frames != [{"type": "addons.change", "action": "enable", "ids": ["alpha"]}] or not said:
            return fail(f"a switch on the new-addons step went wrong: {addons_change_frames} {said}")
        del addons_change_frames[:]
        until(lambda: cdp.evaluate("document.querySelector('#setup .setup-addon input').disabled"),
              lambda v: v is False, 5)
        cdp.evaluate("document.querySelector('#setup .setup-addons + .setup-save').click()")
        asked = until(lambda: list(addons_change_frames), bool, 5)
        if asked != [{"type": "addons.change", "action": "dismiss", "ids": ["alpha", "beta"]}]:
            return fail(f"Keep as is did not dismiss every listed addon: {asked}")
        print("ok setup     new addons listed with their switches, a switch and Keep as is sent", flush=True)
        # The Marketplace: three tabs, cards with a picture or the initial letter, a new mark on the
        # unaddressed addons only.
        home_page = cdp.evaluate("document.querySelector('#modes button.active')?.dataset.mode")
        cdp.evaluate("window.haiPanels.open('marketplace')")
        marks = until(lambda: cdp.evaluate(
            "[...document.querySelectorAll('#market-addons .market-card')].map(r => "
            "[r.dataset.card, !!r.querySelector('.market-new')])"),
            lambda v: isinstance(v, list) and len(v) == 3, 5)
        if marks != [["alpha", True], ["beta", True], ["gamma", False]]:
            return fail(f"the Marketplace did not mark the new addons: {marks}")
        tabs = cdp.evaluate("[...document.querySelectorAll('#market-tabs .reader-tab')].map(b => b.textContent)")
        if tabs != ["Addons", "Companions", "Blueprint"]:
            return fail(f"the Marketplace tabs are not Addons, Companions, Blueprint: {tabs}")
        pictures = until(lambda: cdp.evaluate(
            "(() => { const c = (id) => document.querySelector(`#market-addons [data-card=${id}]`);"
            " const i = c('alpha').querySelector('img');"
            " return {alpha: i ? i.naturalWidth : -1, gamma: c('gamma').querySelector('.market-shot.none .market-letter')?.textContent,"
            " none: !c('gamma').querySelector('img')}; })()"),
            lambda v: v.get("alpha", 0) > 0, 5)
        # A card shows the addon's illustration (32 wide here) over its screenshot (64), or its letter without either.
        if pictures != {"alpha": 32, "gamma": "G", "none": True}:
            return fail(f"a card's picture or its initial-letter placeholder is wrong: {pictures}")
        # Every addon is supported, so only the exception carries a badge; the switch is a real switch on the card's own
        # top right corner, over the picture (12px in from the card's 1px border), and the card has no footer.
        badges = cdp.evaluate(
            "(() => { const p = document.getElementById('market-addons'), c = p.querySelector('[data-card=beta]');"
            " const t = c.querySelector('.market-tier'), w = c.querySelector('.market-head .market-switch');"
            " return {supported: /supported/i.test(p.textContent), tier: t?.textContent, why: t?.title,"
            " others: p.querySelectorAll('.market-tier').length, role: w?.getAttribute('role'),"
            " checked: w?.getAttribute('aria-checked'), name: w?.getAttribute('aria-label'),"
            " words: c.querySelector('.market-state')?.textContent || '', foot: !!c.querySelector('.market-foot'),"
            " right: Math.round(c.getBoundingClientRect().right - w.getBoundingClientRect().right),"
            " top: Math.round(w.getBoundingClientRect().top - c.getBoundingClientRect().top),"
            " over: w.getBoundingClientRect().bottom <= c.querySelector('.market-shot').getBoundingClientRect().bottom}; })()")
        if badges != {"supported": False, "tier": "Community", "why": f"Made by its community: {NAME} does not maintain it",
                      "others": 1, "role": "switch", "checked": "true", "name": "Beta radar on this box", "words": "",
                      "foot": False, "right": 13, "top": 13, "over": True}:
            return fail(f"the addon cards' badges or switch are wrong: {badges}")
        # How far along each addon is: a coloured chip beside the name, none for a row the catalogue left unrated.
        stability = cdp.evaluate(
            "Object.fromEntries(['alpha', 'beta', 'gamma'].map(id => { const t = document.querySelector("
            "`#market-addons [data-card=${id}] .market-stability`); return [id, t ? `${t.textContent} ${t.className}` : null]; }))")
        if stability != {"alpha": "Experimental chip bad market-stability", "beta": "Stable chip ok market-stability", "gamma": None}:
            return fail(f"the addon cards' stability chips are wrong: {stability}")
        # An addon with a catalogue warning shows it on its card while it is on, and only then.
        warns = cdp.evaluate(
            "Object.fromEntries(['alpha', 'beta'].map(id => [id, document.querySelector("
            "`#market-addons [data-card=${id}] .market-warn`)?.textContent || null]))")
        if warns != {"alpha": None, "beta": "Beta radar reads feeds as you."}:
            return fail(f"the addon cards' warnings are wrong: {warns}")
        # An addon whose apps are not on the box says their size before the press (the Voice engines, 1.7 GB).
        size = cdp.evaluate("document.querySelector('#market-addons [data-card=gamma] .market-body > .market-state')?.textContent")
        if size != "Downloads 1.7 GB when switched on":
            return fail(f"an addon that needs a download does not say its size under its text: {size!r}")
        market_shot = shot.with_name("cockpit-market-addons.png")
        market_shot.write_bytes(base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        # A long description stops at five lines on its card (a throwaway copy, so the real card is untouched).
        lines = cdp.evaluate(
            "(() => { const d = document.querySelector('#market-addons [data-card=beta] .market-desc').cloneNode(true);"
            " document.querySelector('#market-addons [data-card=beta] .market-body').append(d);"
            " d.textContent = 'x'; const one = d.clientHeight;"
            " d.textContent = 'word '.repeat(400); const many = d.clientHeight; d.remove();"
            " return one ? Math.round(many / one) : 0; })()")
        if lines != 5:
            return fail(f"a long card description shows {lines} lines, not five")
        cdp.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=False)
        until(lambda: cdp.evaluate(
            "(() => { const g = document.querySelector('#market-addons .market-grid');"
            " return g ? getComputedStyle(g).gridTemplateColumns.split(' ').length : 0; })()"),
            lambda v: v == 1, 5)
        # What sticks out, by name, so a red says where to look; polled, as the page behind the
        # dialog reflows a beat after the grid does.
        wide = until(lambda: cdp.evaluate(
            "document.documentElement.scrollWidth > innerWidth && [...document.querySelectorAll('body *')]"
            ".filter((e) => e.checkVisibility() && e.getBoundingClientRect().right > innerWidth + 0.5"
            " && !e.closest('.panel-body, .market-grid'))"
            ".map((e) => `${e.id || e.className || e.tagName}:${Math.round(e.getBoundingClientRect().right)}`).slice(0, 12)"), lambda v: not v, 5)
        shot.with_name("cockpit-market-phone.png").write_bytes(
            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        cdp.call("Emulation.clearDeviceMetricsOverride")
        if wide:
            return fail(f"the Marketplace scrolls the page sideways at phone width: {wide}")
        # Companions: one card per app of the setup check, its icon from the box's own route, its version at
        # the card's top right and one action (no ticks, no Save: those stay on the setup card).
        APP_ROWS[:] = [
            {"id": "obsidian", "label": "Obsidian", "version": "1.9.10", "why": "The vault editor", "chosen": False,
             "installed": False, "outdated": False, "needs_sudo": False, "image": "/companion-images/obsidian.png",
             "docs": "https://example.invalid/obsidian/docs"},
            {"id": "omp", "label": "oh-my-pi", "version": "18.18.1", "why": "The coding agent", "chosen": True,
             "installed": True, "outdated": True, "needs_sudo": False, "image": None},
            {"id": "anneal", "label": "anneal-memory", "version": "0.4.0", "why": "Memory for agents", "chosen": True,
             "installed": True, "outdated": False, "needs_sudo": False, "image": None, "section": "ai"},
            {"id": "voice", "label": "Voice", "version": "1.7 GB", "why": "Speech in and out", "chosen": True,
             "installed": False, "outdated": False, "needs_sudo": False, "image": None, "addon": "gamma"},
            {"id": "actual", "label": "Actual Budget", "version": "26.11.0", "why": "Budget app", "chosen": False,
             "installed": False, "outdated": False, "needs_sudo": False, "image": None, "addon": "money"}]
        APP_RUN.update(queue=[], step=0, state="idle", error=None, hold=False, failed={})
        APP_FAILS.clear()
        del APP_INSTALLS[:]
        companions = {**SETUP_VIEW, "steps": [*SETUP_VIEW["steps"], apps_step()]}
        send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "setup.read",
                   "value": companions}).encode(), mask=False)
        cdp.evaluate("document.querySelector('#market-tabs [data-tab=companions]').click()")
        companion = until(lambda: cdp.evaluate(
            "(() => { const c = document.querySelector('#market-companions [data-card=obsidian]');"
            " const p = document.getElementById('market-companions');"
            " return c ? {w: c.querySelector('img')?.naturalWidth, tick: !!p.querySelector('input[data-companion]'),"
            " save: !!p.querySelector('.market-save'), action: c.querySelector('.market-install')?.textContent,"
            " update: p.querySelector('[data-card=omp] .market-install')?.textContent,"
            " icon: Math.round(c.querySelector('.market-shot').getBoundingClientRect().width)} : null; })()"),
            lambda v: bool(v) and v.get("w", 0) > 0, 5)
        # The AI apps sit apart, under their own heading below the others; an app an addon installs has no card.
        groups = cdp.evaluate(
            "(() => { const p = document.getElementById('market-companions');"
            " return [...p.children].map((e) => e.classList.contains('market-group') ? 'h:' + e.textContent"
            " : [...e.querySelectorAll('[data-card]')].map((c) => c.dataset.card).join(',')); })()")
        if groups != ["obsidian,omp,voice,actual", "h:AI apps and models", "anneal"]:
            return fail(f"the Companions tab does not keep the AI apps apart, or hides an addon's app: {groups}")
        # An addon-bound app says which addon brings it (the name from the addons rows, the id when none has it);
        # an app with no addon says nothing.
        tags = cdp.evaluate(
            "Object.fromEntries(['obsidian', 'voice', 'actual'].map((id) => [id, document.querySelector("
            "`#market-companions [data-card=${id}] .market-with`)?.textContent || null]))")
        if tags != {"obsidian": None, "voice": "Comes with Gamma desk", "actual": "Comes with money"}:
            return fail(f"the Companions tab's addon tags are wrong: {tags}")
        # An app's picture is its icon, drawn at icon size, not as a card-wide banner.
        if companion != {"w": 64, "tick": False, "save": False, "action": "Install", "update": "Update to 18.18.1", "icon": 40}:
            return fail(f"the Companions tab did not draw the app's card with its one action: {companion}")
        # The version box ends at the card's top right (inside its padding), clear of the name.
        corner = cdp.evaluate(
            "(() => { const c = document.querySelector('#market-companions [data-card=obsidian]');"
            " const v = c.querySelector('.market-version'), n = c.querySelector('.market-name');"
            " const r = (e) => e.getBoundingClientRect();"
            " return {text: v?.textContent, right: Math.round(r(c).right - r(v).right), top: Math.round(r(v).top - r(c).top),"
            " clear: r(n).right <= r(v).left}; })()")
        if corner.get("text") != "1.9.10" or not 0 <= corner["right"] <= 16 or not 0 <= corner["top"] <= 16 \
                or not corner["clear"]:
            return fail(f"the companion's version is not at its card's top right: {corner}")
        # No details view for a companion: the card's stops are the project's own docs (a browser tab, at the
        # foot's left) then its action (at the right), on one line, and a row without docs has no link.
        stops = cdp.evaluate(
            "(() => { const c = (id) => document.querySelector(`#market-companions [data-card=${id}]`);"
            " const d = c('obsidian').querySelector('.market-docs'), i = c('obsidian').querySelector('.market-install');"
            " const m = (e) => { const r = e.getBoundingClientRect(); return (r.top + r.bottom) / 2; };"
            " return {opener: !!document.querySelector('#market-companions .market-open, #market-companions .market-back'),"
            " stops: [...c('obsidian').querySelectorAll('a[href], button, input, select, [tabindex]')].map(e => e.className),"
            " href: d?.getAttribute('href'), target: d?.target, rel: d?.rel, name: d?.getAttribute('aria-label'),"
            " row: !!d && Math.abs(m(d) - m(i)) < 2 && d.getClientRects().length === 1,"
            " sides: !!d && d.getBoundingClientRect().right < i.getBoundingClientRect().left"
            " && c('obsidian').getBoundingClientRect().right - i.getBoundingClientRect().right < 20,"
            " none: !c('omp').querySelector('.market-docs')}; })()")
        if stops != {"opener": False, "stops": ["market-docs", "market-install"], "sides": True,
                      "href": "https://example.invalid/obsidian/docs", "target": "_blank", "rel": "noopener noreferrer",
                      "name": "Obsidian documentation (opens in browser)", "row": True, "none": True}:
            return fail(f"a companion card is not its action and its docs link: {stops}")
        # Focus on the docs link draws the whole card: its own edge and ring change, not only the link's.
        drawn = "(() => { const s = getComputedStyle(document.querySelector('#market-companions [data-card=obsidian]'));" \
                " return s.borderTopColor + ' ' + s.boxShadow; })()"
        rest = cdp.evaluate(drawn)
        # Reached with Shift+Tab from the card's action, as a keyboard user would: a script's focus() is
        # :focus-visible only when the last input was a key, which hangs on the checks run before.
        cdp.evaluate("document.querySelector('#market-companions [data-card=obsidian] .market-install').focus()")
        for kind in ("rawKeyDown", "keyUp"):
            cdp.call("Input.dispatchKeyEvent", type=kind, key="Tab", code="Tab", windowsVirtualKeyCode=9, modifiers=8)
        on_docs = cdp.evaluate("document.activeElement?.classList.contains('market-docs')")
        focused = until(lambda: cdp.evaluate(drawn), lambda v: v != rest, 2)
        if not on_docs:
            return fail("Shift+Tab from a companion card's action did not reach its docs link")
        cdp.evaluate("document.activeElement.blur()")
        if focused == rest or "none" in (focused or "none"):
            return fail(f"focus on a card's docs link did not draw the card: {rest!r} then {focused!r}")
        shot.with_name("cockpit-market-companions.png").write_bytes(
            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        for mode in ("light", "dark"):
            cdp.evaluate(look_js(f"{THEME_IDS[-1]}-{mode}"))
            time.sleep(0.3)
            shot.with_name(f"cockpit-market-companions-tag-{mode}.png").write_bytes(
                base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        cdp.evaluate(look_js(LOOKS[-1]))
        # Install: the press sends companions.install, the card shows the download with its size, then Installed
        # once the run ends and the check is read again. No terminal opens.
        cdp.evaluate("document.querySelector('#market-companions [data-card=obsidian] .market-install').click()")
        loading = until(lambda: cdp.evaluate(
            "document.querySelector('#market-companions [data-card=obsidian] .market-progress')?.textContent || ''"),
            lambda v: "Downloading" in v and "of 88 MB" in v, 8)
        installed = until(lambda: cdp.evaluate(
            "document.querySelector('#market-companions [data-card=obsidian] .market-installed')?.textContent || ''"),
            lambda v: v == "Installed", 20)
        if APP_INSTALLS != [{"type": "companions.install", "id": "obsidian", "update": False}] \
                or "Downloading" not in (loading or "") or installed != "Installed":
            return fail(f"Install did not show its progress and then Installed: {APP_INSTALLS} {loading!r} {installed!r}")
        # Update on an outdated app sends update: true and ends Installed too.
        cdp.evaluate("document.querySelector('#market-companions [data-card=omp] .market-install').click()")
        updated = until(lambda: cdp.evaluate(
            "document.querySelector('#market-companions [data-card=omp] .market-installed')?.textContent || ''"),
            lambda v: v == "Installed", 20)
        if APP_INSTALLS[1:] != [{"type": "companions.install", "id": "omp", "update": True}] or updated != "Installed":
            return fail(f"Update did not send update: true or did not end Installed: {APP_INSTALLS} {updated!r}")
        # Two queued, the first fails and the second succeeds: the failure lands on the first card only (the
        # gateway's `failed` record, not the app that ran last), in plain words, its Log on the same line.
        APP_ROWS[0].update(installed=False)
        APP_ROWS[1].update(outdated=True)
        APP_FAILS["obsidian"] = "download failed: https://example.invalid/obsidian.AppImage"
        send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "setup.read",
                   "value": {**SETUP_VIEW, "steps": [*SETUP_VIEW["steps"], apps_step()]}}).encode(), mask=False)
        until(lambda: cdp.evaluate("!!document.querySelector('#market-companions [data-card=omp] .market-install')"), bool, 5)
        cdp.evaluate("document.querySelector('#market-companions [data-card=obsidian] .market-install').click()")
        cdp.evaluate("document.querySelector('#market-companions [data-card=omp] .market-install').click()")
        cards = "(() => { const c = (id) => document.querySelector(`#market-companions [data-card=${id}]`);" \
                " const e = c('obsidian').querySelector('.market-error'), l = e?.querySelector('.market-log');" \
                " return {obsidian: e?.querySelector('span')?.textContent, log: !!l && Math.abs(l.getBoundingClientRect().top" \
                " - [...e.querySelector('span').getClientRects()].pop().top) < 8, again: c('obsidian').querySelector('.market-install')?.textContent," \
                " omp: c('omp').querySelector('.market-installed')?.textContent || '', ompError: !!c('omp').querySelector('.market-error')}; })()"
        ended = until(lambda: cdp.evaluate(cards), lambda v: bool(v.get("obsidian")) and v.get("omp") == "Installed", 30)
        if ended != {"obsidian": "The install did not finish: download failed.", "log": True, "again": "Try again",
                     "omp": "Installed", "ompError": False}:
            return fail(f"a failed install did not land on its own card in plain words: {ended} {APP_RUN}")
        APP_ROWS[:] = []
        APP_RUN.update(queue=[], step=0, state="idle", error=None, failed={})
        # Details and the switch: pressing a card opens its details (and not a switch), the details carry the
        # description, what it adds, what it needs, the default and the addon's own page read in place (asked for
        # once, never opening the reader); flipping the switch keeps the Marketplace open, the card says installing then done, and the
        # restart control shows with the gateway's name.
        cdp.evaluate("document.querySelector('#market-tabs [data-tab=addons]').click()")
        # An app an addon brings (the Voice engines) has no Companions card: its download shows on the addon's
        # own card, a bar while the companions run holds it, then its failure with the Log.
        gamma = next(r for r in ADDON_ROWS if r["id"] == "gamma")
        gamma["missing_apps"] = ["voice"]
        APP_RUN.update(queue=[("voice", False)], step=1, state="running", error=None, hold=True, failed={})
        send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "addons.read", "value": {
            "addons": current_rows(), "run": {"addons": {"state": "idle", "error": None},
                                              "companions": app_run_value()}}}).encode(), mask=False)
        bar = "(() => { const c = document.querySelector('#market-addons [data-card=gamma]');" \
              " const b = c?.querySelector('.market-body > .market-progress'), e = c?.querySelector('.market-error');" \
              " return {bar: b?.querySelector('[role=progressbar]')?.getAttribute('aria-label') || null," \
              " words: b?.textContent || null, error: e?.querySelector('span')?.textContent || null," \
              " log: !!e?.querySelector('.market-log')}; })()"
        pulling = until(lambda: cdp.evaluate(bar), lambda v: bool(v["bar"]), 5)
        if pulling != {"bar": "Gamma desk: Downloading", "words": "Downloading39 of 88 MB", "error": None, "log": False}:
            return fail(f"an addon's own app download does not show on the addon's card: {pulling}")
        APP_RUN.update(queue=[], step=0, state="failed", error="companions.sh --only voice exited 1",
                       hold=False, failed={"voice": "companions.sh --only voice exited 1"})
        send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "addons.read", "value": {
            "addons": current_rows(), "run": {"addons": {"state": "idle", "error": None},
                                              "companions": app_run_value()}}}).encode(), mask=False)
        broke = until(lambda: cdp.evaluate(bar), lambda v: bool(v["error"]), 5)
        if broke != {"bar": None, "words": None, "error": "The download did not finish.", "log": True}:
            return fail(f"an addon's own app that failed to download does not say so on the addon's card: {broke}")
        del gamma["missing_apps"]
        APP_RUN.update(queue=[], step=0, state="idle", error=None, hold=False, failed={})
        send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "addons.read", "value": {
            "addons": current_rows(), "run": {"addons": {"state": "idle", "error": None},
                                              "companions": app_run_value()}}}).encode(), mask=False)
        cdp.evaluate("window.__terminals = []; window.__realTerm = window.startTerminal;"
                     " window.startTerminal = (k) => window.__terminals.push(k); 0")
        cdp.evaluate("document.querySelector('#market-addons [data-card=beta] .market-desc').click()")
        details = until(lambda: cdp.evaluate(
            "(() => { const d = document.querySelector('#market-addons .market-detail');"
            " return d ? {text: d.textContent, back: !!d.querySelector('.market-back'),"
            " page: d.querySelector('.market-page')?.textContent || '', reader: document.getElementById('reader').open, grid: !!document.querySelector('#market-addons .market-grid'),"
            " focus: document.activeElement?.className, picture: d.querySelector('.market-shot img')?.naturalWidth} : null; })()"),
            lambda v: bool(v) and "Beta radar page says" in v["page"] and v["picture"], 5)
        wanted = ("Watches a feed for you.", "panels: radar", "jobs: radar-scan", "services: hai-radar.service",
                  "engine tools: radar_search", "addons: alpha", "In a fresh installOn", "Community")
        # The details show the screenshot (64 wide), not the card's illustration, and the opened addon's own page.
        if not details or not all(w in details["text"] for w in wanted) or not details["back"] or details["picture"] != 64 \
                or details["reader"] or details["grid"] or "market-back" not in (details["focus"] or "") \
                or DOC_ASKS != [{"type": "addons.doc", "id": "beta"}]:
            return fail(f"the details view is incomplete, its page not read in place, or not focused: {details} {DOC_ASKS}")
        # The head is "‹ All" at the left and the switch at the right; the name heads the text column, beside the
        # picture and above the addon's page, and only once (the page's own title is dropped). The picture is shown
        # whole (its box takes the picture's own shape), and a click opens it over the whole window, a second click shrinks it.
        head = cdp.evaluate(
            "(() => { const d = document.querySelector('#market-addons .market-detail'), h = d.querySelector('.market-head');"
            " const r = (e) => e.getBoundingClientRect(), s = h.querySelector('.market-switch'), n = d.querySelector('.market-name');"
            " const pad = parseFloat(getComputedStyle(h).paddingRight) || 0, p = d.querySelector('.market-page');"
            " const g = document.createRange(); g.selectNodeContents(n); const text = g.getBoundingClientRect();"
            " return {switch_right: Math.round(r(h).right - pad - r(s).right), name_in_head: h.contains(n),"
            " beside: r(n).left >= r(d.querySelector('.market-side')).right, above: r(n).bottom <= r(p).top + 1,"
            " left: Math.abs(r(n).left - r(p).left) < 2,"
            " once: [...d.querySelectorAll('h2, h3, h4')].filter((e) => e.textContent.trim() === 'Beta radar').length,"
            " badges_by_name: [...d.querySelectorAll('.market-title > .chip')].every((c, k, all) =>"
            " r(c).left - (k ? r(all[k - 1]) : text).right < 16) && !!d.querySelector('.market-title > .chip')}; })()")
        if head != {"switch_right": 0, "name_in_head": False, "beside": True, "above": True, "left": True, "once": 1,
                    "badges_by_name": True}:
            return fail(f"the details' switch is not at the head's right, or the name and its badges are not above the text beside the picture: {head}")
        shape = "(() => { const b = document.querySelector('#market-addons .market-detail .market-shot'), i = b.querySelector('img');" \
                " const r = b.getBoundingClientRect(), q = i.getBoundingClientRect();" \
                " const k = Math.min(q.width / i.naturalWidth, q.height / i.naturalHeight), fit = getComputedStyle(i).objectFit, at = getComputedStyle(i).objectPosition;" \
                " return {zoomed: b.classList.contains('zoomed'), expanded: b.getAttribute('aria-expanded')," \
                " whole: fit === 'contain' || Math.abs(q.width / q.height - i.naturalWidth / i.naturalHeight) < 0.02," \
                " fills: Math.round(100 * Math.max(i.naturalWidth * k / (innerWidth - 48), i.naturalHeight * k / (innerHeight - 48)))," \
                " centred: at === '50% 50%', w: Math.round(r.width), h: Math.round(r.height), vw: innerWidth, vh: innerHeight}; })()"
        small = cdp.evaluate(shape)
        cdp.evaluate("document.querySelector('#market-addons .market-detail .market-shot').click()")
        big = until(lambda: cdp.evaluate(shape), lambda v: v["zoomed"], 3)
        shot.with_name("cockpit-market-zoomed.png").write_bytes(
            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        cdp.evaluate("document.querySelector('#market-addons .market-detail .market-shot').click()")
        back_small = until(lambda: cdp.evaluate(shape), lambda v: not v["zoomed"], 3)
        if small["zoomed"] or not small["whole"] or small["expanded"] != "false" \
                or not big["zoomed"] or big["expanded"] != "true" or not big["whole"] \
                or big["w"] != big["vw"] or big["h"] != big["vh"] or big["fills"] != 100 or not big["centred"] \
                or back_small["zoomed"] or (back_small["w"], back_small["h"]) != (small["w"], small["h"]):
            return fail(f"the details' picture is cropped or does not open full size and back: {small} {big} {back_small}")
        for tab_width in (1400, 390):
            cdp.call("Emulation.setDeviceMetricsOverride", width=tab_width, height=900, deviceScaleFactor=1, mobile=False)
            time.sleep(0.5)
            if cdp.evaluate("document.documentElement.scrollWidth > innerWidth"):
                return fail(f"the details view scrolls sideways at {tab_width} px")
            for theme in MARKET_LOOKS:
                cdp.evaluate(look_js(theme))
                time.sleep(0.3)
                shot.with_name(f"cockpit-market-details-{theme}-{tab_width}.png").write_bytes(
                    base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
            cdp.call("Emulation.clearDeviceMetricsOverride")
        # Beta is on: its switch turns it off from the details view; the Marketplace stays open and the
        # state shows installing, then done. No terminal is started and the dialog is not closed.
        STACK_RESTARTING[:] = ["hai-gateway"]
        # A stale gateway alone (git_sync held its restart back) is not this page's business: no control yet.
        cdp.evaluate("document.dispatchEvent(new CustomEvent('pronis:stack', {detail: {restarting: ['hai-gateway'], cuts: []}}))")
        time.sleep(0.3)
        if not cdp.evaluate("document.getElementById('market-restart').hidden"):
            return fail("the restart control showed before any switch here needed it")
        del RUN_ASKS[:], addons_change_frames[:]
        # The press moves the knob at once (aria-checked flips on the pressed switch itself).
        flipped = cdp.evaluate("(() => { const b = document.querySelector('#market-addons .market-detail .market-switch');"
                               " const was = b.getAttribute('aria-checked'); b.click(); return [b.getAttribute('role'), was,"
                               " b.getAttribute('aria-checked')]; })()")
        if flipped != ["switch", "true", "false"]:
            return fail(f"the details switch is not a switch that flips on its press: {flipped}")
        running = until(lambda: cdp.evaluate(
            "document.getElementById('market-run').textContent"), lambda v: "installing" in v, 5)
        if "installing" not in (running or ""):
            return fail(f"switching an addon did not show the run: {running!r}")
        done = until(lambda: cdp.evaluate(
            "(() => { const d = document.querySelector('#market-addons .market-detail');"
            " return {run: document.getElementById('market-run').textContent,"
            " on: d && d.querySelector('.market-switch').getAttribute('aria-checked'),"
            " restart: document.querySelector('#market-restart:not([hidden])')?.textContent || ''}; })()"),
            lambda v: "done" in v["run"] and "Beta radar needs an engine restart" in v["restart"], 8)
        still_open = cdp.evaluate("window.haiPanels.isOpen('marketplace')")
        terminals = cdp.evaluate("window.__terminals")
        if not done or "done" not in done["run"] or "Beta radar needs" not in done["restart"] or done["on"] != "false" or not still_open or terminals != [] \
                or addons_change_frames != [{"type": "addons.change", "action": "disable", "ids": ["beta"]}]:
            return fail(f"the switch did not keep the Marketplace open with its result: {done} {still_open} {terminals} {addons_change_frames}")
        del addons_change_frames[:]
        # Turning on an addon with a warning arms first: the card says the risk and nothing is sent until a second press.
        cdp.evaluate("document.querySelector('#market-addons .market-detail .market-switch').click()")
        armed = until(lambda: cdp.evaluate("document.querySelector('#market-addons .market-detail .market-warn')?.textContent || ''"),
                      lambda v: v.startswith("Risky:"), 5)
        time.sleep(0.3)
        if armed != "Risky: Beta radar reads feeds as you. Press the switch again to turn it on." or addons_change_frames:
            return fail(f"turning on an addon with a warning did not ask first: {armed!r} {addons_change_frames}")
        # A press on Log shows the run's output; the restart control sends the header's stack.refresh (no cuts: one press).
        cdp.evaluate("document.querySelector('#market-run .market-log').click()")
        shown = until(lambda: cdp.evaluate("document.querySelector('#market-run .market-logtext')?.textContent"),
                      bool, 5)
        if not shown or "units linked" not in shown or RUN_ASKS[-1].get("log") is not True:
            return fail(f"the Log link did not show the output: {shown!r} {RUN_ASKS}")
        del stack_frames[:]
        cdp.evaluate("document.querySelector('#market-restart .market-restart').click()")
        if until(lambda: stack_frames, bool, 5) != [{"type": "stack.refresh"}]:
            return fail(f"the Marketplace restart button did not send stack.refresh: {stack_frames}")
        del stack_frames[:]
        STACK_RESTARTING[:] = ["hai-surface"]
        # Back returns to the grid and the focus to the card it came from.
        cdp.evaluate("document.querySelector('#market-addons .market-back').click()")
        back = cdp.evaluate("({grid: !!document.querySelector('#market-addons .market-grid'),"
                            " focus: document.activeElement?.closest('[data-card]')?.dataset.card})")
        if back != {"grid": True, "focus": "beta"}:
            return fail(f"Back did not return to the grid and its card: {back}")
        BETA["on"] = True
        cdp.evaluate("window.startTerminal = window.__realTerm")
        # Companions an addon brings or suggests (hai-os addons.py rows): the card says what comes with it, the details
        # list both, and right after a switch-on made here succeeds each suggestion not on the box is offered, never
        # installed by itself. Alpha's row carries neither key (an older hai-os): it says nothing.
        BETA["on"] = False
        send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "addons.read",
                   "value": {"addons": current_rows()}}).encode(), mask=False)
        # A named companion's text without its icon's placeholder letter.
        words = "const words = (e) => { const k = e.cloneNode(true); k.querySelectorAll('.market-shot').forEach((s) => s.remove());" \
                " return k.textContent; };"
        card_text = "(() => { " + words + " return Object.fromEntries(['alpha', 'beta', 'gamma'].map((id) => { const c = document.querySelector(" \
                    "`#market-addons [data-card=${id}]`); return [id, c ? [...c.querySelectorAll('.market-with')]" \
                    ".map(words).concat(c.querySelectorAll('.market-suggest').length ? ['strip'] : []) : null]; })); })()"
        said = until(lambda: cdp.evaluate(card_text), lambda v: bool(v.get("beta")), 5)
        if said != {"alpha": [], "beta": ["Comes with Actual Budget", "Needs Tailscale"],
                    "gamma": ["Comes with Voice and Mic Kit"]}:
            return fail(f"the addon cards do not say what comes with them (or offer before any switch-on): {said}")
        # Every addon's name keeps one line on its card, drawn smaller when it must, its chips on the picture clear of
        # the switch: each real catalogue name in turn on beta's card, in every theme (their fonts differ in width: a
        # monospace one wrapped "Morning brief, mail", then put "Stable" under it), at widths down to the narrowest card.
        names = sorted(set(re.findall(r'^name\s*=\s*"([^"]+)"', CATALOGUE_TOML.read_text(), re.M))
                       if CATALOGUE_TOML.exists() else set()) or ["Morning brief, mail", "Bank statements"]
        if "Morning brief, mail" not in names and CATALOGUE_TOML.exists():
            return fail(f"the catalogue's names were not read: {names}")
        one_line = "(() => { const n = document.querySelector('#market-addons [data-card=beta] .market-name');" \
                   " if (!n || n.textContent !== %s) return null; const r = document.createRange(); r.selectNodeContents(n);" \
                   " const lines = new Set([...r.getClientRects()].map((b) => Math.round(b.top))).size;" \
                   " const card = n.closest('.market-card'), pic = card.querySelector('.market-shot').getBoundingClientRect();" \
                   " const knob = card.querySelector('.market-switch').getBoundingClientRect(), chips = [...card.querySelectorAll('.chip')];" \
                   " const apart = chips.filter((c) => { const b = c.getBoundingClientRect(); return b.left < pic.left || b.right > pic.right" \
                   " || b.top < pic.top || b.bottom > pic.bottom || (b.right > knob.left && b.left < knob.right && b.bottom > knob.top" \
                   " && b.top < knob.bottom); }).length;" \
                   " return {lines, apart, chips: chips.length, cut: n.scrollWidth > n.clientWidth, card: Math.round(n.closest('.market-card').offsetWidth)}; })()"
        longest = max(names, key=len)
        wide_lines, cards = [], set()
        # 0: the pane held to two columns at style.css's 248px minimum, the narrowest a card gets.
        for width in (None, 390, 830, 0):
            if width:
                cdp.call("Emulation.setDeviceMetricsOverride", width=width, height=900, deviceScaleFactor=1, mobile=False)
            if width == 0:
                cdp.call("Emulation.clearDeviceMetricsOverride")
                cdp.evaluate("document.getElementById('market-addons').style.width = 'calc(2 * 248px + 16px + 8px)'")
            for theme in THEME_IDS:
                cdp.evaluate(look_js(f"{theme}-dark"))
                # The chips a real addon carries (every one HAI OS ships is supported): its stability, the longest
                # word, alone and after the "new" mark.
                for name, new in [(n, f) for n in names for f in (False, True)]:
                    rows = [{**r, "name": name, "new": new, "tier": "supported", "stability": "experimental"}
                            if r["id"] == "beta" else r for r in current_rows()]
                    send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "addons.read",
                               "value": {"addons": rows}}).encode(), mask=False)
                    got = until(lambda name=name: cdp.evaluate(one_line % json.dumps(name)),
                                lambda v, new=new: bool(v) and v["chips"] == 1 + new, 5)
                    cards.add(got and got["card"])
                    if not got or got["chips"] != 1 + new or got["lines"] != 1 or got["apart"] or got["cut"]:
                        wide_lines.append((width, theme, name, new, got))
                    if name == longest and new and theme == THEME_IDS[0]:
                        shot.with_name(f"cockpit-market-name-{'wide' if width is None else width or 'narrowest'}.png").write_bytes(
                            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        cdp.evaluate("document.getElementById('market-addons').style.width = ''")
        cdp.evaluate(look_js(LOOKS[-1]))
        send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "addons.read",
                   "value": {"addons": current_rows()}}).encode(), mask=False)
        until(lambda: cdp.evaluate("document.querySelector('#market-addons [data-card=beta] .market-name')?.textContent"),
              lambda v: v == "Beta radar", 5)
        if wide_lines or min(c or 999 for c in cards) > 250:
            return fail(f"an addon's name does not fit on one line of its card (or no card was narrow): {wide_lines} {sorted(cards, key=str)}")
        # The details: both facts; an installed suggestion reads installed, the others carry a Get button.
        cdp.evaluate("document.querySelector('#market-addons [data-card=beta] .market-desc').click()")
        facts = until(lambda: cdp.evaluate(
            "(() => { " + words + " const d = document.querySelector('#market-addons .market-detail'); if (!d) return null;"
            " const f = (t) => [...d.querySelectorAll('.market-fact')].find((r) => r.querySelector('dt').textContent === t);"
            " return {brings: words(f('Comes with')?.querySelector('dd')),"
            " needs: [...(f('Needs')?.querySelectorAll('.market-goes, .market-line') || [])].map(words),"
            " goes: [...(f('Goes well with')?.querySelectorAll('.market-goes') || [])].map(words),"
            " gets: [...d.querySelectorAll('.market-fact .market-get')].map((b) => b.getAttribute('aria-label') || b.textContent),"
            " strip: d.querySelectorAll('.market-suggest').length,"
            " about: ['Size on disk', 'Version', 'First made'].map((t) => f(t)?.querySelector('dd').textContent),"
            " parts: ['Also installs', 'Uses'].map((t) => [...(f(t)?.querySelectorAll('.market-line') || [])].map((l) => l.textContent))}; })()"),
            lambda v: bool(v) and bool(v["brings"]), 5)
        # Its size, version and dates, the days as words (the locale's order, so only their parts are checked).
        about = facts.pop("about", None) if isinstance(facts, dict) else None
        parts = facts.pop("parts", None) if isinstance(facts, dict) else None
        if parts != [["A feed server", "A bridge per feed"], ["Docker"]]:
            return fail(f"the details do not list what the addon also installs and what it uses, a line each: {parts}")
        if not about or about[0] != "438 MB" or not about[1].startswith("46bfebd, updated ") \
                or not all(p in about[1] for p in ("29", "2026")) or not all(p in (about[2] or "") for p in ("31", "2026")):
            return fail(f"the details do not say the addon's size on disk, version and dates: {about}")
        if facts != {"brings": "Actual Budget", "needs": ["addons: alpha", "Tailscalenot installed"], "goes": ["ObsidianGet Obsidian", "ActivityWatchGet ActivityWatch",
                                                          "ZoteroGet Zotero", "Thunderbirdinstalled"],
                     "gets": ["Get Obsidian", "Get ActivityWatch", "Get Zotero"], "strip": 0}:
            return fail(f"the details do not list what comes with the addon and what goes well with it: {facts}")
        # Each named companion carries its own icon (the Companions card's image), or that card's initial letter.
        icons = until(lambda: cdp.evaluate(
            "[...document.querySelectorAll('#market-addons .market-detail .market-fact .market-app')].map((a) =>"
            " [a.dataset.app, a.querySelector('img')?.naturalWidth > 0 ? 'img' : a.querySelector('.market-letter')?.textContent])"),
            lambda v: bool(v) and all(i[1] for i in v), 5)
        if icons != [["tailscale", "T"], ["actual", "A"], ["obsidian", "img"], ["activitywatch", "A"], ["zotero", "Z"], ["thunderbird", "T"]]:
            return fail(f"the details' companions do not show their icons: {icons}")
        for mode in ("light", "dark"):
            cdp.evaluate(look_js(f"{THEME_IDS[-1]}-{mode}"))
            time.sleep(0.3)
            shot.with_name(f"cockpit-market-with-details-{mode}.png").write_bytes(
                base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        cdp.evaluate(look_js(LOOKS[-1]))
        # Its Get sends what the Companions tab's Install sends, and the same run answers it.
        del APP_INSTALLS[:]
        APP_ROWS[:] = []
        APP_RUN.update(queue=[], step=0, state="idle", error=None, hold=True, failed={})
        cdp.evaluate("document.querySelector('#market-addons .market-detail .market-fact .market-get[data-get=obsidian]').click()")
        got = until(lambda: list(APP_INSTALLS), bool, 5)
        if got != [{"type": "companions.install", "id": "obsidian", "update": False}]:
            return fail(f"a details Get did not send the Companions tab's install request: {got}")
        waiting = until(lambda: cdp.evaluate(
            "document.querySelector('#market-addons .market-detail .market-fact .market-goes .market-state')?.textContent"),
            bool, 5)
        if waiting != "installing…":
            return fail(f"a details Get did not turn into the install's progress: {waiting!r}")
        # Let that install end: the box then has Obsidian, and the page's rows say so.
        APP_RUN["hold"] = False
        until(lambda: APP_RUN["state"], lambda v: v != "running", 20)
        next(r for r in ADDON_ROWS if r["id"] == "beta")["suggests"][0]["installed"] = True
        send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "addons.read", "value": {
            "addons": current_rows(), "run": {"addons": {"state": "idle", "error": None},
                                              "companions": app_run_value()}}}).encode(), mask=False)
        until(lambda: cdp.evaluate("document.querySelector('#market-addons .market-fact .market-get[data-get=obsidian]') === null"),
              bool, 5)
        cdp.evaluate("document.querySelector('#market-addons .market-back').click()")
        # The switch-on: the offer comes only once the run has finished, one row per suggestion not installed.
        del addons_change_frames[:], APP_INSTALLS[:]
        # Beta carries a warning: the first press arms (unless the earlier check's arm still holds), the second turns it on.
        cdp.evaluate("document.querySelector('#market-addons [data-card=beta] .market-switch').click()")
        if not addons_change_frames:
            cdp.evaluate("document.querySelector('#market-addons [data-card=beta] .market-switch').click()")
        early = cdp.evaluate("document.querySelectorAll('#market-addons .market-suggest').length")
        offer = "(() => { " + words + " const c = document.querySelector('#market-addons [data-card=beta]');" \
                " return [...c.querySelectorAll('.market-suggest')].map((r) => ({id: r.dataset.suggest," \
                " text: words(r.querySelector('.market-suggest-text'))," \
                " get: r.querySelector('.market-get')?.getAttribute('aria-label') || r.querySelector('.market-get')?.textContent," \
                " later: r.querySelector('.market-later')?.getAttribute('aria-label'), bar: !!r.querySelector('[role=progressbar]')})); })()"
        offered = until(lambda: cdp.evaluate(offer), bool, 15)
        if early != 0 or addons_change_frames != [{"type": "addons.change", "action": "enable", "ids": ["beta"]}] \
                or APP_INSTALLS or offered != [
                    {"id": "activitywatch", "text": "Goes well with ActivityWatch", "get": "Get ActivityWatch",
                     "later": "Not now: hide the ActivityWatch suggestion", "bar": False},
                    {"id": "zotero", "text": "Goes well with Zotero", "get": "Get Zotero",
                     "later": "Not now: hide the Zotero suggestion", "bar": False}]:
            return fail(f"a finished switch-on did not offer its suggestions, or installed one by itself: {early} {offered} {APP_INSTALLS}")
        for mode in ("light", "dark"):
            cdp.evaluate(look_js(f"{THEME_IDS[-1]}-{mode}"))
            time.sleep(0.3)
            shot.with_name(f"cockpit-market-with-strip-{mode}.png").write_bytes(
                base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        cdp.evaluate(look_js(LOOKS[-1]))
        # Not now hides that one suggestion (the focus goes back to the card), and the other stays.
        cdp.evaluate("document.querySelector('#market-addons [data-later=activitywatch]').focus()")
        cdp.evaluate("document.querySelector('#market-addons [data-later=activitywatch]').click()")
        left = cdp.evaluate(offer)
        focus = cdp.evaluate("document.activeElement?.className + ' ' + document.activeElement?.closest('[data-card]')?.dataset.card")
        if [r["id"] for r in left] != ["zotero"] or "market-open" not in focus or APP_INSTALLS:
            return fail(f"Not now did not hide just its own suggestion, or installed something: {left} {focus!r} {APP_INSTALLS}")
        # Get Zotero: the Companions tab's request, and the card shows that install's progress in the strip.
        cdp.evaluate("document.querySelector('#market-addons [data-get=zotero]').click()")
        pulling = until(lambda: cdp.evaluate(offer), lambda v: bool(v) and v[0]["bar"], 8)
        if APP_INSTALLS != [{"type": "companions.install", "id": "zotero", "update": False}] \
                or not pulling or pulling[0].get("get") is not None:
            return fail(f"Get Zotero did not send the install request and show its progress in the strip: {APP_INSTALLS} {pulling}")
        # Once the box has it, the row says nothing more.
        next(r for r in ADDON_ROWS if r["id"] == "beta")["suggests"][2]["installed"] = True
        until(lambda: APP_RUN["state"], lambda v: v != "running", 20)
        send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "addons.read", "value": {
            "addons": current_rows(), "run": {"addons": {"state": "idle", "error": None},
                                              "companions": app_run_value()}}}).encode(), mask=False)
        if until(lambda: cdp.evaluate(offer), lambda v: v == [], 5) != []:
            return fail("an installed suggestion kept its row")
        del APP_INSTALLS[:]
        APP_RUN.update(queue=[], step=0, state="idle", error=None, hold=False, failed={})
        send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "setup.read",
                   "value": companions}).encode(), mask=False)
        # A named companion is a way to its card: the card line's Actual Budget opens the Companions tab with that
        # card in view and focused, drawn as focused until the focus moves elsewhere.
        APP_ROWS[:] = [
            {"id": "obsidian", "label": "Obsidian", "version": "1.9.10", "why": "The vault editor", "chosen": False,
             "installed": False, "outdated": False, "needs_sudo": False, "image": "/companion-images/obsidian.png",
             "docs": "https://example.invalid/obsidian/docs"},
            {"id": "actual", "label": "Actual Budget", "version": "26.11.0", "why": "Budget app", "chosen": False,
             "installed": False, "outdated": False, "needs_sudo": False, "image": None, "addon": "beta"}]
        send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "setup.read",
                   "value": {**SETUP_VIEW, "steps": [*SETUP_VIEW["steps"], apps_step()]}}).encode(), mask=False)
        cdp.evaluate("document.querySelector('#market-addons [data-card=beta] .market-with .market-app[data-app=actual]').click()")
        landed = until(lambda: cdp.evaluate(
            "(() => { const a = document.activeElement, c = a?.closest('#market-companions [data-card]');"
            " if (!c) return null; const r = c.getBoundingClientRect(), hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);"
            " return {tab: document.getElementById('market-companions').hidden ? 'hidden' : 'shown', card: c.dataset.card,"
            " control: a.className, found: c.classList.contains('found'), seen: c.contains(hit)}; })()"),
            lambda v: bool(v) and v["card"] == "actual", 5)
        if landed != {"tab": "shown", "card": "actual", "control": "market-install", "found": True, "seen": True}:
            return fail(f"a companion named on an addon did not lead to its card on the Companions tab: {landed}")
        # Another card's docs link: its action may be none, as Obsidian's own install, seconds old, still
        # shows Finishing (SETTLE_MS) once the polls are quick.
        moved = cdp.evaluate("(() => { const b = document.querySelector('#market-companions [data-card=obsidian] .market-docs');"
                             " b?.focus(); return b !== null && document.activeElement === b; })()")
        if moved is not True:
            return fail("no control on the Obsidian card took the focus, so the found card's release was not graded")
        if cdp.evaluate("document.querySelectorAll('#market-companions .found').length") != 0:
            return fail("the card a companion link led to stayed drawn as focused after the focus moved on")
        APP_ROWS[:] = []
        send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "setup.read",
                   "value": {**SETUP_VIEW, "steps": [*SETUP_VIEW["steps"], apps_step()]}}).encode(), mask=False)
        print("ok market    card details with the addon's page in place, a switch that stays in the Marketplace with its result, Log, restart", flush=True)
        # Blueprint: drawn natively in the tab (no frame), its Ask an AI reaching the Terminal panel.
        cdp.evaluate("document.querySelector('#market-tabs [data-tab=blueprint]').click()")
        framed = until(lambda: cdp.evaluate(
            "(() => { const b = document.querySelector('#market-blueprint.blueprint');"
            " return b ? {frame: !!document.querySelector('#market-blueprint iframe'),"
            " parts: b.querySelectorAll('.bp-lg[data-slot]').length} : null; })()"),
            lambda v: bool(v) and v["parts"] > 0, 5)
        if not framed or framed["frame"] or not framed["parts"]:
            return fail(f"the Blueprint tab did not draw the blueprint natively: {framed}")
        if cdp.evaluate("document.getElementById('reader').open"):
            return fail("the Blueprint tab's file answer opened the reader as well")
        # Looks: every tab at desktop and phone width in light and dark, plus the header with its + button.
        for theme in MARKET_LOOKS:
            cdp.evaluate(look_js(theme))
            for tab in ("addons", "companions", "blueprint"):
                cdp.evaluate(f"document.querySelector('#market-tabs [data-tab={tab}]').click()")
                shown = cdp.evaluate("[...document.querySelectorAll('.market-pane')].filter(p => p.offsetParent).map(p => p.id)")
                if shown != [f"market-{tab}"]:
                    return fail(f"the {tab} tab shows these panes: {shown}")
                for width in (1400, 390):
                    cdp.call("Emulation.setDeviceMetricsOverride", width=width, height=900, deviceScaleFactor=1, mobile=False)
                    time.sleep(0.6)
                    if cdp.evaluate("document.documentElement.scrollWidth > innerWidth"):
                        return fail(f"the {tab} tab scrolls sideways at {width} px in {theme}")
                    shot.with_name(f"cockpit-market-{tab}-{theme}-{width}.png").write_bytes(
                        base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
                    cdp.call("Emulation.clearDeviceMetricsOverride")
        cdp.evaluate("document.querySelector('#market-tabs [data-tab=blueprint]').click()")
        cdp.evaluate("window.haiPanels.close('marketplace')")
        time.sleep(0.3)
        shot.with_name("cockpit-market-header.png").write_bytes(base64.b64decode(cdp.call(
            "Page.captureScreenshot", format="png",
            clip={"x": 0, "y": 0, "width": 1400, "height": 70, "scale": 1})["data"]))
        cdp.evaluate("document.getElementById('head-market').click()")
        cdp.evaluate("document.querySelector('#market-tabs [data-tab=blueprint]').click()")
        time.sleep(0.5)
        del ASK_FRAMES[:], TERMINAL_LAUNCH_MSGS[:]
        time.sleep(0.5)
        missed = click_real(cdp, "#market-blueprint .bp-ask")
        if missed:
            return fail(missed)
        asked = until(lambda: list(ASK_FRAMES), lambda v: len(v) == 1, 5)
        if not asked or [(m.get("type"), m.get("id")) for m in asked] != [("library.ask", "blueprint")] \
                or not str(asked[0].get("text", "")).startswith("#"):
            return fail(f"the Blueprint tab's ask did not reach the gateway: {asked}")
        launched = until(lambda: [m for m in TERMINAL_LAUNCH_MSGS if "launch" in m],
                         lambda v: len(v) == 1, 5)
        if not launched or launched[0].get("prefill") != ASK_PROMPT:
            return fail(f"the Blueprint ask did not open the ask agent: {TERMINAL_LAUNCH_MSGS}")
        if until(lambda: cdp.evaluate("window.haiPanels.isOpen('marketplace')"), lambda v: v is False, 5):
            return fail("the Marketplace stayed over the terminal the ask opened")
        del ASK_FRAMES[:], TERMINAL_LAUNCH_MSGS[:]
        # The ask started a terminal tab on the Terminal page: the checks after this one expect the page they left.
        cdp.evaluate(f"document.querySelector('#modes button[data-mode={json.dumps(home_page)}]').click()")
        # ...and it left a tab and the directory row on its own folder: the gateway's row again, no session.
        with TERMINAL_LOCK:
            for client in TERMINAL_CLIENTS:
                send_frame(client, json.dumps(TERMINAL_DIRS).encode(), mask=False)
        with TERMINAL_LOCK:
            del TERMINAL_STATE[:]
        _terminal_broadcast()
        # "+" opens the menu on the Addons tab, by a real click ("hai" still opens the handbook, checked in the library test).
        def press(selector: str):
            at = cdp.evaluate(
                f"(() => {{ const r = document.querySelector({json.dumps(selector)}).getBoundingClientRect();"
                " return {x: r.left + r.width / 2, y: r.top + r.height / 2}; })()")
            hit = cdp.evaluate(
                f"document.elementFromPoint({at['x']}, {at['y']})?.closest({json.dumps(selector)}) !== null")
            if not hit:
                return f"{selector} is covered at its centre"
            cdp.click(at["x"], at["y"])
            return ""
        for selector, tab in (("#head-market", "addons"),):
            # The + sits in the window menu: opened first, as the owner opens it.
            cdp.evaluate("document.getElementById('head-win-menu').hidden && document.getElementById('head-win').click()")
            problem = press(selector)
            if problem:
                return fail(problem)
            on = until(lambda: cdp.evaluate(
                "window.haiPanels.isOpen('marketplace') && document.querySelector('#market-tabs .reader-tab.on').dataset.tab"),
                lambda v, tab=tab: v == tab, 5)
            if on != tab:
                return fail(f"{selector} did not open the Marketplace on {tab}: {on!r}")
            cdp.evaluate("window.haiPanels.close('marketplace')")
            cdp.evaluate(HEAD_MENU_CLOSE)
        # The cue (tour.js): every page asks tour.state on connect, and while the box has not had its
        # welcome tour the face rings in gold with a chip under it; nothing starts until it is clicked.
        if {"type": "tour.state"} not in TOUR_STATES:
            return fail(f"the page did not ask whether the tour is done on connect: {TOUR_STATES}")
        del TOUR_STATES[:], TOUR_FRAMES[:]
        TOUR_DONE[0] = False
        send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "tour.state",
                   "value": {"done": False}}).encode(), mask=False)
        lit = until(lambda: cdp.evaluate(
            "document.body.classList.contains('tour-cue') && !document.getElementById('tour-chip').hidden"),
            lambda v: v is True, 5)
        if lit is not True:
            return fail("a box without its tour did not light the cue")
        # The chip arrives after a beat (tour.css), and nothing opens on its own meanwhile.
        time.sleep(1.8)
        if cdp.evaluate("window.haiPanels.isOpen('marketplace') || Boolean(window.haiTours.active())"):
            return fail("the cue opened something by itself: it waits for a click")
        width = cdp.evaluate("innerWidth")
        shot.with_name("cockpit-tour-cue.png").write_bytes(base64.b64decode(cdp.call(
            "Page.captureScreenshot", format="png",
            clip={"x": width - 560, "y": 0, "width": 560, "height": 150, "scale": 1})["data"]))
        # The face, clicked where the owner clicks it, starts the welcome tour instead of the library,
        # and tells the gateway, so no other cockpit on the box lights the cue again. Played as in
        # the desktop window (its message handler stubbed), so the window-only step is in the walk.
        cdp.evaluate("window.__webkitWas = window.webkit;"
                     " window.webkit = {messageHandlers: {hai: {postMessage() {}}}}; null")
        problem = press("#avatar-canvas")
        if problem:
            return fail(problem)
        on = until(lambda: cdp.evaluate("window.haiTours.active()"),
                   lambda v: bool(v) and v.get("name") == "welcome" and v.get("index") == 0, 5)
        if not on:
            return fail(f"the lit face did not start the tour: {on!r}")
        if cdp.evaluate("document.getElementById('reader').open"):
            return fail("the lit face opened the library as well as the tour")
        done = until(lambda: list(TOUR_STATES), lambda v: {"type": "tour.state", "done": True} in v, 5)
        if cdp.evaluate("document.body.classList.contains('tour-cue')") or {"type": "tour.state", "done": True} not in done:
            return fail(f"taking the tour left the cue lit or untold: {done}")
        # Every step: its subject ringed, the card inside the window and its Next reachable by a click
        # (above any dialog the step opened). A step that rings a control says to click it, and is
        # moved on by a real click on that control; every other one by a real click on Next.
        tour_state = """(() => {
          const a = window.haiTours.active(); if (!a) return null;
          const card = document.getElementById('tour-card'), r = card.getBoundingClientRect();
          const n = card.querySelector('.tour-next').getBoundingClientRect();
          const hit = document.elementFromPoint(n.left + n.width / 2, n.top + n.height / 2);
          const s = document.getElementById('tour-spot').getBoundingClientRect();
          const px = s.left + s.width / 2, py = s.top + s.height / 2, ph = document.elementFromPoint(px, py);
          return {index: a.index, title: card.querySelector('.tour-title').textContent,
                  text: card.querySelector('.tour-text').textContent,
                  press: !card.querySelector('.tour-press').hidden,
                  lit: document.getElementById('tour-spot').classList.contains('lit'),
                  inside: r.left >= 0 && r.top >= 0 && r.right <= innerWidth && r.bottom <= innerHeight,
                  next: Boolean(hit && hit.closest('.tour-next')), x: n.left + n.width / 2, y: n.top + n.height / 2,
                  px, py, pressable: Boolean(ph && !card.contains(ph)),
                  edit: Boolean(document.body.dataset.edit), menu: !document.getElementById('head-win-menu').hidden,
                  reader: document.getElementById('reader').open ? document.getElementById('reader-title').textContent : null,
                  tab: document.querySelector('#reader .reader-tab.on')?.textContent || null,
                  where: [document.querySelector('#modes button.active')?.dataset.mode || null,
                          document.getElementById('reader').open, window.haiPanels.isOpen('marketplace'),
                          !document.getElementById('head-win-menu').hidden, Boolean(document.body.dataset.edit)],
                  end: [...card.querySelectorAll('.tour-foot > button')].filter((b) => !b.hidden).map((b) => b.textContent)};
        })()"""
        said, pressed, titles, wheres = [], [], [], []
        # The steps about no one control, shown as a card alone.
        unringed = {"Under the hood", "Closing to the orb"}
        shots = {"Move and resize": "cockpit-tour-edit.png", "The Marketplace": "cockpit-tour-plus.png",
                 "Companions": "cockpit-tour-companions.png"}
        for i in range(on["steps"] - 1):
            state = until(lambda: cdp.evaluate(tour_state),
                          lambda v, i=i: bool(v) and v["index"] == i and (v["lit"] or v["title"] in unringed)
                          and v["inside"] and v["next"] and (v["pressable"] or not v["press"]), 5)
            if not state or state["index"] != i or not (
                    (state["lit"] or state["title"] in unringed) and state["inside"] and state["next"]):
                return fail(f"tour step {i} is not ringed, inside the window and clickable: {state!r}")
            said.append(state["text"])
            titles.append(state["title"])
            # Next never just drops the person somewhere: a step that lands on another page or opens or
            # closes the library, the Marketplace, the menu or edit mode follows one that rang the control.
            if wheres and state["where"] != wheres[-1] and titles[-2] not in pressed:
                return fail(f"tour step {i} ({state['title']}) moved the page from {wheres[-1]} to {state['where']}"
                            f" without the step before ringing the control that does it")
            wheres.append(state["where"])
            # What each kind of step opened is open while it shows.
            if state["title"] == "Move and resize" and not state["edit"]:
                return fail(f"the edit-mode steps did not turn edit mode on: {state}")
            if state["title"] == "The Marketplace" and (state["edit"] or not state["menu"]):
                return fail(f"leaving edit mode for the + did not reopen the menu without edit mode: {state}")
            if state["title"] in shots:
                time.sleep(0.8)
                shot.with_name(shots[state["title"]]).write_bytes(
                    base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
            if state["press"]:
                if not state["pressable"]:
                    return fail(f"tour step {i} asks for a click on something the card covers: {state}")
                pressed.append(state["title"])
                cdp.click(state["px"], state["py"])
            else:
                cdp.click(state["x"], state["y"])
            # The face, clicked on the first step, lands on the library, as it does outside the tour.
            if i == 0:
                opened = until(lambda: cdp.evaluate(tour_state), lambda v: bool(v) and v["index"] == 1
                               and v["reader"] == "What this box runs under" and v["tab"] == "How-to", 5)
                if not opened or opened["index"] != 1 or opened["tab"] != "How-to":
                    return fail(f"clicking the ringed face did not open the library on How-to as the next step: {opened}")
            # The library's exit, clicked, closes it: the next step is back on the page.
            if state["title"] == "Closing the library":
                closed = until(lambda: cdp.evaluate(tour_state), lambda v, i=i: bool(v) and v["index"] == i + 1
                               and v["reader"] is None, 5)
                if not closed or closed["reader"] is not None:
                    return fail(f"clicking the library's Close did not close it as the next step: {closed}")
        if pressed != ["Welcome", "Closing the library", "Four pages", "Setup", "Coding", "Cockpit", "The window menu",
                       "Edit the layout", "Leaving edit mode", "The pencil again", "The Marketplace", "Companions",
                       "Blueprint", "Closing the Marketplace"]:
            return fail(f"the steps that ask for a click are not the ones that should: {pressed}")
        if "Closing to the orb" not in titles:
            return fail(f"inside the window the tour did not say a right click closes it: {titles}")
        # The last step is Talk, with its two ways out in place of Back and Next; Ask here ends
        # the tour in Talk's box.
        last = on["steps"] - 1
        state = until(lambda: cdp.evaluate(tour_state), lambda v: bool(v) and v["index"] == last and v["lit"]
                      and v["inside"] and v["end"] == ["Keep discovering", "Ask here"], 5)
        if not state or state["title"] != "Talk" or state["end"] != ["Keep discovering", "Ask here"] or not state["lit"]:
            return fail(f"the tour does not end on Talk with Ask here and Keep discovering: {state!r}")
        if state["where"] != wheres[-1] and titles[-1] not in pressed:
            return fail(f"the last step moved the page from {wheres[-1]} to {state['where']} on its own")
        said.append(state["text"])
        time.sleep(0.8)
        shot.with_name("cockpit-tour-talk.png").write_bytes(
            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        problem = press("#tour-card .tour-ask")
        if problem:
            return fail(problem)
        if until_none(lambda: cdp.evaluate("window.haiTours.active()"), 5) is not None:
            return fail("Ask here did not end the tour")
        if cdp.evaluate("document.activeElement?.id") != "compose-input":
            return fail(f"Ask here did not leave the cursor in Talk's box: {cdp.evaluate('document.activeElement?.id')}")
        left = cdp.evaluate("[document.getElementById('tour-card').matches(':popover-open'),"
                            " document.getElementById('reader').open, window.haiPanels.isOpen('marketplace'),"
                            " !document.getElementById('head-win-menu').hidden, Boolean(document.body.dataset.edit)]")
        if any(left):
            return fail(f"the ended tour left something open (card, reader, Marketplace, menu, edit mode): {left}")
        # Each step went into the live talk once, as the box's own words, under an id the gateway accepts.
        got = until(lambda: list(TOUR_FRAMES), lambda v: len(v) == len(said), 5)
        if [m.get("text") for m in got] != said or not all(
                re.fullmatch(rf"tour-welcome-{i}-[a-z0-9]+", str(m.get("id"))) and isinstance(m.get("speak"), bool)
                and m.get("talk") == f"The tour of {NAME}" for i, m in enumerate(got)):
            return fail(f"the tour's steps did not reach the talk as said: {got}")
        # As in a browser tab (no window): an earlier leg's handler stub comes back after the replay.
        cdp.evaluate("delete window.webkit; null")
        # The play button under the face replays the tour once the cue is gone; in a browser the
        # window-only step is left out. Keep discovering ends it with the button outlined.
        shot.with_name("cockpit-tour-main.png").write_bytes(base64.b64decode(cdp.call(
            "Page.captureScreenshot", format="png",
            clip={"x": width - 560, "y": 0, "width": 560, "height": 150, "scale": 1})["data"]))
        problem = press("#tour-main")
        if problem:
            return fail(problem)
        again = until(lambda: cdp.evaluate("window.haiTours.active()"),
                      lambda v: bool(v) and v.get("name") == "welcome" and v.get("index") == 0, 5)
        if not again or again["steps"] != on["steps"] - 1:
            return fail(f"the play button under the face did not replay the tour without the window's step: {again!r}")
        problem = press("#tour-card .tour-dot:last-of-type")
        if problem:
            return fail(problem)
        state = until(lambda: cdp.evaluate(tour_state), lambda v: bool(v) and v["index"] == again["steps"] - 1
                      and v["end"] == ["Keep discovering", "Ask here"], 5)
        if not state or state["index"] != again["steps"] - 1:
            return fail(f"the last dot did not reach the last step: {state!r}")
        # The outline lasts a few seconds, and a devtools call on a loaded box can take longer: recorded as it lands.
        cdp.evaluate("""(() => { const b = document.getElementById('tour-main'); window.__hinted = false;
          new MutationObserver(() => { if (b.classList.contains('hint')) window.__hinted = true; })
            .observe(b, {attributes: true, attributeFilter: ['class']}); })()""")
        problem = press("#tour-card .tour-keep")
        if problem:
            return fail(problem)
        if until_none(lambda: cdp.evaluate("window.haiTours.active()"), 5) is not None:
            return fail("Keep discovering did not end the tour")
        if until(lambda: cdp.evaluate("window.__hinted"), lambda v: v is True, 5) is not True:
            return fail("Keep discovering did not point at the play button under the face")
        cdp.evaluate("if (window.__webkitWas !== undefined) window.webkit = window.__webkitWas; null")
        # A panel's tour: its button sits left of the panel's "?", starts that tour, and Escape ends it.
        cdp.evaluate("document.querySelector('#modes button[data-mode=coding]').click()")
        btn = until(lambda: cdp.evaluate(
            "(() => { const b = document.querySelector('section[data-surface=terminal] > h2 > .tour-btn');"
            " const d = b && b.parentNode.querySelector(':scope > .doc-btn');"
            " return b ? (d ? b.nextElementSibling === d : 'no ?') : null; })()"), lambda v: v is True, 5)
        if btn is not True:
            return fail(f"the terminal's tour button is not left of its ?: {btn!r}")
        problem = press("section[data-surface=terminal] > h2 > .tour-btn")
        if problem:
            return fail(problem)
        on = until(lambda: cdp.evaluate(tour_state), lambda v: bool(v) and v["index"] == 0 and v["lit"], 5)
        if not on or cdp.evaluate("window.haiTours.active().name") != "terminal":
            return fail(f"the terminal's tour button did not start its tour: {on!r}")
        cdp.click(on["x"], on["y"])
        time.sleep(0.8)
        shot.with_name("cockpit-tour-terminal.png").write_bytes(
            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        cdp.call("Input.dispatchKeyEvent", type="keyDown", key="Escape", code="Escape",
                 windowsVirtualKeyCode=27, nativeVirtualKeyCode=27)
        cdp.call("Input.dispatchKeyEvent", type="keyUp", key="Escape", code="Escape",
                 windowsVirtualKeyCode=27, nativeVirtualKeyCode=27)
        if until_none(lambda: cdp.evaluate("window.haiTours.active()"), 5) is not None:
            return fail("Escape did not end the terminal's tour")
        # The palette lists every tour; the face, its cue gone, opens the library again.
        rows = cdp.evaluate("""(() => { document.getElementById('palette-open').click();
          const i = document.getElementById('palette-input'); i.value = 'tour'; i.dispatchEvent(new Event('input'));
          const n = document.querySelectorAll('#palette-list li[data-kind=tour]').length;
          document.getElementById('palette').close(); return [n, window.haiTours.list().length]; })()""")
        if rows[0] != rows[1] or rows[0] < 2:
            return fail(f"the palette does not list every tour: {rows}")
        problem = press("#avatar-canvas")
        if problem or until(lambda: cdp.evaluate("document.getElementById('reader').open"), lambda v: v is True, 5) is not True:
            return fail(f"the face no longer opens the library once the tour was taken {problem}")
        cdp.evaluate("document.getElementById('reader').close()")
        cdp.evaluate(f"document.querySelector('#modes button[data-mode={json.dumps(home_page)}]').click()")
        send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "setup.read",
                   "value": SETUP_VIEW}).encode(), mask=False)
        print("ok tour      a box without its tour lights the cue, the face starts the tour and marks it done, every step ringed and"
              " said into Talk, each ringed control clicked to move on (the face opens the library, its Close closes it), no step moves the page unless the one before rang the control,"
              " edit mode on and off, the window-only step, the end in Talk (Ask here, Keep discovering), the play button"
              " under the face, a panel's tour, Escape, the palette", flush=True)
        print("ok market    tabs, cards with picture or letter, the + way in, Blueprint ask", flush=True)
        # Messages (D.76): one button per answer, and a press sends exactly that
        # answer. Off, not own: own starts the installer's terminal tab.
        picks = until(lambda: cdp.evaluate(
            "[...document.querySelectorAll('#setup .setup-pick')].map(b => b.dataset.choice)"),
            lambda v: bool(v), 5)
        if picks != ["off", "own", "friend"]:
            return fail(f"the Messages answers are not offered as buttons: {picks}")
        cdp.evaluate("document.querySelector('#setup .setup-pick[data-choice=off]').click()")
        said = until(lambda: cdp.evaluate(
            "[...document.querySelectorAll('#setup .setup-note')].map(p => p.textContent)"),
            lambda v: isinstance(v, list) and "messages: off" in v, 5)
        if [f.get("choice") for f in setup_messages_frames] != ["off"]:
            return fail(f"the Messages button sent the wrong answer: {setup_messages_frames}")
        if not said or "messages: off" not in said:
            return fail(f"the card did not say what was chosen: {said}")
        print("ok messages  the setup card asked, and Off was sent alone", flush=True)

        # B11: with the own server chosen the card asks "Do you already have a
        # Matrix account?"; Yes is sent alone and Messages then offers the switcher
        # (the addon's own, so only where it is checked out).
        if HAVE_MESSAGES and cdp.evaluate("document.getElementById('chat-account')?.hidden") is not True:
            return fail("the switcher is offered before the owner has an account")
        SETUP_OWN["on"] = True
        cdp.evaluate("document.querySelector('#setup .setup-again').click()")
        asks = until(lambda: cdp.evaluate(
            "[...document.querySelectorAll('#setup .setup-matrix-other .setup-pick')]"
            ".map(b => b.dataset.other)"), lambda v: bool(v), 5)
        if asks != ["yes", "no"]:
            return fail(f"the Matrix-account question is not asked as Yes / No: {asks}")
        cdp.evaluate("document.querySelector('#setup .setup-pick[data-other=yes]').click()")
        shown = until(lambda: cdp.evaluate("document.getElementById('chat-account')?.hidden"),
                      lambda v: v is False if HAVE_MESSAGES else bool(setup_other_frames), 5)
        if [f.get("choice") for f in setup_other_frames] != ["yes"] or (HAVE_MESSAGES and shown is not False):
            return fail(f"Yes did not reach Messages as a switcher: {setup_other_frames} {shown}")
        if cdp.evaluate("document.querySelector('#setup .setup-matrix-other')"):
            return fail("the Matrix-account question is asked again after an answer")
        print("ok messages  the Matrix-account question was asked once; Yes showed the switcher",
              flush=True)

        # A dial click the engine only half made names the bar it kept, and the
        # budget repaint right behind the answer must not wipe that; a clean
        # click after it clears the line back to the mode word.
        mode = "document.getElementById('trust-mode').textContent"
        cdp.evaluate("document.querySelector('#trust-dial [data-dial=partner]').click()")
        half = until(lambda: cdp.evaluate(mode), lambda t: "kept its bar" in (t or ""), 5)
        time.sleep(0.3)  # the republished budget frame, rendered behind the answer
        if not half or "kept its bar for sandboxed" not in (cdp.evaluate(mode) or ""):
            return fail(f"a half-made dial click left no note: {cdp.evaluate(mode)!r}")
        cdp.evaluate("document.querySelector('#trust-dial [data-dial=assistant]').click()")
        cleared = until(lambda: cdp.evaluate(mode), lambda t: t == "normal", 5)
        if cleared != "normal" or [f.get("dial") for f in dial_frames] != ["partner", "assistant"]:
            return fail(f"a clean dial click did not clear the note: {cleared!r} {dial_frames}")
        print("ok trust     a bar the engine kept stays named until a clean click", flush=True)

        # Unsafe is locked until a terminal command unlocks it: the position shows locked, a click
        # sends nothing and names the command.
        cdp.evaluate("document.querySelector('#trust-dial [data-dial=experimental]').click()")
        locked = until(lambda: cdp.evaluate(mode), lambda t: "pronis trust unlock-unsafe" in (t or ""), 5)
        marked = cdp.evaluate("document.querySelector('#trust-dial [data-dial=experimental]').classList.contains('locked')")
        if not locked or not marked or [f.get("dial") for f in dial_frames] != ["partner", "assistant"]:
            return fail(f"the locked unsafe position is wrong: {locked!r} {marked} {dial_frames}")
        cdp.evaluate("document.querySelector('#trust-dial [data-dial=assistant]').click()")
        until(lambda: cdp.evaluate(mode), lambda t: t == "normal", 5)
        print("ok trust     unsafe shows locked and a click names the unlock command", flush=True)

        # The setup card floats over the top-right of the page (#notify-stack,
        # absolute under the header) — which is where the approvals panel sits
        # in the shipped cockpit layout, and the card is opaque to clicks. So
        # an owner on an unfinished box reaches Approve only after dismissing
        # it, and this does the same before clicking anything there.
        if not dismiss_setup(cdp):
            return fail("the setup card has no × to dismiss it with")
        button = until(lambda: cdp.evaluate(BUTTON), lambda b: b["x"] > 0, 5)
        if not button:
            return fail("no Approve button to click", before)
        # `getBoundingClientRect` says where a control is, never whether
        # anything is stacked over it, and a click on a covered button is
        # swallowed by whatever covers it with nothing to show for it — which
        # is exactly how the card sat over this button unnoticed.
        on_top = cdp.evaluate(TOPMOST % (button["x"], button["y"]))
        if not on_top or "approve" not in (on_top.get("cls") or ""):
            return fail(f"something covers the Approve button at {button}: {on_top}")
        cdp.click(button["x"], button["y"])
        after = until(lambda: cdp.evaluate(SUMMARY), lambda s: len(s["approvals"]) == 1, 15)
        if len(after["approvals"]) != 1 or after["approvals"][0] != "a-2":
            return fail(f"approval did not clear: {after['approvals']}", after)
        # a-2 is the engine's own row shape: the card names the tool only if it
        # reads `payload`, and reads "action" if it reads the top level alone.
        if after["approvalTitles"] != ["mail.send"]:
            return fail(f"card does not name the tool: {after['approvalTitles']}", after)
        # A chat send's arguments name a file: the message the hook read out of it is shown whole.
        if after["approvalMessages"] != ["To Ana:\nsee you at noon"]:
            return fail(f"card does not show the message: {after['approvalMessages']}", after)
        if posted != ["/v1/approvals/a-1/approve"]:
            return fail(f"approvals REST saw {posted}")

        # The agent gate: rendered from the policy asked for on open; one click
        # on a bar position only arms it, the second sends policy.bar, and the
        # lit position moves on the fake engine's answer, not on the click.
        # The first ask was refused as if the engine were still starting.
        gate = until(lambda: cdp.evaluate(SUMMARY), lambda s: s["gate"]["lit"], 10)["gate"]
        if POLICY_DOWN["left"]:
            return fail("the fake engine was never asked for the gate")
        if gate["lit"] != ["write"] or gate["rules"] != ["agent_tool_call:bash:network"]:
            return fail(f"gate panel did not render the policy: {gate}")
        if "asks: network, install, destructive" not in gate["classes"]:
            return fail(f"gate classes line wrong: {gate['classes']!r}")
        cdp.evaluate(GATE_CLICK)
        time.sleep(0.3)
        if policy_frames:
            return fail(f"one click on the gate bar already sent {policy_frames}")
        cdp.evaluate(GATE_CLICK)
        gated = until(lambda: cdp.evaluate(SUMMARY), lambda s: s["gate"]["lit"] == ["network"], 10)
        sent = [(f["type"], f.get("bar")) for f in policy_frames]
        if gated["gate"]["lit"] != ["network"] or sent != [("policy.bar", "network")]:
            return fail(f"gate bar did not move: {gated['gate']} after {sent}")

        # R8: the replay panel — session auto-picked, Load fetches the logged
        # sequence from the (fake) session log, the scrubber then walks it.
        if not after["replaySessions"]:
            return fail("no session offered to replay", after)
        end_text = after["replayText"]
        cdp.evaluate(LOAD_REPLAY)
        loaded = until(lambda: cdp.evaluate(SUMMARY), lambda s: s["replayMax"] != "0", 5)
        if not loaded or loaded["replayMax"] == "0":
            return fail(f"replay never loaded: {loaded}", loaded)
        start_text = cdp.evaluate(SCRUB_TO_START)
        if start_text == end_text or start_text == loaded["replayText"]:
            return fail("scrubbing the replay slider did not change the shown event")

        shown = cdp.evaluate(READER)
        if not shown["open"] or shown["turns"] < 1:
            return fail(f"the reader did not render the loaded session: {shown}")
        # The reader is an overlay over a page it must not hide: whether it is
        # readable, and whether the dashboard still shows through, is a question
        # only an image answers.
        time.sleep(0.3)  # the dialog's own fade, settled before the shot
        reader_shot = shot.with_name("cockpit-reader.png")
        reader_png = base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"])
        reader_shot.write_bytes(reader_png)
        if len(reader_png) < 20000:
            return fail(f"the reader painted blank: {len(reader_png)}B ({reader_shot})")
        cdp.evaluate(CLOSE_READER)
        if cdp.evaluate(READER)["open"]:
            return fail("the reader would not close, and it holds the page inert")

        # The mode shell: a real click on each mode button, the visible ids
        # checked against the layout document's own table, one painted shot
        # per mode.
        layout_doc = cdp.evaluate("window.HaiLayout.doc")
        if HAVE_PROSPECTS:
            # The addon's panel is mounted after an async fetch of /addons/panels.json.
            until(lambda: cdp.evaluate(
                "!!document.getElementById('prospects-sources-list')"
                " && document.querySelectorAll('#modes button[data-mode]').length > 6"),
                bool, 10)
        else:
            skip_prospects("panel, Prospects mode button and its mode-table id")
        modes = cdp.evaluate(MODE_TABLE)
        missing = [i for i, m in modes["table"].items() if not m]
        if missing:
            return fail(f"ids with no page in the layout document: {missing}")
        strip = [b["mode"] for b in modes["buttons"]]
        if strip != ["morning", "board", "setup", "coding", "research", "cockpit",
                     *(["prospects"] if HAVE_PROSPECTS else [])]:
            return fail(f"mode strip wrong: {strip}")
        first = cdp.evaluate(MODE_STATE)
        if first["mode"] != "cockpit" or first["stored"] != "cockpit":
            return fail(f"default mode is not cockpit: {first}")
        # Morning: the fixture's mail on screen as text, strangers' markup
        # included verbatim; the brief counting the night; the deck naming a
        # track whose file ships beside the page.
        cdp.evaluate("document.querySelector('#modes button[data-mode=\"morning\"]').click()")
        dawn = until(lambda: cdp.evaluate(
            "(() => ({rows: [...document.querySelectorAll('#mail-list .mail-row')].map((r) =>"
            " [r.querySelector('.mail-from').textContent, r.classList.contains('new')]),"
            " sections: [...document.querySelectorAll('#mail-list .mail-section')]"
            "  .map((s) => s.textContent),"
            " injected: document.querySelectorAll('#mail-list img, #mail-list b b').length,"
            " brief: document.getElementById('dawn-brief').textContent,"
            " hello: document.getElementById('dawn-hello').textContent,"
            " note: document.getElementById('mail-note').textContent,"
            " direction: document.getElementById('direction-text').textContent,"
            " quote: document.getElementById('quote-text').textContent,"
            " by: document.getElementById('quote-by').textContent,"
            " injected_brief: document.querySelectorAll('#direction b, #direction i,"
            "  #direction u, #direction s').length,"
            " clock: document.getElementById('dawn-clock').textContent,"
            " agenda: [...document.querySelectorAll('#agenda-list .mail-top')]"
            "  .map((r) => r.textContent),"
            # The day's last row stands above the suggestions, never scrolled under them.
            " agenda_whole: (() => {"
            "  const rows = document.querySelectorAll('#agenda-list .mail-row'),"
            "  last = rows[rows.length - 1].getBoundingClientRect(),"
            "  under = document.getElementById('suggest-list').getBoundingClientRect();"
            "  return last.height > 0 && last.bottom <= under.top + 1; })(),"
            # Neither list scrolls on its own: the panel body scrolls them as one.
            " agenda_one_scroll: ['agenda-list', 'suggest-list'].every((id) =>"
            "  getComputedStyle(document.getElementById(id)).overflowY === 'visible'),"
            " weather: document.getElementById('dawn-weather').textContent,"
            " quote_shown: (() => { const q = document.getElementById('direction-quote')"
            "  .getBoundingClientRect(), p = document.getElementById('dawn')"
            "  .getBoundingClientRect(); return q.height > 0 && q.bottom <= p.bottom; })(),"
            " line: document.getElementById('day-line').width,"
            # The day line spans the stage at its own size, the block under the heading
            # sits centred, the time is centred over the line and nothing overlaps it.
            " fit: " + DAWN_FIT + ","
            " head_music: document.getElementById('head-music').title,"
            " head_wired: typeof document.getElementById('head-music').onclick === 'function'"
            "  && document.getElementById('head-music').closest('#head-controls') !== null"
            "  && !document.querySelector('#dawn #deck'),"
            " track: document.getElementById('deck-title').textContent}))()"),
            lambda d: len(d["rows"]) == 3 and d["line"] >= 100 and d["quote"]
            and d["sections"][:1] == ["Important"], 5)
        want_rows = [["Linus", False], ["Grace", True], ["<b>Mallory</b>", True]]
        if dawn["rows"] != want_rows or dawn["sections"] != ["Important", "Since last night"]:
            return fail(f"the mail panel did not list the fixture's mail: {dawn}")
        if dawn["injected"]:
            return fail(f"a sender's markup was rendered as HTML: {dawn}")
        # A pick a deep run found below the newest rows is listed under Important all the
        # same; a ranked mail opened since (read) is not. Put back as the fake answered
        # after, so the legs below see the fixture.
        deep = until(lambda: cdp.evaluate(
            "import('./morning.js').then((m) => { const k = (p) => `${p.date}|${p.from}|${p.subject}`;"
            " const old = {date: '2026-09-01T08:00:00+00:00', from: 'Deep Pick',"
            "  subject: 'from a deep run', account: 'me@example.com', body: 'x'};"
            " const read = {...old, from: 'Read Pick', read: true};"
            " m.mailRanked({keys: [k(read), k(old)], picks: [read, old]});"
            " const rows = [...document.querySelectorAll("
            "  '#mail-list .mail-section, #mail-list .mail-from')].map((e) => e.textContent);"
            " const linus = " + json.dumps(MORNING_VIEW["mail"]["accounts"][0]["messages"][1]) + ";"
            " m.mailRanked({keys: [k(linus)]}); return rows; })"),
            lambda v: isinstance(v, list) and "Deep Pick" in v, 5)
        if not isinstance(deep, list) or deep[:3] != ["Important", "Deep Pick", "Since last night"]:
            return fail(f"a pick below the newest rows was not listed alone under Important: {deep}")
        # Important grouped by person (the heading's toggle): every pick of the first ten
        # senders, each sender once over its mails; ungrouped, ten mails. Three from one
        # sender among thirteen senders leave room for twelve mails, not ten.
        grouped = until(lambda: cdp.evaluate(
            "import('./morning.js').then(async (m) => { const k = (p) => `${p.date}|${p.from}|${p.subject}`;"
            " const pick = (from, n) => ({date: `2026-09-0${n}T08:00:00+00:00`, from,"
            "  subject: `about ${n}`, account: 'me@example.com', body: 'x'});"
            " const picks = [pick('Jo', 1), pick('Di', 2), pick('Jo', 3), pick('Jo', 4),"
            "  ...[...Array(11)].map((_, i) => pick(`P${i}`, 5))];"
            " m.mailRanked({keys: picks.map(k), picks});"
            " const read = () => ({sections: [...document.querySelectorAll('#mail-list .mail-section')]"
            "   .map((e) => e.textContent),"
            "  people: [...document.querySelectorAll('#mail-list .mail-person .mail-from')].map((e) => e.textContent),"
            "  grouped: document.querySelectorAll('#mail-list .mail-row.in-group').length,"
            "  rows: document.querySelectorAll('#mail-list .mail-row').length,"
            "  near: document.querySelectorAll('#mail-list .mail-row.in-group.near').length,"
            "  subjects: [...document.querySelectorAll('#mail-list .mail-subject')].map((e) => e.textContent)});"
            " const flat = read();"
            " const t = document.querySelector('#mail-list .mail-group-toggle'); if (!t) return {flat};"
            " const r = t.getBoundingClientRect();"
            " const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === t;"
            # Why it is out of reach when it is: the list hidden (evening, the Waiting tab) or the page.
            " const why = {phase: document.body.dataset.phase, listHidden: document.getElementById('mail-list').hidden,"
            "  waitingHidden: document.getElementById('waiting-list').hidden,"
            "  page: document.querySelector('#modes button.active')?.dataset.mode};"
            " t.click(); const on = read();"
            # A sender's name folds their mails shut and opens them again.
            " const jo = () => document.querySelector('#mail-list .mail-person');"
            " jo().click(); const shut = {...read(), expanded: jo().getAttribute('aria-expanded')};"
            " jo().click(); const open = {...read(), expanded: jo().getAttribute('aria-expanded')};"
            " document.querySelector('#mail-list .mail-group-toggle').click(); const off = read();"
            # Two picks from two senders: grouped, mail rated just under the bar fills the room,
            # a new sender as their own person, one from Jo under Jo; flat, it never shows.
            " m.mailRanked({keys: [k(picks[0]), k(picks[1])], picks: picks.slice(0, 2),"
            "  near: [pick('Ne', 6), pick('Jo', 7)]}); const flatNear = read();"
            " document.querySelector('#mail-list .mail-group-toggle').click(); const filled = read();"
            " document.querySelector('#mail-list .mail-group-toggle').click();"
            " const linus = " + json.dumps(MORNING_VIEW["mail"]["accounts"][0]["messages"][1]) + ";"
            " m.mailRanked({keys: [k(linus)]}); return {flat, on, off, hit, why, flatNear, filled, shut, open}; })"),
            lambda v: isinstance(v, dict) and "on" in v, 5)
        if not isinstance(grouped, dict) or not grouped.get("hit"):
            return fail(f"the Important heading's group toggle is missing or covered: {grouped}")
        on, flat, off = grouped["on"], grouped["flat"], grouped["off"]
        if on["people"][:2] != ["Jo", "Di"] or len(on["people"]) != 10 or on["grouped"] != 12:
            return fail(f"grouped by person, Important did not list ten senders and their twelve picks: {on}")
        shut, opened = grouped["shut"], grouped["open"]
        if shut["people"] != on["people"] or shut["grouped"] != 9 or shut["expanded"] != "false":
            return fail(f"clicking a sender did not fold their three mails under the name: {shut}")
        if opened["grouped"] != 12 or opened["expanded"] != "true":
            return fail(f"clicking a folded sender did not open their mails again: {opened}")
        if on["sections"][:1] != ["Important"] or flat["people"] or flat != off:
            return fail(f"the toggle changed the heading's text or did not switch back: {grouped}")
        filled, flat_near = grouped["filled"], grouped["flatNear"]
        if filled["people"] != ["Jo", "Di", "Ne"] or filled["grouped"] != 4 or filled["near"] != 2:
            return fail(f"grouped, mail just under the bar did not fill the free senders: {filled}")
        if {"about 6", "about 7"} & set(flat_near["subjects"]) or flat_near["near"]:
            return fail(f"one row per mail, mail under the bar was listed as Important: {flat_near}")
        # The done button at an Important row's right: reachable, it takes that mail off at once
        # and the eleventh pick moves up; a read pick never holds one of the ten places.
        done = until(lambda: cdp.evaluate(
            "import('./morning.js').then((m) => { const k = (p) => `${p.date}|${p.from}|${p.subject}`;"
            " const pick = (n) => ({date: `2026-09-${String(n).padStart(2, '0')}T08:00:00+00:00`,"
            "  from: `S${n}`, subject: `about ${n}`, account: 'me@example.com', body: 'x'});"
            " const picks = [{...pick(1), read: true}, ...[...Array(11)].map((_, i) => pick(i + 2))];"
            " m.mailRanked({keys: picks.map(k), picks});"
            " const from = () => [...document.querySelectorAll('#mail-list .mail-row')]"
            "  .filter((r) => r.querySelector('.mail-done')).map((r) => r.querySelector('.mail-from').textContent);"
            " const before = from();"
            " const b = document.querySelector('#mail-list .mail-done'); if (!b) return {before};"
            " const r = b.getBoundingClientRect(), row = b.closest('.mail-row').getBoundingClientRect();"
            " const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === b;"
            " const inside = r.right <= row.right && r.left > row.left + row.width / 2;"
            " const reader = document.querySelectorAll('.reader, dialog[open]').length;"
            " b.click(); const after = from();"
            " const opened = document.querySelectorAll('.reader, dialog[open]').length !== reader;"
            " const s3 = [...document.querySelectorAll('#mail-list .mail-row')].find((r) =>"
            "  r.querySelector('.mail-done') && r.querySelector('.mail-from').textContent === 'S3');"
            " s3?.click(); const viewed = !!document.querySelector('#reader[open]'), kept = from();"
            " document.getElementById('reader')?.close();"
            " const linus = " + json.dumps(MORNING_VIEW["mail"]["accounts"][0]["messages"][1]) + ";"
            " m.mailRanked({keys: [k(linus)]}); return {before, after, hit, inside, opened, viewed, kept}; })"),
            lambda v: isinstance(v, dict) and "after" in v, 5)
        if not isinstance(done, dict) or not done.get("hit") or not done.get("inside"):
            return fail(f"the done button is missing, covered or not at the row's right: {done}")
        if done["before"] != [f"S{n}" for n in range(2, 12)]:
            return fail(f"a read pick held a place under Important, or the ten were wrong: {done}")
        if done["after"] != [f"S{n}" for n in range(3, 13)] or done["opened"]:
            return fail(f"the done button did not take the mail off and move the next one up: {done}")
        if not until(lambda: MAIL_DISMISSES, bool, 5) or MAIL_DISMISSES[0] != {
                "type": "mail.dismiss", "key": "2026-09-02T08:00:00+00:00|S2|about 2", "how": "button"}:
            return fail(f"the done button did not tell the gateway: {MAIL_DISMISSES}")
        # Opening an Important mail is only looking at it: it stays, unread, until its ✓.
        if not done["viewed"] or done["kept"] != done["after"] or len(MAIL_DISMISSES) != 1:
            return fail(f"opening an Important mail took it off the list: {done} {MAIL_DISMISSES}")
        # Hovering a mail shows the start of its text, as text (the fixture's body holds markup);
        # a mail with no text has no hover.
        time.sleep(0.3)  # the closed reader's pointerover first, as at the name's letters
        cdp.evaluate(
            "(() => { const rows = [...document.querySelectorAll('#mail-list .mail-row')];"
            " rows.find((r) => r.textContent.includes('Mallory'))"
            "  ?.dispatchEvent(new PointerEvent('pointerover', {bubbles: true})); })()")
        peek = until(lambda: cdp.evaluate(
            "(() => { const t = document.getElementById('tip'); const grace = [...document"
            " .querySelectorAll('#mail-list .mail-row')].find((r) => r.textContent.includes('Grace'));"
            " return {on: !!t?.classList.contains('on'), text: t?.textContent, tags: t?.children.length,"
            " bare: !!grace && !grace.title && !grace.dataset.tip}; })()"),
            lambda v: isinstance(v, dict) and v["on"], 5)
        cdp.evaluate("document.body.dispatchEvent(new PointerEvent('pointerover', {bubbles: true}))")
        if not isinstance(peek, dict) or not peek["on"] or peek["tags"] or not peek["bare"] \
                or peek["text"] != "Dear Ada,\n<script>alert(1)</script><b>bold</b>":
            return fail(f"hovering a mail did not show the start of its text: {peek}")
        # The heading's ↻ runs the rating job now: it says so while it waits, and a newer
        # rating hands the button back.
        sent = len(jobs_frames)
        pressed = cdp.evaluate(
            "(() => { const b = document.getElementById('mail-refresh'); if (!b || b.hidden) return null;"
            " b.click(); return {off: b.disabled,"
            " heading: document.getElementById('mail-synced').textContent}; })()")
        started = until(lambda: jobs_frames[sent:], bool, 5)
        if not pressed or not pressed["off"] or pressed["heading"] != "rating now…" \
                or started != [{"type": "jobs.start", "job": "morning-brief"}]:
            return fail(f"the mail heading's refresh did not start the rating job: {pressed} {started}")
        back = until(lambda: cdp.evaluate(
            "import('./morning.js').then((m) => { const linus = "
            + json.dumps(MORNING_VIEW["mail"]["accounts"][0]["messages"][1]) + ";"
            " m.mailRanked({keys: [`${linus.date}|${linus.from}|${linus.subject}`],"
            "  at: '2099-01-01T00:00:00+00:00'});"
            " const b = document.getElementById('mail-refresh');"
            " return {off: b.disabled, heading: document.getElementById('mail-synced').textContent}; })"),
            lambda v: isinstance(v, dict) and not v["off"], 5)
        if not isinstance(back, dict) or back["off"] or back["heading"] == "rating now…":
            return fail(f"a newer rating did not end the refresh: {back}")
        if not all(dawn["fit"][k] for k in ("line", "centred", "clear")):
            return fail(f"the day line does not span its stage at its own size, the block is"
                        f" off centre, or the time, the handles or the quote overlap: {dawn['fit']}")
        # The line is handed the day's timed events (the all-day one has no place on it)
        # and sunset, as minutes since midnight.
        handed = until(lambda: cdp.evaluate("import('./morning.js').then((m) => m.dayLineState())"),
                       lambda v: isinstance(v, dict) and v["events"], 5)
        if handed["events"] != [{"from": 540, "to": 555}] or handed["sunset"] != 19 * 60 + 7:
            return fail(f"the day line was not handed the timed event and sunset: {handed}")
        if handed["playing"]:
            return fail(f"music is playing before the day line's draw counts: {handed}")
        # Pointing at the event's block shows a card over it: its title as text, its
        # hours and length, above the line and inside the stage; pointing away hides it.
        block = cdp.evaluate("""import('./morning.js').then((m) => {
          const s = m.dayLineState(), g = s.geom, r = document.getElementById('day-line')
            .getBoundingClientRect(), e = s.events[0];
          const x = (v) => g.pad + (s.w - 2 * g.pad) * (v - g.start) / (24 * 60 - g.start);
          return {x: r.left + (x(e.from) + Math.max(x(e.from) + 6, x(e.to))) / 2,
                  y: r.top + g.base - 4, line: r.top + g.base}; })""")
        card_state = ("(() => { const c = document.getElementById('day-card'),"
                      " b = c.getBoundingClientRect(), s = c.parentElement.getBoundingClientRect();"
                      " return {shown: !c.hidden && b.height > 0, text: c.innerText,"
                      " markup: !!c.querySelector('i'), bottom: b.bottom, left: b.left,"
                      " right: b.right, stage: [s.left, s.right, s.top]}; })()")
        cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=block["x"], y=block["y"])
        card = until(lambda: cdp.evaluate(card_state), lambda c: c["shown"], 5)
        if (not card["shown"] or "<i>Standup</i>" not in card["text"] or card["markup"]
                or "09:00–09:15 · 15 min" not in card["text"]):
            return fail(f"pointing at the day line's event did not show its card: {card}")
        if (card["bottom"] > block["line"] or card["left"] < card["stage"][0]
                or card["right"] > card["stage"][1] or card["bottom"] < card["stage"][2]):
            return fail(f"the day line's card is not above the line inside its stage: {card} {block}")
        # The whole Today panel with the card up, graded by eye: the card over its block,
        # and the journal box at the panel's foot, the greeting and brief midway above it.
        panel = cdp.evaluate("(() => { const r = document.querySelector('.dawn-stage')"
                             ".closest('section').getBoundingClientRect(); return {x: r.x, y: r.y,"
                             " width: r.width, height: r.height, scale: 1}; })()")
        (Path(tempfile.gettempdir()) / "cockpit-day-card.png").write_bytes(base64.b64decode(
            cdp.call("Page.captureScreenshot", format="png", clip=panel)["data"]))
        # Clicking the block opens its card in place, never the reader: the calendar, the
        # answer and the description as literal text, still over the line in its stage.
        def click(x, y):
            for t in ("mousePressed", "mouseReleased"):
                cdp.call("Input.dispatchMouseEvent", type=t, x=x, y=y, button="left", clickCount=1)
        open_state = card_state[:-7] + (", open: c.classList.contains('open'),"
                                        " imgs: c.querySelectorAll('img').length,"
                                        " reader: document.getElementById('reader').open, top: b.top,"
                                        " clip: (({top, bottom}) => [top, bottom])(c.closest('.panel-body, .dawn')"
                                        ".getBoundingClientRect())}; })()")
        click(block["x"], block["y"])
        opened_card = until(lambda: cdp.evaluate(open_state), lambda c: c["open"], 5)
        if (not opened_card["open"] or opened_card["reader"] or opened_card["imgs"]
                or "Calendar" not in opened_card["text"] or "Work" not in opened_card["text"]
                or "Tentative" not in opened_card["text"]
                or "Notes <img src=x> end" not in opened_card["text"]):
            return fail(f"clicking the day line's event did not open its details in the card: {opened_card}")
        # It takes whichever side of the line has room, whole inside the panel's body.
        if (opened_card["top"] < block["line"] < opened_card["bottom"]
                or opened_card["top"] < opened_card["clip"][0] or opened_card["bottom"] > opened_card["clip"][1]
                or opened_card["left"] < opened_card["stage"][0] or opened_card["right"] > opened_card["stage"][1]):
            return fail(f"the day line's open card covers the line or leaves its panel: {opened_card}")
        (Path(tempfile.gettempdir()) / "cockpit-day-card-open.png").write_bytes(base64.b64decode(
            cdp.call("Page.captureScreenshot", format="png", clip=panel)["data"]))
        # Pointing away leaves it open; the same block again folds it to the glance.
        cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=block["x"], y=block["line"] + 60)
        time.sleep(0.3)
        if not cdp.evaluate(open_state)["open"]:
            return fail("pointing away from an open day card closed it")
        click(block["x"], block["y"])
        folded = until(lambda: cdp.evaluate(open_state), lambda c: not c["open"], 5)
        if folded["open"] or not folded["shown"] or "Calendar" in folded["text"]:
            return fail(f"clicking the open card's block did not fold it back to a glance: {folded}")
        # A click elsewhere on the page closes an open card.
        click(block["x"], block["y"])
        until(lambda: cdp.evaluate(open_state), lambda c: c["open"], 5)
        click(opened_card["stage"][0] + 4, opened_card["stage"][2] + 4)
        away = until(lambda: cdp.evaluate(open_state), lambda c: not c["shown"], 5)
        if away["shown"]:
            return fail(f"a click away from an open day card left it up: {away}")
        cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=block["x"], y=block["y"])
        until(lambda: cdp.evaluate(card_state), lambda c: c["shown"], 5)
        cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=block["x"], y=block["line"] + 60)
        gone = until(lambda: cdp.evaluate(card_state), lambda c: not c["shown"], 5)
        if gone["shown"]:
            return fail(f"pointing away from the day line's event left its card up: {gone}")
        # Hiding it redraws the block lowered: let that frame land before counting.
        cdp.evaluate("new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)))")
        # At rest the line shows nothing that moves faster than a minute, so it presents
        # at most one frame in 2s: under XWayland each presented frame copies the whole
        # window whatever it draws.
        cdp.evaluate("window.__lineDraws = 0; const c = CanvasRenderingContext2D.prototype;"
                     " const o = c.clearRect; c.clearRect = function (...a) {"
                     " if (this.canvas.id === 'day-line') window.__lineDraws++;"
                     " return o.apply(this, a); }")
        time.sleep(2)
        draws = cdp.evaluate("window.__lineDraws")
        if draws > 1:
            return fail(f"an idle day line drew {draws} times in 2s, wanted at most 1")
        # Music draws every frame, the spectrum rising from the line. The window reports
        # it (haiMusic); the legs below run with it on, so their zero counts mean frozen.
        draws = cdp.evaluate("""new Promise((done) => {
          window.haiMusic({playing: true, src: 'none'}); window.__lineDraws = 0;
          setTimeout(() => done(window.__lineDraws), 1000); })""")
        if draws < 20:
            return fail(f"with music playing the day line drew {draws} times in 1s, wanted 20 or more")
        # Typing in the journal stops it: a canvas frame costs WebKitGTK far more than
        # a keystroke, and the keys queued behind the line's.
        focused = cdp.evaluate("(() => { const e = document.getElementById('journal-entry');"
                               " e.focus(); window.__lineDraws = 0;"
                               " return document.activeElement === e; })()")
        time.sleep(1)
        draws = cdp.evaluate("(() => { const n = window.__lineDraws;"
                             " document.getElementById('journal-entry').blur(); return n; })()")
        if not focused or draws:
            return fail(f"the day line drew {draws} times in 1s while the journal had the focus"
                        f" (focused: {focused}), wanted 0")
        # A resize with the focus held still redraws it once: a canvas resized is
        # cleared, and a frozen line stayed blank.
        resized = cdp.evaluate("""new Promise((done) => {
          const e = document.getElementById('journal-entry'); e.focus();
          const stage = document.getElementById('day-line').parentElement;
          window.__lineDraws = 0; stage.style.width = (stage.offsetWidth - 40) + 'px';
          setTimeout(() => { const n = window.__lineDraws;
            stage.style.width = ''; e.blur();
            setTimeout(() => done({n}), 300); }, 1000);  // the restore's own frame lands first
        })""")
        if not 1 <= resized["n"] <= 3:
            return fail(f"the day line drew {resized['n']} times in 1s after a resize while the"
                        " journal had the focus, wanted 1 to 3")
        # So does edit mode: the panels' drags repaint the page behind it. Counted once the
        # header has taken edit mode's buttons: that refit resizes the line, which earns one frame.
        cdp.evaluate("document.body.dataset.edit = '1'")
        time.sleep(0.5)
        cdp.evaluate("window.__lineDraws = 0")
        time.sleep(1)
        draws = cdp.evaluate("(() => { const n = window.__lineDraws;"
                             " delete document.body.dataset.edit; return n; })()")
        if draws:
            return fail(f"the day line drew {draws} times in 1s in edit mode, wanted 0")
        # And a scroll, anywhere on the page: each of its frames repaints the
        # scroller on the CPU, and the line's frames queued ahead of the wheel's.
        draws = cdp.evaluate("""new Promise((done) => {
          const main = document.querySelector('main'); let n = 0;
          main.dispatchEvent(new Event('scroll'));
          window.__lineDraws = 0;
          const t = setInterval(() => {
            main.dispatchEvent(new Event('scroll'));
            if (++n === 20) { clearInterval(t); done(window.__lineDraws); }
          }, 50);
        })""")
        cdp.evaluate("window.haiMusic({playing: false, src: 'none'})")
        if draws:
            return fail(f"the day line drew {draws} times in 1s of scrolling, wanted 0")
        if not dawn["head_wired"] or dawn["track"] not in dawn["head_music"]:
            return fail(f"the music deck is not in the header: {dawn}")
        if dawn["brief"] \
                or not dawn["note"].startswith("2 new since last night, across 2 inboxes. "):
            return fail("the night's mail is not counted in the mail panel, and only there:"
                        f" brief {dawn['brief']!r}, note {dawn['note']!r}")
        if (dawn["direction"] != BRIEF["dawn"]["text"] or dawn["injected_brief"]
                or dawn["quote"] != BRIEF["dawn"]["quote"]["text"]
                or dawn["by"] != "Ada <u>L.</u>, Notes <s>1</s>"):
            return fail(f"the direction or the quote did not render as plain text: {dawn}")
        # A long brief scrolls inside its eight-line cap instead of growing the page.
        capped = cdp.evaluate("(() => { const e = document.getElementById('direction-text');"
                              " const was = e.textContent; e.textContent = 'A line of the brief.\\n'.repeat(40);"
                              " const lh = parseFloat(getComputedStyle(e).lineHeight);"
                              " const v = {h: e.clientHeight, full: e.scrollHeight, lh,"
                              "  scrolls: getComputedStyle(e).overflowY};"
                              " e.textContent = was; return v; })()")
        if not (capped["scrolls"] == "auto" and capped["full"] > capped["h"]
                and capped["h"] <= 8 * capped["lh"] + 1):
            return fail(f"a long brief was not capped at eight lines with a scrollbar: {capped}")
        # Week, Needs you and How you chatted each swap the direction for their text, asked
        # for only when pressed, and pressing the lit one (it reads "Today") brings it back.
        if any(a["part"] in ("week", "chats", "conduct") for a in BRIEF_ASKS):
            return fail(f"a swapped-in text was asked for before its button: {BRIEF_ASKS}")
        swap_state = ("(() => { const lit = [...document.querySelectorAll('#direction .brief-swap')]"
                      " .filter((b) => b.getAttribute('aria-pressed') === 'true');"
                      " const tick = document.getElementById('direction-switch');"
                      " return {lit: lit.map((b) => b.dataset.swap), labels: lit.map((b) => b.textContent),"
                      " shown: [...document.querySelectorAll('#direction .brief-swap')]"
                      " .filter((b) => !b.hidden).map((b) => b.dataset.swap),"
                      " text: document.getElementById('direction-text').textContent,"
                      " markup: document.querySelectorAll('#direction-text b').length,"
                      " tick: !tick.hidden, ticked: tick.querySelector('input').checked,"
                      " quote: !document.getElementById('direction-quote').hidden}; })()")
        for part in ("week", "chats", "conduct"):
            cdp.evaluate(f"document.getElementById('direction-{part}').click()")
            swapped = until(lambda: cdp.evaluate(swap_state),
                            lambda v, p=part: v["text"] == BRIEF[p]["text"], 5)
            chat = part != "week"
            if (swapped["text"] != BRIEF[part]["text"] or swapped["markup"] or swapped["quote"]
                    or swapped["lit"] != [part] or swapped["labels"] != ["Today"]
                    or swapped["shown"] != ["week", "chats", "conduct"]
                    or swapped["tick"] != chat or (chat and not swapped["ticked"])
                    or not any(a["part"] == part and not a.get("force") for a in BRIEF_ASKS)):
                return fail(f"the {part} button did not show its text as plain text: {swapped}")
        # Unticking stops the reading and says so; ticking it again reads.
        cdp.evaluate("document.getElementById('direction-switch').querySelector('input').click()")
        off = until(lambda: cdp.evaluate(swap_state), lambda v: "off" in v["text"], 5)
        if (BRIEF_SWITCHES[-1:] != [{"type": "brief.switch", "part": "conduct", "on": False}]
                or "off" not in off["text"] or off["ticked"]):
            return fail(f"unticking How you chatted did not switch it off: {off}, {BRIEF_SWITCHES}")
        cdp.evaluate("document.getElementById('direction-switch').querySelector('input').click()")
        on = until(lambda: cdp.evaluate(swap_state),
                   lambda v: v["text"] == BRIEF["conduct"]["text"], 5)
        if (BRIEF_SWITCHES[-1:] != [{"type": "brief.switch", "part": "conduct", "on": True}]
                or on["text"] != BRIEF["conduct"]["text"] or not on["ticked"]):
            return fail(f"ticking How you chatted did not switch it back on: {on}, {BRIEF_SWITCHES}")
        # The number beside it sets how many chats are read, sent with the tick as it stands.
        cdp.evaluate("(() => { const n = document.querySelector('#direction-switch input[type=number]');"
                     " n.value = '30'; n.dispatchEvent(new Event('change')); })()")
        sent = until(lambda: BRIEF_SWITCHES[-1:], lambda v: v and v[0].get("chats") == 30, 5)
        if sent != [{"type": "brief.switch", "part": "conduct", "on": True, "chats": 30}]:
            return fail(f"the chat count was not sent with the tick: {BRIEF_SWITCHES}")
        box = cdp.evaluate("(() => { const r = document.getElementById('direction')"
                           ".getBoundingClientRect(); return {x: r.x, y: r.y, width: r.width,"
                           " height: r.height, scale: 1}; })()")
        Path("/tmp/cockpit-selftest-chat-swap.png").write_bytes(base64.b64decode(
            cdp.call("Page.captureScreenshot", format="png", clip=box)["data"]))
        cdp.evaluate("document.getElementById('direction-conduct').click()")
        back = cdp.evaluate(swap_state)
        if back["text"] != BRIEF["dawn"]["text"] or back["lit"] or back["tick"] or not back["quote"]:
            return fail(f"pressing Today did not bring the direction back: {back}")
        if not dawn["hello"].endswith(", Ada.") or "three.example" not in dawn["note"]:
            return fail(f"no greeting by name, or no note for the account kept online: {dawn}")
        if "ada@four.example refused the login" not in dawn["note"]:
            return fail(f"no note for the engine account that refused its login: {dawn}")
        # A row opens its body in the reader, the stranger's markup as text.
        cdp.evaluate("[...document.querySelectorAll('#mail-list .mail-row')]"
                     ".find((r) => r.querySelector('.mail-from').textContent"
                     " === '<b>Mallory</b>').click()")
        opened = until(lambda: cdp.evaluate(
            "(() => { const r = document.getElementById('reader'),"
            " b = document.getElementById('reader-body'); return {open: r.open,"
            " title: document.getElementById('reader-title').textContent,"
            " body: b.textContent, injected: b.querySelectorAll('script, b').length,"
            " dimmed: [...document.querySelectorAll('#mail-list .mail-row.read .mail-from')]"
            "  .some((f) => f.textContent === '<b>Mallory</b>')}; })()"),
            lambda o: o["open"] and MAIL_SEEN, 5)
        cdp.evaluate("document.getElementById('reader').close()")
        # An agenda event opens its details in the reader, the description as literal text.
        cdp.evaluate("[...document.querySelectorAll('#agenda-list .mail-row')]"
                     ".find((r) => r.querySelector('.mail-from').textContent"
                     " === '<i>Standup</i>').click()")
        event = until(lambda: cdp.evaluate(
            "(() => { const r = document.getElementById('reader'),"
            " b = document.getElementById('reader-body'); return {open: r.open,"
            " title: document.getElementById('reader-title').textContent,"
            " sub: document.getElementById('reader-sub').textContent,"
            " body: b.textContent, imgs: b.querySelectorAll('img').length}; })()"),
            lambda o: o["open"] and o["title"] == "<i>Standup</i>", 5)
        cdp.evaluate("document.getElementById('reader').close()")
        if (event["title"] != "<i>Standup</i>" or "Notes <img src=x> end" not in event["body"]
                or event["imgs"] or "Tentative" not in event["body"]
                or event["sub"] != "09:00–09:15 · Work"):
            return fail(f"an agenda event did not open its details as text in the reader: {event}")
        if (not opened["open"] or opened["title"] != "<img src=x onerror=alert(1)>"
                or opened["body"] != "Dear Ada,\n<script>alert(1)</script><b>bold</b>"
                or opened["injected"]):
            return fail(f"a mail row did not open its body as text in the reader: {opened}")
        want_seen = {"type": "mail.seen", "connector": "imap", "account": "ada@two.example",
                     "uid": "41", "uidvalidity": "7"}
        if MAIL_SEEN != [want_seen] or not opened["dimmed"]:
            return fail(f"opening an unread engine message did not mark it read: "
                        f"{MAIL_SEEN} {opened}")
        # Adding an inbox: the form opens, its button is the thing under its own
        # centre, and pressing it sends the connect and shows the answer.
        add = until(lambda: cdp.evaluate(
            "(() => { const d = document.getElementById('mail-add');"
            " if (d.hidden) document.getElementById('mail-plus').click();"
            " const b = document.querySelector('#mail-add-form .mail-add-go');"
            " b.scrollIntoView({block: 'center', behavior: 'instant'});"
            " const r = b.getBoundingClientRect();"
            " return {w: r.width, hit: document.elementFromPoint(r.x + r.width / 2,"
            "  r.y + r.height / 2) === b}; })()"), lambda a: a["w"] > 0 and a["hit"], 5)
        if not (add["w"] > 0 and add["hit"]):
            return fail(f"the add-an-inbox button is not reachable: {add}")
        cdp.evaluate(
            "(() => { const f = document.getElementById('mail-add-form').elements;"
            " f.email.value = 'ada@five.example'; f.password.value = 'app pw';"
            " document.querySelector('#mail-add-form .mail-add-go').click(); })()")
        added = until(lambda: cdp.evaluate(
            "document.getElementById('mail-add-status').textContent"),
            lambda t: "is connected" in t, 5)
        want_connect = {"type": "mail.connect", "email": "ada@five.example",
                        "password": "app pw", "host": ""}
        if MAIL_CONNECTS != [want_connect] or not added.startswith("ada@five.example is connected"):
            return fail(f"the add-an-inbox form did not connect: {MAIL_CONNECTS} {added!r}")
        # The mail heading's "+" sits clear of the fetch time and of the "?", and the
        # form it opened shows; shot with the notification cards off the corner.
        plus_js = (
            "(() => { const r = (s) => document.querySelector(s).getBoundingClientRect();"
            " const p = r('#mail-plus');"
            " const hit = (s) => { if (!document.querySelector(s)) return false;"
            "  const o = r(s);"
            "  return !(p.right <= o.left || o.right <= p.left"
            " || p.bottom <= o.top || o.bottom <= p.top); };"
            " return {w: p.width, synced: hit('#mail-synced'),"
            " doc: hit('[data-surface=\"mail\"] .doc-btn'),"
            "  form: !document.getElementById('mail-add').hidden,"
            "  expanded: document.getElementById('mail-plus').getAttribute('aria-expanded')}; })()")
        plus = cdp.evaluate(plus_js)
        if not (plus["w"] > 0 and not plus["synced"] and not plus["doc"]
                and plus["form"] and plus["expanded"] == "true"):
            return fail(f"the mail '+' overlaps its neighbours or the form is not open: {plus}")
        cdp.evaluate("document.getElementById('notify-stack').style.display = 'none';"
                     " document.querySelector('[data-surface=\"mail\"]').scrollIntoView()")
        Path(tempfile.gettempdir(), "cockpit-mail-add.png").write_bytes(base64.b64decode(
            cdp.call("Page.captureScreenshot", format="png")["data"]))
        cdp.evaluate("document.getElementById('notify-stack').style.display = ''")
        cdp.evaluate("document.getElementById('mail-plus').click()")
        if cdp.evaluate(plus_js)["form"]:
            return fail("the mail '+' did not close the form again")
        if not dawn["quote_shown"]:
            return fail(f"the quote is not on screen inside the clock panel: {dawn}")
        if dawn["agenda"] != ["Birthdayall day", "<i>Standup</i>09:00–09:15",
                              "renew passportsince 10-01"]:
            return fail(f"the agenda did not list the day's events and due tasks: {dawn}")
        if not dawn["agenda_whole"]:
            return fail("the agenda's last row is hidden under the suggestions")
        if not dawn["agenda_one_scroll"]:
            return fail("the agenda's lists scroll on their own instead of with the panel")
        # The "+" under the agenda opens the form for a calendar HAI OS keeps itself; an add
        # lists it with its host and fetch time, a failed fetch shows its error, and a remove
        # arms on the first click and goes on the second. Reaching each control is graded by
        # elementFromPoint, and nothing may cross the panel's right edge (the scrollbar strip).
        cal_js = (
            "(() => { const q = (s) => document.querySelector(s);"
            " const hit = (el) => { el.scrollIntoView({block: 'center', behavior: 'instant'});"
            "  const r = el.getBoundingClientRect();"
            "  return r.width > 0 && document.elementFromPoint("
            "  r.x + r.width / 2, r.y + r.height / 2) === el; };"
            " const panel = q('[data-surface=\"agenda\"]').getBoundingClientRect();"
            " const inside = [...document.querySelectorAll('#cal-manage *')]"
            "  .filter((e) => e.checkVisibility())"
            "  .every((e) => e.getBoundingClientRect().right <= panel.right - 21);"
            " return {plus: hit(q('#cal-plus')), form: !q('#cal-manage').hidden, inside,"
            "  name: q('#cal-name').value, go: q('#cal-manage').hidden ? null : hit(q('.cal-go')),"
            "  rows: [...document.querySelectorAll('#cal-list .cal-row')]"
            "   .map((r) => r.textContent),"
            "  dels: [...document.querySelectorAll('#cal-list .cal-del')].map(hit),"
            "  hint: q('#cal-list .cal-hint')?.textContent || null,"
            "  status: q('#cal-status').textContent}; })()")
        opened = until(lambda: cdp.evaluate(cal_js), lambda c: c["plus"], 5)
        if not opened["plus"] or opened["form"]:
            return fail(f"the calendar '+' is missing or its form starts open: {opened}")
        cdp.evaluate("document.getElementById('cal-plus').click()")
        opened = until(lambda: cdp.evaluate(cal_js), lambda c: c["form"] and c["go"], 5)
        if not (opened["form"] and opened["go"] and opened["inside"]):
            return fail(f"the calendar form did not open usable inside the panel: {opened}")
        for name, address in (("Work", "https://calendar.example/work.ics"),
                              ("Broken", "webcal://calendar.example/broken.ics")):
            cdp.evaluate(
                "(() => { if (document.getElementById('cal-manage').hidden)"
                " document.getElementById('cal-plus').click();"
                " const f = document.getElementById('cal-form').elements;"
                f" f.name.value = {json.dumps(name)}; f.address.value = {json.dumps(address)};"
                " document.querySelector('.cal-go').click(); })()")
            listed = until(lambda: cdp.evaluate(cal_js), lambda c, n=name: any(
                r.startswith(n) for r in c["rows"]), 5)
            if not any(r.startswith(name) for r in listed["rows"]):
                return fail(f"the added calendar {name!r} is not listed: {listed}")
        want = [{"type": "calendars.add", "name": "Work", "address": "https://calendar.example/work.ics"},
                {"type": "calendars.add", "name": "Broken", "address": "webcal://calendar.example/broken.ics"}]
        if CALENDAR_ASKS != want or not listed["form"] or listed["name"]:
            return fail(f"the add form did not send its two adds and stay open, emptied: "
                        f"{CALENDAR_ASKS} {listed}")
        if (listed["rows"] != ["Work×calendar.example · fetched "
                               + listed["rows"][0].rsplit("fetched ", 1)[1],
                               "Broken×calendar.example · not fetched yetthe server answered 404"]
                or not all(listed["dels"]) or not listed["inside"]
                or "Add its calendar" not in (listed["hint"] or "")):
            return fail(f"the calendar rows are wrong, covered or cross the panel edge: {listed}")
        form_shot = shot.with_name("cockpit-agenda-calendars-form.png")
        cdp.evaluate("document.getElementById('cal-manage').scrollTop = 0")
        box = cdp.evaluate("(() => { const r = document.querySelector('[data-surface=\"agenda\"]')"
                           ".getBoundingClientRect(); return {x: r.x, y: r.y, width: r.width,"
                           " height: r.height, scale: 1}; })()")
        form_shot.write_bytes(base64.b64decode(
            cdp.call("Page.captureScreenshot", format="png", clip=box)["data"]))
        # Closed, the calendars take no line: only the + in the heading.
        cdp.evaluate("document.getElementById('cal-plus').click()")
        closed = cdp.evaluate(cal_js)
        if closed["form"] or not closed["plus"]:
            return fail(f"the + did not close the calendars box: {closed}")
        agenda_shot = shot.with_name("cockpit-agenda-calendars.png")
        agenda_shot.write_bytes(base64.b64decode(
            cdp.call("Page.captureScreenshot", format="png", clip=box)["data"]))
        cdp.evaluate("document.getElementById('cal-plus').click()")
        cdp.evaluate("document.querySelector('#cal-list .cal-del').click()")
        armed = until(lambda: cdp.evaluate(
            "document.querySelectorAll('#cal-list .cal-del.armed').length"), lambda n: n == 1, 5)
        if armed != 1 or len(CALENDAR_ASKS) != 2:
            return fail(f"the first click on a remove did not just arm it: {armed} {CALENDAR_ASKS}")
        cdp.evaluate("document.querySelector('#cal-list .cal-del').click()")
        gone = until(lambda: cdp.evaluate(cal_js), lambda c: len(c["rows"]) == 1, 5)
        want_remove = [{"type": "calendars.remove", "id": "c0ffee01"}]
        if CALENDAR_ASKS[2:] != want_remove or len(gone["rows"]) != 1:
            return fail(f"the second click did not remove the calendar: {CALENDAR_ASKS} {gone}")
        cdp.evaluate("document.querySelector('#cal-list .cal-del').click()")
        cdp.evaluate("document.querySelector('#cal-list .cal-del').click()")
        empty = until(lambda: cdp.evaluate(cal_js), lambda c: not c["rows"], 5)
        if empty["rows"]:
            return fail(f"the last calendar was not removed: {empty}")
        # Open, the box takes the panel's height from the day under it; the owner shuts it.
        cdp.evaluate("document.getElementById('cal-plus').click()")
        # A connected mailbox at a calendar provider is offered; "Add its calendar" sends the
        # account (no address, no password), and the row then names the account, not a host.
        offer_js = ("[...document.querySelectorAll('#cal-offers .cal-offer')]"
                    ".map((r) => r.textContent)")
        offered = cdp.evaluate(offer_js)
        if offered != ["ada@gmx.example.netAdd its calendar"]:
            return fail(f"the calendar form did not offer the connected GMX-type mailbox: {offered}")
        cdp.evaluate("document.querySelector('#cal-offers .cal-go').click()")
        dav = until(lambda: cdp.evaluate(cal_js), lambda c: any(
            r.startswith("ada@gmx.example.net") for r in c["rows"]), 5)
        want_dav = {"type": "calendars.add", "name": "ada@gmx.example.net",
                    "account": "ada@gmx.example.net"}
        if CALENDAR_ASKS[-1] != want_dav or not any(
                "ada@gmx.example.net · fetched" in r for r in dav["rows"]):
            return fail(f"Add its calendar did not send the account or list its row: "
                        f"{CALENDAR_ASKS[-1]} {dav}")
        if cdp.evaluate(offer_js) != []:
            return fail("an added mailbox is still offered")
        # With an account's calendar added, an iCal row offers "Copy into" its calendars; a
        # pick sends the pairing and the redrawn row keeps it chosen (calendar_mirror.py copies).
        cdp.evaluate(
            "(() => { if (document.getElementById('cal-manage').hidden)"
            " document.getElementById('cal-plus').click();"
            " const f = document.getElementById('cal-form').elements;"
            " f.name.value = 'Luma'; f.address.value = 'https://calendar.example/luma.ics';"
            " document.querySelector('.cal-go').click(); })()")
        copy_js = ("(() => { const s = document.querySelector('#cal-list .cal-copy select');"
                   " if (!s) return null; s.scrollIntoView({block: 'center', behavior: 'instant'});"
                   " const r = s.getBoundingClientRect();"
                   " return {id: s.closest('.cal-row').dataset.id, value: s.value, options: [...s.options].map((o) => o.textContent),"
                   "  hit: document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === s,"
                   "  right: r.right <= document.querySelector('[data-surface=\"agenda\"]')"
                   "   .getBoundingClientRect().right - 21}; })()")
        choice = until(lambda: cdp.evaluate(copy_js), lambda c: c is not None and c["hit"], 5)
        want_options = ["not copied", "ada@gmx.example.net · Personal", "ada@gmx.example.net · Events"]
        if not choice or choice["options"] != want_options or choice["value"] != "" \
                or not choice["hit"] or not choice["right"]:
            return fail(f"the iCal row's Copy into is missing, wrong or covered: {choice}")
        if cdp.evaluate("document.querySelector('#cal-list .cal-hint')") is not None:
            return fail("the Copy into hint stays once an account's calendar is added")
        cdp.evaluate(
            "(() => { const s = document.querySelector('#cal-list .cal-copy select');"
            " s.selectedIndex = 2; s.dispatchEvent(new Event('change')); })()")
        picked = until(lambda: cdp.evaluate(copy_js), lambda c: c and c["value"] != "", 5)
        want_copy = {"type": "calendars.copy", "id": choice["id"],
                     "account": "ada@gmx.example.net", "calendar": "Events"}
        if CALENDAR_ASKS[-1] != want_copy or not choice["id"] \
                or picked["value"] != json.dumps(["ada@gmx.example.net", "Events"],
                                                 separators=(",", ":")):
            return fail(f"Copy into did not send the pairing or keep it chosen: "
                        f"{CALENDAR_ASKS[-1]} {picked}")
        copy_shot = shot.with_name("cockpit-agenda-calendars-copy.png")
        copy_shot.write_bytes(base64.b64decode(
            cdp.call("Page.captureScreenshot", format="png", clip=box)["data"]))
        # The mail form shows the calendar box only for such an address.
        cal_box = cdp.evaluate(
            "(() => { const f = document.getElementById('mail-add-form').elements;"
            " const seen = (v) => { f.email.value = v; f.email.dispatchEvent(new Event('input'));"
            "  return !document.getElementById('mail-add-cal').hidden; };"
            " const out = [seen('ada@gmx.example.net'), seen('ada@five.example')];"
            " f.email.value = ''; f.email.dispatchEvent(new Event('input')); return out; })()")
        if cal_box != [True, False]:
            return fail(f"the mail form's calendar box shows for the wrong addresses: {cal_box}")
        print(f"ok calendars add, list, copy into and remove; shots {agenda_shot} {form_shot} "
              f"{copy_shot}", flush=True)
        # Suggested events sit under the agenda as text, a bad link drawn without
        # its href; ✓ is the thing under its own centre and sends the answer.
        suggest = until(lambda: cdp.evaluate(
            "(() => { const l = document.getElementById('suggest-list');"
            " const yes = l.querySelector('.suggest[data-id=\"p1\"] .suggest-yes');"
            " yes.scrollIntoView({block: 'center', behavior: 'instant'});"
            " const r = yes.getBoundingClientRect();"
            " return {shown: !l.hidden && l.checkVisibility(),"
            " titles: [...l.querySelectorAll('.suggest-title')].map((a) => a.textContent),"
            " hrefs: [...l.querySelectorAll('.suggest-title')].map((a) => a.getAttribute('href')),"
            " injected: l.querySelectorAll('b, i').length,"
            " clash: l.querySelector('.suggest[data-id=\"p1\"] .mail-subject').textContent,"
            " sections: [...l.querySelectorAll('.mail-section')].map((s) => s.textContent),"
            " hit: document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === yes,"
            " links: [...document.querySelectorAll('#dawn-links a')]"
            "  .map((a) => a.textContent)}; })()"),
            lambda d: d["shown"] and d["hit"]
            and (not HAVE_PROSPECTS or "Sources" in d["links"]), 5)
        if (not suggest["shown"] or not suggest["hit"] or suggest["injected"]
                or suggest["titles"] != ["<b>BruSec</b> meetup", "Serres Royales", "Royal Palace"]
                or suggest["hrefs"] != ["https://brusec.example/", None, "https://palace.example/"]
                or suggest["clash"] != "Brussels · free · clashes with Dinner 18:30"
                or suggest["sections"] != ["Suggested", "Coming up"]
                or suggest["links"] != ["Instructions", *(["Sources"] if HAVE_PROSPECTS else []),
                                        "Tasks"]):
            return fail(f"the suggestions or the links did not render as text: {suggest}")
        cdp.evaluate("document.querySelector('.suggest[data-id=\"p1\"] .suggest-yes').click()")
        left = until(lambda: cdp.evaluate(
            "[...document.querySelectorAll('#suggest-list .suggest')].map((r) => r.dataset.id)"),
            lambda ids: "p1" not in ids, 5)
        if PROSPECT_ANSWERS != [("p1", "accepted")] or left != ["p2", "a1"]:
            return fail(f"accepting a suggestion did not answer it: {PROSPECT_ANSWERS} {left}")
        # Instructions opens the library on the tab the prospecting notes are listed under.
        cdp.evaluate("[...document.querySelectorAll('#dawn-links a')]"
                     ".find((a) => a.textContent === 'Instructions').click()")
        sources = until(lambda: cdp.evaluate(
            "(() => ({open: document.getElementById('reader').open,"
            " tab: document.querySelector('#reader .reader-tab.on')?.textContent}))()"),
            lambda r: r["open"] and r["tab"] == "Instructions", 5)
        cdp.evaluate(CLOSE_READER)
        if not sources["open"] or sources["tab"] != "Instructions":
            return fail(f"Instructions did not open the library on Instructions: {sources}")
        # Sources, beside it, opens the Prospects panel on top on its Sources tab; Home stays.
        if not HAVE_PROSPECTS:
            skip_prospects("Sources link")
        else:
            cdp.evaluate("document.querySelector('#prospects-tabs [data-tab=\"news\"]').click();"
                         " [...document.querySelectorAll('#dawn-links a')]"
                         ".find((a) => a.textContent === 'Sources').click()")
            sites = until(lambda: cdp.evaluate(
                "[document.body.dataset.mode, !document.getElementById('prospects-sources').hidden,"
                " document.querySelector('[data-surface=\"prospects\"]').checkVisibility(),"
                " document.querySelector('dialog.lift[open]')?.dataset.panel ?? null]"),
                lambda v: v[1] and v[2] and v[3] == "prospects", 5)
            cdp.evaluate("window.haiPanels.close('prospects')")
            if sites != ["morning", True, True, "prospects"]:
                return fail(f"Sources did not open the Prospects panel on top on Sources: {sites}")
        if dawn["weather"] != "18° drizzle, 15–23°, rain 100%":
            return fail(f"the weather line is wrong: {dawn['weather']!r}")
        if not re.fullmatch(r"\d\d:\d\d", dawn["clock"]) or dawn["line"] < 100:
            return fail(f"the clock or its day line did not draw: {dawn}")
        # Two ticks rewrite nothing that did not change; a minute or the day turning
        # inside the window accounts for at most two writes.
        rewrites = cdp.evaluate(
            "new Promise((r) => { let n = 0; const o = new MutationObserver((m) => { n += m.length; });"
            " for (const id of ['dawn-clock', 'dawn-date', 'dawn-hello'])"
            "  o.observe(document.getElementById(id), {childList: true, characterData: true, subtree: true});"
            " setTimeout(() => { o.disconnect(); r(n); }, 2200); })")
        if rewrites > 2:
            return fail(f"the clock tick rewrote unchanged text {rewrites} times in two ticks")
        tracks = dict(re.findall(r'src: "(music/[a-z0-9-]+\.mp3)", title: "([^"]+)"',
                                 (HERE / "morning.js").read_text()))
        shipped = {f"music/{p.name}" for p in (HERE / "music").glob("*.mp3")}
        if len(tracks) < 3 or dawn["track"] not in tracks.values() or set(tracks) != shipped:
            return fail(f"the playlists and the files beside the page differ: {tracks} {shipped}")
        print(f"ok morning   {len(dawn['rows'])} mail rows, brief {dawn['brief']!r}, "
              f"deck {dawn['track']!r}", flush=True)
        # The evening: pinning the phase turns the same page over within a
        # tick — the day in the mail panel's place, the brief summing it, and a
        # journal entry reaching the gateway as typed.
        # A server restarted with the journal on clears the page's "off" line.
        journal_on = cdp.evaluate(
            f"import('./morning.js').then(m => {{ const v = {json.dumps(MORNING_VIEW)};"
            " m.morningRead({...v, objective: {on: false, text: ''}});"
            " const off = document.getElementById('journal-status').textContent;"
            " m.morningRead({...v, objective: {on: true, text: ''}});"
            " return [off, document.getElementById('journal-status').textContent]; })")
        if not journal_on or not journal_on[0].startswith("The journal is off") or journal_on[1]:
            return fail(f"the journal's off line outlived the server turning it on: {journal_on}")
        # Before 17:00 the same box takes the day's objective, its own section.
        aim = "Ship the objective box."
        cdp.evaluate(f"(() => {{ const t = document.getElementById('journal-entry');"
                     f" t.value = {json.dumps(aim)}; t.dispatchEvent(new Event('input'));"
                     " t.dispatchEvent(new Event('blur')); })()")
        objective = until(lambda: cdp.evaluate(
            "[document.getElementById('journal-ask').textContent,"
            " document.getElementById('journal-status').textContent]"),
            lambda st: st[1].startswith("Saved"), 5)
        if OBJECTIVE_SAVES != [aim] or JOURNAL_SAVES or "objective" not in objective[0]:
            return fail(f"the morning's objective did not reach the gateway as its own section: "
                        f"{OBJECTIVE_SAVES} {JOURNAL_SAVES} {objective}")
        cdp.evaluate("localStorage.setItem('pronis.phase', 'dusk')")
        dusk = until(lambda: cdp.evaluate(
            "(() => ({rows: [...document.querySelectorAll('#day-list .mail-row .mail-from')]"
            "  .map((r) => r.textContent),"
            " repos: [...document.querySelectorAll('#day-list .day-repo-head')]"
            "  .map((r) => r.textContent),"
            " resumes: [...document.querySelectorAll('#day-list .day-repo-resume')]"
            "  .map((r) => r.textContent),"
            " overall: document.querySelector('#day-list .day-overall')?.textContent,"
            " opened: [...document.querySelectorAll('#day-list details.day-repo')]"
            "  .map((d) => d.open),"
            " shown_rows: [...document.querySelectorAll('#day-list .mail-row')]"
            "  .filter((r) => r.checkVisibility()).length,"
            " injected_work: document.querySelectorAll('#day-list img').length,"
            " note: document.querySelector('#day-list .mail-row .mail-subject')?.textContent,"
            " mail: !document.getElementById('mail-list').hidden,"
            " synced: !document.getElementById('mail-synced').hidden,"
            " journal: !document.getElementById('journal').hidden,"
            " reflection: document.getElementById('reflection-text').textContent,"
            " reflection_shown: !document.getElementById('reflection').hidden,"
            " direction_shown: !document.getElementById('direction').hidden,"
            " injected_brief: document.querySelectorAll('#reflection img').length,"
            " brief: document.getElementById('dawn-brief').textContent,"
            " plus: ['mail-plus', 'cal-plus'].map((id) =>"
            "  document.getElementById(id).checkVisibility()),"
            " track: document.getElementById('deck-title').textContent}))()"),
            lambda d: (d["journal"] and len(d["rows"]) >= 7 and d["reflection"]
                       and d.get("overall")), 5)
        # Connecting an account is not tied to the time of day (2026-11-02: no + after 17:00).
        if dusk["plus"] != [True, True]:
            return fail(f"the evening hid the mail or calendar +: {dusk['plus']}")
        cdp.evaluate("document.getElementById('mail-plus').click()")
        evening_form = until(lambda: cdp.evaluate(
            "document.getElementById('mail-add-form').checkVisibility()"), bool, 5)
        if evening_form is not True:
            return fail("the mail + did not open its form in the evening")
        cdp.evaluate("document.getElementById('mail-plus').click()")
        want_day = ["feat: one", "fix: two", "docs: three", "konsole", "brave", "konsole: hai-os",
                    "1 coding and research run"]
        want_repos = ["hai-os: 2 commits, 3 files +40 −2$0.25 paid$12.40 API equiv.2k local tokens",
                      "loci: 1 commit, 1 file +5 −0"]
        if (dusk["resumes"] != ["One and two <img src=x> landed.", "docs: three"]
                or dusk["overall"] != "Two repos <b>moved</b>." or dusk["injected_work"]
                or dusk["opened"] != [False, False] or dusk["shown_rows"] != 5):
            return fail(f"the repositories are not closed lines carrying their summary: {dusk}")
        cdp.evaluate("document.querySelector('#day-list details.day-repo > summary').click()")
        commit_rows = until(lambda: cdp.evaluate(
            "[...document.querySelectorAll('#day-list .mail-row')]"
            ".filter((r) => r.checkVisibility()).length"), lambda n: n == 7, 5)
        if commit_rows != 7:
            return fail(f"opening a repository did not show its two commits: {commit_rows} rows")
        if (dusk["rows"][:7] != want_day or dusk["repos"] != want_repos
                or dusk["note"] != "why one" or dusk["mail"] or dusk["synced"]
                or not dusk["journal"]):
            return fail(f"the evening did not show the day in the mail's place: {dusk}")
        if dusk["brief"] != "3 h 05 at the desk, 3 commits across 2 repositories.":
            return fail(f"the evening brief did not sum the day: {dusk['brief']!r}")
        if (dusk["reflection"] != BRIEF["dusk"]["text"] or dusk["injected_brief"]
                or not dusk["reflection_shown"] or dusk["direction_shown"]):
            return fail(f"the reflection did not render as plain text above the journal: {dusk}")
        # The same buttons sit under the reflection in the evening.
        evening = cdp.evaluate("[...document.querySelectorAll('.brief-swap')]"
                               ".filter((b) => !b.hidden).map((b) => b.id)")
        if evening != ["reflection-week", "reflection-chats", "reflection-conduct"]:
            return fail(f"the evening does not offer Week, Needs you and How you chatted: {evening}")
        asks = [(a["part"], a.get("force")) for a in BRIEF_ASKS]
        if ("dawn", False) not in asks or ("dusk", False) not in asks:
            return fail(f"the page did not ask the gateway for each part's text: {BRIEF_ASKS}")
        cdp.evaluate("document.getElementById('reflection-again').click()")
        until(lambda: [a.get("force") for a in BRIEF_ASKS], lambda f: True in f, 5)
        if True not in [a.get("force") for a in BRIEF_ASKS]:
            return fail(f"the regenerate button did not ask for a new text: {BRIEF_ASKS}")
        # The regenerate's answer redraws the reflection, box and all: wait until it
        # has landed (the pencil hides while the text is pending) or, on a busy box,
        # it arrives after the pencil's click and takes the open box away.
        settled = until(lambda: cdp.evaluate(
            "(() => !document.getElementById('reflection-edit').hidden"
            " && document.getElementById('reflection-text').textContent)()"),
            lambda v: v == BRIEF["dusk"]["text"], 10)
        if settled != BRIEF["dusk"]["text"]:
            return fail(f"the regenerated reflection never came back: {settled!r}")
        # The pencil opens the model's words in a box; Enter sends the owner's own,
        # Shift+Enter is a line break inside them, and markup stays text.
        cdp.evaluate("document.getElementById('reflection-edit').click()")
        opened = until(lambda: cdp.evaluate(
            "(() => { const t = document.querySelector('#reflection .brief-edit');"
            " return t && document.activeElement === t ? t.value : null; })()"), lambda v: v, 5)
        if opened != BRIEF["dusk"]["text"]:
            state = cdp.evaluate(
                "(() => { const t = document.querySelector('#reflection .brief-edit'),"
                " a = document.activeElement;"
                " return {box: !!t, focus: a && (a.id || a.className || a.tagName),"
                " page_focused: document.hasFocus(), mode: document.body.dataset.mode,"
                " span_hidden: document.getElementById('reflection-text').hidden,"
                " pencil_hidden: document.getElementById('reflection-edit').hidden}; })()")
            return fail(f"the reflection's pencil opened no box holding its text: "
                        f"{opened!r} {state}")
        mine = "My <b>own</b> words."
        cdp.evaluate(f"(() => {{ const t = document.querySelector('#reflection .brief-edit');"
                     f" t.value = {json.dumps(mine)};"
                     " t.dispatchEvent(new KeyboardEvent('keydown',"
                     " {key: 'Enter', bubbles: true})); })()")
        reflected = until(lambda: cdp.evaluate(
            "[document.getElementById('reflection-text').textContent,"
            " document.querySelectorAll('#reflection .brief-edit, #reflection b').length]"),
            # The page shows the text as it sends; the fake's thread records it a moment later.
            lambda st: st[0] == mine and bool(BRIEF_EDITS), 5)
        if [(e["part"], e["text"]) for e in BRIEF_EDITS] != [("dusk", mine)] \
                or reflected != [mine, 0]:
            return fail(f"the edited reflection did not reach the gateway or the page as text: "
                        f"{BRIEF_EDITS} {reflected}")
        # A line typed into the note in Obsidian shows once the page is back on screen.
        TODAY_NOTE["journal"] = "Typed in Obsidian."
        cdp.evaluate("document.querySelector('#modes button[data-mode=\"cockpit\"]').click()")
        until(lambda: cdp.evaluate("document.body.dataset.mode"), lambda m: m == "cockpit", 5)
        cdp.evaluate("document.querySelector('#modes button[data-mode=\"morning\"]').click()")
        pulled = until(lambda: cdp.evaluate("document.getElementById('journal-entry').value"),
                       lambda v: v == TODAY_NOTE["journal"], 5)
        if pulled != TODAY_NOTE["journal"]:
            return fail(f"the Morning page back on screen did not read the note's journal again: {pulled!r}")
        entry = "A <b>good</b> day.\nTwo lines."
        cdp.evaluate(f"(() => {{ const t = document.getElementById('journal-entry');"
                     f" t.value = {json.dumps(entry)}; t.dispatchEvent(new Event('input')); }})()")
        # No button: a pause in typing saves it.
        saved = until(lambda: cdp.evaluate(
            "[document.getElementById('journal-status').textContent,"
            " document.getElementById('journal-entry').value]"),
            lambda st: st[0].startswith("Saved as"), 5)
        # Leaving the box after that save sends nothing more: the text is the note's.
        cdp.evaluate("document.getElementById('journal-entry').dispatchEvent(new Event('blur'))")
        time.sleep(0.3)
        # The box keeps the text after a save, to go on editing it.
        if JOURNAL_SAVES != [entry] or saved[1] != entry:
            return fail(f"the journal entry did not reach the gateway as typed, or left the box: "
                        f"{JOURNAL_SAVES} {saved}")
        # Typed on while a save is out, then turned to the morning before its answer:
        # the answer cleared the evening's whole draft, so the words after the sent
        # text were gone when the box turned back.
        tail = entry + "\nAnd a third."
        cdp.evaluate(f"(() => {{ const t = document.getElementById('journal-entry');"
                     f" t.value = {json.dumps(entry + ' more')}; t.dispatchEvent(new Event('blur'));"
                     f" t.value = {json.dumps(tail)}; t.dispatchEvent(new Event('input'));"
                     " document.getElementById('phase-flip').click(); })()")
        until(lambda: len(JOURNAL_SAVES), lambda n: n >= 2, 5)
        time.sleep(0.3)
        cdp.evaluate("document.getElementById('phase-flip').click()")
        turned = until(lambda: cdp.evaluate("document.getElementById('journal-entry').value"),
                       lambda v: v == tail, 5)
        if turned != tail:
            return fail(f"turning the box over while a save was out lost what was typed after it: {turned!r}")
        # The memory review: the agenda's place shows today's facts, markup as
        # text, the suggestion preselected, and one click sends the ticked texts.
        memory = until(lambda: cdp.evaluate(
            "(() => ({shown: !document.getElementById('memory').hidden,"
            " agenda: !document.getElementById('agenda-list').hidden,"
            " heading: document.querySelector('[data-surface=\"agenda\"] h2')"
            ".firstChild.textContent.trim(),"
            " load: document.getElementById('memory-load').textContent,"
            " texts: [...document.querySelectorAll('#memory-list .memory-text')]"
            "  .map((e) => e.textContent),"
            " ticked: [...document.querySelectorAll('#memory-list input')].map((b) => b.checked),"
            " injected: document.querySelectorAll('#memory-list img, #memory-list b').length}))()"),
            lambda m: len(m["texts"]) == 2, 5)
        if (memory["texts"] != [f["text"] for f in MEMORY_VIEW["today"]] or memory["injected"]
                or memory["ticked"] != [False, True] or not memory["shown"] or memory["agenda"]
                or memory["heading"] != "Memory today"
                or memory["load"] != "8 facts, 412 characters in every prompt."):
            return fail("the memory review did not render as plain text with the "
                        f"suggestion preselected: {memory}")
        if MEMORY_ARCHIVES:
            return fail(f"facts were archived before the owner clicked: {MEMORY_ARCHIVES}")
        (shot.with_name("cockpit-selftest-dusk-memory.png")).write_bytes(
            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        # ⛶ spreads the review over the whole page, its list uncapped, and puts it back.
        grow = ("(() => { const b = document.getElementById('agenda-max'); b.click();"
                " const p = b.closest('.panel').getBoundingClientRect();"
                " return {pressed: b.getAttribute('aria-pressed'), w: p.width, h: p.height,"
                " vw: innerWidth, vh: innerHeight,"
                " cap: getComputedStyle(document.getElementById('memory-list')).maxHeight}; })()")
        big = cdp.evaluate(grow)
        (shot.with_name("cockpit-selftest-dusk-memory-max.png")).write_bytes(
            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        small = cdp.evaluate(grow)
        if (big["pressed"] != "true" or big["w"] != big["vw"] or big["h"] != big["vh"]
                or big["cap"] != "none" or small["pressed"] != "false"
                or small["w"] >= small["vw"]):
            return fail(f"the memory review's ⛶ did not fill the page and put it back: "
                        f"{big} {small}")
        cdp.evaluate("document.getElementById('memory-archive').click()")
        until(lambda: MEMORY_ARCHIVES, bool, 5)
        if MEMORY_ARCHIVES != [["Dentist is tomorrow at nine"]]:
            return fail(f"Archive selected did not send the ticked facts: {MEMORY_ARCHIVES}")
        archived = until(lambda: cdp.evaluate(
            "[document.getElementById('memory-status').textContent,"
            " document.querySelectorAll('#memory-list input').length]"),
            lambda st: st[0] == "Archived 1.", 5)
        if archived != ["Archived 1.", 1]:
            return fail(f"the archived fact stayed on the page: {archived}")
        # Under the facts, one card per open change, oldest first: kind, title as text, buttons
        # by state, a long diff collapsed. Cancel arms on its first click, runs on its second.
        cards = until(lambda: cdp.evaluate(
            "[...document.querySelectorAll('#proposals-list .prop')].map((c) => ({"
            " id: c.dataset.id, kind: c.querySelector('.prop-kind').textContent,"
            " title: c.querySelector('.prop-title').textContent,"
            " buttons: [...c.querySelectorAll('.prop-btn')].map((b) => b.textContent),"
            " injected: c.querySelectorAll('img, b, i').length,"
            " review: c.querySelector('.prop-review')?.className,"
            " reviewText: c.querySelector('.prop-review')?.textContent,"
            " classes: [...c.querySelectorAll('.dl')].map((l) => l.className.replace('dl dl-', '')"
            "  .replace(' dl-extra', '+')),"
            " extraShown: [...c.querySelectorAll('.dl-extra')]"
            "  .some((l) => l.checkVisibility())}))"),
            lambda c: len(c) == 6, 5)
        if ([c["kind"] for c in cards] != ["skill", "skill", "page", "repo", "skill", "skill"]
                or [c["title"] for c in cards][1:] != ["Skill <b>tea</b>", "A measured number",
                                                       "Merge hai-coder/run-7", "html-to-md",
                                                       "pdf-tables"]
                or [c["buttons"] for c in cards] != [["Keep"], ["Keep", "Cancel"],
                                                     ["Keep", "Cancel"], ["Approve", "Reject"],
                                                     ["Approve", "Approve and share", "Reject"],
                                                     ["Approve", "Reject"]]
                or any(c["injected"] for c in cards)
                or cards[1].get("review") != "prop-review junk" or "review" in cards[3]
                or cards[1].get("reviewText")
                != "likely junkFifty copies of one <i>line</i>, no instructions."
                or cards[1]["classes"][:4] != ["file", "file", "hunk", "add"]
                or cards[1]["classes"][-1] != "del+" or cards[1]["extraShown"]
                or cards[3]["classes"] != ["hunk", "del", "add"]):
            return fail(f"the proposal cards did not render as specified: {cards}")
        keep_all = "(() => { const b = document.getElementById('proposals-keep-all');" \
            " return b.checkVisibility() ? b.textContent : null; })()"
        if cdp.evaluate(keep_all) != "Keep all 3 live changes":
            return fail(f"Keep all did not offer the three live changes: {cdp.evaluate(keep_all)!r}")
        cdp.evaluate(
            "(() => { const h = document.querySelector('.prop-head');"
            " const pb = h.closest('.panel-body');"
            " pb.scrollTo({top: pb.scrollTop + h.getBoundingClientRect().top"
            " - pb.getBoundingClientRect().top, behavior: 'instant'}); })()")
        time.sleep(0.5)
        (shot.with_name("cockpit-selftest-dusk-proposals.png")).write_bytes(
            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        cdp.evaluate("document.querySelector('#proposals-list .prop-cancel')"
                     ".scrollIntoView({block: 'center', behavior: 'instant'})")
        time.sleep(0.3)
        (shot.with_name("cockpit-selftest-dusk-proposals-button.png")).write_bytes(
            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        target = cdp.evaluate(
            "(() => { const b = document.querySelector('#proposals-list .prop-cancel');"
            " const r = b.getBoundingClientRect(); const hit = document.elementFromPoint("
            "r.x + r.width / 2, r.y + r.height / 2);"
            " return {shown: b.checkVisibility(), hit: hit === b,"
            " at: hit ? hit.tagName + '.' + hit.className : null}; })()")
        if not (target["shown"] and target["hit"]):
            return fail(f"the Cancel button is not visible or is covered: {target}")
        cdp.evaluate("document.querySelector('#proposals-list .prop-more').click()")
        if not cdp.evaluate("[...document.querySelectorAll('#proposals-list .dl-extra')]"
                            ".every((l) => l.checkVisibility())"):
            return fail("Show all did not reveal the rest of the diff")
        cdp.evaluate("document.querySelector('#proposals-list .prop-cancel').click()")
        armed = until(lambda: cdp.evaluate(
            "document.querySelector('#proposals-list .prop-cancel').textContent"),
            lambda t: "again" in t, 5)
        if PROPOSAL_ACTS or "again" not in armed:
            return fail(f"Cancel acted on its first click: {PROPOSAL_ACTS} {armed!r}")
        cdp.evaluate("document.querySelector('#proposals-list .prop-cancel').click()")
        until(lambda: PROPOSAL_ACTS, bool, 5)
        left = until(lambda: cdp.evaluate(
            "document.querySelectorAll('#proposals-list .prop').length"), lambda n: n == 5, 5)
        if PROPOSAL_ACTS != [("skill-20261012T090000-aaaaaaaa", "cancel")] or left != 5:
            return fail(f"the second click did not cancel the skill: {PROPOSAL_ACTS} {left}")
        # Keep all arms on its first click and keeps every live change on its second.
        cdp.evaluate("document.getElementById('proposals-keep-all').click()")
        armed = until(lambda: cdp.evaluate(keep_all), lambda t: t and "again" in t, 5)
        if len(PROPOSAL_ACTS) != 1 or armed != "Keep all 2? Click again":
            return fail(f"Keep all acted on its first click: {PROPOSAL_ACTS} {armed!r}")
        cdp.evaluate("document.getElementById('proposals-keep-all').click()")
        left = until(lambda: cdp.evaluate(
            "document.querySelectorAll('#proposals-list .prop').length"), lambda n: n == 3, 5)
        if PROPOSAL_ACTS[1:] != [(None, "keep-applied")] or left != 3 or cdp.evaluate(keep_all):
            return fail(f"Keep all did not keep the live changes: {PROPOSAL_ACTS} {left}")
        # Approve and share publishes to other people: it arms first, then sends its own verb.
        share = "[...document.querySelectorAll('#proposals-list .prop-btn')]" \
            ".find((b) => b.textContent.startsWith('Approve and share'))"
        cdp.evaluate(f"{share}.click()")
        armed = until(lambda: cdp.evaluate(f"{share}?.textContent"), lambda t: t and "again" in t, 5)
        if len(PROPOSAL_ACTS) != 2 or armed != "Approve and share? Click again":
            return fail(f"Approve and share acted on its first click: {PROPOSAL_ACTS} {armed!r}")
        cdp.evaluate(f"{share}.click()")
        left = until(lambda: cdp.evaluate(
            "document.querySelectorAll('#proposals-list .prop').length"), lambda n: n == 2, 5)
        if PROPOSAL_ACTS[2:] != [("skill-20261012T190000-eeeeeeee", "approve-share")] or left != 2:
            return fail(f"Approve and share did not send its verb: {PROPOSAL_ACTS} {left}")
        # The review's file row opens the avatar library's editor on that file.
        cdp.evaluate("document.querySelector('#memory [data-doc=\"soul\"]').click()")
        opened = until(lambda: cdp.evaluate(
            "(() => { const t = document.querySelector('#reader-body textarea');"
            " return t ? t.value : null; })()"), bool, 5)
        if opened != SOUL_VIEW["text"]:
            return fail(f"the memory review's SOUL.md did not open its editor: {opened!r}")
        cdp.evaluate(CLOSE_READER)
        # The evening's journal takes its room from the space round the time, never from
        # the page: the box stays whole inside the panel and the day line still spans it.
        dusk_fit = cdp.evaluate(
            "(() => { const f = " + DAWN_FIT + ", j = document.getElementById('journal')"
            " .getBoundingClientRect(),"
            " p = document.getElementById('dawn').getBoundingClientRect();"
            " return {...f, journal: j.height >= 84 && j.bottom <= p.bottom + 1,"
            " box: Math.round(document.querySelector('#journal textarea').getBoundingClientRect().height),"
            # The room left over goes over and under the greeting and brief, not into the box.
            " above: Math.round(document.querySelector('.day-nav').getBoundingClientRect().top"
            " - document.querySelector('.dawn-stage').getBoundingClientRect().bottom),"
            " below: (() => { let e = document.getElementById('journal').previousElementSibling;"
            " while (e && !e.getClientRects().length) e = e.previousElementSibling;"
            " return Math.round(j.top - e.getBoundingClientRect().bottom); })()}; })()")
        if not all(dusk_fit[k] for k in ("line", "centred", "journal")) or not 84 <= dusk_fit["box"] <= 200 \
                or abs(dusk_fit["above"] - dusk_fit["below"]) > 10:
            return fail(f"the evening's day line or journal does not fit the Today panel: {dusk_fit}")
        time.sleep(0.3)
        (shot.with_name("cockpit-selftest-dusk.png")).write_bytes(
            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        # Earlier days: "previous" shows yesterday as it was stored (the kept reflection, the
        # day's note read-only, its commits and calendar, no mail), the day before that says
        # nothing was kept, and neither is written into the page's same-day copy.
        PAST_VIEW = (
            "(() => ({date: document.getElementById('day-label').dataset.date,"
            " label: document.getElementById('day-label').textContent,"
            " next_off: document.getElementById('day-next').disabled,"
            " today_shown: document.getElementById('day-today').checkVisibility(),"
            " reflection: document.getElementById('reflection-text').textContent,"
            " reflection_shown: !document.getElementById('reflection').hidden,"
            " direction_shown: !document.getElementById('direction').hidden,"
            " direction: document.getElementById('direction-text').textContent,"
            # Morning left, evening right, on one row: measured from the two texts themselves.
            " side: (() => { const m = document.getElementById('direction-text').getBoundingClientRect(),"
            " e = document.getElementById('reflection-text').getBoundingClientRect();"
            " return m.width > 0 && e.width > 0 && m.right <= e.left && Math.abs(m.top - e.top) < 2; })(),"
            " buttons: [...document.querySelectorAll('#reflection button, #direction button,"
            " #memory-archive, #proposals-list, #proposals-foot')].filter((b) => b.checkVisibility())"
            "  .map((b) => b.id),"
            " note: document.getElementById('journal-entry').value,"
            " read_only: document.getElementById('journal-entry').readOnly,"
            " hint: document.getElementById('journal-entry').placeholder,"
            " status: document.getElementById('journal-status').textContent,"
            " mail_shown: !document.getElementById('mail-list').hidden,"
            " day: [...document.querySelectorAll('#day-list .mail-section,"
            " #day-list .day-repo-head')]"
            "  .map((e) => e.textContent),"
            " agenda: [...document.querySelectorAll('#agenda-list .mail-from')]"
            "  .map((e) => e.textContent),"
            " kept: Object.keys(localStorage).filter((k) => k.startsWith('pronis.morning.last.'))"
            "  .map((k) => localStorage.getItem(k)).join('')}))()")
        # The page names yesterday from its clock at the click, so the fake and this check
        # take theirs now, not at import: a gate crossing midnight read one day off.
        # shortcut: a midnight between these two lines still reds; pin the page's clock then.
        global YESTERDAY, TWO_DAYS_AGO
        YESTERDAY, TWO_DAYS_AGO = (
            (datetime.now() - timedelta(days=n)).strftime("%Y-%m-%d") for n in (1, 2))
        cdp.evaluate("document.getElementById('day-prev').click()")
        # The reflection and the agenda come from two answers: wait for both, or the
        # agenda is read while it still shows today's (it failed runs that way).
        past = until(lambda: cdp.evaluate(PAST_VIEW),
                     lambda v: v["reflection"] == PAST_TEXT and v["agenda"] == ["Past standup"],
                     5)
        if (past["date"] != YESTERDAY or past["next_off"] or not past["reflection_shown"]
                or not past["today_shown"]
                or not past["direction_shown"] or not past["side"]
                or past["direction"] != "No morning direction was kept for that day."
                or past["buttons"] != ["direction-chats", "reflection-week", "reflection-conduct"]
                or past["mail_shown"]
                or past["note"] != PAST_NOTE or past["read_only"]
                or past["hint"] != "Add to that day's journal"
                or past["day"] != ["Work", "hai-os: 1 commit, 1 file +2 −0"]
                or past["agenda"] != ["Past standup"]):
            return fail(f"previous did not show yesterday as it was stored: {past}")
        if (YESTERDAY[:4] not in past["label"] or str(int(YESTERDAY[8:])) not in past["label"]
                or past["label"] == "Today"):
            return fail(f"the page does not say which day it is on: {past['label']!r}")
        if PAST_TEXT in past["kept"] or PAST_NOTE in past["kept"] or "past: one" in past["kept"]:
            return fail("an earlier day was written into the page's same-day copy")
        # Its Week button asks for that day's own week and shows it in the evening's place.
        cdp.evaluate("document.getElementById('reflection-week').click()")
        week_seen = until(lambda: cdp.evaluate(PAST_VIEW), lambda v: v["reflection"] == PAST_WEEK, 5)
        if (week_seen["reflection"] != PAST_WEEK
                or not any(a.get("part") == "week" and a["date"] == YESTERDAY for a in PAST_ASKS)
                or cdp.evaluate("document.getElementById('reflection-week').textContent") != "That day"):
            return fail(f"a past day's Week button did not show that day's week: {week_seen}")
        cdp.evaluate("document.getElementById('reflection-week').click()")
        until(lambda: cdp.evaluate(PAST_VIEW), lambda v: v["reflection"] == PAST_TEXT, 5)
        # Its chat buttons read that day's chats, each on its own side: what needed him that
        # morning on the left, how he chatted that day on the right.
        for button, side, text in (("direction-chats", "direction", PAST_CHATS),
                                   ("reflection-conduct", "reflection", PAST_CONDUCT)):
            cdp.evaluate(f"document.getElementById('{button}').click()")
            seen = until(lambda: cdp.evaluate(PAST_VIEW), lambda v, s=side, t=text: v[s] == t, 5)
            part = button.split("-")[1]
            if (seen[side] != text or seen["reflection" if side == "direction" else "direction"]
                    not in (PAST_TEXT, "No morning direction was kept for that day.")
                    or not any(a.get("part") == part and a["date"] == YESTERDAY for a in PAST_ASKS)
                    or cdp.evaluate(f"document.getElementById('{button}').textContent") != "That day"):
                return fail(f"a past day's {part} button did not show that day's: {seen}")
            cdp.evaluate(f"document.getElementById('{button}').click()")
            until(lambda: cdp.evaluate(PAST_VIEW), lambda v: v["reflection"] == PAST_TEXT
                  and v["direction"] == "No morning direction was kept for that day.", 5)
        # That day's journal takes a line on its own note, and none of it reaches today's draft.
        added = PAST_NOTE + "\nA walk after."
        cdp.evaluate(f"(() => {{ const t = document.getElementById('journal-entry');"
                     f" t.value = {json.dumps(added)}; t.dispatchEvent(new Event('input'));"
                     " t.dispatchEvent(new Event('blur')); })()")
        edited = until(lambda: cdp.evaluate(
            "[document.getElementById('journal-status').textContent,"
            " Object.keys(localStorage).filter((k) => k.startsWith('pronis.journal.'))"
            "  .map((k) => localStorage.getItem(k)).join('')]"),
            lambda v: v[0].startswith("Saved"), 5)
        if (PAST_JOURNAL_SAVES != [{"type": "journal.save", "text": added, "base": PAST_NOTE,
                                    "date": YESTERDAY}]
                or edited[0] != f"Saved to {YESTERDAY}.md in the Daily Journal."
                or "A walk after." in edited[1]):
            return fail(f"an earlier day's journal edit did not reach that day's note alone: "
                        f"{PAST_JOURNAL_SAVES} {edited}")
        cdp.evaluate("document.getElementById('day-prev').click()")
        gone = until(lambda: cdp.evaluate(PAST_VIEW),
                     lambda v: v["date"] == TWO_DAYS_AGO and not v["agenda"]
                     and v["reflection"] == "No brief was kept for that day.", 5)
        if (gone["reflection"] != "No brief was kept for that day."
                or gone["note"] or gone["agenda"]):
            return fail(f"a day with nothing kept did not say so: {gone}")
        asked = {(a["type"], a["date"]) for a in PAST_ASKS}
        if not {("morning", YESTERDAY), ("day", YESTERDAY), ("brief", YESTERDAY),
                ("brief", TWO_DAYS_AGO)} <= asked or {a["type"] for a in PAST_ASKS} & {"mail.rank"}:
            return fail(f"the page did not name the day in its requests: {PAST_ASKS}")
        cdp.evaluate("document.getElementById('day-label').scrollIntoView({block: 'center'})")
        time.sleep(0.3)
        (shot.with_name("cockpit-selftest-past-day.png")).write_bytes(
            base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        # One step forward with next, then straight home with Today.
        cdp.evaluate("document.getElementById('day-next').click()")
        until(lambda: cdp.evaluate(PAST_VIEW), lambda v: v["date"] == YESTERDAY, 5)
        cdp.evaluate("document.getElementById('day-today').click()")
        back = until(lambda: cdp.evaluate(PAST_VIEW),
                     lambda v: v["label"] == "Today" and v["reflection"] == mine, 5)
        if (not back["next_off"] or back["today_shown"] or back["read_only"] or back["note"] == PAST_NOTE
                or not back["day"] or not back["hint"]):
            return fail(f"next did not bring today back with its own journal box: {back}")
        print(f"ok past-day  previous shows {YESTERDAY}'s kept brief and note, "
              "next is off on today", flush=True)
        # The reconnect hands back the gateway's feed: a notice this page drew
        # live comes back marked `replay` and must not be drawn twice, while
        # one it missed while away is drawn once.
        def notice(seq, body, thread="session-replay", nid=None, **extra):
            return json.dumps({"type": "CUSTOM", "name": "notification",
                               "threadId": thread, "seq": seq, "timestamp": time.time(),
                               # Its own sender each, or the notices run together into one row.
                               "value": {"app": "Replay", "summary": body, "body": body, "id": nid},
                               **extra}).encode()
        send_frame(PAGE_SOCKET[0], notice(7, "drawn live"), mask=False)
        until(lambda: cdp.evaluate(REPLAY_ROWS), lambda r: r.get("drawn live") == 1, 5)
        # A page opened in the evening (every right click reloads it) asks for
        # the day and the memory as soon as its socket opens, not on the 5 min
        # refresh: drop the socket and read what the new connection asks for.
        # app.js reconnects after 1 s (backoff 500 doubled on close). The socket
        # shut is the live page's own, and only a connection opened after it counts.
        old_socket, known = PAGE_SOCKET[0], len(page_frames)
        old_socket.shutdown(socket.SHUT_RDWR)
        reopened = until(
            lambda: next((list(f) for f in page_frames[known:]
                          if PAGE_SOCKET[0] is not old_socket
                          and {"day", "memory.review", "work"} <= set(f)), []),
            bool, 30)
        # The work summaries too: an answer lost with the old socket is asked for
        # again, or the day's repositories stay on their dimmed subjects.
        if not {"day", "memory.review", "work"} <= set(reopened):
            later = [list(f) for f in page_frames[known:]]
            return fail(f"an evening page did not ask for the day, memory and work: {later}")
        send_frame(PAGE_SOCKET[0], notice(7, "drawn live", replay=True), mask=False)
        send_frame(PAGE_SOCKET[0], notice(8, "missed", replay=True), mask=False)
        replayed = until(lambda: cdp.evaluate(REPLAY_ROWS), lambda r: r.get("missed") == 1, 5)
        if replayed != {"drawn live": 1, "missed": 1}:
            return fail(f"the reconnect's feed replay drew rows twice or not at all: {replayed}")
        # A page reloaded mid-turn gets the tools back from the snapshot, each once,
        # and the ones the turn runs after the attach land in the same place.
        MID_TURN.append(True)
        old_socket = PAGE_SOCKET[0]
        old_socket.shutdown(socket.SHUT_RDWR)
        rows = until(lambda: [r for r in cdp.evaluate(TALK_THREAD) if r.get("tool") == "research"],
                     lambda t: len(t) >= 3 and t[-1]["state"] == "running", 30)
        MID_TURN.clear()
        if [r["state"] for r in rows or []] != ["done", "done", "running"] \
                or rows[0]["args"].count("extended") != 1 or "Researching" not in rows[0]["result"]:
            return fail(f"a reload mid-turn lost or doubled the tool lines: {rows}")
        # The reasoning the snapshot brought goes on being written into the same row.
        thoughts = until(lambda: [r for r in cdp.evaluate(TALK_THREAD)
                                  if r.get("tool") == "thinking"],
                         lambda t: len(t) >= 2, 10)
        if [(r["result"], r["state"], r["open"]) for r in thoughts or []] != [
                ("the page reloads in mid thought", "done", False),
                ("a new step", "writing", True)]:
            return fail(f"the thinking did not carry on over a reload: {thoughts}")
        print("ok reload    a turn's tools survive a reload mid-turn, each drawn once", flush=True)
        # Its own scope: main()'s names run on for thousands of lines past this leg.
        def stop_leg():
            # The same reply is still open: Send has become Stop, from the snapshot alone.
            button = until(lambda: cdp.evaluate(SEND_LABEL), lambda v: v == "Stop", 5)
            if button != "Stop":
                return fail(f"a reload during a reply did not show Stop: {button!r}")
            # Enter submits with no button: it must neither send nor stop nor lose the text.
            cdp.evaluate(SET_COMPOSE % json.dumps("typed during the reply"))
            cdp.evaluate(COMPOSE_ENTER)
            typed = until(lambda: cdp.evaluate(COMPOSE_VALUE), lambda v: v != "typed during the reply", 1)
            if typed != "typed during the reply" or "chat.stop" in page_frames[-1]:
                return fail(f"Enter during a reply acted on the turn: {typed!r}, {page_frames[-1][-4:]}")
            known = len(chat_frames)
            # The panel is not laid out in this leg, so the write is counted: the word Stop adds
            # must not land below the fold.
            cdp.evaluate("(() => { const t = document.querySelector('#transcript'); window.followed = 0;"
                         " Object.defineProperty(t, 'scrollTop', {configurable: true,"
                         " get: () => 0, set: () => { window.followed += 1; }}); })()")
            cdp.evaluate(PRESS_SEND)
            ended = until(lambda: cdp.evaluate(TALK_THREAD), lambda t: any(r.get("stopped") for r in t), 5)
            followed = cdp.evaluate("delete document.querySelector('#transcript').scrollTop, window.followed")
            if not followed:
                return fail(f"the word stopped landed below the fold: {followed}")
            if "chat.stop" not in page_frames[-1] or len(chat_frames) != known:
                return fail(f"pressing Stop did not send chat.stop alone: {page_frames[-1][-4:]}")
            bubbles = [r for r in ended or [] if r.get("stopped")]
            tools = [r for r in ended or [] if r.get("tool") == "research"]
            if len(bubbles) != 1 or "stopped" in bubbles[0]["text"] or tools[-1]["state"] != "stopped":
                return fail(f"the stopped reply did not read as stopped: {ended}")
            button = until(lambda: cdp.evaluate(SEND_LABEL), lambda v: v == "Send", 5)
            if button != "Send":
                return fail(f"Stop stayed on the button after the turn ended: {button!r}")
            # Nothing empty goes on to the model, in the page's history as in a snapshot's.
            STOPPED_TURN.append(True)
            def next_turn():
                known = len(chat_frames)
                cdp.evaluate(SET_COMPOSE % json.dumps("typed during the reply"))
                cdp.evaluate(PRESS_SEND)
                sent = until(lambda: chat_frames[known:], bool, 5)
                return (sent or [{}])[-1].get("messages") or []
            said = next_turn()
            if not said or not all(m["content"] for m in said):
                STOPPED_TURN.clear()
                return fail(f"the turn after a stopped reply carried an empty message: {said}")
            # Two user turns back to back read as one unanswered question: the stop goes in between.
            if said[-2:-1] != [{"role": "assistant", "content": "(stopped before answering)"}]:
                STOPPED_TURN.clear()
                return fail(f"a reply stopped before its first word left no placeholder: {said[-3:]}")
            # A research run's end draws in the talk, never in what the model is sent.
            send_frame(PAGE_SOCKET[0], json.dumps({"type": AG.CUSTOM, "name": "talk.note",
                                                   "value": {"text": "Research failed: timed out"}}).encode(),
                       mask=False)
            noted = until(lambda: cdp.evaluate(TALK_THREAD), lambda t: any(r.get("note") for r in t), 5)
            if not noted or not any(r.get("note") and "timed out" in r["text"] for r in noted):
                STOPPED_TURN.clear()
                return fail(f"a talk note did not draw: {noted}")
            said = next_turn()
            if not said or any("timed out" in m["content"] for m in said):
                STOPPED_TURN.clear()
                return fail(f"a talk note went to the model: {said}")
            # The word and the row come back with the reply.
            PAGE_SOCKET[0].shutdown(socket.SHUT_RDWR)
            # Only the snapshot leaves the running row last: the old page ends on its thinking row.
            def reloaded(thread):
                rows = [r for r in thread if r.get("tool")]
                return any(r.get("stopped") for r in thread) and rows[-1]["state"] == "stopped"
            back = until(lambda: cdp.evaluate(TALK_THREAD), reloaded, 30)
            if not back or not reloaded(back):
                STOPPED_TURN.clear()
                return fail(f"a reload lost the stopped reply: {back}")
            if not any(r.get("note") for r in back):
                STOPPED_TURN.clear()
                return fail(f"a reload lost the talk note: {back}")
            said = next_turn()
            STOPPED_TURN.clear()
            if not said or not all(m["content"] and "timed out" not in m["content"] for m in said):
                return fail(f"a reload brought an empty message or a note into the history: {said}")
            if said[-2:-1] != [{"role": "assistant", "content": "(stopped before answering)"}]:
                return fail(f"a reload dropped the stopped reply's placeholder: {said[-3:]}")
            # A research run outlives the turn that asked for it, so it has its own button on both pages.
            send_frame(PAGE_SOCKET[0], researching_frame(True), mask=False)
            shown = until(lambda: cdp.evaluate(RESEARCH_STOPS), lambda v: "none" not in v, 5)
            if not shown or "none" in shown:
                return fail(f"a running research did not show its stop buttons: {shown}")
            cdp.evaluate("document.getElementById('compose-stop-research').click();"
                         " document.getElementById('research-stop').click()")
            pressed = until(lambda: page_frames[-1].count("research.stop"), lambda n: n == 2, 5)
            if pressed != 2:
                return fail(f"the stop research buttons sent {pressed} research.stop frames")
            send_frame(PAGE_SOCKET[0], researching_frame(False), mask=False)
            shown = until(lambda: cdp.evaluate(RESEARCH_STOPS), lambda v: v == ["none"] * 2, 5)
            if shown != ["none"] * 2:
                return fail(f"the stop research buttons outlived the run: {shown}")
            print("ok stop      Stop cuts the turn, stays over a reload, Enter does not; research has its own",
                  flush=True)
        failed = stop_leg()
        if failed is not None:
            return failed
        def regenerate_leg():
            from surface.agui import event as snapshot_event  # main() rebinds `event`
            # Two finished exchanges: Copy under each answer, Regenerate only under the last,
            # and pressing it asks the last question again with the context before it.
            thread = [{"id": "rq1", "role": "user", "content": "first question"},
                      {"id": "ra1", "role": "assistant", "content": "first answer"},
                      {"id": "rq2", "role": "user", "content": "second question"},
                      {"id": "ra2", "role": "assistant", "content": "second answer"}]
            for ev in [*Translator("thread-selftest").flag("chat_turn", False),
                       snapshot_event(AG.MESSAGES_SNAPSHOT, "thread-selftest", messages=thread)]:
                send_frame(PAGE_SOCKET[0], json.dumps(ev).encode(), mask=False)
            rows = until(lambda: cdp.evaluate(
                "[...document.querySelectorAll('#transcript > *')].map(n =>"
                " n.classList.contains('msg-actions') ? n.textContent : n.className.includes('msg-') ? 'msg' : '')"),
                lambda r: r.count("CopySpeak") + r.count("CopySpeakRegenerate") == 2, 5)
            if rows != ["msg", "msg", "CopySpeak", "msg", "msg", "CopySpeakRegenerate"]:
                return fail(f"the answer buttons are not Copy and Speak under each answer, Regenerate under the last: {rows}")
            known = len(regen_frames)
            cdp.evaluate("[...document.querySelectorAll('#transcript .msg-action')]"
                         ".find((b) => b.textContent === 'Speak').click()")
            sent = until(lambda: regen_frames[known:], bool, 5)
            if sent != [{"type": "voice.say", "text": "first answer"}]:
                return fail(f"Speak did not ask the box to read that answer: {sent}")
            # While the box reads it, that answer's Speak is the stop and so is the music button;
            # the hush voice.say starts with does not move the stop to the last answer.
            speaks = ("(() => ({speak: [...document.querySelectorAll('#transcript .msg-speak')]"
                      ".map((b) => b.textContent), music: document.getElementById('head-music').title}))()")
            def speaking_frame(on):
                return json.dumps({"type": "CUSTOM", "name": "voice.speaking",
                                   "value": {"on": on}}).encode()
            for on in (False, True):
                send_frame(PAGE_SOCKET[0], speaking_frame(on), mask=False)
            shown = until(lambda: cdp.evaluate(speaks), lambda s: s["speak"] == ["Stop", "Speak"], 5)
            if shown["speak"] != ["Stop", "Speak"] or shown["music"] != "Stop talking":
                return fail(f"the read answer's Speak or the music button did not become the stop: {shown}")
            for stop, who in (("#transcript .msg-speak", "answer's Stop"), ("#head-music", "music button's stop")):
                hushes = page_frames[-1].count("voice.hush")
                cdp.evaluate(f"document.querySelector({json.dumps(stop)}).click()")
                if until(lambda: page_frames[-1].count("voice.hush"), lambda n, h=hushes: n > h, 5) <= hushes:
                    return fail(f"the {who} sent no voice.hush: {page_frames[-1][-5:]}")
            send_frame(PAGE_SOCKET[0], speaking_frame(False), mask=False)
            shown = until(lambda: cdp.evaluate(speaks), lambda s: s["speak"] == ["Speak", "Speak"]
                          and re.match(r"(Play|Pause) the music", s["music"]), 5)
            if shown["speak"] != ["Speak", "Speak"] or not re.match(r"(Play|Pause) the music", shown["music"]):
                return fail(f"the answer's Stop or the music button did not go back after the voice: {shown}")
            known = len(regen_frames)
            cdp.evaluate("document.querySelector('#transcript .msg-regen').click()")
            sent = until(lambda: regen_frames[known:], bool, 5)
            said = [(m["role"], m["content"]) for m in (sent or [{}])[-1].get("messages") or []]
            if said != [("user", "first question"), ("assistant", "first answer"), ("user", "second question")]:
                return fail(f"Regenerate did not ask the last question again with its context: {said}")
            print("ok regen     Copy and Speak under each answer (Stop while it is read, the music button too), Regenerate under the last asks it again", flush=True)
        failed = regenerate_leg()
        if failed is not None:
            return failed
        def talk_view_leg():
            def live(*frames):
                for frame in frames:
                    send_frame(PAGE_SOCKET[0], json.dumps(frame).encode(), mask=False)
            shapes = """(() => { const v = document.getElementById('talk-view'),
              t = document.getElementById('transcript');
              return {view: v.hidden ? null : v.innerText, live: t.hidden ? null : t.innerText,
                      kept: t.textContent, send: document.getElementById('compose-send').textContent,
                      note: document.getElementById('talk-status').textContent,
                      current: [...document.querySelectorAll('#talk-list .session[aria-current=true]')]
                        .map(r => r.querySelector('.session-title').textContent)}; })()"""
            rows = "document.querySelectorAll('#talk-list .session')"
            def flag(on):
                return Translator("thread-selftest").flag("chat_turn", on)[0]
            def reply_frame(kind, **fields):
                return {"type": kind, "threadId": "thread-selftest", "messageId": "reply-view", **fields}
            live({"type": "CUSTOM", "name": "talk.list", "value": TALK_LIST}, flag(True),
                 reply_frame("TEXT_MESSAGE_START", role="assistant"))
            drawn = ("getComputedStyle([...document.querySelectorAll('#transcript .msg-assistant')].at(-1),"
                     " '::before').content")
            reading = {"type": "CUSTOM", "name": "talk.reading", "value": {"exchange": 9, "reading": 38}}
            until(lambda: cdp.evaluate(drawn), lambda c: "..." in c, 5)
            live(reading)
            said = until(lambda: cdp.evaluate(drawn), lambda c: "38%" in c, 5)
            if not said or "38%" not in said:
                return fail(f"the bubble did not say the model is reading: {said}")
            live({**reading, "value": {"exchange": 9, "reading": 100}})
            said = until(lambda: cdp.evaluate(drawn), lambda c: "%" not in c, 5)
            if said is None or "%" in said:
                return fail(f"the reading status outlived the read: {said}")
            TALK_ANSWERING.append(True)
            del TALK_ASKS[:]
            until(lambda: cdp.evaluate(f"{rows}.length"), lambda n: n >= 2, 5)
            dots = "[...document.querySelectorAll('#talk-list .session:has(.session-answering)')].map(r => r.textContent)"
            on = until(lambda: cdp.evaluate(dots), lambda d: d, 5)
            if len(on or []) != 1 or "plan the week" not in on[0]:
                return fail(f"the answering talk has no mark in the selector: {on}")
            cdp.evaluate(f"{rows}[1].click()")
            seen = until(lambda: cdp.evaluate(shapes), lambda r: r["view"], 5)
            on = cdp.evaluate(dots)
            if len(on) != 1 or "plan the week" not in on[0]:
                return fail(f"the mark did not stay on the answering talk during a view: {on}")
            if not seen or "saved answer" not in seen["view"] or seen["live"] is not None \
                    or seen["send"] != "Stop" or seen["current"] != ["why is the orb grey"] or not seen["note"]:
                return fail(f"a talk opened during an answer did not show read-only: {seen}")
            live(reply_frame("TEXT_MESSAGE_CONTENT", delta="still coming"))
            seen = until(lambda: cdp.evaluate(shapes), lambda r: "still coming" in r["kept"], 5)
            if not seen or "still coming" in seen["view"]:
                return fail(f"the answer wrote into the talk being read: {seen}")
            cdp.evaluate(f"{rows}[0].click()")
            seen = until(lambda: cdp.evaluate(shapes), lambda r: r["live"], 5)
            if not seen or "still coming" not in seen["live"] or seen["view"] is not None \
                    or seen["current"] != ["plan the week"]:
                return fail(f"going back did not show the answer in progress: {seen}")
            cdp.evaluate(f"{rows}[1].click()")
            until(lambda: cdp.evaluate(shapes), lambda r: r["view"], 5)
            TALK_ANSWERING.clear()
            del TALK_ASKS[:]
            live(reply_frame("TEXT_MESSAGE_END"), flag(False))
            seen = until(lambda: cdp.evaluate(shapes), lambda r: r["view"] is None, 5)
            asks = [(a["type"], a.get("id")) for a in TALK_ASKS]
            if not seen or asks != [("talk.open", "bbbbbbbbbbbb")] or seen["note"]:
                return fail(f"the answer's end did not make the talk on screen live: {asks} {seen}")
            if cdp.evaluate(dots):
                return fail(f"the mark outlived the answer: {cdp.evaluate(dots)}")
            live({"type": "CUSTOM", "name": "talk.list", "value": TALK_LIST})
            print("ok talk view a talk read during an answer stays apart and takes over at its end", flush=True)
            # A chat's @jarvis turn (gateway.talk_listing's `answering`), with no answer of the
            # cockpit's own: marked, read-only with its dots, and opened for real once it ends.
            plain = TALK_LIST["talks"]
            TALK_LIST["talks"] = [plain[0], {**plain[1], "answering": True}]
            del TALK_ASKS[:]
            live({"type": "CUSTOM", "name": "talk.list", "value": TALK_LIST})
            on = until(lambda: cdp.evaluate(dots), lambda d: d and "orb grey" in d[0], 5)
            if len(on or []) != 1 or "orb grey" not in on[0]:
                return fail(f"a talk @jarvis is answering has no mark: {on}")
            cdp.evaluate(f"{rows}[1].click()")
            waiting = ("[...document.querySelectorAll('#talk-view .msg-assistant')].at(-1)?.matches(':empty:not(.ended)')")
            seen = until(lambda: cdp.evaluate(shapes), lambda r: r["view"], 5)
            time.sleep(1)  # a page that asks again on every list would have asked many times by now
            asks = [(a["type"], a.get("id")) for a in TALK_ASKS]
            if not seen or not cdp.evaluate(waiting) or "still answering" not in seen["note"] \
                    or asks != [("talk.open", "bbbbbbbbbbbb")]:
                return fail(f"a talk @jarvis is answering did not show it waits: {asks} {seen}")
            TALK_LIST["talks"] = plain
            del TALK_ASKS[:]
            live({"type": "CUSTOM", "name": "talk.list", "value": TALK_LIST})
            seen = until(lambda: cdp.evaluate(shapes), lambda r: r["view"] is None, 5)
            asks = [(a["type"], a.get("id")) for a in TALK_ASKS]
            if not seen or asks != [("talk.open", "bbbbbbbbbbbb")] or cdp.evaluate(dots):
                return fail(f"the @jarvis turn's end did not open its talk: {asks} {seen}")
            live({"type": "CUSTOM", "name": "talk.list", "value": TALK_LIST})
            print("ok talk view a talk @jarvis is answering is marked and opens when it ends", flush=True)
        failed = talk_view_leg()
        if failed is not None:
            return failed
        # An app sending the same notice twice gets one row. A restarted
        # gateway's daemon counts ids from 1 again: its id 2 closing dims only
        # its own row, not the previous run's id 2 kept in the feed.
        send_frame(PAGE_SOCKET[0], notice(9, "again"), mask=False)
        send_frame(PAGE_SOCKET[0], notice(10, "again"), mask=False)
        send_frame(PAGE_SOCKET[0], notice(1, "old run", "session-old", nid=2), mask=False)
        send_frame(PAGE_SOCKET[0], notice(11, "this run", nid=2), mask=False)
        send_frame(PAGE_SOCKET[0], json.dumps(
            {"type": "CUSTOM", "name": "notification.seen", "threadId": "session-replay",
             "seq": 12, "timestamp": time.time(), "value": {"id": 2}}).encode(), mask=False)
        collapsed = until(lambda: cdp.evaluate(REPLAY_ROWS), lambda r: "this run (seen)" in r, 5)
        if collapsed != {"drawn live": 1, "missed": 1, "again": 1, "old run": 1,
                         "this run (seen)": 1}:
            return fail(f"a repeated notice took two rows, or a closed card dimmed "
                        f"another run's row: {collapsed}")
        cdp.evaluate("localStorage.setItem('pronis.phase', 'dawn')")
        # Back to the morning within a tick, so the shots after this one are the
        # dawn page and not the evening still waiting for the clock to turn it.
        # 10 s: the page is still replaying the reconnect above, and under a
        # loaded box the flip was seen landing just past 5 s.
        back = until(lambda: cdp.evaluate(
            "[document.body.dataset.phase, document.getElementById('direction-text').textContent,"
            " document.getElementById('direction-quote').hidden]"),
            lambda v: v[0] == "dawn" and v[1] == BRIEF["dawn"]["text"] and not v[2], 10)
        if back[2]:
            return fail(f"back in the morning, the quote stayed hidden: {back}")
        print(f"ok evening   {len(dusk['rows'])} day rows, brief {dusk['brief']!r}, "
              f"journal saved, deck {dusk['track']!r}", flush=True)
        mode_shots: dict[str, int] = {}
        for b in modes["buttons"]:
            cdp.click(b["x"], b["y"])
            want = sorted(i for i, m in modes["table"].items() if b["mode"] in m)
            got = until(lambda: cdp.evaluate(MODE_STATE),
                        lambda st, mode=b["mode"], want=want:
                        st["mode"] == mode and sorted(st["visible"]) == want, 5)
            if (got["mode"], got["stored"], got["active"]) != (b["mode"], b["mode"], [b["mode"]]):
                return fail(f"clicking {b['mode']} did not switch: {got}")
            if sorted(got["visible"]) != want:
                return fail(f"{b['mode']} shows {sorted(got['visible'])}, "
                            f"the layout document says {want}")
            time.sleep(0.3)  # the mode strip's 150ms glow transition, settled before the shot
            mode_png = base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"])
            mode_shot = shot.with_name(f"cockpit-selftest-{b['mode']}.png")
            mode_shot.write_bytes(mode_png)
            if len(mode_png) < 20000:
                return fail(f"{b['mode']} painted blank: {len(mode_png)}B ({mode_shot})")
            mode_shots[b["mode"]] = len(mode_png)
            # The two page kinds (LAYOUT.md), measured rather than eyeballed:
            # a screenshot cannot tell a page that fits from one clamped to fit,
            # and a grid collapsed to a few pixels still paints a plausible
            # header. rows:N sizes the grid to the window, so its height lands
            # within one cell of main's; rows:0 is as long as its content and
            # has to run past the fold instead — the owner's "the interface can
            # be long" requirement, which nothing else here would notice losing.
            box_expr = (
                "(() => { const m = document.querySelector('main'),"
                " g = document.getElementById('grid');"
                # No GridStack outside edit mode: the cell is the height
                # layout.js wrote, the rows the page's deepest panel.
                " const cell = parseFloat(g.style.getPropertyValue('--gs-cell-height'));"
                " const rows = Math.max(...window.HaiLayout.pages"
                "  .find((p) => p.id === document.body.dataset.mode).items.map((i) => i.y + i.h));"
                " return {sh: m.scrollHeight, ch: m.clientHeight,"
                " gh: g.getBoundingClientRect().height,"
                # The header is what takes height away from main, and it grows
                # when the setup banner is answered: a grid fit before that and
                # measured after would read as a page that does not fit.
                " hh: document.querySelector('header').getBoundingClientRect().height,"
                " su: document.getElementById('setup').getBoundingClientRect().height,"
                " cell, rows,"
                " gap: parseFloat(getComputedStyle(g).marginTop),"
                " long: rows * cell}; })()")
            box = cdp.evaluate(box_expr)
            rows = next(p["rows"] for p in layout_doc["pages"] if p["id"] == b["mode"])
            if rows:
                # A fit is one frame behind whatever last changed the header's
                # height, so this settles rather than reading once: edit mode's
                # extra buttons and the setup banner both rewrap that row.
                box = until(lambda e=box_expr: cdp.evaluate(e),
                            lambda v, r=rows: v["ch"] - v["ch"] / r <= v["gh"] <= v["ch"], 5)
                if not (box["ch"] - box["ch"] / rows <= box["gh"] <= box["ch"]):
                    return fail(f"{b['mode']} fits {rows} rows but its grid is "
                                f"{box['gh']}px inside a {box['ch']}px window", box)
            elif box["gh"] < box["long"]:
                return fail(f"{b['mode']} is a content page and must be as long as its "
                            f"content, not clamped to the window", box)
            elif box["long"] > box["ch"] and box["sh"] <= box["ch"]:
                return fail(f"{b['mode']} is a content page and must scroll: "
                            f"scrollHeight {box['sh']} <= clientHeight {box['ch']}", box)
            if b["mode"] == "coding":
                # The terminal is the one panel GridStack reparents between a
                # hidden and a positioned state on every visit to this page;
                # clicking a launcher runs terminal.js's real screen() (xterm
                # + a ResizeObserver on #terminal-screen). This vendored build
                # has no canvas/webgl addon, so xterm falls back to its DOM
                # renderer (.xterm-dom-renderer-owner) — .xterm-screen is the
                # element it sizes on every fit(), and a real width/height on
                # it is the proof the observer fired rather than the panel
                # painting at whatever size it had before the reparent.
                # The directory row is built from the gateway's answer and a
                # click on a hop must ask it again: a page that walked its own
                # path would start the agent somewhere the gateway never
                # agreed to.
                hops = until(
                    lambda: cdp.evaluate(
                        "[...document.querySelectorAll('#terminal-dirs button')].map(b => {"
                        " const r = b.getBoundingClientRect();"
                        " return {t: b.textContent, x: r.x + r.width / 2, y: r.y + r.height / 2};"
                        " })"
                    ), lambda v: len(v) > 0, 5)
                # The one agents ran in comes first, ahead of the gateway's order.
                if [h["t"] for h in hops] != ["..", "private", "GitHub"]:
                    return fail(f"the terminal's directory row is not the gateway's, "
                                f"most used first: {hops}")
                github = next(h for h in hops if h["t"] == "GitHub")
                cdp.click(github["x"], github["y"])
                walked = until(
                    lambda: cdp.evaluate(
                        "(() => { const r = document.getElementById('terminal-dirs');"
                        " return {here: document.getElementById('terminal-here').title,"
                        " hops: [...r.querySelectorAll('button')].map(b => b.textContent)}; })()"
                    ), lambda v: v and v["here"] == "/home/owner/Documents/GitHub", 5)
                if not walked or walked["hops"] != ["..", "hai-os"]:
                    return fail(f"clicking a hop did not refresh the row: {walked}")
                # The path itself asks the gateway to open that folder on the desktop.
                at = cdp.evaluate("(() => { const r = document.getElementById('terminal-here')"
                                  ".firstElementChild.getBoundingClientRect();"
                                  " return {x: r.x + r.width / 2, y: r.y + r.height / 2}; })()")
                cdp.click(at["x"], at["y"])
                asked = until(lambda: [m for m in TERMINAL_LAUNCH_MSGS if "open_dir" in m],
                              lambda v: len(v) > 0, 5)
                if asked != [{"open_dir": "/home/owner/Documents/GitHub"}]:
                    return fail(f"clicking the terminal's path did not ask to open it: {asked}")

                launchers = until(
                    lambda: cdp.evaluate(
                        "[...document.querySelectorAll('#terminal-launchers button')].map(b => {"
                        " const r = b.getBoundingClientRect();"
                        " return {x: r.x + r.width / 2, y: r.y + r.height / 2};"
                        " })"
                    ), lambda v: len(v) > 0, 5)
                if not launchers:
                    return fail("coding mode never got a terminal launcher from the fake gateway")
                cdp.click(launchers[0]["x"], launchers[0]["y"])
                term_size = until(
                    lambda: cdp.evaluate(
                        "(() => { const s ="
                        " document.querySelector('#terminal-screen .xterm-screen');"
                        " if (!s) return null; const r = s.getBoundingClientRect();"
                        " return {w: r.width, h: r.height}; })()"
                    ), lambda v: v and v["w"] > 0 and v["h"] > 0, 5)
                if not term_size or term_size["w"] <= 0 or term_size["h"] <= 0:
                    return fail(f"terminal did not size after reparenting to coding: {term_size}")

                # A file the output names opens in the editor on Ctrl+click, read
                # against the tab's own folder; a plain click opens nothing. A route
                # folder like `(app)` stays in the path, never read as an absolute `/+page.svelte`.
                # Sent again on each poll: the tab's own socket may not be attached yet.
                # Mouse reporting on first, as tmux's `mouse on` asks of every real tab.
                # The cursor stays on the reference's row, as at a prompt: a press re-renders
                # that row, and xterm then drops the link it would activate on release.
                ref_js = (
                    "(() => { for (const row of document.querySelectorAll("
                    "'#terminal-screen .term-tab:not([hidden]) .xterm-rows > div')) {"
                    " const i = row.textContent.indexOf('src/routes/(app)/+page.svelte:12'); if (i < 0) continue;"
                    " let at = i + 3; const walk = document.createTreeWalker(row, NodeFilter.SHOW_TEXT);"
                    " for (let n = walk.nextNode(); n; n = walk.nextNode()) {"
                    "  if (at >= n.length) { at -= n.length; continue; }"
                    "  const g = document.createRange(); g.setStart(n, at); g.setEnd(n, at + 1);"
                    "  const r = g.getBoundingClientRect();"
                    "  const x = r.x + r.width / 2, y = r.y + r.height / 2, h = document.elementFromPoint(x, y);"
                    "  return {x, y, row: r.height, hovered: row.innerHTML.includes('underline'),"
                    " under: h && (h.id || String(h.className) || h.tagName)}; } } return null; })()")
                ref = until(lambda js=ref_js: _terminal_output(
                    "\x1b[?1000h\x1b[?1002h\x1b[?1006h\r\x1b[2Kedited src/routes/(app)/+page.svelte:12 just now")
                    or cdp.evaluate(js), lambda v: v is not None, 5)
                if not ref:
                    return fail("the fake tab's output never showed the file reference")

                def hover(js=ref_js):
                    """The pointer on the reference until xterm draws it as the hovered link: the
                    tab's late refit after reparenting moves the text from under a point read once.
                    Each aim comes from the row above: xterm skips a move to the cell it last saw and
                    reuses a row's answers while the pointer stays on it, so a refit that redrew the
                    row under a resting pointer left it without the link."""
                    spot = cdp.evaluate(js)
                    if spot:
                        for y in (spot["y"] - spot["row"], spot["y"]):
                            cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=spot["x"], y=y)
                    return spot
                for modifiers in (0, 2):
                    ref = until(hover, lambda v: v["hovered"], 5)
                    if not ref or not ref["hovered"]:
                        return fail(f"the file reference never showed as a hovered link: {ref}")
                    for kind in ("mousePressed", "mouseReleased"):
                        cdp.call("Input.dispatchMouseEvent", type=kind, x=ref["x"], y=ref["y"],
                                 button="left", clickCount=1, modifiers=modifiers)
                opened = until(lambda: [m for m in TERMINAL_LAUNCH_MSGS if "open_file" in m],
                               lambda v: len(v) > 0, 5)
                if opened != [{"open_file": f"{TERMINAL_DIRS['cwd']}/src/routes/(app)/+page.svelte", "line": 12}]:
                    return fail(f"Ctrl+click on a file in the terminal did not ask once to open "
                                f"it at its line: {opened}")

                # The chip says what the click did for a moment, then speaks for the tab again.
                chip_js = ("(() => { const s = document.getElementById('terminal-status');"
                           " return {text: s.textContent, tip: s.title || s.dataset.tip || ''}; })()")
                flashed = until(lambda js=chip_js: cdp.evaluate(js),
                                lambda v: v["text"].startswith("opened "), 5)
                if not flashed["text"].endswith("/src/routes/(app)/+page.svelte"):
                    return fail(f"the chip did not say what the Ctrl+click opened: {flashed}")
                # The status chip names only what it did and the tab; the launcher's
                # description and what to do with the tab are in its hover.
                chip = until(lambda js=chip_js: cdp.evaluate(js),
                             lambda v: v["text"].startswith(("running ", "attached ")), 8)
                if not (chip["text"].startswith(("running ", "attached ")) and " — " not in chip["text"]
                        and "What you type goes to it" in chip["tip"]):
                    return fail(f"the terminal status chip still carries the description, "
                                f"or its hover says nothing more: {chip}")

                # A status longer than the heading is cut short with "…" and
                # never pushes self-compact, the ⛶ or the ? out of the panel.
                squeezed = cdp.evaluate(
                    "(() => { const s = document.getElementById('terminal-status'),"
                    " h = s.parentElement, was = s.textContent;"
                    " s.textContent = 'running claude — ' + 'a very long title '.repeat(20);"
                    " const box = h.getBoundingClientRect(),"
                    " ctl = [...h.querySelectorAll('#terminal-fold, #terminal-ask, #terminal-compact, #terminal-max, .doc-btn')]"
                    "   .filter(e => !e.hidden);"
                    " const out = {n: ctl.length, cut: s.scrollWidth > s.clientWidth,"
                    "   inside: ctl.every(e => { const r = e.getBoundingClientRect();"
                    "     return r.width > 0 && r.right <= box.right + 0.5; })};"
                    " s.textContent = was; return out; })()")
                if not (squeezed["n"] >= 4 and squeezed["cut"] and squeezed["inside"]):
                    return fail(f"a long terminal status pushed the heading's controls "
                                f"out of the panel: {squeezed}")
                # The ask-agent menu sits among the heading's other controls: none drawn
                # over another, none under something else.
                term_ctl = ".terminal-panel h2 :is(#terminal-fold, #terminal-ask, #terminal-compact, " \
                           "#terminal-max, .doc-btn)"
                head_covered = cdp.evaluate(COVERED % json.dumps(term_ctl))
                head_overlap = cdp.evaluate(OVERLAPPING % json.dumps(term_ctl))
                if head_covered["seen"] < 4 or head_covered["out"] or head_overlap["out"]:
                    return fail(f"the terminal heading's controls cover each other: "
                                f"{head_covered} {head_overlap}")

                # Left to right: the status, the fold, the folder, self-compact, the ask-agent
                # menu, the ⛶. Widths are checked too: a panel not laid out reads all zeros.
                head_order = cdp.evaluate(
                    "(() => { const r = ['terminal-status', 'terminal-fold', 'terminal-here', 'terminal-compact', 'terminal-ask', 'terminal-max']"
                    "   .map(e => document.getElementById(e).getBoundingClientRect());"
                    " return r.every(b => b.width > 0) && r.every((b, i) => !i || r[i - 1].right <= b.left); })()")
                if head_order is not True:
                    return fail("the terminal heading does not read status, fold, folder, "
                                "self-compact, ask with, ⛶ from left to right")

                # The fold takes the launcher and folder rows out of the panel, so the
                # screen gets their height; a second click puts them back.
                fold_probe = (
                    "(() => { const f = document.getElementById('terminal-fold'),"
                    " r = f.getBoundingClientRect(), x = r.x + r.width / 2, y = r.y + r.height / 2;"
                    " return {x, y, hit: document.elementFromPoint(x, y) === f,"
                    " open: f.getAttribute('aria-expanded'),"
                    " rows: ['terminal-launchers', 'terminal-dirs']"
                    "   .map(e => document.getElementById(e).offsetHeight),"
                    " screen: document.getElementById('terminal-screen').offsetHeight}; })()")
                fold_before = cdp.evaluate(fold_probe)
                if not (fold_before["hit"] and fold_before["open"] == "true" and all(fold_before["rows"])):
                    return fail(f"the fold is not clickable over two shown rows: {fold_before}")
                cdp.click(fold_before["x"], fold_before["y"])
                folded = until(lambda e=fold_probe: cdp.evaluate(e),
                               lambda v: v["open"] == "false" and not any(v["rows"]), 5)
                if not (folded["open"] == "false" and not any(folded["rows"])
                        and folded["screen"] > fold_before["screen"]):
                    return fail(f"folding left the rows taking space or the screen as it was: "
                                f"{fold_before} {folded}")
                cdp.click(folded["x"], folded["y"])
                unfolded = until(lambda e=fold_probe: cdp.evaluate(e),
                                 lambda v: v["open"] == "true" and all(v["rows"]), 5)
                if not (unfolded["open"] == "true" and unfolded["rows"] == fold_before["rows"]):
                    return fail(f"a second click did not bring the rows back: {fold_before} {unfolded}")

                # Left of the maximise button, the self-compact switch and number:
                # a click on the word switches it off and greys the number out, a
                # second puts it back, and a typed number is sent in tokens.
                compact_probe = (
                    "(() => { const w = document.getElementById('terminal-compact-on'),"
                    " k = document.getElementById('terminal-compact-k'),"
                    " m = document.getElementById('terminal-max').getBoundingClientRect(),"
                    " r = w.getBoundingClientRect(), n = k.getBoundingClientRect();"
                    " return {shown: !w.closest('[hidden]') && r.width > 0, x: r.x + r.width / 2,"
                    " y: r.y + r.height / 2, on: w.getAttribute('aria-pressed'),"
                    " disabled: k.disabled, value: k.value,"
                    " left: r.right <= n.left && n.right <= m.left,"
                    " hit: document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)"
                    " === w}; })()")
                switch = until(lambda e=compact_probe: cdp.evaluate(e), lambda v: v["shown"], 5)
                if not (switch["shown"] and switch["left"] and switch["hit"]
                        and switch["on"] == "true" and not switch["disabled"]
                        and switch["value"] == "170"):
                    return fail(f"the self-compact switch is not on at 170k left of the "
                                f"maximise button: {switch}")
                cdp.click(switch["x"], switch["y"])
                off = until(lambda e=compact_probe: cdp.evaluate(e),
                            lambda v: v["on"] == "false", 5)
                if off["on"] != "false" or not off["disabled"] or COMPACT["on"]:
                    return fail(f"clicking the self-compact word did not switch it off: "
                                f"{off} {COMPACT}")
                cdp.click(off["x"], off["y"])
                on = until(lambda e=compact_probe: cdp.evaluate(e),
                           lambda v: v["on"] == "true", 5)
                if on["disabled"] or not COMPACT["on"]:
                    return fail(f"a second click did not switch self-compaction back on: "
                                f"{on} {COMPACT}")
                cdp.evaluate("(() => { const k = document.getElementById('terminal-compact-k');"
                             " k.value = '150'; k.dispatchEvent(new Event('change')); })()")
                until(lambda: COMPACT["tokens"], lambda t: t == 150_000, 5)
                if COMPACT["tokens"] != 150_000:
                    return fail(f"typing 150 did not set the threshold to 150000 tokens: {COMPACT}")

                # Up close: the maximise button floats the panel over the page
                # and xterm refits into it; the same button puts it back.
                max_probe = (
                    "(() => { const p = document.querySelector('.terminal-panel')"
                    ".getBoundingClientRect(); const s = document.querySelector("
                    "'#terminal-screen .term-tab:not([hidden]) .xterm-screen')"
                    ".getBoundingClientRect(); const b = document.getElementById('terminal-max')"
                    ".getBoundingClientRect(); const bx = b.x + b.width / 2,"
                    " by = b.y + b.height / 2; return {pw: p.width, ph: p.height,"
                    " vw: innerWidth, vh: innerHeight, sw: s.width, sh: s.height, bx, by,"
                    " hit: !!document.elementFromPoint(bx, by)?.closest('#terminal-max'),"
                    " doc: document.querySelector('.terminal-panel > h2 > .doc-btn')"
                    "?.getBoundingClientRect().left, right: p.right, br: b.right,"
                    " px: p.x, py: p.y, hx: p.x + 24, hy: document.querySelector("
                    "'.terminal-panel > h2').getBoundingClientRect().y + 8,"
                    " grip: (() => { const g = document.querySelector('.terminal-panel .term-grip')"
                    ".getBoundingClientRect(); return g.width ? {x: g.x + g.width / 2,"
                    " y: g.y + g.height / 2} : null; })()};"
                    " })()")
                small = cdp.evaluate(max_probe)
                # Top right, the "?" its only neighbour on that side (or the
                # panel's edge where no "?" is drawn).
                edge = small["doc"] if small["doc"] is not None else small["right"]
                if not 0 <= edge - small["br"] <= 40:
                    return fail(f"the maximise button is not at the heading's right end: {small}")
                cdp.click(small["bx"], small["by"])
                # The button moves after the panel has grown, so its first place
                # up close can sit on the panel's title: click it once it holds
                # still across two polls and is what that point hits.
                last = {}

                def grown_and_settled(v, s=small, last=last):
                    held = last.get("at") == (v["bx"], v["by"])
                    last["at"] = (v["bx"], v["by"])
                    return v["sh"] > s["sh"] and v["sw"] > s["sw"] and v["hit"] and held

                big = until(lambda e=max_probe: cdp.evaluate(e), grown_and_settled, 5)
                def at(v):
                    return v["px"], v["py"], v["pw"], v["ph"]

                x, y, w, h = at(big)
                inside = x >= 0 and y >= 0 and x + w <= big["vw"] and y + h <= big["vh"]
                if not inside or (w, h) == (big["vw"], big["vh"]) \
                        or not big["hit"] or not big["grip"] \
                        or big["sh"] <= small["sh"] or big["sw"] <= small["sw"]:
                    return fail(f"the terminal did not float inside the page up close: "
                                f"{small} -> {big}")
                # It shrinks by its corner grip and moves by its heading, by the
                # distance dragged and no other (it opens near the page's size, so
                # shrink first or the move meets the edge it is clamped to).
                cdp.drag(big["grip"]["x"], big["grip"]["y"], -200, -150)
                want = (x, y, w - 200, h - 150)
                shrunk = until(lambda e=max_probe: cdp.evaluate(e),
                               lambda v, want=want, at=at: at(v) == want, 5)
                if at(shrunk) != want:
                    return fail(f"dragging the grip did not resize the terminal -200,-150: "
                                f"{big} -> {shrunk}")
                cdp.drag(shrunk["hx"], shrunk["hy"], 40, 30)
                want = (x + 40, y + 30, w - 200, h - 150)
                grown = until(lambda e=max_probe: cdp.evaluate(e),
                              lambda v, want=want, at=at: at(v) == want, 5)
                if at(grown) != want:
                    return fail(f"dragging the heading did not move the terminal 40,30: "
                                f"{shrunk} -> {grown}")
                # Shrunk up close, the launcher row holds more than its width:
                # it stays one line, a click on a button's lower edge reaches
                # the button, and the wheel scrolls the row sideways.
                cdp.evaluate(
                    "(() => { const r = document.getElementById('terminal-launchers');"
                    " for (let i = 0; i < 30; i++) { const b = document.createElement('button');"
                    " b.className = 'gate-filler'; b.textContent = 'filler ' + i;"
                    " r.append(b); } })()")
                rows_probe = (
                    "(() => { const r = document.getElementById('terminal-launchers');"
                    " const b = r.firstElementChild.getBoundingClientRect();"
                    " const hit = document.elementFromPoint(b.x + b.width / 2, b.bottom - 2);"
                    " return {lines: new Set([...r.children].map(c => c.offsetTop)).size,"
                    " over: r.scrollWidth > r.clientWidth, left: r.scrollLeft,"
                    " x: b.x + 20, y: b.y + b.height / 2,"
                    " hit: !!hit && r.firstElementChild.contains(hit)}; })()")
                row_fit = until(lambda e=rows_probe: cdp.evaluate(e), lambda v: v["over"], 5)
                if row_fit["lines"] != 1 or not row_fit["over"] or not row_fit["hit"]:
                    return fail(f"the terminal's launcher row wraps or loses its buttons' "
                                f"lower edge up close: {row_fit}")
                cdp.call("Input.dispatchMouseEvent", type="mouseWheel", x=row_fit["x"],
                         y=row_fit["y"], deltaX=0, deltaY=120)
                wheeled = until(lambda e=rows_probe: cdp.evaluate(e), lambda v: v["left"] > 0, 5)
                if wheeled["left"] <= 0:
                    return fail(f"the wheel did not scroll the launcher row sideways: {wheeled}")
                cdp.evaluate("document.querySelectorAll('.gate-filler').forEach(b => b.remove())")
                max_png = base64.b64decode(
                    cdp.call("Page.captureScreenshot", format="png")["data"])
                (Path(tempfile.gettempdir()) / "cockpit-terminal-max.png").write_bytes(max_png)
                cdp.click(grown["bx"], grown["by"])
                back = until(lambda e=max_probe: cdp.evaluate(e),
                             lambda v, s=small: v["pw"] == s["pw"] and v["sh"] == s["sh"], 5)
                if back["pw"] != small["pw"] or back["sh"] != small["sh"]:
                    return fail(f"the terminal did not go back into its panel: {back} != {small}")
                # Opened again, it fits the page as the first time, not the box it
                # was left at: a remembered pixel box came back odd on another size.
                cdp.click(back["bx"], back["by"])
                first = (x, y, w, h)
                last.clear()
                again = until(lambda e=max_probe: cdp.evaluate(e),
                              lambda v, first=first, at=at: at(v) == first
                              and grown_and_settled(v), 5)
                if at(again) != first or not again["hit"]:
                    return fail(f"the terminal reopened where it was left, not fitted to the "
                                f"page: {first} -> {at(again)}")
                cdp.click(again["bx"], again["by"])
                back = until(lambda e=max_probe: cdp.evaluate(e),
                             lambda v, s=small: v["pw"] == s["pw"] and v["sh"] == s["sh"], 5)
                if back["pw"] != small["pw"] or back["sh"] != small["sh"]:
                    return fail(f"the terminal did not go back into its panel twice: {back}")

                # The wheel goes to tmux, never scrolled by the page: tmux has
                # the mouse (terminal.tmux.conf) and decides — Claude Code
                # scrolls its own conversation, anything else scrolls tmux's
                # history. A page-side scroll (322e958) left Claude Code's
                # panes unscrollable, so the pane's mouse mode on (the fake
                # launch output sets 1003+1006) must turn a wheel into an SGR
                # report on the socket. window/termcheck.py grades the rest of
                # the path — tmux, the program, the clipboard — for real.
                box = cdp.evaluate(
                    "(() => {"
                    " window.__sent = [];"
                    " const send = WebSocket.prototype.send;"
                    " WebSocket.prototype.send = function (d) {"
                    "  window.__sent.push(String(d)); return send.call(this, d); };"
                    " const r = document.querySelector('#terminal-screen"
                    " .term-tab:not([hidden]) .xterm-screen').getBoundingClientRect();"
                    " return {x: r.left + r.width / 2, y: r.top + r.height / 2}; })()"
                )
                # Chrome's own input path, as a real wheel arrives: a WheelEvent
                # built in script never produces a mouse report in xterm.
                # Scrolled again each poll rather than once: mouse mode is on
                # only once the fake launch output has reached xterm, and a
                # single wheel dispatched before that lands on a pane that is
                # not reporting yet and is simply gone — which is the race this
                # leg used to fail on intermittently.
                def wheel_report(box=box):
                    cdp.call("Input.dispatchMouseEvent", type="mouseWheel",
                             x=box["x"], y=box["y"], deltaX=0, deltaY=-240)
                    return cdp.evaluate(
                        "window.__sent.filter(s => s.includes('[<64;')).length")

                forwarded = until(wheel_report, lambda v: bool(v), 5)
                if not forwarded:
                    return fail("the wheel never reached the pane as a mouse report")

                # In a browser whose clipboard the pane's `xclip` cannot reach
                # (the cockpit opened from another machine), terminal.js reads
                # a pasted image itself and sends the
                # bytes down this tab's socket. Dispatched on xterm's own
                # helper textarea — the same element a real paste keystroke
                # lands on — so this also proves the page's capture-phase
                # listener claims the event before xterm's default paste
                # handler does; a `paste_image` that never arrives here means
                # either the listener never fired or xterm pasted the image as
                # text first and this file's own PNG bytes are enough for the
                # gateway's `type.startswith("image/")` check, never parsed as
                # a real image beyond that.
                pastes_before = len(TERMINAL_PASTES)
                one_pixel_png = (
                    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lE"
                    "QVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
                )
                cdp.evaluate(
                    "(() => {"
                    f" const bytes = Uint8Array.from(atob('{one_pixel_png}'),"
                    " c => c.charCodeAt(0));"
                    " const file = new File([bytes], 'paste.png', { type: 'image/png' });"
                    " const dt = new DataTransfer();"
                    " dt.items.add(file);"
                    " const ta = document.querySelector('#terminal-screen"
                    " .term-tab:not([hidden]) .xterm-helper-textarea');"
                    " const ev = new ClipboardEvent('paste',"
                    "  { clipboardData: dt, bubbles: true, cancelable: true });"
                    " ta.dispatchEvent(ev); })()"
                )
                pasted = until(
                    lambda: len(TERMINAL_PASTES), lambda v, want=pastes_before: v > want, 5
                )
                if not pasted or pasted <= pastes_before:
                    return fail("pasting an image over the pane never reached the "
                                f"gateway as paste_image: {TERMINAL_PASTES}")
                if TERMINAL_PASTES[-1].get("type") != "image/png":
                    return fail(f"paste_image carried the wrong type: {TERMINAL_PASTES[-1]}")

                # xterm alone sends all three as CR, which submits the prompt.
                cdp.evaluate("document.querySelector('#terminal-screen"
                             " .term-tab:not([hidden]) .xterm-helper-textarea').focus()")
                for name, mods, want in (("Enter", 0, "\r"), ("Shift+Enter", 8, "\n"),
                                         ("Ctrl+Enter", 2, "\n")):
                    inputs_before = len(TERMINAL_INPUTS)
                    cdp.key("Enter", "Enter", text="\r", modifiers=mods)
                    sent = until(lambda at=inputs_before: TERMINAL_INPUTS[at:], lambda v: v, 5)
                    if sent != [want]:
                        return fail(f"{name} in a terminal sent {sent}, wanted {[want]}")

                # An on-screen keyboard (Plasma's on the TV, a phone's) types no
                # keys: it rewrites the word in xterm's hidden textarea, through
                # the browser's own input-method path. xterm alone turned "still"
                # into "sttitiltilltill till" (2026-11-27). Each way a keyboard
                # does it must reach the pane as "still " once, counting each
                # DEL as the backspace it is.
                box = ("document.querySelector('#terminal-screen"
                       " .term-tab:not([hidden]) .xterm-helper-textarea')")

                def soft_typed(at: int) -> str:
                    line: list[str] = []
                    for ch in "".join(TERMINAL_INPUTS[at:]):
                        if ch == "\x7f":
                            if line:
                                line.pop()
                        else:
                            line.append(ch)
                    return "".join(line)

                def compose(text: str) -> None:
                    cdp.call("Input.imeSetComposition", text=text,
                             selectionStart=len(text), selectionEnd=len(text))

                def reselect(box: str = box) -> None:
                    # The keyboard taking the current word back to replace it.
                    cdp.evaluate(f"(() => {{ const t = {box}; const v = t.value;"
                                 " t.setSelectionRange(v.lastIndexOf(' ') + 1, v.length); })()")

                def bare_key(code: int, key: str) -> None:
                    cdp.call("Input.dispatchKeyEvent", type="rawKeyDown", key=key,
                             code="", windowsVirtualKeyCode=code)
                    cdp.call("Input.dispatchKeyEvent", type="keyUp", key=key,
                             code="", windowsVirtualKeyCode=code)

                def per_letter() -> None:
                    for ch in "still ":
                        cdp.call("Input.insertText", text=ch)

                def preedit_word() -> None:
                    for i in range(1, 6):
                        compose("still"[:i])
                    cdp.call("Input.insertText", text="still ")

                previews: list = []

                def reopen_word(previews: list = previews) -> None:
                    cdp.call("Input.insertText", text="s")
                    for i in range(2, 6):
                        reselect()
                        compose("still"[:i])
                        previews.append(cdp.evaluate(
                            "(() => { const v = document.querySelector('#terminal-screen"
                            " .term-tab:not([hidden]) .composition-view');"
                            " return v && v.classList.contains('active') ? v.textContent : null; })()"))
                        bare_key(0, "Unidentified")
                    cdp.call("Input.insertText", text="still ")

                def replace_word(process_key: bool) -> None:
                    for i in range(1, 6):
                        reselect()
                        if process_key:
                            cdp.call("Input.dispatchKeyEvent", type="rawKeyDown", key="Process",
                                     code="", windowsVirtualKeyCode=229)
                        cdp.call("Input.insertText", text="still"[:i])
                    cdp.call("Input.insertText", text=" ")

                for label, typing in (
                    ("a letter at a time", per_letter),
                    ("the word as a preedit, committed with the space", preedit_word),
                    ("the typed word reopened as a preedit, with bare key events", reopen_word),
                    ("the whole word replaced at each letter", lambda: replace_word(False)),
                    ("the whole word replaced after a Process key", lambda: replace_word(True)),
                ):
                    # A blur empties xterm's textarea: each way starts on a fresh word.
                    cdp.evaluate(f"{box}.blur(); {box}.focus(); null")
                    inputs_before = len(TERMINAL_INPUTS)
                    typing()
                    got = until(lambda at=inputs_before: soft_typed(at),
                                lambda v: v == "still ", 3)
                    if got != "still ":
                        return fail(f"an on-screen keyboard typing {label} sent "
                                    f"{TERMINAL_INPUTS[inputs_before:]} ({got!r}), wanted 'still '")
                # While the keyboard holds the word open, the pane shows only what it
                # has not sent yet ("s" went down already), in xterm's composition box.
                if previews != ["t", "ti", "til", "till"]:
                    return fail(f"the open word's preview showed {previews}, wanted "
                                "['t', 'ti', 'til', 'till']")
                # A real key still goes through xterm, once, after all of that.
                inputs_before = len(TERMINAL_INPUTS)
                cdp.key("o", "KeyO", text="o")
                cdp.key("k", "KeyK", text="k")
                sent = until(lambda at=inputs_before: TERMINAL_INPUTS[at:],
                             lambda v: len(v) >= 2, 5)
                if sent != ["o", "k"]:
                    return fail(f"typing 'ok' on a real keyboard after the on-screen one sent {sent}")

                # A terminal outlives its socket now, so the page is a switcher
                # over several of them. Start a second one and the row must
                # carry both, each with its own xterm still in the document:
                # one shared screen reset on every switch is the failure this
                # catches, and it looks identical until you go back to a tab.
                cdp.click(launchers[1]["x"], launchers[1]["y"])
                tabs = until(
                    lambda: cdp.evaluate(
                        "[...document.querySelectorAll('#terminal-tabs button')].map(b => {"
                        " const r = b.getBoundingClientRect();"
                        " return {t: b.textContent, on: b.classList.contains('active'),"
                        "  x: r.x + r.width / 2, y: r.y + r.height / 2};"
                        " })"
                    ), lambda v: len(v) == 2, 5)
                if not tabs or len(tabs) != 2:
                    return fail(f"a second launcher did not leave two terminal tabs: {tabs}")
                if [t["on"] for t in tabs] != [False, True]:
                    return fail(f"the tab just started is not the one showing: {tabs}")
                screens = cdp.evaluate(
                    "document.querySelectorAll('#terminal-screen .xterm').length"
                )
                if screens != 2:
                    return fail(f"each tab needs its own xterm, found {screens}")
                # What the agent in a tab is doing reaches the row as a dot.
                # Its colour is asserted; how it sits beside the name can only
                # be judged from the picture saved next to the others.
                # The theme's own amber: Synthwave's is yellower than Default's.
                hue = cdp.evaluate(
                    "getComputedStyle(document.documentElement).getPropertyValue('--amber').trim()")
                amber = f"rgb({hue})"
                dot = until(
                    lambda: cdp.evaluate(
                        "(() => { const b = document.querySelector("
                        "'#terminal-tabs button[data-state=\"waiting\"]');"
                        " return b ? getComputedStyle(b, '::before').backgroundColor : null; })()"
                    ), lambda v, want=amber: v == want, 5)
                if dot != amber:
                    return fail(f"a tab waiting on the owner has no amber dot: {dot}")
                shot.with_name("cockpit-tabs.png").write_bytes(
                    base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
                # Both agents finish: the one on screen has been looked at and
                # dims, the one behind it stays bright until it is shown.
                with TERMINAL_LOCK:
                    for sess in TERMINAL_STATE:
                        sess["state"] = "done"
                _terminal_broadcast()
                done = until(
                    lambda: cdp.evaluate(
                        "[...document.querySelectorAll('#terminal-tabs button')]"
                        ".map(b => getComputedStyle(b, '::before').backgroundColor)"
                    ), lambda v: v == ["rgb(74, 222, 128)", "rgba(74, 222, 128, 0.35)"], 5)
                if done != ["rgb(74, 222, 128)", "rgba(74, 222, 128, 0.35)"]:
                    return fail(f"finished tabs: unshown must be bright, shown dim: {done}")
                # A command it left running gives even the shown one its own paler,
                # undimmed green (style.css `[data-shells]`).
                with TERMINAL_LOCK:
                    TERMINAL_STATE[1]["shells"] = True
                _terminal_broadcast()
                shells = ["rgb(74, 222, 128)", "rgb(187, 247, 208)"]
                done = until(
                    lambda: cdp.evaluate(
                        "[...document.querySelectorAll('#terminal-tabs button')]"
                        ".map(b => getComputedStyle(b, '::before').backgroundColor)"
                    ), lambda v, want=shells: v == want, 5)
                if done != shells:
                    return fail(f"a finished tab running a command must turn pale green: {done}")
                with TERMINAL_LOCK:
                    for sess in TERMINAL_STATE:
                        sess["state"] = "waiting"
                        sess.pop("shells", None)
                _terminal_broadcast()

                # Switching back shows the first one's own screen, and the one
                # it left keeps running: the page must not reconnect or reset.
                cdp.click(tabs[0]["x"], tabs[0]["y"])
                first_tab = tabs[0]["t"]
                second_tab = tabs[1]["t"]
                switched = until(
                    lambda: cdp.evaluate(
                        "(() => { const on ="
                        " document.querySelector('#terminal-tabs button.active');"
                        " const shown ="
                        " [...document.querySelectorAll('#terminal-screen .term-tab')]"
                        "  .filter(e => !e.hidden).length;"
                        " return {on: on?.textContent, shown}; })()"
                    ), lambda v, want=first_tab: v and v["on"] == want, 5)
                if not switched or switched["shown"] != 1:
                    return fail(f"switching tabs did not show exactly one screen: {switched}")
                # Ctrl+digit picks a tab by its place in the row, pressed from
                # inside the focused terminal, whose xterm would otherwise eat it.
                # Pressed as Belgian AZERTY sends it: the digit row's keys carry
                # "é" and "&" unshifted, so only the physical code names the tab.
                active_js = ("document.querySelector('#terminal-tabs button.active')"
                             "?.textContent ?? null")
                for digit, key, want in (("2", "é", second_tab), ("1", "&", first_tab)):
                    cdp.key(key, f"Digit{digit}", modifiers=2)
                    picked = until(lambda js=active_js: cdp.evaluate(js),
                                   lambda v, w=want: v == w, 5)
                    if picked != want:
                        return fail(f"Ctrl+{digit} did not show tab {want}: {picked}")
                    # The chip follows the tab on screen, never the one left behind.
                    spoke = until(lambda: cdp.evaluate(
                        "(() => { const b = document.querySelector('#terminal-tabs button.active');"
                        " return {chip: document.getElementById('terminal-status').textContent,"
                        " name: (b.title || b.dataset.tip || '').split(' — ')[0]}; })()"),
                        lambda v: v["name"] and v["chip"].endswith(" " + v["name"]), 5)
                    if not (spoke["name"] and spoke["chip"].endswith(" " + spoke["name"])):
                        return fail(f"after Ctrl+{digit} the terminal chip still speaks for "
                                    f"another tab: {spoke}")
                # Off the terminal the same chord is the page key.
                here = cdp.evaluate("document.body.dataset.mode")
                if here == "board":
                    return fail("the terminal check already starts on the board page")
                cdp.evaluate("document.activeElement.blur()")
                cdp.key("é", "Digit2", modifiers=2)
                paged = until(lambda: cdp.evaluate("document.body.dataset.mode"),
                              lambda m: m == "board", 5)
                if paged != "board":
                    return fail(f"Ctrl+2 off the terminal did not open the board: {paged}")
                cdp.evaluate("document.querySelector("
                             f"'#modes button[data-mode=\"{here}\"]').click()")
                until(lambda: cdp.evaluate("document.body.dataset.mode"),
                      lambda m, h=here: m == h, 5)

                # Stop is the only thing that ends a terminal now, so it arms on
                # the first click and only sends on the second. No dialog is
                # involved on purpose: a script dialog blocks WebKit's main
                # thread, and this check is where that showed up — with a
                # `confirm()` in this handler the page stopped processing every
                # socket frame on every tab until something answered it.
                #
                # Two assertions rather than one, because they fail for
                # different reasons: that nothing covers the button (a real
                # pointer would reach it), and that arming and sending work.
                # The presses go through the element rather than through
                # synthesised mouse events — those do not reach this button
                # here even at a point `elementFromPoint` resolves to it, and
                # a check that cannot be trusted to click is worse than one
                # that says plainly which half it proved.
                # A tab has no name between its launch and the gateway's ack,
                # and stop needs one — the button says so by staying disabled.
                # Waiting on that is what makes this leg deterministic; clicking
                # straight after the switch raced the ack and read as a dead
                # button perhaps one run in three.
                ready = until(
                    lambda: cdp.evaluate(
                        "document.getElementById('terminal-stop').disabled"
                    ), lambda v: v is False, 5)
                if ready is not False:
                    return fail("the stop button never became usable for the shown tab")
                reachable = cdp.evaluate(
                    "(() => { const b = document.getElementById('terminal-stop');"
                    " if (!b || b.hidden) return 'no stop button';"
                    " const r = b.getBoundingClientRect();"
                    " const at = document.elementFromPoint(r.x + r.width / 2,"
                    "   r.y + r.height / 2);"
                    " return at === b ? 'ok' : 'covered by ' + (at?.id || at?.tagName); })()"
                )
                if reachable != "ok":
                    return fail(f"the stop button is not clickable: {reachable}")
                cdp.evaluate("document.getElementById('terminal-stop').click()")
                armed = cdp.evaluate(
                    "(() => { const b = document.getElementById('terminal-stop');"
                    " return {armed: b.classList.contains('armed'), text: b.textContent,"
                    "  tabs: document.querySelectorAll('#terminal-tabs button').length}; })()"
                )
                if not armed["armed"] or armed["tabs"] != 2:
                    return fail(f"the first click on stop did not just arm it: {armed}")
                cdp.evaluate("document.getElementById('terminal-stop').click()")
                left = until(
                    lambda: cdp.evaluate(
                        "[...document.querySelectorAll('#terminal-tabs button')]"
                        ".map(b => b.textContent)"
                    ), lambda v: len(v) == 1, 5)
                if not left or left != [second_tab]:
                    return fail(f"stop did not end exactly the tab that was showing: {left}")
                # Closing the tab on screen puts its neighbour there, as a
                # browser's tab row does, rather than leaving the panel empty.
                neighbour = until(
                    lambda: cdp.evaluate(
                        "document.querySelector('#terminal-tabs button.active')"
                        "?.textContent ?? null"
                    ), lambda v, t=second_tab: v == t, 5)
                if neighbour != second_tab:
                    return fail("stopping the tab on screen did not show its neighbour: "
                                f"{neighbour}")

                # The tab that is showing when the page goes away is the one
                # that has to come back, so put the survivor on screen first —
                # which is also the state a stop leaves behind, minus the click.
                remaining = until(
                    lambda: cdp.evaluate(
                        "[...document.querySelectorAll('#terminal-tabs button')].map(b => {"
                        " const r = b.getBoundingClientRect();"
                        " return {t: b.textContent, x: r.x + r.width / 2,"
                        "  y: r.y + r.height / 2}; })"
                    ), lambda v: isinstance(v, list) and len(v) == 1, 5)
                if not isinstance(remaining, list) or len(remaining) != 1:
                    return fail(f"expected one tab left after stop: {remaining}")
                cdp.click(remaining[0]["x"], remaining[0]["y"])
                on_screen = until(
                    lambda: cdp.evaluate(
                        "(() => { const on ="
                        " document.querySelector('#terminal-tabs button.active');"
                        " return on ? on.textContent : null; })()"
                    ), lambda v, want=left[0]: v == want, 5)
                if on_screen != left[0]:
                    return fail(f"could not put the surviving tab on screen: {on_screen}")

                # The gateway restarting under an open page (git_sync restarts
                # hai-surface whenever its code changes): the tab must attach
                # again on its own, and the replay must replace the frozen
                # screen rather than land on top of it.
                rows_js = ("document.querySelector('#terminal-screen"
                           " .term-tab:not([hidden]) .xterm-rows')?.textContent ?? ''")
                # "line 200" is the last row of the launch output, still on screen.
                if "line 200" not in cdp.evaluate(rows_js):
                    return fail("the surviving tab never showed its launch output")
                _terminal_drop_all()
                reattached = until(lambda js=rows_js: cdp.evaluate(js),
                                   lambda v: "replayed hai-" in v and "line 200" not in v, 10)
                if "replayed hai-" not in reattached or "line 200" in reattached:
                    return fail("a dropped terminal socket left the tab frozen instead of "
                                f"re-attaching: {reattached[:200]!r}")

                # xterm's own parser throwing leaves its write queue stuck for
                # good while the socket stays open (2026-10-27). Stood in for
                # by an xterm whose writes never complete: the tab must swap
                # it for a fresh one, attach again, and draw live output after.
                cdp.evaluate(
                    "(() => { document.querySelector('#terminal-screen"
                    " .term-tab:not([hidden])').dataset.frozen = '1';"
                    " const T = window.Terminal.prototype; window.__termWrite = T.write;"
                    " T.write = function (d, cb) { window.__frozenTerm ??= this;"
                    "  if (this !== window.__frozenTerm)"
                    "   return window.__termWrite.call(this, d, cb);"
                    " }; })()")
                _terminal_output("written into the frozen xterm\r\n")
                fresh_js = ("document.querySelector('#terminal-screen"
                            " .term-tab:not([hidden]):not([data-frozen])"
                            " .xterm-rows')?.textContent ?? ''")
                rebuilt = until(lambda js=fresh_js: cdp.evaluate(js),
                                lambda v: "replayed hai-" in v, 15)
                if "replayed hai-" not in rebuilt:
                    return fail("a terminal whose xterm stopped parsing stayed frozen "
                                f"instead of rebuilding: {rebuilt[:200]!r}")
                _terminal_output("live after the rebuild\r\n")
                live = until(lambda js=fresh_js: cdp.evaluate(js),
                             lambda v: "live after the rebuild" in v, 5)
                cdp.evaluate("window.Terminal.prototype.write = window.__termWrite")
                if "live after the rebuild" not in live:
                    return fail(f"the rebuilt terminal drew no live output: {live[:200]!r}")

                # A box squeezed mid-layout must never reach tmux as a size:
                # opening the real window sent 9x24 for one frame, and Claude
                # Code kept the row heights it wrapped to at 9 columns for good.
                # Squeezed here by hand, two frames waited so the observer has
                # fired, then released — the release's size proves it was
                # listening at all.
                with TERMINAL_LOCK:
                    sent_before = len(TERMINAL_SIZES)
                squeeze = (
                    "new Promise(r => { const t = document.querySelector("
                    "'#terminal-screen .term-tab:not([hidden])');"
                    " t.style.setProperty('width', %s, 'important');"
                    " requestAnimationFrame(() => requestAnimationFrame("
                    "() => r(t.clientWidth))); })")
                narrow = cdp.evaluate(squeeze % "'70px'")
                if not isinstance(narrow, (int, float)) or not 0 < narrow <= 100:
                    return fail(f"could not squeeze the terminal box to test it: {narrow!r}")
                cdp.evaluate(squeeze % "''")
                grown = until(lambda b=sent_before: TERMINAL_SIZES[b:],
                              lambda v: any(c >= 20 for c, _ in v), 5)
                if not grown or not any(c >= 20 for c, _ in grown):
                    return fail(f"releasing a squeezed terminal sent no size: {grown!r}")
                tiny = [s for s in grown if s[0] < 20 or s[1] < 5]
                if tiny:
                    return fail(f"a terminal box mid-layout reached tmux as {tiny}: "
                                "Claude Code keeps the rows it wrapped to")

                # Reloading is the whole point of remembering the tab: the tmux
                # sessions outlive the page, but which one was on screen is page
                # state, and the cockpit is loaded fresh on every orb round trip
                # and every mode swap. This runs last because a reload drops the
                # page back into its default mode, where the terminal panel is
                # scrolled away — the hidden attribute is what is asserted here,
                # not visibility, so that costs nothing.
                #
                # A read straight after a reload answers from the document being
                # torn down, so mark this one first and wait for the mark to go.
                # Two finished sessions this page never showed, one whose finish
                # was already seen before the reload and one that finished again
                # since: the window reloads the cockpit on every close, and only
                # the first may come back dim.
                seen_key = TERMINAL_STATE[0]["key"]
                with TERMINAL_LOCK:
                    for n, since in ((91, "s1"), (92, "s2")):
                        TERMINAL_STATE.append({"name": f"hai-{seen_key}-{n}", "key": seen_key,
                                               "title": seen_key, "state": "done",
                                               "since": since, "cwd": TERMINAL_DIRS["cwd"]})
                cdp.evaluate("localStorage.setItem('pronis.terminal.seen', JSON.stringify("
                             f"{{'hai-{seen_key}-91': 's1', 'hai-{seen_key}-92': 's1'}}))")
                # The header's pick on the owner's own box, through the same reload: the box's
                # models were fetched only as the menu opened, which rebuilt the open menu
                # under the pointer and slid the pick to another row (2026-11-08).
                header_pick = MODELS_VIEW["choices"]["header"]["selected"]
                box_pick = SHARED_VIEW["options"][0]["id"]
                MODELS_VIEW["choices"]["header"]["selected"] = box_pick
                sharing_frames.clear()
                # The first answer fails, as it did when the reload landed while hai-context
                # restarted: the page asks again rather than keep a lone fallback row.
                shared_failures[0] = 1
                # A saved entry leaves no draft, only the base: a reload showed the draft
                # alone, an empty box until day.read answered, ~20 s live (2026-11-13).
                cdp.evaluate("localStorage.setItem('pronis.objective.base', 'kept objective');"
                             " localStorage.setItem('pronis.objective.draft', '');"
                             " document.getElementById('journal-entry').value = 'kept objective'")
                # Saved means in the note too, which journal.read answers from on connect,
                # and in the box: other text there would be an edit the reload saves.
                TODAY_NOTE["objective"] = "kept objective"
                cdp.evaluate("window.__preReload = true")
                cdp.call("Page.reload")
                if until(lambda: cdp.evaluate("window.__preReload === undefined"),
                         lambda v: v is True, 20) is not True:
                    return fail("the cockpit never came back from a reload")
                # Every document is pinned to the morning, whose objective no day.read refills.
                box_back = until(lambda: cdp.evaluate(
                    "document.getElementById('journal-entry').value"),
                    lambda v: v == "kept objective", 10)
                if box_back != "kept objective":
                    return fail(f"a reload emptied the saved objective from its box: {box_back!r}")
                back = until(
                    lambda: cdp.evaluate(
                        "(() => { const on ="
                        " document.querySelector('#terminal-tabs button.active');"
                        " const shown ="
                        " [...document.querySelectorAll('#terminal-screen .term-tab')]"
                        "  .filter(e => !e.hidden).length;"
                        " return {on: on ? on.textContent : null, shown}; })()"
                    ), lambda v, want=left[0]: isinstance(v, dict)
                    and v.get("on") == want and v.get("shown") == 1, 20)
                # `until` hands back the last value it polled when it times out,
                # not None, so the predicate has to be re-asserted here — a
                # truthy dict that never matched reads as success otherwise, and
                # this leg passed with the restore deleted until it did.
                if not isinstance(back, dict) or back.get("on") != left[0] \
                        or back.get("shown") != 1:
                    state = cdp.evaluate(
                        "(() => ({tabs:"
                        " [...document.querySelectorAll('#terminal-tabs button')]"
                        "  .map(b => b.textContent),"
                        " want: localStorage.getItem('pronis.terminal.tab')}))()"
                    )
                    return fail(f"a reload did not come back to the tab that was "
                                f"showing: {state}")
                picked_js = ("(() => { const s = document.querySelector('#model-select');"
                             " const o = s.selectedOptions[0];"
                             " return [s.value, o && o.textContent,"
                             " o && o.parentElement.label]; })()")
                want_pick = [box_pick, "Qwen3-8B", "tiiny"]
                shown_pick = until(lambda js=picked_js: cdp.evaluate(js),
                                   lambda v, want=want_pick: v == want, 10)
                MODELS_VIEW["choices"]["header"]["selected"] = header_pick
                # The transcription switch pressed above is still ticked in the reloaded menu.
                stt_back = until(lambda: cdp.evaluate(on_js),
                                 lambda v: v == "true", 10)
                if stt_back != "true":
                    return fail(f"a reload lost the transcription tick: {stt_back}")
                if sharing_frames != [{"type": "models.shared"}] * 2 or shown_pick != want_pick:
                    return fail(f"after a reload the box pick read {shown_pick} and the page "
                                f"asked {sharing_frames} before the menu opened")
                print("ok reload    a pick on the owner's box is listed before the menu "
                      "opens, asked again after a failed answer", flush=True)
                marks = {f"hai-{seen_key}-91": "rgba(74, 222, 128, 0.35)",
                        f"hai-{seen_key}-92": "rgb(74, 222, 128)"}
                dots = until(
                    lambda: cdp.evaluate(
                        "Object.fromEntries([...document.querySelectorAll('#terminal-tabs button')]"
                        ".map(b => [b.title.split(' — ')[0],"
                        " getComputedStyle(b, '::before').backgroundColor]))"
                    ), lambda v, m=marks: isinstance(v, dict)
                    and all(v.get(k) == c for k, c in m.items()), 5)
                if not isinstance(dots, dict) or any(dots.get(k) != c for k, c in marks.items()):
                    return fail(f"a reload must keep a seen finish dim, a newer one bright: {dots}")
                with TERMINAL_LOCK:
                    TERMINAL_STATE[:] = [t for t in TERMINAL_STATE if t["name"] not in marks]
                _terminal_broadcast()
                # The setup banner's button, clicked where a terminal socket is
                # already up: it starts the installer through the same allowlist
                # a launcher button uses, so what is asserted is a new tab for
                # the `install` key — never a command line from the page.
                # Waited for: the page was reloaded above, and the banner is drawn
                # from the gateway's answer to a query sent once the socket is up.
                if not until(lambda: cdp.evaluate(
                        "!!document.querySelector('#setup .setup-run')"), bool, 10):
                    return fail("the setup banner has no Run setup button to click")
                cdp.evaluate("document.querySelector('#setup .setup-run').click()")
                started = until(
                    lambda: cdp.evaluate(
                        "[...document.querySelectorAll('#terminal-tabs button')]"
                        ".map(b => b.textContent)"
                    ), lambda v: isinstance(v, list) and "install" in v, 5)
                if not isinstance(started, list) or "install" not in started:
                    return fail(f"Run setup did not start the installer tab: {started}")
                print("ok setup     banner raised, Run setup started the install "
                      "launcher", flush=True)
                # While the run goes, the card says so and Run setup cannot start a second one.
                card_run = ("(() => { const s = document.getElementById('setup'),"
                            " r = s.querySelector('.setup-run');"
                            " return {hidden: s.hidden, cls: s.className, text: s.textContent,"
                            " disabled: !r || r.disabled}; })()")
                running = until(lambda js=card_run: cdp.evaluate(js),
                                lambda v: v["disabled"] and "install.sh is running in its tab" in v["text"], 5)
                if not running["disabled"] or "install.sh is running in its tab" not in running["text"]:
                    return fail(f"the setup card does not say the install is still running: {running}")
                # Closed before its end, the tab never reads `done`: the card says the run was cut
                # short and offers Run setup again (owner, 2026-12-08: an update looked finished
                # while its silent last step still restarted the services).
                if not until(lambda: any(t["key"] == "install" for t in TERMINAL_STATE),
                             bool, 5):
                    return fail("the fake never recorded the installer's session")
                _terminal_broadcast()
                if not until(lambda: cdp.evaluate(
                        "[...document.querySelectorAll('#terminal-tabs button')]"
                        ".some(b => b.textContent === 'install' && b.dataset.state)"),
                        bool, 10):
                    return fail("the page never learned the installer's session")
                with TERMINAL_LOCK:
                    TERMINAL_STATE[:] = [t for t in TERMINAL_STATE if t["key"] != "install"]
                _terminal_broadcast()
                cut = until(lambda js=card_run: cdp.evaluate(js),
                            lambda v: "closed before it finished" in v["text"] and not v["disabled"], 5)
                if cut["hidden"] or "closed before it finished" not in cut["text"] or cut["disabled"]:
                    return fail(f"an install tab closed before its end was not named on the card: {cut}")
                shot.with_name("cockpit-setup-cut.png").write_bytes(
                    base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
                cdp.evaluate("document.querySelector('#setup .setup-run').click()")
                started = until(
                    lambda: cdp.evaluate(
                        "[...document.querySelectorAll('#terminal-tabs button')]"
                        ".map(b => b.textContent)"
                    ), lambda v: isinstance(v, list) and "install" in v, 5)
                if not isinstance(started, list) or "install" not in started:
                    return fail(f"Run setup did not start the installer tab again: {started}")
                print("ok setup     the card says the run is going, and names one closed "
                      "before its end", flush=True)
                # That tab finishing re-grades the box by itself, and a box with
                # nothing short left says so rather than hiding the card silently.
                # The page draws the tab before the fake has recorded the session.
                if not until(lambda: any(t["key"] == "install" for t in TERMINAL_STATE),
                             bool, 5):
                    return fail("the fake never recorded the installer's session")
                # The page notices `done` only as a change on a tab it already holds
                # by name, so it must have heard the running session first.
                _terminal_broadcast()
                if not until(lambda: cdp.evaluate(
                        "[...document.querySelectorAll('#terminal-tabs button')]"
                        ".some(b => b.textContent === 'install' && b.dataset.state)"),
                        bool, 10):
                    return fail("the page never learned the installer's session")
                SETUP_FINISHED.set()
                with TERMINAL_LOCK:
                    for sess in TERMINAL_STATE:
                        if sess["key"] == "install":
                            sess["state"] = "done"
                _terminal_broadcast()
                card = until(lambda: cdp.evaluate(
                    "(() => { const s = document.getElementById('setup');"
                    " return {hidden: s.hidden, cls: s.className, text: s.textContent}; })()"),
                    lambda v: v["cls"] == "setup ok", 5)
                SETUP_FINISHED.clear()
                shot.with_name("cockpit-setup-ok.png").write_bytes(
                    base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
                if not card or card["hidden"] or card["cls"] != "setup ok" \
                        or "install.sh finished — every step checks out" not in card["text"]:
                    return fail(f"a finished install run was not confirmed on the card: {card}")
                print("ok setup     the installer's tab finishing re-checks and confirms",
                      flush=True)
                # Update: a box with only code waiting offers Update alone, which starts the `update`
                # launcher (git_sync.py --update), never the installer, and the card follows its tab (D.192).
                upd_view = {**SETUP_VIEW, "steps": [SETUP_VIEW["steps"][0], {
                    "id": "updates", "label": "updates", "ok": False, "missing": ["surface"],
                    "detail": "2 update(s) waiting in surface; Update takes them", "blocking": False,
                    "fix": None, "titles": ["surface: the first title", "surface: the second title"]}]}
                send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "setup.read",
                           "value": upd_view}).encode(), mask=False)
                upd_buttons = ("[...document.querySelectorAll('#setup .setup-buttons button')]"
                               ".map(b => b.textContent + (b.disabled ? ' (off)' : ''))")
                upd_offered = until(lambda js=upd_buttons: cdp.evaluate(js),
                                    lambda v: isinstance(v, list) and "Update" in v, 5)
                shot.with_name("cockpit-setup-update.png").write_bytes(
                    base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
                if upd_offered != ["Update", "check again"]:
                    return fail(f"a box with only code waiting must offer Update alone: {upd_offered}")
                cdp.evaluate("[...document.querySelectorAll('#setup .setup-run')]"
                             ".find(b => b.textContent === 'Update').click()")
                upd_started = until(
                    lambda: cdp.evaluate(
                        "[...document.querySelectorAll('#terminal-tabs button')]"
                        ".map(b => b.textContent)"
                    ), lambda v: isinstance(v, list) and "update" in v, 5)
                if not isinstance(upd_started, list) or "update" not in upd_started \
                        or upd_started.count("install") != started.count("install"):
                    return fail(f"Update did not start the update tab alone: {upd_started}")
                upd_running = until(lambda js=upd_buttons: cdp.evaluate(js), lambda v: v == ["Update (off)", "check again"], 5)
                upd_note = cdp.evaluate("document.getElementById('setup').textContent")
                if upd_running != ["Update (off)", "check again"] or "Update is running in its tab" not in upd_note:
                    return fail(f"the card does not say Update is still running: {upd_running} {upd_note!r}")
                if not until(lambda: any(t["key"] == "update" for t in TERMINAL_STATE), bool, 5):
                    return fail("the fake never recorded the update session")
                _terminal_broadcast()
                if not until(lambda: cdp.evaluate(
                        "[...document.querySelectorAll('#terminal-tabs button')]"
                        ".some(b => b.textContent === 'update' && b.dataset.state)"),
                        bool, 10):
                    return fail("the page never learned the update session")
                SETUP_FINISHED.set()
                with TERMINAL_LOCK:
                    for sess in TERMINAL_STATE:
                        if sess["key"] == "update":
                            sess["state"] = "done"
                _terminal_broadcast()
                upd_card = until(lambda: cdp.evaluate("document.getElementById('setup').textContent"),
                                 lambda v: v and "Update finished — every step checks out" in v, 5)
                SETUP_FINISHED.clear()
                if not upd_card:
                    return fail("a finished Update was not confirmed on the card: "
                                + cdp.evaluate("document.getElementById('setup').textContent"))
                print("ok setup     code waiting offers Update alone; it starts the update tab and the "
                      "card follows it to its end", flush=True)
                # Only a service still on the old code: the run is over, the sync restarts it by
                # itself, so the card reads finished and says so, with Restart now and Later.
                settle_view = {**SETUP_VIEW, "steps": [SETUP_VIEW["steps"][0], {
                    "id": "restarts", "label": "restarts", "ok": False, "missing": ["hai-surface"],
                    "detail": "hai-surface restarts on the next sync; the restart button restarts them now",
                    "blocking": False, "fix": None}]}
                send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "setup.read",
                           "value": settle_view}).encode(), mask=False)
                settle = until(lambda: cdp.evaluate(
                    "(() => { const s = document.getElementById('setup');"
                    " return {hidden: s.hidden, cls: s.className, text: s.textContent,"
                    " buttons: [...s.querySelectorAll('.setup-buttons button')].map(b => b.textContent)}; })()"),
                    lambda v: v and "Nothing to do now" in v["text"], 5)
                shot.with_name("cockpit-setup-settling.png").write_bytes(
                    base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
                if not settle or settle["hidden"] or settle["cls"] != "setup ok" \
                        or settle["buttons"] != ["Restart now", "Later"] \
                        or "hai-surface switches to the new code by itself" not in settle["text"]:
                    return fail(f"a box with only restarts left does not read finished: {settle}")
                cdp.evaluate("[...document.querySelectorAll('#setup .setup-buttons button')]"
                             ".find(b => b.textContent === 'Later').click()")
                if not until(lambda: cdp.evaluate("document.getElementById('setup').hidden"), bool, 5):
                    return fail("Later did not close the card")
                print("ok setup     only restarts left reads finished: Restart now or Later, Later closes it",
                      flush=True)
                # "Save and install" on the card runs in the background: no terminal tab opens, the card's
                # note follows the gateway's run, and the box is re-checked when it ends.
                picker_view = {**SETUP_VIEW, "steps": [*SETUP_VIEW["steps"], {
                    "id": "companions", "label": "companion apps", "ok": False, "missing": ["obsidian"],
                    "detail": "1 not installed", "blocking": False, "fix": None, "chosen": [],
                    "options": [{"id": "obsidian", "label": "Obsidian", "version": "1.9.10",
                                 "why": "the vault editor", "chosen": False,
                                 "installed": False, "needs_sudo": False}]}]}
                send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "setup.read",
                           "value": picker_view}).encode(), mask=False)
                if not until(lambda: cdp.evaluate(
                        "!!document.querySelector('#setup [data-companion=obsidian]')"), bool, 5):
                    return fail("the card offered no companion picker")
                del setup_companions_frames[:]
                tabs_before = cdp.evaluate("document.querySelectorAll('#terminal-tabs button').length")
                cdp.evaluate("document.querySelector('#setup [data-companion=obsidian]').click();"
                             "document.querySelector('#setup .setup-save').click()")
                asked = until(lambda: list(setup_companions_frames), lambda v: len(v) == 1, 5)
                if asked != [{"type": "setup.companions", "ids": ["obsidian"]}]:
                    return fail(f"the card's Save and install did not send the tick: {asked}")
                running = until(lambda: cdp.evaluate(
                    "document.getElementById('setup').textContent"),
                    lambda v: v and "installing obsidian (download" in v, 6)
                if not running:
                    return fail("the card never showed the background install running: "
                                + cdp.evaluate("document.getElementById('setup').textContent"))
                SETUP_FINISHED.set()
                ended = until(lambda: cdp.evaluate("document.getElementById('setup').textContent"),
                              lambda v: v and "companions.sh finished" in v, 10)
                SETUP_FINISHED.clear()
                tabs_after = cdp.evaluate("document.querySelectorAll('#terminal-tabs button').length")
                if not ended or tabs_after != tabs_before:
                    return fail(f"the background install did not end on the card, or opened a tab: {ended!r}"
                                f" {tabs_before} -> {tabs_after}")
                print("ok setup     Save and install runs in the background, the card follows it and re-checks",
                      flush=True)
                print(f"ok terminal  2 tabs, own xterm each, switched back, "
                      f"an image paste sent {pasted - pastes_before} paste_image "
                      f"frame(s), stop armed then ended {first_tab}, "
                      f"{left[0]} still live and reopened after a reload", flush=True)
            elif b["mode"] == "cockpit":
                # talk.js asked for the list on socket open, like research.js.
                titles = [t["title"] for t in TALK_LIST["talks"]]
                rows = until(lambda: cdp.evaluate(
                    "[...document.querySelectorAll('#talk-list .session-title')]"
                    ".map(e => e.textContent)"), lambda v, t=titles: v == t, 5)
                if rows != titles:
                    return fail(f"the talk list did not render on socket open: {rows}")
                # An unread @jarvis talk wears a static dot (no animation, it would read as
                # "answering") with its label; a read one wears none.
                unread = cdp.evaluate(
                    "[...document.querySelectorAll('#talk-list .session')].map(r => { const d = "
                    "r.querySelector('.session-unread'); return d && d.checkVisibility() ? "
                    "[d.getAttribute('aria-label'), getComputedStyle(d).animationName, r.title, "
                    "r.querySelector('.session-source')?.textContent] : null; })")
                if unread != [None, ["Unread @jarvis answer", "none", "why is the orb grey \u00b7 2 "
                                     "messages \u00b7 from @jarvis in family on whatsapp",
                                     "@jarvis \u00b7 family"]]:
                    return fail(f"an unread @jarvis talk is not marked in the list: {unread}")
                del TALK_ASKS[:]
                cdp.evaluate("document.getElementById('talk-new').click()")
                cdp.evaluate("document.querySelectorAll('#talk-list .session')[1].click()")
                current = until(lambda: cdp.evaluate(
                    "[...document.querySelectorAll('#talk-list .session')]"
                    ".map(r => r.getAttribute('aria-current'))"),
                    lambda v: v == ["false", "true"], 5)
                asks = [(a["type"], a.get("id")) for a in TALK_ASKS]
                if asks != [("talk.new", None), ("talk.open", "bbbbbbbbbbbb")] \
                        or current != ["false", "true"]:
                    return fail(f"New talk / a row click did not reach the gateway: "
                                f"{asks}, current {current}")
                # The cross: on every saved row, the current one too, a corner taking no
                # width from the title, armed and the same width on the first click with
                # nothing sent, talk.delete on the second.
                rows_w = cdp.evaluate("[...document.querySelectorAll('#talk-list .session')]"
                                      ".map(r => r.parentElement.clientWidth - r.offsetWidth)")
                cross = "document.querySelectorAll('#talk-list .session-del')"
                hidden = cdp.evaluate(f"[...{cross}].map(b => getComputedStyle(b).display"
                                      " === 'none' ? 'hidden' : 'visible')")
                width = cdp.evaluate(f"{cross}[0].getBoundingClientRect().width")
                del TALK_ASKS[:]
                cdp.evaluate(f"{cross}[0].click()")
                armed = cdp.evaluate(f"(() => {{ const b = {cross}[0]; return {{armed: "
                                     "b.classList.contains('armed'), color: getComputedStyle(b)"
                                     ".color, width: b.getBoundingClientRect().width}; })()")
                sent_early = list(TALK_ASKS)
                shot.with_name("cockpit-talk-armed.png").write_bytes(
                    base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
                cdp.evaluate(f"{cross}[0].click()")
                left = until(lambda: cdp.evaluate(
                    "[...document.querySelectorAll('#talk-list .session-title')]"
                    ".map(e => e.textContent)"), lambda v: v == ["why is the orb grey"], 5)
                asks = [(a["type"], a.get("id")) for a in TALK_ASKS]
                bad = cdp.evaluate("getComputedStyle(document.body).getPropertyValue('--bad')")
                if hidden != ["visible", "visible"] or sent_early or not armed["armed"] \
                        or armed["width"] != width or width > 24 or rows_w != [0, 0] \
                        or asks != [("talk.delete", "aaaaaaaaaaaa")] \
                        or left != ["why is the orb grey"]:
                    return fail(f"the talk cross did not arm then delete: visibility {hidden}, "
                                f"width {width}, rows short of their group by {rows_w}, "
                                f"armed {armed} (--bad {bad}), sent early "
                                f"{sent_early}, asks {asks}, left {left}")
                print("ok talk      past talks listed, New talk and a row click sent, "
                      "the opened one marked current, the cross armed then deleted",
                      flush=True)
                # Research the owner asked for himself joins Talk's list by time; an
                # agent's does not. Its row opens the Research panel on top, on that page,
                # and All research opens the same panel.
                mixed = {"pages": [
                    {"slug": "mine", "title": "my own question", "updated": "2026-10-09",
                     "modified": "2026-10-09T10:00:00", "asked_by": "owner"},
                    {"slug": "theirs", "title": "an agent's question", "updated": "2026-10-10",
                     "modified": "2026-10-10T10:00:00", "asked_by": ""}]}
                send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "research.list",
                                                       "value": mixed}).encode(), mask=False)
                listed = until(lambda: cdp.evaluate(
                    "[...document.querySelectorAll('#talk-list .session')].map(r =>"
                    " [r.querySelector('.session-title').textContent,"
                    " r.classList.contains('session-research')])"),
                    lambda v: v == [["my own question", True], ["why is the orb grey", False]], 5)
                if listed != [["my own question", True], ["why is the orb grey", False]]:
                    return fail(f"Talk's list did not show only the owner's research by time: {listed}")
                # The filter at the list's top: chat answers keep the @jarvis talks, my talks
                # the rest, everything adds his research back; the talk on screen (a new one
                # here) stays listed under any pick, and the pick is kept for the next visit.
                jarvis = TALK_LIST["talks"][1]
                filtered = {"current": "cccccccccccc", "talks": [
                    {"id": "cccccccccccc", "title": "New talk", "updated": None, "count": 0},
                    jarvis,
                    {"id": "dddddddddddd", "title": "fix the printer", "updated": "2026-10-07T09:00:00",
                     "count": 2}]}
                send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "talk.list",
                                                       "value": filtered}).encode(), mask=False)
                titles_js = ("[...document.querySelectorAll('#talk-list .session-title')]"
                             ".map(e => e.textContent)")
                seen = {}
                for pick, want in (("all", ["New talk", "my own question", "why is the orb grey",
                                            "fix the printer"]),
                                   ("chat", ["New talk", "why is the orb grey"]),
                                   ("mine", ["New talk", "fix the printer"])):
                    cdp.evaluate(f"(() => {{ const s = document.getElementById('talk-filter');"
                                 f" s.value = '{pick}'; s.dispatchEvent(new Event('change')); }})()")
                    seen[pick] = until(lambda j=titles_js: cdp.evaluate(j), lambda v, w=want: v == w, 5)
                kept = cdp.evaluate("localStorage.getItem('hai-talk-filter')")
                first = cdp.evaluate("document.querySelector('.talk-side > .talk-bar').firstElementChild.id")
                shot.with_name("cockpit-talk-filter.png").write_bytes(
                    base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
                cdp.evaluate("(() => { const s = document.getElementById('talk-filter');"
                             " s.value = 'all'; s.dispatchEvent(new Event('change')); })()")
                send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "talk.list", "value": {
                    "current": "bbbbbbbbbbbb", "talks": [jarvis]}}).encode(), mask=False)
                if seen != {"all": ["New talk", "my own question", "why is the orb grey", "fix the printer"],
                            "chat": ["New talk", "why is the orb grey"],
                            "mine": ["New talk", "fix the printer"]} \
                        or kept != "mine" or first != "talk-filter":
                    return fail(f"Talk's filter did not sort the list: {seen}, kept {kept!r}, "
                                f"first in the column {first!r}")
                print("ok talk filt the list's filter shows everything, chat answers or my talks, "
                      "keeps the talk on screen and the pick", flush=True)
                # One chat reads as one row: its earlier talks fold under the newest behind a
                # count, the fold opens on a click, and opens by itself when one of them is on
                # screen. Another chat, or the same chat called with another word, keeps its own row.
                fam = {"kind": "jarvis", "network": "whatsapp", "room": "family"}
                grouped = [
                    {"id": "eeeeeeeeeeee", "title": "and tomorrow?", "updated": "2026-10-09T08:00:00",
                     "count": 2, "source": fam},
                    jarvis,
                    {"id": "ffffffffffff", "title": "ask ana", "updated": "2026-10-08T12:00:00",
                     "count": 2, "unread": True, "source": {**fam, "trigger": "axela"}},
                    {"id": "gggggggggggg", "title": "who won", "updated": "2026-10-06T12:00:00",
                     "count": 2, "source": fam}]
                send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "talk.list", "value": {
                    "current": "dddddddddddd", "talks": grouped}}).encode(), mask=False)
                rows_js = ("[...document.querySelectorAll('#talk-list .session-group')].map(g =>"
                           " [g.querySelector('.session-title').textContent,"
                           " g.nextElementSibling?.matches('.talk-earlier') ? g.nextElementSibling.textContent : '',"
                           " Boolean(g.querySelector('.session-unread'))])")
                # His research row ("my own question", newest) stays in the list on "all".
                folded = until(lambda js=rows_js: cdp.evaluate(js), lambda v: len(v) == 3, 5)
                cdp.evaluate("document.querySelector('#talk-list .talk-earlier').click()")
                unfolded = until(lambda js=rows_js: cdp.evaluate(js), lambda v: len(v) == 5, 5)
                shot.with_name("cockpit-talk-grouped.png").write_bytes(
                    base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
                cdp.evaluate("document.querySelector('#talk-list .talk-earlier').click()")
                send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "talk.list", "value": {
                    "current": "gggggggggggg", "talks": grouped}}).encode(), mask=False)
                onscreen = until(lambda: cdp.evaluate(
                    "[...document.querySelectorAll('#talk-list .session')].map(r =>"
                    " r.getAttribute('aria-current'))"), lambda v: "true" in v, 5)
                # A folded head wears the unread dot of any talk it hides.
                mine_row = ["my own question", "", False]
                if folded != [mine_row, ["and tomorrow?", "\u25b8 2 earlier", True], ["ask ana", "", True]] \
                        or unfolded != [mine_row, ["and tomorrow?", "\u25be 2 earlier", True],
                                        ["why is the orb grey", "", True], ["who won", "", False],
                                        ["ask ana", "", True]] \
                        or onscreen != [None, "false", "false", "true", "false"]:
                    return fail(f"one chat's talks did not fold under its newest: {folded}, "
                                f"unfolded {unfolded}, on screen {onscreen}")
                # New talk's menu: the chevron opens the auto-new choice under it, in the viewport.
                cdp.evaluate("document.getElementById('talk-new-more').click()")
                menu = until(lambda: cdp.evaluate(
                    "(() => { const m = document.getElementById('talk-new-menu'), r = m.getBoundingClientRect(),"
                    " b = document.getElementById('talk-new-more').getBoundingClientRect();"
                    " return m.matches(':popover-open') && r.top >= b.bottom && r.right <= innerWidth"
                    " && m.contains(document.getElementById('talk-fresh')); })()"), lambda v: v is True, 5)
                shot.with_name("cockpit-talk-new-menu.png").write_bytes(
                    base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
                cdp.evaluate("document.getElementById('talk-new-menu').hidePopover()")
                send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "talk.list", "value": {
                    "current": "bbbbbbbbbbbb", "talks": [jarvis]}}).encode(), mask=False)
                if menu is not True:
                    return fail(f"New talk's menu did not open under its chevron with the auto-new choice: {menu}")
                print("ok talk grp  one chat's talks fold under its newest and open on a click or when one"
                      " is on screen; New talk's menu holds the auto-new choice", flush=True)
                lifted_js = ("(() => { const d = document.querySelector('dialog.lift[open]');"
                             " return d ? d.dataset.panel : null; })()")
                del research_reads[:]
                cdp.evaluate("document.querySelector('#talk-list .session-research').click()")
                opened = until(lambda j=lifted_js: cdp.evaluate(j), lambda v: v == "research", 5)
                read = until(lambda: [r.get("slug") for r in research_reads], lambda v: v == ["mine"], 5)
                if opened != "research" or read != ["mine"]:
                    return fail(f"a research row did not open its page on top: {opened}, read {read}")
                cdp.evaluate("window.haiPanels.close('research')")
                cdp.evaluate("document.getElementById('talk-research').click()")
                opened = until(lambda j=lifted_js: cdp.evaluate(j), lambda v: v == "research", 5)
                cdp.evaluate("window.haiPanels.close('research')")
                if opened != "research" or cdp.evaluate(lifted_js):
                    return fail(f"All research did not open the Research panel on top: {opened}")
                send_frame(PAGE_SOCKET[0], json.dumps({"type": "CUSTOM", "name": "research.list",
                                                       "value": RESEARCH_LIST}).encode(), mask=False)
                print("ok talk res  only the owner's research joins Talk's list, its row and "
                      "All research open the Research panel on top", flush=True)
                # Subagents stay folded under their session, behind its own
                # caret: a click on the row reads the session and nothing more.
                rows = until(lambda: cdp.evaluate(HISTORY_ROWS),
                             lambda v: v == [[False, "Autostart configuration"]], 5)
                if rows != [[False, "Autostart configuration"]]:
                    return fail(f"past sessions did not list the parent alone: {rows}")
                fold = cdp.evaluate(
                    "document.querySelector('#history .session-fold')?.textContent")
                if fold != "▸ 2":
                    return fail(f"a session with subagents shows no caret and count: {fold!r}")
                # The count is the list's length switch: 50, a click for 100, a click back.
                # A real press at its centre, so anything drawn over it fails here.
                del TRANSCRIPT_LIST_ASKS[:]
                count = cdp.evaluate(
                    "(() => { const b = document.getElementById('history-count');"
                    " b.scrollIntoView({block: 'center'}); const r = b.getBoundingClientRect();"
                    " const x = r.x + r.width / 2, y = r.y + r.height / 2;"
                    " const hit = document.elementFromPoint(x, y);"
                    " return {x, y, hit: hit === b, at: hit ? hit.tagName + '.' + hit.className"
                    " : null}; })()")
                if not count["hit"]:
                    return fail(f"the past sessions count is covered: {count}")
                cdp.click(count["x"], count["y"])
                cdp.click(count["x"], count["y"])
                limits = until(lambda: [a.get("limit") for a in TRANSCRIPT_LIST_ASKS],
                               lambda v: len(v) == 2, 5)
                if limits != [100, 50]:
                    return fail(f"clicking the count did not ask for 100 then 50: {limits}")
                # The button beside it cycles the order: by use, by start, saved, by use.
                del TRANSCRIPT_LIST_ASKS[:]
                order = cdp.evaluate(
                    "(() => { const b = document.getElementById('history-order');"
                    " const r = b.getBoundingClientRect();"
                    " const x = r.x + r.width / 2, y = r.y + r.height / 2;"
                    " return {x, y, hit: document.elementFromPoint(x, y) === b}; })()")
                if not order["hit"]:
                    return fail(f"the past sessions order button is covered: {order}")
                labels = []
                for _ in range(3):
                    cdp.click(order["x"], order["y"])
                    labels.append(cdp.evaluate(
                        "document.getElementById('history-order').textContent"))
                orders = until(lambda: [a.get("order") for a in TRANSCRIPT_LIST_ASKS],
                               lambda v: len(v) == 3, 5)
                if orders != ["started", "saved", "used"] \
                        or labels != ["by start", "saved", "by use"]:
                    return fail("clicking the order did not cycle started, saved, used: "
                                f"{orders} {labels}")
                del TRANSCRIPT_ASKS[:]
                cdp.evaluate("document.querySelector('#history .session').click()")
                until(lambda: list(TRANSCRIPT_ASKS), lambda v: len(v) == 1, 5)
                if cdp.evaluate(HISTORY_ROWS) != [[False, "Autostart configuration"]]:
                    return fail("clicking the session row folded out its subagents too")
                cdp.evaluate(CLOSE_READER)
                cdp.evaluate("document.querySelector('#history .session-fold').click()")
                want = [[False, "Autostart configuration"],
                        [True, "Analyze chat chunk 1"], [True, "agent-a2"]]
                rows = until(lambda: cdp.evaluate(HISTORY_ROWS), lambda v, w=want: v == w, 5)
                if rows != want:
                    return fail(f"the caret did not fold out the subagents: {rows}")
                if len(TRANSCRIPT_ASKS) != 1:
                    return fail(f"the caret opened a transcript: {TRANSCRIPT_ASKS}")
                cdp.evaluate("document.querySelectorAll('#history .session')[1].click()")
                asks = until(lambda: [(a.get("agent"), a.get("id")) for a in TRANSCRIPT_ASKS],
                             lambda v: len(v) == 2, 5)
                if asks != [("claude-code", "f8503e97"), ("claude-code", "agent-a1")]:
                    return fail("session and subagent clicks did not ask for "
                                f"their transcripts: {asks}")
                cdp.evaluate(CLOSE_READER)
                # Whether a subagent reads as under its session is an image question.
                time.sleep(0.3)  # the reader's fade, settled before the shot
                history_shot = shot.with_name("cockpit-history.png")
                history_shot.write_bytes(base64.b64decode(
                    cdp.call("Page.captureScreenshot", format="png")["data"]))
                # The ▶ resumes in a terminal: one real press at its centre.
                play = cdp.evaluate(
                    "(() => { const b = document.querySelector('#history .session-play');"
                    " if (!b) return null; const r = b.getBoundingClientRect();"
                    " const x = r.x + r.width / 2, y = r.y + r.height / 2;"
                    " return {x, y, hit: document.elementFromPoint(x, y) === b}; })()")
                if not play or not play["hit"]:
                    return fail(f"the past session's resume button is missing or covered: {play}")
                del TERMINAL_LAUNCH_MSGS[:], TRANSCRIPT_LIST_ASKS[:]
                # Sockets are not ordered against each other: the new tab's socket can hear its
                # connect-time list (taken before the launch) after the control socket's push that
                # shows the launch. Hold that list back on every socket opened from here and
                # note what the first row's button reads after each change to the list.
                cdp.evaluate(HOLD_FIRST_LIST)
                cdp.click(play["x"], play["y"])
                until(lambda: [m for m in TERMINAL_LAUNCH_MSGS if "launch" in m],
                      lambda v: len(v) == 1, 5)
                launch = next(m for m in TERMINAL_LAUNCH_MSGS if "launch" in m)
                cd = next((m["cd"] for m in TERMINAL_LAUNCH_MSGS if "cd" in m), None)
                if launch.get("launch") != "claude" or launch.get("resume") != "f8503e97" \
                        or cd != "/home/someone/code":
                    return fail(f"the ▶ did not launch a resume: {TERMINAL_LAUNCH_MSGS}")
                # Now open in a tab: the ▶ turns into a jump there and the bin is off.
                open_row = until(lambda: cdp.evaluate(
                    "(() => { const p = document.querySelector('#history .session-play');"
                    " const d = document.querySelector('#history .session-del');"
                    " return [p?.textContent, d?.disabled]; })()"),
                    lambda v: v == ["↗", True], 5)
                if open_row != ["↗", True]:
                    return fail(f"an open session still offers resume and delete: {open_row}")
                # The list is a scan of the logs: a session opened in a tab asks for it again.
                if not until(lambda: len(TRANSCRIPT_LIST_ASKS), bool, 5):
                    return fail("opening a session in a tab did not ask for the session list again")
                # Now let the held lists through, in the order each socket got them.
                lists_held = cdp.evaluate("window.__playReads = []; window.__releaseLists()")
                time.sleep(0.3)
                reads = cdp.evaluate("window.__playReads")
                if not lists_held or "\u25b6" in reads:
                    return fail(f"an older list from the new tab's socket put the row back to ▶: {reads} (held {lists_held})")
                with TERMINAL_LOCK:
                    resumed = next(s["name"] for s in TERMINAL_STATE
                                   if s.get("session_id") == "f8503e97")
                del TERMINAL_LAUNCH_MSGS[:]
                cdp.evaluate("document.querySelector('#history .session-play').click()")
                jumped = until(lambda: cdp.evaluate(
                    "[...document.querySelectorAll('#terminal-tabs .active')].length"),
                    lambda v: v == 1, 5)
                if jumped != 1 or any("launch" in m for m in TERMINAL_LAUNCH_MSGS):
                    return fail(f"the ↗ launched again or selected no tab: "
                                f"{TERMINAL_LAUNCH_MSGS}, active {jumped}")
                # A box without omp: its launcher's tab offers the companion install,
                # one real press on the offer ticks omp without unticking the rest.
                OMP_MISSING["on"] = True
                del APP_INSTALLS[:]
                cdp.evaluate("window.__tabBeforeOmp = document.querySelector('#terminal-tabs .active')")
                cdp.evaluate("[...document.querySelectorAll('#terminal-launchers button')]"
                             ".find(b => b.textContent.trim() === 'omp')?.click()")
                offer = until(lambda: cdp.evaluate(
                    "(() => { const b = [...document.querySelectorAll('.term-tab:not([hidden]) .term-install')][0];"
                    " if (!b) return null; const r = b.getBoundingClientRect();"
                    " const x = r.x + r.width / 2, y = r.y + r.height / 2;"
                    " return {x, y, text: b.textContent, hit: document.elementFromPoint(x, y) === b}; })()"),
                    lambda v: bool(v and v["hit"]), 5)
                OMP_MISSING["on"] = False
                if not offer or not offer["hit"] or offer["text"] != "Install omp":
                    return fail(f"a tab refused for a missing omp offered no install: {offer}")
                APP_FAILS["omp"] = "download failed"
                cdp.click(offer["x"], offer["y"])
                asked = until(lambda: list(APP_INSTALLS), lambda v: len(v) == 1, 5)
                if asked != [{"type": "companions.install", "id": "omp", "update": False}]:
                    return fail(f"the Install button did not ask the gateway to install omp: {asked}")
                progress = until(lambda: cdp.evaluate(
                    "document.querySelector('.term-tab:not([hidden]) .term-install')?.textContent"),
                    lambda v: v and "installing omp (download" in v, 6)
                failed = until(lambda: cdp.evaluate(
                    "(() => { const b = document.querySelector('.term-tab:not([hidden]) .term-install');"
                    " return b && {text: b.textContent, disabled: b.disabled}; })()"),
                    lambda v: v and "omp failed: download failed" in v["text"], 10)
                APP_RUN.update(queue=[], step=0, state="idle", error=None, failed={})
                APP_FAILS.clear()
                if not progress or not failed or failed["disabled"] or cdp.evaluate("window.__terminals?.length || 0") != 0:
                    return fail(f"the offer did not show the install's progress then its failure: {progress!r} {failed}")
                # The row starts with one button per agent: omp-cloud waits for omp's card,
                # claude, missing here, is greyed yet still a button, and the coding lane's
                # launcher (coder.js) sits last before "+".
                row_js = ("[...document.querySelectorAll('#terminal-launchers button')]"
                          ".map(b => [b.firstChild.textContent, b.classList.contains('missing')])")
                row = cdp.evaluate(row_js)
                if row != [["omp", False], ["cat", False], ["claude", True], ["coder", False],
                           ["+", False]]:
                    return fail(f"the launcher row is not one button per agent: {row}")
                launches = len(TERMINAL_LAUNCH_MSGS)
                del APP_INSTALLS[:]
                cdp.evaluate("[...document.querySelectorAll('#terminal-launchers button')]"
                             ".find(b => b.firstChild.textContent === 'claude').click()")
                claude_card = until(lambda: cdp.evaluate(
                    "(() => { const c = document.getElementById('terminal-runner-card');"
                    " const b = c.querySelector('.term-install'); if (c.hidden || !b) return null;"
                    " const r = b.getBoundingClientRect(); const x = r.x + r.width / 2, y = r.y + r.height / 2;"
                    " return {text: c.textContent, x, y, hit: document.elementFromPoint(x, y) === b}; })()"),
                    lambda v: bool(v and v["hit"]), 5)
                if not claude_card or "claude is not installed" not in claude_card["text"] \
                        or len(TERMINAL_LAUNCH_MSGS) != launches:
                    return fail(f"a missing claude's click did not offer the install alone: {claude_card}")
                cdp.click(claude_card["x"], claude_card["y"])
                asked = until(lambda: list(APP_INSTALLS), lambda v: len(v) == 1, 5)
                if asked != [{"type": "companions.install", "id": "claude", "update": False}]:
                    return fail(f"the card's Install did not ask the gateway to install claude: {asked}")
                cdp.evaluate("[...document.querySelectorAll('#terminal-launchers button')]"
                             ".find(b => b.firstChild.textContent === 'omp')"
                             ".dispatchEvent(new MouseEvent('click', {shiftKey: true, bubbles: true}))")
                omp_card = until(lambda: cdp.evaluate(
                    "document.getElementById('terminal-runner-card').textContent"),
                    lambda v: v and "omp-cloud" in v and "ChatGPT" in v, 5)
                if not omp_card:
                    return fail(f"a shift-click on omp did not explain omp-cloud: {omp_card}")
                cdp.evaluate("[...document.querySelectorAll('#terminal-runner-card button')]"
                             ".find(b => b.textContent === 'show omp-cloud').click()")
                row = until(lambda js=row_js: cdp.evaluate(js), lambda v: ["omp-cloud", False] in v, 5)
                if not row or ["omp-cloud", False] not in row:
                    return fail(f"turning omp-cloud on gave it no button: {row}")
                cdp.evaluate("document.querySelector('.runner-card-close').click()")
                # The "+" form switches the variants too, ahead of the custom command's fields,
                # and stays open across the row rebuild each switch causes.
                form_js = ("(() => { const f = document.querySelector('#terminal-launchers .term-add');"
                           " return f && {buttons: [...f.querySelectorAll('button')].map(b => b.textContent),"
                           " plusHidden: document.getElementById('terminal-add-custom').hidden}; })()")
                cdp.evaluate("document.getElementById('terminal-add-custom').click()")
                form = until(lambda js=form_js: cdp.evaluate(js), bool, 5)
                if form != {"buttons": ["hide omp-cloud", "show omp-hai", "add", "cancel"], "plusHidden": True}:
                    return fail(f"the + form does not list the variants after its fields: {form}")
                # The open form takes a second line of the row, flush left under the launchers.
                lines = cdp.evaluate(
                    "(() => { const bar = document.getElementById('terminal-launchers');"
                    " const f = bar.querySelector('.term-add').getBoundingClientRect();"
                    " const low = Math.max(...[...bar.querySelectorAll(':scope > button:not([hidden])')]"
                    ".map(b => b.getBoundingClientRect().bottom));"
                    " return {below: f.top >= low, left: Math.abs(f.left - bar.getBoundingClientRect().left) < 2,"
                    " inside: f.right <= bar.getBoundingClientRect().right + 1}; })()")
                if lines != {"below": True, "left": True, "inside": True}:
                    return fail(f"the + form does not sit on its own line under the launchers: {lines}")
                box = cdp.evaluate("(() => { const r = document.querySelector('.terminal-panel')"
                                   ".getBoundingClientRect(); return {x: r.x, y: r.y, width: r.width,"
                                   " height: Math.min(r.height, 160), scale: 1}; })()")
                (Path(tempfile.gettempdir()) / "cockpit-plus-form.png").write_bytes(base64.b64decode(
                    cdp.call("Page.captureScreenshot", format="png", clip=box)["data"]))
                cdp.evaluate("[...document.querySelectorAll('#terminal-launchers .term-add button')]"
                             ".find(b => b.textContent === 'show omp-hai').click()")
                row = until(lambda js=row_js: cdp.evaluate(js), lambda v: ["omp-hai", False] in v, 5)
                form = cdp.evaluate(form_js)
                if not row or ["omp-hai", False] not in row or not form \
                        or "hide omp-hai" not in form["buttons"] or not form["plusHidden"]:
                    return fail(f"the + form's show gave omp-hai no button or closed the form: {row} {form}")
                cdp.evaluate("[...document.querySelectorAll('#terminal-launchers .term-add button')]"
                             ".find(b => b.textContent === 'hide omp-hai').click()")
                row = until(lambda js=row_js: cdp.evaluate(js), lambda v: ["omp-hai", False] not in v, 5)
                if ["omp-hai", False] in row:
                    return fail(f"the + form's hide left omp-hai's button: {row}")
                cdp.evaluate("[...document.querySelectorAll('#terminal-launchers .term-add button')]"
                             ".find(b => b.textContent === 'cancel').click()")
                # Back to the resumed tab: the refused omp tab has no session to save.
                cdp.evaluate("window.__tabBeforeOmp.click()")
                # Save, left of stop, marks the conversation in the shown tab; the
                # past session's row gets its star, and the saved filter asks for it.
                saving_before = until(lambda: cdp.evaluate(SAVE_STATE),
                               lambda v: v["disabled"] is False, 5)
                if saving_before != {"text": "save", "disabled": False, "hidden": False,
                                     "left": True, "sameHeight": True, "hit": True,
                                     "star": False}:
                    return fail(f"the save button is not usable left of stop: {saving_before}")
                # Squeezed, the tabs stay one line that scrolls sideways (style.css
                # .terminal-panel .launchers) and save and stop keep their height.
                wrapped = cdp.evaluate(
                    "(() => { const t = document.getElementById('terminal-tabs');"
                    " t.style.maxWidth = '40px';"
                    " const h = (id) => document.getElementById(id).getBoundingClientRect().height;"
                    " const out = {row: t.getBoundingClientRect().height,"
                    "  tab: t.querySelector('button').getBoundingClientRect().height,"
                    "  save: h('terminal-save'), stop: h('terminal-stop')};"
                    " t.style.maxWidth = ''; return out; })()")
                if not (abs(wrapped["row"] - wrapped["tab"]) < 1
                        and abs(wrapped["save"] - wrapped["tab"]) < 1
                        and abs(wrapped["stop"] - wrapped["tab"]) < 1):
                    return fail(f"squeezed tabs wrapped or stretched save or stop: {wrapped}")
                # One click saves and leaves the tab running; a second unsaves.
                saving_tabs = cdp.evaluate(
                    "[...document.querySelectorAll('#terminal-tabs button')].length")
                cdp.evaluate("document.getElementById('terminal-save').click()")
                saving_on = until(lambda: cdp.evaluate(SAVE_STATE),
                                  lambda v: v["text"] == "saved" and v["star"], 5)
                tabs_after = cdp.evaluate(
                    "[...document.querySelectorAll('#terminal-tabs button')].length")
                if TRANSCRIPT_SAVED != ["f8503e97"] or saving_on["text"] != "saved" \
                        or not saving_on["star"] or tabs_after != saving_tabs:
                    return fail("one click on save did not save and keep the tab: "
                                f"{TRANSCRIPT_SAVED} {saving_on} tabs {saving_tabs}->{tabs_after}")
                cdp.evaluate("document.getElementById('terminal-save').click()")
                saving_off = until(lambda: cdp.evaluate(SAVE_STATE),
                                   lambda v: v["text"] == "save" and not v["star"], 5)
                if TRANSCRIPT_SAVED or saving_off["text"] != "save" or saving_off["star"]:
                    return fail(f"a second click on save did not unsave: "
                                f"{TRANSCRIPT_SAVED} {saving_off}")
                # The row's own star saves too, one real press at its centre. The floating
                # cards (a message approval's preview makes them taller) can reach this row,
                # so they are out of the way, as the Sources leg does; the page restores them.
                cdp.evaluate("document.getElementById('notify-stack').style.display = 'none'")
                star_at = cdp.evaluate(
                    "(() => { const b = document.querySelector('#history .session-star');"
                    " if (!b) return null; const r = b.getBoundingClientRect();"
                    " const x = r.x + r.width / 2, y = r.y + r.height / 2;"
                    " return {x, y, hit: document.elementFromPoint(x, y) === b}; })()")
                if not star_at or not star_at["hit"]:
                    return fail(f"the past session's save button is missing or covered: {star_at}")
                cdp.click(star_at["x"], star_at["y"])
                starred = until(lambda: cdp.evaluate(SAVE_STATE),
                                lambda v: v["text"] == "saved" and v["star"], 5)
                if TRANSCRIPT_SAVED != ["f8503e97"] or starred["text"] != "saved":
                    return fail(f"the row's star did not save the session: "
                                f"{TRANSCRIPT_SAVED} {starred}")
                del TRANSCRIPT_LIST_ASKS[:]
                with TERMINAL_LOCK:
                    TERMINAL_STATE[:] = [s for s in TERMINAL_STATE if s["name"] != resumed]
                _terminal_broadcast()
                closed = until(lambda: cdp.evaluate(
                    "document.querySelector('#history .session-del')?.disabled"),
                    lambda v: v is False, 5)
                if closed is not False:
                    # What the page held when it failed (CI only, 3 times by 2026-12-08, cause not found yet).
                    return fail("closing the tab left the session's bin greyed out: " + str(cdp.evaluate(
                        "({live: window.terminalSessions?.(), tabs: [...document.querySelectorAll('#terminal-tabs button')]"
                        ".map((b) => [b.textContent.trim(), b.title]), rows: document.querySelectorAll('#history .session-del').length})"))
                        + f" fake: {[(s['name'], s.get('session_id')) for s in TERMINAL_STATE]}, removed {resumed},"
                        + f" launches since the ↗: {[m for m in TERMINAL_LAUNCH_MSGS if 'launch' in m]},"
                        + f" {len(TERMINAL_CLIENTS)} /terminal sockets")
                if not until(lambda: len(TRANSCRIPT_LIST_ASKS), bool, 5):
                    return fail("closing a session's tab did not ask for the session list again")
                # A new session's log may appear only with its first turn: while an open session
                # is missing from the list, each turn a tab begins or ends asks for it again.
                with TERMINAL_LOCK:
                    TERMINAL_STATE.append({"name": "hai-claude-9", "key": "claude", "title": "claude",
                                           "state": "waiting", "cwd": TERMINAL_DIRS["cwd"],
                                           "session_id": "fresh-1"})
                _terminal_broadcast()
                until(lambda: cdp.evaluate("window.terminalSessions?.().includes('fresh-1')"), bool, 5)
                until(lambda: len(TRANSCRIPT_LIST_ASKS), lambda n: n >= 2, 5)
                del TRANSCRIPT_LIST_ASKS[:]
                with TERMINAL_LOCK:
                    next(s for s in TERMINAL_STATE if s["name"] == "hai-claude-9")["state"] = "working"
                _terminal_broadcast()
                turned = until(lambda: len(TRANSCRIPT_LIST_ASKS), bool, 5)
                with TERMINAL_LOCK:
                    TERMINAL_STATE[:] = [s for s in TERMINAL_STATE if s["name"] != "hai-claude-9"]
                _terminal_broadcast()
                until(lambda: cdp.evaluate("window.terminalSessions?.().includes('fresh-1')"), lambda v: v is False, 5)
                if not turned:
                    return fail("a turn in a session missing from the list did not ask for the list again")
                # The bin deletes in two real presses at its centre: the first only arms.
                at = cdp.evaluate(
                    "(() => { const b = document.querySelector('#history .session-del');"
                    " if (!b) return null; const r = b.getBoundingClientRect();"
                    " const x = r.x + r.width / 2, y = r.y + r.height / 2;"
                    " return {x, y, hit: document.elementFromPoint(x, y) === b}; })()")
                if not at or not at["hit"]:
                    return fail(f"the past session's delete button is missing or covered: {at}")
                cdp.click(at["x"], at["y"])
                armed = until(lambda: cdp.evaluate(
                    "document.querySelector('#history .session-del')"
                    ".classList.contains('armed')"), bool, 5)
                if not armed or TRANSCRIPT_DELETE_ASKS:
                    return fail(f"the first press did not only arm: armed={armed}, "
                                f"asks={TRANSCRIPT_DELETE_ASKS}")
                cdp.click(at["x"], at["y"])
                gone = until(lambda: cdp.evaluate(HISTORY_ROWS), lambda v: v == [], 5)
                deleted = [(a.get("agent"), a.get("id")) for a in TRANSCRIPT_DELETE_ASKS]
                if deleted != [("claude-code", "f8503e97")] or gone != []:
                    return fail(f"the second press did not delete the session: {deleted}, "
                                f"rows {gone}")
                print("ok history   subagents folded behind a caret, the row only reads, the "
                      f"caret folds out, each row asked for its own transcript ({history_shot}); "
                      "the ▶ launches a resume, then reads ↗ with the bin off while that tab "
                      "is open; the list is asked again on open, close and a missing session's turn; "
                      "the bin arms, then deletes", flush=True)
            elif b["mode"] == "morning":
                # The news drawer: a handle beside the clock opens it, the clock's own
                # click (the morning sequence) is untouched, the items are text.
                # The News and Events handles come from the prospecting addon, mounted after an
                # async fetch; core's own handle is the Calendar's.
                if HAVE_PROSPECTS:
                    until(lambda: cdp.evaluate(
                        "['news-open', 'events-open', 'drawer-news', 'drawer-events']"
                        ".every((id) => document.getElementById(id))"), bool, 10)
                else:
                    skip_prospects("News and Events drawer handles and tabs")
                first_handle = "news-open" if HAVE_PROSPECTS else "calendar-open"
                handle = cdp.evaluate(
                    "(() => { const b = document.getElementById(" + json.dumps(first_handle) + ");"
                    " const r = b.getBoundingClientRect();"
                    " return {x: r.x + r.width / 2, y: r.y + r.height / 2,"
                    "  hit: document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)"
                    "   === b}; })()")
                if not handle["hit"]:
                    return fail(f"the news handle is missing or covered: {handle}")
                apart = f"#{first_handle}, #dawn-clock, #phase-flip"
                covered = cdp.evaluate(COVERED % json.dumps(apart))
                overlapping = cdp.evaluate(OVERLAPPING % json.dumps(apart))
                if covered["seen"] != 3 or covered["out"] or overlapping["seen"] != 3 \
                        or overlapping["out"]:
                    return fail(f"the news handle, the clock and its moon are not apart: "
                                f"{covered} {overlapping}")
                # The moon on the clock turns the page to the evening review and the sun
                # back, and a pin the clock has caught up with is dropped, so an evening
                # opened early is not still there the next morning.
                moon_js = ("(() => { const f = document.getElementById('phase-flip');"
                           " const r = f.getBoundingClientRect();"
                           " return {phase: document.body.dataset.phase, title: f.title,"
                           "  x: r.x + r.width / 2, y: r.y + r.height / 2}; })()")
                moon_was = cdp.evaluate(moon_js)
                cdp.click(moon_was["x"], moon_was["y"])
                moon_on = until(lambda js=moon_js: cdp.evaluate(js), lambda v: v["phase"] == "dusk", 5)
                cdp.click(moon_on["x"], moon_on["y"])
                moon_off = until(lambda js=moon_js: cdp.evaluate(js), lambda v: v["phase"] == "dawn", 5)
                cdp.evaluate("(() => { const h = new Date().getHours();"
                             " localStorage.setItem('pronis.phase', h >= 17 || h < 4 ? 'dusk' : 'dawn'); })()")
                pin_left = until_none(lambda: cdp.evaluate("localStorage.getItem('pronis.phase')"), 5)
                cdp.evaluate("localStorage.setItem('pronis.phase', 'dawn')")
                phase_now = until(lambda: cdp.evaluate("document.body.dataset.phase"),
                                  lambda v: v == "dawn", 10)
                if ((moon_was["phase"], moon_was["title"], moon_on["phase"], moon_on["title"],
                     moon_off["phase"])
                        != ("dawn", "Turn to the evening review", "dusk", "Back to the morning", "dawn")
                        or pin_left is not None or phase_now != "dawn"):
                    return fail(f"the clock's moon did not turn the page and back, or a pin "
                                f"the clock reached was kept: {moon_was} {moon_on} {moon_off} "
                                f"{pin_left!r} {phase_now!r}")
                cdp.click(handle["x"], handle["y"])
                morning_drawer_shot = drawer_events_shot = None
                if HAVE_PROSPECTS:
                    drawer = until(lambda: cdp.evaluate(
                        "(() => { const d = document.getElementById('news-drawer');"
                        " const l = document.querySelectorAll('#news-list .news-title');"
                        " const c = document.getElementById('news-close').getBoundingClientRect();"
                        " return {open: !d.hidden && d.checkVisibility(),"
                        "  titles: [...l].map((a) => a.textContent),"
                        "  hrefs: [...l].map((a) => a.getAttribute('href')),"
                        "  injected: d.querySelectorAll('#news-list b, #news-list i').length,"
                        "  day: document.getElementById('news-day').textContent,"
                        "  scores: [...document.querySelectorAll('#news-list .news-score')]"
                        "   .map((s) => s.textContent),"
                        "  closeHit: document.elementFromPoint(c.x + c.width / 2, c.y + c.height / 2)"
                        "   === document.getElementById('news-close'),"
                        "  booting: document.body.classList.contains('dawn-boot')}; })()"),
                        lambda d: d["open"] and d["titles"], 5)
                    if (not drawer["open"] or drawer["titles"] != ["<b>Big</b> story", "Again"]
                            or drawer["hrefs"] != ["https://n.example/a", None]
                            or drawer["injected"] or drawer["day"] != "Graded today"
                            or drawer["scores"] != ["9", "6"] or not drawer["closeHit"]
                            or drawer["booting"]):
                        return fail(f"the news drawer did not open on today's items: {drawer}")
                    morning_drawer_shot = shot.with_name("cockpit-selftest-news-drawer.png")
                    morning_drawer_shot.write_bytes(base64.b64decode(
                        cdp.call("Page.captureScreenshot", format="png")["data"]))
                else:
                    cal_open = until(lambda: cdp.evaluate(
                        "[document.getElementById('news-drawer').hidden,"
                        " document.querySelector('#drawer-tabs .reader-tab.on')?.textContent]"),
                        lambda v: v[0] is False, 5)
                    if cal_open != [False, "Calendar"]:
                        return fail(f"the Calendar handle did not open the drawer on the Calendar "
                                    f"tab: {cal_open}")
                # Calendar tab: the fortnight, an accepted suggestion with its clash, the
                # calendars that are not on disk named with how to fix it; all text.
                cdp.evaluate("document.querySelector('#drawer-tabs [data-tab=\"calendar\"]')"
                             ".click()")
                cal = until(lambda: cdp.evaluate(
                    "(() => { const p = document.getElementById('drawer-calendar');"
                    " const n = document.getElementById('drawer-unreadable');"
                    " return {shown: !p.hidden && p.checkVisibility(),"
                    "  newsHidden: document.getElementById('drawer-news')?.hidden ?? true,"
                    "  titles: [...p.querySelectorAll('.news-title')].map((a) => a.textContent),"
                    "  hrefs: [...p.querySelectorAll('a.news-title')]"
                    "   .map((a) => a.getAttribute('href')),"
                    "  times: [...p.querySelectorAll('.drawer-time')].map((a) => a.textContent),"
                    "  facts: [...p.querySelectorAll('.news-feed')].map((a) => a.textContent),"
                    "  empty: [...p.querySelectorAll('.drawer-none')].length,"
                    "  injected: p.querySelectorAll('b, i').length,"
                    "  note: n.hidden ? null : n.textContent}; })()"),
                    lambda d: d["shown"] and d["titles"], 5)
                if (not cal["shown"] or not cal["newsHidden"]
                        or cal["titles"] != ["<b>Dinner</b>", "Royal Palace", "Holiday"]
                        or cal["hrefs"] != ["https://palace.example/"]
                        or cal["times"] != ["18:30", "19:00", "all day"]
                        or cal["facts"] != ["from Prospects · clashes with Dinner 18:30"]
                        or cal["empty"] != 1 or cal["injected"]
                        or cal["note"] != "These calendars are not on disk: Work <b>live</b>. In "
                        "Thunderbird, right-click the calendar → Properties → "
                        "tick Offline support."):
                    return fail(f"the Calendar tab did not render the fortnight as text: {cal}")
                drawer_calendar_shot = shot.with_name("cockpit-selftest-drawer-calendar.png")
                drawer_calendar_shot.write_bytes(base64.b64decode(
                    cdp.call("Page.captureScreenshot", format="png")["data"]))
                # A calendar event opens its details in the reader, as the Today panel's do:
                # pressed where it is drawn, so a row something covers fails too.
                row = cdp.evaluate(
                    "(() => { const r = [...document.querySelectorAll('#drawer-days .news-item')]"
                    "  .find((li) => li.querySelector('.news-title').textContent === '<b>Dinner</b>');"
                    " const b = r.getBoundingClientRect();"
                    " return {x: b.x + b.width / 2, y: b.y + b.height / 2,"
                    "  day: r.previousElementSibling.textContent}; })()")
                cdp.click(row["x"], row["y"])
                event = until(lambda: cdp.evaluate(
                    "(() => { const r = document.getElementById('reader'),"
                    " b = document.getElementById('reader-body'); return {open: r.open,"
                    " title: document.getElementById('reader-title').textContent,"
                    " sub: document.getElementById('reader-sub').textContent,"
                    " body: b.textContent, injected: b.querySelectorAll('i').length}; })()"),
                    lambda o: o["open"], 5)
                cdp.evaluate("document.getElementById('reader').close()")
                if (not event["open"] or event["title"] != "<b>Dinner</b>"
                        or event["sub"] != f"{row['day']} · 18:30–20:00 · Home"
                        or event["body"] != "Where: Rue <i>Haute</i> 1" or event["injected"]):
                    return fail(f"a Calendar tab event did not open its details in the reader: {event}")
                cdp.evaluate("document.getElementById('news-close').click()")
                if not until(lambda: cdp.evaluate("document.getElementById('news-drawer').hidden"),
                             bool, 5):
                    return fail("the news drawer's close button did not close it")
                if HAVE_PROSPECTS:
                    # The Prospects handle beside the clock opens the drawer on Events: the
                    # suggestion to answer, then the scored log; ✓ answers it and ↶ takes it back.
                    cdp.evaluate("document.getElementById('events-open').click()")
                    ev = until(lambda: cdp.evaluate(
                        "(() => { const p = document.getElementById('drawer-events');"
                        " const d = document.getElementById('news-drawer');"
                        " const c = document.getElementById('dawn-clock').getBoundingClientRect();"
                        " const r = d.getBoundingClientRect();"
                        " return {open: !d.hidden && p.checkVisibility(),"
                        "  on: document.querySelector('#drawer-tabs .reader-tab.on')?.textContent,"
                        "  sections: [...p.querySelectorAll('.mail-section')]"
                        "   .map((s) => s.textContent),"
                        "  todo: [...p.querySelectorAll('li.news-item')].filter((l) =>"
                        "   l.querySelector('.suggest-yes')).map((l) => l.dataset.id),"
                        "  titles: [...p.querySelectorAll('.news-title')].map((a) => a.textContent),"
                        "  injected: p.querySelectorAll('b, i').length,"
                        "  clock: c.right > r.left && c.left < r.right && c.bottom > r.top"
                        "   && c.top < r.bottom}; })()"),
                        # The ring moves off the drawer in the resize observer, a frame after
                        # the class flips: wait for the settle, not the click.
                        lambda d: d["open"] and d["titles"] and not d["clock"], 5)
                    if (not ev["open"] or ev["on"] != "Events" or ev["todo"] != ["e1"]
                            or ev["sections"] != ["To answer", "Scored by the job, best first"]
                            or ev["titles"] != ["<b>Jazz</b> night", "Hostile", "Low score"]
                            or ev["injected"]):
                        return fail(f"the Prospects handle did not open the drawer on Events: {ev}")
                    drawer_events_shot = shot.with_name("cockpit-selftest-drawer-events.png")
                    drawer_events_shot.write_bytes(base64.b64decode(
                        cdp.call("Page.captureScreenshot", format="png")["data"]))
                    if ev["clock"]:
                        return fail(f"the open drawer covers the clock: {ev}")
                    cdp.evaluate("document.querySelector('#drawer-events [data-id=\"e1\"] "
                                 ".suggest-yes').click()")
                    taken = until(lambda: cdp.evaluate(
                        "document.querySelector('#drawer-events [data-id=\"e1\"] .suggest-undo')"
                        " !== null"), bool, 5)
                    if not taken or ("e1", "accepted") not in PROSPECT_ANSWERS:
                        return fail(f"answering in the drawer did not reach the gateway: "
                                    f"{PROSPECT_ANSWERS}")
                    cdp.evaluate("document.querySelector('#drawer-events [data-id=\"e1\"] "
                                 ".suggest-undo').click()")
                    back = until(lambda: cdp.evaluate(
                        "document.querySelector('#drawer-events [data-id=\"e1\"] .suggest-yes')"
                        " !== null"), bool, 5)
                    if not back or PROSPECT_ANSWERS[-1] != ("e1", "pending"):
                        return fail(f"the drawer's undo did not take the answer back: "
                                    f"{PROSPECT_ANSWERS}")
                    # The Calendar and News handles switch the open drawer to their tabs; a
                    # second press on the tab showing closes it. With the drawer open the quote
                    # gives up its room.
                    state_js = ("[document.querySelector('#drawer-tabs .reader-tab.on')?.textContent,"
                                " document.getElementById('news-drawer').hidden,"
                                " document.getElementById('direction-quote').checkVisibility()]")
                    cdp.evaluate("document.getElementById('calendar-open').click()")
                    on_calendar = cdp.evaluate(state_js)
                    cdp.evaluate("document.getElementById('news-open').click()")
                    on_news = cdp.evaluate(state_js)
                    cdp.evaluate("document.getElementById('news-open').click()")
                    closed = cdp.evaluate(state_js)
                    if on_calendar != ["Calendar", False, False] or on_news != ["News", False, False] \
                            or closed[1:] != [True, True]:
                        return fail("the drawer handles did not switch and close the drawer:"
                                    f" {on_calendar} {on_news} {closed}")
                else:
                    skip_prospects("Events and News handles, tabs and the drawer's undo")
                    # Core's one handle: pressed once it opens the Calendar, again it closes.
                    state_js = ("[document.querySelector('#drawer-tabs .reader-tab.on')?.textContent,"
                                " document.getElementById('news-drawer').hidden,"
                                " document.getElementById('direction-quote').checkVisibility()]")
                    cdp.evaluate("document.getElementById('calendar-open').click()")
                    on_calendar = cdp.evaluate(state_js)
                    cdp.evaluate("document.getElementById('calendar-open').click()")
                    closed = cdp.evaluate(state_js)
                    if on_calendar != ["Calendar", False, False] or closed[1:] != [True, True]:
                        return fail("the Calendar handle did not open and close the drawer:"
                                    f" {on_calendar} {closed}")
                print("ok news      drawer opened beside the clock"
                      + (" on today's items by score, inert text, closed again, the clock "
                         "untouched; the Prospects handle opens it on Events (answered, taken "
                         "back)" if HAVE_PROSPECTS else " on the Calendar handle")
                      + ", the Calendar tab draws the "
                      "fortnight, names the calendars not on disk and opens an event's details "
                      "in the reader; a handle pressed twice "
                      "closes it and the quote returns "
                      f"({morning_drawer_shot}, {drawer_events_shot}, {drawer_calendar_shot})",
                      flush=True)
            elif b["mode"] == "prospects":
                P = '[data-surface="prospects"]'
                rows_js = ("[...document.querySelectorAll('#prospects-sources-list tbody tr')]"
                           ".map((r) => r.dataset.id)")
                first = until(lambda rows_js=rows_js, P=P: cdp.evaluate(
                    "(() => ({rows: " + rows_js + ","
                    " error: document.querySelector('#prospects-sources-list .prospects-error')"
                    "  ?.textContent,"
                    " injected: document.querySelector('" + P + "')"
                    "  .querySelectorAll('b, i').length,"
                    " cats: [...document.querySelectorAll('#prospects-categories tbody tr')]"
                    "  .map((r) => r.firstChild.textContent || 'new'),"
                    " report: document.querySelector('#prospects-report .prospects-sum')"
                    "  ?.textContent}))()"),
                    lambda d: len(d["rows"]) == 2 and d["report"], 5)
                if (first["rows"] != ["s1aaaa11", "s2bbbb22"] or first["error"] != "<b>boom</b>"
                        or first["injected"] or first["cats"] != ["music", "new"]
                        or "5 scored, 2 kept, 1 new suggestions" not in first["report"]):
                    return fail(f"the Sources tab did not render the fixture as text: {first}")
                # The login help: what needs no login, the `browser` kind, the exact command.
                help_ = cdp.evaluate(
                    "(() => { const d = document.getElementById('prospects-login');"
                    " return {shown: d.open && d.checkVisibility(),"
                    "  text: d.textContent,"
                    "  cmd: document.getElementById('prospects-login-cmd').textContent}; })()")
                if (not help_["shown"] or "iCal feed" not in help_["text"]
                        or "browser" not in help_["text"]
                        or not help_["cmd"].startswith(
                            "EvolveJarvis/.venv/bin/python hai-prospects/prospect_login.py ")):
                    return fail(f"the Sources tab does not explain logging in: {help_}")
                # The approvals float over any page's top-right corner (#notify-stack); the
                # controls under them are graded with the cards out of the way.
                cdp.evaluate("document.getElementById('notify-stack').style.display = 'none'")
                sel = f"{P} button, {P} select, {P} input"
                covered = cdp.evaluate(COVERED % json.dumps(sel))
                overlapping = cdp.evaluate(OVERLAPPING % json.dumps(sel))
                if covered["seen"] < 12 or covered["out"] or overlapping["out"]:
                    return fail(f"a Prospects control is covered or overlapped: "
                                f"{covered} {overlapping}")
                sources_shot = shot.with_name("cockpit-selftest-prospects.png")
                sources_shot.write_bytes(base64.b64decode(
                    cdp.call("Page.captureScreenshot", format="png")["data"]))
                # Add a source: typed into the field, sent by the real button.
                cdp.evaluate("document.getElementById('prospects-add-url').focus()")
                cdp.call("Input.insertText", text="https://new.example/agenda")
                add_at = cdp.evaluate(
                    "(() => { const r = document.getElementById('prospects-add-go')"
                    ".getBoundingClientRect();"
                    " return {x: r.x + r.width / 2, y: r.y + r.height / 2}; })()")
                cdp.click(add_at["x"], add_at["y"])
                added = until(lambda rows_js=rows_js: cdp.evaluate(rows_js),
                              lambda r: len(r) == 3, 5)
                if added != ["s1aaaa11", "s2bbbb22", "s3cccc33"] or PROSPECT_ASKS != [
                        {"type": "prospects.source.add", "url": "https://new.example/agenda",
                         "for": "events", "tag": "MEDIUM"}]:
                    return fail(f"adding a source did not reach the gateway: {added} "
                                f"{PROSPECT_ASKS}")
                if cdp.evaluate("document.getElementById('prospects-add-url').value") != "":
                    return fail("the add form kept the address after it was added")
                # Change its tag.
                cdp.evaluate("(() => { const s = document.querySelector("
                             "'#prospects-sources-list tr[data-id=\"s3cccc33\"] select');"
                             " s.value = 'LOW'; s.dispatchEvent(new Event('change')); })()")
                tagged = until(lambda: cdp.evaluate(
                    "document.querySelector('#prospects-sources-list "
                    "tr[data-id=\"s3cccc33\"] select').value"), lambda v: v == "LOW", 5)
                if tagged != "LOW" or PROSPECT_ASKS[-1] != {
                        "type": "prospects.source.update", "id": "s3cccc33", "tag": "LOW"}:
                    return fail(f"changing a tag did not reach the gateway: {tagged} "
                                f"{PROSPECT_ASKS}")
                # Remove it: the first press arms, the second removes.
                del_js = ("(() => { const b = document.querySelector("
                          "'#prospects-sources-list tr[data-id=\"s3cccc33\"] .prospects-del');"
                          " const r = b.getBoundingClientRect(); return {x: r.x + r.width / 2,"
                          " y: r.y + r.height / 2, armed: b.classList.contains('armed')}; })()")
                at = cdp.evaluate(del_js)
                cdp.click(at["x"], at["y"])
                armed = until(lambda del_js=del_js: cdp.evaluate(del_js), lambda v: v["armed"], 5)
                if (not armed or not armed["armed"]
                        or PROSPECT_ASKS[-1]["type"] != "prospects.source.update"):
                    return fail(f"the first press on remove did not only arm: {armed} "
                                f"{PROSPECT_ASKS}")
                cdp.click(armed["x"], armed["y"])
                gone = until(lambda rows_js=rows_js: cdp.evaluate(rows_js),
                             lambda r: len(r) == 2, 5)
                if gone != ["s1aaaa11", "s2bbbb22"] or PROSPECT_ASKS[-1] != {
                        "type": "prospects.source.remove", "id": "s3cccc33"}:
                    return fail(f"the second press did not remove the source: {gone} "
                                f"{PROSPECT_ASKS}")
                # A reserved category.
                cdp.evaluate("document.getElementById('prospects-category-name').focus()")
                cdp.call("Input.insertText", text="food")
                cdp.evaluate("document.getElementById('prospects-category-add').click()")
                cats = until(lambda: cdp.evaluate(
                    "[...document.querySelectorAll('#prospects-categories tbody tr')]"
                    ".map((r) => r.dataset.name)"), lambda c: "food" in c, 5)
                if "food" not in cats or PROSPECT_ASKS[-1] != {
                        "type": "prospects.categories.update", "name": "food", "reserved": 1,
                        "threshold": 6}:
                    return fail(f"adding a category did not reach the gateway: {cats} "
                                f"{PROSPECT_ASKS}")
                # Events: every event the job scored, best first, answered through the same kind.
                cdp.evaluate("document.querySelector('#prospects-tabs [data-tab=\"events\"]')"
                             ".click()")
                events = until(lambda: cdp.evaluate(
                    "(() => { const t = document.getElementById('prospects-events');"
                    " return {shown: !t.hidden && t.checkVisibility(),"
                    "  titles: [...t.querySelectorAll('.prospects-title')]"
                    "   .map((a) => a.textContent),"
                    "  hrefs: [...t.querySelectorAll('.prospects-title')]"
                    "   .map((a) => a.getAttribute('href')),"
                    "  flags: [...t.querySelectorAll('.prospects-flag')].map((f) => f.textContent),"
                    "  injected: t.querySelectorAll('b, i').length,"
                    "  hidden: document.getElementById('prospects-sources').hidden}; })()"),
                    lambda d: d["shown"] and d["titles"], 5)
                if (not events["shown"] or not events["hidden"]
                        or events["titles"] != ["<b>Jazz</b> night", "Hostile", "Low score"]
                        or events["hrefs"] != ["https://jazz.example/", None, "https://low.example/"]
                        or events["flags"] != ["clashes with Dinner 20:00"] or events["injected"]):
                    return fail(f"the Events tab did not render the log as text: {events}")
                cdp.evaluate("document.querySelector('#prospects-events "
                             "tr[data-id=\"e1\"] .suggest-yes').click()")
                taken = until(lambda: cdp.evaluate(
                    "document.querySelector('#prospects-events tr[data-id=\"e1\"] "
                    ".suggest-undo') !== null"), bool, 5)
                if not taken or ("e1", "accepted") not in PROSPECT_ANSWERS:
                    return fail(f"accepting an event did not answer it: {PROSPECT_ANSWERS}")
                covered = cdp.evaluate(COVERED % json.dumps(f"{P} #prospects-events button"))
                if covered["seen"] < 2 or covered["out"]:
                    return fail(f"an Events control is covered: {covered}")
                events_shot = shot.with_name("cockpit-selftest-prospects-events.png")
                events_shot.write_bytes(base64.b64decode(
                    cdp.call("Page.captureScreenshot", format="png")["data"]))
                # News: every graded item, a merged story named, then the feed record.
                cdp.evaluate("document.querySelector('#prospects-tabs [data-tab=\"news\"]')"
                             ".click()")
                news = until(lambda: cdp.evaluate(
                    "(() => { const t = document.getElementById('prospects-news');"
                    " return {shown: !t.hidden && t.checkVisibility(),"
                    "  titles: [...t.querySelectorAll('.prospects-title')]"
                    "   .map((a) => a.textContent),"
                    "  hrefs: [...t.querySelectorAll('.prospects-title')]"
                    "   .map((a) => a.getAttribute('href')),"
                    "  flags: [...t.querySelectorAll('.prospects-flag')].map((f) => f.textContent),"
                    "  feeds: [...t.querySelectorAll('table.feeds tbody tr')]"
                    "   .map((r) => r.textContent),"
                    "  injected: t.querySelectorAll('b, i').length}; })()"),
                    lambda d: d["shown"] and d["titles"], 5)
                if (not news["shown"] or news["titles"] != ["<b>Big</b> story", "Again", "Older"]
                        or news["hrefs"] != ["https://n.example/a", None, "https://n.example/old"]
                        or news["flags"] != ["same story as Big story"] or news["injected"]
                        or news["feeds"] != ["feed.example/rss125.52kept"]):
                    return fail(f"the News tab did not render the items as text: {news}")
                cdp.evaluate("document.getElementById('notify-stack').style.display = ''")
                print("ok prospects Sources add, tag change, two-press remove, category add; "
                      "Events and News as text with links only for http(s), an answer sent "
                      f"({sources_shot})", flush=True)
            elif b["mode"] == "research":
                # research.js asked for the list the moment the socket opened
                # (same page, same connection as everything graded above), so
                # the fake's canned RESEARCH_LIST should already be rendered —
                # this is not waiting on a request this click causes.
                rows = until(
                    lambda: cdp.evaluate(
                        "[...document.querySelectorAll('#research-list .session-title')]"
                        ".map(e => e.textContent)"
                    ), lambda v: v == [p["title"] for p in RESEARCH_LIST["pages"]], 5)
                if rows != [p["title"] for p in RESEARCH_LIST["pages"]]:
                    return fail(f"the research list did not render on socket open: {rows}")
                # The immediately-preceding "coding" leg reloads the page, and
                # the catalog every a2ui panel renders through is re-fetched
                # from scratch on every load (~1.5s, see the offline-fallback
                # comment below) — clicking once and reading the DOM straight
                # away can catch the panel rendered before its own catalog
                # arrived. Re-clicking inside the poll (research.read answers
                # freshly every time) rather than only re-reading is what
                # makes this deterministic instead of a race against that load.
                def click_and_read():
                    cdp.evaluate("document.querySelector('#research-list .session').click()")
                    return cdp.evaluate(
                        "[...document.querySelectorAll('#research-panel .a2ui-heading')]"
                        ".map(h => h.textContent)")
                headings = until(click_and_read, lambda v: v == ["local LLM eval frameworks"], 5)
                if headings != ["local LLM eval frameworks"]:
                    return fail(f"clicking a research row did not render its panel: {headings}")
                note = cdp.evaluate(
                    "document.querySelector('.research-detail .reader-note').textContent")
                if "review directory" not in note or "vault note" not in note:
                    return fail(f"no visible proposal-not-a-vault-note line: {note!r}")
                if cdp.evaluate("document.getElementById('research-read-full').hidden"):
                    return fail("Read in full stayed hidden for a page with markdown")
                print("ok research  list rendered on socket open, row click rendered "
                      "its a2ui panel, review-directory note shown, Read in full armed",
                      flush=True)
        # ⌘K/Ctrl-K opens the palette, typing filters it, Enter picks; key 6
        # is the strip's shortcut back to cockpit — morning took 1 when it was
        # added, so every mode's digit moved up one. Both go through real key
        # events.
        cdp.key("k", "KeyK", modifiers=2)
        if not cdp.evaluate("document.getElementById('palette').open"):
            return fail("Ctrl-K did not open the palette")
        cdp.call("Input.insertText", text="morn")
        cdp.key("Enter", "Enter", text="\r")
        picked = until(lambda: cdp.evaluate(MODE_STATE), lambda st: st["mode"] == "morning", 5)
        still_open = cdp.evaluate("document.getElementById('palette').open")
        if picked["mode"] != "morning" or still_open:
            return fail(f"palette Enter did not switch to morning: {picked}")
        cdp.key("6", "Digit6", text="6")
        keyed = until(lambda: cdp.evaluate(MODE_STATE), lambda st: st["mode"] == "cockpit", 5)
        # Derived from the layout document like every other expectation here:
        # cockpit is the widest page, not automatically every surface — the
        # terminal is coding's alone, because a PTY in a five-row grid is a
        # decoration.
        in_cockpit = sorted(i for i, m in modes["table"].items() if "cockpit" in m)
        if keyed["mode"] != "cockpit" or sorted(keyed["visible"]) != in_cockpit:
            return fail(f"key 6 did not return to cockpit: {keyed}")

        # ?mode=: a launcher outside the page opens a mode via the URL; it
        # wins for that load and is then remembered like a click, but an
        # unknown mode falls to what's stored, not to cockpit. Under the gate's
        # load a fresh document took over 5s to set its mode (2026-10-23).
        cdp.call("Page.navigate",
                 url=f"http://127.0.0.1:{PORT}/index.html?gw=ws://127.0.0.1:{PORT}/ws"
                     "&token=selftest&mode=research")
        queried = until(lambda: cdp.evaluate(MODE_STATE),
                        lambda st: st.get("mode") == "research"
                        and st.get("stored") == "research", 20)
        if not queried or queried.get("mode") != "research" or queried.get("stored") != "research":
            return fail(f"?mode=research did not switch and store: {queried}")
        cdp.call("Page.navigate",
                 url=f"http://127.0.0.1:{PORT}/index.html?gw=ws://127.0.0.1:{PORT}/ws"
                     "&token=selftest&mode=bogus")
        bogus = until(lambda: cdp.evaluate(MODE_STATE),
                      lambda st: st.get("mode") == "research"
                      and st.get("stored") == "research", 20)
        if not bogus or bogus.get("mode") != "research" or bogus.get("stored") != "research":
            return fail(f"?mode=bogus should fall back to stored research, not cockpit: {bogus}")

        # The green dot is not a link; the blue one opens a list of each other
        # person once, on hover, kept open by a click, and a person's row opens
        # Message.
        TAILNET["on"] = True
        cdp.call("Page.navigate",
                 url=f"http://127.0.0.1:{PORT}/index.html?gw=ws://127.0.0.1:{PORT}/ws"
                     "&token=selftest&mode=research")
        dots = until(lambda: cdp.evaluate(
            "(() => { const t = document.getElementById('tailnet');"
            " return t && !t.hidden ? [...t.querySelectorAll('a')].map((a) =>"
            " [a.id, a.getAttribute('href'), a.target]) : null; })()"), bool, 5)
        TAILNET["on"] = False
        if dots != [["tailnet-server", None, ""], ["tailnet-others", "#", ""]]:
            return fail(f"the green dot is a link, or the blue one is not: {dots!r}")
        tn_people = ("(() => { const p = document.getElementById('tailnet-people');"
                  " return {hidden: p.hidden, rows: [...p.querySelectorAll('.tailnet-row')]"
                  ".map((r) => r.textContent), menus: [...p.querySelectorAll('.tailnet-menu')]"
                  ".map((m) => m.hidden ? null : [...m.querySelectorAll('.tailnet-act')]"
                  ".map((a) => [a.textContent, a.getAttribute('href')])),"
                  " why: [...p.querySelectorAll('.tailnet-why')].map((w) => w.hidden ? '' : w.textContent)}; })()")
        tn_hover = ("(() => { const el = document.getElementById(%r);"
                 " el.dispatchEvent(new MouseEvent(%r)); })()")
        cdp.evaluate(tn_hover % ("tailnet-others", "mouseenter"))
        tn_listed = until(lambda: cdp.evaluate(tn_people), lambda v: not v["hidden"], 5)
        if not tn_listed or tn_listed["hidden"] or len(tn_listed["rows"]) != 2 \
                or tn_listed["rows"][0] != "herepc · online" \
                or not tn_listed["rows"][1].startswith("awaylap · last seen"):
            return fail(f"hovering the blue dot did not list each person once: {tn_listed!r}")
        cdp.evaluate(tn_hover % ("tailnet-others", "mouseleave"))
        tn_left = until(lambda: cdp.evaluate(tn_people), lambda v: v["hidden"], 5)
        if not tn_left or not tn_left["hidden"]:
            return fail(f"the list stayed after the pointer left an unpinned dot: {tn_left!r}")
        cdp.evaluate("document.getElementById('tailnet-others').click()")
        cdp.evaluate(tn_hover % ("tailnet-others", "mouseleave"))
        time.sleep(0.5)
        tn_kept = cdp.evaluate(tn_people)
        if tn_kept["hidden"]:
            return fail("a click on the blue dot did not keep its list open")
        cdp.evaluate("document.querySelectorAll('#tailnet-people .tailnet-row')[0].click()")
        tn_menu = until(lambda: cdp.evaluate(tn_people), lambda v: v["menus"][0], 5)
        if not tn_menu or tn_menu["menus"] != [[["Message", None]], None]:
            return fail(f"a person's row did not open their menu alone: {tn_menu!r}")
        if HAVE_MESSAGES:
            people_frames.clear()
            cdp.evaluate("document.querySelectorAll('#tailnet-people .tailnet-act')[0].click()")
            tn_asked = until(lambda: cdp.evaluate(tn_people), lambda v: v["why"][0], 10)
            if not tn_asked or tn_asked["why"][0] != PEOPLE_ERROR \
                    or [(f.get("servers"), f.get("matrix")) for f in people_frames] \
                    != [(["pc.tail.test", "phone.tail.test"], "@here:pc.tail.test")]:
                return fail(f"Message did not ask for that person's machines and address and show why: "
                            f"{tn_asked!r} {people_frames!r}")
        else:
            skip_messages("the tailnet Message action")
        tn_top = ("(() => { const p = document.getElementById('tailnet-people'), r = p.getBoundingClientRect();"
                  " return [[r.left + 8, r.top + 8], [r.right - 8, r.bottom - 8], [r.left + 8, r.bottom - 8]]"
                  ".every(([x, y]) => p.contains(document.elementFromPoint(x, y))); })()")
        if not (cdp.evaluate(tn_top) and (time.sleep(0.3) or cdp.evaluate(tn_top))):
            return fail("something covers the blue dot's list")
        tn_png = "/tmp/cockpit-tailnet.png"
        with open(tn_png, "wb") as f:
            f.write(base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
        cdp.evaluate("document.body.click()")
        tn_shut = until(lambda: cdp.evaluate(tn_people), lambda v: v["hidden"], 5)
        if not tn_shut or not tn_shut["hidden"]:
            return fail(f"a click elsewhere did not close the pinned list: {tn_shut!r}")

        # The second open of the cockpit paints the layout the gateway last
        # confirmed straight from the browser's copy, before the gateway has
        # answered at all; and when the answer differs (an edit made in another
        # window) the answer replaces it — through a reload, so the mode strip
        # is still built once and the window still told once.
        keep = (f"http://127.0.0.1:{PORT}/index.html?gw=ws://127.0.0.1:{PORT}/ws"
                "&token=selftest&mode=cockpit&keep-layout=")
        n_modes = len(TEST_LAYOUT["pages"])
        cdp.call("Page.navigate", url=keep + "1")
        first = until(lambda: cdp.evaluate(CACHE_STATE),
                      lambda v: v["search"].endswith("keep-layout=1") and v["talk"] == "3"
                      and v["cachedTalk"] == 3, 10)
        if not (first and first["search"].endswith("keep-layout=1") and first["talk"] == "3"
                and first["cachedTalk"] == 3):
            return fail(f"the stored layout was not rendered and kept for the next load: {first}")
        # A browser that saved the layout before the rename holds it under `hai.layout`: put
        # the copy back there, so the next load must carry it across to `pronis.layout`.
        cdp.evaluate("(() => { const v = localStorage.getItem('pronis.layout');"
                     " localStorage.setItem('hai.layout', v); localStorage.removeItem('pronis.layout'); })()")
        LAYOUT_GATE.clear()
        LAYOUT_ANSWER[0] = gate_layout()
        try:
            known = len(page_frames)
            cdp.call("Page.navigate", url=keep + "2")
            early = until(lambda: cdp.evaluate(CACHE_STATE),
                          lambda v: v["search"].endswith("keep-layout=2") and v["talk"] == "3", 5)
            # This document's own connection, not the last load's.
            held = until(lambda: [list(f) for f in page_frames[known:]],
                         lambda c: c == [["layout"]], 5)
            held = held[0] if held and len(held) == 1 else held
            if not (early and early["search"].endswith("keep-layout=2") and early["talk"] == "3"):
                return fail(f"with the gateway's answer held back the page did not paint "
                            f"its cached layout: {early}")
            if held != ["layout"]:
                return fail(f"the cached layout was graded with the answer not held: {held}")
            moved = cdp.evaluate("[localStorage.getItem('hai.layout'),"
                                 " localStorage.getItem('pronis.layout') !== null]")
            if moved != [None, True]:
                return fail(f"a saved hai.layout was not carried over to pronis.layout: {moved}")
            placed = [m for m in early["posted"] if m.get("placed")]
            if len(placed) != 1 or not placed[0]["grid"]:
                return fail(f"the page did not tell the window once, after placing the panels: "
                            f"{early['posted']}")
            if early["modes"] != n_modes:
                return fail(f"the cached render built {early['modes']} mode buttons, not {n_modes}")
        finally:
            LAYOUT_GATE.set()
        replaced = until(lambda: cdp.evaluate_across_reload(CACHE_STATE),
                         lambda v: v["talk"] == "0" and v["cachedTalk"] == 0, 10)
        # The reloaded document paints the stored layout before its own answer
        # arrives; switching the answer before it is sent hands that document a
        # differing layout, and its second reload lands in the next leg's evaluate.
        until(lambda: any(s is f for s in LAYOUT_SERVED for f in page_frames[known + 1:]),
              bool, 10)
        LAYOUT_ANSWER[0] = TEST_LAYOUT
        if not (replaced and replaced["talk"] == "0" and replaced["cachedTalk"] == 0):
            return fail(f"the gateway's differing layout did not replace the cached one: "
                        f"{replaced}")
        placed = [m for m in replaced["posted"] if m.get("placed")]
        if replaced["modes"] != n_modes or len(placed) != 1:
            return fail(f"the replacing render duplicated the mode strip or the placed message: "
                        f"{replaced}")

        # The window's header controls: the page is inside a window here (the stub above is
        # the window's message handler), so the small-orb and hide buttons show, sit clear of
        # their neighbours, and post what the window expects; hiding asks first. The two are
        # hidden on the plain-browser loads graded everywhere else; the shut-down button is not.
        # All three live in the window menu, opened by hand here as the hover would.
        cdp.evaluate("document.getElementById('head-win').click()")
        win_ui = cdp.evaluate("""(() => {
          const w = (id) => document.getElementById(id).getBoundingClientRect().width > 0;
          return {full: w('head-full'), mini: w('head-mini'), minimise: w('head-minimise'),
                  stop: w('head-stop'), faces: [...document.querySelectorAll('#head-faces button')]
                    .filter((b) => b.getBoundingClientRect().width > 0).length === FACES,
                  refresh: w('head-refresh')};
        })()""".replace("FACES", str(len(FACE_NAMES))))
        if not win_ui or not all(win_ui.values()):
            return fail(f"a header control for the window or the stack is not drawn: {win_ui}")
        overlapping = cdp.evaluate(OVERLAPPING % json.dumps(
            "#head-refresh, #head-edit, #head-market, #head-full, #head-mini, #head-minimise,"
            " #head-stop, #head-themes button, #head-win-menu .theme-mode button, #head-faces button"))
        if not overlapping or overlapping["seen"] < 7 + len(FACE_NAMES) + 2 + len(THEME_IDS) or overlapping["out"]:
            return fail(f"a control in the window menu overlaps another: {overlapping!r}")
        cdp.evaluate("document.getElementById('head-win').click()")
        overlapping = cdp.evaluate(OVERLAPPING % json.dumps(
            "#head-win, #head-dnd, #head-power, #head-music, #head-mic, "
            "#deck-genre"))
        if not overlapping or overlapping["seen"] < 5 or overlapping["out"]:
            return fail(f"a window control overlaps a header control: {overlapping!r}")
        DIALOG = """(() => { const d = document.getElementById('confirm');
          return {open: d.open, title: document.getElementById('confirm-title').textContent,
                  body: document.getElementById('confirm-body').textContent}; })()"""
        # Fullscreen posts the option F11 sets, and lights once the window says it is on.
        cdp.evaluate("""(() => { window.__posted.length = 0;
          window.haiWindowOptions({full: false, mini: false});
          document.getElementById('head-full').click(); })()""")
        sent = cdp.evaluate("window.__posted.filter((m) => m.window).map((m) => m.window)")
        cdp.evaluate("window.haiWindowOptions({full: true, mini: false})")
        lit = cdp.evaluate("document.getElementById('head-full').getAttribute('aria-pressed')")
        if sent != [{"options": {"full": True}}] or lit != "true":
            return fail(f"the fullscreen button sent {sent} and shows {lit!r}")
        # A face posts its name for the window to save and redraw (window/pages.py set_face),
        # and is pressed only once the window answers with it: what is lit is what it holds.
        FACES_ON = ("[...document.querySelectorAll('#head-faces button[aria-pressed=\"true\"]')]"
                    ".map((b) => b.dataset.face)")
        cdp.evaluate("""(() => { window.__posted.length = 0;
          window.haiWindowOptions({face: 'classic'});
          document.querySelector('#head-faces [data-face="lantern"]').click(); })()""")
        sent, face_was = cdp.evaluate("window.__posted.filter((m) => m.window).map((m) => m.window)"), cdp.evaluate(FACES_ON)
        cdp.evaluate("window.haiWindowOptions({face: 'lantern'})")
        face_now = cdp.evaluate(FACES_ON)
        if sent != [{"face": "lantern"}] or face_was != ["classic"] or face_now != ["lantern"]:
            return fail(f"the lantern face sent {sent} and showed {face_was} then {face_now}")
        cdp.evaluate("""(() => { window.__posted.length = 0;
          window.haiWindowOptions({mini: false, summon: 'SUPER + F10', minutes: 30});
          document.getElementById('head-mini').click(); })()""")
        pressed = cdp.evaluate("document.getElementById('head-mini').getAttribute('aria-pressed')")
        RING = "getComputedStyle(document.querySelector('#head-mini .orb-ring')).display"
        ringed = cdp.evaluate(RING)
        cdp.evaluate("window.haiWindowOptions({mini: true, summon: 'SUPER + F10', minutes: 30})")
        lit = cdp.evaluate(
            "document.getElementById('head-mini').getAttribute('aria-pressed')")
        if pressed != "false" or lit != "true":
            return fail(f"the small-orb button shows {pressed!r} then {lit!r}, not false then true")
        # On, the icon is the small orb itself: the dot without its ring, not a lit border.
        bare = cdp.evaluate(RING)
        if ringed == "none" or bare != "none":
            return fail(f"the small-orb icon's ring shows {ringed!r} off and {bare!r} on")
        cdp.evaluate("document.getElementById('head-minimise').click()")
        asked = cdp.evaluate(DIALOG)
        # The header with the window menu pinned open, graded by eye.
        cdp.evaluate("document.getElementById('confirm').close();"
                     " document.getElementById('head-win').click()")
        head = cdp.evaluate("(() => { const r = document.querySelector('header')"
                            ".getBoundingClientRect(), m = document.getElementById('head-win-menu')"
                            ".getBoundingClientRect(); return {x: r.x, y: r.y, width: r.width,"
                            " height: Math.max(r.bottom, m.bottom) + 8 - r.y, scale: 1}; })()")
        tmp = Path(tempfile.gettempdir())
        (tmp / "cockpit-header-window.png").write_bytes(base64.b64decode(
            cdp.call("Page.captureScreenshot", format="png", clip=head)["data"]))
        cdp.evaluate("document.getElementById('head-win').click();"
                     " document.getElementById('head-minimise').click()")
        (tmp / "cockpit-confirm-minimise.png").write_bytes(base64.b64decode(
            cdp.call("Page.captureScreenshot", format="png")["data"]))
        sent = cdp.evaluate("window.__posted.filter((m) => m.window).map((m) => m.window)")
        if (not asked["open"] or "SUPER + F10" not in asked["body"] or "tray" not in asked["body"]
                or "30 minutes" not in asked["body"] or sent != [{"options": {"mini": True}}]):
            return fail(f"hiding did not ask first with the ways back: {asked} sent {sent}")
        cdp.evaluate("document.getElementById('confirm-cancel').click()")
        sent = cdp.evaluate("window.__posted.filter((m) => m.window).map((m) => m.window)")
        if cdp.evaluate(DIALOG)["open"] or sent != [{"options": {"mini": True}}]:
            return fail(f"Cancel closed the dialog without leaving it alone: {sent}")
        cdp.evaluate("document.getElementById('head-minimise').click();"
                     "document.getElementById('confirm-ok').click()")
        sent = cdp.evaluate("window.__posted.filter((m) => m.window).map((m) => m.window)")
        if cdp.evaluate(DIALOG)["open"] or sent[-1:] != [{"minimise": True}]:
            return fail(f"confirming did not hide the window: {sent}")
        cdp.evaluate("document.getElementById('head-stop').click()")
        asked = cdp.evaluate(DIALOG)
        (tmp / "cockpit-confirm-shutdown.png").write_bytes(base64.b64decode(
            cdp.call("Page.captureScreenshot", format="png")["data"]))
        if (not asked["open"] or "pronis up" not in asked["body"] or stack_frames
                or "Shut down" not in asked["title"]):
            return fail(f"shut down did not ask first, or sent early: {asked} {stack_frames}")
        cdp.evaluate("document.getElementById('confirm-cancel').click()")
        time.sleep(0.3)
        if stack_frames or cdp.evaluate(DIALOG)["open"]:
            return fail(f"Cancel on the shut-down dialog sent {stack_frames} or left it open")
        cdp.evaluate("document.getElementById('head-stop').click();"
                     "document.getElementById('confirm-ok').click()")
        if until(lambda: stack_frames, lambda v: v, 5) != [{"type": "stack.down"}]:
            return fail(f"confirming shut down sent {stack_frames}")
        # The restart button forces past work in flight, so it turns amber and names that work
        # while the gateway's check says a press would cut some, and goes back once it would not.
        refresh_look = ("(() => { const b = document.getElementById('head-refresh');"
                        " return {cuts: b.classList.contains('cuts'),"
                        " title: b.title || b.dataset.tip || ''}; })()")
        STACK_CUTS[:] = ["hai-surface: a research run is live"]
        cdp.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        look = until(lambda: cdp.evaluate(refresh_look), lambda v: v["cuts"], 5)
        if not look["cuts"] or "cuts off: hai-surface: a research run is live" not in look["title"]:
            return fail(f"restart button did not warn what it would cut: {look}")
        STACK_CUTS.clear()
        cdp.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        look = until(lambda: cdp.evaluate(refresh_look), lambda v: not v["cuts"], 5)
        if look["cuts"] or "cuts off" in look["title"]:
            return fail(f"restart button kept its warning with nothing to cut: {look}")
        # git_sync would restart a unit (new code, or surface.env edited after it started): the button
        # wears the stale look even where no window says the checkout moved, and drops it once nothing would.
        stale_look = ("(() => { const b = document.getElementById('head-refresh');"
                      " return {stale: b.classList.contains('stale'), title: b.title}; })()")
        STACK_RESTARTING[:] = ["hai-surface"]
        cdp.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        look = until(lambda: cdp.evaluate(stale_look), lambda v: v["stale"], 5)
        if not look["stale"] or "settings not loaded yet" not in look["title"]:
            return fail(f"restart button did not light for a unit git_sync would restart: {look}")
        STACK_RESTARTING.clear()
        cdp.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        look = until(lambda: cdp.evaluate(stale_look), lambda v: not v["stale"], 5)
        STACK_RESTARTING[:] = ["hai-surface"]
        if look["stale"]:
            return fail(f"restart button stayed lit with nothing to restart: {look}")
        # Restart what changed sends at once, with no dialog: nothing is lost by it.
        # The fake gateway never answers, so the page is not reloaded under the legs after.
        stack_frames.clear()
        cdp.evaluate("document.getElementById('head-refresh').click()")
        if until(lambda: stack_frames, lambda v: v, 5) != [{"type": "stack.refresh"}]:
            return fail(f"restart what changed sent {stack_frames}")

        # With no gateway at all the page still has to paint: the layout now
        # comes from the socket, and waiting on an answer that will never
        # arrive would hold the whole dashboard blank for the ceiling. A dead
        # port is the honest version of a box whose gateway is down — the
        # shipped default must be on screen well inside that ceiling, and
        # talk back at x:0 is the proof it is the default and not the stored
        # document, which cannot have arrived.
        cdp.call("Page.navigate",
                 url=f"http://127.0.0.1:{PORT}/index.html?gw=ws://127.0.0.1:{DEAD_PORT}/ws"
                     "&token=selftest&mode=cockpit")
        # Two waits, not one: this box sometimes takes seconds just to serve
        # and run the page's scripts, and folding that into the measurement
        # below would time the static server rather than the fallback. The
        # first wait is for the new document to be running at all; only then
        # does the second one hold layout.js to its ceiling.
        booted = until(
            lambda: cdp.evaluate(
                f"(() => ({{dead: location.search.includes('{DEAD_PORT}'),"
                " up: typeof window.HaiLayout !== 'undefined'}))()"),
            lambda r: r and r["dead"] and r["up"], 20)
        if not booted or not booted.get("up"):
            return fail(f"the offline page never ran its scripts: {booted}")
        # The panel is in the page before layout.js places it: wait for its cell.
        offline = until(lambda: cdp.evaluate(LAYOUT_RECTS),
                        lambda r: bool(r["talk"] and r["talk"]["x"] is not None), 4)
        if not offline or offline["talk"] != {"x": "0", "y": "0"}:
            return fail(f"with no gateway the page did not fall back to the shipped "
                        f"default: {offline} link="
                        + str(cdp.evaluate("document.getElementById('link').dataset.link")))

        # ?terminal=: a notification sent from inside a terminal, clicked beside
        # the orb, opens the cockpit on that terminal (window.open_terminal).
        # From research, which carries no terminal, the page has to bring coding
        # forward and select that tab. The remembered tab is pointed at a
        # session that does not exist, so a restore alone would select nothing.
        with TERMINAL_LOCK:
            live = [s["name"] for s in TERMINAL_STATE]
        if not live:
            return fail("the coding leg left no fake terminal to open")
        cdp.evaluate("localStorage.setItem('pronis.terminal.tab', 'hai-gone-1')")
        tab_state = (
            "(() => { const on = document.querySelector('#terminal-tabs button.active');"
            " return {url: location.search, mode: document.body.dataset.mode,"
            "  active: on ? on.title : null}; })()"
        )

        def opened(name):
            return lambda st: bool(st) and "terminal=" in st.get("url", "") \
                and st.get("mode") == "coding" and name in (st.get("active") or "")

        cdp.call("Page.navigate",
                 url=f"http://127.0.0.1:{PORT}/index.html?gw=ws://127.0.0.1:{PORT}/ws"
                     f"&token=selftest&mode=research&terminal={live[0]}")
        followed = until(lambda: cdp.evaluate(tab_state), opened(live[0]), 10)
        if not opened(live[0])(followed):
            return fail(f"?terminal={live[0]} did not open coding on that tab: {followed}")
        # The activity stream's notice row takes the same way in, with the page
        # already loaded and showing a mode without the terminal.
        cdp.evaluate("document.querySelector('#modes button[data-mode=\"research\"]').click()")
        until(lambda: cdp.evaluate(tab_state), lambda st: st and st.get("mode") == "research", 5)
        # A notice sent from that terminal is not seen while research shows,
        # and is once the terminal is on screen.
        notice = json.dumps(
            {"type": "CUSTOM", "name": "notification", "timestamp": time.time(),
             "value": {"app": "Claude Code", "summary": "Claude Code", "body": "waiting on you",
                       "importance": 1, "terminal": live[-1]}}).encode()
        send_frame(PAGE_SOCKET[0], notice, mask=False)
        unseen = until(lambda: cdp.evaluate(TERMINAL_NOTICE), lambda n: n is not None, 5)
        if unseen is not False:
            return fail(f"a terminal's notice dimmed before that terminal was shown: {unseen}")
        # So is an approval its agent asked from there (the hook names the tab);
        # its answer lands on that same row, which turns green.
        for name, value in (("approval.requested", {"id": "t-1", "terminal": live[-1],
                                                    "description": "claude-code asks to run Bash"}),
                            ("approval.resolved", {"id": "t-1", "decision": "approved"})):
            frame = {"type": "CUSTOM", "name": name, "timestamp": time.time(), "value": value}
            send_frame(PAGE_SOCKET[0], json.dumps(frame).encode(), mask=False)
        rows_now = until(lambda: cdp.evaluate(APPROVAL_ROWS),
                         lambda a: len(a) == 1 and a[0]["resolved"], 10)
        if len(rows_now) != 1 or not rows_now[0]["resolved"] \
                or not rows_now[0]["text"].startswith("approved"):
            return fail(f"a request and its answer were not one resolved row: {rows_now}")
        green = cdp.evaluate(OK_COLOR)
        if rows_now[0]["color"] != green:
            return fail(f"a resolved approval's mark kept the request's colour: {rows_now}")
        asked = until(lambda: cdp.evaluate(TERMINAL_APPROVALS), lambda a: len(a) == 1, 10)
        if asked != [False]:
            return fail(f"a terminal's approval row was not unread before it was shown: {asked}")
        cdp.evaluate(f"window.openTerminal({json.dumps(live[-1])})")
        followed = until(lambda: cdp.evaluate(tab_state), opened(live[-1]), 5)
        if not opened(live[-1])(followed):
            return fail(f"openTerminal({live[-1]!r}) did not bring that tab forward: {followed}")
        if until(lambda: cdp.evaluate(TERMINAL_NOTICE), bool, 5) is not True:
            return fail("a terminal's notice did not dim once that terminal was shown")
        asked = until(lambda: cdp.evaluate(TERMINAL_APPROVALS), lambda a: a == [True], 10)
        if asked != [True]:
            return fail(f"a terminal's approval rows did not dim once it was shown: {asked}")
        # The window reloads the page on every close: the same notice replayed
        # onto a page showing research comes back dim, its terminal not shown.
        old_socket = PAGE_SOCKET[0]
        cdp.call("Page.navigate",
                 url=f"http://127.0.0.1:{PORT}/index.html?gw=ws://127.0.0.1:{PORT}/ws"
                     f"&token=selftest&mode=research")
        until(lambda: PAGE_SOCKET[0] is not old_socket, bool, 10)
        send_frame(PAGE_SOCKET[0], notice, mask=False)
        replayed = until(lambda: cdp.evaluate(TERMINAL_NOTICE), lambda n: n is not None, 5)
        if replayed is not True:
            return fail(f"a terminal's notice seen before a reload came back lit: {replayed}")
        # A double-click on a row leads to the page that holds what it is about:
        # a finished research run to that page in the research panel, an answer's
        # notice to the chat (gateway `_announce_reply`). Each starts from a page
        # that does not carry its panel.
        for surface, frames in (
            ("research", [{"type": "CUSTOM", "name": "notification", "timestamp": time.time(),
                           "value": {"app": "HAI OS", "summary": "Research finished",
                                     "body": "Why the sky is blue (2 sources).", "importance": 1,
                                     "open": {"surface": "research", "slug": "sky"}}}]),
            # The turn itself draws nothing (2026-11-19, the owner: "I sent it, I know"):
            # neither side's message nor its run, only the answer's notice after it.
            ("talk", [{"type": "TEXT_MESSAGE_START", "messageId": "m-you", "role": "user",
                       "timestamp": time.time()},
                      {"type": "TEXT_MESSAGE_CONTENT", "messageId": "m-you", "delta": "any mail?"},
                      {"type": "RUN_STARTED", "threadId": "t-dbl", "runId": "chatcmpl-dbl",
                       "timestamp": time.time()},
                      {"type": "TEXT_MESSAGE_START", "messageId": "m-dbl", "role": "assistant",
                       "timestamp": time.time()},
                      {"type": "TEXT_MESSAGE_CONTENT", "messageId": "m-dbl", "delta": "hello"},
                      {"type": "RUN_FINISHED", "threadId": "t-dbl", "runId": "chatcmpl-dbl",
                       "result": {"status": "done", "text": "hello"}, "talk": "any mail?",
                       "timestamp": time.time()},
                      {"type": "CUSTOM", "name": "notification", "timestamp": time.time(),
                       "value": {"app": "HAI OS", "summary": "any mail?", "body": "hello",
                                 "importance": 1, "open": {"surface": "talk", "talk": "t-dbl"}}}]),
        ):
            away = cdp.evaluate(f"""(() => {{
              const p = window.HaiLayout.pages.find(
                p => !p.items.some(it => it.surface === {json.dumps(surface)}));
              document.querySelector(`#modes button[data-mode="${{p.id}}"]`).click();
              return p.id; }})()""")
            for frame in frames:
                send_frame(PAGE_SOCKET[0], json.dumps(frame).encode(), mask=False)
            row = ('#stream .kind-notice[title="Double-click to open it"]' if surface == "research"
                   else '#stream .kind-notice[data-notice="talk"]')
            until(lambda row=row: cdp.evaluate(f"!!document.querySelector({json.dumps(row)})"),
                  bool, 5)
            if surface == "talk":
                drawn = cdp.evaluate(f"""({{turn: [...document.querySelectorAll('#stream .row')]
                  .filter(r => r.dataset.kind === 'say' || [...r.querySelectorAll('.label')]
                    .some(l => l.textContent === 'chatcmpl-dbl')).length,
                  said: document.querySelector({json.dumps(row)}).textContent,
                  mark: document.querySelector({json.dumps(row)} + ' .tag').textContent}})""")
                if drawn["turn"] or "any mail? — hello" not in drawn["said"] or drawn["mark"] != "\u275d":
                    return fail(f"a chat turn's rows were not its answer's notice alone: {drawn}")
            landed = cdp.evaluate(dblclick_row(row))
            holds = cdp.evaluate(f"""window.HaiLayout.pages.filter(p => p.items.some(
              it => it.surface === {json.dumps(surface)})).map(p => p.id)""")
            if not landed or landed["mode"] == away or landed["mode"] not in holds \
                    or landed["jumped"] != surface:
                return fail(f"a double-clicked {surface} row did not open {surface}: {landed}")
        if not until(lambda: research_reads, bool, 5) or research_reads[-1].get("slug") != "sky":
            return fail(f"a research notice's double-click did not read its page: {research_reads}")
        # An @jarvis answer's notice leads to the talk it was written into, not only to Talk.
        del TALK_ASKS[:]
        away = cdp.evaluate("""(() => {
          const p = window.HaiLayout.pages.find(p => !p.items.some(it => it.surface === 'talk'));
          document.querySelector(`#modes button[data-mode="${p.id}"]`).click();
          return p.id; })()""")
        send_frame(PAGE_SOCKET[0], json.dumps(
            {"type": "CUSTOM", "name": "notification", "timestamp": time.time(),
             "value": {"app": "HAI OS", "summary": "@jarvis", "body": "Answered in Talk",
                       "importance": 1, "open": {"surface": "talk", "talk": "jjjjjjjjjjjj"}}}
        ).encode(), mask=False)
        jarvis_row = """(() => {
          const li = [...document.querySelectorAll('#stream .kind-notice')]
            .find(r => r._open?.talk === 'jjjjjjjjjjjj');
          if (!li) return null;
          for (const j of document.querySelectorAll('.jump')) j.classList.remove('jump');
          li.dispatchEvent(new MouseEvent('dblclick', { bubbles: true }));
          return { mode: document.body.dataset.mode,
                   jumped: document.querySelector('.jump')?.dataset.surface || null }; })()"""
        landed = until(lambda: cdp.evaluate(jarvis_row), bool, 5)
        asked = until(lambda: [(m["type"], m.get("id")) for m in TALK_ASKS], bool, 5)
        if not landed or landed["mode"] == away or landed["jumped"] != "talk" \
                or asked != [("talk.open", "jjjjjjjjjjjj")]:
            return fail(f"an @jarvis notice's double-click did not open its talk: {landed} {asked}")
        # Its card beside the orb, clicked: the window calls this (window.open_talk).
        del TALK_ASKS[:]
        cdp.evaluate("""(() => {
          const p = window.HaiLayout.pages.find(p => !p.items.some(it => it.surface === 'talk'));
          document.querySelector(`#modes button[data-mode="${p.id}"]`).click();
          for (const j of document.querySelectorAll('.jump')) j.classList.remove('jump');
          window.openTalk('kkkkkkkkkkkk'); })()""")
        asked = until(lambda: [(m["type"], m.get("id")) for m in TALK_ASKS], bool, 5)
        jumped = cdp.evaluate("document.querySelector('.jump')?.dataset.surface || null")
        if asked != [("talk.open", "kkkkkkkkkkkk")] or jumped != "talk":
            return fail(f"window.openTalk did not open its talk: {asked} {jumped}")
        # An app that takes the click (Thunderbird, 2026-10-28) cannot raise its own
        # window without an activation token: the window is asked to (kwin.py).
        cdp.evaluate("window.__focus = []; window.webkit = {messageHandlers: {hai: {"
                     "postMessage: (m) => window.__focus.push(m)}}}")
        # Stands in for the terminal panel's launcher: a row with a target must not
        # start a Claude, and only an HAI OS notice with none may.
        cdp.evaluate("window.__asked = []; window.__realStart = window.startTerminal; "
                     "window.startTerminal = (k, o) => window.__asked.push([k, o])")
        send_frame(PAGE_SOCKET[0], json.dumps(
            {"type": "CUSTOM", "name": "notification", "timestamp": time.time(),
             "value": {"app": "Thunderbird", "summary": "1 new message", "body": "",
                       "importance": 1, "id": 4242, "action": "default", "pids": [4321, 99]}}
        ).encode(), mask=False)
        row = '#stream .kind-notice[title="Double-click to open Thunderbird"]'
        until(lambda: cdp.evaluate(f"!!document.querySelector({json.dumps(row)})"), bool, 5)
        cdp.evaluate(dblclick_row(row))
        focus = until(lambda: cdp.evaluate("window.__focus.filter(m => 'focus' in m)"), bool, 5)
        cdp.evaluate("delete window.webkit")
        if focus != [{"focus": [4321, 99]}] or not any(
                o.get("id") == 4242 for o in notice_opens):
            return fail(f"an app's double-clicked row did not click it and focus it: "
                        f"{focus} {notice_opens[-3:]}")

        if cdp.evaluate("window.__asked") != []:
            return fail("a row that already had a target started a Claude Code tab")
        # Another app's notice, a quiet HAI OS report and a low one lead nowhere: a
        # double-click does nothing, and no tooltip promises it.
        for i, value in enumerate([
                {"app": "Spotify", "summary": "Now playing"},
                {"app": "HAI OS", "summary": "research wrote a page", "quiet": True},
                {"app": "HAI OS", "summary": "git sync: hai-os merged", "importance": 0}]):
            mark = f"nowhere-{i}"
            value["body"] = mark
            send_frame(PAGE_SOCKET[0], json.dumps(
                {"type": "CUSTOM", "name": "notification", "timestamp": time.time(),
                 "value": value}).encode(), mask=False)
            find = ("[...document.querySelectorAll('#stream .kind-notice')]"
                    f".find(li => li.textContent.includes({json.dumps(mark)}))")
            until(lambda find=find: cdp.evaluate(f"!!{find}"), bool, 5)
            bare = cdp.evaluate(f"(() => {{ const li = {find}; li.dispatchEvent("
                                "new MouseEvent('dblclick', { bubbles: true }));"
                                " return { title: li.title || li.dataset.tip || '',"
                                " to: li.classList.contains('to-terminal') }; })()")
            time.sleep(0.3)
            asked = cdp.evaluate("window.__asked")
            if bare["title"] or bare["to"] or asked != []:
                return fail(f"{value['summary']!r}'s double-click did something: {bare} {asked}")
        # A notice that leads nowhere (a background job's, like a held bridge update) asks
        # the default agent: Claude Code, or (claude missing in this fake) the first installed
        # one; new tab in the composition root, the notice typed in but not sent.
        send_frame(PAGE_SOCKET[0], json.dumps(
            {"type": "CUSTOM", "name": "notification", "timestamp": time.time(),
             "value": {"app": "HAI OS", "summary": "signal bridge update v0.2610.0: held",
                       "body": "The diff was too large to review in one pass.",
                       "importance": 1}}
        ).encode(), mask=False)
        row = '#stream .kind-notice[title="Double-click to ask about it"]'
        until(lambda: cdp.evaluate(f"!!document.querySelector({json.dumps(row)})"), bool, 5)
        if not cdp.evaluate(
                f"document.querySelector({json.dumps(row)}).classList.contains('to-terminal')"):
            return fail("a target-less notice row did not get the to-terminal class")
        cdp.evaluate(dblclick_row(row))
        asked = until(lambda: cdp.evaluate("window.__asked"), bool, 5)
        ask = asked and asked[0]
        if not ask or ask[0] != "omp-cloud" or ask[1].get("cd") != "@hai-os" \
                or "signal bridge update v0.2610.0: held" not in ask[1].get("prefill", "") \
                or "too large to review" not in ask[1]["prefill"] \
                or "background/" not in ask[1]["prefill"]:
            return fail(f"a target-less notice's double-click did not ask about it: {asked}")

        # The agent an ask opens is a setting in the Terminal panel's heading, Claude Code
        # to begin with, or the first installed one when claude is missing (as in this fake):
        # pick omp-hai, double-click another ask row, and the launch the page sends names
        # omp-hai and carries the text; pick omp-cloud and it names omp-cloud.
        cdp.evaluate("window.startTerminal = window.__realStart")
        ask_sel = until(lambda: cdp.evaluate(
            "(() => { const s = document.getElementById('terminal-ask-agent');"
            " return {hidden: s.parentElement.hidden, label: s.parentElement.firstChild.textContent,"
            " options: [...s.options].map(o => o.value),"
            " value: s.value, stored: window.haiStore.get('pronis.askAgent')}; })()"),
            lambda v: v["options"], 5)
        if ask_sel["options"] != ["omp-cloud", "omp-hai"] or ask_sel["hidden"] \
                or ask_sel["label"] != "debug tool" \
                or ask_sel["value"] != "omp-cloud" or ask_sel["stored"] is not None:
            return fail(f"the ask-agent menu is not the installed launchers that take an ask, "
                        f"on the first with claude missing: "
                        f"{ask_sel}")
        for n, (agent, want) in enumerate([("omp-hai", "omp-hai"), ("omp-cloud", "omp-cloud")]):
            cdp.evaluate(f"(() => {{ const s = document.getElementById('terminal-ask-agent');"
                         f" s.value = {json.dumps(agent)}; s.dispatchEvent(new Event('change')); }})()")
            mark = f"agent switch {n}"
            send_frame(PAGE_SOCKET[0], json.dumps(
                {"type": "CUSTOM", "name": "notification", "timestamp": time.time(),
                 "value": {"app": "HAI OS", "summary": mark, "body": "held for review",
                           "importance": 1}}).encode(), mask=False)
            find = ("[...document.querySelectorAll('#stream .kind-notice')]"
                    f".find(li => li.textContent.includes({json.dumps(mark)}))")
            until(lambda find=find: cdp.evaluate(f"!!{find}"), bool, 5)
            del TERMINAL_LAUNCH_MSGS[:]
            cdp.evaluate(f"{find}.dispatchEvent(new MouseEvent('dblclick', {{ bubbles: true }}))")
            # The default wait, not 5 s: under a loaded gate the launch landed just past 5 s,
            # already in the list the failure printed.
            launch = until(lambda: next(
                (m for m in TERMINAL_LAUNCH_MSGS if "launch" in m), None), bool)
            if not launch or launch["launch"] != want or mark not in launch.get("prefill", ""):
                return fail(f"with the ask agent on {agent} the double-click launched "
                            f"{launch} ({TERMINAL_LAUNCH_MSGS})")
        if cdp.evaluate("window.haiStore.get('pronis.askAgent')") != "omp-cloud":
            return fail("the ask-agent menu did not keep its pick in haiStore")
        # A page's Ask an AI opens the same ask agent: the gateway saves the
        # page's Markdown under the page's own id, the agent opens on the prefill
        # naming the file, and the reader steps aside.
        reader_title = "document.getElementById('reader-title').textContent"
        mode_before = cdp.evaluate("document.body.dataset.mode")
        cdp.evaluate("document.dispatchEvent(new CustomEvent('pronis:library',"
                     " {detail: {id: 'blueprint', title: 'HAI OS — Blueprint'}}))")
        if until(lambda: cdp.evaluate(reader_title), lambda v: v == "HAI OS — Blueprint", 5) \
                != "HAI OS — Blueprint":
            return fail("the blueprint did not open for its ask")
        del ASK_FRAMES[:], TERMINAL_LAUNCH_MSGS[:]
        missed = click_real(cdp, "#reader-body .bp-ask")
        if missed:
            return fail(missed)
        asked = until(lambda: list(ASK_FRAMES), lambda v: len(v) == 1, 5)
        if not asked or [(m.get("type"), m.get("id")) for m in asked] != [("library.ask", "blueprint")] \
                or not str(asked[0].get("text", "")).startswith("#"):
            return fail(f"the page's ask did not reach the gateway under its own id: {asked}")
        launched = until(lambda: [m for m in TERMINAL_LAUNCH_MSGS if "launch" in m],
                         lambda v: len(v) == 1, 5)
        if not launched or launched[0].get("prefill") != ASK_PROMPT:
            return fail(f"the ask agent did not open on the saved file: {TERMINAL_LAUNCH_MSGS}")
        if cdp.evaluate("document.getElementById('reader').open"):
            return fail("the reader stayed over the terminal the ask opened")
        # The ask moved the page to the terminal's and focused it; the legs below start where they were.
        cdp.evaluate("document.activeElement?.blur(); null")
        cdp.evaluate(f"document.querySelector('#modes button[data-mode={json.dumps(mode_before)}]')?.click()")
        if until(lambda: cdp.evaluate("document.body.dataset.mode"), lambda v: v == mode_before, 5) \
                != mode_before:
            return fail(f"the page did not return to {mode_before} after the ask")
        cdp.evaluate("window.haiStore.remove('pronis.askAgent')")

        # Planted above, gone before the next leg: a remembered tab that does
        # not exist is this leg's own fixture, not the page's normal state.
        cdp.evaluate("localStorage.removeItem('pronis.terminal.tab')")

        # A parked call reaches the owner on a page with no approvals panel:
        # coding carries none, so both rows float under the header, newest
        # first, and the Approve on the top card answers that row. Every
        # connection replays FRAMES, so a-1 is pending again on this load. A
        # terminal is on screen and typed into, which is how the owner meets one.
        cdp.call("Page.navigate",
                 url=f"http://127.0.0.1:{PORT}/index.html?gw=ws://127.0.0.1:{PORT}/ws"
                     f"&token=selftest&mode=coding&terminal={live[-1]}")
        floated = until(lambda: cdp.evaluate(NOTICES),
                        lambda n: n.get("mode") == "coding" and n.get("ids") == ["a-2", "a-1"], 10)
        if floated.get("panel") or floated.get("ids") != ["a-2", "a-1"]:
            return fail(f"coding did not float both approvals, newest first: {floated}")
        term = until(lambda: cdp.evaluate(TERM_FOCUS), lambda t: bool(t and t.get("x")), 10)
        if not term:
            return fail(f"coding never showed the {live[-1]} terminal to type into")
        cdp.click(term["x"], term["y"])
        if not until(lambda: cdp.evaluate(TERM_FOCUS), lambda t: t["focused"], 5)["focused"]:
            return fail("a click on the terminal did not focus it")
        top = cdp.evaluate(NOTICES)["approve"][0]  # the cards may have settled since
        on_top = cdp.evaluate(TOPMOST % (top["x"], top["y"]))
        if not on_top or "approve" not in (on_top.get("cls") or ""):
            return fail(f"something covers the floated Approve at {top}: {on_top}")
        cdp.click(top["x"], top["y"])
        cleared = until(lambda: cdp.evaluate(NOTICES), lambda n: n.get("ids") == ["a-1"], 10)
        if cleared.get("ids") != ["a-1"]:
            return fail(f"the answered notice did not go: {cleared}")
        if posted[-1:] != ["/v1/approvals/a-2/approve"]:
            return fail(f"the floated Approve did not reach the approvals REST: {posted}")
        # Answering is not a move out of the terminal: the button that goes away
        # with its card must not take the keyboard with it to <body>, where the
        # next keystrokes vanish and Escape is the window's again.
        after = cdp.evaluate(TERM_FOCUS)
        if not after["focused"]:
            return fail(f"Approve left the keyboard on {after['active']}, not the terminal")
        # Up close, the terminal covers the page, and a parked call must still
        # float over it: the agent in that terminal is what is waiting on it. The
        # button is read again before each click: the heading's "?" lands when the
        # library answers and pushes it left, and maximising moves it again.
        grow = cdp.evaluate(TERM_FOCUS)
        cdp.click(grow["mx"], grow["my"])
        up_close = until(lambda: cdp.evaluate(NOTICES), lambda n: len(n.get("approve", [])) == 1, 5)
        left = up_close["approve"][0]
        covered = cdp.evaluate(TOPMOST % (left["x"], left["y"]))
        shrink = cdp.evaluate(TERM_FOCUS)
        cdp.click(shrink["mx"], shrink["my"])
        if not covered or "approve" not in (covered.get("cls") or ""):
            return fail(f"the maximised terminal covers the floated Approve: {covered}")
        # More than three waiting: "N more waiting" opens the Approvals panel on top
        # with every one, the floated cards give way to it, and come back when it closes.
        def approval_frames(name, ids, **extra):
            for i in ids:
                frame = {"type": "CUSTOM", "name": name, "timestamp": time.time(),
                         "value": {"id": i, "description": f"probe asks {i}", **extra}}
                send_frame(PAGE_SOCKET[0], json.dumps(frame).encode(), mask=False)
        extra_ids = ["m-1", "m-2", "m-3"]
        approval_frames("approval.requested", extra_ids)
        more_js = ("(() => { const b = document.querySelector('#approval-notices .more');"
                   " return b ? b.textContent : null; })()")
        more = until(lambda: cdp.evaluate(more_js), lambda v: v == "1 more waiting", 5)
        cdp.evaluate("document.querySelector('#approval-notices .more').click()")
        lifted = until(lambda: cdp.evaluate(
            "[document.querySelector('dialog.lift[open]')?.dataset.panel ?? null,"
            " document.querySelectorAll('dialog.lift [data-surface=\"approvals\"] .approval').length,"
            " document.querySelectorAll('#approval-notices .approval').length]"),
            lambda v: v == ["approvals", 4, 0], 5)
        cdp.evaluate("window.haiPanels.close('approvals')")
        back = until(lambda: cdp.evaluate(NOTICES), lambda n: len(n.get("ids", [])) == 3, 5)
        approval_frames("approval.resolved", extra_ids, decision="denied")
        settled = until(lambda: cdp.evaluate(NOTICES), lambda n: n.get("ids") == ["a-1"], 5)
        if more != "1 more waiting" or lifted != ["approvals", 4, 0] \
                or len(back.get("ids", [])) != 3 or settled.get("ids") != ["a-1"]:
            return fail(f"N more waiting did not open every approval on top: more {more!r}, "
                        f"lifted {lifted}, after close {back.get('ids')}, settled {settled.get('ids')}")
        notice_line = (f"coding floated a-2, a-1; Approve -> POST {posted[-1]}, a-1 left, "
                       "the terminal kept the keyboard, up close the card stays on top, "
                       "and N more waiting opens all of them on top")

        # A notice reaches the owner on a page without the Activity panel as a card
        # under the header (stream.js toastNotice), as the orb's toast would: none on
        # coding, which lists it; one on research; none for a quiet one; gone on its
        # click, and gone once a page with the panel is shown again.
        def toast_frame(body, quiet=False):
            return json.dumps({"type": "CUSTOM", "name": "notification", "timestamp": time.time(),
                               "value": {"app": "Calendar", "summary": "Leave for Dentist",
                                         "body": body, "importance": 1, "quiet": quiet}}).encode()

        def cards():
            return cdp.evaluate(NOTICE_TOASTS)

        send_frame(PAGE_SOCKET[0], toast_frame("on coding"), mask=False)
        until(lambda: cdp.evaluate("[...document.querySelectorAll('#stream .kind-notice')]"
                                   ".some(r => r.textContent.includes('on coding'))"), bool, 5)
        if cards()["bodies"]:
            return fail(f"a page with the Activity panel floated a notice card too: {cards()}")
        cdp.evaluate("document.querySelector('#modes button[data-mode=\"research\"]').click()")
        until(lambda: cdp.evaluate(MODE_STATE), lambda st: st.get("mode") == "research", 5)
        send_frame(PAGE_SOCKET[0], toast_frame("quiet one", quiet=True), mask=False)
        send_frame(PAGE_SOCKET[0], toast_frame("Starts in 60 min"), mask=False)
        floated = until(cards, lambda c: c["bodies"] == ["Starts in 60 min"], 5)
        if floated["bodies"] != ["Starts in 60 min"]:
            return fail(f"research did not float exactly the loud notice: {floated}")
        hit = cdp.evaluate(f"!!document.elementFromPoint({floated['x']}, {floated['y']})"
                           "?.closest('.notice-toast')")
        if not hit:
            return fail(f"something covers the floated notice card at {floated}")
        cdp.click(floated["x"], floated["y"])
        if until(cards, lambda c: not c["bodies"], 5)["bodies"]:
            return fail("a clicked notice card did not go")
        send_frame(PAGE_SOCKET[0], toast_frame("left for coding"), mask=False)
        until(cards, lambda c: c["bodies"] == ["left for coding"], 5)
        cdp.evaluate("document.querySelector('#modes button[data-mode=\"coding\"]').click()")
        if until(cards, lambda c: not c["bodies"], 5)["bodies"]:
            return fail(f"a page with the Activity panel kept the floated notice cards: {cards()}")
        notice_line += "; a loud notice floats a card on research only, gone on click"

        # An answer landing while its talk is on screen is read as written: no card, its row
        # seen, and the gateway told (notification.open), so the orb's line lets it go too.
        # The gate's only Talk page also lists Activity, so the panel is hidden for this.
        cdp.evaluate("document.querySelector('#modes button[data-mode=\"cockpit\"]').click()")
        until(lambda: cdp.evaluate(MODE_STATE), lambda st: st.get("mode") == "cockpit", 5)
        cdp.evaluate("document.querySelector('[data-surface=\"activity\"]').hidden = true")
        answered_at = time.time()
        opens_before = len(notice_opens)

        def answer_frame(at, talk, body):
            return json.dumps({
                "type": "CUSTOM", "name": "notification", "timestamp": at,
                "value": {"app": "HAI OS", "summary": f"asked for {body}", "body": body,
                          "importance": 1, "open": {"surface": "talk", "talk": talk}}}).encode()
        send_frame(PAGE_SOCKET[0], json.dumps(
            {"type": "CUSTOM", "name": "talk.list", "value": TALK_LIST}).encode(), mask=False)
        send_frame(PAGE_SOCKET[0], answer_frame(answered_at, TALK_LIST["current"], "an answer"),
                   mask=False)
        # An @jarvis answer written into another talk is not on screen: it still floats.
        send_frame(PAGE_SOCKET[0], answer_frame(answered_at + 1, "bbbbbbbbbbbb", "elsewhere"),
                   mask=False)
        watched = until(cards, lambda c: c["bodies"] == ["elsewhere"], 5)
        answer_row = cdp.evaluate("[...document.querySelectorAll('#stream .kind-notice')]"
                                  ".filter(r => r.textContent.includes('an answer'))"
                                  ".map(r => r.classList.contains('seen'))")
        told = until(lambda: notice_opens[opens_before:], bool, 5)
        cdp.evaluate("document.querySelector('[data-surface=\"activity\"]').hidden = false")
        if watched["bodies"] != ["elsewhere"] or answer_row != [True]:
            return fail(f"an answer to the talk on screen floated a card or stayed unread: "
                        f"{watched} {answer_row}")
        if [m.get("key") for m in told or []] != [answered_at]:
            return fail(f"the read answer was not told to the gateway: {told}")
        cdp.evaluate("document.querySelector('#modes button[data-mode=\"coding\"]').click()")
        until(cards, lambda c: not c["bodies"], 5)
        notice_line += "; an answer to the talk on screen is read, with no card"

        # The closing shot is the evidence for the line printed beside it, so it
        # is taken back in cockpit and only once the page is whole again: those
        # two navigations reloaded it in research, and the catalog the panels
        # and the page render through arrives 1.5s after every load.
        cdp.call("Page.navigate",
                 url=f"http://127.0.0.1:{PORT}/index.html?gw=ws://127.0.0.1:{PORT}/ws"
                     "&token=selftest&mode=cockpit")
        # .get: mid-navigation the document has no body dataset yet, so the
        # probe comes back without those keys rather than with empty ones.
        whole = until(lambda: cdp.evaluate(MODE_STATE),
                      lambda st: st.get("mode") == "cockpit"
                      and sorted(st.get("visible", [])) == in_cockpit
                      and bool(st.get("panels")), 10)
        if not whole or whole.get("mode") != "cockpit" or not whole.get("panels"):
            return fail(f"the page did not come back whole in cockpit for the shot: {whole}")
        if cdp.errors:
            return fail("; ".join(cdp.errors))

        # A long ledger cell (a research question) stays one ellipsised line until clicked,
        # then opens onto its whole text; the cell's text is only ever text.
        fold_js = (
            "(() => { const td = document.querySelector('#ledger-body td.fold');"
            " if (!td) return null; const r = td.getBoundingClientRect();"
            " return {open: td.classList.contains('open'), h: r.height,"
            "  cut: td.scrollWidth > td.clientWidth, w: r.width,"
            " tag: td.querySelector('*') !== null}; })()")
        cdp.evaluate(
            "(() => { const td = document.querySelector('#ledger-body td.fold');"
            " if (td) td.textContent = 'research \u00b7 ' + 'a very long question '.repeat(12)"
            " + '<img src=x>'; })()")
        folded = cdp.evaluate(fold_js)
        if not folded or folded["open"] or not folded["cut"] or folded["tag"]:
            return fail(f"a long ledger cell is not folded to one cut line: {folded}")
        cdp.evaluate("document.querySelector('#ledger-body td.fold').click()")
        unfolded = cdp.evaluate(fold_js)
        if (not unfolded["open"] or unfolded["cut"] or unfolded["h"] <= folded["h"] * 2
                or unfolded["tag"]):
            return fail(f"a click did not open the ledger cell onto its whole text: "
                        f"{folded} {unfolded}")
        print(f"ok ledgerfold a long run cell is one cut line ({folded['h']:.0f}px), "
              f"{unfolded['h']:.0f}px open, text only")
        cdp.evaluate("document.querySelector('#ledger-body td.fold').click()")

        png = base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"])
        shot.write_bytes(png)
        if len(png) < 20000:
            return fail(f"screenshot is {len(png)}B — the page painted blank ({shot})")

        # Last, since a reload drops what earlier legs left in the document: a
        # reload paints the last mail and direction at once, before (here:
        # without) the gateway answering, and the fresh answer then replaces it.
        morning_url = (f"http://127.0.0.1:{PORT}/index.html?gw=ws://127.0.0.1:{PORT}/ws"
                       "&token=selftest&mode=morning")
        want_rows = sorted(["Linus", "Grace", "<b>Mallory</b>"])
        painted_js = ("(() => document.body.dataset.mode === 'morning' && {rows:"
                      " [...document.querySelectorAll('#mail-list .mail-row .mail-from')]"
                      ".map((r) => r.textContent).sort(),"
                      " direction: document.getElementById('direction-text').textContent})()")
        want_painted = {"rows": want_rows, "direction": BRIEF["dawn"]["text"]}
        MORNING_HELD.set()
        try:
            cdp.call("Page.navigate", url=morning_url)
            painted = until(lambda: cdp.evaluate(painted_js), lambda v: v == want_painted, 10)
            if painted != want_painted:
                return fail(f"a reload did not paint the morning it showed before: {painted}")
        finally:
            MORNING_HELD.clear()
        cdp.call("Page.navigate", url=morning_url)
        fresh = until(lambda: cdp.evaluate(
            "[...document.querySelectorAll('#mail-list .mail-section')].map((s) => s.textContent)"),
            lambda v: v[:1] == ["Important"], 10)
        if fresh[:1] != ["Important"]:
            return fail(f"the fresh answer did not replace the painted morning: {fresh}")

        # The duplicate panels folded away (2026-11-16): what they alone showed
        # is a line on the panel that kept the job, drawn from the snapshot,
        # and what another panel already shows is gone. The fixture is the
        # producer's shape (hai-os background/observe.py); every other leg runs
        # with no snapshot, where those lines are left out.
        cdp.call("Page.navigate", url=f"http://127.0.0.1:{PORT}/index.html?gw=ws://127.0.0.1:{PORT}/ws"
                 "&token=selftest&mode=cockpit&snapshot=data/snapshot-gate.json")
        moved_js = """(() => {
          const t = (sel) => { const el = document.querySelector(sel); return el && !el.hidden ? el.textContent : null; };
          return {
            split: t('[data-surface="trust"] #trust-split'),
            stores: t('[data-surface="history"] #board-sessions'),
            senses: t('[data-surface="senses"] #board-senses'),
            gateway: t('#board-surface'), agents: t('#board-agents'),
            model: [...document.querySelectorAll('#board-model > *')].map((e) => e.textContent),
            day: document.querySelector('[data-surface="day"] h2')?.textContent.trim(),
            gone: ['operator', 'budget', 'sessions', 'ingest']
              .filter((s) => document.querySelector(`[data-surface="${s}"]`)),
          };
        })()"""
        moved = until(lambda: cdp.evaluate(moved_js), lambda v: v and v["split"] and v["gateway"], 10)
        want_moved = {
            "split": "local 900 tokens in 12 calls · cloud 1,200 tokens in 3 calls today",
            "stores": "claude-code 14 sessions · 3 projects · 2.5 MB",
            "senses": "12 events in, 2 waiting · source desktop 8, vault 4 · kind window 8, note 4 · trust trusted 12",
        }
        for key, want in want_moved.items():
            if not moved or not moved[key] or want not in moved[key]:
                return fail(f"the {key} line did not move onto its panel: {moved}")
        # This computer's model is one line; the files beside it are rows under "What each model may do".
        if moved["model"] != ["This computer: NVIDIA-Nemotron-3-Nano-4B-UD-Q4_K_XL.gguf — 2.92 GB, 32768 token window"]:
            return fail(f"this computer's model is not one line: {moved['model']}")
        # The per-agent lines are closed until the heading's "details" opens
        # them (owner, 2026-11-16): a real click, then the line is drawn.
        drawn_js = """(() => {
          const box = (sel) => { const r = document.querySelector(sel)?.getBoundingClientRect();
                                 return r && r.width ? [r.x + r.width / 2, r.y + r.height / 2] : null; };
          return { lines: box('#board-sessions'), button: box('#history-details') };
        })()"""
        # Read once the button is really under its own centre: a single read right
        # after the snapshot load could land before the panels settled.
        under_js = """(() => { const b = document.getElementById('history-details');
          const r = b?.getBoundingClientRect(); if (!r || !r.width) return false;
          const e = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
          return !!e && b.contains(e); })()"""
        until(lambda: cdp.evaluate(under_js) and cdp.evaluate(under_js), bool, 5)
        drawn = cdp.evaluate(drawn_js)
        if drawn["lines"] or not drawn["button"]:
            return fail(f"Past sessions' per-agent lines are open before 'details' is pressed: {drawn}")
        hit = cdp.evaluate(f"(() => {{ const e = document.elementFromPoint({drawn['button'][0]}, {drawn['button'][1]}); return e && (e.id || e.className || e.tagName); }})()")
        # Under a loaded gate a press can land while the panel is still settling and open nothing:
        # press again at the button's current centre until it is expanded, never while it is.
        def press_details():
            now = cdp.evaluate(drawn_js)
            if now["button"] and cdp.evaluate("document.getElementById('history-details').getAttribute('aria-expanded') !== 'true'"):
                cdp.click(*now["button"])
            return cdp.evaluate(drawn_js)
        drawn = until(press_details, lambda v: v["lines"], 10)
        if not drawn or not drawn["lines"]:
            state = cdp.evaluate("({expanded: document.getElementById('history-details').getAttribute('aria-expanded'),"
                                 " w: innerWidth, sw: document.documentElement.scrollWidth,"
                                 " r: document.getElementById('history-details').getBoundingClientRect().toJSON()})")
            return fail(f"pressing 'details' did not open the per-agent lines: {drawn}, the click landed on {hit!r}, {state}")
        if moved["gone"] or moved["day"] != "Time spent":
            return fail(f"a folded panel is still on the page, or day kept its old title: {moved}")
        if "gate-said-line" in moved["gateway"] or "waiting for you" in moved["agents"]:
            return fail(f"gateway still says Last said, or managed still counts approvals: {moved}")
        dismiss_setup(cdp)  # its card floats over senses, the panel this shot is for
        moved_shot = shot.with_name("cockpit-moved-lines.png")
        moved_shot.write_bytes(base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))

        print(f"ok strip     {len(before['chips'])} impaired: {', '.join(before['chips'])}")
        print(f"ok activity  {len(before['rows'])} rows, tool line capped, a click opens it whole")
        print(f"ok layout    asked for first, rendered the stored document (talk/activity "
              f"swapped), save() delivered {SAVE_TEST_DOC['pages'][0]['id']!r} to the gateway "
              f"intact")
        print("ok cached    a second open painted the kept layout before the gateway answered, "
              "told the window once, and the differing answer replaced it")
        print(f"ok ledger    {len(before['ledger'])} runs, {before['totals'][0]} tokens, "
              f"{before['totals'][1]}")
        print(f"ok headbtn   edit+mic left of #dock, F10 and a relayed voice.toggle both drive "
              f"the same mic, partial on the said line, transcript sent as a turn, "
              f"mic click -> {mic_frames} "
              f"voice frame(s) incl. end, edit click toggles body[data-edit]")
        print(f"ok edit      deleted history, {len(kept)} other item(s) unmoved, + re-added it "
              f"at x9/y9, gateway document passes layout.py's validate() ({edit_shot})")
        print(f"ok compose   sent, streamed reply rendered: {chatted['transcript'][1]['text']!r}")
        print(f"ok approvals 2 pending, Approve clicked -> POST {posted[0]}, 1 left")
        print(f"ok notices   {notice_line}")
        print(f"ok senses    {len(before['senses'])} row (app named), drop hidden behind its button, repeat folded ×2, reason on hover")
        print(f"ok panels    {len(before['panels'])} a2ui.panel, research-note shape, "
              f"UNVERIFIED claim flagged")
        print(f"ok page      valid page rendered + round-tripped unchanged, then rewritten "
              f"to a broken one: unknown={chatted['page']['unknown']} still degraded gracefully")
        print(f"ok reader    replay opened it with {shown['turns']} events, Esc closes it "
              f"({reader_shot})")
        print(f"ok replay    {loaded['replayMax']} events logged, session picked, "
              f"scrubbing changes the shown event")
        print("ok gate      bar write lit, 1 rule; second click sent policy.bar network, lit moved")
        print(f"ok trust     dial {before['trust']['dial'][0]} lit, bar {before['trust']['pct']}% "
              f"{before['trust']['mode']}, {before['trust']['cloud']}")
        print("ok painted   a reload paints the last mail and direction first")
        print(f"ok folded    budget, sessions and ingest lines on trust, history and senses "
              f"({moved_shot})")
        print("ok palette   Ctrl-K opened it, 'morn' + Enter switched, key 6 came back")
        print(f"ok follow    ?terminal={live[0]} and openTerminal({live[-1]!r}) each brought "
              f"coding forward on that tab, from research")
        print("ok modes     " + ", ".join(
            f"{m} {sum(m in v for v in modes['table'].values())} ids {kb // 1024}KB"
            for m, kb in mode_shots.items())
            + f" ({shot.parent}/cockpit-selftest-<mode>.png)")
        # The Messages addon is the only thing that carries the dock button and the dialog: the
        # page with the addon off has neither, and with it on has both, the button in the dock.
        if HAVE_MESSAGES:
            page_url = (f"http://127.0.0.1:{PORT}/index.html?gw=ws://127.0.0.1:{PORT}/ws"
                        "&token=selftest&mode=cockpit")
            probe = ("(() => ({dialog: !!document.getElementById('chat'),"
                     " button: !!document.getElementById('chat-toggle'),"
                     " api: typeof window.openMessages, person: typeof window.openPerson,"
                     " docked: document.getElementById('chat-toggle')?.parentElement"
                     "?.classList.contains('dock-face') === true,"
                     " before: document.getElementById('chat-toggle')?.nextElementSibling?.id ?? null,"
                     " grid: !!document.querySelector('#grid [data-surface=\"messages\"]:not(dialog *)')"
                     "}))()")
            for served in (False, True):
                MESSAGES_SERVED[0] = served
                asked = PANELS_ASKED[0]
                cdp.call("Page.navigate", url=page_url)
                until(lambda: PANELS_ASKED[0], lambda n, asked=asked: n > asked, 10)
                if served:
                    # The markup lands before the addon's module runs and docks the button.
                    seen = until(lambda: cdp.evaluate(probe),
                                 lambda v: v and v["dialog"] and v["api"] == "function", 10)
                else:
                    time.sleep(1.5)  # the page has had its answer; nothing is left to mount
                    seen = cdp.evaluate(probe)
                png_name = "on" if served else "off"
                shot.with_name(f"cockpit-selftest-messages-{png_name}.png").write_bytes(
                    base64.b64decode(cdp.call("Page.captureScreenshot", format="png")["data"]))
                want = ({"dialog": True, "button": True, "api": "function", "person": "function",
                         "docked": True, "before": "tailnet", "grid": False} if served else
                        {"dialog": False, "button": False, "api": "undefined", "person": "undefined",
                         "docked": False, "before": None, "grid": False})
                if not seen or seen != want:
                    return fail(f"with the Messages addon {png_name} the page is wrong: "
                                f"{seen!r}, wanted {want!r}")
            print("ok messages  the dialog and its dock button are absent with the addon off, "
                  "present and docked left of the tailnet dots with it on", flush=True)
        else:
            skip_messages("the dialog's presence switch")
        # strip, activity, ledger, approvals, senses, panels, page, replay, trust:
        # every section of the roster but the compose box, which drives the turn
        # without being one of the rendered surfaces. Counted off the roster so
        # this line cannot keep claiming nine once the page carries ten.
        surfaces = [i for i in modes["table"] if i != "transcript"]
        print(f"OK: cockpit renders {len(surfaces)} surfaces "
              f"({len(png) // 1024}KB painted, {shot})")
        return 0
    finally:
        browser.terminate()
        browser.wait(timeout=10)
        server.shutdown()


def devtools_target() -> str | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{DEBUG_PORT}/json/list", timeout=2) as r:
            pages = [t for t in json.load(r) if t.get("type") == "page"]
    except OSError:
        return None
    return pages[0]["webSocketDebuggerUrl"] if pages else None


def check_render(s: dict) -> list[str]:
    bad = []
    if "live" not in s["link"]:
        bad.append(f"socket is {s['link']!r}")
    # The journal box is filled from the note before the slow reads, from the first connect.
    # Empty under integration/selftest.py, whose real gateway records nothing here.
    if READ_ORDER and READ_ORDER[:2] != ["journal.read", "morning"]:
        bad.append(f"the page did not ask for its journal note first: {READ_ORDER[:4]}")
    if "bad" not in s["stripClass"]:
        bad.append("impaired strip is not raised")
    for part in ("tools", "senses", "voice"):
        if part not in s["chips"]:
            bad.append(f"{part} missing from the impaired strip {s['chips']}")
    if "openjarvis server" in s["chips"] or "background" in s["chips"]:
        bad.append(f"a healthy part is on the strip: {s['chips']}")
    # Optional programs never installed: an amber "missing" chip, never on the red side.
    if s["missing"] != ["agent launchers"] or s["missingLabel"] != "missing":
        bad.append(f"agent launchers not an amber missing chip: {s['missing']} {s['missingLabel']!r}")
    # The doctor marks a part nothing calls yet absent and unwired: expected, not impaired.
    if "research" in s["chips"]:
        bad.append(f"an unwired absent part is on the strip: {s['chips']}")
    # Its status and the report's age: the doctor runs only by hand, so an old report must say so.
    if not re.fullmatch(r"impaired · \d+d ago", s["voiceDetail"] or ""):
        bad.append(f"the doctor chip does not say its status and age: {s['voiceDetail']!r}")
    setup = s["setup"]
    if setup["hidden"] or "bad" not in setup["cls"]:
        bad.append(f"setup banner not raised on an unfinished box: {setup}")
    if not any("engine config" in c for c in setup["chips"]):
        bad.append(f"the incomplete installer step is not named: {setup['chips']}")
    if any("checkouts" in c for c in setup["chips"]):
        bad.append(f"a finished step is on the setup banner: {setup['chips']}")
    if "Run setup" not in setup["buttons"]:
        bad.append(f"no way to re-run the installer: {setup['buttons']}")
    tool = [r for r in s["rows"] if r["kind"] == "tool"]
    if not tool:
        bad.append("no tool call in the activity stream")
    elif not tool[0]["preview"].endswith("…") or len(tool[0]["preview"]) > 301:
        bad.append(f"tool preview not truncated: {tool[0]['preview'][:60]!r}")
    if not any(r["kind"] == "step" for r in s["rows"]):
        bad.append("no step in the activity stream")
    if not any(r["kind"] == "run" for r in s["rows"]):
        bad.append("no run in the activity stream")
    # A panel's row names what it is about, never its root component ("panel"),
    # in the preview's full width: the 14ch label cut a heading to "How does the …".
    panel_rows = [(r["preview"], r["labelShown"]) for r in s["rows"] if r["kind"] == "panel"]
    if panel_rows != [("local LLM eval frameworks", False)]:
        bad.append(f"panel row does not name its heading in the preview: {panel_rows}")
    alpha = [r for r in s["ledger"] if r[0] == "alpha"]
    if not alpha:
        bad.append(f"finished run missing from the ledger: {s['ledger']}")
    elif alpha[0][2:] != ["ok", "12.4s", "18,422", "$0.0143"]:
        bad.append(f"ledger row wrong: {alpha[0]}")
    if not any(r[2] == "error" for r in s["ledger"]):
        bad.append(f"errored run not marked in the ledger: {s['ledger']}")
    if s["totals"] != ["18,422", "$0.0143"]:
        bad.append(f"ledger totals wrong: {s['totals']}")
    if s["senses"] != [["upower", "toast", "0.72", "react ×2", True]]:
        bad.append(f"senses feed wrong (drop hidden, repeat folded): {s['senses']}")
    if s["sensesDrops"] != "1 dropped":
        bad.append(f"senses drops button wrong: {s['sensesDrops']!r}")
    if not (s["sensesTip"] or "").startswith("dbus-notify: battery below 15% while a run is in flight\n2 times"):
        bad.append(f"senses row hover lost the reason or count: {s['sensesTip']!r}")
    if not s["panels"]:
        bad.append("no a2ui panel rendered")
    else:
        panel = s["panels"][0]
        if panel["headings"] != ["local LLM eval frameworks"]:
            bad.append(f"panel heading wrong: {panel['headings']}")
        if len(panel["claims"]) != 2:
            bad.append(f"panel claims wrong: {panel['claims']}")
        elif panel["claims"][1]["unverified"] != "true":
            bad.append(f"unverified claim not flagged: {panel['claims'][1]}")
        if panel["unknown"]:
            bad.append(f"panel rendered an unknown-component fallback: {panel}")
    trust = s["trust"]
    if trust["dial"] != ["assistant"]:
        bad.append(f"trust dial not lit on assistant: {trust['dial']}")
    # The bar is money now: $1.51 of Assistant's $2.00 cap, not the tokens.
    if trust["pct"] != "75.5" or trust["barClass"] != "bar":
        bad.append(f"trust bar wrong: {trust['pct']}% class {trust['barClass']!r}")
    if trust["spend"] != "$1.51/$2.00" or trust["mode"] != "normal":
        bad.append(f"trust spend line wrong: {trust['spend']!r} {trust['mode']!r}")
    if trust["tokens"] != "18,422 / 150,000 tokens · normal":
        bad.append(f"trust token line wrong: {trust['tokens']!r}")
    if trust["cloud"] != "cloud $0.31 billed today, $4.20 month · asks first":
        bad.append(f"trust cloud line wrong: {trust['cloud']!r}")
    if trust["runs"] != "+ coder runs $1.20 today, $1.20 month · 6 runs":
        bad.append(f"trust runs line wrong: {trust['runs']!r}")
    if trust["agents"] != "agents $114.24 · $2057.87 month · uncapped":
        bad.append(f"trust agents line wrong: {trust['agents']!r}")
    if trust["subscription"] != "subscription chat 3 turns today · 5h 45% · 7d 33%" \
            or trust["subLimit"] != "80":
        bad.append(f"trust subscription line wrong: {trust['subscription']!r} "
                   f"limit {trust['subLimit']!r}")
    if trust["head"] != {"inHead": True, "words": ["watch", "assist", "partner", "unsafe"],
                         "clear": True, "dated": False}:
        bad.append(f"trust heading wrong: {trust['head']!r}")
    # The owner's control: the level's three caps, editable, with the one he
    # set himself marked as his (the dial alone would say nothing about money).
    if trust["caps"] != [["per_task_usd", "0.25", False, False],
                         ["per_day_usd", "2", True, False],
                         ["per_month_usd", "20", False, False]]:
        bad.append(f"trust caps wrong: {trust['caps']!r}")
    if "1 of 3 set by you" not in trust["capsNote"]:
        bad.append(f"trust caps note wrong: {trust['capsNote']!r}")
    if trust["softHidden"]:
        bad.append("soft line hidden while the dial has a cap")
    if trust["clipped"] > 0:
        bad.append(f"trust panel clipped: last line {trust['clipped']}px past its bottom")
    return bad


def check_page_valid(s: dict) -> list[str]:
    """PAGE_FORMAT.md's round-trip: the client's stored page reprints byte-for-
    byte what the core sent — no id churn, no reordering, because bindings
    never touch the authored structure. Compact JSON on both sides so the
    comparison isn't just matching whitespace conventions."""
    bad = []
    stats = s["page"]["stats"]
    cpu = next((st for st in stats if st["label"] == "CPU"), None)
    if not cpu or cpu["text"] != "12" or cpu["unit"] != "%":
        bad.append(f"page CPU stat wrong: {stats}")
    if s["page"]["texts"] != ["gateway", "voice"]:
        bad.append(f"page's each-loop over services wrong: {s['page']['texts']}")
    # The fixture puts bare text in the list: a <ul> holds only <li>, so each is wrapped.
    if s["page"]["listed"] != ["gateway", "voice"]:
        bad.append(f"page's list items are not each in an <li>: {s['page']['listed']}")
    expected = json.dumps(PAGE_FIXTURE, separators=(",", ":"))
    if s["page"]["roundTrip"] != expected:
        bad.append("page did not round-trip unchanged")
    return bad


def check_page_broken(s: dict) -> list[str]:
    """The other half of the gate: a rewrite to a page with an unknown
    component, an unresolved {path}, and a bare string in children — none of
    it may blank the page, and the untouched CPU stat must still be there."""
    bad = []
    page = s["page"]
    if page["unknownComponents"] < 1:
        bad.append(f"unknown component did not render its marked placeholder: {page}")
    if page["unknown"] < 2:
        bad.append(f"expected 2 a2ui-unknown placeholders (bad component + bare string): {page}")
    if not any(st["unresolved"] for st in page["stats"]):
        bad.append(f"unresolved {{path}} binding did not render a placeholder: {page['stats']}")
    cpu = next((st for st in page["stats"] if st["label"] == "CPU"), None)
    if not cpu or cpu["text"] != "12":
        bad.append(f"valid CPU stat vanished when the page went bad: {page['stats']}")
    return bad


def fail(why: str, summary: dict | None = None) -> int:
    print(f"FAIL: {why}")
    if summary is not None:
        print(json.dumps(summary, indent=1)[:2000])
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
