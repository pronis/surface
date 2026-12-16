/* The cockpit: one AG-UI socket in, nine surfaces out — activity, ledger,
   impaired strip, approvals, senses feed, a2ui panels, an a2ui page
   (PAGE_FORMAT.md), session replay, trust (the dial and the day's budget). No build step and no dependency: the page is
   served as-is from any static root, and every shape it reads is Spec 1's.

   Query parameters, all optional:
     gw=ws://host:port   the surface gateway            (default ws://127.0.0.1:18700)
     doctor=<url>        doctor's last report       (default data/doctor.json)
     catalog=<url>       the a2ui component catalog     (default a2ui-catalog.json)
     token=<secret>      the shared local token; kept in localStorage, then
                         dropped from the URL so a reload does not carry it.

   A2UI panels (CUSTOM {name:"a2ui.panel"}, Spec 1) and a2ui pages (CUSTOM
   {name:"a2ui.page"}, PAGE_FORMAT.md) both render through the same catalog-driven
   tree builder (a2uiNode, in a2ui.js), not through google/A2UI's own renderers (Lit,
   React, Angular, Flutter — v0.9) or Vercel's json-render: both assume a bundler
   and a UI framework, and this page has neither by design (see above). A catalog
   entry maps one component type to a DOM tag/class/prop, which is the same shape
   A2UI itself describes (a type resolved through a client-side catalog) at a
   fraction of the dependency weight — the lighter renderer that still works. */

import { NAME } from "./name.js";
import { createAvatarBridge } from "./avatar/state.js";
import { createLink } from "./gateway.js";
import { initTalk, talkList, talkTurn } from "./talk.js";
import { initResearch, researchList, researchRead, researchStarted, researchProgress, researchDone, researchError } from "./research.js";
import { initCoder, codingList, codingStarted, codingDone, codingError } from "./coder.js";
import { initJobs, jobsRead, jobsSaved } from "./jobs.js";
import { initInbox, inboxChanged, inboxOpened, inboxRead } from "./inbox.js";
import { calendarsListed } from "./calendars.js";
import { calendarFrame } from "./drawer.js";
import { seamFrame, seamOpened, seamType } from "./seam.js";
import "./overlay.js";
import "./addons.js";
import { marketplaceAsk, marketplaceFile, marketplaceRead, marketplaceRun, renderApps } from "./marketplace.js";
import { gateRead, initGate } from "./gate.js";
import { askTour, tourState } from "./tour.js";
import { initProposals, proposalsRead } from "./proposals.js";
import { briefAsk, briefRead, dayRead, initMorning, journalSaved, mailConnected, mailRanked, memoryRead,
  journalRead, morningRead, prospectsRead, readJournal, workRead } from "./morning.js";
import { qs, GATEWAY, MAX_CHAT, STOPPED_REPLY, $, el, model, applyPatch, tokensOf } from "./model.js";
import { sendQuiet, link, useLink } from "./wire.js";
import { doing, startDoing, endDoing, noticesSeen, oneLine, showSaid } from "./dock.js";
import {
  msgNodes, transcriptReset, addBubble, appendBubble, replyStopped, stopControls,
  talkReplyOpened, talkReplyClosed, answerMetered, answerRouted, setSpeaking, toolCallStarted, toolCallArgs, toolCallDone, thoughtWritten, modelReading, noteAdded, saidSoFar,
} from "./compose.js";
import { modelsList, sharedList } from "./answering.js";
import { ledgerRow, renderLedger, ingestActivity } from "./ledger.js";
import { renderTrust, dialSaved, subscriptionSaved, capSaved, privacySaved } from "./trust.js";
import { renderReplaySessions, loadReplay } from "./replay.js";
import { renderStrip, loadDoctor } from "./health.js";
import { followCompanions, renderSetup, setupFinished, setupRunUpdate } from "./setup.js";
import { renderHistory, askHistory, transcriptList, transcriptSaved, transcriptDeleted, transcriptRead } from "./history.js";
import { memoryOpened, libraryIndexRead, libraryFile, librarySaved, libraryAsked, noteRead } from "./library.js";
import { revealed, shared } from "./share.js";
import { renderTailnet, initTailnet } from "./tailnet.js";
import { initSharing, remoteStatus, sharingState } from "./sharing.js";
import { askClearance, clearanceState, initClearance } from "./clearance.js";
import { renderApprovals, approvalRequested, approvalResolved, heldAnswered, heldMessage, approvalFailed } from "./approvals.js";
import { pushRow, amend, notificationSeen, notificationRead } from "./stream.js";
import { renderSenses, senseMessage } from "./senses.js";
import { checksCleaned, checksRead, checksSaved, checksSpace, checksTold, initChecks } from "./checks.js";
import { loadCatalog, a2uiNode, renderPanels, renderPage, a2uiPanel, a2uiPage } from "./a2ui.js";
import { voiceToggle, voicePartial, voiceTranscript, voiceSpeaking, voiceListening } from "./microphone.js";
import { renderShutdown, renderPackUp, quiet, renderGpu, stackChecked, stackRefreshed } from "./header.js";

