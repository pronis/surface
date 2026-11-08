"""The owner's own inference boxes, as hai-context's box lane reads them (its boxes.py).

`boxes.json` is `{"boxes": {"<name>": {"url": "http://<usb address>", ...}}}`; hai-context
skips any entry it would not trust, so this side only names what the file lists. Each box's
key is `credentials/box-<name>`, beside the llama key.

Plugging a box in needs no typing but its key: `discover` finds the box on the USB link and
`refresh` writes it into `boxes.json`. tiiny: everything this module assumes of the box (a
/30 inside 172.16.0.0/12 with the box on the other usable address, `GET :39218/device.json`
answering `serial_number` without a key) is read from third-party client source, not from a
unit.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import re
import subprocess
import tempfile
from pathlib import Path

import httpx

from hai_surface import statefile

DEFAULT_FILE = "~/.config/hai/boxes.json"
DEFAULT_KEY_DIR = "~/.config/hai/credentials"
PREFIX = "box/"
USB_RANGE = ipaddress.ip_network("172.16.0.0/12")
# tiiny: the discovery port, answered without a key.
DISCOVERY_PORT = 39218
CONNECT_S, TOTAL_S = 1.5, 3.0
# hai-context's own name shape; a name off disk is checked again before it becomes a path.
NAME_SHAPE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
KEY_SHAPE = re.compile(r"[A-Za-z0-9-]{8,128}")
BASE_NAME = "tiiny"

logger = logging.getLogger(__name__)


def path() -> Path:
    # Read when called, so a test aims it with HAI_BOXES_FILE, as hai-context reads it.
    return Path(os.environ.get("HAI_BOXES_FILE", DEFAULT_FILE)).expanduser()


def key_path(name: str) -> Path:
    return Path(os.environ.get("HAI_BOX_KEY_DIR", DEFAULT_KEY_DIR)).expanduser() / f"box-{name}"


def names() -> list[str]:
    """The boxes `boxes.json` lists, in its order; none when it is absent or unreadable."""
    try:
        raw = statefile.read_json(path(), {})
    except ValueError:
        return []
    listed = raw.get("boxes") if isinstance(raw, dict) else None
    return [name for name in listed if isinstance(name, str)] if isinstance(listed, dict) else []


def _peers() -> list[ipaddress.IPv4Address]:
    """The other usable host of every /30 inside the USB range this box holds an address in."""
    try:
        out = subprocess.run(["ip", "-j", "-4", "addr", "show"], capture_output=True,
                             text=True, timeout=5, check=True).stdout
        rows = json.loads(out)
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    peers = []
    for row in rows if isinstance(rows, list) else []:
        infos = row.get("addr_info") if isinstance(row, dict) else None
        for addr in infos if isinstance(infos, list) else []:
            try:
                mine = ipaddress.ip_address(addr.get("local"))
                prefix = addr.get("prefixlen")
            except (ValueError, AttributeError):
                continue
            if prefix != 30 or mine not in USB_RANGE:
                continue
            hosts = list(ipaddress.ip_network(f"{mine}/30", strict=False).hosts())
            peers += [h for h in hosts if h != mine]
    return peers


async def _ask(client, peer: ipaddress.IPv4Address) -> dict | None:
    # The only fetch in this module: never an address outside the USB range.
    if peer not in USB_RANGE:
        raise ValueError(f"{peer} is outside {USB_RANGE}")
    try:
        got = await client.get(f"http://{peer}:{DISCOVERY_PORT}/device.json")
        body = got.json()
    except (httpx.HTTPError, ValueError):
        return None
    serial = body.get("serial_number") if isinstance(body, dict) else None
    return {"ip": str(peer), "serial": serial} if isinstance(serial, str) and serial else None


async def discover(transport=None) -> list[dict]:
    """The boxes answering on this machine's USB links: `[{"ip", "serial"}]`.

    `transport` is for a test's stand-in network."""
    peers = await asyncio.to_thread(_peers)
    if not peers:
        return []
    async with httpx.AsyncClient(transport=transport, timeout=httpx.Timeout(
            TOTAL_S, connect=CONNECT_S), follow_redirects=False, trust_env=False) as client:
        found = await asyncio.gather(*(_ask(client, p) for p in peers))
    return [f for f in found if f]


