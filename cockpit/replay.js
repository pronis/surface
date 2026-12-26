/* Replay (R8): pick a past session, scrub through its logged sequence. */

import { openReader, renderEvents } from "./reader.js";
import { el, model, node } from "./model.js";
import { link } from "./wire.js";
import { Panel } from "./panel.js";

// app.js sends the first session request on every socket open, so this Panel has nothing of its own to ask.
const replay = new Panel("replay", { refresh: () => {} });

// -- replay (R8: pick a past session, scrub through its logged sequence) ----

export function renderReplaySessions() {
  el.replaySession.replaceChildren();
  if (!model.replaySessions.length) {
    el.replaySession.append(node("option", null, "no sessions yet"));
    el.replaySession.value = "";
    el.replayLoad.disabled = true;
    return;
  }
  for (const id of model.replaySessions) {
    const opt = node("option", null, id);
    opt.value = id;
    el.replaySession.append(opt);
  }
  el.replaySession.value = model.replaySessions[model.replaySessions.length - 1];
  el.replayLoad.disabled = false;
}

function renderReplayAt(index) {
  const ev = model.replayEvents[index];
  el.replayPosition.textContent = `${index + 1} / ${model.replayEvents.length}`;
  el.replayEvent.textContent = ev ? JSON.stringify(ev, null, 1) : "(empty session)";
}

export function loadReplay(sessionId, events) {
  model.replayEvents = events;
  el.replayScrubber.max = Math.max(events.length - 1, 0);
  el.replayScrubber.value = events.length ? events.length - 1 : 0;
  el.replayScrubber.disabled = events.length === 0;
  renderReplayAt(events.length ? events.length - 1 : 0);
  // Loading a session is an act of reading, and reading it a JSON event at a
  // time through a 140px window was the reason nobody did. The scrubber stays
  // for stepping; the whole sequence opens where there is room for it.
  renderEvents(openReader(sessionId, `${events.length} logged events`), events);
}

el.replayLoad.onclick = () => {
  const sessionId = el.replaySession.value;
  if (!sessionId) return;
  link.send({ type: "replay", sessionId });
};
el.replayScrubber.oninput = () => renderReplayAt(Number(el.replayScrubber.value));

replay.on("session.list", (value) => {
  model.replaySessions = value.sessions || [];
  renderReplaySessions();
});
replay.on("session.replay", (value) => loadReplay(value.sessionId, value.events || []));