// The face itself reacts to raw AG-UI events (thinking on RUN_STARTED, working
// while a tool call is open, ...); the mode badge below it mirrors the
// server-computed state.avatar.mode, so the two agree even if a client
// connects mid-run and only gets the mode via STATE_SNAPSHOT.
const avatar = createAvatarBridge();

// -- helpers ----------------------------------------------------------------

function readToken() {
  const given = qs.get("token");
  if (given) {
    window.pronisStore.set("pronis.token", given);
    qs.delete("token");
    const rest = qs.toString();
    history.replaceState(null, "", location.pathname + (rest ? "?" + rest : ""));
  }
  // The window hands its token as `window.pronisToken`, never in the URL (window.token_script).
  return window.pronisToken || window.pronisStore.get("pronis.token") || "";
}

// -- the socket -------------------------------------------------------------

/* The socket's state, on the title's own dot — the page's one link indicator.
   The detail is the title's tooltip: the strip already spells an impaired
   gateway out in words, so the header spends no width saying it twice. */
function setLink(status, why) {
  model.link = status;
  model.linkWhy = why || "";
  el.link.dataset.link = status;
  // The tooltip itself is renderLight()'s, which renderStrip() ends in: the dot
  // answers for the socket, the wiring and the installer at once, not just this.
  renderStrip();
  // layout.js is waiting on an answer that will never come when there is no
  // gateway; this is how it learns to stop waiting and paint the shipped
  // default straight away, rather than holding the page blank for its ceiling.
  document.dispatchEvent(new CustomEvent("pronis:link", { detail: { status } }));
}

useLink(createLink({
  url: GATEWAY,
  token: readToken,
  onStatus: setLink,
  onEvent: (ev) => { avatar.feed(ev); handle(ev); },
  onOpen: () => {
    // The owner's own arrangement of the panels, if he has ever rearranged
    // them: a private answer on this connection alone, never broadcast and
    // never logged (layout.py). layout.js renders whichever of it and the
    // shipped default arrives, so this is asked for here rather than there —
    // one socket for the page, opened in one place. First, because the
    // gateway answers one connection's frames in order and the dashboard
    // waits on this one: behind `transcripts` (a scan of every session log)
    // it came back 130-180 ms later.
    link.send({ type: "layout" });
    link.send({ type: "sessions" });
    askHistory();
    // The research page's past pages, the same "ask on open, resend on
    // reconnect" treatment sessions/transcripts/layout already get above —
    // research.js holds none of this connection's state itself.
    link.send({ type: "research.list" });
    seamOpened();
    // The Talk panel's past conversations (talks.py), same treatment.
    link.send({ type: "talk.list" });
    // The coder panel's past runs, read off the disk by the gateway (coding.py).
    link.send({ type: "coding.list" });
    // What the metered coding agent is judged against (gate.js), asked on open
    // like the rest: the engine holds it, this socket only relays it.
    link.send({ type: "policy" });
    // The background jobs panel, same treatment: jobs.js asks again on its own timer.
    link.send({ type: "jobs" });
    // This computer's checks and alerts (checks.js asks again on its own timer).
    link.send({ type: "health.read" });
    // The Local model panel lists the models in the gateway, so nothing waits for a menu.
    askClearance();
    // The terminal heading's self-compact threshold (terminal.js), same treatment.
    link.send({ type: "compact" });
    // The Inbox's threads and the owner's picks; inbox.changed asks again.
    link.send({ type: "inbox" });
    // Whether install.sh ever finished here — asked on open, and again from
    // the banner's own button after a run.
    link.send({ type: "setup" });
    // The Marketplace's addon rows, for a panel placed on a page rather than opened on top.
    marketplaceAsk();
    // Whether the welcome tour's cue still lights on this box (tour.js).
    askTour();
    // Which model answers, for the header's menu.
    link.send({ type: "models" });
    link.send({ type: "tailnet" });
    // What this box lends to friends (sharing.js asks again each minute).
    link.send({ type: "sharing" });
    // The Morning page's journal box first: the note alone answers in a millisecond.
    readJournal();
    // The Morning page's greeting and mail; morning.js asks again on its own timer.
    link.send({ type: "morning" });
    // The local model's text for the Morning page, written once a day and cached.
    briefAsk();
    link.send({ type: "shutdown" });
    link.send({ type: "packup" });
    // The library's index, for the doc buttons on the panels it names.
    link.send({ type: "library" });
    // The gateway sends do not disturb and the unread count on connect only while on / above 0.
    quiet.connected();
    noticesSeen();
  },
}));