def _free_name(taken: set[str]) -> str:
    name, n = BASE_NAME, 1
    while name in taken:
        n += 1
        name = f"{BASE_NAME}-{n}"
    return name


async def refresh() -> None:
    """Put the plugged-in boxes into `boxes.json`: a known serial gets its address rewritten
    (the /30 can differ between plugs), a new one a name. A box not found stays listed.
    Finding a box is a convenience: a failure is logged, never raised into the menu or card."""
    try:
        found = await discover()
        if found:
            await asyncio.to_thread(_merge, found)
    except (OSError, ValueError, httpx.HTTPError) as exc:
        logger.warning("box discovery failed: %s", exc)


def _merge(found: list[dict]) -> None:
    with statefile.locked(path()):
        try:
            raw = statefile.read_json(path(), {})
        except ValueError as exc:
            logger.warning("boxes.json left alone: %s", exc)
            return
        if not isinstance(raw, dict) or not isinstance(raw.get("boxes", {}), dict):
            logger.warning("boxes.json left alone: not the shape this reads")
            return
        boxes = raw.setdefault("boxes", {})
        before = json.dumps(raw, sort_keys=True)
        for box in found:
            url = f"http://{box['ip']}"
            known = next((n for n, e in boxes.items()
                          if isinstance(e, dict) and e.get("serial") == box["serial"]), None)
            if known:
                boxes[known]["url"] = url
            else:
                boxes[_free_name(set(boxes))] = {"url": url, "serial": box["serial"]}
        if json.dumps(raw, sort_keys=True) != before:
            statefile.write_json(path(), raw, indent=2)


def save_key(name: str, key: str) -> None:
    """Store a box's API key where hai-context reads it, readable by the owner alone."""
    if not isinstance(name, str) or not NAME_SHAPE.fullmatch(name) or name not in names():
        raise ValueError(f"No box called {name!r} is listed; plug the box in and try again.")
    key = key.strip() if isinstance(key, str) else ""
    if not KEY_SHAPE.fullmatch(key):
        raise ValueError("That does not look like an API key: copy it whole from "
                         "what `tiiny auth key` prints.")
    target = key_path(name)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.")  # 0600 from creation
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(key)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def state() -> list[dict]:
    """Each listed box and whether its key is stored; never the key."""
    try:
        raw = statefile.read_json(path(), {})
    except ValueError:
        return []
    listed = raw.get("boxes") if isinstance(raw, dict) else None
    out = []
    for name, entry in (listed.items() if isinstance(listed, dict) else []):
        if not isinstance(name, str) or not isinstance(entry, dict):
            continue
        try:
            keyed = key_path(name).stat().st_size > 0
        except OSError:
            keyed = False
        out.append({"name": name, "url": entry.get("url"), "keyed": keyed})
    return out


def summary(listed: list[dict] | None) -> list[dict]:
    """The header dot's view of each configured box, from hai-context's list (sources.shared_models).

    `[{"name", "state": "running" | "idle" | "down", "text"}]`: running names the loaded
    chat model, idle is a box up with none loaded, down carries the list's own reason (`listed`
    None: hai-context itself did not answer). No box configured, no rows.
    """
    rows = []
    for name in names():
        mine = [m["hai_box"] for m in listed or [] if isinstance(m.get("hai_box"), dict)
                and m["hai_box"].get("box") == name]
        up = [b for b in mine if b.get("available")]
        running = [m["id"].removeprefix(f"{PREFIX}{name}/") for m in listed or []
                   if isinstance(m.get("hai_box"), dict) and m["hai_box"].get("box") == name
                   and m["hai_box"].get("loaded")]
        if running:
            rows.append({"name": name, "state": "running", "text": f"{name}: {', '.join(running)} running"})
        elif up:
            rows.append({"name": name, "state": "idle", "text": f"{name}: no model running"})
        else:
            reason = next((b.get("reason") for b in mine if b.get("reason")), "not answering")
            rows.append({"name": name, "state": "down", "text": f"{name}: {reason}"})
    return rows
