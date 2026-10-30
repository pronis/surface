# Cockpit in a small window: what is left

Asked for by the owner on 2026-10-28, to be built on 2026-10-29. Already shipped: the
header's page strip gives way in steps (`cockpit/header.js` `fitHeader`), in edit mode too
with each page's × naming its page; the terminal panel's three button rows stay one line and
scroll sideways; the up-close terminal opens fitted to the window every time.

## To build

1. **Condensing by grouping.** Settled with the owner on 2026-10-29: the buttons fold into
   menus only once the digits-only strip (step 4) still does not fit, and the groups are the
   ones suggested by Claude. On 2026-10-30 the owner moved the controls' fold earlier: it comes
   right after the digits (step 3), before the strip takes a row of its own (now steps 4 and 5),
   so in edit mode the digits stay beside the face as long as they can. The same day he added
   a second group: the window's own controls (small orb, hide, restart what changed, shut down
   HAI OS) fold behind their own menu button at step 4, after the settings; the strip's own row
   is now steps 5 and 6 and the pages' fold step 7.
   - **Step 3, the controls fold.** Theme, do not disturb, shut down after activity (with its
     countdown label) and the GPU dot go behind one menu button in `#head-controls`; the
     model picker shows a shorter name (its first word). Taken when the digits beside the
     face still run under the controls at step 2.
   - **Step 6, the pages fold.** The page buttons hide and the `⌘K` palette button stands for
     them, showing the open page's digit; the palette (`modes.js`) is the page menu, so there is
     no second page picker. Taken when the digits row still wraps at step 5. Edit mode stops at
     step 5: its pencils and × need the buttons on screen, so there the row wraps instead.
   - Done-check: `cockpit/selftest.py`'s header loop gains widths where steps 3 and 6 are
     reached, asserts each folded control is reachable through its menu (`elementFromPoint`
     after opening it) and that nothing in the header overlaps; each new assertion is seen to
     fail once under a mutation; `./.conductor-check` closes OK; `../docs/surface.md` and the
     panel's `?` page describe the two steps.
   - Built on the `worktree-agent-a8b58c155daae0e3a` branch; the `../docs/surface.md` text is
     still to be changed in the composition root. In the 7-page gate fixture normal mode
     reaches step 3 at 760px, step 5 at 600px and step 6 at 450px (under the window's 480px floor); the real
     reach depends on how many pages the owner has. The open menu has no outside-click or
     Escape close yet: the header has no such pattern, and Escape belongs to the window.