// The terminal heading's self-compact switch and number (terminal.js), a classic
// script with no socket of its own; the answer comes back as `pronis:compact`.
window.setCompact = (on, tokens) => link.send({ type: "compact.set", on, tokens });
// A terminal tab whose program is missing (terminal.js) ticks the companion app that
// installs it; the `setup.read` answer opens the companions tab (setup.js).
window.installCompanion = (id) => {
  if (link.send({ type: "companions.install", id, update: false })) followCompanions();
};

/* A chat turn's run (translate.py mints its id from the reply's chatcmpl-) draws no
   Activity row: the answer's notice is its one row (gateway `_announce_reply`). */
const isChat = (runId) => String(runId).startsWith("chatcmpl-");

function handle(ev) {
  switch (ev.type) {
    case "STATE_SNAPSHOT": {
      model.state = ev.snapshot || model.state;
      model.state.impaired = model.state.impaired || {};
      model.state.activity = model.state.activity || {};
      model.runs.clear();
      for (const [id, row] of Object.entries(model.state.activity)) ingestActivity(id, row);
      // What is running is what the snapshot says: a RUN_FINISHED missed while offline would pin
      // the dock busy for good. The replay that follows drops a RUN_STARTED already drawn, so the
      // runs still going are put back from the ledger here, and RUN_STARTED never doubles one.
      doing.length = 0;
      for (const [id, row] of model.runs) if (row.status === "running") startDoing("run:" + id, "run " + id);
      // voice.speaking is never replayed: a page opened mid-reply learns it here.
      setSpeaking(model.state.avatar?.mode === "speaking");
      renderLedger();
      renderStrip();
      renderPage();
      renderTrust();
      stopControls();
      talkTurn();
      break;
    }
    case "STATE_DELTA":
      applyPatch(model.state, ev.delta);
      stopControls();
      talkTurn();
      renderStrip();
      renderPage();
      renderTrust();
      break;
    case "MESSAGES_SNAPSHOT":
      // The truth on connect (and reconnect): resume the transcript from here,
      // never from whatever the client happened to send itself meanwhile.
      // A reply stopped before its first word goes back as STOPPED_REPLY: user turns left back
      // to back read to the model as one question it never answered. A note is for the owner.
      model.chatMessages = (ev.messages || []).filter((m) => (m.content || m.stopped) && m.role !== "note").slice(-MAX_CHAT)
        .map((m) => ({ role: m.role, content: m.content || STOPPED_REPLY }));
      transcriptReset(ev.messages || []);
      break;
    case "ACTIVITY_SNAPSHOT":
      ingestActivity(ev.messageId, { activityType: ev.activityType, ...(ev.content || {}) });
      break;
    case "ACTIVITY_DELTA": {
      const row = model.state.activity[ev.messageId] || { activityType: ev.activityType };
      applyPatch(row, ev.patch);
      ingestActivity(ev.messageId, row);
      break;
    }
    case "RUN_STARTED":
      ledgerRow(ev.runId).status = "running";
      renderLedger();
      if (!doing.some((d) => d.key === "run:" + ev.runId)) startDoing("run:" + ev.runId, "run " + ev.runId);
      // A chat turn's start says nothing: its reply's row is what the owner reads.
      if (!isChat(ev.runId)) pushRow("run", ev.runId, "started on " + ev.threadId, ev.timestamp);
      break;
    case "RUN_FINISHED": {
      const result = ev.result || {};
      const row = ledgerRow(ev.runId);
      Object.assign(row, {
        status: result.status || "done",
        duration: result.duration ?? row.duration,
        tokens: tokensOf(result) ?? row.tokens,
        cost: result.cost ?? row.cost,
      });
      renderLedger();
      endDoing("run:" + ev.runId);
      if (isChat(ev.runId)) break;
      pushRow("run", ev.runId, ["finished", row.status, row.duration && row.duration + "s",
        row.tokens && row.tokens + " tok", row.cost != null && "$" + row.cost]
        .filter(Boolean).join(" · "), ev.timestamp);
      break;
    }
    case "RUN_ERROR":
      if (ev.runId) { ledgerRow(ev.runId).status = "error"; renderLedger(); endDoing("run:" + ev.runId); }
      pushRow("error", ev.runId || "run", ev.message, ev.timestamp);
      break;
    case "STEP_STARTED":
      startDoing("step:" + ev.stepName, ev.stepName);
      pushRow("step", ev.stepName, "started", ev.timestamp);
      break;
    case "STEP_FINISHED":
      endDoing("step:" + ev.stepName);
      pushRow("step", ev.stepName, "finished", ev.timestamp);
      break;
    case "TOOL_CALL_START":
      startDoing("tool:" + ev.toolCallId, ev.toolCallName + "()");
      pushRow("tool", ev.toolCallName, "", ev.timestamp, ev.toolCallId);
      // A replayed tool is in the MESSAGES_SNAPSHOT that precedes it already.
      // The dock showed the narration as it streamed; nothing else replaces it until the answer.
      if (!ev.replay && toolCallStarted(ev.toolCallId, ev.toolCallName)) showSaid("");
      break;
    case "TOOL_CALL_ARGS":
      amend(ev.toolCallId, ev.delta);
      if (!ev.replay) toolCallArgs(ev.toolCallId, ev.delta);
      break;
    case "TOOL_CALL_RESULT":
      endDoing("tool:" + ev.toolCallId);
      amend(ev.toolCallId, ev.content, "done");
      if (!ev.replay) toolCallDone(ev.toolCallId, ev.content);
      break;
    case "TEXT_MESSAGE_START":
      // No Activity row for either side: the owner knows what he sent, and the answer's
      // notice is its row (gateway `_announce_reply`).
      addBubble(ev.messageId, ev.role || "assistant", "");
      if (ev.role !== "user") talkReplyOpened(ev.messageId);
      break;
    case "TEXT_MESSAGE_CONTENT": {
      appendBubble(ev.messageId, ev.delta || "");
      showSaid(oneLine(msgNodes.get(ev.messageId)));
      break;
    }
    case "TEXT_MESSAGE_END": {
      // Folded into model.chatMessages by role, so the next turn carries what the feed
      // shows: this reply, and a user turn typed anywhere (the avatar page's echo too).
      // A replayed one is in the MESSAGES_SNAPSHOT that precedes it already.
      const bubble = msgNodes.get(ev.messageId);
      talkReplyClosed(ev.messageId);
      // A reply that ended with no text stops showing its dots (style.css).
      bubble?.classList.add("ended");
      if (bubble && !ev.replay) {
        const content = saidSoFar(ev.messageId) || (bubble.classList.contains("stopped") ? STOPPED_REPLY : "");
        if (content) {
          model.chatMessages.push({
            role: bubble.classList.contains("msg-user") ? "user" : "assistant",
            content,
          });
        }
        model.chatMessages.splice(0, model.chatMessages.length - MAX_CHAT);
        // The Talk list moves with each reply: the live talk takes its title and its place.
        if (!bubble.classList.contains("msg-user")) link.send({ type: "talk.list" });
      }
      break;
    }
    case "CUSTOM":
      custom(ev);
      break;
    case "gpu.state": // gpu.py: the card's power state and who holds it; resent on connect
      renderGpu(ev);
      break;
    case "dnd": // dnd.py: the box's do not disturb switch
      quiet.dnd(ev.on);
      break;
    case "focus": // focus.py: focus mode where the person is now
      quiet.focus(ev);
      break;
    case "inbox.changed": // inbox.py: a message, a draft or a state change; sent on connect only above 0
      inboxChanged(ev);
      break;
    default:
      seamType(ev); // a frame an installed addon named (Messages' unread count)
      break;
  }
}

