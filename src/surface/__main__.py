"""`surface` — the AG-UI gateway on :18700.

`pronis-surface --voice-toggle` is the other thing this entry point does, and it is
not a server: it connects to a gateway that is already running, asks it to start
or stop recording, and exits. That is what a global hotkey runs. The key itself
belongs to the compositor — a page can only see a key pressed while it has
focus, and the whole point of this one is the times it does not.
"""

from __future__ import annotations

import asyncio
import ctypes
import functools
import json
import logging
import os
import signal
import sys
import threading
import time

from surface import (
    addon_seam,
    away_mail,
    focus,
    health,
    library,
    mailwatch,
    models,
    reminders,
    setup,
    shutdown,
)
from surface.agui import EventType as AG
from surface.agui import event as agui_event
from surface.config import COCKPIT, Config, ConfigError, token_for
from surface.dbus_daemon import own_notifications, restore_holder, takeover_notifications
from surface.dbus_notify import dbus_notifications
from surface.gateway import Gateway
from surface.handlers import chat as chat_area
from surface.handlers import inbox as inbox_area
from surface.handlers import policy
from surface.runs import poll_runs
from surface.sessionlog import SessionLog
from surface.sources import (
    bus_events,
    chat_frames,
    chat_reasoning,
    chat_stop,
    poll_approvals,
    poll_budget,
    poll_terminal_activity,
    resolve_approval,
)
from surface.state import feed_cache
from surface.terminals import clipboard
from surface.terminals import serve as terminal_serve


async def supervised(pump, *, backoff_s: float = 1.0, max_backoff_s: float = 60.0) -> None:
    """Run one pump; when it raises, log it and run it again after a growing wait.
    One pump's failure (the bus down, a bad frame) must not end the gateway."""
    delay = backoff_s
    while True:
        started = time.monotonic()
        try:
            return await pump()
        except Exception:  # noqa: BLE001 - the pumps' outermost boundary
            logging.getLogger("surface").exception(
                "pump %s failed, restarting in %.1fs", pump.__name__, delay)
        await asyncio.sleep(delay)
        # A pump that ran a while before failing starts its backoff over.
        delay = backoff_s if time.monotonic() - started > max_backoff_s else min(
            delay * 2, max_backoff_s)


async def run(config: Config) -> None:
    # After core's own handlers (imported with the gateway); a broken addon is skipped, not fatal.
    addon_seam.load_handlers(library.root())
    gateway = Gateway(
        config,
        chat=functools.partial(chat_frames, config),
        stop=functools.partial(chat_stop, config),
        approvals=functools.partial(resolve_approval, config),
        log=SessionLog(config.session_log, max_bytes=config.session_log_max_bytes),
    )
    cache = feed_cache()
    if cache:
        gateway.state.load_feed(cache)

        def stop() -> None:
            # Then the default SIGTERM, so a stop behaves exactly as before.
            try:
                gateway.state.save_feed(cache)
            except OSError as exc:
                logging.getLogger("surface").warning("feed cache not written: %s", exc)
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
            os.kill(os.getpid(), signal.SIGTERM)

        # A signal handler needs the main thread; integration/selftest.py runs
        # this in another.
        if threading.current_thread() is threading.main_thread():
            asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop)

    async def pump_bus() -> None:
        async for payload in bus_events(config):
            await gateway.ingest_bus(payload)

    async def pump_reasoning() -> None:
        async for payload in chat_reasoning(config):
            await gateway.ingest_bus(payload)

    async def pump_approvals() -> None:
        async for payload in poll_approvals(config):
            await gateway.ingest_bus(payload)

    async def pump_budget() -> None:
        async for payload in poll_budget(config):
            policy.publish_synced_caps(gateway)
            await gateway.ingest_bus(payload)

    async def pump_terminal() -> None:
        async for payload in poll_terminal_activity():
            await gateway.ingest_bus(payload)

    async def pump_runs() -> None:
        async for payload in poll_runs():
            await gateway.ingest_bus(payload)

    async def watch_setup() -> None:
        # Not replayed (state.REPLAYED_CUSTOM): a page that connects later asks for the card itself.
        async for _ in setup.finished_runs():
            await gateway.emit([agui_event(AG.CUSTOM, gateway.translator.session_id,
                                           name="setup.finished", value={})])

    async def watch_health() -> None:
        await health.watch(gateway)

    async def watch_shutdown() -> None:
        await shutdown.run(gateway.shutdown, on_poweroff=lambda: gateway._announce(
            "Shutting down", "Every terminal has been quiet; powering off."))

    async def watch_inbox() -> None:
        await inbox_area.watch_inbox_replies(gateway)

    async def watch_reminders() -> None:
        await reminders.watch(gateway)

    async def watch_focus() -> None:
        await focus.watch(gateway)

    async def watch_away() -> None:
        await away_mail.watch(gateway)

    async def watch_mail() -> None:
        await mailwatch.watch(gateway)

    async def watch_fresh() -> None:
        await chat_area.watch_fresh(gateway)

    async def watch_answering() -> None:
        await chat_area.watch_answering(gateway)

    async def pump_notifications() -> None:
        # takeover (default): the avatar is the one notification surface on any
        # desktop; daemon / monitor are its halves alone; off ignores the bus,
        # and the socket's `notify` message still toasts.
        routes = {
            "takeover": takeover_notifications,
            "daemon": own_notifications,
            "monitor": dbus_notifications,
        }
        if config.notifications_route not in routes:
            return
        async for payload in routes[config.notifications_route]():
            await gateway.ingest_bus(payload)

    async with gateway.serve(), clipboard.shims(
        terminal_serve.clipboard_refused,
        lambda why: gateway._announce("Terminal clipboard is off", why, urgency=1),
    ):
        logging.getLogger("surface").info(
            "surface gateway on ws://%s:%s (approvals: %s, notifications: %s)",
            config.host,
            config.port,
            config.approvals_source,
            config.notifications_route,
        )
        if await models.keep_idle_current():
            logging.getLogger("surface").info(
                "load when needed: idle time moved to %ss", models.SLEEP_IDLE_S)
        pumps = [pump_bus, pump_reasoning, pump_notifications, pump_budget, pump_terminal, pump_runs,
                 watch_shutdown, watch_inbox, watch_health,
                 gateway.watch_gpu, watch_reminders, watch_mail, watch_away, watch_fresh,
                 watch_answering, watch_setup, watch_focus]
        if config.approvals_source == "poll":
            pumps.append(pump_approvals)
        pumps += addon_seam.pumps(gateway)  # the enabled addons' own loops (Messages' feed watchers)
        await asyncio.gather(*(supervised(pump) for pump in pumps))


