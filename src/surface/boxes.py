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
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from surface import statefile
from surface.pronis_env import env as read_env

DEFAULT_FILE = "~/.config/pronis/boxes.json"
DEFAULT_KEY_DIR = "~/.config/pronis/credentials"
PREFIX = "box/"
USB_RANGE = ipaddress.ip_network("172.16.0.0/12")
# The rest context gives a box after each request (its `gate.Pace`), written into each box
# found unless the file already names one: at least 5 s, and as long as the box worked, so it
# is busy at most half the time. The Tiiny dropped off USB hot after ~15 min of back-to-back
# requests, twice on 2026-11-12.
REST = {"pause_s": 5, "rest_ratio": 1.0}
# tiiny: the discovery port, answered without a key.
DISCOVERY_PORT = 39218
CONNECT_S, TOTAL_S = 1.5, 3.0
# context's own name shape; a name off disk is checked again before it becomes a path.
NAME_SHAPE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
KEY_SHAPE = re.compile(r"[A-Za-z0-9-]{8,128}")
BASE_NAME = "tiiny"
# tiiny: the documented power-off (dev.tiiny.ai, "Shut down device"); the box wants power
# kept until it is down, so the caller waits for its discovery port to stop answering.
SHUTDOWN_PATH, SHUTDOWN_HOST = "/api/v1/sys/shutdown/", "p8800.api.tiiny"
DOWN_WAIT_S, DOWN_POLL_S = 90.0, 2.0

logger = logging.getLogger(__name__)


def path() -> Path:
    # Read when called, so a test aims it with PRONIS_BOXES_FILE, as context reads it.
    return Path(read_env("PRONIS_BOXES_FILE", DEFAULT_FILE)).expanduser()


def key_path(name: str) -> Path:
    return Path(read_env("PRONIS_BOX_KEY_DIR", DEFAULT_KEY_DIR)).expanduser() / f"box-{name}"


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
                known = _free_name(set(boxes))
                boxes[known] = {"url": url, "serial": box["serial"]}
            for key, value in REST.items():
                boxes[known].setdefault(key, value)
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

    `[{"name", "state": "running" | "idle" | "down", "text"}]`, `models` on a running row: running names the loaded
    chat model (loaded, not necessarily serving: the gateway adds `busy` from `working`), idle is a box up with none loaded, down carries the list's own reason (`listed`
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
            rows.append({"name": name, "state": "running", "text": f"{name}: {', '.join(running)} loaded",
                         "models": running})
        elif up:
            rows.append({"name": name, "state": "idle", "text": f"{name}: no model running"})
        else:
            reason = next((b.get("reason") for b in mine if b.get("reason")), "not answering")
            rows.append({"name": name, "state": "down", "text": f"{name}: {reason}"})
    return rows


def _attached() -> list[tuple[str, str]]:
    """`(name, ip)` of each listed box whose address is a USB peer of this machine."""
    try:
        raw = statefile.read_json(path(), {})
    except ValueError:
        return []
    listed = raw.get("boxes") if isinstance(raw, dict) else None
    if not isinstance(listed, dict):
        return []
    peers = {str(p) for p in _peers()}
    found = []
    for name, entry in listed.items():
        if not (isinstance(name, str) and NAME_SHAPE.fullmatch(name) and isinstance(entry, dict)):
            continue
        host = urlsplit(str(entry.get("url", ""))).hostname
        if host in peers:
            found.append((name, host))
    return found


async def working(transport=None) -> set[str]:
    """Names of the boxes plugged in here that are serving a request right now, from the box's
    own count of requests in flight (any model: chat, image, speech). A box that does not answer
    reads as not working. tiiny: `active_request_count` on each `/api/v1/models/running` instance,
    seen on the box 2026-11-14. `transport` is a test's."""
    targets = await asyncio.to_thread(_attached)
    busy: set[str] = set()
    if not targets:
        return busy
    async with httpx.AsyncClient(transport=transport, timeout=httpx.Timeout(
            TOTAL_S, connect=CONNECT_S), follow_redirects=False, trust_env=False) as client:
        for name, ip in targets:
            try:
                key = key_path(name).read_text(encoding="utf-8").strip()
                got = await client.get(f"http://{ip}/api/v1/models/running",
                                       headers={"authorization": f"Bearer {key}"})
                rows = (got.json().get("instances") or {}).get("running") if got.is_success else None
            except (OSError, httpx.HTTPError, ValueError, AttributeError):
                continue
            if isinstance(rows, list) and any(
                    isinstance(r, dict) and isinstance(r.get("active_request_count"), int)
                    and r["active_request_count"] > 0 for r in rows):
                busy.add(name)
    return busy


async def power_off_attached(transport=None) -> list[str]:
    """Power off every box plugged into this machine, waiting until each is down.

    Only a box on this machine's own USB link is asked, so arming one machine never powers
    off a box plugged into another. Returns the names that accepted. `transport` is a test's."""
    targets = await asyncio.to_thread(_attached)
    accepted: list[str] = []
    if not targets:
        return accepted
    async with httpx.AsyncClient(transport=transport, timeout=httpx.Timeout(
            TOTAL_S, connect=CONNECT_S), follow_redirects=False, trust_env=False) as client:
        for name, ip in targets:
            try:
                key = key_path(name).read_text(encoding="utf-8").strip()
            except OSError:
                logger.warning("box %s: no key, left on", name)
                continue
            try:
                got = await client.post(f"http://{ip}{SHUTDOWN_PATH}", headers={
                    "host": SHUTDOWN_HOST, "authorization": f"Bearer {key}"})
            except httpx.HTTPError as exc:
                logger.warning("box %s: power-off not sent: %s", name, exc)
                continue
            if not got.is_success:
                logger.warning("box %s: power-off answered %s", name, got.status_code)
                continue
            accepted.append(name)
        deadline = time.monotonic() + DOWN_WAIT_S
        waiting = {ip for name, ip in targets if name in accepted}
        while waiting and time.monotonic() < deadline:
            await asyncio.sleep(DOWN_POLL_S)
            for ip in list(waiting):
                if await _ask(client, ipaddress.ip_address(ip)) is None:
                    waiting.discard(ip)
        if waiting:
            logger.warning("boxes still answering after %ss: %s", DOWN_WAIT_S, sorted(waiting))
    return accepted
