"""The OpenJarvis feeds and the budget poll, as async iterators the gateway ignores the shape of.

All are thin: everything shape-related lives in `translate`, so the tests drive
the translator with a fake source and no engine has to be running.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

import httpx
import websockets

from surface import agent_spend as spend
from surface import caps, ceiling, choices, dreamfile, llm, privacy, subscription
from surface.agent_spend import run_totals
from surface.config import COCKPIT, GATEWAY, SURFACE, Config, token_for
from surface.models import CLOUD_PREFIX
from surface.pronis_env import env as read_env

logger = logging.getLogger(__name__)

RECONNECT_DELAY = 2.0
#: Names a chat turn to the engine, for `/v1/chat/stop`.
TURN_HEADER = "x-pronis-turn"
#: The cockpit talk a turn belongs to, and its saved mark that the talk read the owner's
#: notes; the engine keys the talk's taint and its one-approval note reads on them
#: (EvolveJarvis `security/talk_scope.py`).
TALK_HEADER = "x-pronis-talk"
TALK_SECRET_HEADER = "x-pronis-talk-secret"
#: Tools the owner switched off in Talk's tools menu, comma-separated (EvolveJarvis
#: `talk_scope.TOOLS_OFF_HEADER`): the engine neither offers nor runs them this turn.
TOOLS_OFF_HEADER = "x-pronis-tools-off"
STOP_TIMEOUT_S = 5.0
POLL_INTERVAL = 2.0

# RULES.md fixes the context proxy's port; it is not an owner knob.
CONTEXT_URL = "http://127.0.0.1:18701"
#: The `PRONIS_RUN_PARENT` a cockpit subscription turn runs under, which tags its
#: `runs.jsonl` row so the Trust panel can count chat apart from coding runs.
SUBSCRIPTION_PARENT = "surface-chat"

# What goes in the chat request's required `model` field when the caller sends
# none and the engine cannot say what it is running. Only a last resort: the
# engine's MultiEngine routes *by model name* and refuses a name it does not
# own ("Model 'local' not found in any engine"), so the real name is asked for
# below and this stands in only when that question fails.
CHAT_MODEL = "local"
#: The engine's own answer to "what are you running" (`/v1/info`), asked once
#: and kept: it is the backend's configuration, which does not change under a
#: running server, and asking per turn would put a round-trip in front of every
#: reply.
_engine_model: str | None = None

# Copied, not imported: a sidecar may not depend on the composition. The source is
# `background/trust.py` — TRUST_TABLE's `daily_tokens` per dial, and
# SOFT_BUDGET_RATIO. Change them there first, then here.
DAILY_TOKENS: dict[str, int | None] = {
    "observer": 20_000, "assistant": 150_000, "partner": 750_000,
    # None is the table's own value, not a gap: Experimental has no daily
    # stop. A dial missing from this mapping is a dial this copy does not
    # know, which is a different thing — `budget_frame` tells the two apart
    # by membership, never by the value.
    "experimental": None,
}
#: The dial's money lives in `caps.py`: three caps per level (per task, per
#: day, per month), preset from the same table and edited by the owner in
#: `dream.toml`'s `[operator.budget.<dial>]`.
SOFT_BUDGET_RATIO = 0.8
CLOUD_FIELDS = ("spent_today_usd", "spent_this_month_usd", "configured", "allow_auto",
                "local_only", "strict", "other_boxes")


async def bus_events(config: Config) -> AsyncIterator[dict]:
    """`/v1/agents/events` frames, reconnecting forever.

    A reconnect loses events by design — the gateway's next snapshot is the
    truth, so there is nothing to replay.
    """
    # ws_bridge authenticates over the WebSocket subprotocol, not a header.
    subprotocols = [config.openjarvis_key] if config.openjarvis_key else None
    while True:
        try:
            async with websockets.connect(
                config.events_url, subprotocols=subprotocols
            ) as connection:
                async for raw in connection:
                    try:
                        yield json.loads(raw)
                    except ValueError:
                        logger.warning("bus frame was not JSON, dropped")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the engine restarting is normal
            logger.info("bus disconnected (%s); retrying", exc)
        await asyncio.sleep(RECONNECT_DELAY)


async def chat_reasoning(
    config: Config, *, transport: httpx.AsyncBaseTransport | None = None
) -> AsyncIterator[dict]:
    """context's reasoning of the chat lane as it is written, reconnecting forever.

    Only the cockpit's backend may read it. A reconnect loses what was written meanwhile:
    it shows the model working, and the reply does not depend on it.
    """
    headers = {"Authorization": f"Bearer {token_for(config.tokens, SURFACE)}"}
    url = f"{llm.CONTEXT_URL}/v1/chat/reasoning"
    while True:
        try:
            async with httpx.AsyncClient(timeout=None, transport=transport) as client:
                async with client.stream("GET", url, headers=headers) as response:
                    response.raise_for_status()
                    async for line in response.aiter_lines():
                        if line.startswith("data:"):
                            yield {"type": "chat_reasoning", "data": json.loads(line[5:])}
        except asyncio.CancelledError:
            raise
        except (httpx.HTTPError, ValueError) as exc:
            logger.info("reasoning stream down (%s); retrying", exc)
        await asyncio.sleep(RECONNECT_DELAY)


async def poll_approvals(
    config: Config, *, transport: httpx.BaseTransport | None = None
) -> AsyncIterator[dict]:
    """`/v1/approvals/pending`, diffed every `POLL_INTERVAL`s into bus-shaped frames.

    Fallback for when the bus does not carry approval events: `ws_bridge`
    forwards only a fixed event-type whitelist over `/v1/agents/events`, and
    approvals are not in it. The endpoint lists only what is still pending, so
    a resolution this loop notices by disappearance carries no status — the
    surface's own `resolve_approval` POST is what knows the real outcome.
    """
    seen: dict[str, dict] = {}
    url = f"{config.openjarvis}/v1/approvals/pending"
    headers = {"Authorization": f"Bearer {config.openjarvis_key}"} if config.openjarvis_key else {}
    async with httpx.AsyncClient(timeout=10.0, transport=transport) as client:
        while True:
            try:
                response = await client.get(url, headers=headers)
                response.raise_for_status()
                actions = {a["id"]: a for a in response.json().get("actions") or []}
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the engine restarting is normal
                logger.info("approvals poll failed (%s); retrying", exc)
                await asyncio.sleep(POLL_INTERVAL)
                continue
            for action_id, action in actions.items():
                if action_id not in seen:
                    yield {"type": "approval_requested", "data": dict(action)}
            for action_id in seen.keys() - actions.keys():
                yield {"type": "approval_resolved", "data": {"id": action_id, "status": "resolved"}}
            seen = actions
            await asyncio.sleep(POLL_INTERVAL)


def unsafe_unlocked() -> bool:
    """Whether `pronis trust unlock-unsafe` has run on this box.

    The path restates `background/trust.py`'s `unsafe_flag` (this venv has no package of the composition).
    """
    return Path(read_env("PRONIS_UNSAFE_UNLOCK_FILE", "~/.config/pronis/unsafe-unlocked")).expanduser().exists()


def read_dial(path: str) -> str | None:
    """The owner's trust dial out of the composition's `dream.toml` and his overlay, or None.

    The dial is the owner's, so the surface reports what it finds and never
    substitutes a default: an unreadable file means "unknown", not "observer".
    """
    try:
        document = dreamfile.load(path)
    except (OSError, ValueError):
        return None
    for keys in (("operator", "gates", "dial"), ("operator", "dial"), ("dial",)):
        node: object = document
        for key in keys:
            node = node.get(key) if isinstance(node, dict) else None
        if isinstance(node, str):
            value = node.strip().lower()
            # An unlocked-never box left on unsafe runs as partner: every reader of the dial lands here.
            return "partner" if value == "experimental" and not unsafe_unlocked() else value
    return None


def budget_mode(
    used: object, allowance: float | None, *, unlimited: bool = False
) -> str | None:
    """`trust.py`'s `daily_budget_mode`: a soft line at the ratio, a hard stop at the allowance.

    Reads tokens against `daily_tokens` and dollars against `daily_usd` — the
    two allowances have the same soft-then-hard shape, so they share this.
    None means the mode is unknown: an unreadable dial, or a spend figure that
    never arrived. A dial with no allowance is not unknown: it is "normal" for
    good, which is what `unlimited` says.
    """
    if unlimited:
        return "normal"
    if allowance is None or not isinstance(used, int | float) or isinstance(used, bool):
        return None
    if used >= allowance:
        return "blocked"
    if used >= allowance * SOFT_BUDGET_RATIO:
        return "terse"
    return "normal"


def budget_frame(
    spent: dict,
    ledger: dict,
    dial: str | None,
    overrides: dict | None = None,
    agents: dict | None = None,
    runs: dict | None = None,
    usage: dict | None = None,
) -> dict:
    """The two context bodies plus the dial's own money, as one bus-shaped frame.

    `caps` is what this level may spend per task, per day and per month — the
    level's preset, with the owner's own number wherever he set one, and
    `caps_set_here` names which of the three those are so the panel can say so.
    `daily_tokens` is the separate token stop, which Experimental alone does
    without. `spent_usd` and `spent_month_usd` are the day's money: the fenced
    ledger context judges an escalation against, plus the part of the coder
    lane's runs that ledger does not already hold. `usd_mode` is graded on that
    sum, and the fenced figure stays readable on its own in `cloud`.

    `runs` is what the composition spent driving agents itself — the coder
    lane's own record of every run it launched (`agent_spend.run_totals`). Only
    its `unfenced_today_usd` joins `spent_usd`: since D.43 an `omp` run is a
    fenced row as well, and adding the whole figure would charge it twice.

    `agents` is the owner's interactive Claude Code, priced the same way, and
    stays out of `spent_usd` entirely — it is not work this box decided to do,
    and no cap governs it.

    `spent_usd` is therefore wider than what `Ledger.over_cap` enforces. That is
    deliberate and one-directional: the panel may show the owner money the fence
    cannot refuse, but nothing here can refuse a call, because a number derived
    from a file on disk must never be able to stop the engine's own escalation.
    """
    daily_tokens = DAILY_TOKENS.get(dial or "")
    # A known dial whose entry is None has no daily stop; an unknown dial
    # reads the same way here, and the panel must not say "no limit" about a
    # dial it could not identify.
    unlimited = daily_tokens is None and dial in DAILY_TOKENS
    tokens_spent = spent.get("tokens_spent")
    money = caps.caps_for(dial, overrides)
    in_force = money["caps"] or {}
    daily_usd = in_force.get("per_day_usd")
    runs = runs or {}
    # A ledger context could not answer leaves `spent_today_usd` missing,
    # and a missing figure must stay missing rather than become the runs alone:
    # the panel says "stale", never a total that is short by the fenced half.
    fenced_today = ledger.get("spent_today_usd")
    fenced_month = ledger.get("spent_this_month_usd")
    spent_usd = (
        None if fenced_today is None else fenced_today + (runs.get("unfenced_today_usd") or 0.0)
    )
    spent_month_usd = (
        None if fenced_month is None
        else fenced_month + (runs.get("unfenced_this_month_usd") or 0.0)
    )
    return {
        "type": "budget",
        "data": {
            "day": spent.get("day"),
            "tokens_spent": tokens_spent,
            "dial": dial,
            "unsafe_unlocked": unsafe_unlocked(),
            "daily_tokens": daily_tokens,
            "unlimited": unlimited,
            "caps": money["caps"],
            "caps_set_here": money["set_here"],
            "cap_fields": list(caps.FIELDS),
            "daily_usd": daily_usd,
            "spent_usd": None if spent_usd is None else round(spent_usd, 4),
            "spent_month_usd": None if spent_month_usd is None else round(spent_month_usd, 4),
            "usd_mode": budget_mode(spent_usd, daily_usd),
            "soft_ratio": SOFT_BUDGET_RATIO,
            "mode": budget_mode(tokens_spent, daily_tokens, unlimited=unlimited),
            "cloud": {field: ledger.get(field) for field in CLOUD_FIELDS},
            # What privacy.env holds; `cloud` above says what the running proxy applies.
            "privacy": _privacy_chosen(),
            "runs": runs,
            # The subscription's open usage windows and the owner's limit (subscription.py).
            "subscription": usage or {},
            "agents": agents or {},
        },
    }


def _privacy_chosen() -> str | None:
    """None when the file cannot be read: the panel then says so rather than guessing."""
    try:
        return privacy.chosen()
    except privacy.PrivacyError as exc:
        logger.warning("%s", exc)
        return None


async def poll_budget(
    config: Config,
    *,
    transport: httpx.BaseTransport | None = None,
    agent_spend: Callable[[], dict] | None = None,
    run_spend: Callable[[], dict] | None = None,
) -> AsyncIterator[dict]:
    """context's token counter and cloud ledger, every `budget_poll_s`s, as one frame.

    The bearer is this sidecar's own token — principal `surface`, which
    context admits on the proxy and metering routes and refuses on the
    cloud escalation lane (that one is the gateway's). The dial and its
    allowance do not travel on either endpoint —
    they come off `dream.toml` and the table copied above, because the composition is
    not importable from here. A failed poll yields nothing and retries, like
    `poll_approvals`: a budget the surface cannot read is stale, never zero.

    The agents' own spend comes off their transcripts rather than an endpoint,
    and the first pass reads a whole month of them (2.2s over 46MB on
    2026-09-18, milliseconds per pass after that) — so it runs in a thread, or
    the terminals and the avatar stall behind the first budget poll. It is
    injectable for the same reason the HTTP transport is: the default reads the
    owner's real `~/.claude`, which no test may depend on.
    """
    bearer = token_for(config.tokens, SURFACE)
    headers = {"Authorization": f"Bearer {bearer}"}
    read_agents = agent_spend or spend.SHARED.totals
    read_runs = run_spend or run_totals
    async with httpx.AsyncClient(timeout=10.0, transport=transport) as client:
        while True:
            began = time.monotonic()
            try:
                spent = await client.get(f"{CONTEXT_URL}/v1/tokens/spent", headers=headers)
                spent.raise_for_status()
                ledger = await client.get(f"{CONTEXT_URL}/v1/cloud/ledger", headers=headers)
                ledger.raise_for_status()
                frame = budget_frame(
                    spent.json(),
                    ledger.json(),
                    read_dial(config.dream_toml),
                    caps.read_overrides(config.dream_toml),
                    await asyncio.to_thread(read_agents),
                    await asyncio.to_thread(read_runs),
                    await asyncio.to_thread(subscription.view, config.dream_toml),
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - context restarting is normal
                logger.info("budget poll failed (%s); retrying", exc)
                await asyncio.sleep(config.budget_poll_s)
                continue
            if began < privacy.switched_at:
                continue  # read the proxy a switch has since restarted: ask again, not publish
            yield frame
            await asyncio.sleep(config.budget_poll_s)


#: The orb's own poll. Short, because it is one `tmux list-windows` against a
#: socket on this box and the thing it tracks is a human watching a terminal.
TERMINAL_POLL_INTERVAL = 2.0


async def poll_terminal_activity(
    *, interval: float = TERMINAL_POLL_INTERVAL
) -> AsyncIterator[dict]:
    """`terminal_activity` frames, emitted only when busy-ness changes.

    A coding agent launched from the cockpit runs beside the engine rather than
    through it, so no engine event ever mentions it and the avatar sat at
    "idle" for the length of a session. This is the missing signal, and it is
    read from tmux rather than from the agent: whether any session this surface
    launched has written to its window recently.
    """
    from surface import terminal

    busy = None
    while True:
        try:
            current = bool(terminal.active_sessions())
        except terminal.TerminalError:
            current = busy  # tmux did not answer: the orb keeps what it showed
        if current != busy:
            busy = current
            yield {"type": "terminal_activity", "data": {"busy": current}}
        await asyncio.sleep(interval)


async def resolve_approval(
    config: Config,
    action_id: str,
    decision: str,
    *,
    always: bool = False,
    message: str = "",
    transport: httpx.BaseTransport | None = None,
) -> dict:
    """The surface's own answer: POST to the existing `/v1/approvals/{id}/...` REST.

    Never an AG-UI event — the client's decision reaches the engine as a plain
    POST, same as any other approvals-UI caller. `message` rides a denial only:
    it is what the asking agent is told to do instead. Sent as the cockpit, never
    under `openjarvis_key`: only the owner's socket reaches this, and the engine
    checks the named `cockpit` principal for always-ask tools and private model
    consent. Agent children hold `surface`, not the owner's approval token.
    """
    if decision not in ("approve", "deny"):
        raise ValueError(f"unknown approval decision: {decision!r}")
    url = f"{config.openjarvis}/v1/approvals/{action_id}/{decision}"
    if decision == "approve":
        body = {"always": always}
    else:
        body = {"message": message} if message else None
    headers = {"Authorization": f"Bearer {token_for(config.tokens, COCKPIT)}"}
    async with httpx.AsyncClient(timeout=10.0, transport=transport) as client:
        response = await client.post(url, json=body, headers=headers)
        response.raise_for_status()
        return response.json()


async def read_policy(
    config: Config, *, transport: httpx.BaseTransport | None = None
) -> dict:
    """The engine's `/v1/policy`: what an outside coding agent's tool calls are judged by.

    The live approval bars and every remembered `agent_tool_call` rule, read with the
    same key as every other engine call here.
    """
    headers = {"Authorization": f"Bearer {config.openjarvis_key}"} if config.openjarvis_key else {}
    async with httpx.AsyncClient(timeout=10.0, transport=transport) as client:
        response = await client.get(f"{config.openjarvis}/v1/policy", headers=headers)
    return _engine_answer(response)


async def write_policy(
    config: Config, what: str, body: dict, *, transport: httpx.BaseTransport | None = None
) -> dict:
    """`POST /v1/policy/rules` or `/v1/policy/bar`, as the cockpit.

    Never under `openjarvis_key`: that is the surface token, which the metered
    terminal's child also holds, and the engine refuses it a policy write on purpose.
    """
    if what not in ("rules", "bar"):
        raise ValueError(f"unknown policy write: {what!r}")
    headers = {"Authorization": f"Bearer {token_for(config.tokens, COCKPIT)}"}
    async with httpx.AsyncClient(timeout=10.0, transport=transport) as client:
        response = await client.post(
            f"{config.openjarvis}/v1/policy/{what}", json=body, headers=headers
        )
    return _engine_answer(response)


#: How long the engine's mail answer is reused: each ask is an IMAP login per account.
MAIL_TTL_S = 240.0
_mail: tuple[float, dict] | None = None


#: Messages this process marked read (`mark_seen`), as (account, uidvalidity, uid).
_marked: set[tuple[str, str, str]] = set()


def engine_mail(config: Config, *, unread: int | None = None,
                transport: httpx.BaseTransport | None = None) -> dict:
    """The engine's `/v1/mail/recent` as the cockpit, the only principal it answers
    (`mail_read_principals`), stamped with when it was fetched. Synchronous: the
    gateway calls it from the Morning read's thread. `unread` asks instead for that
    many of each account's newest unread messages (the mail rating's read), never cached."""
    global _mail
    if unread is None and _mail and time.monotonic() - _mail[0] < MAIL_TTL_S:
        return _mail[1]
    headers = {"Authorization": f"Bearer {token_for(config.tokens, COCKPIT)}"}
    params = {"unseen": "true", "limit": str(unread)} if unread is not None else {}
    # Every account's newest messages are fetched over IMAP before the engine answers:
    # a deep unread read is hundreds of messages per account.
    with httpx.Client(timeout=120.0 if unread is None else 900.0, transport=transport) as client:
        response = client.get(f"{config.openjarvis}/v1/mail/recent", headers=headers,
                              params=params)
    value = {**_engine_answer(response), "fetched": datetime.now(UTC).isoformat()}
    if unread is None:
        _mail = (time.monotonic(), value)
    return value


def engine_read(account: str, uidvalidity: str, uid: str) -> bool:
    """Whether this process has seen that message read: opened here (`mark_seen`), or read
    in the last `engine_mail` answer, which another client's reading reaches within
    `MAIL_TTL_S`."""
    if (account, uidvalidity, uid) in _marked:
        return True
    return any(m.get("read") is True and (m.get("uid"), m.get("uidvalidity")) == (uid, uidvalidity)
               for a in (_mail[1].get("accounts") or [] if _mail else [])
               if a.get("account") == account for m in a.get("messages") or [])


def connect_mail(
    config: Config, message: dict, *, transport: httpx.BaseTransport | None = None
) -> dict:
    """One more IMAP account, through the engine's own connect route, which logs in
    before it stores anything and then backfills the inbox into its knowledge store."""
    global _mail
    email, password, host = (message.get(k) for k in ("email", "password", "host"))
    if not isinstance(email, str) or not 3 <= len(email.strip()) <= 254 or "@" not in email:
        raise ValueError("an email address is required")
    if not isinstance(password, str) or not password.strip() or len(password) > 1024:
        raise ValueError("a password is required")
    if host is not None and (not isinstance(host, str) or len(host) > 253):
        raise ValueError("the server must be a host name")
    body = {"email": email.strip(), "password": password,
            **({"host": host.strip()} if host and host.strip() else {})}
    headers = {"Authorization": f"Bearer {token_for(config.tokens, COCKPIT)}"}
    with httpx.Client(timeout=60.0, transport=transport) as client:
        response = client.post(f"{config.openjarvis}/v1/connectors/imap/connect",
                               json=body, headers=headers)
    answer = _engine_answer(response)
    _mail = None
    return {"account": body["email"], "connected": bool(answer.get("connected"))}


def mark_seen(
    config: Config, message: dict, *, transport: httpx.BaseTransport | None = None
) -> dict:
    """One opened message marked read on its server, through the engine's
    `/v1/mail/seen`; the cached answer learns it too, so the next read agrees."""
    fields = ("connector", "account", "uid", "uidvalidity")
    body = {k: message.get(k) for k in fields}
    if not all(isinstance(v, str) and 0 < len(v) <= 254 for v in body.values()) \
            or not (body["uid"].isdigit() and body["uidvalidity"].isdigit()):
        raise ValueError("a message is named by connector, account, uid and uidvalidity")
    headers = {"Authorization": f"Bearer {token_for(config.tokens, COCKPIT)}"}
    with httpx.Client(timeout=60.0, transport=transport) as client:
        response = client.post(f"{config.openjarvis}/v1/mail/seen", json=body, headers=headers)
    _engine_answer(response)
    _marked.add((body["account"], body["uidvalidity"], body["uid"]))
    for account in (_mail[1].get("accounts") or []) if _mail else []:
        if account.get("account") == body["account"]:
            for m in account.get("messages") or []:
                if (m.get("uid"), m.get("uidvalidity")) == (body["uid"], body["uidvalidity"]):
                    m["read"] = True
    return {"seen": True, "uid": body["uid"]}


def _engine_answer(response: httpx.Response) -> dict:
    """The body, or the engine's own `detail` as the error the panel shows."""
    if response.is_error:
        try:
            detail = response.json().get("detail")
        except (ValueError, AttributeError):
            detail = None
        detail = detail or response.text[:200]
        raise RuntimeError(f"engine answered {response.status_code}: {detail}")
    return response.json()


