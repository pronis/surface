# Cockpit look: contrast, frames and a calmer Today panel

The owner asked (2026-11-24) for a cockpit that "looks dashing": strong contrast between elements, more difference in colours, something surrounding the panels, a header whose parts stop crowding each other, and a Today clock replaced by something that looks better ("common good sense"). The design skills used are `impeccable` (critique, polish, craft floor) and `frontend-design`.

## Done

- Contrast tokens, a calmer clock and the header icons in toolbar order (`58d43f6`).
- Themes as a list the header steps through, with a Cyberpunk theme (`098c6f5`); a theme is one token block in `cockpit/style.css` plus one entry in `cockpit/model.js` `THEMES`.
- Gate fixes: `pageshot.py` lint (`92a4bf5`), the phone-width Marketplace leg polls its overflow (`e4dbe27`).
- The deck's volume slider is drawn by the page (3px track, 10px knob, 56px wide) instead of WebKitGTK's GTK scale, and the dock-lines padding sums follow it.
- Panel frames: a bezel ring in the ground colour, a frame line in `--frame`, a soft shadow in `--shade`, and a heading band in `--head` (`62a13ac`).
- The Today ring dial is replaced by the time as plain type over a day line: the hours from 06:00 to midnight, timed events as blocks standing on the line, sunset, a now tick, and the music spectrum rising from the line while it plays. At rest it draws once a minute instead of 20 times a second; `selftest.py`'s `DAWN_FIT` and the day-line draw-count legs grade it, the freeze legs now with music on so a zero means frozen.

## Left, in order

1. **Header deck, checked on the real window.** The owner's screenshot (1920px) showed the status line, the genre chip "Space", the track title and the volume knob crowding, and the orb's state label hanging over the panel edge. After the slider fix, look again in the WebKit window and adjust only what still overlaps; any moved control joins `OVERLAPPING`/`COVERED` in `cockpit/selftest.py`.

Each chunk ends with `sh cockpit/check.sh` (unsandboxed, `TMPDIR=$(mktemp -d /tmp/gate.XXXX)`), a pathspec commit, and `./.conductor-check` once. The gate's Messages-addon leg ("with the Messages addon on the page is wrong") was red on some runs and green on reruns: before trusting a red there, rerun once; if it repeats, change that leg's single read into an `until`.
