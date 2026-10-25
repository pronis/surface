/* The senses feed: what the channels' triage decided, as a table. */

import { el, MAX_SENSES, model, node } from "./model.js";
import { pushRow } from "./stream.js";

// -- senses feed (Spec 2's ingest contract, triaged) -------------------------

export function renderSenses() {
  el.senses.replaceChildren();
  el.sensesCount.textContent = model.senses.length;
  for (const row of model.senses) {
    const tr = node("tr", "decision-" + (row.decision || "unknown"));
    tr.append(
      node("td", null, row.source ?? "—"),
      node("td", null, row.kind ?? "—"),
      node("td", null, typeof row.urgency === "number" ? row.urgency.toFixed(2) : "—"),
      node("td", "decision", row.decision ?? "—"),
      node("td", "reason", row.reason ?? ""),
    );
    el.senses.append(tr);
  }
}

export function senseMessage(value, ev) {
  pushRow("sense", value.source || value.channel || "channel", value.reason ?? value.text ?? value.body ?? value, ev.timestamp);
  model.senses.unshift({
    source: value.source, kind: value.kind, urgency: value.urgency,
    decision: value.decision, reason: value.reason,
  });
  model.senses.length = Math.min(model.senses.length, MAX_SENSES);
  renderSenses();
}