def parse_sse(buffer: str) -> tuple[str | None, str] | None:
    """One SSE frame → `(event name or None, data)`; None for `[DONE]` and comments.

    The chat path frames unnamed `data:` lines on `/v1/chat/completions`, and
    named `event:` lines on the managed-agent route and under
    `server.stream_events`. Both arrive here.
    """
    name: str | None = None
    data: list[str] = []
    for line in buffer.splitlines():
        if line.startswith("event:"):
            name = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].strip())
    if not data:
        return None
    return name, "\n".join(data)


async def engine_model(
    config: Config, *, transport: httpx.BaseTransport | None = None
) -> str:
    """What the engine says it is running, asked once, `CHAT_MODEL` if it will not say."""
    global _engine_model
    if _engine_model is not None:
        return _engine_model
    headers = {}
    if config.openjarvis_key:
        headers["Authorization"] = f"Bearer {config.openjarvis_key}"
    try:
        async with httpx.AsyncClient(timeout=10.0, transport=transport) as client:
            response = await client.get(f"{config.openjarvis}/v1/info", headers=headers)
            response.raise_for_status()
            model = str(response.json().get("model") or "")
    except Exception as exc:
        logger.warning("engine would not name its model (%s), sending %r", exc, CHAT_MODEL)
        model = ""
    # Not cached when it failed: the engine may be starting, and one turn early
    # must not fix the wrong name for the life of the process.
    if not model:
        return CHAT_MODEL
    _engine_model = model
    return model


