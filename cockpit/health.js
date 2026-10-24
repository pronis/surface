/* The impaired strip (R12) and the health light, with the doctor report they read. */

import { clip, DOCTOR, el, model, node, OK_STATUS, text } from "./model.js";

// -- the impaired strip (R12) -----------------------------------------------

/** Doctor parts, read tolerantly: a bare false, or {wired,ok,status,detail}. */
function doctorChips(report) {
  const parts = report?.parts || report?.checks || report?.components || report || {};
  const chips = [];
  for (const [name, value] of Object.entries(parts)) {
    if (value === false) { chips.push({ part: name, detail: "wired:false", source: "doctor" }); continue; }
    if (!value || typeof value !== "object") continue;
    const wired = value.wired !== false;
    const status = value.status === undefined ? null : String(value.status).toLowerCase();
    const ok = value.ok !== false && (status === null || OK_STATUS.includes(status));
    if (wired && ok) continue;
    chips.push({
      part: name,
      detail: value.detail || value.error || status || (wired ? "impaired" : "wired:false"),
      source: "doctor",
    });
  }
  return chips;
}

export function renderStrip() {
  const chips = Object.entries(model.state.impaired || {})
    .map(([part, detail]) => ({ part, detail: text(detail), source: "bus" }))
    .concat(doctorChips(model.doctor));
  if (model.link !== "live") {
    chips.unshift({ part: "surface gateway", detail: model.link, source: "link" });
  }
  model.impaired = chips;
  el.strip.className = "strip " + (chips.length ? "bad" : "ok");
  el.strip.replaceChildren();
  // A healthy box draws nothing here. "Every part wired" as a green pill is the
  // light beside the title saying the same thing a second time, in more words
  // and more pixels — the strip is for the exception, the dot is for the state.
  if (chips.length) {
    el.strip.append(node("span", "chip-label", "impaired"));
    for (const c of chips) {
      const chip = node("span", "chip bad");
      chip.dataset.part = c.part;
      chip.dataset.source = c.source;
      chip.append(node("b", null, c.part), node("i", null, clip(c.detail)));
      el.strip.append(chip);
    }
  }
  renderLight();
}

// -- the health light -------------------------------------------------------
/* One dot, three questions: is the socket up, is every part wired, was this box
   ever installed. It is green only when all three answer yes, amber while
   something is merely unfinished, red when something is down — and its tooltip
   spells all three out in words. Nothing else on the page says "healthy": the
   strip and the setup banner draw only what is wrong, so a good box has a
   header with a title in it and nothing more. The avatar window's own dot
   (avatar/link.js) is fed the same three facts, so the small window answers
   the question without opening this one. */
export function renderLight() {
  const short = model.setupShort;
  const down = model.link !== "live" || model.impaired.length;
  el.link.dataset.health = down ? "bad" : short.length ? "warn" : "ok";
  el.link.title = [
    model.link === "live" ? "link live"
      : `link ${model.link}${model.linkWhy ? ` (${model.linkWhy})` : ""}`,
    model.impaired.length
      ? `impaired: ${model.impaired.map((c) => c.part).join(", ")}`
      : "every part wired",
    // No setup line at all until the gateway has answered: an absent claim
    // beats a wrong one, and the dot stays keyed off the two facts it has.
    !model.setup || model.setup.error ? null
      : short.length ? `setup short: ${short.map((s) => s.label).join(", ")}`
        : "install.sh has finished here",
    "click: what HAI OS is",
  ].filter(Boolean).join(" · ");
}

export async function loadDoctor() {
  // "When present": D5 writes machine/doctor/last.json, and nothing breaks without it.
  try {
    const res = await fetch(DOCTOR, { cache: "no-store" });
    if (!res.ok) return;
    model.doctor = await res.json();
  } catch { return; }
  renderStrip();
}
