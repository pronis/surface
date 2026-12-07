/* The one gateway link the panels send through. app.js opens the socket and
   hands the link here (useLink) before it connects; every panel reads `link`,
   `send` and `sendQuiet` from this module instead of from app.js, so a panel
   file never has to import the file that imports it. */

import { readerMessage } from "./reader.js";

export let link = null;
export function useLink(l) { link = l; }

// Phase 4's editor saves through layout.js, which has no socket of its own.
// Silent when the gateway is down, deliberately: a save is a background write
// the owner did not ask to watch, and layout.js keeps the document in memory
// either way rather than reporting a failure into the reader overlay.
document.addEventListener("pronis:layout-save", (e) => {
  if (!link.send({ type: "layout.save", layout: e.detail.layout })) return;
  // A DOM event dispatches synchronously, so the caller reads this back the
  // moment dispatchEvent returns — that is how layout.js learns whether the
  // socket was even open, without holding one of its own.
  e.detail.sent = true;
});

export function send(message) {
  if (link.send(message)) return true;
  readerMessage("The gateway is not connected, so this cannot be read here yet.");
  return false;
}

/* `send` answers a dead socket by opening the reader, which is the right answer
   only for the three things the reader is the destination for — a transcript, a
   logged run, a note. A press on the research page's own button is not one of
   them: it has a status line to say so in place, and throwing a full-bleed
   overlay over the dashboard instead would bury that line under a modal nobody
   asked for. Same check, no side effect. */
export function sendQuiet(message) {
  return link.send(message);
}