async def engine_tools(
    config: Config, *, transport: httpx.BaseTransport | None = None
) -> list[dict] | None:
    """The tools the engine's chat agent offers, `{name, about, group}` each, or None when the
    engine will not say. Asked each time: an engine restart or an MCP reload changes them.
    A short timeout, since every model menu waits on it."""
    headers = {}
    if config.openjarvis_key:
        headers["Authorization"] = f"Bearer {config.openjarvis_key}"
    try:
        async with httpx.AsyncClient(timeout=3.0, transport=transport) as client:
            response = await client.get(f"{config.openjarvis}/v1/info", headers=headers)
            response.raise_for_status()
            listed = response.json().get("tools")
    except (httpx.HTTPError, ValueError) as exc:
        logger.info("engine would not list its tools (%s)", exc)
        return None
    if not isinstance(listed, list):
        return None
    return [{"name": t["name"], "about": str(t.get("about") or ""),
             "group": str(t.get("group") or "other")} for t in listed
            if isinstance(t, dict) and isinstance(t.get("name"), str) and t["name"]]


def forget_engine_model() -> None:
    """Drop the cached answer — the backend was just restarted onto another GGUF."""
    global _engine_model
    _engine_model = None


async def cloud_mode(
    config: Config, *, transport: httpx.BaseTransport | None = None
) -> dict:
    """The ledger's privacy fields once, read right after a switch restarted the proxy."""
    headers = {"Authorization": f"Bearer {token_for(config.tokens, SURFACE)}"}
    async with httpx.AsyncClient(timeout=10.0, transport=transport) as client:
        response = await client.get(f"{CONTEXT_URL}/v1/cloud/ledger", headers=headers)
        response.raise_for_status()
        body = response.json()
    return {field: body.get(field) for field in ("local_only", "strict")}


