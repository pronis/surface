/* A page as one standalone file, to hand someone (the reader's and the
   Blueprint tab's Share).

   The file has to open anywhere, offline, years from now: so it carries
   everything inline. The cockpit's tokens as the current theme resolves them
   (the recipient sees the colours the owner sees), the page's own stylesheets
   fetched from the cockpit's root, then the page itself, and for the blueprint
   its module source with its data and the current selection. No font, image or
   script is fetched by the shared file. The gateway writes it to the download
   folder (library.share); the page window cannot download. */

import { sendQuiet } from "./wire.js";
import { seam } from "./seam.js";
import { NAME } from "./name.js";

/* Every custom property the cockpit's stylesheets define on the root or a theme. */
function tokenNames() {
  const names = new Set();
  for (const sheet of document.styleSheets) {
    let rules;
    try { rules = sheet.cssRules; } catch { continue; } // a sheet from another origin
    for (const rule of rules) {
      if (!/^(:root|html(\[data-theme[^\]]*\])?)$/.test(rule.selectorText || "")) continue;
      for (const name of rule.style) if (name.startsWith("--")) names.add(name);
    }
  }
  return names;
}

/* The cockpit's element-wide rules a page's controls are drawn with: without them a shared
   page's buttons fall back to the browser's own look. */
const ELEMENT_RULES = new Set(["button", "button:hover"]);
function elementRules() {
  const out = [];
  for (const sheet of document.styleSheets) {
    let rules;
    try { rules = sheet.cssRules; } catch { continue; } // a sheet from another origin
    for (const rule of rules) if (ELEMENT_RULES.has(rule.selectorText)) out.push(rule.cssText);
  }
  return out.join("\n");
}

/** The theme as it stands, as one `:root` rule. */
export function themeRule() {
  const computed = getComputedStyle(document.documentElement);
  const lines = [...tokenNames()]
    .map((name) => [name, computed.getPropertyValue(name).trim()])
    .filter(([, value]) => value)
    .map(([name, value]) => `  ${name}: ${value};`);
  return `:root {\n  color-scheme: ${computed.colorScheme || "dark"};\n${lines.join("\n")}\n}`;
}

// A `</script` or `</style` inside inlined text would end its element early.
const inert = (text, tag) => String(text).replace(new RegExp(`</(${tag})`, "gi"), "<\\/$1");
const escapeHtml = (text) => String(text).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

const BASE = `
html, body { margin: 0; background: var(--bg); color: var(--ink); }
body { font: var(--fs-3)/1.45 var(--mono); font-variant-numeric: tabular-nums; min-height: 100vh; }
/* The blueprint fills what the header leaves, however many lines the header wraps to. */
body:has(main.shared-blueprint) { display: flex; flex-direction: column; height: 100dvh; }
main.shared-blueprint { flex: 1; min-height: 0; }
.shared-head {
  display: flex; gap: 12px; align-items: baseline; justify-content: space-between;
  padding: 10px 24px; border-bottom: 1px solid var(--hair); background: var(--layer-2);
  color: var(--dim); font-size: var(--fs-1);
}
.shared-head b { color: var(--ink); font-weight: 600; font-size: var(--fs-2); }
`;

/** One whole HTML document: `body` (HTML built by the cockpit), the stylesheets
    at `css` (paths on the cockpit's root) and an optional module `script`. */
