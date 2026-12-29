"""Lending the loaded model to friends: the switch, the policy, the guest list and their use.
A box of the owner's own plugged in by USB (boxes.py) is lent the same way, as another local
model: `sharing.json` `boxes` names the boxes whose running model the guest door offers.

`~/.config/pronis/sharing.json` (`PRONIS_SHARING_FILE`) is context's switchboard, read on every
guest request. This module is the only writer a person reaches: the Sharing panel and the
header menu's toggle both go through `change`. The counts come from context's
`GET /v1/guests/usage`; nothing here keeps a second copy of them.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from websockets.asyncio.server import ServerConnection

from surface import boxes, models, sources, statefile, web_door
from surface.handlers import COCKPIT_ONLY, handles
from surface.handlers import setup as setup_handler
from surface.pronis_env import env as read_env

if TYPE_CHECKING:
    from surface.gateway import _Client

logger = logging.getLogger(__name__)

DEFAULT_FILE = "~/.config/pronis/sharing.json"
#: context's guest door (RULES.md): the port a friend's box is told to use.
DEFAULT_PORT = 18710
POLICIES = ("finish", "stop")
#: How a friend waits behind the owner (context gate.py): never ahead, or after N of the
#: owner's requests.
PRIORITIES = ("strict", "turns")
#: Whom the owner's scheduled jobs give way to (context gate.py): everyone, only the owner's
#: own requests, or nobody.
BACKGROUND_YIELDS = ("everyone", "owner", "nobody")
#: How a background job waits while the owner uses the model (context gate.py): in the gaps
#: between his requests (`turns`), or until he has been quiet for a while (`absolute`).
BACKGROUND_WAITS = ("turns", "absolute")
#: How far a talk that read the owner's notes or calendar may go (gateway `_leaves_box`,
#: context's card): the owner's own boxes, which are him, or friends' boxes too, with no
#: card. Never a cloud model.
PRIVATE_TALKS = ("yours", "friends")
#: A Tailscale login as context lowercases it, or the Google email a friend signs in with on
#: the browser site (web_door.py); both are a name@host. No whitespace or slash keeps one from
#: being read as anything but a name; the real check is that the tailnet says it.
_LOGIN = re.compile(r"^[^\s/\\]{1,254}$")
#: A daily cap is a count of tokens; this is far past any real day and keeps an int sane.
MAX_DAILY_TOKENS = 10**10
#: The door's limits, each a `sharing.json` key context reads with this default when it is
#: absent or malformed (guests.py DEFAULT_*), and the highest the panel lets the owner set.
LIMITS = {
    "max_tokens": (4096, 1_000_000),
    "max_body_bytes": (4 * 1024 * 1024, 256 * 1024 * 1024),
    "requests_per_login": (1, 64),
    "guest_turn_after": (3, 1000),
    "queue_wait_s": (4 * 3600, 86_400),
}
#: A linked device's id as context mints it; checked before anything is forwarded.
_DEVICE_ID = re.compile(r"^[0-9a-f]{12}$")
_EMPTY_COUNTS = {"prompt_tokens": 0, "completion_tokens": 0, "requests": 0, "searches": 0}
#: The friends' boxes this one uses, context's `remotes.json` (its remotes.py reads it).
DEFAULT_REMOTES_FILE = "~/.config/pronis/remotes.json"
#: context's rules for an entry (remotes.py NAME, TAILNET_HOST): one it would skip is
#: refused here, so the panel never lists a box the menu can never show.
_REMOTE_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
_TAILNET_HOST = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)*\.ts\.net$")


def path() -> Path:
    # Read when called, so a test aims it with PRONIS_SHARING_FILE.
    return Path(read_env("PRONIS_SHARING_FILE", DEFAULT_FILE)).expanduser()


def remotes_path() -> Path:
    return Path(read_env("PRONIS_REMOTES_FILE", DEFAULT_REMOTES_FILE)).expanduser()


def read(file: Path | None = None) -> dict:
    """The file as it is, or the safe default when there is none. A file that is there and
    unreadable raises: saving over it would erase guests the owner added."""
    file = file or path()
    try:
        raw = statefile.read_json(file, {})
    except ValueError as exc:
        raise ValueError(f"{file.name} is not valid JSON; fix or delete it ({exc})") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"{file.name} is not a settings object; fix or delete it")
    return raw


def remotes(raw: dict) -> dict[str, str]:
    """name -> URL of each friend's box in a `remotes.json`, as the panel lists them."""
    listed = raw.get("remotes")
    return {str(name): str(entry["url"]) for name, entry in listed.items()
            if isinstance(entry, dict) and isinstance(entry.get("url"), str)
            } if isinstance(listed, dict) else {}


