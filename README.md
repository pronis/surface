# hai-surface

HAI OS surface: the AG-UI gateway sidecar (`:18700`) translating OpenJarvis bus + chat events into AG-UI, the cockpit page, the avatar face, and its native always-on window. Contract: Spec 1 in the vault's `HAI OS Fabric Specs.md`.

Part of HAI OS — OpenJarvis (fork: EvolveJarvis) is the core; this is a sidecar, swappable behind the AG-UI contract. Build-week rules: `hai-os/RULES.md`.

## The gateway sidecar

`hai-surface` is one python process. It subscribes to OpenJarvis's event bus over
`/v1/agents/events`, relays chat turns through `/v1/chat/completions`, translates
both into AG-UI (`src/hai_surface/translate.py` is Spec 1's mapping table as
code) and serves the result on its own WebSocket.

```sh
uv sync --all-extras
uv run hai-surface
```

Configuration is the environment plus one secret file — `~/.config/hai/token`,
the token every HAI OS sidecar port shares (Spec 2 rule 5). A connection presents
it as an `x-hai-token`/`Authorization: Bearer` header or as its first message;
without it the socket closes 1008.

| variable | default | |
|---|---|---|
| `HAI_TOKEN_FILE` | `~/.config/hai/token` | the shared local token |
| `HAI_SURFACE_UPSTREAM` | `http://127.0.0.1:8000` | the OpenJarvis server |
| `HAI_SURFACE_UPSTREAM_KEY` | — | its API key, if it has one |
| `HAI_SURFACE_HOST` / `HAI_SURFACE_PORT` | `127.0.0.1` / `18700` | where the gateway listens |
| `HAI_SURFACE_AGENT_ID` | — | follow one agent instead of all |
| `HAI_SURFACE_RAW` | off | re-emit dropped telemetry as `RAW` for a debug view |
| `HAI_SURFACE_APPROVALS_SOURCE` | `poll` | `poll` or `bus` — see below |

**Approvals have two sources behind that one flag.** `poll` GETs
`/v1/approvals/pending` every couple of seconds and diffs it into the same
`approval_requested`/`approval_resolved` shape a bus frame carries; `bus`
trusts those two types to already be arriving over the existing
`/v1/agents/events` connection. `poll` is the default and, today, the only one
that works: `ws_bridge` forwards a fixed event-type whitelist over that
WebSocket, and approvals are not in it yet, so `bus` sees nothing until that
whitelist changes upstream. Either way an approval **answer** is not an
AG-UI event — the gateway POSTs the client's decision straight to
`/v1/approvals/{id}/approve` or `/deny`, the same REST every other approvals
UI uses.

**The snapshot is the truth, the stream is an optimization.** Every client gets
`STATE_SNAPSHOT` + `MESSAGES_SNAPSHOT` on connect and on reconnect, and a client
that falls behind is resnapshotted rather than replayed — so a dropped event
costs latency and nothing else. A client can ask for the same with
`{"type":"resync"}`, and starts a chat turn with
`{"type":"chat","messages":[…]}`.
