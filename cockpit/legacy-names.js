/* The page globals' old `hai*` names, each an alias of its `pronis*` name for one release.

   Add-on panels and texting's panel read `window.haiStore`, `window.haiSeam`, ... and
   texting's chat bridge still assigns `window.haiChat`. An accessor, not a copy, so a
   value assigned later under either name is the same under both. Loaded first, before any
   script defines a global; remove this file with the aliases (rename plan F9c). */
(() => {
  const names = [
    "Store", "Token", "Panels", "Keyboard", "Tours", "Seam", "Music", "Face", "Mini", "Stale",
    "Shown", "SetFace", "WindowOptions", "CoderButton", "CoderFollow", "Chat",
    "CinnyToken", "CinnyOff",
  ];
  const pairs = [["HaiLayout", "CockpitLayout"], ...names.map((n) => [`hai${n}`, `pronis${n}`])];
  for (const [oldName, newName] of pairs) {
    const had = Object.getOwnPropertyDescriptor(window, oldName);
    // Set by something older than this page (a window not yet restarted): carry it over.
    if (had && "value" in had && window[newName] === undefined) window[newName] = had.value;
    Object.defineProperty(window, oldName, {
      configurable: true,
      get: () => window[newName],
      set: (value) => { window[newName] = value; },
    });
  }
})();