def tailnet_url(raw: str) -> str:
    """The address a friend's panel prints, rebuilt from its host and port: https, a tailnet
    node, the door's port when none is given. Anything else raises."""
    text = raw.strip()
    try:
        parts = urlsplit(text if "://" in text else f"https://{text}")
        port = parts.port or DEFAULT_PORT
    except ValueError as exc:
        raise ValueError(f"not an address: {exc}") from exc
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or parts.username or parts.password \
            or not _TAILNET_HOST.match(host) or parts.path not in ("", "/") \
            or parts.query or parts.fragment:
        raise ValueError("a friend's box is its tailnet address, such as "
                         f"https://their-box.example.ts.net:{DEFAULT_PORT}")
    return f"https://{host}:{port}"


def apply_remote(raw: dict, message: dict) -> dict:
    """`raw` (a `remotes.json`) with `add_remote` (+ `url`) or `remove_remote` applied; other
    keys, and other fields of an entry, stay as they are."""
    out = dict(raw)
    listed = dict(out["remotes"]) if isinstance(out.get("remotes"), dict) else {}
    if "add_remote" in message:
        name = str(message["add_remote"] or "").strip().lower()
        if not _REMOTE_NAME.match(name):
            raise ValueError("a friend's box needs a short name: lowercase letters, digits "
                             "and dashes, up to 32")
        entry = listed.get(name)
        listed[name] = {**(entry if isinstance(entry, dict) else {}),
                        "url": tailnet_url(str(message.get("url") or ""))}
    if "remove_remote" in message:
        listed.pop(str(message["remove_remote"] or "").strip().lower(), None)
    out["remotes"] = listed
    return out


def change_remotes(message: dict) -> None:
    with statefile.locked(remotes_path()):
        statefile.write_json(remotes_path(), apply_remote(read(remotes_path()), message),
                             indent=2)


def normalized(raw: dict) -> dict:
    """The fields the panel shows, whatever else the file holds; a limit context would
    not take reads as the default it falls back to."""
    guests = raw.get("guests")
    kept = {}
    if isinstance(guests, dict):
        for login, entry in guests.items():
            if not isinstance(entry, dict) or "daily_tokens" not in entry:
                continue
            cap = entry["daily_tokens"]
            # An explicit null is no daily cap, as context reads it; anything else malformed is absent.
            if cap is None or _whole(cap):
                kept[str(login)] = {"daily_tokens": cap}
                if entry.get("pick_models") is True:
                    kept[str(login)]["pick_models"] = True
                if entry.get("videos") is True:
                    kept[str(login)]["videos"] = True
    listed, lent = raw.get("models"), raw.get("boxes")
    return {
        "on": raw.get("on") is True,
        "policy": "stop" if raw.get("policy") == "stop" else "finish",
        "priority": "turns" if raw.get("priority") == "turns" else "strict",
        "background_yield": raw["background_yield"]
        if raw.get("background_yield") in BACKGROUND_YIELDS else "everyone",
        "background_wait": "absolute" if raw.get("background_wait") == "absolute" else "turns",
        "owner_first": raw.get("owner_first") is True,
        "owner_swap": raw.get("owner_swap") is not False,
        "private_talks": raw["private_talks"]
        if raw.get("private_talks") in PRIVATE_TALKS else "yours",
        "models": [m for m in listed if isinstance(m, str)] if isinstance(listed, list) else [],
        "boxes": [b for b in lent if isinstance(b, str)] if isinstance(lent, list) else [],
        "guests": kept,
        **{key: raw[key] if _whole(raw.get(key)) else default
           for key, (default, _) in LIMITS.items()},
    }