async def cloud_options(
    config: Config, *, transport: httpx.BaseTransport | None = None
) -> dict:
    """The cloud lane as the picker needs it: is it usable, and what are its purposes.

    Off the same `/v1/cloud/ledger` body the budget poll already reads, under the same
    `surface` principal — reading the routes is not escalating on them.
    """
    headers = {"Authorization": f"Bearer {token_for(config.tokens, SURFACE)}"}
    async with httpx.AsyncClient(timeout=10.0, transport=transport) as client:
        response = await client.get(f"{CONTEXT_URL}/v1/cloud/ledger", headers=headers)
        response.raise_for_status()
        body = response.json()
    return {
        "configured": bool(body.get("configured")) and not body.get("local_only"),
        "local_only": bool(body.get("local_only")),
        # Privacy mode that keeps friends' computers out too; a proxy from before the cloud-only
        # mode sends no `strict` and was always strict.
        "strict": bool(body.get("local_only")) and body.get("strict") is not False,
        # A context that enforces the Talk limit says which value it reads (pronis D.207).
        "reads_limit": "talk_limit" in body,
        "routes": [
            {
                "id": CLOUD_PREFIX + str(route.get("purpose")),
                "purpose": route.get("purpose"),
                "model": route.get("model"),
            }
            for route in body.get("routes") or []
        ],
    }


