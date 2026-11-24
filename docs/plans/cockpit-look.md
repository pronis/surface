# Cockpit look: contrast, frames and a calmer Today panel

The owner asked (2026-11-24) for a cockpit that "looks dashing": strong contrast between elements, more difference in colours, something surrounding the panels, a header whose parts stop crowding each other, and a Today clock replaced by something that looks better ("common good sense"). The design skills used are `impeccable` (critique, polish, craft floor) and `frontend-design`.

## Done

- Contrast tokens, a calmer clock and the header icons in toolbar order (`58d43f6`).
- Themes as a list the header steps through, with a Cyberpunk theme (`098c6f5`); a theme is one token block in `cockpit/style.css` plus one entry in `cockpit/model.js` `THEMES`.
- Gate fixes: `pageshot.py` lint (`92a4bf5`), the phone-width Marketplace leg polls its overflow (`e4dbe27`).
- The deck's volume slider is drawn by the page (3px track, 10px knob, 56px wide) instead of WebKitGTK's GTK scale, and the dock-lines padding sums follow it.

## Left, in order

1. **Panel frames and surface separation.** `.panel` (`style.css`, "A panel is glass") and `h2` (the engraved label) carry the look. Proposed by Claude: a heading band tinted per theme with its own bottom edge, an outer shadow with offset and blur so panels sit above the ground, and corner accents in the theme's accent on the frame. Each value is a token per theme, never a literal. Done-check: headless shots (`python3 cockpit/pageshot.py <prefix> morning cockpit --width=1920 [--theme=<id>]`, unsandboxed) in dark, light-blue and cyberpunk show panel, heading, row and ground as four clearly different steps.
2. **Replace the ring dial on Today.** Today the ring (`morning.js`, "the ring" section: `sizeRing`, `draw`) carries three jobs: the time, the music spectrum, and the seconds and slow arcs. Proposed by Claude: the time as clean type beside the greeting, plus a horizontal day line with today's agenda events, a now-marker and sunset (weather has `sunset`), whose baseline carries the music spectrum while music plays. At rest it redraws once a minute instead of 20 times a second. This rewrites `selftest.py`'s `DAWN_FIT` and the ring draw-count legs (`__ringDraws`, "an idle Morning ring drew") and the Today panel's `?` page.
3. **Header deck, checked on the real window.** The owner's screenshot (1920px) showed the status line, the genre chip "Space", the track title and the volume knob crowding, and the orb's state label hanging over the panel edge. After the slider fix, look again in the WebKit window and adjust only what still overlaps; any moved control joins `OVERLAPPING`/`COVERED` in `cockpit/selftest.py`.

Each chunk ends with `sh cockpit/check.sh` (unsandboxed, `TMPDIR=$(mktemp -d /tmp/gate.XXXX)`), a pathspec commit, and `./.conductor-check` once. The gate's Messages-addon leg ("with the Messages addon on the page is wrong") was red on some runs and green on reruns: before trusting a red there, rerun once; if it repeats, change that leg's single read into an `until`.