def _whole(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _cap(message: dict) -> int | None:
    """The daily cap a message sets; an explicit null is no cap, a missing one is refused."""
    value = message.get("daily_tokens", False)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= MAX_DAILY_TOKENS:
        raise ValueError(f"a daily cap is a whole number of tokens from 1 to {MAX_DAILY_TOKENS}, "
                         "or null for none")
    return value


def apply(raw: dict, message: dict) -> dict:
    """`raw` with one change from the panel applied: `on`, `policy`, `priority`, `background_yield`, `background_wait`, `private_talks`, `owner_first`, `owner_swap`, `models`, `boxes`, `add_guest`
    (`login` + `daily_tokens`, which also changes a cap; null is no daily cap), `guest` + `pick_models` (true
    lets that friend pick any model on a lent box; false removes the key), `guest` + `videos` (the same for
    making videos), `remove_guest` or any of `LIMITS`.
    Keys this build does not know stay exactly where they are, in the file and inside a
    guest's entry."""
    out = dict(raw)
    if "on" in message:
        if not isinstance(message["on"], bool):
            raise ValueError("on is true or false")
        out["on"] = message["on"]
    if "policy" in message:
        if message["policy"] not in POLICIES:
            raise ValueError(f"policy is one of {', '.join(POLICIES)}")
        out["policy"] = message["policy"]
    if "priority" in message:
        if message["priority"] not in PRIORITIES:
            raise ValueError(f"priority is one of {', '.join(PRIORITIES)}")
        out["priority"] = message["priority"]
    if "background_yield" in message:
        if message["background_yield"] not in BACKGROUND_YIELDS:
            raise ValueError(f"background_yield is one of {', '.join(BACKGROUND_YIELDS)}")
        out["background_yield"] = message["background_yield"]
    if "background_wait" in message:
        if message["background_wait"] not in BACKGROUND_WAITS:
            raise ValueError(f"background_wait is one of {', '.join(BACKGROUND_WAITS)}")
        out["background_wait"] = message["background_wait"]
    if "owner_first" in message:
        if not isinstance(message["owner_first"], bool):
            raise ValueError("owner_first is true or false")
        out["owner_first"] = message["owner_first"]
    if "owner_swap" in message:
        if not isinstance(message["owner_swap"], bool):
            raise ValueError("owner_swap is true or false")
        out["owner_swap"] = message["owner_swap"]
    if "private_talks" in message:
        if message["private_talks"] not in PRIVATE_TALKS:
            raise ValueError(f"private_talks is one of {', '.join(PRIVATE_TALKS)}")
        out["private_talks"] = message["private_talks"]
    if "models" in message:
        listed = message["models"]
        if not isinstance(listed, list) or not all(
                isinstance(m, str) and m and "/" not in m for m in listed):
            raise ValueError("models is a list of GGUF names")
        out["models"] = list(dict.fromkeys(listed))
    if "boxes" in message:
        lent = message["boxes"]
        if not isinstance(lent, list) or not all(
                isinstance(b, str) and _REMOTE_NAME.match(b) for b in lent):
            raise ValueError("boxes is a list of box names, as boxes.json lists them")
        out["boxes"] = list(dict.fromkeys(lent))
    for key, (_, highest) in LIMITS.items():
        if key in message:
            if not _whole(message[key]) or message[key] > highest:
                raise ValueError(f"{key} is a whole number from 1 to {highest}")
            out[key] = message[key]
    guests = dict(out["guests"]) if isinstance(out.get("guests"), dict) else {}
    if "add_guest" in message:
        login = str(message["add_guest"] or "").strip().lower()
        if not _LOGIN.match(login):
            raise ValueError("a friend is a Tailscale login or the Google email they sign in "
                             "with in a browser, such as name@example.com")
        entry = guests.get(login)
        guests[login] = {**(entry if isinstance(entry, dict) else {}),
                         "daily_tokens": _cap(message)}
    if "pick_models" in message:
        login = str(message.get("guest") or "").strip().lower()
        if not isinstance(message["pick_models"], bool):
            raise ValueError("pick_models is true or false")
        if not isinstance(guests.get(login), dict):
            raise ValueError("pick_models is set on a friend already listed")
        entry = {k: v for k, v in guests[login].items() if k != "pick_models"}
        guests[login] = {**entry, "pick_models": True} if message["pick_models"] else entry
    if "videos" in message:
        login = str(message.get("guest") or "").strip().lower()
        if not isinstance(message["videos"], bool):
            raise ValueError("videos is true or false")
        if not isinstance(guests.get(login), dict):
            raise ValueError("videos is set on a friend already listed")
        entry = {k: v for k, v in guests[login].items() if k != "videos"}
        guests[login] = {**entry, "videos": True} if message["videos"] else entry
    if "remove_guest" in message:
        guests.pop(str(message["remove_guest"] or "").strip().lower(), None)
    if "add_guest" in message or "remove_guest" in message or "pick_models" in message \
            or "videos" in message:
        out["guests"] = guests
    return out


def change(message: dict) -> dict:
    with statefile.locked(path()):
        raw = apply(read(), message)
        statefile.write_json(path(), raw, indent=2)
    return normalized(raw)


async def switched(message: dict) -> dict:
    """`message`, plus every box of the owner's own when it switches sharing on with no box
    listed, and the loaded model only when no box is lent either: the switch alone must lend
    something, or a friend meets a door that shares nothing."""
    if message.get("on") is not True:
        return message
    state = await asyncio.to_thread(lambda: normalized(read()))
    out = dict(message)
    if "boxes" not in message and not state["boxes"]:
        if own := await asyncio.to_thread(boxes.names):
            out["boxes"] = own
    # The laptop model only when no box is lent: an emptied list beside a lent box is the
    # owner's choice to keep the laptop model off the door, not a gap to fill.
    lent = out.get("boxes", state["boxes"])
    if "models" not in message and not state["models"] and not lent and (stem := await loaded_stem()):
        out["models"] = [stem]
    return out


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


async def tailscale(*args: str) -> dict:
    """One `tailscale` command's JSON; a RuntimeError names why it could not be read."""
    try:
        process = await asyncio.create_subprocess_exec(
            "tailscale", *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(process.communicate(), timeout=5)
        if process.returncode:
            raise RuntimeError(f"tailscale {args[0]} exited {process.returncode}")
        return json.loads(out)
    except (OSError, ValueError, TimeoutError) as exc:
        raise RuntimeError(f"tailscale {args[0]}: {exc or type(exc).__name__}") from exc


def door_port() -> int:
    return int(read_env("PRONIS_GUEST_PORT") or DEFAULT_PORT)


def reach(status: dict | None) -> dict:
    """How a friend's box finds this one: the tailnet name `tailscale` gives it, and the door."""
    name = str(((status or {}).get("Self") or {}).get("DNSName") or "").rstrip(".")
    return {"name": name, "port": door_port()}


def _networks(items) -> list:
    return [ipaddress.ip_network(i, strict=False) for i in items if i != "*"]


def admitted(status: dict, netmap: dict, logins, port: int) -> dict[str, str]:
    """Per login: "admitted" when a rule lets one of their devices reach `port` over tcp,
    "blocked" when they have devices but no rule does, "unseen" when no device is theirs.
    The netmap's filter governs traffic into this box, which is the door's direction."""
    users = {str(k): str((v or {}).get("LoginName") or "").lower()
             for k, v in (status.get("User") or {}).items()}
    devices: dict[str, list] = {}
    for peer in (status.get("Peer") or {}).values():
        owner = users.get(str(peer.get("UserID")))
        if owner:
            devices.setdefault(owner, []).extend(
                ipaddress.ip_address(ip) for ip in peer.get("TailscaleIPs") or [])
    rules = []
    for rule in netmap.get("PacketFilter") or []:
        if rule.get("IPProto") and 6 not in rule["IPProto"]:
            continue
        # shortcut: a Dst's Net is not matched to this box's addresses, the filter is its own
        if not any(((d.get("Ports") or {}).get("First", 0) <= port
                    <= (d.get("Ports") or {}).get("Last", 65535)) for d in rule.get("Dsts") or []):
            continue
        rules.append(("*" in (rule.get("Srcs") or []), _networks(rule.get("Srcs") or [])))
    out = {}
    for login in logins:
        ips = devices.get(login.lower())
        out[login] = "unseen" if not ips else "admitted" if any(
            everyone or any(ip in net for net in nets for ip in ips)
            for everyone, nets in rules) else "blocked"
    return out


async def view(gw) -> dict:
    """Everything the panel and the Trust line show, in one answer."""
    state = await asyncio.to_thread(lambda: normalized(read()))
    usage, usage_error = {}, ""
    try:
        usage = (await sources.guest_usage(gw.config)).get("guests") or {}
    except Exception as exc:  # noqa: BLE001 - context down is "no counts", not a dead panel
        usage_error = f"usage unavailable: {exc}"
    queue, queue_error = None, ""
    try:
        queue = await sources.guest_queue(gw.config)
    except Exception as exc:  # noqa: BLE001 - same as the counts: a line says so, the panel stays up
        queue_error = f"queue unavailable: {exc}"
    guests = {login: {**entry,
                      "today": (usage.get(login) or {}).get("today") or _EMPTY_COUNTS,
                      "last_30_days": (usage.get(login) or {}).get("last_30_days")
                      or _EMPTY_COUNTS}
              for login, entry in state["guests"].items()}
    used, remotes_error = {}, ""
    try:
        used = await asyncio.to_thread(lambda: remotes(read(remotes_path())))
    except ValueError as exc:  # shown, never saved over: the add path refuses it the same way
        remotes_error = str(exc)
    devices, devices_available, devices_error = [], True, ""
    try:
        listed = await sources.guest_devices(gw.config)
        devices_available = listed is not None
        devices = listed or []
    except Exception as exc:  # noqa: BLE001 - same as the counts: the panel says so and stays up
        logger.info("linked devices unavailable: %s", exc)
        devices_error = "devices: not available now"
    status, tailnet_error = None, ""
    try:
        status = await tailscale("status", "--json")
        verdicts = admitted(status, await tailscale("debug", "netmap"), guests, door_port())
        guests = {login: {**entry, "tailnet": verdicts[login]} for login, entry in guests.items()}
    except (RuntimeError, ValueError) as exc:  # a range Src parses as neither: line lost, panel up
        tailnet_error = f"tailnet: could not be read ({exc})"
    return {**state, "guests": guests, "usage_error": usage_error,
            "queue": queue, "queue_error": queue_error,
            "tailnet_error": tailnet_error, "devices": devices,
            "devices_available": devices_available, "devices_error": devices_error,
            "remotes": used, "remotes_error": remotes_error,
            "loaded": await loaded_stem(), "own_boxes": await asyncio.to_thread(boxes.names),
            "reach": reach(status), "web": await _web()}


async def _web() -> dict:
    """The browser-site row, with `setup` saying whether install.sh applies a saved change by itself."""
    web = await web_door.view()
    return {**web, "setup": (await setup_handler.apply_web(web)).get("setup", "")}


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
        if "web" in message:
            try:
                web = message["web"] if isinstance(message["web"], dict) else {}
                await asyncio.to_thread(web_door.change, web)
            except ValueError as exc:  # said on the row that was pressed, not the panel's foot
                return {**await view(gw), "web_error": str(exc)}
            # Only this answer empties the panel's fields; the minute's re-ask never does.
            return {**await view(gw), "web_saved": "domain" in web}
        elif "add_remote" in message or "remove_remote" in message:
            await asyncio.to_thread(change_remotes, message)
        else:
            await asyncio.to_thread(change, await switched(message))
        return await view(gw)

    await gw.private_async(connection, "sharing.state", save)


@handles("sharing.device.revoke", principal=COCKPIT_ONLY)
async def on_sharing_device_revoke(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    """Sign one friend's linked app device out. The id is checked here; a refusal is said on the
    row that was pressed (`device_error` + `device_id`), beside the state read back."""
    async def revoke() -> dict:
        device_id = message.get("id")
        if not isinstance(device_id, str) or not _DEVICE_ID.fullmatch(device_id):
            return {**await view(gw), "device_error": "not a device id", "device_id": device_id}
        try:
            await sources.revoke_guest_device(gw.config, device_id)
        except Exception as exc:  # noqa: BLE001 - said on the row, the panel stays up
            return {**await view(gw), "device_id": device_id,
                    "device_error": f"could not sign it out: {exc}"}
        return await view(gw)

    await gw.private_async(connection, "sharing.state", revoke)
