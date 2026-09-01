# Avatar body v1 — code-built, layered

The Rive renderer (`rive/`) waits on a body authored in the Rive editor, which no
agent can do. This body is the one an agent can build and verify headless, and it
speaks the same contract, so the surface never waits on a GUI session.

## Contract (shared with `rive/index.html`)

- `setAvatarState(idle | listening | thinking | speaking | working)`
- `fireCue(success | uncertainty | warning)` — a 1.2 s overlay, then back to state
- `setViseme(n)` — n in 0–14, the numbering of Rive's `lip-sync.riv` (`numViseme`),
  so a TTS viseme stream drives either body unchanged
- `setGaze(x, y)` — −1..1, pupils follow (pointer, or the active window's side)
- `window.__avatar` diagnostics: `{ready, error, frames, state, viseme, cue, fallback}`
- One module, `avatar/state.js`, maps AG-UI events to these calls for both bodies:
  `RUN_STARTED`/inference → thinking, `TOOL_CALL_*` with no speech → working,
  speech start/stop → speaking (+ visemes when the voice lane sends them), a
  listening flag from the voice/senses lane, run outcome → cue, else idle.

## Layers (one canvas, 320×320, transparent, drawn bottom to top)

1. **base** — `art/base.png` when present: a generated bust, neutral face, eye and
   mouth regions left blank for the layers above; anchors in `art/anchors.json`
   (`{eyeL:[x,y], eyeR:[x,y], mouth:[x,y], scale}`). Absent → a procedural head
   (rounded shape, two-tone gradient) so the body always renders.
2. **eyes** — procedural: shape, pupil offset from gaze, lid amount (blink every
   3–6 s with jitter; half-lid while thinking; wide on `warning`).
3. **brows** — two strokes; angle per state (one raised while thinking, both down on
   `warning`, both up on `uncertainty`).
4. **mouth** — one path per viseme 0–14 (neutral, A/E/I, O, U, F/V, L, M/B/P, …),
   interpolated between frames; idle = neutral with a slight smile; speaking =
   the viseme stream, or a scripted babble when none arrives.
5. **state fx** — listening: soft pulsing ring; thinking: three orbiting dots;
   working: a thin progress arc; cue: tick / ? / ! glyph fading out.
6. **life** — whole-group breathing (≈2 % scale, ~0.25 Hz), a slow micro-tilt,
   both paused when the page is hidden.

No external assets: fonts are system, glyphs are paths, nothing fetched at runtime.

## Artwork (only from an interactive session — conductor children have no image tool)

One generated character sheet is enough: friendly, soft semi-flat style, bust
framing, eyes and mouth left as flat skin-tone regions, plain single-colour
background for keying, 1024². Generate three candidates, pick one, key the
background out, save as `art/base.png`, and write `art/anchors.json` by opening
`avatar/index.html?calibrate=1` (draws the anchors; adjust the JSON until they sit
on the blank regions). Nothing below depends on the art existing.

## Verification (headless, offline, same shape as `rive/check.sh`)

- For each state: dump `window.__avatar`, assert `ready`, `frames > 0`, the state,
  and for `speaking` that `viseme` changed across two dumps.
- `fireCue` sets `cue` and it clears within 2 s of virtual time.
- One PNG per state via `--screenshot` into `avatar/shots/` (kept out of git), each
  well above the blank-render size floor from nexus RULES; review day looks at them.
- Break-it-once: invert one input write and watch the check fail before trusting it.
