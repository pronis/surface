"""Runtime configuration: the environment, plus one secret file shared by every sidecar."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PORT = 18700
DEFAULT_TOKEN_FILE = "~/.config/hai/token"
DEFAULT_OPENJARVIS = "http://127.0.0.1:8000"
# ws_bridge forwards only a fixed event-type whitelist over `/v1/agents/events`,
# and approvals are not in it yet — poll is the only source that works today.
DEFAULT_APPROVALS_SOURCE = "poll"
APPROVALS_SOURCES = ("poll", "bus")
DEFAULT_SESSION_LOG = "~/.local/state/hai-surface/sessions.db"
DEFAULT_SESSION_LOG_MAX_BYTES = 64 * 1024 * 1024
# V2-5c: own org.freedesktop.Notifications outright (route 1) rather than only
# watching it (route 2, "monitor") — safe to default on, since RequestName is
# a no-op until dunst is stopped by hand (dbus/README.md).
DEFAULT_NOTIFICATIONS_ROUTE = "daemon"
NOTIFICATIONS_ROUTES = ("daemon", "monitor")
# Except on Omarchy, where the name is held by the Omarchy shell — one
# quickshell process that is also the bar, the launcher and the lock screen.
# Taking the name from it means stopping all of that, so route 1 is not an
# option there and route 2 delivers the same notifications to the avatar
# without asking for the desktop. An explicit env value still wins.
OMARCHY_MARKER = "/usr/share/omarchy"
DEFAULT_BUDGET_POLL_S = 30.0
# hai-os owns the trust dial; this sidecar reads it off disk rather than
# importing hai-os, which is not a dependency of any sidecar.
DEFAULT_DREAM_TOML = "~/Documents/GitHub/hai-os/background/dream.toml"


class ConfigError(RuntimeError):
    """The sidecar cannot start with the configuration it was given."""


@dataclass(frozen=True)
class Config:
    token: str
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

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Config:
        env = os.environ if env is None else env
        token_file = Path(env.get("HAI_TOKEN_FILE", DEFAULT_TOKEN_FILE)).expanduser()
        approvals_source = (
            env.get("HAI_SURFACE_APPROVALS_SOURCE", DEFAULT_APPROVALS_SOURCE).strip().lower()
        )
        if approvals_source not in APPROVALS_SOURCES:
            raise ConfigError(
                "HAI_SURFACE_APPROVALS_SOURCE must be one of "
                f"{APPROVALS_SOURCES}, got {approvals_source!r}"
            )
        notifications_route = (
            env.get("HAI_SURFACE_NOTIFICATIONS_ROUTE", default_notifications_route())
            .strip()
            .lower()
        )
        if notifications_route not in NOTIFICATIONS_ROUTES:
            raise ConfigError(
                "HAI_SURFACE_NOTIFICATIONS_ROUTE must be one of "
                f"{NOTIFICATIONS_ROUTES}, got {notifications_route!r}"
            )
        return cls(
            token=read_token(token_file),
            openjarvis=env.get("HAI_SURFACE_UPSTREAM", DEFAULT_OPENJARVIS).rstrip("/"),
            openjarvis_key=env.get("HAI_SURFACE_UPSTREAM_KEY", ""),
            host=env.get("HAI_SURFACE_HOST", "127.0.0.1"),
            port=int(env.get("HAI_SURFACE_PORT", DEFAULT_PORT)),
            agent_id=env.get("HAI_SURFACE_AGENT_ID") or None,
            raw=env.get("HAI_SURFACE_RAW", "").lower() in ("1", "true", "yes"),
            approvals_source=approvals_source,
            notifications_route=notifications_route,
            budget_poll_s=float(env.get("HAI_SURFACE_BUDGET_POLL_S", DEFAULT_BUDGET_POLL_S)),
            dream_toml=env.get("HAI_SURFACE_DREAM_TOML", DEFAULT_DREAM_TOML),
            session_log=env.get("HAI_SURFACE_SESSION_LOG", DEFAULT_SESSION_LOG),
            session_log_max_bytes=int(
                env.get("HAI_SURFACE_SESSION_LOG_MAX_BYTES", DEFAULT_SESSION_LOG_MAX_BYTES)
            ),
        )

    @property
    def events_url(self) -> str:
        base = self.openjarvis.replace("https://", "wss://").replace("http://", "ws://")
        url = f"{base}/v1/agents/events"
        return f"{url}?agent_id={self.agent_id}" if self.agent_id else url


def default_notifications_route() -> str:
    """`daemon` everywhere the name can actually be taken, `monitor` on Omarchy."""
    return "monitor" if Path(OMARCHY_MARKER).is_dir() else DEFAULT_NOTIFICATIONS_ROUTE


def read_token(path: Path) -> str:
    """Spec 2 rule 5: one shared local secret, in one file, never in a flag or an env var."""
    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ConfigError(f"shared local token unreadable at {path}: {exc}") from exc
    if not token:
        raise ConfigError(f"shared local token file {path} is empty")
    return token
