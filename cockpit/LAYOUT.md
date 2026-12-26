# The cockpit layout document

Which panels are on which page, and exactly where — a JSON document instead of the five `grid-template-areas` blocks the page used to carry in CSS. Rearranging the dashboard used to be a code edit; now it is a document the owner edits from the page itself, through edit mode.

The document lives at `~/.config/pronis/cockpit-layout.json` (`PRONIS_COCKPIT_LAYOUT` overrides the path), written through the gateway and never by the page directly. The page asks for it over the socket it already holds — `{"type":"layout"}`, answered privately as `layout.read` carrying `{"layout": ...}` — and saves it the same way — `{"type":"layout.save", "layout": <document>}`, answered as `layout.saved` carrying the validated document, or `{"error": "..."}` if `src/surface/layout.py`'s `validate()` refused it. `gateway.py` answers both only to the client that asked (`private`, not `emit`): the owner's own arrangement is not an event, so it is never broadcast to another open client and never written into the session log the replay view can scrub, the same treatment a vault note or a past transcript gets. On load the page asks for the stored document and fetches `cockpit/layout-default.json` — the arrangement shipped with the page — at the same time, and renders the stored one only if the gateway answered with something that actually looks like a document (at least one page) inside 1.5 seconds; anything slower, absent, or unparsable falls back to the shipped default, so a box with the gateway down still opens on a shaped dashboard rather than a blank grid.

The gateway stays the source of truth, but the page no longer waits on it when it has been answered before. Whatever the gateway last confirmed — the document `layout.read` answered (the shipped default when that was `{}`), or the one `layout.saved` echoed — is kept in the browser's `localStorage` under `pronis.layout`, and the next load renders that copy as soon as `layout-default.json` has arrived, instead of an empty window for the socket's round trip. When the gateway's answer then arrives, an equal document changes nothing; a different one (an edit made in another window or on the other box) is written over the copy and the page reloads, so it is drawn through the same single render every other load takes — the same reason ↺ reloads (below). With a copy on screen nothing is blank, so the 1.5-second ceiling does not apply and a late answer still counts; no answer at all (the socket failing) leaves the copy on screen. Without a copy (first open, private mode, storage that throws) the page waits exactly as described above.

The stored document never reaches the other box or a fresh profile on its own: it lives in `~/.config/pronis/`, outside the repo. To make the owner's arrangement the shipped one, run `python cockpit/promote_layout.py` and then the gate. It copies the stored document over `layout-default.json`, keeps the shipped words for any text box the stored copy leaves blank and the shipped description of any page or panel the owner never rewrote, and puts any surface the owner never placed at the bottom of the board instead of dropping it — if the stored document still has a board. Without one those surfaces are left off the shipped layout and stay in the add picker. The shipped layout has had no board since 2026-10-12, so `cockpit/selftest.py` no longer renders it: the browser gate serves `cockpit/fixtures/layout-gate.json` (the arrangement shipped before then, with its long Board and text boxes) as `layout-default.json`, and `tests/test_layout.py` checks the real shipped file is valid and places only panels `index.html` has. A new panel the gate must grade goes in that fixture too.

A fitted page whose `rows` is deeper than its deepest panel has to be fitted again (⤡) before promoting, or the gate refuses it.

The shape:

```json
{
  "version": 1,
  "columns": 12,
  "pages": [
    {
      "id": "board",
      "title": "Board",
      "rows": 0,
      "cellHeight": 38,
      "items": [
        { "surface": "system", "x": 0, "y": 1, "w": 4, "h": 5 },
        {
          "surface": "band-running",
          "x": 0,
          "y": 0,
          "w": 12,
          "h": 1,
          "title": "Running",
          "subtitle": "every part of the composition"
        }
      ]
    }
  ]
}
```

One document, several pages, each page a grid twelve columns wide and a list of items — one per placed panel, naming the `data-surface` it occupies and the cell rectangle (`x`, `y`, `w`, `h`) it sits in. `columns` is always 12 and `version` is always 1; both are written by the server on every save regardless of what came in, so neither is worth setting by hand.

