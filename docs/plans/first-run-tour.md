# First-run tour

A guided walk through the cockpit for someone who just installed a box. Asked by the owner on 2026-11-26: it must not start before the interface is open, must not start aggressively, and a gold cue around the face invites the click that starts it. Once started, the box narrates each step aloud (when it can speak) and writes the same words into the Talk thread, so the tour reads as the AI talking. Every step can be skipped, and so can a whole chapter.

## Shape

- **Trigger.** The first cockpit on a box still claims the Marketplace intro (`marketplace.intro`, `~/.config/hai/marketplace-intro`). Instead of opening the Marketplace, the claim now lights the cue: a slow gold ring around the face plus a small "New here? Take the tour" chip with a dismiss. The cue stays across reloads until the tour is taken or dismissed (`localStorage["hai.tour"]`). Clicking the face while the cue is lit starts the tour instead of opening the library. The tour's Marketplace chapter replaces the old automatic opening.
- **Replay.** The palette (Ctrl+K) carries "Take the tour", and the library's How-to tab lists it first.
- **Script, not a model.** Each step's words are fixed text in `cockpit/tour-steps.js`. The model never writes the tour (ENGINEERING.md: a model may oversee a run, never be needed for it). The words go into the live talk through the existing `say_in_talk` (one new socket message, `tour.say`), so the model sees them on the next turn and can answer follow-ups. Speech goes through the existing `voice.say` path, only when the box speaks and the voice toggle is on; the card has its own mute.
- **Steps act on the real UI.** A step may switch page (`HaiLayout.showPage`), open the library on a tab, open a document (`hai:library`), open the Marketplace on a tab (`openMarketplace`), or open the window menu. A spotlight rings the target; the card sits beside it in the top layer (popover), keyboard: → / Enter next, ← back, Esc ends.
- **Motion.** The cue's ring turns slowly; `prefers-reduced-motion` makes it a still glow. This is the one moving thing, shown only until taken or dismissed (the no-motion rule is for status marks that stay).

## Per panel, replayable (owner, 2026-11-26)

The owner changed the shape mid-build: "per panel and replayable … there is a lot to say over this coding panel, from omp-hai to coder to openjarvis". So:

- **One engine, many tours.** `cockpit/tour-steps.js` exports a table of tours keyed by name: `welcome`, and one per panel surface (`terminal`, `talk`, `model`, `sharing`, `trust`, `jobs`, …). A panel without an entry simply has no tour button.
- **Welcome stays short** (about 7 steps): the face, the four pages in one pass each, the name and the library, the Marketplace's three tabs, then "each panel has its own tour: the ▸ beside its ?".
- **Per panel tour**: started by a small tour button beside the panel heading's `?` (where `library.js` puts it), and from the palette ("Tour: Terminal"). Every tour is replayable; the welcome cue only lights once.
- **Deep tours where the depth is**: the terminal panel covers its launchers (claude, omp with the `omp-hai` config, coder: the coding lane that runs in the background and lands on a branch), the OpenJarvis engine behind Talk and its tools, and the trust dial; Setup's model and sharing panels cover how models are shared.
- The facts for each tour come from the panel's own `?` page and the sources below; a step that names a file or a command is checked against the code before it ships.

## Chapters (welcome tour)

1. Welcome (the face).
2. The four pages: Home, Setup, Coding, Cockpit, how each is used.
3. Finding your way: the name (main document), the face (library), each panel's `?`, Ctrl+K.
4. The documents to read first: the main document, The box hub, `COLLABORATING.md`.
5. Make it yours: Edit layout.
6. The Marketplace: Addons, Companions, Blueprint.
7. Under the hood: the OpenJarvis engine and how models are shared.
8. Done: hand over to Talk.

## Chunks

1. **Gateway: `tour.say`.** `src/hai_surface/handlers/` gains `tour.say` (cockpit only): validated `id` (`tour-…`) and text, `say_in_talk` into the live talk, `speak` true reads it aloud through the same code as `voice.say` (factored, not copied). Done: a test in `tests/` drives the handler and finds the assistant message in the saved talk; a bad id or empty text writes nothing.
2. **Cockpit: tour engine, tours, cue.** `cockpit/tour.js`, `cockpit/tour-steps.js` (welcome + per panel), `cockpit/tour.css`; `marketplace.js`'s intro lights the cue instead of opening; the tour button beside each touring panel's `?`; palette entries. Done: selftest drives start → next through every step → end on a served cockpit, each step's target present, no console error; screenshots of the cue, a spotlit step and the Marketplace chapter.
3. **Library and docs.** `COLLABORATING.md` becomes a library entry; `docs/surface.md` and `docs/tutorials/first-box.md` ("Your first five minutes") describe the tour; `docs/marketplace.md` describes the changed first open. Done: hai-surface `tests/test_library.py` green, prettier clean.

