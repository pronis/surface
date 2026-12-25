/* Panel: one cockpit panel's page half, the class every panel is built on.

   A panel is a `section.panel[data-surface="<id>"]` in the grid. `new Panel("<id>")` takes
   that section and gives it what every panel needs, so a panel's own code is only what it
   shows:

     ask(action, payload)  one request to the panel's Python (`@panel("<id>")`, surface/panels.py):
                           sends `{type: "<id>.request", id, action, ...payload}` and resolves with
                           the private `<id>.read` frame carrying the same id, or rejects on
                           `{error}`, on a closed socket and after `timeout` ms with no answer.
     show(tree, data)      renders an a2ui tree (PAGE_FORMAT.md, a2ui-catalog.json) into the body;
                           a `button` in it asks its `action` with its `payload` on a press, and a
                           `confirm` button acts only on a second press within five seconds.
     refresh()             asks `read` and shows the answer's `tree` (and `data`); runs on every socket
                           open and reconnect, when the panel is opened on top of the page, and every
                           `every` seconds while it is on screen. Pass `refresh` to draw it yourself.
     on / onType           a gateway frame by name (CUSTOM: the listener gets its value, then the
                           whole frame) or by type (raw: the frame); every listener of a name gets it.
     el, button, arm       building blocks for a panel that draws its own markup.
     error(text, keep)     a visible line at the top of the body; `error("")` clears it. With `keep`, good draws
                           leave it in place for 10 s (a press a reconnect cut off); the first draw after clears it.

   With no `js` in its manifest, an addon's panel gets `new Panel(id)` as it is (addons.js): its
   Python returns `{"tree": ...}` and nothing else is needed. */

import { seam } from "./seam.js";
import { a2uiNode, catalogReady } from "./a2ui.js";
import { NAME } from "./name.js";

/** How long `ask` waits for an answer unless the panel says otherwise. */
export const ASK_TIMEOUT_MS = 20000;
/** How long a `confirm` button stays armed after its first press. */
export const ARM_MS = 5000;

let lastId = 0;

export class Panel {
  /** @param {string} surface the section's `data-surface`
      @param {{refresh?: (panel: Panel) => any, every?: number, timeout?: number}} options */
  constructor(surface, { refresh, every = 0, timeout = ASK_TIMEOUT_MS } = {}) {
    this.surface = surface;
    this.root = document.querySelector(`section[data-surface="${CSS.escape(surface)}"]`);
    if (!this.root) throw new Error(`no panel section "${surface}" on this page`);
    // One owner per section: a second would wrap its body again and stack a second error line.
    if (Panel.all.has(surface)) throw new Error(`panel "${surface}" already has its Panel`);
    this.timeout = timeout;
    // layout.js's one way of giving a section its body: what is under the heading moves into it.
    window.CockpitLayout?.bodied?.(this.root);
    this.body = this.root.querySelector(":scope > .panel-body") || this.root.appendChild(this.el("div", "", "panel-body"));
    this.note = this.el("p", "", "panel-error");
    this.note.setAttribute("role", "alert");
    this.note.hidden = true;
    this.body.before(this.note);
    if (refresh) this.draw = refresh;
    this.pending = new Map();
    this.busy = null;
    this.keptUntil = 0;
    this.draws = 0; // good draws so far: panelcheck sees a redraw by it
    seam.socket.on(`${surface}.read`, (value) => this.answered(value));
    this.root.addEventListener("pronis:panel-open", () => this.refresh());
    if (every > 0) setInterval(() => { if (this.visible()) this.refresh(); }, every * 1000);
    // After the constructor: a subclass sets its own fields before its first draw.
    queueMicrotask(() => seam.socket.onOpen(() => this.reopened()));
    Panel.all.set(surface, this);
  }

  /** On screen: placed on the page showing, or opened on top of it. */
  visible() {
    return !this.root.hidden && this.root.getClientRects().length > 0;
  }

