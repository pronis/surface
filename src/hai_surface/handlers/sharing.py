"""Lending the loaded model to friends: the switch, the policy, the guest list and their use.

`~/.config/hai/sharing.json` (`HAI_SHARING_FILE`) is hai-context's switchboard, read on every
guest request. This module is the only writer a person reaches: the Sharing panel and the
header menu's toggle both go through `change`. The counts come from hai-context's
`GET /v1/guests/usage`; nothing here keeps a second copy of them.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

from websockets.asyncio.server import ServerConnection

from hai_surface import models, sources, statefile
from hai_surface.handlers import COCKPIT_ONLY, handles

if TYPE_CHECKING:
    from hai_surface.gateway import _Client

logger = logging.getLogger(__name__)

DEFAULT_FILE = "~/.config/hai/sharing.json"
#: hai-context's guest door (RULES.md): the port a friend's box is told to use.
DEFAULT_PORT = 18710
POLICIES = ("finish", "stop")
#: A Tailscale login as hai-context lowercases it. No whitespace or slash keeps one from
#: being read as anything but a name; the real check is that the tailnet says it.
_LOGIN = re.compile(r"^[^\s/\\]{1,254}$")
#: A daily cap is a count of tokens; this is far past any real day and keeps an int sane.
MAX_DAILY_TOKENS = 10**10
_EMPTY_COUNTS = {"prompt_tokens": 0, "completion_tokens": 0, "requests": 0}


def path() -> Path:
    # Read when called, so a test aims it with HAI_SHARING_FILE.
    return Path(os.environ.get("HAI_SHARING_FILE", DEFAULT_FILE)).expanduser()


def read() -> dict:
    """The file as it is, or the safe default when there is none. A file that is there and
    unreadable raises: saving over it would erase guests the owner added."""
    try:
        raw = statefile.read_json(path(), {})
    except ValueError as exc:
        raise ValueError(f"{path().name} is not valid JSON; fix or delete it ({exc})") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"{path().name} is not a settings object; fix or delete it")
    return raw


def normalized(raw: dict) -> dict:
    """The four fields the panel shows, whatever else the file holds."""
    guests = raw.get("guests")
    kept = {}
    if isinstance(guests, dict):
        for login, entry in guests.items():
            cap = entry.get("daily_tokens") if isinstance(entry, dict) else None
            if isinstance(cap, int) and not isinstance(cap, bool) and cap > 0:
                kept[str(login)] = {"daily_tokens": cap}
    listed = raw.get("models")
    return {
        "on": raw.get("on") is True,
        "policy": "stop" if raw.get("policy") == "stop" else "finish",
        "models": [m for m in listed if isinstance(m, str)] if isinstance(listed, list) else [],
        "guests": kept,
    }


def _cap(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= MAX_DAILY_TOKENS:
        raise ValueError(f"a daily cap is a whole number of tokens from 1 to {MAX_DAILY_TOKENS}")
    return value


def apply(raw: dict, message: dict) -> dict:
    """`raw` with one change from the panel applied: `on`, `policy`, `models`, `add_guest`
    (`login` + `daily_tokens`, which also changes a cap) or `remove_guest`. Keys this build
    does not know stay exactly where they are, in the file and inside a guest's entry."""
    out = dict(raw)
    if "on" in message:
        if not isinstance(message["on"], bool):
            raise ValueError("on is true or false")
        out["on"] = message["on"]
    if "policy" in message:
        if message["policy"] not in POLICIES:
            raise ValueError(f"policy is one of {', '.join(POLICIES)}")
        out["policy"] = message["policy"]
    if "models" in message:
        listed = message["models"]
        if not isinstance(listed, list) or not all(
                isinstance(m, str) and m and "/" not in m for m in listed):
            raise ValueError("models is a list of GGUF names")
        out["models"] = list(dict.fromkeys(listed))
    guests = dict(out["guests"]) if isinstance(out.get("guests"), dict) else {}
    if "add_guest" in message:
        login = str(message["add_guest"] or "").strip().lower()
        if not _LOGIN.match(login):
            raise ValueError("a guest is a Tailscale login, such as name@example.com")
        entry = guests.get(login)
        guests[login] = {**(entry if isinstance(entry, dict) else {}),
                         "daily_tokens": _cap(message.get("daily_tokens"))}
    if "remove_guest" in message:
        guests.pop(str(message["remove_guest"] or "").strip().lower(), None)
    if "add_guest" in message or "remove_guest" in message:
        out["guests"] = guests
    return out


def change(message: dict) -> dict:
    with statefile.locked(path()):
        raw = apply(read(), message)
        statefile.write_json(path(), raw, indent=2)
    return normalized(raw)


async def switched(message: dict) -> dict:
    """`message`, plus the loaded model when it switches sharing on with no model listed:
    the switch alone must lend something, or a friend meets a door that shares nothing."""
    if message.get("on") is not True or "models" in message:
        return message
    if (await asyncio.to_thread(lambda: normalized(read())))["models"]:
        return message
    stem = await loaded_stem()
    return {**message, "models": [stem]} if stem else message


async def toggle() -> bool:
    """Flip `on`, for the header menu's switch; answers the state it left."""
    current = await asyncio.to_thread(lambda: normalized(read())["on"])
    await asyncio.to_thread(change, await switched({"on": not current}))
    return not current


async def loaded_stem() -> str:
    """The loaded GGUF's name without its extension, the form `sharing.json` lists models in;
    "" when none is loaded. The unit reader is models.py's."""
    loaded = await models.loaded_model()
    return Path(loaded).stem if loaded and loaded != models.NONE else ""


async def reach() -> dict:
    """How a friend's box finds this one: the tailnet name `tailscale` gives it, and the door."""
    name = ""
    try:
        process = await asyncio.create_subprocess_exec(
            "tailscale", "status", "--json",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(process.communicate(), timeout=5)
        name = str((json.loads(out).get("Self") or {}).get("DNSName") or "").rstrip(".")
    except (OSError, ValueError, TimeoutError):
        pass
    return {"name": name, "port": int(os.environ.get("HAI_GUEST_PORT") or DEFAULT_PORT)}


async def view(gw) -> dict:
    """Everything the panel and the Trust line show, in one answer."""
    state = await asyncio.to_thread(lambda: normalized(read()))
    usage, usage_error = {}, ""
    try:
        usage = (await sources.guest_usage(gw.config)).get("guests") or {}
    except Exception as exc:  # noqa: BLE001 - hai-context down is "no counts", not a dead panel
        usage_error = f"usage unavailable: {exc}"
    guests = {login: {**entry,
                      "today": (usage.get(login) or {}).get("today") or _EMPTY_COUNTS,
                      "last_30_days": (usage.get(login) or {}).get("last_30_days")
                      or _EMPTY_COUNTS}
              for login, entry in state["guests"].items()}
    return {**state, "guests": guests, "usage_error": usage_error,
            "loaded": await loaded_stem(), "reach": await reach()}


@handles("sharing")
async def on_sharing(gw, connection: ServerConnection, client: _Client, message: dict) -> None:
    gw._background(gw.private_async(connection, "sharing.state", lambda: view(gw)))


@handles("sharing.set", principal=COCKPIT_ONLY)
async def on_sharing_set(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # Opening the box to other people is the owner's act alone: a terminal's child holds the
    # surface token and must never be able to widen who may use the model.
    async def save() -> dict:
        await asyncio.to_thread(change, await switched(message))
        return await view(gw)

    await gw.private_async(connection, "sharing.state", save)
