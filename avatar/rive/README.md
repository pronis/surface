# Rive body

The avatar's Rive renderer (Blueprint slot 9), driven by the same state machine as
the blob face: `setAvatarState(idle | listening | thinking | speaking | working)`,
`fireCue(success | uncertainty | warning)`, `setViseme(0-14)` and `setGaze(x, y)`.
`body.json` maps each state to state-machine inputs, so the authored body replaces
`body.riv` and the mapping — nothing else.

- Events: `../state.js` is the one module both bodies run on. The page calls
  `attachAvatarBridge()`, which installs `window.feedAvatarEvent(ev)` — the cockpit
  feeds its socket into the same bridge — and plays a scripted sequence when the
  URL carries `?events=<json array>&step=<ms>`, which is how the check drives the
  mapping with no gateway. `RUN_STARTED`/`STEP_STARTED` → thinking, an open
  `TOOL_CALL_*` → working, the voice lane's `voice.speaking` → speaking,
  `TEXT_MESSAGE_CONTENT`'s `viseme` field → `setViseme`, `sense.listening` →
  listening, run outcome → cue.
- Cues are recorded (`__avatar.cue`, cleared after 1.2 s, and `lastCue`) and fire
  the mapped trigger input when the body has one; the stand-in has none, so
  `body.json`'s three cue names stay `null` until the authored body lands.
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
  but loopback), asserts each state sets its inputs and the artboard advances; that
  a scripted AG-UI sequence through `state.js` walks the body idle → thinking →
  working → speaking → working → idle and leaves `lastCue: success`; that
  `numViseme` follows the visemes on that stream and the mouth artboard advances;
  and that a missing `body.riv` falls back to the blob face, which then paints for
  real. The page logs every state, viseme and cue it was given, so one dump proves
  a whole sequence instead of racing the clock. It serves `avatar/`, not `rive/` —
  the page reaches `state.js` and `body.js` in the parent directory.

## Contract for the authored body (the owner, Rive editor)

One artboard, one state machine named `Avatar`, inputs:
`listening: bool`, `thinking: bool`, `speaking: bool`, `working: bool`,
`success: trigger`, `uncertainty: trigger`, `warning: trigger`, and for lip-sync
`viseme: number` (0–14, the shape used by rive-flutter's `lip-sync.riv` `Mouth`
artboard, input `numViseme`). `body.next.json` is this contract already written
out — export the `.riv`, drop it in as `body.riv`, copy `body.next.json` over
`body.json` (drop `mouthOverlay`, the body now owns its mouth), and run
`./check.sh`. That's the whole remaining step; nothing else in the page changes.