  ask(action = "read", payload = {}) {
    const id = ++lastId;
    return new Promise((resolve, reject) => {
      if (!seam.socket.send({ ...payload, type: `${this.surface}.request`, id, action })) {
        reject(new Error("Not connected to the gateway. This panel asks again when it reconnects."));
        return;
      }
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`No answer in ${Math.round(this.timeout / 1000)} s. If this panel comes from an addon`
          + ` just turned on, ${NAME} surface has to be restarted before it can answer.`));
      }, this.timeout);
      this.pending.set(id, { resolve, reject, timer });
    });
  }

  /** The socket (re)opened: what was asked on the old one gets no answer, so it is dropped and
      the panel draws again now, not after the old asks time out. */
  reopened() {
    for (const waiting of this.pending.values()) {
      clearTimeout(waiting.timer);
      waiting.reject(Object.assign(new Error("The gateway reconnected before it answered, so this may or may not"
        + " have happened: check the panel before pressing again."), { stale: true }));
    }
    this.pending.clear();
    this.busy = null;
    return this.refresh();
  }

  answered(value) {
    const waiting = value && this.pending.get(value.id);
    if (!waiting) return; // an answer to a request from before a reconnect, or to another tab's
    this.pending.delete(value.id);
    clearTimeout(waiting.timer);
    if (value.error) waiting.reject(new Error(value.error));
    else waiting.resolve(value);
  }

  /** The default drawing: the answer's tree, read against its data. */
  async draw() {
    const answer = await this.ask("read");
    this.show(answer.tree, answer.data);
  }

  /** Draws once; a refresh asked while one runs waits for that one instead of starting another. */
  refresh() {
    if (!this.busy) {
      // A draw dropped by a reconnect neither shows its error nor clears the draw started after it.
      const run = catalogReady
        .then(() => this.draw(this))
        .then(() => { this.draws += 1; if (Date.now() >= this.keptUntil) this.error(""); }, (err) => { if (!err.stale) this.error(err.message || String(err)); })
        .finally(() => { if (this.busy === run) this.busy = null; });
      this.busy = run;
    }
    return this.busy;
  }

  show(tree, data = {}) {
    if (!tree) {
      this.body.replaceChildren(this.el("p", "Nothing to show.", "empty"));
      return;
    }
    this.body.replaceChildren(a2uiNode(tree, undefined, data));
    for (const node of this.body.querySelectorAll("button[data-action]")) this.wire(node);
  }

  /** A tree's button: asks its action, then shows the tree the answer brings or draws again. */
  wire(node) {
    const act = async () => {
      let payload = {};
      try { payload = node.dataset.payload ? JSON.parse(node.dataset.payload) : {}; } catch { /* a bad payload sends none */ }
      node.disabled = true;
      try {
        const answer = await this.ask(node.dataset.action, payload && typeof payload === "object" ? payload : {});
        this.error("");
        if (answer.tree) this.show(answer.tree, answer.data);
        else await this.refresh();
      } catch (err) {
        // A press the reconnect cut off stays said over the redraw that follows, until the next press.
        this.error(err.message || String(err), !!err.stale);
      } finally {
        node.disabled = false;
      }
    };
    if (node.dataset.confirm === "true") this.armed(node, node.textContent, act);
    else node.addEventListener("click", act);
  }

  error(text, keep = false) {
    this.note.textContent = text;
    this.note.hidden = !text;
    // Long enough to be read, even when the panel redraws every few seconds.
    this.keptUntil = keep && text ? Date.now() + 10000 : 0;
  }

  on(name, fn) { seam.socket.on(name, fn); }

  onType(type, fn) { seam.socket.onType(type, fn); }

  el(tag, text = "", cls = "") {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  }

  button(text, fn, cls = "") {
    const node = this.el("button", text, cls);
    node.type = "button";
    node.addEventListener("click", fn);
    return node;
  }

  /** A control that deletes, sends or spends: the first press arms it, the second acts. */
  arm(text, act, cls = "") {
    const node = this.el("button", text, cls);
    node.type = "button";
    this.armed(node, text, act);
    return node;
  }

  armed(node, text, act) {
    let timer = null;
    node.addEventListener("click", () => {
      if (timer) {
        clearTimeout(timer);
        timer = null;
        node.textContent = text;
        node.classList.remove("armed");
        act();
        return;
      }
      node.textContent = `Press again · ${text}`;
      node.classList.add("armed");
      timer = setTimeout(() => { timer = null; node.textContent = text; node.classList.remove("armed"); }, ARM_MS);
    });
  }
}

/** Every panel built on this page, by surface. */
Panel.all = new Map();

window.pronisPanel = Panel;
