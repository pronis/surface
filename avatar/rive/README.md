# Rive body

The avatar's Rive renderer (Blueprint slot 9), driven by the same state machine as
the blob face: `setAvatarState(idle | listening | thinking | speaking | working)`
and `fireCue(success | uncertainty | warning)`. `body.json` maps each state to
state-machine inputs, so the authored body replaces `body.riv` and the mapping —
nothing else.

- Runtime: `@rive-app/canvas` 2.41.0, vendored (`vendor/rive.js`, `vendor/rive.wasm`,
  MIT — `vendor/LICENSE-rive-runtime`). The wasm is fetched from unpkg by default;
  `rive.RuntimeLoader.setWasmUrl` points it at the vendored copy so the page works
  offline. `rive_fallback.wasm` from the npm tarball is *not* the main runtime.
- Stand-in body: `avatars.riv` from rive-app/rive-react examples (MIT), artboard
  `Avatar 1` (2 and 3 are alternative looks), state machine `avatar`, two booleans
  (`isHappy`, `isSad`) — a human face with a mouth, but no thinking/listening/working
  state, so the mapping in `body.json` is crude. Chosen over every other free file
  by the 2026-09-01 survey (vault: `HAI OS Research/Rive community bodies.md`);
  no free `.riv` meets the five-state contract, and none can be authored outside
  the editor (Cadet plan, $9/month, is what exports `.riv`).
- Mouth: `mouth.riv` (`lip_sync_test.riv` from rive-app/rive-android, MIT), artboard
  `Mouth`, input `numViseme: number` 0–14 — the viseme half of the contract, ready
  today; `mouth.json` lists the fifteen timelines in index order. A10 composites it
  over the body's mouth until the authored body carries its own `viseme` input.
- Check: `./check.sh` — headless, offline (`--host-resolver-rules` blocks everything
  but loopback), asserts each state sets its inputs and the artboard advances, and
  that a missing file falls back to the blob-face placeholder.

## Contract for the authored body (the owner, Rive editor)

One artboard, one state machine named `Avatar`, inputs:
`listening: bool`, `thinking: bool`, `speaking: bool`, `working: bool`,
`success: trigger`, `uncertainty: trigger`, `warning: trigger`, and for lip-sync
`viseme: number` (0–14, the shape used by rive-flutter's `lip-sync.riv` `Mouth`
artboard, input `numViseme`). Export the `.riv`, drop it in as `body.riv`, rewrite
`body.json`'s `inputs`/`states`/`cues` to those names, run `./check.sh`.
