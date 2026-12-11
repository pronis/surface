# Avatar body v1 — code-built orb

The Rive renderer (`rive/`) waits on a body authored in the Rive editor, which no agent can do. This body is the one an agent can build and verify headless, and it speaks the same contract, so the surface never waits on a GUI session.

The look is the nexus prototype's avatar (`nexus/core/frontend/src/components/ HAIAvatar.tsx`, confirmed 2026-09-05): a dark orb inside a state-coloured glowing ring, per-state animation, a state label — reproduced here on one canvas raster rather than nexus's CSS-ring + label siblings, so the same body scales correctly in every host it's embedded in (the cockpit's 34px header badge and the standalone 320px window both just resize one canvas; a second DOM tree per host would need its own pixel geometry kept in sync with each).

## Contract (shared with `rive/index.html`)

- `setAvatarState(idle | listening | thinking | research | speaking | working)`
- `fireCue(success | uncertainty | warning)` — a 1.2 s overlay, then back to state
- `setViseme(n)` — n in 0–14, the numbering of Rive's `lip-sync.riv` (`numViseme`), so a TTS viseme stream drives either body unchanged
- `setGaze(x, y)` — −1..1, pupils follow (pointer, or the active window's side)
- `window.__avatar` diagnostics: `{ready, error, frames, state, viseme, cue, fallback}`
- One module, `avatar/state.js`, maps AG-UI events to these calls for both bodies: `RUN_STARTED`/inference → thinking, `TOOL_CALL_*` with no speech → working, the voice lane's own start/stop → speaking (+ visemes when it sends them), a listening flag from the voice/senses lane, run outcome → cue, else idle. A streaming reply is **not** speaking: the whole reply is written before a word of it is synthesized, and `TEXT_MESSAGE_START` also carries the echo of what the owner typed. Modes that outlive a turn — `research` while a run is going — are computed server-side and arrive as `STATE_DELTA` on `/avatar/mode`, so the orb and the cockpit's badge cannot disagree.

## Layers (one canvas, 320×320, transparent, drawn bottom to top)

1. **ring** — a glowing stroked circle, colour + motion per state (nexus's `ringColor`/`ringAnimation` tables): idle/listening teal, thinking violet, speaking/working amber, research blue; idle/listening/speaking pulse (alpha breathing at 4s/0.8s/0.6s), thinking/working/research spin (a bright arc sweeping a faint full ring, 2s/0.5s/3s per revolution — working reuses nexus's "acting" entry, same state under this contract's name). A fired cue (`success`/`uncertainty`/`warning`) overrides the ring's colour and motion for 1.2 s, then reverts; `warning` is nexus's own red, the other two extend its table the same way since nexus has no cues.
2. **orb** — a dark radial-gradient circle (nexus's canvas background, `#07090F`, darkened further at the rim) with a specular highlight offset by `setGaze` and brightened by the current viseme's openness while speaking.
3. **face** — one of five, chosen per box (`face` in the window's `window.json`, handed to the page as `window.haiFace`; `?face=` for a check; anything else is `classic`). `classic` is the v0.3 prototype page's drawn face (`nexus/docs/"HAI OS.html"`, `.avatar-svg`), ported onto this raster by the one factor `ORB_R / 31`: two glowing eyes in the ring's colour that blink on the SVG's 5.5 s cycle and slide with `setGaze`, and a mouth per state (a flat line idle, an arc listening, three bouncing dots thinking and working, viseme-scaled bars speaking). `axela` (2026-11-25) has almond eyes with a cat-eye wing and a catch-light that close into smiling crescents at rest, an oval speaking mouth, and a thinner ring that, in the spin states, stays whole while a conic gradient turns round it. `lantern` is the look the local model described when shown `classic`: a rippling glass orb from indigo to burnt sienna with an iridescent sheen and a faint keyhole, starlight dots in place of the ring (pulsing together, or swept round in the spin states), shimmering eyes under arched brows, a waveform mouth, and neon ivy grown along the left edge while listening. `owl` (2026-11-28, for the Pronis theme) is Athena's owl: a lapis orb (marble in light mode), round irises in the state's colour inside a gold rim, pupils wide while listening and narrow while thinking, a gold brow ridge, a gold beak whose lower half drops with the viseme, and a Greek key (meander) in place of the ring, pulsing whole or lit in a sweeping wedge in the spin states. `ape` (2026-12-09, from the AIPS logo) is a black orb with a ragged fur edge round a pale mask: ringed eyes in touching dark sockets, irises in the state's colour (wide listening, narrow thinking), a broad nose, and a grin that opens with the viseme, with the bouncing dots under a closed mouth in the spin states. Every face keeps the ring's state colours. Stand-ins until the Rive body is authored, and the fallback after it; no assets, same contract.
4. **label** — the current state name, small and dim, below the orb.
5. **life** — whole-orb breathing (≈1.5 % scale, ~0.25 Hz), paused when the page is hidden.

No external assets: fonts are system, nothing fetched at runtime.

## Verification (headless, offline, same shape as `rive/check.sh`)

- For each state: dump `window.__avatar`, assert `ready`, `frames > 0`, the state, and for `speaking` that `viseme` changed across two dumps.
- `fireCue` sets `cue` and it clears within 2 s of virtual time.
- One PNG per state via `--screenshot` into `avatar/shots/` (kept out of git), each well above the blank-render size floor from nexus RULES; review day looks at them.
- Break-it-once: invert one input write and watch the check fail before trusting it.