async def shared_models(
    config: Config, *, boxes: bool = False, installed: bool = False,
    transport: httpx.BaseTransport | None = None
) -> list[dict]:
    """What the friends' boxes lend and the owner's own boxes hold, off context's
    `/v1/models?shared=only`, which leaves out the local list: asking llama-server for it
    would load a model unloaded until needed.

    One entry per model a remote shares (`pronis_shared.available`) or an own box has installed
    (`pronis_box`, `loaded` marking the one running), or one for a box that offers nothing right
    now, with the reason. Read when a model menu opens, never on a poll: context asks
    every box for its list to answer. `boxes` asks only the boxes plugged in here
    (`?shared=boxes`), which may be polled: the GPU dot does, and a box pick checks it.
    `installed` asks the same boxes for every installed model, speech and image ones too, each
    `pronis_box.chat` saying whether it chats: the model panel lists and removes them.
    """
    headers = {"Authorization": f"Bearer {token_for(config.tokens, SURFACE)}"}
    async with httpx.AsyncClient(timeout=15.0, transport=transport) as client:
        response = await client.get(f"{CONTEXT_URL}/v1/models", params={"shared": "installed" if installed else "boxes" if boxes else "only"},
                                    headers=headers)
        response.raise_for_status()
        listed = response.json().get("data") or []
    rows = [m for m in listed if isinstance(m, dict)]
    return [m for m in rows if isinstance(m.get("pronis_shared"), dict) or isinstance(m.get("pronis_box"), dict)]


#: The owner is waiting on the turn this names a model for; past this, the loaded model answers.
ROUTE_TIMEOUT_S = 8.0


async def route_turn(
    config: Config, body: dict, *, transport: httpx.BaseTransport | None = None
) -> dict | None:
    """context's word on which model takes one "best" turn (`POST /v1/route`, pronis
    D.200), or None from a context that predates the route (404). No `x-pronis-kind` goes
    with it or with the turn: context queues a `code` request as background work."""
    headers = {"Authorization": f"Bearer {token_for(config.tokens, SURFACE)}"}
    async with httpx.AsyncClient(timeout=ROUTE_TIMEOUT_S, transport=transport) as client:
        response = await client.post(f"{CONTEXT_URL}/v1/route", json=body, headers=headers)
    if response.status_code == 404:
        return None
    response.raise_for_status()
    return response.json()


#: Short because the owner is waiting on his own sentence: the box answers a clip in
#: about 1.5 s, and a slower one is not worth holding the transcript for.
BOX_STT_TIMEOUT_S = 6.0


async def box_transcribe(
    config: Config, wav: bytes, *, transport: httpx.BaseTransport | None = None
) -> str:
    """One utterance's WAV to text on the owner's box, through context's
    `/v1/audio/transcriptions` as `surface`. Anything but a 200 with a `text` raises, so the
    caller falls back; the box locked or away is a 502 or 503."""
    headers = {"Authorization": f"Bearer {token_for(config.tokens, SURFACE)}"}
    async with httpx.AsyncClient(timeout=BOX_STT_TIMEOUT_S, transport=transport) as client:
        response = await client.post(f"{CONTEXT_URL}/v1/audio/transcriptions", headers=headers,
                                     files={"file": ("utterance.wav", wav, "audio/wav")})
    if response.status_code != 200:
        raise RuntimeError(f"context answered {response.status_code}")
    return str(response.json()["text"]).strip()


async def box_load(
    config: Config, model: str, *, transport: httpx.BaseTransport | None = None
) -> None:
    """Make `box/<name>/<model>` the chat model running on that box, through context's
    `/v1/boxes/<name>/load` as `surface`: it stops the chat model running there, starts this
    one and returns once a one-token answer proves it, minutes at worst. A refusal raises
    ValueError with context's sentence."""
    name, _, wanted = model.removeprefix(choices.BOX).partition("/")
    await _load(config, "boxes", name, wanted, transport)


async def remote_load(
    config: Config, model: str, *, transport: httpx.BaseTransport | None = None
) -> None:
    """Make `shared/<node>/box/<box>/<model>`, on another of the owner's own boxes, the chat
    model running on that box, through context's `/v1/remotes/<node>/load` as `surface`."""
    name, _, wanted = model.removeprefix(choices.SHARED).partition("/")
    await _load(config, "remotes", name, wanted, transport)


async def _load(config: Config, kind: str, name: str, wanted: str,
                transport: httpx.BaseTransport | None) -> None:
    headers = {"Authorization": f"Bearer {token_for(config.tokens, SURFACE)}"}
    async with httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=5.0),
                                 transport=transport) as client:
        response = await client.post(f"{CONTEXT_URL}/v1/{kind}/{quote(name, safe='')}/load",
                                     json={"model": wanted}, headers=headers)
    if response.is_error:
        raise ValueError(f"{name} did not load {wanted}: {_said(response)}")


