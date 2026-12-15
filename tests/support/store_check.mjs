// Loads cockpit/keyboard.js into a stub page and drives window.pronisStore through
// a fake localStorage; prints one JSON object of results for test_store_migration.py.
import { readFileSync } from "node:fs";
import vm from "node:vm";

const src = readFileSync(new URL("../../cockpit/keyboard.js", import.meta.url), "utf8");

function load(seed, { blocked = false } = {}) {
  const data = new Map(Object.entries(seed));
  const localStorage = blocked
    ? { getItem() { throw new Error("blocked"); }, setItem() { throw new Error("blocked"); }, removeItem() { throw new Error("blocked"); } }
    : {
        getItem: (k) => (data.has(k) ? data.get(k) : null),
        setItem: (k, v) => void data.set(k, String(v)),
        removeItem: (k) => void data.delete(k),
      };
  const noop = () => {};
  const document = { documentElement: {}, addEventListener: noop, getElementById: () => null, querySelector: () => null };
  const window = { addEventListener: noop };
  vm.runInNewContext(src, { window, document, localStorage, MutationObserver: class { observe() {} }, setTimeout, Element: class {} });
  return { store: window.pronisStore, data };
}

const out = {};
let c = load({ "hai.phase": "dusk" });
out.old_only = { got: c.store.get("pronis.phase"), now: Object.fromEntries(c.data) };
c = load({ "hai.phase": "dusk", "pronis.phase": "dawn" });
out.both = { got: c.store.get("pronis.phase"), now: Object.fromEntries(c.data) };
c = load({});
out.neither = { got: c.store.get("pronis.phase"), now: Object.fromEntries(c.data) };
c = load({ "hai.terminal.tab": "t1" });
out.dotted = { got: c.store.get("pronis.terminal.tab"), now: Object.fromEntries(c.data) };
c = load({});
c.store.set("pronis.layout", "{}");
out.write = Object.fromEntries(c.data);
c = load({ "hai.mode": "a" });
c.store.remove("pronis.mode");
out.removed = { got: c.store.get("pronis.mode"), now: Object.fromEntries(c.data) };
c = load({}, { blocked: true });
out.blocked = { got: c.store.get("pronis.phase"), set: c.store.set("pronis.phase", "x") };
console.log(JSON.stringify(out));
