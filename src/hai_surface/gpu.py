"""The NVIDIA card as the cockpit's GPU dot shows it, read without touching the card.

Everything here is sysfs, `/proc` and, only while the local model is running, llama-server's
own port. Never NVML, `nvidia-smi` or anything that opens `/dev/nvidia*`: opening it wakes a
suspended card, and the dot exists to show what keeps the card awake (gpu-quiet plan,
chunk 5). Never the socket-activated proxy port (:18703) either: a request there starts the
server and loads the model.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

#: Interpreters whose own name says nothing; the script they run does.
_INTERPRETERS = ("python", "node", "sh", "bash", "zsh")
_DRM_NODE = re.compile(r"(card|renderD)\d+")


def backend_port() -> int:
    """llama-server's own port (`LLAMA_BACKEND_PORT` in hai-llama-server.service), read per call."""
    return int(os.environ.get("LLAMA_BACKEND_PORT", "18713"))


def card(sysfs: str | Path = "/sys") -> tuple[str, Path | None]:
    """`(runtime_status, device)`: "absent" with no NVIDIA device bound to the driver."""
    for dev in sorted(Path(sysfs, "bus/pci/drivers/nvidia").glob("0000:*")):
        try:
            return (dev / "power/runtime_status").read_text().strip(), dev
        except OSError:
            return "unknown", dev
    return "absent", None


def _device_nodes(dev: Path, sysfs: str | Path) -> set[str]:
    """`/dev/dri/<node>` paths that belong to this PCI device."""
    want = dev.resolve()
    nodes = set()
    for entry in Path(sysfs, "class/drm").iterdir() if Path(sysfs, "class/drm").is_dir() else ():
        if _DRM_NODE.fullmatch(entry.name) and (entry / "device").resolve() == want:
            nodes.add(f"/dev/dri/{entry.name}")
    return nodes


def _short_name(comm: str, args: list[str]) -> str:
    name = comm
    if comm.startswith(_INTERPRETERS):
        script = next((a for a in args[1:] if not a.startswith("-")), None)
        if script:
            name = re.sub(r"\.py$", "", Path(script).name)
    if "--speak" in args:
        name += " --speak"
    return name


def holders(dev: Path | None, proc: str | Path = "/proc", sysfs: str | Path = "/sys") -> list[dict]:
    """Processes with the card's device nodes open, by pid. A pid that exits mid-scan, or
    belongs to someone else, is skipped."""
    if dev is None:
        return []
    drm = _device_nodes(dev, sysfs)
    found = []
    for entry in Path(proc).iterdir():
        if not entry.name.isdigit():
            continue
        try:
            targets = [os.readlink(fd) for fd in (entry / "fd").iterdir() if fd.is_symlink()]
            if not any("/dev/nvidia" in t or t in drm for t in targets):
                continue
            comm = (entry / "comm").read_text().strip()
            args = (entry / "cmdline").read_bytes().decode(errors="replace").split("\0")
        except (PermissionError, FileNotFoundError, ProcessLookupError):
            continue
        name = _short_name(comm, [a for a in args if a])
        kind = ("model" if comm.startswith("llama-server")
                else "voice" if name.startswith("hai_voice") else "other")
        label = f"{name} (local model)" if kind == "model" else name
        found.append({"pid": int(entry.name), "name": label, "kind": kind})
    return sorted(found, key=lambda h: h["pid"])


def backend_key() -> str:
    """The key llama-server asks of every caller but /health (hai-os machine/boot/llama-key.sh),
    or "" where none is minted. Read per call, like the port."""
    path = Path(os.environ.get("HAI_LLAMA_KEY_FILE", "~/.config/hai/credentials/llama"))
    try:
        return path.expanduser().read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""


def _get(port: int, path: str, timeout: float) -> object:
    key = backend_key()
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", headers={"Authorization": f"Bearer {key}"} if key else {}
    )
    with urllib.request.urlopen(request, timeout=timeout) as res:  # noqa: S310 - loopback http
        return json.load(res)


def model_busy(unit_active: bool, port: int | None = None, timeout: float = 0.5,
               get=_get) -> bool:
    """Is llama-server generating? Nothing is asked while its unit is stopped.

    `/props` first: it answers during sleep, but `/slots` would load the model back (and
    wake the card), so a sleeping server is idle without being asked.
    """
    if not unit_active:
        return False
    port = port or backend_port()
    try:
        props = get(port, "/props", timeout)
        if not isinstance(props, dict) or props.get("is_sleeping"):
            return False
        slots = get(port, "/slots", timeout)
    except (OSError, ValueError, urllib.error.URLError):
        return False
    return isinstance(slots, list) and any(s.get("is_processing") for s in slots)


class Watch:
    """One reading of the card per `read()`, remembering when it turned on."""

    def __init__(self) -> None:
        self._since: float | None = None

    def read(self, now: float, unit_active: bool,
             sysfs: str | Path = "/sys", proc: str | Path = "/proc") -> dict:
        state, dev = card(sysfs)
        if state != "active":
            self._since = None
        elif self._since is None:
            self._since = now
        held = holders(dev, proc, sysfs) if state == "active" else []
        return {
            "type": "gpu.state",
            "card": state,
            "since": self._since,
            "busy": state == "active" and model_busy(unit_active),
            "holders": held,
        }
