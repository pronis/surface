/* The setup card's companion-app picker (the Marketplace's Companions tab installs per card instead).

   `step` is the `companions` step of the setup check (its `options` and the ids already
   `chosen`); the ticks live in `model.setupCompanions`, so they survive the card redrawing. Returns the option rows and the save button for the caller to place;
   `onSaved` runs once the choice went out, for the caller's own "saving…" line. */

import { model, node } from "./model.js";
import { sendQuiet } from "./wire.js";

/** The shared ticks, seeded once from what the step says is chosen. */
export function seedPicks(step) {
  const picked = model.setupCompanions;
  if (!model.setupCompanionsSeeded) {
    picked.clear();
    for (const id of step.chosen || []) picked.add(id);
    model.setupCompanionsSeeded = true;
  }
  return picked;
}

/** The "Save and install" button: sends the ticks (plus `extra` message keys), then `onSaved` for the caller's own status line. */
export function saveButton(picked, onSaved, extra = {}) {
  const save = node("button", "setup-save", "Save and install");
  save.type = "button";
  save.onclick = () => {
    if (sendQuiet({ type: "setup.companions", ids: [...picked], ...extra })) {
      save.disabled = true;
      onSaved();
    }
  };
  return save;
}

export function companionPicker(step, onSaved) {
  const picked = seedPicks(step);
  const box = node("div", "setup-options setup-companions");
  box.append(node("p", "setup-note", "Companion apps — tick what to install:"));
  // An app that belongs to an addon (the Voice engines) is not offered here: switching the addon on installs it. Its
  // tick, if any, stays in `picked` (seeded from `chosen`), so saving never unticks it.
  for (const option of step.options.filter((o) => !o.installed && !o.addon)) {
    const row = node("label", "setup-option");
    const tick = document.createElement("input");
    tick.type = "checkbox";
    tick.dataset.companion = option.id;
    tick.checked = picked.has(option.id);
    tick.onchange = () => {
      if (tick.checked) picked.add(option.id); else picked.delete(option.id);
    };
    const bits = [option.version,
      option.needs_sudo ? "prints a sudo command" : null].filter(Boolean);
    row.append(tick, node("b", null, option.label), node("i", null, `${bits.join(" · ")} — ${option.why}`));
    box.append(row);
  }
  return [box, saveButton(picked, onSaved)];
}
