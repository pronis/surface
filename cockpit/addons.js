/* An enabled addon's panels, mounted into the grid beside the core ones.

   the composition's cockpit server lists them at /addons/panels.json (token-gated); each is
   built here as a `section.panel[data-surface]` in #grid, so the add picker, the
   layout and overlay.js see it exactly like a core panel. A box with no addon, or a
   server that does not answer, mounts nothing and the page is unchanged. */

import { Panel } from "./panel.js";

const token = () => window.pronisToken || new URLSearchParams(location.search).get("token") || window.pronisStore?.get("pronis.token") || "";
const grid = () => document.getElementById("grid");

// Tracked here because layout.js has no getter; a panel that arrives after the page
// was placed is shown by placing that page once more.
let current = null;
document.addEventListener("pronis:layout", (e) => { current = e.detail.current; });

// What this page mounted: a second load (an addon switched on) skips these, and the Marketplace asks
// which grid panels belong to an addon without fetching the list again.
const mountedIds = new Set();
const addonOf = new Map(); // grid surface -> addon id

async function text(url) {
  const res = await fetch(url, { cache: "no-store" });
  if (!res.ok) throw new Error(`${res.status} ${url}`);
  return res.text();
}

/** A `place = "page"` panel is no grid panel: its markup goes straight into the body (a dock
    button, a dialog) and its script and stylesheet load as usual. */
async function mountPage(panel) {
  if (panel.html) {
    const holder = document.createElement("template");
    holder.innerHTML = await text(panel.html);
    document.body.append(holder.content);
  }
  if (panel.css) {
    const link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = panel.css;
    document.head.append(link);
  }
  if (panel.js) {
    const script = document.createElement("script");
    script.type = "module";
    script.src = panel.js;
    document.body.append(script);
  }
}

async function mount(panel) {
  if (mountedIds.has(panel.id)) return null;
  if (panel.place === "page") {
    await mountPage(panel);
    mountedIds.add(panel.id);
    return null;
  }
  const surface = panel.id;
  if (document.querySelector(`[data-surface="${CSS.escape(surface)}"]`)) {
    console.warn(`addon ${panel.addon}: panel "${surface}" skipped, the page already has that surface`);
    return null;
  }
  const section = document.createElement("section");
  section.className = "panel";
  section.dataset.surface = surface;
  section.dataset.category = panel.category || "";
  section.hidden = true;
  // Trusted markup: the addon's own file, installed by the owner, which ships its own script too.
  if (panel.html) section.innerHTML = await text(panel.html);
  if (!section.querySelector(":scope > h2")) {
    const h2 = document.createElement("h2");
    h2.textContent = panel.title || surface;
    section.prepend(h2);
  }
  // layout.js's renderDoc already ran for the core panels; the sentence is the same lookup.
  const sentence = window.CockpitLayout.description?.(surface);
  if (sentence) section.querySelector(":scope > h2").title = sentence;
  grid().append(section);
  mountedIds.add(surface);
  addonOf.set(surface, panel.addon);
  if (panel.css) {
    const link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = panel.css;
    document.head.append(link);
  }
  if (panel.js) {
    const script = document.createElement("script");
    script.type = "module";
    script.src = panel.js;
    document.body.append(script);
  } else {
    new Panel(surface); // no script of its own: its Python's tree is the whole panel
  }
  return surface;
}

/** Mount every listed panel not yet mounted; resolves with the surfaces this call added to the grid.
    Runs once at load and again when an addon is switched on, one at a time so two calls never mount a panel twice. */
let loading = Promise.resolve();
function load() {
  const run = loading.then(mountNew);
  loading = run.catch(() => {});
  return run;
}

async function mountNew() {
  let panels;
  try {
    const res = await fetch("/addons/panels.json", { cache: "no-store", headers: { "x-pronis-token": token() } });
    if (!res.ok) throw new Error(String(res.status));
    panels = await res.json();
  } catch (err) {
    console.warn(`addons: no panels mounted (${err.message})`);
    return [];
  }
  const mounted = new Set();
  for (const panel of panels) {
    try {
      const surface = await mount(panel);
      if (surface) mounted.add(surface);
    } catch (err) {
      console.warn(`addon ${panel.addon}: panel "${panel.id}" not mounted (${err.message})`);
    }
  }
  if (current && current.items.some((item) => mounted.has(item.surface))) window.CockpitLayout.showPage(current.id);
  return [...mounted];
}

window.CockpitAddons = { load, surfacesOf: (addon) => [...addonOf].filter(([, id]) => id === addon).map(([surface]) => surface) };
load();
