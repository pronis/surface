"""Focus mode, the step past do not disturb: no popups, and what a coding agent opens on the screen waits.

The rule and its saved switches are the memoryfield's `claude/hooks/desktop-gate.py`, which holds
the windows back: this asks it and passes a press on, so the button never says other than what
happens. Each KDE Plasma activity keeps its own switch, so the state changes when the person moves
to another activity, and `watch` tells the pages.
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
from pathlib import Path

logger = logging.getLogger(__name__)

GATE = Path("memoryfield/claude/hooks/desktop-gate.py")
TIMEOUT_S = 15  # the gate asks Plasma a few questions, two seconds at most each
#: How often a box whose gate has no switch yet looks again: the memoryfield can update after surface.
RECHECK_S = 300


async def ask(root: Path, press: bool | None = None) -> dict | None:
    """`{"on", "activity"}` after setting it to `press` if given; None on a box whose gate has no switch."""
    gate = root / GATE
    if not gate.is_file():
        return None
    # No stdin: a gate from before the switch reads its hook event there, and would wait for one.
    proc = await asyncio.create_subprocess_exec(
        str(gate), "focus", *([] if press is None else ["on" if press else "off"]),
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), TIMEOUT_S)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise
    if err.strip():
        logger.warning("focus mode: %s", err.decode(errors="replace").strip())
    if proc.returncode:
        raise RuntimeError(f"the desktop gate exited {proc.returncode}")
    if not out.strip():
        return None
    state = json.loads(out)
    return {"on": state["on"] is True, "activity": state["activity"]}


async def watch(gateway) -> None:
    """Read it now and again at every change of activity. Until the gate has the switch, look again now and then."""
    await gateway.read_focus()
    while gateway.focus is None:
        await asyncio.sleep(RECHECK_S)
        await gateway.read_focus()
    if not shutil.which("gdbus"):
        return
    proc = await asyncio.create_subprocess_exec(
        "gdbus", "monitor", "--session", "--dest", "org.kde.ActivityManager",
        "--object-path", "/ActivityManager/Activities",
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        async for line in proc.stdout:
            # The second: Plasma's service came up after the gateway did, or came back.
            if b".CurrentActivityChanged " in line or b" is owned by " in line:
                await gateway.read_focus()
    finally:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
    raise RuntimeError("the watch on Plasma's activities ended")  # supervised restarts it
