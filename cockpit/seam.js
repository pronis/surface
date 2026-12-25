/* What an addon's cockpit script may rely on (the composition's docs/addons: the panel seam).

   An addon's panel script is loaded by addons.js after the page, so it cannot be imported
   by core; it imports this file instead and reaches the page's one gateway socket, the
   Morning page's drawer and its links row through `seam`. Nothing here knows an addon:
   with none installed the registries stay empty and the page is unchanged. */

import { sendQuiet } from "./wire.js";

const handlers = new Map();
const rawHandlers = new Map();
const openers = [];
const links = [];
let opened = false;

export const seam = {
  /** The page's gateway socket: `send` answers false when it is not open, `on` takes the
      CUSTOM frames core does not name (every listener of a name gets its value and the frame), `onOpen` runs now
      when the socket is open and again on every reconnect. */
  socket: {
    send: (message) => sendQuiet(message),
    on: (name, fn) => { listen(handlers, name, fn); },
    /** A raw gateway frame (`{type: ...}`, not CUSTOM) core has no branch for, by its type. */
    onType: (type, fn) => { listen(rawHandlers, type, fn); },
    onOpen: (fn) => { openers.push(fn); if (opened) fn(); },
  },
  /** Extra entries in the Morning page's links row: {label, title, onClick}, after Instructions. */
  links: {
    list: () => links,
    add: (entry) => { links.push(entry); document.dispatchEvent(new CustomEvent("pronis:links")); },
  },
};

function listen(table, key, fn) {
  if (!table.has(key)) table.set(key, []);
  table.get(key).push(fn);
}

/** Every listener of `key`, each on its own: one that throws never keeps a frame from the others. */
function deliver(table, key, ...args) {
  const fns = table.get(key);
  if (!fns) return false;
  for (const fn of fns) {
    try { fn(...args); } catch (err) { console.error(`listener of ${key} failed`, err); }
  }
  return true;
}

/** app.js: a CUSTOM frame core has no branch for; true when a listener took it. A listener gets
    the frame's value, then the whole frame (its `timestamp`, and `replay` on a replayed one). */
export function seamFrame(name, value, ev) {
  return deliver(handlers, name, value, ev);
}

/** app.js: a raw frame core has no branch for; true when a listener took it. */
export function seamType(ev) {
  return deliver(rawHandlers, ev.type, ev);
}

/** app.js: the socket just opened. */
export function seamOpened() {
  opened = true;
  for (const fn of openers) fn();
}

window.pronisSeam = seam;