Outside edit mode no grid library runs: `layout.js` writes each item's cell onto its panel as the same `--gs-x/y/w/h` properties and `gs-*` attributes GridStack would, and `style.css` turns them into a position. GridStack is started only on entering edit mode, where its drag and resize are needed, and dropped again on leaving; placing a page through it cost 100–160 ms in WebKitGTK on every open, for gestures nobody can use outside edit mode. Both paths put a panel on the same pixels, which `cockpit/selftest.py` checks against the document on the way in and out of edit mode.

## Two page kinds, not a Board special case

Every page is one of two shapes, and a page picks which by its `rows` value. This is a standing requirement of the format, not a rule bent once for the Board: any page, including one the owner adds from scratch in edit mode, can be either.

A page with `rows` set to a positive number **fits the window exactly**. Its row count is fixed, and the height of one row (`cellHeight`) is computed so that `rows` of them exactly fill the space: `cockpit/layout.js`'s `fitPage()` divides the _scrolling parent_'s (`main`'s) own height by the row count, not `#grid`'s — `#grid` holds nothing but absolutely positioned items and has no height of its own, so a cell height computed from its own height would divide the answer by itself and collapse every row to a pixel. `rows` sizes the cells and is never a floor: a panel placed or stretched below it extends the page past the window, and `main` scrolls down to it, while every panel above keeps its size.

A page with `rows` set to `0` **is as long as its content, and scrolls**. It has no row ceiling, so a panel can be placed however far down the page needs it, and its `cellHeight` is used as a literal pixel value (its own, or the document's, or 38 by default) rather than computed from anything. This is the Board's shape — dozens of rows of tiles read top to bottom — but any page can be switched into it from edit mode's ↕ control.

While a page like that is being edited it also keeps a tail of six empty rows past its deepest panel (`EDIT_SPARE_ROWS`), which is what there is to scroll into and what leaves cells free to add a panel _below_ everything rather than only beside it. Outside edit mode the tail is gone and the page ends where its content does.

A fitting page gets the same tail in edit mode, and a panel dragged or stretched into it leaves `rows` alone: only ⤡ changes it. Growing `rows` to cover that panel shrank every cell, so the whole page was squeezed into the window instead of the new panel waiting below it to be scrolled to (`syncItems` in `edit.js`).

Making a scrolling page fit the window sets `rows` to the deepest point any of its current items reach (`max(y + h)` across the page), never a flat guess — a flat 12 on a page whose panels already sit twenty rows down would leave them hanging below the window. Every panel with nothing beneath it in its own columns then grows down to that last row, so each column lands on the window's floor, not only the deepest one. Going the other way sets `rows` to `0` and writes the height the page is being _looked at_ into its `cellHeight`, so nothing on it changes size at the moment of the switch; falling back to the document's own 38px instead would shrink every panel on a page whose rows were twice that tall, and leave it too short to scroll at all.

## A text box

Most surfaces bring their own content. A text box brings none: it is an `<h2 class="band">` in `index.html` with nothing inside it, and the words it shows — a title and one sentence under it — come from the item that places it, as `title` and `subtitle`. Both are optional; a box placed with neither reads "Text" until it is given something.

The board's five bands are text boxes, not a special kind of heading: the stage names a request moves through are the shipped document's words, and any of them can be retitled from the page. Every other text box is one the owner added: the add-panel list offers a single "Text box" entry, and picking it mints a fresh `text-<id>` surface. Those have no line in `index.html` — `layout.js` builds the empty heading for each `text-…` surface a page places — so there is no fixed number of spares and no entry per box in the list.

A box placed by an item that carries _no_ `title` key at all falls back to whatever `layout-default.json` says for that surface — which is what keeps a layout arranged before text boxes existed reading "Running" rather than "Text". A title the owner deliberately cleared is `""`, not a missing key, and stays cleared.

Because the words live on the item rather than on the element, the same box reads differently on two pages, and `layout.js`'s `bandText()` rewrites it on every page switch. **The pencil beside the words**, visible in edit mode, is what changes the title and the sentence: two native prompts in a row, where an empty answer clears the field and Cancel leaves both as they were. Double-clicking the box does the same thing.

## What a panel is for: `descriptions`

Every panel carries one sentence saying what it is for. Resting the pointer on a panel's name (its heading) shows it as a tooltip; in edit mode it sits across the foot of every panel at once, and clicking it opens a field to rewrite it (Enter or clicking away keeps the new words, Escape puts the old ones back). The add picker shows the same sentence on each name.

The sentences live in the document, at its top level, keyed by surface:

```json
"descriptions": { "talk": "Talk to hai: past conversations on the left, the live one on the right." }
```

They are per panel, not per placement, so a panel reads the same on every page it is put on. `layout-default.json` ships one for every panel in `index.html`, and a stored layout without a sentence for some surface falls back to the shipped one — the same fallback a text box's words get. A sentence the owner cleared is `""` and stays cleared. Text boxes have none: their own words are already what they say.

A page carries its own sentence the same way, as the page's `description` rather than an entry in `descriptions` (a page id can also be a surface's, as `research` is). Resting the pointer on a page's tab shows it; in edit mode it hangs on a line under the tab of the page on screen, and clicking that line opens a field to rewrite it. A stored page without one falls back to the shipped page of the same id.

```json
{
  "id": "coding",
  "title": "Coding",
  "description": "The agents' terminals, one tab each, …",
  "rows": 12,
  "items": []
}
```

## What `validate()` refuses

`src/surface/layout.py`'s `validate()` is the whole contract, checked server-side on every save (what arrives over the socket is untrusted input, written straight to disk if it passes). It raises on the first thing wrong, and a refusal loses the whole document, not just the page that broke a rule:

- The document is not an object, or has no `pages`, or `pages` is empty.
- The whole document, re-encoded as JSON, is over 256 KB.
- `columns` is present and is not `12` — the grid is always twelve columns wide.
- A page's `id` is not a string matching `^[a-z0-9][a-z0-9-]{0,63}$` (lowercase letters, digits and hyphens, up to 64 characters, never starting with a hyphen), or the same `id` appears on two pages.
- A page's `title` is present but is not a non-blank string of 64 characters or fewer (a missing title falls back to the page's `id`).
- A page's `rows` is not a whole number from 0 (a long page) to 400.
- A page's `cellHeight` is not a whole number of pixels from 8 to 400.
- A page's `items` is not a list.
- An item's `surface` is not a string matching the same name pattern as a page `id`, or the same surface appears twice on one page.
- An item's `x`, `y`, `w` or `h` is not a whole number, or is out of range — `x`/`w` against the 12 columns, `y`/`h` against the 400-row ceiling.
- An item's `w` or `h` is less than 1 — a panel is at least one cell.
- An item's `title` or `subtitle` is present and is not text of 64 (title) or 160 (subtitle) characters or fewer.
- `descriptions` is present and is not an object mapping a surface name to text of 240 characters or fewer.
- A page's `description` is present and is not text of 240 characters or fewer.
- An item's `x + w` runs past column 12, off the right edge of the grid.
- **Two items on the same page overlap** — any cell any item covers is claimed once; a second item claiming an already-claimed cell is refused, because a panel painted on top of another with no way to reach the one underneath is a layout nobody could edit their way back out of from inside the page it is covering.

