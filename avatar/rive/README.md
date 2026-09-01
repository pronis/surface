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
- Stand-in body: `skills.riv` from rive-app/rive-flutter examples (MIT), one state
  machine, two booleans (`Intermediate `, note the trailing space, and `Expert`).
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
