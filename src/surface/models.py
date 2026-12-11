"""Which model answers: the local GGUFs on disk, and the cloud routes hai-context pins.

Picking a local model is a backend restart, not a request field. `llama-server` loads one
GGUF at startup (`machine/boot/units/pronis-llama-server.service`) and ignores the `model` a
chat body names — measured 2026-09-16: a request naming a model that is not loaded is
answered by the loaded one, with the name echoed back. So the picker writes the unit's
drop-in and restarts it, which is why only the cockpit principal may ask for it.

Picking a cloud route is the opposite: nothing restarts, the turn is escalated through
hai-context's lane (`sources.cloud_frames`), which keeps the fence, the ledger and the
egress announcement that lane already owns.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from surface.pronis_env import env as read_env

logger = logging.getLogger(__name__)

#: Where the GGUFs live. The unit's `LLAMA_MODEL` points into the same directory.
MODELS_DIR = Path(read_env("PRONIS_MODELS_DIR", "~/Documents/models")).expanduser()
UNIT = "pronis-llama-server.service"
#: The endpoint in front of it (D.63): the socket owns :18703 and starts the proxy, which
#: requires the server. The proxy exits after idle and the server stops with it (D.65).
SOCKET = "pronis-llama-proxy.socket"
PROXY = "pronis-llama-proxy.service"
#: The embedder has the same pair (D.67); its proxy follows the same "load when needed".
EMBED_PROXY = "pronis-llama-embed-proxy.service"
#: A drop-in rather than an edit of the unit: the unit is a file in this repo, symlinked
#: into place by the installer, and a picker that rewrote it would put a runtime choice in
#: a tracked file.
DROP_IN = Path(
    read_env(
        "PRONIS_LLAMA_DROP_IN",
        f"~/.config/systemd/user/{UNIT}.d/override.conf",
    )
).expanduser()
RESTART_TIMEOUT_S = 180.0

CLOUD_PREFIX = "cloud:"
LOCAL_PREFIX = "local:"
#: The pick that frees the backend's memory: the endpoint is stopped, not rewritten, so
#: the next boot (or `pronis.target` start) brings it back and "none" is never what the box
#: comes up on. The socket stops too, or the next request would load the model again.
NONE = "none"
#: The pick that toggles "load when needed": llama-server's `--sleep-idle-seconds`
#: unloads the model after that long idle (measured 2026-09-29: VRAM 864 -> 8 MiB
#: asleep), and the proxy's `--exit-idle-time` stops the server process after the same
#: time, which is what lets the NVIDIA card suspend: a sleeping llama-server still kept
#: it out of runtime D3 (measured 2026-10-07, D.65). The next request on the socket
#: starts both again.
ON_DEMAND = "on-demand"
SLEEPING_UNITS = (UNIT, "pronis-llama-embed.service")
SLEEP_IDLE_S = int(read_env("PRONIS_LLAMA_SLEEP_IDLE_S", "60"))
#: llama-server's own sleep fires this much later than the proxy's exit. Its SIGTERM
#: handler takes the task-queue mutex that the sleep path holds while it unloads the
#: model, so a stop landing in that window deadlocks until systemd's SIGKILL 90 s later
#: (the embedder, 5 of 92 stops, 2026-10-24). Later, never earlier: the proxy stops the
#: process first, and the sleep remains for a server something keeps connected.
SLEEP_AFTER_EXIT_S = 30


def _sleep_args() -> str:
    return f"--sleep-idle-seconds {SLEEP_IDLE_S + SLEEP_AFTER_EXIT_S}"


def local_models(active: str | None = None) -> list[dict]:
    """Every GGUF in `MODELS_DIR`, newest name order, with the loaded one marked.

    `active` is what the engine says it is running (`sources.engine_model`), which is a
    path on this box; a name that is not on disk simply marks nothing.
    """
    out = []
    for path in sorted(MODELS_DIR.glob("*.gguf")):
        out.append({
            "id": LOCAL_PREFIX + str(path),
            "name": path.name,
            "path": str(path),
            "active": active is not None and str(path) == active,
        })
    return out


def resolve_local(choice: str) -> Path:
    """The GGUF a `local:` choice names, or ValueError.

    A trust boundary: the choice arrives from the page, and what it names is written into
    a systemd drop-in and executed. Only a file this directory actually holds passes.
    """
    wanted = Path(choice.removeprefix(LOCAL_PREFIX)).expanduser()
    for path in MODELS_DIR.glob("*.gguf"):
        if path == wanted:
            return path
    raise ValueError(f"no such local model: {choice!r} (looked in {MODELS_DIR})")


def remove_local(choice: str, active: str | None = None) -> int:
    """Delete the GGUF a `local:` choice names and return the bytes freed, or ValueError.

    Only through `resolve_local`, so a path off the page never reaches `unlink`; the model the
    server runs (`active`, the unit's path) is refused."""
    path = resolve_local(choice)
    if active is not None and str(path) == active:
        raise ValueError("it is the model this computer is running; load another first")
    size = path.stat().st_size
    path.unlink()
    return size


async def select_none() -> None:
    """Stop the endpoint and the backend; picking any local model afterwards opens it."""
    await _systemctl("stop", SOCKET, PROXY, UNIT)


def _sleep_conf(unit: str) -> Path:
    # Beside the picker's own drop-in, one per unit: the model choice and this toggle
    # are written independently and neither rewrites the other.
    return DROP_IN.parent.parent / f"{unit}.d" / "sleep.conf"


def on_demand() -> bool:
    # On by default: machine/boot/install.sh writes the "on" drop-in where the build
    # knows the flag. "Off" is a drop-in too, so a re-install keeps the owner's choice.
    try:
        return "--sleep-idle-seconds" in _sleep_conf(UNIT).read_text(encoding="utf-8")
    except FileNotFoundError:
        return False


async def set_on_demand(on: bool) -> None:
    """Turn idle sleep on or off for both backends and the proxy, and restart the ones
    running."""
    settings = {unit: ("LLAMA_SLEEP_ARGS", _sleep_args()) for unit in SLEEPING_UNITS}
    for proxy in (PROXY, EMBED_PROXY):
        settings[proxy] = ("LLAMA_PROXY_ARGS", f"--exit-idle-time={SLEEP_IDLE_S}")
    for unit, (name, args) in settings.items():
        conf = _sleep_conf(unit)
        conf.parent.mkdir(parents=True, exist_ok=True)
        conf.write_text(
            "[Service]\n"
            "# Written by the cockpit's \"load when needed\" (surface/models.py).\n"
            f"Environment=\"{name}={args if on else ''}\"\n",
            encoding="utf-8",
        )
    await _systemctl("daemon-reload")
    await _systemctl("try-restart", *settings)


async def keep_idle_current() -> bool:
    """Rewrite an "on" drop-in that carries another idle time than `SLEEP_IDLE_S`.

    The default moved from 300 s to 60 s (D.89) and `install.sh` is not run by a sync,
    so the gateway, which git_sync restarts on every box, carries the change. "Off"
    carries no number and is left alone. True when it rewrote.
    """
    try:
        text = _sleep_conf(UNIT).read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    if "--sleep-idle-seconds" not in text or f"{_sleep_args()}\"" in text:
        return False
    await set_on_demand(True)
    return True


async def select_local(choice: str) -> None:
    """Point the backend at that GGUF, and restart it if it is running.

    A running server is back on the new GGUF when this returns — `try-restart` waits on
    the unit's own health check. A stopped one is left stopped and loads the new GGUF on
    the next request: the server stops itself when unneeded (D.65), so starting it here
    would load the model only for systemd to stop it again.
    """
    path = resolve_local(choice)
    DROP_IN.parent.mkdir(parents=True, exist_ok=True)
    DROP_IN.write_text(
        "[Service]\n"
        "# Written by the cockpit's model picker (surface/models.py). llama-server\n"
        "# loads one GGUF at startup, so choosing another one is this line and a restart.\n"
        f"Environment=LLAMA_MODEL={path}\n",
        encoding="utf-8",
    )
    await _systemctl("daemon-reload")
    await _systemctl("start", SOCKET)
    await _systemctl("try-restart", UNIT)


async def server_running() -> bool:
    """Whether llama-server holds a model now. `loaded_model` names the pick, which stays
    marked while the server is stopped for idle; this says whether it is on the GPU."""
    try:
        shown = await _systemctl("show", "-p", "ActiveState", UNIT)
    except Exception as exc:  # noqa: BLE001 - unreadable reads as not loaded, never as loaded
        logger.info("server state unreadable (%s); marking nothing loaded", exc)
        return False
    return any(f"ActiveState={s}" in shown for s in ("active", "activating", "reloading"))


def model_in_environment(shown: str) -> str | None:
    """The GGUF in a `systemctl show -p Environment` line, or None.

    The unit's own `LLAMA_MODEL` and the picker's drop-in are merged by systemd, so one
    line carries whichever is in force; a path never contains a space, which is what lets
    the value be read out of the space-separated list. The property name rides on the
    first word (`Environment=LLAMA_MODEL=...`), so it is dropped before each is read.
    """
    line = next((line for line in shown.splitlines() if line.startswith("Environment=")), "")
    for word in line.removeprefix("Environment=").split():
        if word.startswith("LLAMA_MODEL="):
            return word.removeprefix("LLAMA_MODEL=") or None
    return None


async def loaded_model() -> str | None:
    """Which GGUF answers the next request, `NONE` when the endpoint is off or the server
    failed, or None if systemd will not say.

    A server stopped while its socket listens is the idle stop (D.65), not "none": the
    next request loads the GGUF the unit names.

    Not `/v1/info`: llama-server answers there with its alias (`LLAMA_ARG_ALIAS`, today
    `hai-local`), so what the engine says about itself cannot be matched against a path on
    disk. The unit's effective environment is the path, and it is the same thing
    `select_local` writes.
    """
    try:
        shown = await _systemctl("show", "-p", "ActiveState", "-p", "Environment", UNIT)
        if "ActiveState=failed" in shown:
            return NONE
        if "ActiveState=inactive" in shown:
            socket = await _systemctl("show", "-p", "ActiveState", SOCKET)
            if "ActiveState=active" not in socket:
                return NONE
        return model_in_environment(shown)
    except Exception as exc:  # noqa: BLE001 - an unreadable unit is "nothing marked", not an error page
        logger.info("unit environment unreadable (%s); marking no local model", exc)
        return None


async def _systemctl(*args: str) -> str:
    process = await asyncio.create_subprocess_exec(
        "systemctl", "--user", *args,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _ = await asyncio.wait_for(process.communicate(), timeout=RESTART_TIMEOUT_S)
    except TimeoutError:
        process.kill()
        raise RuntimeError(f"systemctl --user {' '.join(args)} did not finish") from None
    if process.returncode != 0:
        raise RuntimeError(
            f"systemctl --user {' '.join(args)} failed: {out.decode(errors='replace')[:200]}"
        )
    return out.decode(errors="replace")
