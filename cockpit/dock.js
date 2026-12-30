/* The dock's two lines: what the box is doing now, and the last thing it said. */

import { el } from "./model.js";
import { link } from "./wire.js";

// -- the dock's two lines ---------------------------------------------------

/* What the box is doing right now. The activity feed already carries it — a
   run's steps and tool calls arrive as named events — but that feed only
   exists in two of the five modes, and it scrolls. The dock keeps the newest
   unfinished piece of work on screen everywhere, named: `stepName` and
   `toolCallName` are what the engine calls the thing it is running, which is
   the project or function the owner would recognise. A stack, not a single
   value, so a tool call finishing reveals the step still running underneath
   rather than falsely reporting an idle box. */
export const doing = [];

// Most tool calls end within two seconds, between model turns of many: drawn as they came, each
// name blinked. The line changes only once what it would say has held this long.
const SETTLE_MS = 2000;
let settling = null;
let label = "";

function showDoing() {
  const now = doing.at(-1)?.label || "";
  if (now === label) return;
  label = now;
  clearTimeout(settling);
  settling = setTimeout(() => {
    el.dockDoing.textContent = label;
    el.dockDoing.classList.toggle("busy", Boolean(label));
  }, SETTLE_MS);
}

export function startDoing(key, label) {
  if (!key) return;
  doing.push({ key, label });
  showDoing();
}

export function endDoing(key) {
  const i = doing.findIndex((d) => d.key === key);
  if (i >= 0) doing.splice(i, 1);
  showDoing();
}

/** Forget everything unfinished: a reconnect may have missed the ends. */
export function resetDoing() {
  doing.length = 0;
  showDoing();
}

/* The other line: the last thing the system said to you. A reply streams in
   here as it arrives, and a notification — the engine's own push channel,
   which until now reached this page and was dropped on the floor — lands in
   the same place, marked, because both are the system addressing the owner. */
/* The cockpit on screen is every notice so far seen: the orb's orange line
   lets them go (gateway.notice_seen). On connect and each time the page comes
   back into view, never from a tab in the background. */
export function noticesSeen() {
  if (document.visibilityState === "visible") link.send({ type: "notification.seen" });
}
document.addEventListener("visibilitychange", noticesSeen);

const NOTICE_HOLD_MS = 12 * 3600e3;
/* The line keeps the most personal notice of the last twelve hours you have
   not seen, not the newest: a direct message stays up when a build finishing
   arrives after it. Equal ranks go to the newer; a notice seen (its row dims)
   gives the line to the next one. A reply on the line is left alone. */
export function showTopNotice(arrived = false) {
  if (!arrived && !el.dockSay.classList.contains("notice")) return;
  let top = null;
  for (const li of el.stream.querySelectorAll(".kind-notice:not(.seen)")) {
    // A quiet notice (a group, mail, do not disturb) keeps its row, never the line.
    if (li._quiet || Date.now() - li._at > NOTICE_HOLD_MS) continue;
    if (!top || li._rank > top._rank || (li._rank === top._rank && li._at > top._at)) top = li;
  }
  showSaid(top?._line || "", !!top);
  el.dockSay._row = top; // what #deck-read marks read (stream.js)
}
/* A rendered reply as one line: its paragraphs and list items joined by a space, where
   textContent alone glued "question.Design:" together. Leaf blocks only, so a list item
   holding a paragraph is not counted twice. */
const BLOCKS = "p, li, h1, h2, h3, h4, h5, h6, pre, blockquote, td, th";
export function oneLine(node) {
  if (!node) return "";
  const leaves = [...node.querySelectorAll(BLOCKS)].filter((b) => !b.querySelector(BLOCKS));
  return leaves.length ? leaves.map((b) => b.textContent.trim()).filter(Boolean).join(" ") : node.textContent;
}
export function showSaid(text, notice = false) {
  el.dockSay.textContent = text || "";
  el.dockSay.classList.toggle("notice", notice);
}

/* The window holding this page is undecorated at every size, so the page has to
   say which of its pixels are the title bar. Never a control: a press on a text
   box or a button is that control's own gesture, and a drag started from it
   would take the window along instead of selecting or clicking. */
function dragRegion(region) {
  if (!region) return;
  region.addEventListener("mousedown", (e) => {
    // The menu, the faces row and the setup card sit in the header but are not its bar: a press
    // on a slider's track or a gap there moved the whole window (2026-12-09).
    if (e.button === 0
        && !e.target.closest("input, textarea, button, a, select, #head-win-menu, #head-faces, #setup")) {
      window.webkit?.messageHandlers?.pronis?.postMessage({ drag: true });
    }
  });
}

// The header is this page's title bar when it is the always-on window's page —
// the whole strip, not only the face inside it: the title, the mode row's gaps
// and the status lines are all pixels with no control under them, and a window
// with no chrome has nothing else to be grabbed by.
dragRegion(document.querySelector("header"));
