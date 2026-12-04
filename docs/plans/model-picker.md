# Model picker: models, not tiers; the mode in the chat

Agreed with the owner on 2026-10-21, after D.90 shipped "every picker lists every tier". Reading the result in the cockpit, he found that a tier mixes two separate choices, which model answers and how it runs: "local · one completion" and "local · agent" were the same model listed twice, and the greyed rows were options that picker could never run.

## What was decided

- Every picker uses the same code (`cockpit/model-select.js`, `src/pronis_surface/choices.py`) and lists **models**, not tiers. Subscription models still come last, and the header still has "no model" and "load when needed" at the top.
- An option a picker cannot run is **left out**, not greyed.
- **Local models are the owner's actual GGUFs**, listed by name (`models.local_models`, `choices.short_model`). Picking one in the header loads it (`models.select_local`), so the small GGUF menu beside the header folds into the picker. The Jobs, Coder and Morning pickers list the same names, but they run on whichever GGUF is loaded: a job never swaps the model under the chat.
- **One completion or agent** is chosen in the chat: a two-state switch beside the compose box, remembered across restarts. Agent mode runs tools, so the usual approval cards apply. The Coder is always an agent. Jobs keep the mode their tier already has, so their picker changes only the model.

## Facts the build has to respect

- Today the header's "local · one completion" (`ctx-local`) is not a bare completion: `select_model` stores no pick for it, so the turn goes to the engine chat, which has tools and memory. In the new switch that path is **agent** on local, and **one completion** on local is a single call to hai-context as `surface`.
- Cloud one-completion goes through hai-context's escalation lane (`route_for`, provenance filter). A cloud agent or subscription agent in the chat is a new path (`coder.run_tier` with tools); it must pass through the approval gate and the caps. Today the subscription chat runs without tools (D.90, "ship without tools").
- `background/tiers.toml` pairs a model with a runner. A (model, mode) pick maps back to the tier with that model and runner (ctx/claude-no-tools for one completion, omp/claude for agent).
- As built (2026-10-21, chosen by Claude while building, accepted by the owner the same day): the header lists every model it can chat with in at least one mode, and the switch is disabled with its reason when the picked model has only one (cloud and subscription until chunk 4), so toggling never makes the picked model vanish. The Jobs, Coder, planner and Morning pickers show one local option named after the loaded GGUF, since listing the unloaded ones would offer models that cannot run there. The Coder lists agent tiers only, so a model with only a ctx tier (deepseek-v4-pro, glm-5.3-flash) is not in its menu; the lane's automatic choice still uses them.
- Jobs store tier names in `background/jobs.toml` (`model = "ctx-local"`); a job's model pick rewrites only the model and keeps the runner.

## Chunks

1. [landed 2026-10-21] `choices.py`: options become models (each GGUF, each distinct cloud model, the subscription models), with unrunnable ones dropped; a `(model, mode) -> tier` resolver. Tests in `tests/test_choices.py`. Done-check: pytest passes, plus one test per picker that lists every option and asserts none is disabled.
2. [landed 2026-10-21] Gateway: `select_model` accepts a GGUF pick from the header (load it) and a model pick from the others; a chat-mode setting kept beside the pick (`state_file`); routing in `sources.chat_frames` reads (model, mode). Done-check: pytest, plus a fake-gateway turn in each mode.
3. [landed 2026-10-21] Cockpit: drop the GGUF menu, add the compose-box switch, make `model-select.js` render no disabled options. Done-check: `cockpit/check.sh` with the switch pressed both ways, plus a screenshot of the header.
4. Agent mode for cloud and subscription in the chat (the new tool path). It gets its own session, after 1 to 3 have landed.
5. [landed 2026-10-21] Docs: the D.90 addendum in hai-os `DECISIONS.md`; no hai-surface docs page described the GGUF menu or greyed options.

## The drawn menu (2026-11-27)

The owner found the native menu plain and too wide: the browser's own popup sizes itself to the longest option, cannot cut a name with an ellipsis, and takes only a background and text colour. He approved a mockup (a still picture, never committed) on 2026-11-27 ("dewit"): a menu the cockpit draws itself, in its own colours and monospace, with a status dot on the closed picker and on each row (green running, amber busy, hollow idle), small uppercase group headers that can carry the box's state on the right ("USB · resting 0:40"), each row's state in grey on the right ("running", "loads ~1 min", "friend · busy", a cloud model's spend today), the picked row in teal with a bar on its left, a hover card with the full name and where it answers, long names cut with "…", and "type to filter" with arrow keys and Enter. The header picker comes first; the Coder, Background and Morning pickers take the same menu, since they all go through `model-select.js`.

### Chunks

A. Done (hai-surface ba64481). **`choices.py` sends state, not marks.** Each option gains `state` (`running`, `loaded`, `idle`, `busy`, or absent) and `meta` (the short grey text). The "✓" marks leave the labels of model rows; the header's power rows ("load when needed", "share with friends", "transcribe on …") become `on: true|false` instead of a "✓ " prefix. Files: `src/pronis_surface/choices.py`, `tests/test_choices.py`, `tests/test_sharing.py`. Done-check: the suites pass; one test lists every option of every picker and asserts each `state` is one of the allowed values.

B. Done (hai-surface 8286e8c, 29338b6). **`model-select.js` draws the menu.** The `<select>` stays in the page as the value and the `change` event every caller already uses (`answering.js`, `coder.js`, `jobs.js`, the Morning page), hidden from sight; a button and a listbox are drawn beside it from the same options. Keyboard and screen readers: the button opens the list (Enter, Space, ArrowDown), the list is `role=listbox` with `aria-activedescendant`, arrows move, Enter picks, Escape closes and returns focus, typing filters. Power rows render as switches at the end of the list. Files: `cockpit/model-select.js`, `cockpit/style.css`, `cockpit/index.html` only if the mount needs it, `cockpit/selftest.py`. Done-check: the selftest opens the header menu, picks a model by keyboard and asserts the hidden select's value and the `change` handler's call; screenshots of the open menu in the default dark theme and in light mode.

C. Built (hai-context 4a2586f; hai-surface: `choices.box_rest`, the group heading's countdown); live once hai-context and hai-surface restart. Only a box plugged in here: another box of the owner's says only `busy` (its door's `hai_load`). **The box's rest and the queue reach the picker.** hai-context's `/v1/guests/queue` adds, per box, the seconds of rest left and how many requests wait; the gateway passes them into the box group's header and each shared row's meta. Files: hai-context `gate.py`/`boxes.py`/`app.py` and its tests, hai-surface `sources.py`/`choices.py`. Done-check: tests on both sides; after a hai-context restart (the usual guest rule), the open menu shows the rest counting down after a Tiiny request.

D. Done (hai-os eca9e3e and the rest line). **Docs.** `docs/models.md` (hai-os), where the model menu is described: the dots, the grey states, the filter. Done-check: the page describes what the screenshot shows.
