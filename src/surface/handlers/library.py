"""Pages that read the box's own files: transcripts, notes, the library, the layout and the jobs."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from websockets.asyncio.server import ServerConnection

from surface import (
    choices,
    jobs,
    layout,
    library,
    memory_open,
    notes,
    self_compact,
    transcripts,
)
from surface.handlers import COCKPIT_ONLY, handles
from surface.terminals.table import TerminalError, load_table, profile_launchers

if TYPE_CHECKING:
    from surface.gateway import _Client


@handles("transcripts")
async def on_transcripts(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # Two lengths only, the panel's two: a page never picks how many logs get opened.
    limit = 100 if message.get("limit") == 100 else 50
    order = message.get("order")
    only_saved = order == "saved"
    order = "started" if order == "started" else "used"
    # The answer echoes the query as sent: the page matches it with its own trim, which Python's strip need not equal.
    sent = message.get("query")
    sent = sent[:200] if isinstance(sent, str) else ""
    query = sent.strip()
    # The answer names its view: each scan runs in its own thread, so a quick one overtakes a slow one.
    gw._background(gw.private(connection, "transcript.list", lambda: {
        "order": "saved" if only_saved else order, "limit": limit, "query": sent,
        "sessions": transcripts.sessions(limit, order, only_saved, _profile_launchers(), query),
        "saved": transcripts.saved()}))


def _profile_launchers() -> dict[str, str]:
    # A launcher table that will not load leaves the list readable, with those rows unresumable.
    try:
        return profile_launchers(load_table())
    except TerminalError:
        return {}


@handles("transcript.save", principal=COCKPIT_ONLY)
async def on_transcript_save(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # Cockpit only, like delete: an agent holding the surface token has no say in the owner's list.
    await gw.private(connection, "transcript.saved", lambda: transcripts.save(
        str(message.get("id") or ""), message.get("on") is not False))


@handles("compact")
async def on_compact(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await gw.private(connection, "compact.state", self_compact.read)


@handles("compact.set", principal=COCKPIT_ONLY)
async def on_compact_set(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # Cockpit only: an agent holding the surface token must not switch off its own compaction.
    await gw.private(connection, "compact.state", lambda: self_compact.write(
        message.get("on") is not False, message.get("tokens")))


@handles("transcript")
async def on_transcript(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await gw.private(connection, "transcript.read", lambda: transcripts.read(
        str(message.get("agent") or ""), str(message.get("id") or "")))


@handles("transcript.delete", principal=COCKPIT_ONLY)
async def on_transcript_delete(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await gw.private(connection, "transcript.deleted", lambda: delete_transcript(gw,
        client, str(message.get("agent") or ""), str(message.get("id") or "")))


@handles("note")
async def on_note(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await gw.private(connection, "note.read",
                       lambda: notes.read(str(message.get("path") or "")))


@handles("memory.open", principal=COCKPIT_ONLY)
async def on_memory_open(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # A memory tier opened on the desktop (Obsidian or the file manager):
    # the page names the tier, memory_open.py finds its store.
    await gw.private(connection, "memory.opened",
                       lambda: open_memory(gw, client, message.get("tier")))


@handles("library")
async def on_library(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # What this box is governed by: the constitution and the user model
    # it runs on, the CLAUDE.md files a coding agent loads, and the
    # documents describing the composition. The index is names only.
    # Off the socket's turn, like every read slower than a click (it took 1 s).
    gw._background(gw.private(connection, "library.index", library.index))


@handles("library.read")
async def on_library_read(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # Answered only to the client that asked: the constitution carries
    # the owner's rulebook, and a file that outranks everything else in
    # a turn is not an event.
    await gw.private(connection, "library.file",
                       lambda: library.read(message.get("id")))


@handles("library.save", principal=COCKPIT_ONLY)
async def on_library_save(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # SOUL.md and USER.md outrank everything else in a turn, and a coding
    # agent holds the surface token: only the cockpit may write them.
    await gw.private(connection, "library.saved",
                       lambda: save_library(gw,
                           client, message.get("id"), message.get("text"),
                           message.get("base")))


@handles("layout")
async def on_layout(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # The owner's own arrangement of the page, answered only to the
    # client that asked for it — `private`, not `emit`, for the same
    # reason a note is: nothing happened, and a layout broadcast to
    # every open client would rearrange a window nobody touched.
    gw._background(gw.private(connection, "layout.read",
                              lambda: {"layout": layout.read()}))


@handles("layout.save")
async def on_layout_save(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await gw.private(connection, "layout.saved",
                       lambda: {"layout": layout.write(message.get("layout"))})


@handles("jobs")
async def on_jobs(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # The composition's background jobs, read off disk for the panel that edits
    # them — private for the reason a dial click is.
    # In the background: the crontab read took 1.4-3.1 s and held back every message behind it.
    gw._background(gw.private(connection, "jobs.read", lambda: jobs.read(
        gw.config.jobs_toml, gw.config.dream_toml, gw.config.job_runs)))


@handles("jobs.save")
async def on_jobs_save(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    change = message.get("change")

    async def save() -> dict:
        # A model on the owner's box is checked against its list, and loaded, as a header pick is.
        model = change.get("model") if isinstance(change, dict) else None
        if isinstance(model, str) and model.startswith(choices.BOX):
            await gw.take_box(model)
        return await asyncio.to_thread(jobs.save, gw.config.jobs_toml, gw.config.dream_toml,
                                       change, gw.config.job_runs)

    await gw.private_async(connection, "jobs.saved", save)


@handles("jobs.stop", principal=COCKPIT_ONLY)
async def on_jobs_stop(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await gw.private(connection, "jobs.saved", lambda: stop_job(gw, client, message))


@handles("jobs.start", principal=COCKPIT_ONLY)
async def on_jobs_start(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await gw.private(connection, "jobs.saved", lambda: start_job(gw, client, message))


@handles("jobs.add", principal=COCKPIT_ONLY)
async def on_jobs_add(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await gw.private(connection, "jobs.saved", lambda: add_job(gw, client, message))


@handles("jobs.remove", principal=COCKPIT_ONLY)
async def on_jobs_remove(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await gw.private(connection, "jobs.saved", lambda: remove_job(gw, client, message))


def open_memory(gw, client: _Client, tier) -> dict:
    # Every coding agent's child holds the surface token: it has no business
    # throwing windows over the owner's desktop.
    return memory_open.open_tier(str(tier or ""))


def delete_transcript(gw, client: _Client, agent: str, session_id: str) -> dict:
    # A coding agent holds the surface token too: only the cockpit throws a session away.
    return transcripts.trash(agent, session_id)


@handles("library.ask", principal=COCKPIT_ONLY)
async def on_library_ask(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # Cockpit only: the file lands on disk and the cockpit then opens an agent on it.
    await gw.private(connection, "library.asked",
                       lambda: library.ask(message.get("id"), message.get("text")))


@handles("library.share", principal=COCKPIT_ONLY)
async def on_library_share(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # Cockpit only: a file lands in the owner's download folder.
    await gw.private(connection, "library.shared",
                       lambda: library.share(message.get("id"), message.get("html")))


@handles("library.reveal", principal=COCKPIT_ONLY)
async def on_library_reveal(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # Cockpit only, like memory.open: it opens a window on the owner's desktop.
    await gw.private(connection, "library.revealed", library.reveal_downloads)


def save_library(
    gw, client: _Client, file_id: object, text: object, base: object = None
) -> dict:
    return library.write(file_id, text, base)


def stop_job(gw, client: _Client, message: dict) -> dict:
    """End a background job's running child. The cockpit's principal only: an
    agent holding the surface token must not be able to kill the owner's jobs."""
    jobs.stop(message.get("job"), gw.config.job_runs, gw.config.jobs_toml)
    return jobs.read(gw.config.jobs_toml, gw.config.dream_toml, gw.config.job_runs)


def start_job(gw, client: _Client, message: dict) -> dict:
    """Run a background job now. The cockpit's principal only, like `stop_job`:
    a job spends money and holds gigabytes, so an agent's token may not start one."""
    jobs.start(message.get("job"), gw.config.jobs_toml, gw.config.job_runs)
    return jobs.read(gw.config.jobs_toml, gw.config.dream_toml, gw.config.job_runs)


def add_job(gw, client: _Client, message: dict) -> dict:
    """Add or replace a job that runs on this machine. The cockpit's principal only: a
    job runs a command or a prompt of its author's choosing, so an agent holding the
    surface token adding one would be a way to make the box run anything, unattended."""
    jobs.add(gw.config.jobs_toml, message.get("job"), replace=message.get("replace") is True)
    return jobs.read(gw.config.jobs_toml, gw.config.dream_toml, gw.config.job_runs)


def remove_job(gw, client: _Client, message: dict) -> dict:
    """Delete a job added on this machine; the cockpit's principal only, like `add_job`."""
    jobs.remove(gw.config.jobs_toml, message.get("job"))
    return jobs.read(gw.config.jobs_toml, gw.config.dream_toml, gw.config.job_runs)
