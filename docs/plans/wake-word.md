# "Hey jarvis" in every interface with a microphone button

Decision: hai-os `DECISIONS.md` D.135 (spotted in the page, on the device). Engine choice: D.3.

Since 2026-11-23 the wake word is the Voice addon (hai-os D.152): the cockpit's `hey jarvis` choice is hidden until the `addons.read` rows say `voice` is enabled (`cockpit/marketplace.js`), while Talk's microphone and speak stay core.

## What the person sees

With the setting on, saying "hey jarvis" presses that device's microphone button: it lights as a press lights it, the recording runs through the same path, and it stops by itself once the person has been quiet for the set number of seconds (4 by default), then sends as a second press would. A press still works as before; a recording started by a press is never stopped by silence.

## Shape

- `hai-voice/web/` holds the one copy: the sherpa-onnx keyword spotter built to WebAssembly with the gigaspeech 3.3M int8 model baked in (`sherpa-onnx-wasm-kws-main.{js,wasm,data}`, upstream `sherpa-onnx-kws.js`), a worker that runs it (`wake-worker.js`), and `wake.js`, the page-side module: opens the device's microphone while armed, feeds the worker, reports a wake, then measures quiet with an energy gate (three times the room's noise floor, measured while armed).
- `hai-voice/web/build.sh` rebuilds the WebAssembly files from a pinned sherpa-onnx commit; `hai-voice/web/publish.sh` copies the web files into the guest app's `public/wake/`.
- The cockpit serves them through `cockpit/wake`, a symlink to `../../hai-voice/web` (the cockpit server follows symlinks, as it does for `cockpit/avatar`).
- Cockpit setting: one control in the compose bar, `hey jarvis: off | 2 s | 3 s | 4 s | 6 s | 8 s`, in the Talk heading, kept by the gateway as the box's pick `wake` (`choices.write_pick`, like `voice` and `stt`), absent means off. It arms only while the page is visible.
- Guest app setting: per device in `localStorage`, a switch and the same seconds in its settings, off by default.

## Chunks

1. **Browser spotter** (hai-voice, me). Files: `web/build.sh`, `web/wake.js`, `web/wake-worker.js`, the built files, `web/check.mjs`, `README.md`. Done: headless Chrome with a fake microphone fed a WAV of Kokoro saying "hey jarvis, what time is it" (Chrome's `--use-file-for-fake-audio-capture`) reports one wake and then quiet after the set seconds; a WAV of near-misses reports none.
2. **Cockpit** (hai-surface, me). Files: `cockpit/wake` symlink, `cockpit/index.html` (the control), `cockpit/microphone.js` (arm, wake starts the recorder, quiet stops it), `cockpit/answering.js` (render the pick), `src/pronis_surface/gateway.py` (`set_wake`), `handlers/models.py` (`wake.set`, menu field), tests, the Talk panel's `?` page, `docs/HAI-OS.html`. Done: suite and gate green; on the running cockpit served from this checkout, headless Chrome with the fake microphone shows the mic button lit after the phrase, and unlit with a turn sent after the quiet.
3. **Guest app** (EvolveJarvis `frontend/`, Sonnet subagent, verified by me). Files: `src/hooks/useWake.ts`, `src/components/Chat/InputArea.tsx`, the settings page, `public/wake/` (from `publish.sh`), vitest. Done: vitest green; `npm run build` passes; the built page in headless Chrome with the fake microphone lights its mic button on the phrase.
4. **Docs and boxes** (me). The `?` pages, `docs/HAI-OS.html`, the hai-voice README; nothing to install: the files are static and travel with git, the setting is off until someone turns it on.

## State

- 2026-11-14: D.135 written (hai-os 857e404), plan committed (330a5b1). Chunk 1: WebAssembly built from sherpa-onnx 7802295 (wasm 12.8 MB, data 5.3 MB), `wake.js`, `wake-worker.js`, `build.sh`, `check.py` written in `hai-voice/web/`, uncommitted, check running. Chunk 2: gateway `set_wake`, `wake.set`, menu `voice.wake` and a test done in the worktree `hai-os/.claude/worktrees/surface-wake` (branch `wake-word`), uncommitted; the page side not started.
- 2026-11-14 later: chunk 1 done and pushed (hai-voice 891458a, 8d3215a, 87bd8be): `web/check.py` in headless Chrome, 3 of 4 voices woke once (bf_emma missed), release 0.5 to 0.7 s before last word + 4 s, 0 near-miss wakes; the check is `check.py`, not the `check.mjs` named above. Chunk 2 merged (d22ac1f, merge 66ebf62); the live page check on the running cockpit is next. Chunk 3 written by a Sonnet subagent on EvolveJarvis branch `wake-word` (d832801e, worktree `.claude/worktrees/ej-wake`): vitest 509 passed, build passes, headless chat page woke at 5.5 s and released at 11.8 s; to review and merge into `evolve`.
- 2026-11-14 12:30: chunk 2 verified live on the running cockpit with `scripts/wake_live_check.py` (2a35241): armed 1.3 s after load, Talk lit at 5.7 s, out at 12.4 s against 13.0 expected, PASS; the owner's box pick is `wake=4`. Chunk 3 reviewed and merged into EvolveJarvis `evolve` (cbbc2e40): vitest 509 passed, tsc clean, build passes, the headless chat page sent the question after the quiet with no press. Open: the WebKitGTK cockpit window and the Android WebView and Tauri apps have never run the spotter (testing the window would open the owner's real microphone); the guest app release and EvolveJarvis gate wait for a peer's uncommitted work in that checkout (a build bundles the working tree); recall on the owner's real microphone is unmeasured in the browser (the Python spotter woke 1 time in 3 on it).