## Adding a dashboard element

Add one `<section class="panel" data-surface="your-name" data-category="System">…</section>` inside `#grid` in `cockpit/index.html`, and one entry `{"surface": "your-name", "x": …, "y": …, "w": …, "h": …}` in a page's `items` in `cockpit/layout-default.json`, plus its sentence under `descriptions` there — nothing else. There is no registration anywhere else: no CSS grid-area, no entry in `layout.js`, `app.js` or `modes.js`. `data-surface` is the one name both files have to agree on, and it follows the same lowercase-letters-digits-hyphens pattern `validate()` checks. Give the section a leading `<h2>` — its first text node is the label edit mode's "add" picker shows for the surface, so it should read as a short name on its own (`Talk`, `Trust`), not a sentence. Give the section a `data-category` too, one of the names in `CATEGORIES` in `cockpit/edit.js`: it is the heading the add picker lists the panel under, and `tests/test_layout.py` fails on a panel without one. Whatever the panel needs beyond that — its own markup, its own socket handling, its own data — is the element's own business, exactly like every panel that exists today; this document only ever decides where it sits, never what it shows.

The `layout-default.json` entry is optional: a surface that exists in `index.html` but is not placed on any page in the default document simply does not ship on screen, and can still be found through the "add" picker on any page it is not already on. Leaving it out is the right choice for something the owner should choose to add rather than something every box should open with.

