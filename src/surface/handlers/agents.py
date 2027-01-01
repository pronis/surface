"""The coding lane and the research tool: runs that outlive one message."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
from websockets.asyncio.server import ServerConnection
from websockets.exceptions import ConnectionClosed

from surface import ceiling, chats, choices, coding, models, research, sources
from surface.agui import EventType as AG
from surface.agui import event
from surface.config import COCKPIT, GATEWAY, OMP
from surface.handlers import ANY, handles
from surface.handlers import chat as chat_area

if TYPE_CHECKING:
    from surface.gateway import _Client


logger = logging.getLogger(__name__)

RETRY_S = 180  # a run the model did not answer starts again once, this long after (D.166)
# What research reports when context (:18701) did not answer; any other failure is the run's own.
_PASSING = ("did not answer", "timed out", "refused", "owner_first",
            "502", "503", "504")
# An answer that waiting does not change (a spent budget is 402 or 403), though it also reads
# "did not answer".
_REFUSED = re.compile(r"did not answer: HTTP Error 40[0-7]\b")

ANSWER_CLAIMS = 8  # findings a talk's answer lists: the Research panel shows them all
NOTE_CHARS = 300  # of a failure's text in the talk: the Research panel holds the whole of it


@handles("coding.list")
async def on_coding_list(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    gw._background(gw.private(
        connection, "coding.list", lambda: {**coding.listing(), "tiers": coding.tiers()}
    ))


@handles("coding.run")
async def on_coding_run(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await coding_run(gw, connection, client, message)


@handles("research.list")
async def on_research_list(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # A CLI spawn, 0.3 s at best: off the queue like `models`.
    gw._background(gw.private_async(connection, "research.list", research.listing))


@handles("research.read")
async def on_research_read(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await gw.private_async(connection, "research.read",
                             lambda: research.read(str(message.get("slug") or "")))


@handles("research.run", principal=ANY)
async def on_research_run(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await research_run(gw, connection, message, client)


async def coding_run(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    """Start one `coder.py --goal` run on a branch of its own, broadcast to every body.

    Only the cockpit may start one: the run spends money and commits, and the
    coding agent inside every run (and the metered terminal's) holds the
    surface token and can open this socket on 127.0.0.1. Everything else a
    run could be refused for is checked before a process exists."""
    async def refuse(error: str) -> None:
        await _research_frame(gw, connection, "coding.error", {"error": error})

    if client.principal != COCKPIT:
        await refuse(f"principal {client.principal!r} may not start a coding run")
        return
    if gw._coding_task is not None and not gw._coding_task.done():
        await refuse("a coding run is already going")
        return
    goal = str(message.get("goal") or "").strip()
    check = str(message.get("check") or "").strip()
    planner = str(message.get("planner") or "")
    coder = str(message.get("coder") or "")
    web = message.get("web") is True
    try:
        repo = coding.validate(
            goal, str(message.get("repo") or ""), check, planner=planner, coder=coder
        )
    except coding.CodingError as exc:
        await refuse(str(exc))
        return
    # Claimed before anything awaits, for the reason `research_run` gives.
    gw._coding_task = asyncio.create_task(
        _run_coding(gw, goal, repo, check, planner, coder, web)
    )
    started = {"goal": goal, "repo": str(repo), "planner": planner, "coder": coder,
               "web": web}
    await gw.emit([event(AG.CUSTOM, gw.translator.session_id, name="coding.started",
                           value=started)])


async def _run_coding(
    gw, goal: str, repo: Path, check: str, planner: str, coder: str,
    web: bool
) -> None:
    thread = gw.translator.session_id
    try:
        result = await coding.run(
            goal, repo, check, token=gw.config.tokens.get(OMP, ""), planner=planner,
            coder=coder, web=web
        )
    except Exception as exc:  # noqa: BLE001 - a crashed lane must not kill the socket
        logger.warning("coding.run failed: %s", exc)
        await gw.emit([event(AG.CUSTOM, thread, name="coding.error",
                               value={"error": str(exc)})])
        await gw._announce("Coding run failed", f"{goal[:120]}\n\n{exc}", urgency=2,
                             opens=CODER_OPENS)
        return
    summary = coding.summary(result)
    await gw.emit([event(AG.CUSTOM, thread, name="coding.done", value=summary)])
    where = f"on {summary['branch']}" if summary["branch"] else "and changed nothing"
    await gw._announce(
        "Coding run finished" if summary["ok"] else "Coding run stopped",
        f"{goal[:120]}: {summary['kept']} of {summary['tasks']} tasks kept {where}"
        f" (${summary['cost_usd'] or 0:.2f}).",
        opens=CODER_OPENS,
    )


async def research_run(
    gw, connection: ServerConnection, message: dict, client: _Client
) -> None:
    """Start one `research ask`, broadcast to every attached body.

    A refusal below is private — it answers a request only this client
    made — but the run itself is not: the engine starts one through
    research's plugin, whose socket is not the window the owner is
    watching, so a private `research.started` would leave the cockpit's
    research page blank for the whole run.

    Checked and refused here, before anything is spawned: a question that
    cannot succeed (empty, or past research's own cap) and a second
    run while one is already going, which would either race the first
    into the same wiki or double the minutes-long wait for no reason.
    """
    question = str(message.get("question") or "").strip()
    if gw._research_task is not None and not gw._research_task.done():
        await _research_frame(
            gw, connection, "research.error", {"error": "a research run is already going"}
        )
        return
    if not question or len(question) > research.MAX_QUESTION:
        await _research_frame(gw, connection, "research.error", {
            "error": f"a research question must be 1-{research.MAX_QUESTION} characters",
        })
        return
    sources = message.get("sources", research.DEFAULT_SOURCES)
    # A bool is an int to Python; `true` is never a count of pages.
    if (
        isinstance(sources, bool)
        or not isinstance(sources, int)
        or not 1 <= sources <= research.MAX_SOURCES
    ):
        await _research_frame(gw, connection, "research.error", {
            "error": f"research sources must be a whole number 1-{research.MAX_SOURCES}",
        })
        return
    # No `where`: research's selection picks the places itself.
    where = message.get("where")
    if where is not None and (
        not isinstance(where, list)
        or not where
        or not all(isinstance(p, str) and p in research.PLACES for p in where)
    ):
        await _research_frame(gw, connection, "research.error", {
            "error": f"research where must be a non-empty list of {', '.join(research.PLACES)}",
        })
        return
    selection = message.get("selection")
    if selection is not None and selection not in research.SELECTIONS:
        await _research_frame(gw, connection, "research.error", {
            "error": f"research selection must be one of {', '.join(research.SELECTIONS)}",
        })
        return
    depth = message.get("depth")
    if depth is not None and depth not in research.DEPTHS:
        await _research_frame(gw, connection, "research.error", {
            "error": f"research depth must be one of {', '.join(research.DEPTHS)}",
        })
        return
    where = list(dict.fromkeys(where)) if where is not None else None
    # The research lane's own token reads untrusted pages: it must never start
    # a vault search. The engine's `research_private` asks the owner first and
    # then connects as the gateway.
    if "vault" in (where or ()) and client.principal not in (COCKPIT, GATEWAY):
        await _research_frame(gw, connection, "research.error", {
            "error": "the private vault is only searched from the cockpit "
                     "or the engine after approval",
        })
        return
    # The task is created — and so claims the "one run at a time" slot —
    # before anything here awaits. Sending `research.started` first and
    # scheduling the task after would leave a gap where a second
    # `research.run`, arriving while that send is in flight, reads
    # `_research_task` as still empty and starts a race instead of a
    # refusal.
    gw._research_turn = gw._turn if client.principal != COCKPIT else None
    # The tool's answer ends the turn as the run begins, so the end has to reach the talk itself.
    talk = gw._talk_id if gw._research_turn is not None else None
    gw._research_task = asyncio.create_task(
        _run_research(gw, question, sources, where, selection, depth, talk,
                      asked_by="owner" if client.principal == COCKPIT else "",
                      from_talk=client.principal != COCKPIT)
    )
    await gw.emit(
        gw.translator.research(True)
        + [event(AG.CUSTOM, gw.translator.session_id,
                 name="research.started",
                 value={"question": question, "where": where, "depth": depth or "normal"})]
    )


@handles("research.stop")
async def on_research_stop(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    if gw._research_task is not None:
        gw._research_task.cancel()


async def _cloud_purpose(gw, pick: str) -> tuple[str, str]:
    """The purpose of the cloud model ``pick`` names, and why it cannot run research: both ""
    when the pick is no cloud or subscription model."""
    cannot = "The picked model cannot do research"
    tier = None
    if pick.startswith(choices.TIER):
        name = pick.removeprefix(choices.TIER)
        tier = next((t for t in await asyncio.to_thread(coding.tiers)
                     if t.get("name") == name), None)
        if tier is None:  # the list reads empty when it could not be read
            return "", "The picked model could not be looked up"
        kind = choices.tier_kind(tier)
        if kind != "cloud":
            return "", "" if kind == "local" else cannot
    elif not pick.startswith(models.CLOUD_PREFIX):
        return "", ""
    try:
        cloud = await sources.cloud_options(gw.config)
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("research could not read the cloud models: %s", exc)
        return "", "The cloud models could not be read"
    if not cloud["configured"]:
        return "", ("Privacy mode keeps cloud models off" if cloud["local_only"]
                    else "No cloud key is set")
    if tier is None:
        purpose = pick.removeprefix(models.CLOUD_PREFIX)
    else:  # only among research's own purposes: another one may be set to the same model
        purpose = choices.route_for(tier, {"routes": [
            r for r in cloud["routes"] if r["purpose"] in research.ESCALATABLE]})
    return (purpose, "") if purpose in research.ESCALATABLE else ("", cannot)


async def _run_research(
    gw, question: str, sources: int, where: list[str] | None, selection: str | None = None,
    depth: str | None = None, talk: str | None = None, asked_by: str = "",
    from_talk: bool = False,
) -> None:
    """The run itself, off the message handler so the socket stays live for it.

    A crashed or slow CLI ends the run with `research.error` rather than
    raising: the surface stays up and the orb comes back off `research`
    either way, which a raised exception here would not do.
    """
    private = "vault" in (where or ())
    # Its question may carry what the talk read, as a chat turn's would (pronis D.129). Only a
    # turn of the open talk is known to have read nothing: an @jarvis answer, open or in the
    # background, holds other people's messages.
    secret = from_talk and (
        talk is None or chats.jarvis_running()
        or bool(gw._talk_meta.get("secret") or gw._talk_meta.get("local_only")))
    # A run Talk started (the engine's `research` tool) is Talk's work: under a limit that rules
    # out models paid per token, the run skips its ranking and any cloud model set for research. A run the owner starts from
    # the Research panel is his own and not limited.
    local_models = from_talk and ceiling.read() in (ceiling.LOCAL, ceiling.SUBSCRIPTION)

    async def note(text: str) -> None:
        if talk is not None:
            await chat_area.note_talk(gw, talk, text)

    async def step(text: str) -> None:
        shown = event(AG.CUSTOM, gw.translator.session_id,
                      name="research.progress", value={"text": text})
        if private:  # a step names the note it reads; only the cockpit reads it
            shown["redacted"] = {"text": "Private research step"}
        await gw.emit([shown])

    try:
        # The header's pick makes every call of the run, like the chat's (2026-11-11); each time
        # it cannot, the run says so rather than switching silently.
        await gw._place_pick(gw._pick)
        pick = gw._effective_pick()
        purpose, why = "", ""
        if gw._pick and not pick:
            why = ("The picked model's computer is not running it" if gw._within_limit(gw._pick)
                   else "The picked model is outside the Talk limit")
        elif pick == choices.BEST:
            why = "Best chooses a model for the chat only"
        elif secret or (private and pick.startswith(choices.SHARED)):
            from surface.gateway import _leaves_box  # gateway -> agents: a cycle at import time
            # The notes it reads go no further than a talk that read them may (the Sharing panel).
            if await _leaves_box(pick, gw.config):
                pick = ""
                why = ("The question may carry private notes or messages, which stay off the"
                       " picked model" if secret else
                       "The picked model could send your notes to someone else's computer")
        if not why:
            purpose, why = await _cloud_purpose(gw, pick)
        if purpose and any(place != "web" for place in where or ()):
            purpose, why = "", "This run reads your own files, which stay off cloud models"
        if purpose:
            where = ["web"]
            await step("The picked cloud model does this run, so it reads the web only.")
        elif why:
            await step(f"{why}, so the local model answers.")

        async def ask() -> dict:
            return await research.run(
                question, sources=sources, where=where, selection=selection, depth=depth,
                model=pick if pick.startswith((choices.BOX, choices.SHARED)) else None,
                # "" for a pick, a private talk or a step that said local: no setting may undo it.
                escalate=purpose or ("" if pick or why or secret else None),
                on_progress=step, asked_by=asked_by, local_models=local_models,
            )

        try:
            result = await ask()
        except Exception as exc:  # noqa: BLE001 - only the proxy's silence is tried again
            if purpose and _REFUSED.search(str(exc)):
                raise research.ResearchError(
                    "The cloud model refused this run. Its budget may be spent: pick another"
                    f" model in the header, or wait for the budget to reset. ({exc})") from exc
            if _REFUSED.search(str(exc)) or not any(mark in str(exc) for mark in _PASSING):
                raise
            logger.warning("research.run failed, trying again once: %s", exc)
            # A progress step, not an error: the run still counts as going until the retry ends.
            await step(f"The model did not answer. Trying again in {RETRY_S // 60} minutes.")
            await asyncio.sleep(RETRY_S)  # Stop cancels the task here too, and ends it as Stopped
            result = await ask()
    except asyncio.CancelledError:
        await gw.emit(gw.translator.research(False) + [event(
            AG.CUSTOM, gw.translator.session_id, name="research.error",
            value={"error": "Stopped."},
        )])
        await note("Research stopped.")
        return
    except Exception as exc:  # noqa: BLE001 - a crashed CLI must not kill the socket
        logger.warning("research.run failed: %s", exc)
        failed = event(AG.CUSTOM, gw.translator.session_id,
                       name="research.error", value={"error": str(exc)})
        if private:  # an error can quote the vault; only the cockpit reads it
            failed["redacted"] = {"error": "private research failed"}
        await gw.emit(gw.translator.research(False) + [failed])
        # Talks reach the other box: a vault run's error, which can quote the vault, stays out.
        await note("Private research failed. The Research panel has the reason." if private
                   else f"Research failed: {str(exc)[:NOTE_CHARS]}")
        if private:
            await gw._announce("Private research failed", question, urgency=2,
                                 opens={"surface": "research"})
        else:
            await gw._announce("Research failed", f"{question}\n\n{exc}", urgency=2,
                                 opens={"surface": "research"})
        return
    # Broadcast: the finished panel is the one part every attached body
    # should show, and `state.REPLAYED_CUSTOM` already carries
    # `a2ui.panel`, so a client that reconnects later gets it back free.
    thread = gw.translator.session_id
    # Only a panel that is actually there is broadcast. A `null` value would
    # reach every attached body and render as the catalog's unknown-node
    # placeholder — a visible artifact in everyone's window for a run that
    # otherwise succeeded, and the asking client still gets the whole
    # payload below either way.
    panel = result.get("panel")
    # A vault run's text reaches the cockpit alone (`_view` hands everyone else,
    # the log and the replay the `redacted` twin).
    if isinstance(panel, dict):
        # `source` keeps it off the Activity list: the "Research finished" notice is its line there.
        shown = event(AG.CUSTOM, thread, name="a2ui.panel", value=panel, source="research")
        if private:
            shown["redacted"] = {"type": "panel", "title": "Private research"}
        await gw.emit([shown])
    done = event(AG.CUSTOM, thread, name="research.done", value=result)
    if private:
        done["redacted"] = {"private": True}
    await gw.emit(gw.translator.research(False) + [done])
    answer = "" if private else _answer(question, result)
    if answer and talk is not None:
        # The tool's reply ended the turn as the run began, so the answer is the run's to give:
        # a reply the next turn carries to the model, as a coding run's report is (`say_in_talk`).
        await chat_area.say_in_talk(gw, talk, f"research-{uuid.uuid4().hex[:12]}", answer)
    else:
        await note("Private research finished. It is in the Research panel." if private
                   else f"Research finished: {_landed(question, result)}")
    # A run takes minutes and outlives the reply that started it, so the
    # owner is somewhere else when it lands. `research.done` reaches an
    # attached body that renders panels and nobody else; a notification is
    # what the avatar actually draws (2026-09-14). Same door a desktop
    # `Notify` comes through, so it replays on reconnect like any other.
    # A double-click on its Activity line opens the page itself; a private
    # run's slug stays off the log, so that line opens the panel alone.
    if private:
        await gw._announce("Private research finished", question,
                             opens={"surface": "research"})
    else:
        await gw._announce("Research finished", _landed(question, result),
                             opens={"surface": "research",
                                    "slug": str(result.get("slug") or "")})


async def _research_frame(gw, connection: ServerConnection, name: str, value: dict) -> None:
    """One private CUSTOM frame to the asking client, quiet if it has since disconnected.

    `research.run` can take minutes; the page that asked is free to close
    in the meantime, and a dead socket here is not this gateway's problem
    to raise — same suppression `_pump_partials` uses for the same reason.
    """
    with contextlib.suppress(ConnectionClosed):
        await connection.send(json.dumps(
            gw.stamp(event(AG.CUSTOM, gw.translator.session_id, name=name, value=value))
        ))


#: A run's notice opens the Run ledger, which lists every coding run (the launcher keeps no list).
CODER_OPENS = {"surface": "ledger"}


def _answer(question: str, result: dict) -> str:
    """What a finished run says in the talk that asked: its digest, each finding with its page,
    then what landed. Empty when the run found nothing to say, so the talk gets the bare note."""
    digest = str(result.get("digest") or "").strip()
    claims = [c for c in result.get("claims") or [] if isinstance(c, dict) and c.get("text")]
    if not digest and not claims:
        return ""
    lines = [digest, ""] if digest else []
    for n, claim in enumerate(claims[:ANSWER_CLAIMS], 1):
        url = str(claim.get("url") or "")
        lines.append(f"{n}. {claim['text']}" + (f" ([source]({url}))" if url else ""))
    if claims:
        lines.append("")
    lines.append(f"{_landed(question, result)} The whole page is in the Research panel.")
    return "\n".join(lines)


def _landed(question: str, result: dict) -> str:
    """The body of the notification a finished research run announces itself with.

    Title and source count, never the page: a toast the owner reads in passing
    says what landed and how well cited it is, and the page itself is already on
    every surface as a panel."""
    title = str(result.get("title") or question)
    sources = result.get("sources")
    count = len(sources) if isinstance(sources, list) else 0
    cited = f"{count} source{'' if count == 1 else 's'}"
    if result.get("unverified"):
        cited += ", some claims unverified"
    dropped = result.get("dropped")
    if isinstance(dropped, list) and dropped:
        cited += f", {len(dropped)} left out, the model took too long"
    return f"{title} ({cited})."
