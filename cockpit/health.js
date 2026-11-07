/* The impaired strip (R12) and the health light, with the doctor report they read. */

import { sinceEpoch } from "./history.js";
import { clip, DOCTOR, el, model, node, OK_STATUS, qs, text } from "./model.js";

// -- the impaired strip (R12) -----------------------------------------------

/** hai-doctor's parts ({name, status, wired}), each one not up named with the report's age:
    the doctor runs only when someone starts it, so an old report says so. */
function doctorChips(report) {
  // The doctor writes "+0100"; ECMAScript's date format has "+01:00", and an engine may reject the other.
  const at = Date.parse(String(report?.generated_at).replace(/([+-]\d\d)(\d\d)$/, "$1:$2"));
  const age = sinceEpoch(at / 1000);
  const chips = [];
  for (const part of Array.isArray(report?.parts) ? report.parts : []) {
    const status = String(part.status).toLowerCase();
    if (OK_STATUS.includes(status)) continue;
    // A part nothing calls yet is absent by design: expected, not impaired.
    if (part.wired === false && status === "absent") continue;
    chips.push({ part: part.name, detail: age ? `${status} · ${age}` : status, source: "doctor" });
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
  // "When present": hai-doctor writes machine/doctor/last.json, and nothing breaks without it.
  // hai-cockpit.service links it under data/, which cockpit_server.py serves only with the token;
  // on a first ?token= load the token is still in the URL, stored only once the socket connects.
  const token = window.haiToken || qs.get("token") || window.haiStore.get("hai.token") || "";
  try {
    const res = await fetch(DOCTOR, { cache: "no-store", headers: { "x-hai-token": token } });
    if (!res.ok) return;
    model.doctor = await res.json();
  } catch { return; }
  renderStrip();
}