## A panel on top of the screen

`cockpit/overlay.js` opens any `section[data-surface]` on top of the page: `openPanel(surface)` (or `window.pronisPanels.open(surface)`) moves the section into a modal `<dialog class="reader lift">` with a Close button, and closing it (Close, Escape, a click on the backdrop) puts it back where it was with its own hidden state, classes and style. Any element carrying `data-open-panel="<surface>"` opens it on a click, with no code of its own. A jump to a surface that no page places (`pronis:jump`, an Activity line, the palette) opens it on top too, so a panel can live off the grid and still be reached. `window.pronisPanels.register(section)` parks a section built after load (an addon's) where the overlay can find it. Each open and close fires `pronis:panel-open` / `pronis:panel-close` on the section. The shipped layout uses it for Research (Talk's **All research**), Prospects (Home's **Sources**), Approvals (the floating cards' "N more waiting") and the run ledger (the Background heading's **runs**).

## An addon's panel

An enabled addon's panels are not in `index.html`: `cockpit/addons.js` asks `/addons/panels.json` on load and builds one `section.panel[data-surface]` per entry inside `#grid`, so the add picker, the pages and `window.pronisPanels.open(surface)` treat it like a core panel. The panel's `html` file is the section's inner markup and should lead with an `<h2>` (one is made from the id when it has none), its `js` loads as a module and its `css` as a stylesheet link. A panel whose surface the page already has is skipped with a console warning, and a box with no addon, or a server that does not answer, mounts nothing; a disabled addon's panel is simply not listed, and a layout item naming it is skipped like any stale surface.

A panel with no `js` in its manifest is drawn by the `Panel` class below as it is: it asks its Python for `read` and shows the a2ui tree the answer carries. The section's heading is then the manifest's `title`, or the id.

## The Panel class

`cockpit/panel.js` exports `Panel`, the page half of a panel; `surface/src/surface/panels.py` exports `@panel`, its Python half. `new Panel("<id>")` takes the section whose `data-surface` is `<id>` and moves what is under its heading into a `.panel-body`, the way layout.js gives every placed panel one (or uses the body it already has). A section has one Panel: a second `new Panel` on it throws. Every core section in `index.html` is a Panel (`selftest.py` checks it), and every gateway frame the core reads is registered by the module that draws it, with a literal name (`tests/test_frame_routes.py` lists them); `app.js` names no frame: it hands every CUSTOM frame to the seam. A section a classic script draws (the board, the terminal) is claimed in `classic.js`, which also turns `layout.*` into the `document` event layout.js hears; the a2ui panel and page frames are in `stream.js`, because `panel.js` imports `a2ui.js` and a module on that path cannot build a `Panel`.

| member | what it does |
| --- | --- |
| `ask(action, payload)` | sends `{type: "<id>.request", id, action, ...payload}` and returns a Promise of the `<id>.read` frame with the same `id`. It rejects when the answer carries `error`, when the socket is closed, and after `timeout` milliseconds (20,000 by default) with no answer. An answer to a request this page did not make, or made before a reconnect, is dropped. |
| `refresh()` | draws the panel: by default it asks `read` and shows the answer's `tree` against its `data`. It runs on every socket open and reconnect, when the panel is opened on top of the page (`pronis:panel-open`), and every `every` seconds while the panel is on screen. A refresh asked while one runs joins that one. An error from the drawing is shown on the error line; the next good draw clears it. It waits for the a2ui catalogue to have loaded, so a first draw never renders every component as unknown. |
| `show(tree, data)` | renders an a2ui tree (`PAGE_FORMAT.md`) into the body. A `{"path": "/a/b"}` binding reads `data`, not the page's state. Each `button` in it asks its `action` with its `payload` when pressed, then shows the tree that answer carries or refreshes; a `confirm` button acts only on a second press within five seconds. |
| `on(name, fn)`, `onType(type, fn)` | a gateway frame by its CUSTOM name (`fn(value, frame)`: the frame carries `timestamp`, and `replay` when replayed), or a raw frame by its type (`fn(frame)`). Every listener of a frame gets it; one that throws is logged and the others still run. |
| `el(tag, text, cls)`, `button(text, fn, cls)`, `arm(text, act, cls)` | building blocks for a panel that draws its own markup; `arm` is the two-press control for anything that deletes, sends or spends. |
| `error(text, keep)` | sets the error line; `""` hides it. With `keep`, good draws leave the line in place for 10 seconds and the first one after clears it; any `error` call replaces it. A button press cut off by a reconnect is shown this way, saying it may or may not have happened. |
| `Panel.all` | every panel built on this page, by surface. |

Options: `new Panel(id, {refresh, every, timeout})`, where `refresh(panel)` replaces the default drawing. A subclass may override `draw()` instead.

`@panel("<id>")` registers a function `fn(action, message) -> dict` as the answer to `<id>.request`, for the cockpit's own socket only (a coding agent's token is refused at dispatch). It runs on a worker thread, off the socket's turn; an exception, or an answer that is not a dict, becomes `{"error": ...}` on the panel. A panel that needs the gateway (its config, a token for a model call) registers with `@panel("<id>", gateway=True)` and is called as `fn(action, message, gw)`; `panelcheck.py` has no gateway and passes `None`. `state_dir("<id>")` is the folder a panel keeps what it must remember in (`$XDG_STATE_HOME/pronis/panels/<id>`). Surface imports an addon's handlers when it starts, so a newly enabled addon's panel answers only after Pronis surface restarts; until then the panel says so.

