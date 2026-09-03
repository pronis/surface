# Progress

- 2026-09-03 surface | Spec 1 sidecar: OpenJarvis bus + chat → AG-UI on :18700 | done | Bus WS client and chat relay translated into AG-UI with per-thread event numbering, thread/run/tool-call ids minted by the adapter, ledger rows as ACTIVITY_SNAPSHOT/DELTA, and a token-gated WS that opens every client (and every reconnect or overflow) with STATE_SNAPSHOT + MESSAGES_SNAPSHOT instead of a replay; 39 tests green against an in-process fake bus and chat source. | b9ab968