async def box_remove(
    config: Config, box: str, model: str, *, transport: httpx.BaseTransport | None = None
) -> dict:
    """Delete one installed model from a model box, through context's
    `DELETE /v1/boxes/<box>/models/<model>` as `surface`. Answers {removed, box, freed_bytes};
    a refusal (a job needs it, model running, box away) raises ValueError with context's
    sentence. It waits behind the request on the box and that request's rest, minutes at worst."""
    headers = {"Authorization": f"Bearer {token_for(config.tokens, SURFACE)}"}
    async with httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=5.0),
                                 transport=transport) as client:
        response = await client.delete(
            f"{CONTEXT_URL}/v1/boxes/{quote(box, safe='')}/models/{quote(model, safe='/')}",
            headers=headers)
    if response.is_error:
        raise ValueError(f"{box} did not remove {model}: {_said(response)}")
    return response.json()


async def guest_usage(
    config: Config, *, transport: httpx.BaseTransport | None = None
) -> dict:
    """Per guest login: today's and the last 30 days' token counts, from context.
    The route answers the `surface` principal alone."""
    headers = {"Authorization": f"Bearer {token_for(config.tokens, SURFACE)}"}
    async with httpx.AsyncClient(timeout=10.0, transport=transport) as client:
        response = await client.get(f"{CONTEXT_URL}/v1/guests/usage", headers=headers)
        response.raise_for_status()
        return response.json()


async def guest_queue(
    config: Config, *, transport: httpx.BaseTransport | None = None
) -> dict:
    """Per model (`card`, `boxes`): the owner's requests in flight, who is answering and which
    guest logins wait, from context. Logins only; the route answers `surface` alone."""
    headers = {"Authorization": f"Bearer {token_for(config.tokens, SURFACE)}"}
    async with httpx.AsyncClient(timeout=10.0, transport=transport) as client:
        response = await client.get(f"{CONTEXT_URL}/v1/guests/queue", headers=headers)
        response.raise_for_status()
        return response.json()


async def guest_devices(
    config: Config, *, transport: httpx.BaseTransport | None = None
) -> list[dict] | None:
    """The app devices friends linked through the browser site, as context lists them (sorted by
    login, then last use). None when context predates the route (404): no devices feature, no error."""
    headers = {"Authorization": f"Bearer {token_for(config.tokens, SURFACE)}"}
    # Short: every Sharing refresh waits on this loopback read, and a hung context must not stall it.
    async with httpx.AsyncClient(timeout=3.0, transport=transport) as client:
        response = await client.get(f"{CONTEXT_URL}/v1/guests/devices", headers=headers)
        if response.status_code == 404:
            return None
        response.raise_for_status()
        listed = response.json().get("devices")
        return [d for d in listed if isinstance(d, dict)] if isinstance(listed, list) else []


async def revoke_guest_device(
    config: Config, device_id: str, *, transport: httpx.BaseTransport | None = None
) -> None:
    """Sign one linked device out at context. Already gone (404) is the state the owner asked for."""
    headers = {"Authorization": f"Bearer {token_for(config.tokens, SURFACE)}"}
    async with httpx.AsyncClient(timeout=10.0, transport=transport) as client:
        response = await client.post(f"{CONTEXT_URL}/v1/guests/devices/revoke",
                                     json={"id": device_id}, headers=headers)
        if response.status_code != 404:
            response.raise_for_status()


class _SharedRefusal(RuntimeError):
    """Keep the detail for legacy callers, never for the Talk transcript or log."""

    def __init__(self, detail: str, code: str):
        super().__init__(detail)
        self.code = code


_SHARED_REFUSALS = {
    "model_not_shared": "the friend's box no longer shares that model",
    "remote_unreachable": "the friend's box did not answer",
    "sharing_off": "the friend has switched sharing off",
}


def _said(response: httpx.Response) -> str:
    """context's sentence for a refusal, else the start of the body."""
    try:
        return str(response.json()["error"]["message"])
    except (ValueError, KeyError, TypeError):
        return response.text[:200]


async def shared_frames(
    config: Config, request: dict, *, transport: httpx.BaseTransport | None = None
) -> AsyncIterator[dict]:
    """One completion on a friend's model, `shared/<name>/<model>`, through context as
    `surface`: its remote lane forwards to the friend's guest door under the fence and the
    egress ledger. No engine, so no tools and no memory tiers: only the thread leaves.
    A model on the owner's own box, `box/<name>/<model>`, takes the same path to its box lane,
    which says itself what went wrong (unplugged, locked, busy)."""
    def refused(response: httpx.Response) -> str:
        if str(request.get("model") or "").startswith(choices.BOX):
            return f"your box refused the turn: {_said(response)}"
        error = _http_error(response)
        code = error.get("code")
        if isinstance(code, str) and code in _SHARED_REFUSALS:
            raise _SharedRefusal(f"{_SHARED_REFUSALS[code]}: {_said(response)}", code)
        return _failure_text(error, response.status_code)

    yield await _context_completion(
        config, {"model": str(request.get("model") or "")}, request, refused,
        "chatcmpl-shared", transport=transport)


async def cloud_frames(
    config: Config, request: dict, purpose: str, *, transport: httpx.BaseTransport | None = None
) -> AsyncIterator[dict]:
    """One turn through context's escalation lane, yielded as a single chunk.

    The lane answers whole rather than streaming, and it assembles the cloud-bound prompt
    itself from the provenance-filtered scroll — so this sends the turn and reads one
    answer, it does not compose a body. The principal is `gateway`, the only one
    context lets escalate for any purpose.

    This is not the engine's path: no tools, no agent loop, no memory tiers — the cloud
    model answers the thread and nothing else.
    """
    headers = {
        "Authorization": f"Bearer {token_for(config.tokens, GATEWAY)}",
        "x-pronis-escalate": purpose,
        "x-pronis-escalate-reason": "the owner picked this model in the cockpit",
    }
    body = {
        "model": CLOUD_PREFIX + purpose,
        "messages": [
            {"role": m.get("role"), "content": m.get("content")}
            for m in request.get("messages") or []
        ],
    }
    async with httpx.AsyncClient(timeout=None, transport=transport) as client:
        response = await client.post(
            f"{CONTEXT_URL}/v1/chat/completions", json=body, headers=headers
        )
    payload = response.json() if response.content else {}
    if response.is_error:
        error = payload.get("error") if isinstance(payload, dict) else None
        detail = error.get("message") if isinstance(error, dict) else None
        raise RuntimeError(f"cloud turn refused: {detail or response.text[:200]}")
    choices = payload.get("choices") or [{}]
    content = str((choices[0].get("message") or {}).get("content") or "")
    yield {
        "id": str(payload.get("id") or "chatcmpl-cloud"),
        "choices": [
            {
                "index": 0,
                "delta": {"role": "assistant", "content": content},
                "finish_reason": choices[0].get("finish_reason") or "stop",
            }
        ],
        "usage": payload.get("usage"),
    }