function custom(ev) {
  const value = ev.value || {};
  if (ev.name === "approval.requested") {
    approvalRequested(value, ev);
  } else if (ev.name === "approval.resolved") {
    approvalResolved(value, ev);
  } else if (ev.name === "talk.thinking") {
    thoughtWritten(value);
  } else if (ev.name === "talk.note") {
    noteAdded(value.text);
  } else if (ev.name === "talk.reading") {
    modelReading(value.reading);
  } else if (ev.name === "talk.stopped") {
    replyStopped(value.id);
  } else if (ev.name === "talk.routed") {
    answerRouted(value);
  } else if (ev.name === "talk.meter") {
    answerMetered(value);
  } else if (ev.name === "security.event") {
    pushRow("security", value.event || "security", value, ev.timestamp);
  } else if (ev.name === "sense.message") {
    senseMessage(value);
  } else if (ev.name === "dial.saved") {
    dialSaved(value);
  } else if (ev.name === "subscription.saved") {
    subscriptionSaved(value);
  } else if (ev.name === "cap.saved") {
    capSaved(value);
  } else if (ev.name === "privacy.saved") {
    privacySaved(value);
  } else if (ev.name?.startsWith("layout.")) {
    // layout.js holds the document and every placement decision; this file
    // holds the socket. The frame crosses between them as an event rather
    // than as a second connection of its own, the way pronis:note already does
    // in the other direction.
    document.dispatchEvent(new CustomEvent("pronis:layout-answer", { detail: { name: ev.name, value } }));
  } else if (ev.name === "a2ui.panel") {
    a2uiPanel(value, ev);
  } else if (ev.name === "a2ui.page") {
    a2uiPage(value, ev);
  } else if (ev.name === "held.message") {
    if (!value.error) heldMessage(value);
  } else if (ev.name === "held.answered") {
    heldAnswered(value, ev);
  } else if (ev.name === "approval.failed") {
    approvalFailed(value, ev);
  } else if (ev.name === "voice.toggle") {
    voiceToggle();
  } else if (ev.name === "voice.partial") {
    voicePartial(value);
  } else if (ev.name === "voice.transcript") {
    voiceTranscript(value);
  } else if (ev.name === "voice.speaking") {
    voiceSpeaking(value);
  } else if (ev.name === "sense.listening") {
    voiceListening(value);
  } else if (ev.name === "notification.seen") {
    notificationSeen(value, ev);
  } else if (ev.name === "notification") {
    notificationRead(value, ev);
    // A reply's notice (gateway `_announce_reply`) landing while the cockpit is on screen was read here.
    if (value.open?.talk && (value.app === NAME || value.app === "HAI OS") && !ev.replay) noticesSeen();
  } else if (ev.name === "models.list") {
    modelsList(value);
  } else if (ev.name === "session.list") {
    model.replaySessions = value.sessions || [];
    renderReplaySessions();
  } else if (ev.name === "session.replay") {
    loadReplay(value.sessionId, value.events || []);
  } else if (ev.name === "transcript.list") {
    transcriptList(value);
  } else if (ev.name === "compact.state") {
    document.dispatchEvent(new CustomEvent("pronis:compact", { detail: value }));
  } else if (ev.name === "transcript.saved") {
    transcriptSaved(value);
  } else if (ev.name === "transcript.deleted") {
    transcriptDeleted(value);
  } else if (ev.name === "transcript.read") {
    transcriptRead(value);
  } else if (ev.name === "memory.opened") {
    memoryOpened(value);
  } else if (ev.name === "library.index") {
    libraryIndexRead(value);
  } else if (ev.name === "library.file") {
    if (!marketplaceFile(value)) libraryFile(value);
  } else if (ev.name === "library.saved") {
    librarySaved(value);
  } else if (ev.name === "library.asked") {
    libraryAsked(value);
  } else if (ev.name === "library.shared") {
    shared(value);
  } else if (ev.name === "library.revealed") {
    revealed(value);
  } else if (ev.name === "note.read") {
    noteRead(value);
  } else if (ev.name === "talk.list") {
    talkList(value);
  } else if (ev.name === "research.list") {
    researchList(value);
  } else if (ev.name === "research.read") {
    researchRead(value);
  } else if (ev.name === "research.started") {
    researchStarted(value);
  } else if (ev.name === "research.progress") {
    researchProgress(value);
  } else if (ev.name === "research.done") {
    researchDone(value);
  } else if (ev.name === "research.error") {
    researchError(value);
  } else if (ev.name === "coding.list") {
    codingList(value);
  } else if (ev.name === "coding.started") {
    codingStarted(value);
  } else if (ev.name === "coding.done") {
    codingDone(value);
  } else if (ev.name === "coding.error") {
    codingError(value);
  } else if (ev.name === "policy.read") {
    gateRead(value);
  } else if (ev.name === "dnd.read") {
    if (!value.error) quiet.dnd(value.on);
  } else if (ev.name === "focus.read") {
    if (value.error) quiet.failed(value.error);
  } else if (ev.name === "shutdown.read") {
    renderShutdown(value);
  } else if (ev.name === "packup.state") {
    renderPackUp(value);
  } else if (ev.name === "stack.check") {
    stackChecked(value);
  } else if (ev.name === "stack.refresh") {
    stackRefreshed(value);
  } else if (ev.name === "models.shared") {
    sharedList(value);
    remoteStatus(value);
    // A box plugged in since the page connected is found on menu open: the setup card asks
    // for its key now, not at the next reload.
    if (value.boxes && model.setup && !model.setup.error) {
      model.setup = { ...model.setup, boxes: value.boxes };
      renderSetup();
    }
  } else if (ev.name === "clearance.state") {
    clearanceState(value);
  } else if (ev.name === "sharing.state") {
    sharingState(value);
  } else if (ev.name === "tailnet.read") {
    renderTailnet(value);
  } else if (ev.name === "setup.finished") {
    setupFinished();
  } else if (ev.name === "setup.read") {
    model.setup = value;
    renderSetup();
    renderApps();
  } else if (ev.name === "tour.state") {
    tourState(value);
  } else if (ev.name === "addons.read") {
    marketplaceRead(value);
  } else if (ev.name === "addons.run") {
    marketplaceRun(value);
    setupRunUpdate(value);
  } else if (ev.name === "health.state") {
    checksRead(value);
  } else if (ev.name === "health.saved") {
    checksSaved(value);
  } else if (ev.name === "health.told") {
    checksTold(ev.value);
  } else if (ev.name === "health.space") {
    checksSpace(value);
  } else if (ev.name === "health.cleaned") {
    checksCleaned(value);
  } else if (ev.name === "jobs.read") {
    jobsRead(value);
  } else if (ev.name === "jobs.saved") {
    jobsSaved(value);
  } else if (ev.name === "inbox.read") {
    inboxRead(value);
  } else if (ev.name === "inbox.opened") {
    inboxOpened(value);
  } else if (ev.name === "morning.read") {
    morningRead(value);
  } else if (ev.name === "calendars.list") {
    calendarsListed(value);
  } else if (ev.name === "prospects.read") {
    prospectsRead(value);
  } else if (ev.name === "prospects.calendar") {
    calendarFrame(value);
  } else if (ev.name === "brief.read") {
    briefRead(value);
  } else if (ev.name === "mail.ranked") {
    mailRanked(value);
  } else if (ev.name === "mail.connected") {
    mailConnected(value);
  } else if (ev.name === "work.read") {
    workRead(value);
  } else if (ev.name === "day.read") {
    dayRead(value);
  } else if (ev.name === "journal.read") {
    journalRead(value);
  } else if (ev.name === "journal.saved") {
    journalSaved(value);
  } else if (ev.name === "memory.reviewed" || ev.name === "memory.archived") {
    memoryRead(value, ev.name === "memory.archived");
  } else if (ev.name === "proposals.listed") {
    proposalsRead(value);
  } else {
    seamFrame(ev.name, value); // a frame an installed addon named
  }
}

renderStrip();
renderSetup();
renderApprovals();
renderLedger();
renderSenses();
renderPanels();
renderPage();
renderReplaySessions();
renderHistory();
initTalk(sendQuiet);
initResearch(sendQuiet, a2uiNode);
initCoder(sendQuiet);
initJobs(sendQuiet);
initChecks(sendQuiet);
initInbox(sendQuiet);
initTailnet();
initGate(sendQuiet);
initSharing();
initClearance();
initMorning(sendQuiet);
initProposals(sendQuiet);
loadDoctor();
// Each read has the server ask the red parts again; read once, an "absent" chip outlived the part's restart.
setInterval(loadDoctor, 60000);
loadCatalog();
link.connect();
