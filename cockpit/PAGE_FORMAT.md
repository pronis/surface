# The a2ui page format

A whole custom dashboard page, authored by a small local model, rendered by the cockpit, read back unchanged, and rewritten wholesale. It scales the panel format (`CUSTOM {name:"a2ui.panel"}`) up from one card to a full page — same renderer, same catalog, same wire.

## Two pieces, never confused

**Structure** — a nested JSON tree, carried once as `CUSTOM {name:"a2ui.page", value:<the page>}`. Every node is `{"component": "<name>", "props": {...}, "children": [...]}`. This is what the model writes and rewrites; it holds no live numbers, so it never changes just because a value ticked.

**Data** — a plain object living in `model.state` (the same state every other surface already reads, delivered by `STATE_SNAPSHOT`/`STATE_DELTA`). A prop value of `{"path": "/cpu/percent"}` reads out of it at render time. `"/a/b"` (leading slash) resolves against the whole data model; a bare name (`"name"`, no leading slash) resolves against the current item inside an enclosing `each` loop, not the whole model.

The page never sees the numbers change — only the renderer re-runs, on every `STATE_DELTA` tick, against whatever `model.state` holds at that moment. That separation is what makes "read the page back unchanged" true in practice: the model's authored JSON and the ticking values never touch the same object.

## The catalog is a closed vocabulary — on purpose

A page can only use component names `cockpit/a2ui-catalog.json` already defines. **A genuinely new widget type is a catalog-and-renderer change, not something page JSON can invent.** This is the safety property, stated plainly so the ceiling is honest: the model never gets to run code, only to select from a fixed, reviewed vocabulary of tag/class/prop rules. If a dashboard needs a component that doesn't exist yet, that's a small PR against the catalog and `a2uiNode` in `a2ui.js` — never a workaround in the page JSON.

Today's page-shaped entries: `page`, `section`, `statRow`, `stat`, plus everything panels already use (`list`, `text`, `heading`, `claim`, `badge`, ...), and `button` (`label`, `action`, an optional `payload` object and `confirm`). A button does something only inside a `Panel` (`LAYOUT.md`, "The Panel class"), which sends its action to that panel's own Python; in an `a2ui.panel` frame or the page it is inert. A catalog rule can name:

- `tag` / `class` — the DOM node this component becomes.
- `text` — a prop copied in as `textContent` (may be a `{path}` binding).
- `attrs` — props mirrored onto `data-*`, for CSS to key on.
- `each` — the prop (itself a data-model path string, e.g. `"/services"`) that turns this node into a loop: its `children` render once per item in the array at that path, with the item as the new binding scope.

## Degrading gracefully — the hard requirement

The author is a _small_ local model (Nemotron 3 Nano), and it will sometimes fumble the JSON. None of these ever blank the page or throw:

- **An unknown component** — a name the catalog doesn't define — renders a visible `a2ui-unknown` placeholder in its place; every sibling still renders.
- **An unresolved `{path}` binding** — the data model doesn't have that key yet, or never will — renders an em-dash placeholder (`data-unresolved` set, so CSS/QA can spot it) instead of a blank or a crash.
- **A malformed node** — not an object, missing `component`, `children` that isn't an array — renders as a placeholder rather than throwing; the tree walk keeps going past it.

`a2uiNode` (`cockpit/a2ui.js`) wraps every node in a `try`/`catch` as a last line of defense beyond those three checks, so nothing this format cannot anticipate can still blank the page.

## Worked example

```json
{
  "component": "page",
  "props": { "title": "System status" },
  "children": [
    {
      "component": "section",
      "props": { "heading": "Host" },
      "children": [
        {
          "component": "statRow",
          "children": [
            {
              "component": "stat",
              "props": {
                "label": "CPU",
                "value": { "path": "/cpu/percent" },
                "unit": "%"
              }
            },
            {
              "component": "stat",
              "props": {
                "label": "RAM",
                "value": { "path": "/ram/percent" },
                "unit": "%"
              }
            }
          ]
        }
      ]
    },
    {
      "component": "section",
      "props": { "heading": "Services" },
      "children": [
        {
          "component": "list",
          "props": { "each": "/services" },
          "children": [
            { "component": "text", "props": { "text": { "path": "name" } } }
          ]
        }
      ]
    }
  ]
}
```

fed by a data model of

```json
{
  "cpu": { "percent": 12 },
  "ram": { "percent": 63 },
  "services": [{ "name": "gateway" }, { "name": "voice" }]
}
```

The `list`'s child renders once per service, `{"path": "name"}` reading each item in turn — the one relative binding in the format.

## What this is not

No executable code ever reaches the page (no MDX, no `eval`, no `innerHTML`) — every value lands via `textContent`/`data-*`, same as the panel renderer it extends. No per-component surgical patch: a rewrite replaces the whole page, which is the right trade for a small model doing whole-page authoring rather than the flat, id-addressed surgery A2UI's own wire format is built for (see the research note this implements, `HAI OS Research/AI-authorable dashboard pages.md`, for that trade-off written out in full).

`cockpit/selftest.py` is the gate: it renders a valid page (asserting the client's stored page JSON round-trips byte-for-byte against what was sent), then rewrites it to a deliberately broken one — an unknown component, a missing `{path}`, a bare string in `children` — and asserts every valid sibling still renders while each bad node shows its placeholder.
