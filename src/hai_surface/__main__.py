"""`hai-surface` — the AG-UI gateway on :18700."""

from __future__ import annotations

import asyncio
import functools
import logging
import sys

from hai_surface.config import Config, ConfigError
from hai_surface.dbus_daemon import own_notifications
from hai_surface.dbus_notify import dbus_notifications
from hai_surface.gateway import Gateway
from hai_surface.sessionlog import SessionLog
from hai_surface.sources import (
    bus_events,
    chat_frames,
    poll_approvals,
    poll_budget,
    resolve_approval,
)


async def run(config: Config) -> None:
    gateway = Gateway(
        config,
        chat=functools.partial(chat_frames, config),
        approvals=functools.partial(resolve_approval, config),
        log=SessionLog(config.session_log, max_bytes=config.session_log_max_bytes),
    )

    async def pump_bus() -> None:
        async for payload in bus_events(config):
            await gateway.ingest_bus(payload)

    async def pump_approvals() -> None:
        async for payload in poll_approvals(config):
            await gateway.ingest_bus(payload)

    async def pump_budget() -> None:
        async for payload in poll_budget(config):
            await gateway.ingest_bus(payload)

    async def pump_notifications() -> None:
        # Route 1 (daemon, default): own org.freedesktop.Notifications outright,
        # so the avatar becomes the sole surface once dunst is stopped by hand.
        # Route 2 (monitor): shadow mode, dunst keeps popping — opt in for it.
        source = (
            own_notifications()
            if config.notifications_route == "daemon"
            else dbus_notifications()
        )
        async for payload in source:
            await gateway.ingest_bus(payload)

    async with gateway.serve():
        logging.getLogger("hai_surface").info(
            "surface gateway on ws://%s:%s (approvals: %s, notifications: %s)",
            config.host,
            config.port,
            config.approvals_source,
            config.notifications_route,
        )
        pumps = [pump_bus(), pump_notifications(), pump_budget()]
        if config.approvals_source == "poll":
            pumps.append(pump_approvals())
        await asyncio.gather(*pumps)


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    try:
        config = Config.from_env()
    except ConfigError as exc:
        print(f"hai-surface: {exc}", file=sys.stderr)
        return 1
    try:
        asyncio.run(run(config))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
