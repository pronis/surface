"""Power the box off once every cockpit terminal has been quiet for a while.

The owner arms it from the cockpit's header and walks away. The gateway, not
the page, keeps the watch: a window restart or a reload ends the page, and a
timer that lived there would die with it.

A terminal is busy when its agent says it is `working`, when it is `waiting`
on the owner (a permission prompt, a question: the owner would come back to
that, not to a dark screen) for at most `PRONIS_SHUTDOWN_WAITING_MINUTES` (default 60)
of the armed watch, after which the box powers off and the prompt waits for the
morning, when its agent has work left running after its
turn ended (`terminal.background_sessions`: a subagent between its start and
stop hooks, or a background command under the agent while it spends CPU, since a
server left under an agent would otherwise hold the box up for good; a subagent
whose stop hook never came stops counting after `terminal.SUBAGENT_MAX_S`, a dead
pane at once), or, for a pane with no agent hooks, when it drew something in the last
`terminal.ACTIVE_WITHIN_S` (an agent at its prompt redraws once a minute). The quiet clock
restarts on every busy reading, and the box powers off once it has run for the
armed number of minutes. Someone using the desktop holds it too: input within
`desk_idle.IDLE_S` on the compositor's idle clock, a Moonlight stream's included.

The minutes come from `PRONIS_SHUTDOWN_IDLE_MINUTES` and `PRONIS_SHUTDOWN_WAITING_MINUTES`
in the composition root's `local.env`, re-read at every arm and every reading so an edit needs no restart. That one line is
parsed out of the file rather than the file handed to the unit as an
`EnvironmentFile`: the unit's environment is every terminal's, and the file
also holds cloud keys.

Being armed is written to `ARMED_FILE`, under `~/.local/state/pronis` — this box's
own, never Syncthing's, so arming one box never powers off the other — because
`git_sync` restarts this gateway whenever its code changes, and an evening of
agents committing here would otherwise disarm it silently. Only an arming from
the current boot is restored: one left by a crash or a power cut is dropped.

Before the box itself goes down, every inference box plugged into it by USB (the Tiiny)
is powered off and waited for (`boxes.power_off_attached`), since it may draw its power
from this machine and wants power kept until it is down.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import os
import re
import time
from collections.abc import Callable, Iterable
from pathlib import Path

from surface import boxes, desk_idle, statefile, terminal

logger = logging.getLogger(__name__)

ENV_KEY = "PRONIS_SHUTDOWN_IDLE_MINUTES"
DEFAULT_MINUTES = 5.0
WAIT_KEY = "PRONIS_SHUTDOWN_WAITING_MINUTES"
DEFAULT_WAIT_MINUTES = 60.0
ENV_FILE = Path(__file__).resolve().parents[3] / "local.env"
ARMED_FILE = Path.home() / ".local" / "state" / "pronis" / "shutdown.json"
SCHEDULE_FILE = Path.home() / ".config" / "pronis" / "shutdown.json"
FIRED_FILE = Path.home() / ".local" / "state" / "pronis" / "shutdown-fired.json"
WAKEALARM = Path("/sys/class/rtc/rtc0/wakealarm")
DEFAULT_AT = None  # off unless this box's owner sets a time: a default would power off other people's boxes
CLOCK = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
POLL_S = 5.0
POWEROFF = ("systemctl", "poweroff")


def idle_minutes(path: Path | None = None, key: str = ENV_KEY, default: float = DEFAULT_MINUTES) -> float:
    """`key` (`PRONIS_SHUTDOWN_IDLE_MINUTES`) from `local.env`; the default when absent or not positive."""
    try:
        lines = (path or ENV_FILE).read_text(encoding="utf-8").splitlines()
    except OSError:
        return default
    found = {}
    for line in lines:
        name, _, value = line.strip().removeprefix("export ").partition("=")
        found[name.strip()] = value
    # The root's local.env keeps its old key until the box runs setup (rename_box renames it); the new one wins.
    for name in (key, "HAI_" + key.removeprefix("PRONIS_")):
        if name in found:
            try:
                minutes = float(found[name].strip().strip("'\""))
            except ValueError:
                return default
            return minutes if minutes > 0 else default
    return default


def schedule(path: Path | None = None) -> dict:
    """`{"at", "wake"}` from this machine's `SCHEDULE_FILE`: "HH:MM" or None for off.

    Absent file or key: both off. An unreadable file reads as off too: a box never
    powers itself off on a time nobody set."""
    try:
        raw = statefile.read_json(path or SCHEDULE_FILE, {})
    except (OSError, ValueError):
        raw = {}
    raw = raw if isinstance(raw, dict) else {}
    at = raw.get("at", DEFAULT_AT)
    wake = raw.get("wake")
    if not (isinstance(at, str) and CLOCK.fullmatch(at)):
        at = None
    return {"at": at, "wake": wake if isinstance(wake, str) and CLOCK.fullmatch(wake) else None}


def set_schedule(at: str | None, wake: str | None) -> dict:
    """Store both times; "" or None turns one off. A malformed time raises ValueError."""
    for value in (at, wake):
        if value and not CLOCK.fullmatch(value):
            raise ValueError(f"not an HH:MM time: {value!r}")
    statefile.write_json(SCHEDULE_FILE, {"at": at or None, "wake": wake or None})
    return schedule()


def _at(day: dt.date, clock: str) -> dt.datetime:
    return dt.datetime.combine(day, dt.time(int(clock[:2]), int(clock[3:])))


def due(now: dt.datetime, at: str | None, boot: float, fired: str | None) -> bool:
    """True once today's `at` has passed in a boot that began before it, and not yet fired today.

    A box switched on after the time stays up: starting the evening's work must not be
    answered with a shutdown."""
    if not at or fired == now.date().isoformat():
        return False
    when = _at(now.date(), at)
    return now >= when and dt.datetime.fromtimestamp(boot) < when


def set_wake(clock: str | None, now: dt.datetime, path: Path | None = None) -> bool:
    """Program the RTC alarm for the next `clock`; False when none is wanted or `path` is not writable.

    Writing needs the one-time root setup `machine/install/install.sh` warns about."""
    path = path or WAKEALARM
    if not clock:
        return False
    when = _at(now.date(), clock)
    if when <= now:
        when += dt.timedelta(days=1)
    try:
        path.write_text("0")  # the kernel refuses a new alarm while one is set
        path.write_text(str(int(when.timestamp())))
    except OSError as exc:
        logger.warning("shutdown: could not set the wake alarm: %s", exc)
        return False
    return True


def wake_ready(path: Path | None = None) -> bool:
    return os.access(path or WAKEALARM, os.W_OK)


def busy(
    listed: Iterable[tuple[str, str, float | None]],
    now: float,
    background: Iterable[str] = (),
    waited: dict[str, float] | None = None,
    wait_limit_s: float | None = None,
) -> list[str]:
    """The sessions that keep the box up, from `terminal._listed_sessions()` rows
    plus the `terminal.background_sessions` names. `waited` maps a waiting tab to
    when it was first seen waiting and is kept up to date here; one that has waited
    `wait_limit_s` stops holding, so an unanswered prompt cannot keep the box up all night."""
    out = list(background)
    seen: dict[str, float] = {}
    for name, state, activity in listed:
        effective = terminal.effective_state(state, activity, now=now, name=name)
        if effective == "waiting" and waited is not None:
            seen[name] = waited.get(name, now)
            if wait_limit_s is not None and now - seen[name] >= wait_limit_s:
                continue
        drawing = activity is not None and now - activity <= terminal.ACTIVE_WITHIN_S
        # A hooked agent (`idle`, `done`) says when it works; only an unhooked pane is read by its output.
        if effective in ("working", "waiting") or (drawing and state not in ("idle", "done") and effective != "done"):
            out.append(name)
    if waited is not None:
        waited.clear()
        waited.update(seen)
    return sorted(set(out))


class Watch:
    """The armed state and the quiet clock. `tick` is the only thing that decides."""

    def __init__(self) -> None:
        self.armed_at: float | None = None
        self.minutes = DEFAULT_MINUTES
        self.quiet_since: float | None = None
        self.busy: list[str] = []
        self.held_since: float | None = None  # when `busy` last changed, for "held for 2 h"
        self.ticks: dict[str, int] = {}  # pane to CPU ticks, `terminal.background_sessions`
        self.waited: dict[str, float] = {}  # tab to when this watch first saw it waiting

    def arm(self, now: float, minutes: float) -> None:
        self.armed_at, self.minutes, self.quiet_since, self.busy = now, minutes, None, []
        self.held_since, self.waited = None, {}

    def cancel(self) -> None:
        self.armed_at, self.quiet_since, self.busy, self.held_since = None, None, [], None
        self.waited = {}

    def tick(self, now: float, busy_now: list[str]) -> bool:
        """Record one reading; True once the box has been quiet for the armed minutes."""
        if self.armed_at is None:
            return False
        self.busy = busy_now
        if busy_now:
            self.quiet_since = None
            return False
        if self.quiet_since is None:
            self.quiet_since = now
        return now - self.quiet_since >= self.minutes * 60

    def status(self, now: float) -> dict:
        if self.armed_at is None:
            return {"armed": False, "minutes": idle_minutes(), **self._plan()}
        left = None
        if self.quiet_since is not None:
            left = max(0.0, self.minutes * 60 - (now - self.quiet_since))
        return {"armed": True, "minutes": self.minutes, "busy": self.busy, "seconds_left": left, **self._plan()}

    @staticmethod
    def _plan() -> dict:
        times = schedule()
        return {"at": times["at"], "wake": times["wake"], "wake_ready": wake_ready()}


def _save(watch: Watch) -> None:
    try:
        if watch.armed_at is None:
            ARMED_FILE.unlink(missing_ok=True)
        else:
            statefile.write_json(ARMED_FILE, {"armed_at": watch.armed_at, "minutes": watch.minutes,
                                              "held": watch.busy, "held_since": watch.held_since})
    except OSError as exc:
        logger.warning("shutdown: could not record the armed state: %s", exc)


def booted_at() -> float:
    """When this boot began, from the kernel's `btime`; 0 when it cannot be read."""
    try:
        for line in Path("/proc/stat").read_text().splitlines():
            if line.startswith("btime "):
                return float(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return 0.0


def restore(watch: Watch) -> None:
    """Re-arm from `ARMED_FILE` after a restart. The quiet clock starts over.

    Only an arming from this boot: a box that crashed or lost power while armed
    would otherwise boot, find no terminals and power off five minutes later.
    """
    try:
        saved = statefile.read_json(ARMED_FILE)
        if saved is None:
            return
        armed_at, minutes = float(saved["armed_at"]), float(saved["minutes"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        # Stays disarmed: a box that cannot read its record must not power itself off.
        logger.warning("shutdown: could not read %s, left disarmed: %s", ARMED_FILE, exc)
        return
    if armed_at < booted_at():
        logger.info("shutdown: armed before this boot, dropped")
        _save(watch)
        return
    fired = (statefile.read_json(FIRED_FILE, {}) or {}).get("day")
    if schedule()["at"] is None and fired == dt.date.today().isoformat():
        # The scheduled time armed it, and no time is set any more: the 20:00 default
        # that armed boxes whose owner never chose one (2026-11-10) must not come back.
        logger.info("shutdown: armed by a schedule that is now off, dropped")
        _save(watch)
        return
    watch.arm(armed_at, minutes)


def arm(watch: Watch) -> dict:
    now = time.time()
    watch.arm(now, idle_minutes())
    _save(watch)
    return watch.status(now)


def cancel(watch: Watch) -> dict:
    watch.cancel()
    _save(watch)
    return watch.status(time.time())


async def run(watch: Watch, on_poweroff: Callable[[], object] | None = None) -> None:
    """Read the terminals every `POLL_S` while armed; power off when `tick` says so."""
    restore(watch)
    desk = desk_idle.shared(terminal._desktop_env)
    while True:
        await asyncio.sleep(POLL_S)
        now = time.time()
        if watch.armed_at is None:
            # The scheduled time arms the same watch, so every hold of the idle shutdown applies.
            when = dt.datetime.fromtimestamp(now)
            fired = (statefile.read_json(FIRED_FILE, {}) or {}).get("day")
            if not due(when, schedule()["at"], booted_at(), fired):
                continue
            statefile.write_json(FIRED_FILE, {"day": when.date().isoformat()})
            logger.info("shutdown: scheduled time reached, waiting for every terminal to be quiet")
            arm(watch)
            continue
        try:
            listed = await asyncio.to_thread(terminal._listed_sessions)
        except terminal.TerminalError:
            listed = None  # tmux did not answer: its tabs may be working
        background = await asyncio.to_thread(terminal.background_sessions, now=now, seen=watch.ticks)
        wait_limit = idle_minutes(key=WAIT_KEY, default=DEFAULT_WAIT_MINUTES)
        held = busy(listed or [], now, background, watch.waited, wait_limit * 60)
        if listed is None:
            held.append("terminals")
        if desk.in_use():  # someone at the keyboard, mouse or a Moonlight stream
            held.append("desktop")
        if held != watch.busy:
            # Logged and saved on change only: `--now` and system_status read the file,
            # so the owner and the local model can say what kept the box up.
            gave_up = sorted(n for n, t in watch.waited.items() if now - t >= wait_limit * 60)
            if gave_up:
                logger.info("shutdown: %s waited %s min on the owner and no longer holds it",
                            ", ".join(gave_up), wait_limit)
            if held:
                logger.info("shutdown: held by %s", ", ".join(held))
            else:
                logger.info("shutdown: nothing holds it, powering off after %s quiet min", watch.minutes)
            watch.busy, watch.held_since = held, now
            _save(watch)
        if not watch.tick(now, held):
            continue
        logger.info("shutdown: every terminal quiet for %s min, powering off", watch.minutes)
        # Disarmed first, so a refused poweroff does not retry every five seconds
        # and a box that comes back up does not shut itself down again.
        cancel(watch)
        if on_poweroff is not None:
            await on_poweroff()
        # A box on this machine's USB link goes down first, while it still has power.
        off = await boxes.power_off_attached()
        if off:
            logger.info("shutdown: powered off %s", ", ".join(off))
        set_wake(schedule()["wake"], dt.datetime.now())
        proc = await asyncio.create_subprocess_exec(*POWEROFF)
        if await proc.wait() != 0:
            logger.warning("shutdown: %s exited %s", " ".join(POWEROFF), proc.returncode)


def now_state(now: float | None = None) -> dict:
    """The watch as `ARMED_FILE` last recorded it, for readers outside the gateway
    (the composition's `machine/system/status.py`, which the local model's system_status calls)."""
    now = time.time() if now is None else now
    saved = statefile.read_json(ARMED_FILE)
    out: dict = {"armed": saved is not None, "at": schedule()["at"]}
    if saved is not None:
        since = saved.get("held_since")
        out |= {"minutes": saved.get("minutes"), "held": list(saved.get("held") or []),
                "held_for_s": None if since is None else max(0.0, now - float(since))}
    return out


if __name__ == "__main__":
    import json
    import sys

    if sys.argv[1:] == ["--now"]:
        print(json.dumps(now_state()))
