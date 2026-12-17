# The Talk limit: which models Talk may use

Owner, 2026-12-16. Built on the branch `talk-ceiling` in surface, context and pronis, which merge together.

## What the owner decided

One setting for every Talk conversation, four values, each excluding the others:

| Value | What may answer |
| --- | --- |
| `none` (no limit) | everything, as today |
| `local` | models on the owner's own computers only |
| `cloud` | those, and OpenRouter models paid per token |
| `subscription` | those, and the owner's flat-rate plan; never a model paid per token |

A box where nobody set it has no limit, so the update changes nothing. A settings file that cannot be read counts as `local`, with a logged warning. Claude through OpenRouter is not part of this.

## What the code showed

- A chat reply already reaches the subscription: a `tier:` pick whose runner is `claude` goes through `sources.claude_frames`, never through context. The `code` tool is the second way.
- Only a `claude` subscription runner exists. A ChatGPT plan is reachable only as the `omp-cloud` terminal tab the `code` tool opens. A GPT runner is not built here.

## Decisions taken by the builder, open to the owner

- The control sits inside the model picker, since it decides what that list may offer. Picks outside the limit stay listed, greyed, with the reason.
- A saved pick outside the limit stays saved. The header shows the local model meanwhile, and the pick answers again when the limit allows it.
- A friend's model leaves the owner's computers but costs nothing, so only `local` blocks it. The owner's other boxes are his, so nothing blocks them.
- The limit covers models, not the web: `web_search` still searches at `local`, and the control's text says so.
- The `code` tool refuses a runner when any model it may use is outside the limit, and only then: the lane Talk starts and its judge run on `any-local`, so they run at every value. Jobs Talk did not start are never touched.

## Where it is enforced

1. **context** (the authority): `ceiling.py` reads `~/.config/pronis/talk-ceiling.json` (`PRONIS_TALK_CEILING_FILE`) on every request. For the chat lane only (`thinking.lane_of == CHAT`) it refuses with 403 `talk_ceiling` before `escalate()`, before `cloud_passthrough()` and before a friend's model, and skips the double shot. It refuses or skips; it never adds a header. It writes no ledger row and makes no upstream call.
2. **surface**: writes the file (atomically, cockpit principal only), drops a pick outside the limit in `_effective_pick` (placing a saved `shared/` or `tier:` pick first, since a restart empties what the menu learned), asks `best`'s router for the owner's own computers at `local` and `subscription`, refuses in `chat_frames` before `claude_frames`, which context never sees, and starts a research run Talk asked for without research's cloud critic at those two values. A research run never takes the menu's `any shared` where a friend's model is ruled out: research calls context in its own lane, which context does not filter to the owner's own boxes. It offers the control only once context's ledger says it reads the file.
3. **pronis**: the `code` tool's `precheck`, so a refused runner never puts up an approval card, and again in `execute`, since the limit can change while a card waits. The `learn` tool is refused at `local` and `subscription`: a learning run drafts on a model paid per token.

## Tests

One per journey, on the real request path with a fake upstream: `local` blocks cloud, friend and subscription (403 or a plain refusal, no upstream call, no ledger row); `cloud` blocks the subscription; `subscription` blocks OpenRouter; the owner's other box answers at every value; scout, dream, estimate and research still escalate at `local`; at `none` the outgoing bytes equal those before the change; no escalate header means no cloud call at all four values; missing is `none`, garbage is `local` and logged, a change between two calls applies with no restart; an unknown value and a principal other than the cockpit are refused; a card approved after the limit changed is refused.

Arrival states: surface updated before context (the control is not offered until context reads the file) and the reverse; a saved cloud pick when the limit is set; a saved pick of the owner's other box after a restart, before the menu opened; a limit set during a running turn (that turn finishes); a damaged file (logged, shown in the menu, rewritten by choosing a value).
