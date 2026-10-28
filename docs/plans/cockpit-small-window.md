# Cockpit in a small window: what is left

Asked for by the owner on 2026-10-28, to be built on 2026-10-29. Already shipped the same
day: the header's page strip gives way in steps (`cockpit/header.js` `fitHeader`), and the
terminal panel's three button rows stay one line and scroll sideways.

## To build

1. **Up close opens fitted to the window, every time.** Opening the up-close terminal
   (`cockpit/terminal.js`, `savedFloat` / `placeFloat`, key `hai.terminal.float`) fills the
   cockpit with the 24px margin, whatever size it was left at. It can still be moved and
   resized while open; that size no longer decides the next opening. Update the "Up close"
   line in `hai-os/docs/terminal.md` ("it opens where you last left it"). Done-check: the
   cockpit check opens it, resizes it, closes and reopens it, and finds it fitted again.
2. **Edit mode shrinks the page strip like the rest.** Today edit mode only uses steps 0
   and 3 (`fitHeader`: `steps = … ? [0, 3]`), so its pages keep their names. The reason was
   that a page's delete × beside a bare digit does not say what it deletes. The owner
   expects the same digits in edit mode. To keep the delete safe, the × could carry the
   page's name in its hover title and in its confirmation (to check how it confirms
   today). Update the page-strip paragraph in `hai-os/docs/surface.md`.
3. **Condensing by grouping.** When space runs out, the header's buttons of one kind go
   together into a small menu per kind, and the model picker shows a shorter model name.
   Which groups (the page strip, the face's controls in `#head-controls`: theme, do not
   disturb, shut down after activity…) and at which fit step is to settle with the owner
   before building.