async def local_frames(
    config: Config, request: dict, *, transport: httpx.BaseTransport | None = None
) -> AsyncIterator[dict]:
    """One completion on the loaded GGUF through context, as `surface`: the chat with the
    switch on "one completion". No engine, so no tools and no memory tiers; thinking is the
    owner's chat switch, which context applies to the `chat` task (D.110)."""
    yield await _context_completion(
        config, {"model": llm.LOCAL_MODEL},
        request, lambda response: f"local turn refused: {response.text[:200]}",
        "chatcmpl-local", transport=transport)


async def _context_completion(
    config: Config, fields: dict, request: dict, refused: Callable[[httpx.Response], str],
    fallback_id: str, *, transport: httpx.BaseTransport | None = None,
) -> dict:
    """One non-streaming completion through context as `surface`, as a single frame:
    the thread's roles and texts plus `fields`. A refusal raises with `refused(response)`."""
    body = {**fields,
            "messages": [{"role": m.get("role"), "content": m.get("content")}
                         for m in request.get("messages") or []],
            "stream": False}
    headers = {"Authorization": f"Bearer {token_for(config.tokens, SURFACE)}",
               llm.TASK_HEADER: "chat"}
    async with httpx.AsyncClient(timeout=None, transport=transport) as client:
        response = await client.post(f"{CONTEXT_URL}/v1/chat/completions", json=body,
                                     headers=headers)
    if response.status_code in (500, 504):
        raise RuntimeError(_failure_text(_http_error(response), response.status_code))
    if not response.is_success:
        raise RuntimeError(refused(response))
    payload = response.json()
    check_chat_frame(payload)
    first = (payload.get("choices") or [{}])[0]
    return {
        "id": str(payload.get("id") or fallback_id),
        "choices": [{"index": 0, "delta": {"role": "assistant", "content": str(
            (first.get("message") or {}).get("content") or "")},
            "finish_reason": first.get("finish_reason") or "stop"}],
        "usage": payload.get("usage"),
    }


def _transcript(messages: list[dict]) -> str:
    """The thread as one prompt: a lone message as it is, a longer one as turns."""
    turns = [(str(m.get("role") or "user"), str(m.get("content") or "")) for m in messages]
    if len(turns) == 1:
        return turns[0][1]
    return "\n\n".join(f"{role}: {text}" for role, text in turns) + "\n\nassistant:"


async def claude_frames(
    config: Config, request: dict, tier: str, *, transport: httpx.BaseTransport | None = None
) -> AsyncIterator[dict]:
    """One turn on a subscription tier, yielded as a single chunk like `cloud_frames`.

    The coding lane answers it (`coder.py --ask`): read-only, no tools, so no agent loop
    and no memory tiers — the model answers the thread and nothing else, and nothing here
    can write long-term memory. The turn leaves the box, so privacy mode refuses it; and it
    is refused above the owner's usage limit (subscription.py), saying why in the chat.
    """
    try:
        local_only = (await cloud_options(config, transport=transport))["local_only"]
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        # Unknown is not "off": the turn would leave the box on a guess.
        raise RuntimeError(
            f"cannot confirm privacy mode ({exc}); the subscription turn was not sent") from exc
    if local_only:
        raise RuntimeError("privacy mode is on: a subscription turn leaves this box, so it is off")
    held = await asyncio.to_thread(subscription.refusal, config.dream_toml)
    if held:
        raise RuntimeError(held)
    prompt = _transcript(request.get("messages") or [])
    try:
        answer = await asyncio.to_thread(llm.ask, tier, prompt, parent=SUBSCRIPTION_PARENT)
    except llm.AskError as exc:
        raise RuntimeError(f"subscription turn failed: {exc}") from exc
    await asyncio.to_thread(subscription.keep, answer.get("rate_limits"))
    yield {
        "id": f"chatcmpl-tier-{tier}",
        "choices": [{"index": 0, "delta": {"role": "assistant", "content": str(answer["text"])},
                     "finish_reason": "stop"}],
        "usage": None,
    }