`cockpit/panelcheck.py <addon folder>` checks an addon's grid panels headless, against its real Python, without the box's gateway: it fails on an uncaught error from the addon's files or a console error naming the panel, no answer, an error line, an empty panel, an unknown component or an unresolved binding; it presses each button, drops the socket while its first button's press (or, with no button, a draw) waits, and expects the panel drawn again within 12 seconds with a cut-off press still saying so (a panel drawing with its own frames instead of `ask` gets only the redraw check), then reloads the page and reads the panel again. It serves the addon's files where the box does, at `/addons/<id>/<basename>`. The gate runs it on `fixtures/panel-addon` and on `fixtures/panel-broken`, which must fail.

## Edit mode

The pencil in the header's window menu (`#head-edit`, inside `#head-win-menu`) toggles `body[data-edit]` on and off; `cockpit/edit.js` reacts to that attribute rather than the click itself. Escape also leaves edit mode, unless a picker or a `<dialog>` is open, in which case Escape closes that first.

While editing, the mouse wheel scrolls the page itself wherever the pointer is, never a panel's own list or terminal (the open "+" picker still scrolls its own list), so the empty rows below the panels can always be reached; and a panel's resize grip shows whenever the pointer is over it.

Entering edit mode starts GridStack on the current page with its drag and resize turned on, decorates every panel — on or off the current page — with a small "×" in its corner, and decorates the page strip with a "×" on each page button and a "+" to add another.

