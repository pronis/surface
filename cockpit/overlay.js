/* A panel on top of the screen: any `section[data-surface]` opened over the page
   it was asked from, and put back where it stood when closed.

   One mechanism for every "click this, that panel comes up" (Research from Talk,
   Prospects from Home, an addon's panel from its card). The panel's own element
   moves into a <dialog> made for it, so its module keeps the nodes it holds by id
   and there is never a second copy of a panel to keep in step. Dialogs stack in
   the top layer: Escape (the dialog's own cancel) and a click on the backdrop
   close the top one. keyboard.js's observer on `[open]` claims Escape for every
   one of them without knowing this file.

   Opening:
     - markup: any element carrying `data-open-panel="<surface>"`, clicked;
     - code:   `openPanel(surface)` here, or `window.pronisPanels.open(surface)` from
               a classic script or an addon.
   A panel built after load (an addon under /addons/<id>/) is handed to
   `registerPanel(section)` first, which parks it out of sight until opened.
   Each open and close is announced on the section itself as `pronis:panel-open` /
   `pronis:panel-close` (bubbling), for a module that wants to refresh on open. */

const lifted = new Map(); // surface -> { dialog, anchor, hidden, className, style }

function shelf() {
  let s = document.getElementById("panel-shelf");
  if (!s) {
    s = document.createElement("div");
    s.id = "panel-shelf";
    s.hidden = true;
    document.body.append(s);
  }
  return s;
}

/** Park a panel built after load so `openPanel` can find it. Returns the section. */
export function registerPanel(section) {
  if (!(section instanceof HTMLElement) || !section.dataset.surface) {
    throw new Error("registerPanel takes an element carrying data-surface");
  }
  if (!section.isConnected) shelf().append(section);
  return section;
}

function find(surface) {
  // CSS.escape: a surface name reaching here from markup or an addon is not trusted to be a bare word.
  return document.querySelector(`section[data-surface="${CSS.escape(surface)}"]`);
}

/** Take a panel out of where it stands for another place to hold it (a dialog here, the Marketplace's details):
    a comment keeps its spot, and it comes off the grid's placement, shown, with its heading-stays body. Hand the
    returned record and the same element to `putBack` to restore it exactly. */
export function takeOut(section) {
  // A comment holds the panel's place: the grid, the shelf, wherever it was.
  const held = {
    anchor: document.createComment(`panel ${section.dataset.surface}`),
    hidden: section.hidden, className: section.className, style: section.getAttribute("style"),
  };
  section.replaceWith(held.anchor);
  // The grid's placement is not the new place's: its cell size and absolute corner come off with the class.
  section.classList.remove("grid-stack-item", "max");
  section.removeAttribute("style");
  section.hidden = false;
  // A panel never scrolls whole (its heading stays): the same .panel-body layout.js gives a placed one.
  window.CockpitLayout?.bodied?.(section);
  return held;
}

/** The panel back where `takeOut` found it, with its hidden state, classes and inline style as they were. */
export function putBack(held, section) {
  held.anchor.replaceWith(section);
  section.hidden = held.hidden;
  section.className = held.className;
  if (held.style === null) section.removeAttribute("style");
  else section.setAttribute("style", held.style);
  section.dispatchEvent(new CustomEvent("pronis:panel-close", { bubbles: true, detail: { surface: section.dataset.surface } }));
}

function close(surface, dialog) {
  const held = lifted.get(surface);
  // A dialog's close event arrives a task late: by then the panel may be on top again in a new one.
  if (!held || held.dialog !== dialog) return;
  lifted.delete(surface);
  const section = held.dialog.querySelector(":scope > section");
  if (section) {
    putBack(held, section);
  } else {
    held.anchor.remove();
  }
  held.dialog.remove();
}

/** Open `surface` on top of the screen; a second call brings nothing new. Returns its section, or null. */
export function openPanel(surface) {
  if (typeof surface !== "string" || !surface) return null;
  const open = lifted.get(surface);
  if (open) return open.dialog.querySelector(":scope > section");
  const section = find(surface);
  if (!section) return null;
  const held = takeOut(section);
  const dialog = document.createElement("dialog");
  dialog.className = "reader lift";
  dialog.dataset.panel = surface;
  dialog.append(section);
  const shut = document.createElement("button");
  shut.type = "button";
  shut.className = "lift-close";
  shut.textContent = "Close";
  shut.title = "Close (Esc)";
  shut.onclick = () => dialog.close();
  dialog.append(shut);
  // The backdrop is the dialog itself, so a click there missed the panel.
  dialog.addEventListener("click", (e) => { if (e.target === dialog) dialog.close(); });
  dialog.addEventListener("close", () => close(surface, dialog));
  held.dialog = dialog;
  lifted.set(surface, held);
  document.body.append(dialog);
  dialog.showModal();
  section.dispatchEvent(new CustomEvent("pronis:panel-open", { bubbles: true, detail: { surface } }));
  return section;
}

/** Close `surface` if it is on top of the screen. */
export function closePanel(surface) {
  const held = lifted.get(surface);
  if (!held) return;
  held.dialog.close();
  close(surface, held.dialog); // now, so an open right after finds the panel back in place
}

/** Whether `surface` is open on top of the screen. */
export const panelOpen = (surface) => lifted.has(surface);

document.addEventListener("click", (e) => {
  const opener = e.target instanceof Element ? e.target.closest("[data-open-panel]") : null;
  if (!opener) return;
  e.preventDefault();
  openPanel(opener.dataset.openPanel);
});

window.pronisPanels = { open: openPanel, close: closePanel, isOpen: panelOpen, register: registerPanel };
