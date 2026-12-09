"""Runtime configuration: the environment, plus one secret file shared by every sidecar."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from surface.pronis_env import env_in

DEFAULT_PORT = 18700
DEFAULT_TOKEN_FILE = "~/.config/hai/token"
# One file per principal: `tokens/gateway`, `tokens/surface`, ... The single file above is
# the pre-migration shape and stays readable, so an already-installed box keeps working.
DEFAULT_TOKEN_DIR = "~/.config/hai/tokens"
# The engine (`jarvis serve`); the pre-migration shared secret authenticates as this one.
GATEWAY = "gateway"
# This sidecar as a client: the budget poll on hai-context and the engine calls.
SURFACE = "surface"
# The coding agents this sidecar starts (the `omp-hai` tab, a Coder panel run): their
# own name, so a token an agent can read off its environment answers no approval and
# reaches none of the cockpit's messages. Absent until install.sh mints it, and then
# the agent's gate fails closed rather than borrowing another principal's secret.
OMP = "omp"
# The `@jarvis` turns (`jarvis_turn`): an engine principal of their own, so they approve
# nothing and write no long-term memory. Minted by install.sh.
JARVIS = "jarvis"
# The cockpit page's own socket, and the only principal this sidecar lends the engine
# for changing the coding agent's gate (`sources.write_policy`).
COCKPIT = "cockpit"
# The owner's own phone app, reaching the Talk thread through hai-context's door, which holds
# this token and admits only his Tailscale login (`/talk`). Minted by install.sh.
PHONE = "phone"
DEFAULT_OPENJARVIS = "http://127.0.0.1:8000"
# ws_bridge forwards only a fixed event-type whitelist over `/v1/agents/events`,
# and approvals are not in it yet — poll is the only source that works today.
DEFAULT_APPROVALS_SOURCE = "poll"
APPROVALS_SOURCES = ("poll", "bus")
DEFAULT_SESSION_LOG = "~/.local/state/hai-surface/sessions.db"
DEFAULT_SESSION_LOG_MAX_BYTES = 64 * 1024 * 1024
# Every desktop notification on the avatar and only there, on any desktop:
# own the name where it is free, otherwise watch the bus and switch the
# holder's popups off (dbus_daemon.takeover_notifications). `daemon` and
# `monitor` are its two halves alone; `off` ignores the bus, leaving HAI OS's
# own notices (the socket's `notify` message) as the avatar's only toasts.
DEFAULT_NOTIFICATIONS_ROUTE = "takeover"
NOTIFICATIONS_ROUTES = ("takeover", "daemon", "monitor", "off")
DEFAULT_BUDGET_POLL_S = 30.0
# hai-os owns the trust dial; this sidecar reads it off disk rather than
# importing hai-os, which is not a dependency of any sidecar.
DEFAULT_DREAM_TOML = "~/.local/share/hai/root/background/dream.toml"
# Where the lit level's caps are published for hai-context to read per
# escalation (`caps.publish`). Its own default path, restated for the same
# reason the dial's is.
DEFAULT_CAPS_FILE = "~/.config/hai/cloud-caps.json"
# The background runner's manifest, which the jobs panel edits (jobs.py).
DEFAULT_JOBS_TOML = "~/.local/share/hai/root/background/jobs.toml"
# Off: the streaming process's own final line is the transcript. On: the batch
# engine re-decodes the whole recording and its answer replaces it. Default off
# since the streaming model became Nemotron 0.6B, which matches the batch engines
# on English — the second pass buys the other 98 languages, and a second model load.
DEFAULT_DOUBLE_SHOT = False
# Off: the streaming process is spawned when a recording starts, so its ~2.8s
# model load lands inside the first press. On: one spare is kept loaded and ready
# between utterances, at the cost of ~950 MB resident for as long as the gateway runs.
DEFAULT_VOICE_PREWARM = False
# On: a finished reply is also said out loud, through hai-voice's synthesizer and
# the box's own speaker. Off with `HAI_SURFACE_SPEAK=0` — a box that talks is the
# point of this one, so this is the only voice switch that defaults on.
DEFAULT_SPEAK = True
# Off: the microphone opens when the owner presses it, and pressing it while the
# box is talking cuts the reply off. On: it also opens by itself while the box is
# speaking, so talking over it is enough. Off by default because over speakers,
# with no echo cancellation on the box, the reply is heard by the microphone that
# is listening for an interruption and the box answers itself in a loop.
DEFAULT_OPEN_MIC = False
# Off: a talk that read the owner's notes never goes to another box, even one of his own
# (it may be shared with others, or less safe than this one). On: his own boxes count as
# this computer (hai-os D.129).
DEFAULT_OWN_BOXES_HOME = False


class ConfigError(RuntimeError):
    """The sidecar cannot start with the configuration it was given."""


@dataclass(frozen=True)
class Config:
    # principal name -> that caller's own secret. Authorization reads the name.
    tokens: Mapping[str, str]
    openjarvis: str = DEFAULT_OPENJARVIS
    openjarvis_key: str = ""
    host: str = "127.0.0.1"
    port: int = DEFAULT_PORT
    agent_id: str | None = None
    raw: bool = False
    approvals_source: str = DEFAULT_APPROVALS_SOURCE
    session_log: str = DEFAULT_SESSION_LOG
    session_log_max_bytes: int = DEFAULT_SESSION_LOG_MAX_BYTES
    notifications_route: str = DEFAULT_NOTIFICATIONS_ROUTE
    budget_poll_s: float = DEFAULT_BUDGET_POLL_S
    dream_toml: str = DEFAULT_DREAM_TOML
    caps_file: str = DEFAULT_CAPS_FILE
    jobs_toml: str = DEFAULT_JOBS_TOML
    job_runs: str = ""  # empty: `jobs.JOB_RUNS`; a test aims it at a tmp file
    voice_double_shot: bool = DEFAULT_DOUBLE_SHOT
    voice_prewarm: bool = DEFAULT_VOICE_PREWARM
    speak: bool = DEFAULT_SPEAK
    open_mic: bool = DEFAULT_OPEN_MIC
    own_boxes_home: bool = DEFAULT_OWN_BOXES_HOME

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Config:
        env = os.environ if env is None else env
        token_file = Path(env_in(env, "HAI_TOKEN_FILE", DEFAULT_TOKEN_FILE)).expanduser()
        token_dir = Path(env_in(env, "HAI_TOKEN_DIR", DEFAULT_TOKEN_DIR)).expanduser()
        approvals_source = (
            env_in(env, "HAI_SURFACE_APPROVALS_SOURCE", DEFAULT_APPROVALS_SOURCE).strip().lower()
        )
        if approvals_source not in APPROVALS_SOURCES:
            raise ConfigError(
                "HAI_SURFACE_APPROVALS_SOURCE must be one of "
                f"{APPROVALS_SOURCES}, got {approvals_source!r}"
            )
        notifications_route = (
            env_in(env, "HAI_SURFACE_NOTIFICATIONS_ROUTE", DEFAULT_NOTIFICATIONS_ROUTE)
            .strip()
            .lower()
        )
        if notifications_route not in NOTIFICATIONS_ROUTES:
            raise ConfigError(
                "HAI_SURFACE_NOTIFICATIONS_ROUTE must be one of "
                f"{NOTIFICATIONS_ROUTES}, got {notifications_route!r}"
            )
        return cls(
            tokens=read_tokens(token_dir, token_file),
            openjarvis=env_in(env, "HAI_SURFACE_UPSTREAM", DEFAULT_OPENJARVIS).rstrip("/"),
            openjarvis_key=env_in(env, "HAI_SURFACE_UPSTREAM_KEY", ""),
            host=env_in(env, "HAI_SURFACE_HOST", "127.0.0.1"),
            port=int(env_in(env, "HAI_SURFACE_PORT", DEFAULT_PORT)),
            agent_id=env_in(env, "HAI_SURFACE_AGENT_ID") or None,
            raw=flag(env, "HAI_SURFACE_RAW"),
            approvals_source=approvals_source,
            notifications_route=notifications_route,
            budget_poll_s=float(env_in(env, "HAI_SURFACE_BUDGET_POLL_S", DEFAULT_BUDGET_POLL_S)),
            dream_toml=env_in(env, "HAI_SURFACE_DREAM_TOML", DEFAULT_DREAM_TOML),
            caps_file=env_in(env, "HAI_CLOUD_CAPS_FILE", DEFAULT_CAPS_FILE),
            jobs_toml=env_in(env, "HAI_SURFACE_JOBS_TOML", DEFAULT_JOBS_TOML),
            voice_double_shot=flag(env, "HAI_VOICE_DOUBLE_SHOT"),
            voice_prewarm=flag(env, "HAI_VOICE_PREWARM"),
            speak=on_flag(env, "HAI_SURFACE_SPEAK", DEFAULT_SPEAK),
            open_mic=flag(env, "HAI_SURFACE_OPEN_MIC"),
            own_boxes_home=flag(env, "HAI_SURFACE_OWN_BOXES_HOME"),
            session_log=env_in(env, "HAI_SURFACE_SESSION_LOG", DEFAULT_SESSION_LOG),
            session_log_max_bytes=int(
                env_in(env, "HAI_SURFACE_SESSION_LOG_MAX_BYTES", DEFAULT_SESSION_LOG_MAX_BYTES)
            ),
        )

    @property
    def events_url(self) -> str:
        base = self.openjarvis.replace("https://", "wss://").replace("http://", "ws://")
        url = f"{base}/v1/agents/events"
        return f"{url}?agent_id={self.agent_id}" if self.agent_id else url


def flag(env: Mapping[str, str], name: str) -> bool:
    """An off-by-default switch. Absent, empty and anything unrecognised are all off."""
    return env_in(env, name, "").strip().lower() in ("1", "true", "yes", "on")


def on_flag(env: Mapping[str, str], name: str, default: bool) -> bool:
    """A switch that has a default either way: unset keeps it, anything else decides."""
    raw = env_in(env, name, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def read_tokens(token_dir: Path, legacy_file: Path) -> dict[str, str]:
    """The token store: principal name -> that principal's own secret.

    `token_dir` holds one file per principal, named after it. A box that has not re-run
    `install.sh` has no such directory, only the pre-migration shared file — that secret
    is loaded as `gateway`, the authority every holder of that file already has today.
    """
    tokens: dict[str, str] = {}
    if token_dir.is_dir():
        for path in sorted(token_dir.iterdir()):
            if not path.is_file():
                continue
            secret = read_token(path)
            if secret:
                tokens[path.name] = secret
    if tokens:
        return tokens
    return {GATEWAY: read_token(legacy_file)}


def token_for(tokens: Mapping[str, str], principal: str) -> str:
    """The secret this caller presents. Before migration the store holds only the one
    shared secret, and every caller presents it — exactly today's behaviour."""
    if principal in tokens:
        return tokens[principal]
    if set(tokens) == {GATEWAY}:
        return tokens[GATEWAY]
    raise ConfigError(f"no token for principal {principal!r} in the token store")


def read_token(path: Path) -> str:
    """Spec 2 rule 5: one local secret per principal, in one file, never in a flag."""
    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ConfigError(f"shared local token unreadable at {path}: {exc}") from exc
    if not token:
        raise ConfigError(f"shared local token file {path} is empty")
    return token
