/* The senses feed: what the channels' triage decided, as a table. */

import { el, MAX_SENSES, model, node } from "./model.js";
import { Panel } from "./panel.js";

const senses = new Panel("senses", { refresh: () => {} });

// -- senses feed (Spec 2's ingest contract, triaged) -------------------------

// Drops are most of the feed and need nothing from the owner: hidden until asked.
let showDrops = false;

export function renderSenses() {
  el.senses.replaceChildren();
  const dropped = model.senses.filter((r) => r.decision === "drop");
  const rows = showDrops ? model.senses : model.senses.filter((r) => r.decision !== "drop");
  el.sensesCount.textContent = rows.length;
  el.sensesDrops.hidden = dropped.length === 0;
  el.sensesDrops.setAttribute("aria-pressed", String(showDrops));
  el.sensesDrops.textContent = showDrops ? "hide drops"
    : `${dropped.reduce((n, r) => n + r.n, 0)} dropped`;
  for (const row of rows) {
    const tr = node("tr", "decision-" + (row.decision || "unknown"));
    // The reason only restates the score against the bands: hover, not a column.
    tr.title = `${row.source ?? ""}: ${row.reason ?? ""}\n${row.n} time${row.n === 1 ? "" : "s"}, last at ${row.at}`;
    tr.append(
      node("td", "what", row.subject || row.source || "—"),
      node("td", null, row.kind ?? "—"),
      node("td", null, typeof row.urgency === "number" ? row.urgency.toFixed(2) : "—"),
      node("td", "decision", (row.decision ?? "—") + (row.n > 1 ? ` ×${row.n}` : "")),
      node("td", "at", row.at),
    );
    el.senses.append(tr);
  }
}

el.sensesDrops.addEventListener("click", () => { showDrops = !showDrops; renderSenses(); });

function senseMessage(value) {
  // Only in this table: the owner keeps senses out of the Activity stream.
  // A repeat of the same source, app, kind and decision folds into its row, which
  // moves to the top with the latest score and reason.
  const key = (r) => [r.source, r.subject, r.kind, r.decision].join("\u0000");
  const i = model.senses.findIndex((r) => key(r) === key(value));
  const n = i < 0 ? 1 : model.senses.splice(i, 1)[0].n + 1;
  model.senses.unshift({
    source: value.source, subject: value.subject, kind: value.kind, urgency: value.urgency,
    decision: value.decision, reason: value.reason, n,
    at: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hourCycle: "h23" }),
  });
  model.senses.length = Math.min(model.senses.length, MAX_SENSES);
  renderSenses();
}

senses.on("sense.message", senseMessage);
