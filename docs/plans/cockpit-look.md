# Cockpit look: contrast, frames and a calmer Today panel

The owner asked (2026-11-24) for a cockpit that "looks dashing": strong contrast between elements, more difference in colours, something surrounding the panels, a header whose parts stop crowding each other, and a Today clock replaced by something that looks better ("common good sense"). The design skills used are `impeccable` (critique, polish, craft floor) and `frontend-design`.

## Done

- Contrast tokens, a calmer clock and the header icons in toolbar order (`58d43f6`).
- Themes as a list the header steps through, with a Cyberpunk theme (`098c6f5`); a theme is one token block in `cockpit/style.css` plus one entry in `cockpit/model.js` `THEMES`.
- Gate fixes: `pageshot.py` lint (`92a4bf5`), the phone-width Marketplace leg polls its overflow (`e4dbe27`).
- The deck's volume slider is drawn by the page (3px track, 10px knob, 56px wide) instead of WebKitGTK's GTK scale, and the dock-lines padding sums follow it.
- Panel frames: a bezel ring in the ground colour, a frame line in `--frame`, a soft shadow in `--shade`, and a heading band in `--head` (`62a13ac`).
- The Today ring dial is replaced by the time as plain type over a day line: the hours from 06:00 to midnight, timed events as blocks standing on the line, sunset, a now tick, and the music spectrum rising from the line while it plays. At rest it draws once a minute instead of 20 times a second; `selftest.py`'s `DAWN_FIT` and the day-line draw-count legs grade it, the freeze legs now with music on so a zero means frozen.

- The face's state label (IDLE, WORKING…) is gone: the owner tried the header without it (2026-11-24). Under the face it hung past the header onto the first panel's frame. At 1920px headless the deck's genre chip, title, slider and chat button no longer touch.

- The Trust panel's dial sits in its heading, between "Trust" and the "?", as watch / assist / partner / unsafe (hover gives the full level name and what it allows); the saved names and `data-dial` keys are unchanged, and the day the figures count is no longer shown (2026-11-24, the owner's ask).
- The header regrouped as the owner answered (2026-11-24): the play button leads the deck line; restart what changed, edit the layout and the Marketplace's + join the window menu, whose button is now a small window (lit in edit mode, green or amber when the refresh would be); the theme button lists every theme on hover; power and its caret are one split button; do not disturb is a moon, filled when on; the genre menu's follow-the-page entry reads "Music". The orb's own do-not-disturb glyph (avatar) is still a bell, pending the owner's verdict on the moon.

## Left

1. **The real window.** Every look above was judged on headless Chrome shots. The owner reloads the cockpit (the restart-what-changed icon) and judges it in the WebKitGTK window; what still crowds there is the next change.

Each chunk ends with `sh cockpit/check.sh` (unsandboxed, `TMPDIR=$(mktemp -d /tmp/gate.XXXX)`), a pathspec commit, and `./.conductor-check` once. The gate's Messages-addon leg ("with the Messages addon on the page is wrong") was red on some runs and green on reruns: before trusting a red there, rerun once; if it repeats, change that leg's single read into an `until`.