## Progress

- Chunk 1 done on branch `tour` (worktree `~/.cache/worktrees/hai-surface-tour`): `tour.say` in `handlers/speech.py` (`say_aloud` factored out of `voice.say`), pinned in `tests/test_gateway.py` `GUARDED`, tests in `tests/test_speaking.py`; 347 passed with `PYTHONPATH=src`.
- Chunk 2 done on `tour`: `tour.js`, `tour-steps.js` (welcome, 14 steps; terminal 9, trust 3, talk 6, model 3, sharing 4, jobs 3, memory 2), `tour.css`, the cue in `marketplace.js`, the palette rows in `modes.js`, Escape held in `keyboard.js`. The selftest's `ok tour` leg drives the cue, the face click, every welcome step with a real click on Next, one `tour.say` per step, the terminal tour's button and Escape, and the palette; screenshots `cockpit-tour-{cue,make,companions,terminal}.png`.
- Chunk 3 done: hai-os `docs/surface.md` "The tour", `first-box.md`, `marketplace.md` (first open), a line on each touring panel's `?` page, the page names and the + in the window menu corrected, `DECISIONS.md` D.167; `cockpit/LAYOUT.md` puts the pencil in the window menu. `COLLABORATING.md` was already a library entry.
- Chunk 4 done (44eaebf, merged 6c50e88; hai-os docs e1ed754, D.167 amended): welcome is 23 steps with five `press` steps (the name, the face, the window-menu button, the pencil, the +) and five edit-mode steps; `edit` replays them from the palette; `tour.state` and `~/.config/hai/tour-done` replace `marketplace.intro`. The selftest clicks each ringed control, sees the handbook open, and checks edit mode is on during its steps and off after Done; removing the click handler failed it at step 6. hai-surface restarted with it at 23:30 with no errors.
- Chunk 5 done (74c4f42, merged 19f3df6; hai-os docs f0d4170): welcome is 26 steps in the window, 25 in a browser (`when` drops the right-click step); its first step is the face (`press`), so the click lands on the library; new steps on the model menu, Sharing and the right click; the last step (`end`) rings Talk with "Ask here" and "Keep discovering"; `#tour-main`, the play button under the face, replays it. The selftest asserts each of these; dropping `press` on Welcome failed it.
- Not verified: the voice reading a step aloud on a box that speaks, and the popover top layer in the WebKitGTK window (both only headless Chrome).

## Chunk 4: show, then open (owner, 2026-11-26 evening)

The owner played the welcome tour and found its order confusing: a step talked about the main document but the next one opened the library; the Marketplace appeared without the + being shown; edit mode got one sentence; whether to click the ringed thing was never said. And a new arriver must really get the tour.