async def chat_stop(
    config: Config, turn: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> None:
    """Tell the engine to stop the turn, then context to cut its model call, in that
    order: the engine reads the cut call as the stop it already knows of, not a failure."""
    calls = [
        (f"{config.openjarvis}/v1/chat/stop", config.openjarvis_key, {"turn": turn}),
        (f"{llm.CONTEXT_URL}/v1/chat/stop", token_for(config.tokens, SURFACE), {}),
    ]
    async with httpx.AsyncClient(timeout=STOP_TIMEOUT_S, transport=transport) as client:
        for url, token, body in calls:
            headers = {"Authorization": f"Bearer {token}"} if token else {}
            try:
                (await client.post(url, json=body, headers=headers)).raise_for_status()
            except httpx.HTTPError as exc:
                logger.warning("stop did not reach %s: %s", url, exc)


async def sse_frames(response: httpx.Response) -> AsyncIterator[dict]:
    """A streamed SSE response as `{...chunk}` or `{event, data}` frames, up to `[DONE]`."""
    buffer = ""
    async for line in response.aiter_lines():
        if line:
            buffer += line + "\n"
            continue
        frame = parse_sse(buffer)
        buffer = ""
        if frame is None:
            continue
        name, data = frame
        if data == "[DONE]":
            return
        try:
            payload = json.loads(data)
        except ValueError:
            continue
        yield {"event": name, "data": payload} if name else payload


async def talk_kind(picked: str) -> str:
    """Where a turn under this pick is computed, as `ceiling` names it; a tier is told by the
    lane's list."""
    if not picked.startswith(choices.TIER):
        return ceiling.METERED if picked.startswith(CLOUD_PREFIX) else ceiling.COMPUTER
    from surface import coding  # coding -> terminal -> sources: a cycle at import time
    found = next((t for t in await asyncio.to_thread(coding.tiers)
                  if t.get("name") == picked.removeprefix(choices.TIER)), None)
    if found is None:
        return ceiling.UNKNOWN
    return {"subscription": ceiling.PLAN, "cloud": ceiling.METERED}.get(
        choices.tier_kind(found), ceiling.COMPUTER)


_CHAT_FAILURES = {
    "model_consent_denied": (
        "Sharing was denied, so we blocked this send. "
        "To continue, use a model on your devices."
    ),
    "model_consent_expired": (
        "Approval expired, so we blocked this send. "
        "Start a new turn and answer the new card if you still want to share it."
    ),
    "model_consent_no_approver": (
        "We blocked this send because no approver is configured. "
        "Use a model on your devices or check security.always_ask_approvers in the engine settings."
    ),
    "model_consent_unavailable": (
        "We could not confirm sharing, so we blocked this send. "
        "Use a model on your devices or try again to request approval."
    ),
    "read_timeout": "The request timed out waiting for the model. Try again later.",
    "queue_timeout": "The model queue timed out. Try again later.",
    "owner_busy": "The shared model is busy. Try again later.",
    "owner_priority": "The shared model's owner is using it. Try again later.",
    "privacy_mode": "Privacy mode does not allow this model. Pick another model or switch privacy mode off.",
    "talk_ceiling": "Your Talk limit does not allow this model. Pick another model or change the limit.",
    "sharing_off": "The owner has switched sharing off.",
    "model_not_shared": "That model is no longer shared.",
    "remote_unreachable": "The shared computer could not be reached.",
    "unreachable": "The model service could not be reached.",
    "context_length_exceeded": "The input is too long for the model. Try a shorter message.",
}


def _http_error(response: httpx.Response) -> dict:
    try:
        error = response.json()["error"]
    except (ValueError, KeyError, TypeError):
        return {}
    return error if isinstance(error, dict) else {}


def chat_failure_message(exc: Exception) -> str:
    if isinstance(exc, _SharedRefusal):
        return _CHAT_FAILURES[exc.code]
    if isinstance(exc, httpx.ReadTimeout):
        return _CHAT_FAILURES["read_timeout"]
    if isinstance(exc, httpx.ConnectError | httpx.ConnectTimeout):
        return _CHAT_FAILURES["unreachable"]
    if isinstance(exc, httpx.HTTPError):
        return "The connection to the model service was interrupted."
    return str(exc) or "The model could not finish the reply."


def check_chat_frame(frame: dict) -> None:
    """Stop before a legacy text fallback. Neither server prose nor HTML is an answer."""
    if frame.get("event") in ("error", "agent_tick_error"):
        error = frame.get("data")
    elif "error" in frame:
        error = frame.get("error")
    else:
        return
    raise RuntimeError(_failure_text(error if isinstance(error, dict) else {}))


def _failure_text(error: dict, status: int | None = None) -> str:
    code = error.get("code") or error.get("type")
    if isinstance(code, str) and code in _CHAT_FAILURES:
        return _CHAT_FAILURES[code]
    status = status or error.get("status")
    if isinstance(status, int) and 400 <= status <= 599:
        return f"The model service returned HTTP {status}. Try again later."
    return "The model could not finish the reply. Try again later."


async def chat_frames(
    config: Config, request: dict, *, agent: bool = False,
    transport: httpx.BaseTransport | None = None,
) -> AsyncIterator[dict]:
    """POST one chat turn and yield its frames as `{...chunk}` or `{event, data}`.

    A `cloud:<purpose>` model is not a name any engine owns: it is the cockpit's way of
    saying "this turn escalates", and it leaves by context's lane instead. `agent` is
    the switch's position: a friend's model (or one on the owner's own box) as an agent is
    the engine's turn under that name, so only its model calls go there; otherwise it is one
    completion.
    """
    picked = str(request.get("model") or "")
    # Where every route to a model but the engine's own splits, and the one place a pick
    # reaches the subscription (`claude_frames`), which context never sees: so the limit is
    # asked here, on every turn, whoever sent it (the cockpit, the phone page, @jarvis).
    if (limit := ceiling.read()) != ceiling.NONE and (why := ceiling.outside(
            limit, await talk_kind(picked))):
        raise RuntimeError(why + "; the turn was not sent")
    if picked.startswith(CLOUD_PREFIX):
        async for frame in cloud_frames(
            config, request, picked.removeprefix(CLOUD_PREFIX), transport=transport
        ):
            yield frame
        return
    if picked == choices.LOCAL:
        async for frame in local_frames(config, request, transport=transport):
            yield frame
        return
    if picked.startswith((choices.SHARED, choices.BOX)) and not agent:
        async for frame in shared_frames(config, request, transport=transport):
            yield frame
        return
    if picked.startswith(choices.TIER):
        tier = picked.removeprefix(choices.TIER)
        from surface import coding  # coding -> terminal -> sources: a cycle at import time
        listed = next((t for t in await asyncio.to_thread(coding.tiers)
                       if t.get("name") == tier), {})
        if choices.tier_kind(listed) == "cloud":
            # Only the gateway may drive a cloud model, so a cloud tier's chat turn takes the
            # escalation lane, on the route that serves the tier's model (choices.route_for).
            purpose = choices.route_for(listed, await cloud_options(config, transport=transport))
            if not purpose:
                raise RuntimeError(f"no context route serves {listed.get('model')}; "
                                   f"the {tier} turn was not sent")
            async for frame in cloud_frames(config, request, purpose, transport=transport):
                yield frame
            return
        async for frame in claude_frames(config, request, tier, transport=transport):
            yield frame
        return
    headers = {"Accept": "text/event-stream"}
    if config.openjarvis_key:
        headers["Authorization"] = f"Bearer {config.openjarvis_key}"
    if request.get("turn"):
        headers[TURN_HEADER] = request["turn"]
    if request.get("talk"):
        headers[TALK_HEADER] = request["talk"]
        if request.get("talk_secret"):
            headers[TALK_SECRET_HEADER] = "1"
    if request.get("tools_off"):
        headers[TOOLS_OFF_HEADER] = ",".join(request["tools_off"])
    body = {k: v for k, v in request.items()
            if k not in ("type", "turn", "talk", "talk_secret", "tools_off")}
    body["stream"] = True
    # `model` is required by the engine's schema — without it every turn came
    # back 422 and the cockpit's compose box looked like it was sending nothing
    # at all — and it is what the engine routes on, so it has to be a name that
    # engine owns. `/v1/models` is the picker's list and leaves the running
    # backend out of it; `/v1/info` answers with the backend itself.
    if "model" not in body:
        body["model"] = await engine_model(config, transport=transport)
    url = f"{config.openjarvis}/v1/chat/completions"
    async with httpx.AsyncClient(timeout=None, transport=transport) as client:
        async with client.stream("POST", url, json=body, headers=headers) as response:
            if not response.is_success:
                await response.aread()
                raise RuntimeError(_failure_text(_http_error(response), response.status_code))
            async for frame in sse_frames(response):
                check_chat_frame(frame)
                yield frame