**Delete a panel** by clicking its "×"; it is pulled off the page and hidden at once, saved immediately. **Delete a page** from the "×" on its mode-strip button, in two clicks: the first turns it red and writes "click again to delete" beside it, the second deletes (left alone for three seconds, it disarms). ↺ asks the same way. The last remaining page can never be deleted — a layout with zero pages is not a document `validate()` accepts, and the page enforces the same floor before it ever reaches the server. Deleting the current page switches to its neighbour.

**Add a panel** by hovering an empty cell — a "+" appears wherever the cell is free, at least one surface is not already on the page — and clicking it opens a picker of every surface not yet on this page, by its heading label — a blank text box, having no heading yet, is listed by its own name. The picker groups them under category headings (Your day, Ask the box, Coding agents, Trust and spend, Memory and input, Background, System, in that order), so a long list scans by kind. Panels the layout places on no page at all go in a last group, "Not on any page", each with its category dimmed after its name: those are the ones not in use, and least likely to be wanted. The "Text box" entry closes the list. Clicking that same "+" again closes the picker without picking anything. Picking one places it at that cell, grown greedily wider then taller from a single cell up to a 4×4 cap, stopping at whatever is actually free; this is a good-enough greedy guess, not a true largest-empty- rectangle search, since a panel here never grows past 4×4 anyway.

Hovering a name in that picker **previews** it: the panel itself, with its own live content, placed on the grid at the size and position picking it would give it. It is the real element, placed for real and taken back when the pointer leaves, so a preview cannot drift from what the click would do — but every write to the document is gated on no preview being up, so it never reaches the page's item list, the gateway or the file. The picker stands to the left of the hovered cell when there is room, since a panel grows right and down from that cell and a list directly below it would cover what it is there to show.

**Drag and resize** are GridStack's own gestures once move and resize are turned on; nothing else compacts around them, so a panel stays exactly where it is dropped or sized to. Every drag or resize re-derives the page's whole item list from what GridStack is showing on screen — never a patched update to one item — and saves it 400 milliseconds after the gesture settles, so a long drag costs one write instead of one per pixel moved.

**The page controls** — ⤡ and ↺ — sit before the window menu and are visible only in edit mode. ⤡ fits this page to the window; a page fitted that way still grows and scrolls when a panel is placed below it. ↺ restores the shipped layout: it re-fetches `layout-default.json`, saves it as the stored document (waiting up to two seconds for the gateway to confirm), and reloads the page — the plain boot sequence rebuilding the grid and the mode strip, rather than this file trying to rebuild either by hand.

**The window resize grip**, bottom-left and edit-only, resizes the native window that hosts the cockpit rather than any panel. Pressing it posts `{"resize": "corner"}` to `window/window.py` over the WebKit message handler the header drag already uses, which arms the gesture; the window itself waits for six pixels of pointer travel before handing off to a `begin_resize_drag` from the window's bottom-left corner — the corner opposite the one the window stays anchored to, so the top-right corner never moves under the drag. It only does anything inside the native window; a browser tab has nowhere to send that message and the grip is simply inert there. The size that results is remembered (`~/.local/state/pronis/window.json`, or wherever `PRONIS_WINDOW_STATE` points, which is how the checks keep their own size out of the owner's state) and becomes the window's own default the next time it opens.

## What this is not

This document places panels; it has no opinion on what a panel shows. The a2ui page format — a whole custom dashboard a small model authors, rewrites wholesale, and can read back unchanged — is `cockpit/PAGE_FORMAT.md`'s subject entirely, and none of it is touched by anything here. The "Page" panel (`data-surface="page"`) that a2ui page renders into is, from this document's side, one element among others: a `<section>` in `index.html`, an item in a page's `items` list, sized and moved in edit mode exactly like Talk or Trust. What it renders inside its own borders is a different document, checked by a different validator, on a different wire message.
