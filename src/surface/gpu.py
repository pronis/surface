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
import sqlite3
import urllib.error
import urllib.request
from pathlib import Path

from surface.pronis_env import env as read_env

#: Interpreters whose own name says nothing; the script they run does.
_INTERPRETERS = ("python", "node", "sh", "bash", "zsh")
_DRM_NODE = re.compile(r"(card|renderD)\d+")


def backend_port() -> int:
    """llama-server's own port (`LLAMA_BACKEND_PORT` in pronis-llama-server.service), read per call."""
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


def _runs_module_voice(comm: str, args: list[str]) -> bool:
    """An interpreter started as `-m voice` (the module named exactly that, `--speak` child included):
    a program whose name merely starts with "voice" is not ours."""
    if not comm.startswith(_INTERPRETERS) or "-m" not in args:
        return False
    return args[args.index("-m") + 1:][:1] == ["voice"]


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
                else "voice" if _runs_module_voice(comm, args) else "other")
        label = f"{name} (local model)" if kind == "model" else name
        found.append({"pid": int(entry.name), "name": label, "kind": kind})
    return sorted(found, key=lambda h: h["pid"])


def backend_key() -> str:
    """The key llama-server asks of every caller but /health (the composition's machine/boot/llama-key.sh),
    or "" where none is minted. Read per call, like the port."""
    path = Path(read_env("PRONIS_LLAMA_KEY_FILE", "~/.config/pronis/credentials/llama"))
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


#: Ports a model caller connects to without going through context: the backend proxy
#: and the embedder (the composition's SYSTEM.md). Watching them never sends anything to either.
_MODEL_PORTS = (18703, 18706)
# The ledger keeps the headers each exchange arrived with, so a row written before the rename
# still says `x-hai-task`: this reads both for as long as such rows are kept, F7b or not.
_LEDGER_RECENT = """
SELECT DISTINCT coalesce(json_extract(request_headers, '$."x-pronis-task"'), json_extract(request_headers, '$."x-hai-task"'), principal, '?')
FROM exchanges WHERE id > (SELECT max(id) - 20 FROM exchanges)
AND upstream LIKE 'http://127.0.0.1:%'
AND coalesce(finished_at, started_at) > strftime('%Y-%m-%dT%H:%M:%S', 'now', '-100 seconds')
"""


def _ledger_tasks(path: Path) -> set[str]:
    """Who asked the local model in the last 100 s, from context's exchange ledger: the
    `x-pronis-task` a caller sent (morning, research, a scheduler job's id), else its principal.
    The last 20 rows bound the scan: the ledger holds every exchange ever recorded."""
    try:
        with sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=0.5) as db:
            return {row[0] for row in db.execute(_LEDGER_RECENT)}
    except sqlite3.Error:
        return set()


def _unit_name(pid: str, proc: Path) -> str:
    """A scheduler job by its id, a unit of the composition by its name, anything else by its command."""
    entry = proc / pid
    environ = (entry / "environ").read_bytes().split(b"\0")
    job = next((e.partition(b"=")[2].decode() for e in environ
                if e.startswith((b"PRONIS_RUNNER_JOB=",))), "")
    if job:
        return job
    unit = (entry / "cgroup").read_text().strip().splitlines()[-1].rsplit("/", 1)[-1]
    # context's own work: it counts a request's tokens on the backend before the exchange
    # is recorded, and that count is what wakes a sleeping backend (~40 s of load, 2026-10-27).
    if unit == "pronis-context.service":
        return "context"
    if unit.startswith("pronis-") and unit.endswith(".service"):
        return unit[len("pronis-"):-8]
    return (entry / "comm").read_text().strip()


def _socket_callers(proc: Path) -> set[str]:
    """Processes with a connection open to a model port that skips context's ledger."""
    inodes = set()
    for table in ("tcp", "tcp6"):
        try:
            rows = (proc / "net" / table).read_text().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            f = row.split()
            if f[3] == "01" and int(f[2].rsplit(":", 1)[1], 16) in _MODEL_PORTS:  # established
                inodes.add(f"socket:[{f[9]}]")
    names = set()
    if not inodes:
        return names
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            if any(os.readlink(fd) in inodes for fd in (entry / "fd").iterdir()):
                names.add(_unit_name(entry.name, proc))
        except (PermissionError, FileNotFoundError, ProcessLookupError, IndexError):
            continue
    return names


def callers(proc: str | Path = "/proc", ledger: str | Path | None = None) -> list[str]:
    """Who is asking the local model right now: what keeps llama-server, and so the card, up.
    llama-server holding the card says nothing about why it is up."""
    ledger = ledger or read_env(
        "PRONIS_CONTEXT_DB", "~/.local/share/pronis/context/transcripts.sqlite3")
    return sorted(_ledger_tasks(Path(ledger).expanduser()) | _socket_callers(Path(proc)))


class Watch:
    """One reading of the card per `read()`, remembering when it turned on and who last asked
    the model: the backend idles out 90 s after its last request, so the last caller seen
    stays named until the model lets go of the card."""

    def __init__(self) -> None:
        self._since: float | None = None
        self._asked: list[str] = []

    def read(self, now: float, unit_active: bool, sysfs: str | Path = "/sys",
             proc: str | Path = "/proc", ledger: str | Path | None = None) -> dict:
        state, dev = card(sysfs)
        if state != "active":
            self._since = None
        elif self._since is None:
            self._since = now
        held = holders(dev, proc, sysfs) if state == "active" else []
        # Only llama-server is up because someone asked it: beside any other holder (a browser) a
        # caller, such as the embedder's on the integrated GPU, explains nothing.
        serving = any(h["kind"] == "model" for h in held)
        self._asked = (callers(proc, ledger) or self._asked) if serving else []
        return {
            "type": "gpu.state",
            "card": state,
            "since": self._since,
            "busy": state == "active" and model_busy(unit_active),
            "holders": held,
            "asked": self._asked,
        }


def _age_s(pid: int, proc: Path, uptime: float) -> int | None:
    """Seconds since the process started: field 22 of its stat, after the `(comm)` that may hold spaces."""
    try:
        fields = (proc / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()
        return round(uptime - int(fields[19]) / os.sysconf("SC_CLK_TCK"))
    except (OSError, IndexError, ValueError):
        return None


def now(unit_active: bool, sysfs: str | Path = "/sys", proc: str | Path = "/proc") -> dict:
    """One reading for a process that keeps no `Watch` (Talk's system_status): who holds the
    card and for how long, each holder's own age standing in for `Watch`'s `since`."""
    state, dev = card(sysfs)
    if state != "active":
        return {"card": state, "busy": False, "holders": []}
    proc = Path(proc)
    try:
        uptime = float((proc / "uptime").read_text().split()[0])
    except (OSError, IndexError, ValueError):
        uptime = None
    held = [{"name": h["name"], "kind": h["kind"],
             "for_s": _age_s(h["pid"], proc, uptime) if uptime is not None else None}
            for h in holders(dev, proc, sysfs)]
    return {"card": state, "busy": model_busy(unit_active), "holders": held}


if __name__ == "__main__":
    import subprocess
    import sys

    if sys.argv[1:] == ["--now"]:
        from surface import models

        _shown = subprocess.run(["systemctl", "--user", "show", "-p", "ActiveState", models.UNIT],
                                capture_output=True, text=True, timeout=5, check=False).stdout
        print(json.dumps(now("ActiveState=active" in _shown)))
    else:  # the polybar GPU label (the composition's machine/install/polybar) asks this
        print(",".join(callers()))