- **Point, then open.** A step about a control rings it and carries `press: true`: the card adds a gold line, "Click it, or press Next", and a click on the ringed control moves to the next step instead of doing its own thing. The next step then performs the action (opens the handbook, the library, the window menu, edit mode, the Marketplace), so Next and the click land in the same place. Steps that ring something without `press` never take its click (the terminal's launchers stay launchers).
- **Welcome order:** face; the four pages; the name, then the handbook open; the face, then the library open; COLLABORATING; the window-menu button, then the menu open on the pencil; edit mode (move and resize a panel, its ×, its description, the + on an empty cell, the page strip's × and +, ⤡ and ↺, leaving); the menu again on the +; the Marketplace's three tabs; the engine and models; Talk.
- **Edit mode has its own tour too** (`edit`, "Edit layout"), the same steps as the welcome's edit part, replayable from the palette.
- **Every new arriver gets the cue.** The cue no longer rides the Marketplace intro's once-per-box claim, which the always-on window's hidden page could spend, and which waited for a setup with nothing blocking. The gateway keeps one file, `~/.config/hai/tour-done` (`HAI_TOUR_FILE`), written when the tour is taken or dismissed from any browser; `tour.state` answers `{done}` on every connect, and the cue lights in every cockpit on the box until then. `marketplace.intro` and its claim go (one copy of the mechanism). A box that saw the old intro gets the cue once.
- Done: hai-surface tests and the cockpit selftest green, the selftest leg clicking a ringed control (the name) instead of Next and seeing the handbook open, walking every welcome step including edit mode and leaving it, asserting `tour.state` done is sent; screenshots of an edit-mode step and the + step; docs (`docs/surface.md` "The tour", `marketplace.md` first open, `LAYOUT.md`) and D.167 amended.

## Chunk 5: start at the face, a tour button, end in Talk (owner, 2026-11-27 night)

The owner played chunk 4: the first card says a ringed button can be clicked, the face is ringed, and its click opened the library while the tour stayed on step 1. He asked for: the tour to start where that click lands; a `?` at the top right under the face that offers two tours at once, the whole one and one of this interface; the right click that closes things; Talk named and explained, since everything ends up there and the tour ends there with a choice to ask or keep discovering; the model menu and its options, with sharing.

- **Start at the face.** Step 1 rings the face with `press`, and step 2 opens the library on How-to; the handbook and COLLABORATING follow, then the pages. Step 1 says what Talk is (the chat with the box on the Cockpit page, where every word of the tour is written) and that the tour ends there.
- **The tour button** (revised by the owner the same night: the ▶ beside a panel's "?" already means "a tour of this", so no chooser and no page tour). One ▶ for the welcome tour, `#tour-main`, on the face's bottom-right corner, mirroring the tailnet dots on its bottom-left (`.dock-face`, absolute, `top: 40px; right: -14px`, 16 px, drawn like `.tour-btn`): the face opens the library, so the tour sits next to help as a panel's ▶ sits next to its ?. It starts the welcome tour like the cue; it is inside `header`, so the selftest's `COVERED`/`OVERLAPPING` header selectors already cover it.
- **Right click.** A step, shown only inside the window (where the window catches it, `hai_window.py` `on_press`): a right click anywhere closes the cockpit back to the orb, a click on the orb opens it again, and a right click puts a notification card away. A step may carry `when` (a function), and a tour leaves out the steps whose `when` is false when it starts.
- **Models and sharing.** After the Marketplace: the header's model menu (`#model-select`): what answers chat, its groups in order (this computer, your own other boxes, friends', cloud paid per token, the Claude subscription), `no model` and `load when needed`, a greyed row says why on hover, cloud spending under the trust dial; then Sharing on Setup: lend your model to friends, and friends' models join your menu.
- **End in Talk.** The last step goes to the Cockpit page and rings Talk; its card has two buttons instead of Done: "Ask here" (ends, focuses the compose box) and "Keep discovering" (ends and rings the ▶ under the face for a moment, so the way back is shown).
- Done: selftest walks the new welcome (face click lands on the library, right-click step present in the window run and absent in a browser run if the harness can tell them apart, model and sharing steps ring their controls, the last card's two buttons both end the tour and do their thing); the ▶ under the face starts the welcome tour; screenshots of the ▶ beside the face and the last card; `docs/surface.md` "The tour" updated.

## Build notes for chunk 2

- Cockpit seams: `window.HaiLayout.showPage(id)` and the `hai:layout` event (`layout.js`); `hai:library-tab` (detail = tab id) opens the library on a tab, `hai:library` (detail `{id,title,blurb}`) opens a document (`library.js`); `openMarketplace(tab)` and `maybeIntro`/`marketplaceIntro` (`marketplace.js` ~711–728, the intro answer is where the cue replaces the automatic opening); `#head-win` menu holds `#head-edit` and `#head-market`; the face is `#avatar-canvas` in `.dock-face` (51 px, `style.css` ~490); its click opens the library (`library.js:82`). Page ids: `morning` (Home), `setup`, `coding`, `cockpit`.
- House rules that bind the build: storage through `window.haiStore` (never `localStorage`); Escape only by claiming the keyboard through `keyboard.js`; a new module must join `cockpit/selftest.py`'s served whitelist; a new header control joins `OVERLAPPING`/`COVERED` there; under XWayland the page paints on the CPU, so the ring turns in steps (about 12 fps, `steps()`), still under `prefers-reduced-motion`; card and spotlight are `popover="manual"` (top layer, like `#tip`), re-shown after a step opens a dialog so they stay above it; no `confirm()`.
- Speech: send `speak: true` only while `#compose-voice` is enabled and pressed. A box without the voice engine installed still shows the button on (it knows only `HAI_SURFACE_SPEAK`), and speech then fails to a log line: the card says the words are also in Talk, so nothing is lost.
- The main checkout `hai-surface/` had a peer's uncommitted edits in `cockpit/index.html`, `cockpit/selftest.py`, `cockpit/sharing.js` (2026-11-26 evening): merge `tour` with `--no-ff` only after checking those.

## Facts for the narration (from the docs, 2026-11-26)

- Home (`morning`): dawn, mail, agenda: the clock and greeting, the night's mail, today's calendar and tasks; from 17:00 to 04:00 it turns to journal and review (`docs/morning.md`).
- Setup: jobs (background jobs, last and next run), model (the local model file, size, window), sharing (lend your model to friends over the tailnet), gate (how far agents may go on their own, allow and deny rules), knowledge (what was read into the store).
- Coding: terminal (tabs that outlive the page: claude, omp, coder, +), activity (everything just done, newest first), history (past sessions and transcripts), trust (the dial: watch, assist, partner, unsafe; a fresh box starts on assist, each level with its cloud spend caps).
- Cockpit: talk (past talks left, the live one right), vault (recently changed notes), memory (memory kinds and writes waiting for approval).
- Header: the face opens the library (How-to, Documentation, Instructions tabs; six hubs, the box first); the name top left opens the handbook `docs/HAI-OS.html`; Ctrl+K the palette; each panel's `?` its own page; the window menu holds restart, Edit layout, Marketplace, fullscreen, small orb, hide, shut down.
- Edit layout: drag and resize panels, × removes one, + on an empty cell picks a panel by category (a Text box too), click a description to rewrite it, + on the page strip adds a page, per page fit / allow longer / restore shipped layout; saved to `~/.config/hai/cockpit-layout.json`; Escape leaves.
- Marketplace: Addons on by default: research, hands (desktop control), morning (morning brief, mail); off: money, senses-sources (desktop senses), prospects (events and news), voice (about 1.7 GB), messages. Switching on downloads the pinned commit and installs in the background; off never deletes. Companions: programs beside HAI OS (ActivityWatch, Syncthing, Obsidian, Zed, omp, Claude Code, Sunshine, Tailscale, anneal-memory, Voice), kept installed and current. Blueprint: every part of the system as a slot, what fills it, the alternatives weighed, with presets and Ask an AI.
- `COLLABORATING.md`: many people on their own machines; read the handbook, a hub, the `?` page and the blueprint slot, grep `DECISIONS.md`; start from your own problem; a disagreement becomes a setting with a safe default; risky features off by default; new features are mostly addons; write access commits to `main`, every box pulls within minutes; a bug fix goes in once `./.conductor-check` passes; a behaviour change goes through a pull request and a `DECISIONS.md` entry; Linux is the full platform.
- Engine: OpenJarvis, forked as EvolveJarvis (branch `evolve`), `jarvis serve` on 127.0.0.1:8000; the cockpit relays Talk to it and reads its events; it owns the tools (Talk's tools menu ticks them); its model calls go through hai-context (:18701), which holds the caps and ledger; from a shell, `jarvis ask` with the gateway token (`docs/tutorials/first-box.md` section 8).
- Models: chat needs one model somewhere: local (default Nemotron-3-Nano-4B Q4, about 3 GB), a friend's, a model box (a Tiiny over USB is found by itself), or a cloud tier (OpenRouter, Claude subscription). Sharing is a narrow door on the tailnet (:18710): Tailscale decides who reaches it, the Sharing panel who may use it, daily token caps, the owner goes first, only counts are kept. Cloud calls are capped by the trust dial and ledgered; privacy mode greys tiers that leave the box. Pooling laptops is off by default.

## Doc mismatches found (fix in chunk 3)

- `docs/surface.md:61` and `docs/tutorials/first-box.md` "Your first five minutes" name pages Morning, Inbox, Coding, Research; the default is Home, Setup, Coding, Cockpit.
- `docs/tutorials/first-box.md` and `docs/marketplace.md:13` put the + "in the header, left of the pencil"; both are in the window menu (`index.html:294-300`). `hai-surface/cockpit/LAYOUT.md:131` says the pencil is at the right of the header.