export async function standalone({ title, body, css = [], script = "" }) {
  const sheets = await Promise.all(css.map(async (path) => {
    const answer = await fetch(path);
    if (!answer.ok) throw new Error(`${path}: ${answer.status}`);
    return answer.text();
  }));
  const when = new Date().toISOString().slice(0, 10);
  const theme = document.documentElement.dataset.theme || "";
  const mode = document.documentElement.dataset.mode || "";
  return [
    "<!doctype html>",
    // The theme's name and mode too: a page stylesheet may tune a rule for one (docpage.css's links).
    `<html lang="en"${theme ? ` data-theme="${escapeHtml(theme)}"` : ""}${mode ? ` data-mode="${escapeHtml(mode)}"` : ""}>`,
    "<head>",
    '<meta charset="utf-8">',
    '<meta name="viewport" content="width=device-width, initial-scale=1">',
    `<title>${escapeHtml(title)}</title>`,
    `<style>\n${inert(themeRule(), "style")}\n${BASE}\n${inert(elementRules(), "style")}\n${sheets.map((s) => inert(s, "style")).join("\n")}\n</style>`,
    "</head>",
    "<body>",
    `<header class="shared-head"><b>${escapeHtml(title)}</b><span>Shared from ${escapeHtml(NAME)} on ${when}</span></header>`,
    body,
    script ? `<script type="module">\n${inert(script, "script")}\n</script>` : "",
    "</body>",
    "</html>",
    "",
  ].join("\n");
}

/* -- the Share control ------------------------------------------------------
   One button and the line beside it, on the reader's heading row and on the
   Blueprint tab: the outcome is drawn on the control that was pressed. One
   save is in flight at a time; the gateway's answer (library.shared) lands on
   the control that asked. */

let waiting = null; // the control whose save is in flight
let last = null; // the control whose saved file a Show opens

/** A Share button for page `id`: `build()` resolves to the whole HTML document. */
export function shareButton(id, build) {
  const wrap = document.createElement("span");
  wrap.className = "share";
  const button = document.createElement("button");
  button.type = "button";
  button.className = "reader-back";
  button.textContent = "Share";
  button.title = "Save this page as one file that opens anywhere, to send to someone";
  const status = document.createElement("span");
  status.className = "share-status";
  status.setAttribute("aria-live", "polite");
  const show = document.createElement("button");
  show.type = "button";
  show.className = "reader-back";
  show.textContent = "Show";
  show.title = "Open the folder the file was saved in";
  show.hidden = true;
  const control = { status, show, button };
  show.onclick = () => {
    last = control;
    if (!sendQuiet({ type: "library.reveal" })) status.textContent = "The cockpit is not connected";
  };
  button.onclick = async () => {
    button.disabled = true;
    show.hidden = true;
    status.textContent = "Saving…";
    try {
      const html = await build();
      waiting = control;
      if (!sendQuiet({ type: "library.share", id, html })) throw new Error("the cockpit is not connected");
    } catch (err) {
      waiting = null;
      button.disabled = false;
      status.textContent = `Not saved: ${err.message || err}`;
    }
  };
  wrap.append(button, status, show);
  return wrap;
}

/** The gateway's answer to a share (library.shared). */
export function shared(value) {
  const control = waiting;
  waiting = null;
  if (!control) return;
  control.button.disabled = false;
  if (value.error) {
    control.status.textContent = `Not saved: ${value.error}`;
    return;
  }
  const cut = value.path.lastIndexOf("/");
  control.status.textContent = `Saved as ${value.path.slice(cut + 1)} in ${value.path.slice(0, cut)}`;
  control.show.hidden = false;
}

/** The gateway's answer to a Show (library.revealed): only a failure has anything to say. */
export function revealed(value) {
  if (value.error && last) last.status.textContent = value.error;
}

/** The blueprint as one file: its module, its data and the selection `state`, drawn on open. */
export async function blueprintDocument(title, data, state) {
  const answer = await fetch("blueprint.js");
  if (!answer.ok) throw new Error(`blueprint.js: ${answer.status}`);
  const source = await answer.text();
  return standalone({
    title,
    body: '<main class="shared-blueprint"></main>',
    css: ["blueprint.css"],
    script: `${source}\nmountBlueprint(document.querySelector("main.shared-blueprint"), `
      + `{ data: ${JSON.stringify(data)}, state: ${JSON.stringify(state)}, name: ${JSON.stringify(NAME)}, standalone: true });\n`,
  });
}

seam.socket.on("library.shared", shared);
seam.socket.on("library.revealed", revealed);
