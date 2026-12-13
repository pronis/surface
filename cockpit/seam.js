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
      CUSTOM frames core does not name, `onOpen` runs now when the socket is open and again on every reconnect. */
  socket: {
    send: (message) => sendQuiet(message),
    on: (name, fn) => { handlers.set(name, fn); },
    /** A raw gateway frame (`{type: ...}`, not CUSTOM) core has no branch for, by its type. */
    onType: (type, fn) => { rawHandlers.set(type, fn); },
    onOpen: (fn) => { openers.push(fn); if (opened) fn(); },
  },
  /** Extra entries in the Morning page's links row: {label, title, onClick}, after Instructions. */
  links: {
    list: () => links,
    add: (entry) => { links.push(entry); document.dispatchEvent(new CustomEvent("pronis:links")); },
  },
};

/** app.js: a CUSTOM frame core has no branch for; true when an addon took it. */
export function seamFrame(name, value) {
  const fn = handlers.get(name);
  if (!fn) return false;
  fn(value);
  return true;
}

/** app.js: a raw frame core has no branch for; true when an addon took it. */
export function seamType(ev) {
  const fn = rawHandlers.get(ev.type);
  if (!fn) return false;
  fn(ev);
  return true;
}

/** app.js: the socket just opened. */
export function seamOpened() {
  opened = true;
  for (const fn of openers) fn();
}

window.pronisSeam = seam;