#: How long the hotkey waits for the gateway to say it relayed the press.
TOGGLE_ACK_S = 10


async def voice_toggle(config: Config) -> None:
    """Tell the running gateway to toggle the microphone, then get out of the way."""
    from websockets.asyncio.client import connect

    # voice.toggle is cockpit-only: with a multi-token store the gateway's own is refused.
    token = token_for(config.tokens, COCKPIT)
    url = f"ws://{config.host}:{config.port}"
    async with connect(url, additional_headers={"x-pronis-token": token}, max_size=None) as ws:
        await ws.send(json.dumps({"type": "voice.toggle"}))
        # The gateway reads the toggle only after its greeting (~150 KB on a live
        # box); hanging up before that loses it, so wait for its word that it relayed.
        async with asyncio.timeout(TOGGLE_ACK_S):
            async for raw in ws:
                if json.loads(raw).get("name") in ("voice.toggle.relayed", "refused"):
                    return


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    if "--restore-notifications" in sys.argv[1:]:
        # pronis-surface.service's ExecStopPost: the desktop pops again. Before the
        # config, so a stop caused by a broken config still gives the popups back.
        return restore_holder()
    try:
        config = Config.from_env()
    except ConfigError as exc:
        print(f"pronis-surface: {exc}", file=sys.stderr)
        return 1
    if "--voice-toggle" in sys.argv[1:]:
        try:
            asyncio.run(voice_toggle(config))
        except TimeoutError:
            # Before OSError, which TimeoutError subclasses: the gateway is there but busy.
            print(f"pronis-surface: the gateway never relayed the press within {TOGGLE_ACK_S}s",
                  file=sys.stderr)
            return 1
        except OSError as exc:
            # A hotkey pressed with no gateway running says so in one line; it is
            # run from a compositor binding, where a traceback goes nowhere.
            print(f"pronis-surface: no gateway on {config.host}:{config.port} ({exc})",
                  file=sys.stderr)
            return 1
        return 0
    # glibc gives each worker thread its own heap arena and keeps it full after a large
    # transient: ~35 MB per arena, the surface grew 390 MB to 1.2 GB a day (2026-11-29).
    # mallopt, not MALLOC_ARENA_MAX in the unit, so the terminals spawned from here keep
    # the default. M_ARENA_MAX is -8.
    ctypes.CDLL(None).mallopt(-8, 2)
    try:
        asyncio.run(run(config))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
