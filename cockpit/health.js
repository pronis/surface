/* The impaired strip (R12) and the health light, with the doctor report they read. */

import { sinceEpoch } from "./history.js";
import { clip, DOCTOR, el, model, node, OK_STATUS, qs, text } from "./model.js";
import { NAME } from "./name.js";

// -- the impaired strip (R12) -----------------------------------------------

/** doctor's parts ({name, status, wired, checked_at}), each one not up named with how long ago it was
    asked: the server asks a red part again on every read (`checked_at`), and a doctor that fails leaves the
    report's own, older time. */
export function doctorChips(report) {
  // The doctor writes "+0100"; ECMAScript's date format has "+01:00", and an engine may reject the other.
  const ageOf = (stamp) => sinceEpoch(Date.parse(String(stamp).replace(/([+-]\d\d)(\d\d)$/, "$1:$2")) / 1000);
  const chips = [];
  for (const part of Array.isArray(report?.parts) ? report.parts : []) {
    const status = String(part.status).toLowerCase();
    if (OK_STATUS.includes(status)) continue;
    // A part nothing calls yet is absent by design: expected, not impaired.
    if (part.wired === false && status === "absent") continue;
    // `missing`: optional programs never installed (Claude Code, omp), a note, never red.
    // Its label already says "missing", so its chip carries only the age.
    const missing = status === "missing";
    // The engine's own doctor's warnings come as `missing` rows named "engine: …", and an engine older than
    // the doctor as one "engine doctor" row: advice, not a program. Its chip carries the advice itself.
    const name = String(part.name);
    const advice = missing && (name.startsWith("engine: ") || name === "engine doctor");
    const said = advice ? String(part.output || "") : missing ? "" : status;
    chips.push({ part: part.name, detail: [said, ageOf(part.checked_at || report.generated_at)].filter(Boolean).join(" · "), source: "doctor", missing, advice });
  }
  return chips;
}

export function renderStrip() {
  const doctor = doctorChips(model.doctor);
  const chips = Object.entries(model.state.impaired || {})
    .map(([part, detail]) => ({ part, detail: text(detail), source: "bus" }))
    .concat(doctor.filter((c) => !c.missing));
  if (model.link !== "live") {
    chips.unshift({ part: "surface gateway", detail: model.link, source: "link" });
  }
  model.impaired = chips;
  model.missing = doctor.filter((c) => c.missing);
  el.strip.className = "strip " + (chips.length ? "bad" : model.missing.length ? "warn" : "ok");
  el.strip.replaceChildren();
  // A healthy box draws nothing here. "Every part wired" as a green pill is the
  // light beside the title saying the same thing a second time, in more words
  // and more pixels — the strip is for the exception, the dot is for the state.
  const groups = [["impaired", chips, "bad"], ["missing", model.missing.filter((c) => !c.advice), "warn"],
    ["advice", model.missing.filter((c) => c.advice), "warn"]];
  for (const [label, group, kind] of groups) {
    if (!group.length) continue;
    el.strip.append(node("span", `chip-label ${kind}`, label));
    for (const c of group) {
      const chip = node("span", `chip ${kind}`);
      chip.dataset.part = c.part;
      chip.dataset.source = c.source;
      chip.append(node("b", null, c.part), node("i", null, clip(c.detail)));
      el.strip.append(chip);
    }
  }
  renderLight();
}

// -- the health light -------------------------------------------------------
/* One dot, one question: is the interface itself working. Green when the socket
   is up and every part is wired, red when either is not (amber only while the
   socket connects). An unfinished install and a program never installed are the
   setup card's and the strip's "missing" chips to say: they need the owner, they
   are not a fault, so they stay out of the dot and only in its tooltip, which
   spells out all of it in words. Nothing else on the page says "healthy": the
   strip and the setup banner draw only what is wrong. The avatar window's own
   dot (avatar/link.js) answers the same question for the small window. */
export function renderLight() {
  const short = model.setupShort;
  const down = model.link !== "live" || model.impaired.length;
  // Only the interface itself turns it red; an unfinished setup or a missing program needs the
  // owner but is no fault here, so it stays in the help and on the setup card.
  const health = down ? "bad" : "ok";
  el.link.dataset.health = health;
  el.link.querySelector(".brand").title = "Personal Reasoning Orchestrator:\nNotices, Interprets, Serves\n\n"
    + `click: what ${NAME} is`;
  // The dot's help answers "why this colour" first, in the words of whatever made it so.
  const why = [
    model.link === "live" ? null
      : `link ${model.link}${model.linkWhy ? ` (${model.linkWhy})` : ""}`,
    ...model.impaired.map((c) => `impaired: ${c.part}${c.detail ? ` (${c.detail})` : ""}`),
    ...short.map((s) => `setup short, ${s.label}: ${s.detail || "not done"}`),
    ...model.missing.map((c) => `${c.advice ? "engine advice" : "not installed"}: ${c.part}`),
  ].filter(Boolean);
  const unfinished = short.length || model.missing.some((c) => !c.advice);
  const head = health === "bad" ? "Red: something is down."
    : unfinished ? "Green: link live, every part wired; setup is unfinished (below)."
      : model.missing.length ? "Green: link live, every part wired; the engine has advice (below)."
        : "Green: link live, every part wired, install.sh has finished here.";
  // No setup line at all until the gateway has answered: an absent claim beats a wrong one.
  const unknown = !model.setup || model.setup.error ? "\n(setup not checked yet)" : "";
  el.health.title = [head + unknown, why.join("\n"), "click: run the doctor in a terminal tab"]
    .filter(Boolean).join("\n\n");
}

// The dot's click runs the doctor where its verbatim answers are readable; the name beside it opens the manual.
el.health.addEventListener("click", () => window.startTerminal?.("doctor"));

export async function loadDoctor() {
  // "When present": doctor writes machine/doctor/last.json, and nothing breaks without it.
  // pronis-cockpit.service links it under data/, which cockpit_server.py serves only with the token;
  // on a first ?token= load the token is still in the URL, stored only once the socket connects.
  const token = window.pronisToken || qs.get("token") || window.pronisStore.get("pronis.token") || "";
  try {
    const res = await fetch(DOCTOR, { cache: "no-store", headers: { "x-pronis-token": token } });
    if (!res.ok) return;
    model.doctor = await res.json();
  } catch { return; }
  renderStrip();
}
