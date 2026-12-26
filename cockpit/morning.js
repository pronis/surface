/* The Morning page: the dawn panel — the time over a line of the day that the
   music rises from, the greeting, one line about the night's mail — and
   the mail and agenda panels beside it. This module owns the DOM inside
   `[data-surface="dawn"]`, `[data-surface="mail"]` and
   `[data-surface="agenda"]`; app.js holds the socket and hands in `send`.

   Wire shape (src/surface/morning.py):
     -> {"type":"morning"}
     <- CUSTOM morning.read {owner, mail:{profile, engine_error?, accounts:[{name, source?,
                                          offline, synced, messages:[{from, subject, date, read, body,
                                                     mark?}]}]},
                               today:{events:[{title, all_day, start, end}],
                                      tasks:[{text, due, overdue}],
                                      calendars:[{id, name, host, fetched, error}]},
                               weather:{temp, sky, high, low, rain, sunset}|null,
                               inbox:{waiting, threads:[{id, app, who, since, preview}]}}
   `inbox` is the Inbox's waiting threads (at most 8), drawn above the mail as
   "Waiting on you"; a row opens its thread in the Inbox panel (inbox.js).
   Mail is strangers' text: textContent only, never innerHTML. A row opens its
   body (plain text, cut by the gateway) in the reader overlay; an unread one
   with `mark` (an engine account) outside Important is marked read on its server as it opens:
     -> {"type":"mail.seen", connector, account, uid, uidvalidity}
     <- CUSTOM mail.marked {seen, uid} | {error}
   An Important row stays while opened; its ✓ takes it off the list for good, logs the press,
   and marks it read on its server when it has a `mark`:
     -> {"type":"mail.dismiss", key, how: "button"}
   The heading's ↻ starts the rating job now (-> {"type":"jobs.start","job":"morning-brief"},
   answered by jobs.js) and asks mail.rank again until the rating's `at` moves.
     <- CUSTOM mail.dismissed {dismissed, seen?, seen_error?} | {error}
   Thunderbird's cache has no `mark`: it is read-only here. An account with
   `source: "engine"` was connected to the engine and is read live over IMAP;
   the others are Thunderbird's offline cache (the fallback). The panel's
   "+" in its heading opens a form that connects one more through the engine:
     -> {"type":"mail.connect", email, password, host?}
     <- CUSTOM mail.connected {account, connected} | {error}
   At a provider with a CalDAV calendar (mail.calendar_domains) the form offers "Also show
   this account's calendar"; once connected, the page sends calendars.add {name, account}.

   The first time the dawn panel is on screen each day it runs the wake
   sequence — the day line sweeps in, the greeting types itself, the mail lands
   line by line and the music fades up. `pronis.dawn` holds the day it last ran;
   modes.js reads the same key to open the page on Morning the first time the
   cockpit is opened before noon. The music follows the page: Coding and
   Research each have their own playlist (TRACKS), started at a random track.

   From 17:00 the same page turns to the evening (`phase()`): sunset on the line goes
   violet, the mail panel shows what the day held, and a journal box saves
   into the owner's Daily Journal through the gateway (src/surface/day.py):
     -> {"type":"day"}                 <- CUSTOM day.read {commits, activity, runs,
                                                           journal:{on, written, text}}
     -> {"type":"journal.save", text, base, section:"journal"|"objective"}
     <- CUSTOM journal.saved {note, created} | {note, conflict: <the note's text>} | {error}
   The box is an editor of the note's `## Journal` section: it saves itself
   (saveJournal) and stays filled, and `base` is the section as the page last read it.
   Before 17:00 the same box edits the note's `## Objective`, its first section,
   filled from morning.read's `objective: {on, text}`.
   On an earlier day the box edits that day's `## Journal` instead, sent with
   `date:"YYYY-MM-DD"` and no section; its base is that day's day.read text.

   The agenda panel turns to the facts the engine remembered today (src/surface/facts.py),
   so the owner decides what stays in every prompt; nothing moves without the button:
     -> {"type":"memory.review"}
     <- CUSTOM memory.reviewed {today:[{text, chars, source, trust, action:"keep"|"archive", why}],
                                  backlog:[same, older facts not reviewed yet, one page],
                                  backlog_total, total, chars}  (total/chars: facts recalled per prompt)
     -> {"type":"memory.archive", texts:[...0..200], seen?:[...0..1000], restore?:true}
        (seen: every text the panel listed; they leave the backlog. texts may be empty when seen is not)
     <- CUSTOM memory.archived {moved, restored, ...memory.reviewed} | {error}
   Fact text is untrusted: textContent only.

   "Talk about it" under a review (the direction box and the reflection): a new talk that opens with
   the text the box kept, which the gateway reads itself, never the page's copy:
     -> {"type":"talk.about", part:"dawn"|"dusk"|"week"|"chats"|"conduct", date?}
     <- CUSTOM talk.list (handlers/speech.py), with an `error` when it refused

   The local model writes one short text per part per day (src/surface/brief.py):
     -> {"type":"brief", part:"dawn"|"dusk"|"chats"|"conduct"|"week", force?}
     <- CUSTOM brief.read {part, date, text?, error?, off?, quote?:{text, author, work}}
   The two chat parts are off until ticked; the tick answers as the part read again:
     -> {"type":"brief.switch", part:"chats"|"conduct", on:bool}
   The owner may rewrite the direction, the reflection or the week review, today's or a past
   day's (the note's own section, and the week's note); it replaces the model's, so it is theirs:
     -> {"type":"brief.edit", part:"dawn"|"dusk"|"week", text, date?}
     <- CUSTOM brief.read {part, date, text, quote?} | {error}
   and reads the mail the morning job rated Important (addons/morning/morning/mail_rank.py):
     -> {"type":"work"}  (after a day.read whose commit count moved)
     <- CUSTOM work.read {date, repos:{"<repo>": text}, overall, error?}
     -> {"type":"mail.rank"}
     <- CUSTOM mail.ranked {keys:["<date>|<from>|<subject>", ...], picks:[{date, from, subject,
        account, personal, urgent, body, score}, ...], at, error?}
        the morning job's Important mail still unread, best first; the page asks no model
   The direction (dawn, with the day's quote) sits under the greeting; the
   reflection (dusk) above the journal form. Model text is textContent too.

   The arrows under the clock go back a day at a time (`viewDate`). Each of morning, day,
   brief, work and memory.review then carries {date:"YYYY-MM-DD"}, and the gateway answers
   from what was stored for that day (the kept brief, the day's note, its commits, the
   calendar), never from the model, except the week and the two chat parts, read for that
   day once asked; the mail is left out. A past day is laid out as the evening, read-only,
   and is never written into the page's same-day copy (`remember`). Today goes home. */

import { mount as mountModelSelect } from "./model-select.js";
import { askProposals } from "./proposals.js";
import { openReader } from "./reader.js";
import { answer, eventFacts, hasCalendar, initCalendars, openEvent, pressable, renderCalendars } from "./calendars.js";
import { initDrawer } from "./drawer.js";
import { seam } from "./seam.js";
import { Panel } from "./panel.js";

// app.js sends morning, brief and the journal on every socket open and on its own timers, so these
// Panels have nothing of their own to ask. One Panel per section this module draws.
const dawn = new Panel("dawn", { refresh: () => {} });
new Panel("mail", { refresh: () => {} });
new Panel("agenda", { refresh: () => {} });

const $ = (id) => document.getElementById(id);

const node = (tag, cls, text) => {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text != null) el.textContent = text;
  return el;
};

// Each mood's playlist, the nexus prototype's track first; the end of one
// track plays the next. Kevin MacLeod's are CC BY 4.0: the deck credits him.
const MACLEOD = "Kevin MacLeod (incompetech.com)";
const SPACE = [
  { src: "music/research.mp3", title: "Space Ambient", artist: "Pixabay" },
  { src: "music/space-1990.mp3", title: "Space 1990", artist: MACLEOD },
  { src: "music/dreams-become-real.mp3", title: "Dreams Become Real", artist: MACLEOD },
  { src: "music/numinous-shine.mp3", title: "Numinous Shine", artist: MACLEOD },
];
const TRACKS = {
  morning: [
    { src: "music/morning.mp3", title: "Morning Coffee", artist: "Lofi Music Library" },
    { src: "music/late-night-radio.mp3", title: "Late Night Radio", artist: MACLEOD },
    { src: "music/slow-jam.mp3", title: "Slow Jam", artist: MACLEOD },
  ],
  coding: [
    { src: "music/coding.mp3", title: "Hypnotic Synth Arpeggios", artist: "Pixabay" },
    { src: "music/beauty-flow.mp3", title: "Beauty Flow", artist: MACLEOD },
    { src: "music/hypnothis.mp3", title: "Hypnothis", artist: MACLEOD },
  ],
  research: SPACE,
  cockpit: SPACE,
  evening: SPACE,
};
// A page starts its playlist anywhere in it, so the same track never always opens.
const shuffleStart = () => Math.floor(Math.random() * TRACKS[trackId].length);
const DAWN_KEY = "pronis.dawn";
// v2: the first default (55%) sat far too low on headphones, and a level
// kept under the old key would carry that over; a new key starts everyone
// at full again.
const VOLUME_KEY = "pronis.volume.v2";
// "dawn" or "dusk" pins the phase instead of the clock, until the clock reaches
// that phase itself: the moon/sun on the clock (flipPhase) and the selftest's handle.
const PHASE_KEY = "pronis.phase";
// An unsaved entry survives a reload; the base is the note's section text the
// box was last filled from or saved as. One pair per section the box edits.
const draftKey = (section = boxSection) => `hai.${section}.draft`;
const baseKey = (section = boxSection) => `hai.${section}.base`;
// What today's box shows: the unsaved draft, else the text last saved or read. A load
// that showed the draft alone sat empty after a save until day.read answered (~20 s).
const boxText = () => stored(draftKey()) || stored(baseKey()) || "";
// Which of the Mail panel's lists are switched on ("mail", "waiting" or "both")
// survives a reload.
const MAIL_TAB_KEY = "pronis.mail-tab";
const DUSK_HOUR = 17;
const REFRESH_MS = 5 * 60 * 1000;
const MAIL_ROWS = 14;
// Important lists this many mails; grouped by person, this many people with all their
// picks, so four mails from one sender leave room for more senders.
const IMPORTANT_ROWS = 10;
// Whether Important is grouped by sender ("1") survives a reload.
const MAIL_GROUP_KEY = "pronis.mail-group";
// The senders folded shut under Important grouped by person, a JSON list, survives a reload.
const MAIL_FOLD_KEY = "pronis.mail-folded";
// Commits listed per repository in the evening; the rest are counted.
const DAY_COMMITS = 6;
const BARS = 128;
const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;

let send = null;
let last = null;
// mail.ranked's keys and rows: the unread mail the morning job rated Important.
let important = [];
let importantRows = [];
// mail.ranked's near rows: unread mail rated just under the bar, which fills Important grouped by person.
let nearRows = [];
let grouped = stored(MAIL_GROUP_KEY) === "1";
const folded = new Set((() => { try { return JSON.parse(stored(MAIL_FOLD_KEY)) || []; } catch { return []; } })());
let trackId = "morning";
let at = 0; // the playing track's place in TRACKS[trackId]
let speaking = false; // the box is talking: the music button is a stop square
const track = () => TRACKS[trackId][at];
const srcs = () => TRACKS[trackId].map((t) => t.src);
// null until the first play; false once the context refused to run, and the
// element then plays on its own (no spectrum, but sound).
let graph = null;
let playing = false;
let bootAt = 0;
let lastDay = null;
// work.read: one summary per repository, and the day's work as a whole.
let lastWork = null;
// The commit count the last {type:"work"} was sent for: ask again only when it moves.
let workAskedFor = -1;
// Repositories the owner opened; a refresh redraws the list and keeps them open.
const openRepos = new Set();
// The text the last journal.save sent, recorded as the base once it lands.
let journalSent = "";
// When that save went out, 0 once answered: one save at a time, since the next
// one's base is this one's text. Unanswered after JOURNAL_ANSWER_MS, it is lost.
let journalPending = 0;
// Set by a conflict: only typing again saves over the Obsidian edit.
let journalConflict = false;
let journalTimer = 0;
// The note section the box edits: the objective in the morning, the journal after.
let boxSection = "journal";
let journalSentSection = "journal";
// An earlier day's journal as the page last read it from that day's note (its save's
// base), null until read; that day's edits live only in the box, never in storage.
let pastBase = null;
let journalSentDate = null;
const sectionNow = () => (phase() === "dawn" ? "objective" : "journal");
// Set once inbox.js has announced a thread list: fresher than morning.read's `inbox`.
let inboxLive = false;
let lastInbox = null;
// Whether a page holds the Inbox panel, as last drawn: a layout change that places or drops it redraws.
let inboxPlaced = false;
const holdsInbox = () => (window.CockpitLayout?.pages || []).some((p) => p.items.some((it) => it.surface === "inbox"));
// The Mail panel's lists switched on: each a toggle, at least one on. Stacked
// unconditionally, a long waiting list squeezed the mail to nothing; both on,
// they share the height and each scrolls.
let mailTab = ["waiting", "both"].includes(stored(MAIL_TAB_KEY)) ? stored(MAIL_TAB_KEY) : "mail";
const tabOn = (tab, name) => tab === "both" || tab === name;
const JOURNAL_IDLE_MS = 1500;
const JOURNAL_ANSWER_MS = 10000;
// The latest brief.read per part; a part not yet answered is "pending".
const briefs = { dawn: null, dusk: null };
// The texts a button shows in the main text's place, morning or evening: the week review
// (week.py), what in the chats needs the owner (`chats`) and how he chatted today
// (`conduct`, brief.py). Asked for only when their button is pressed, and never kept in
// localStorage: two of them are the owner's private chats. `swap` is the one on screen.
const extras = { week: null, chats: null, conduct: null };
let swap = null;
// The day each text on hand was asked for (null: today), so a late answer for another day
// is dropped.
const extrasFor = { week: null, chats: null, conduct: null };
const SWAPS = {
  week: { label: "Week", title: "A look back at the last work week", waiting: "Looking back at the week…", what: "The week review",
    past: "A look back at that day's work week", side: "reflection" },
  chats: { label: "Needs you", title: "What in yesterday's chats needs you, read by the model on your computers", waiting: "Reading yesterday's chats…", what: "Needs you", none: "Nothing in your chats needs you.",
    past: "What in the chats needed you that morning: the day before and the night, read by the model on your computers", side: "direction" },
  conduct: { label: "How you chatted", title: "How you wrote to people, read by the model on your computers: yesterday's before 17:00, today's after", waiting: "Reading the day's chats…", what: "How you chatted", none: "No chat that day to read.",
    past: "How you wrote to people that day, read by the model on your computers", side: "reflection" },
};
const CHAT_PARTS = ["chats", "conduct"];
// The day on screen when it is an earlier one ("YYYY-MM-DD"), null for today. `viewed`
// is every earlier day opened this load: an answer for one of them that lands after the
// page is back on today is dropped.
let viewDate = null;
const viewed = new Set();
// An answer carries the day it is for; one for a day that is no longer on screen is stale.
const onScreen = (value) => !value.date || (viewDate ? value.date === viewDate : !viewed.has(value.date));
const ask = (type, extra = {}) => send({ type, ...(viewDate ? { date: viewDate } : {}), ...extra });

function stored(key) {
  return window.pronisStore.get(key);
}
function store(key, value) {
  window.pronisStore.set(key, value);
}
function unstore(key) {
  window.pronisStore.remove(key);
}
const today = () => new Date().toDateString();

// The last answer of each read, kept for the same day only: a reload paints it
// at once and the fresh answer replaces it. Mail subjects sit in the profile.
const LAST_KEY = "pronis.morning.last.";
function remember(name, value) {
  // Only today is kept: a past day is read from the gateway each time.
  if (viewDate) return;
  store(LAST_KEY + name, JSON.stringify({ day: today(), value }));
}
function recall(name) {
  try {
    const kept = JSON.parse(stored(LAST_KEY + name));
    return kept && kept.day === today() ? kept.value : null;
  } catch { return null; }
}

// The evening runs from DUSK_HOUR until 04:00.
function clockPhase() {
  const h = new Date().getHours();
  return h >= DUSK_HOUR || h < 4 ? "dusk" : "dawn";
}
function phase() {
  if (viewDate) return "dusk";
  const pinned = stored(PHASE_KEY);
  if (pinned === "dawn" || pinned === "dusk") {
    if (pinned !== clockPhase()) return pinned;
    // The clock caught up: an evening opened at 15:00 must not still be there next morning.
    unstore(PHASE_KEY);
  }
  return clockPhase();
}
// The moon/sun on the clock: the other half of the day, now.
function flipPhase() {
  const next = phase() === "dusk" ? "dawn" : "dusk";
  if (next === clockPhase()) unstore(PHASE_KEY);
  else store(PHASE_KEY, next);
  applyPhase();
}
// The Morning page plays the evening's track once the day is over.
// A playlist picked on the deck (#deck-genre) wins over the page's until set back to Auto.
const GENRE_KEY = "pronis.genre";
const trackFor = (mode) => {
  const picked = stored(GENRE_KEY);
  if (picked && TRACKS[picked]) return picked;
  return mode === "morning" && phase() === "dusk" ? "evening" : mode;
};
const visible = (el) => !!el && (el.checkVisibility ? el.checkVisibility() : el.offsetParent !== null);

// -- music -----------------------------------------------------------------

function newAudio() {
  const a = new Audio();
  a.preload = "none";
  a.addEventListener("ended", () => {
    at = (at + 1) % TRACKS[trackId].length;
    play(0.1);
  });
  return a;
}
let audio = newAudio();

// Inside the window the window plays the music (window/music.py), because a
// right click or Escape swaps this document for the orb's and would end any
// <audio> it owns. The page only asks, and draws what the window reports:
// {playing, src, volume} on each change and {bands} twenty times a second.
// In a plain browser (the checks) the page plays it itself, as below.
const host = window.webkit?.messageHandlers?.pronis;
let hostBands = null;
const tell = (music) => host.postMessage({ music });

window.pronisMusic = (state) => {
  if (state.bands) { hostBands = state.bands; return; }
  playing = !!state.playing;
  if (!playing) hostBands = null;
  // The window moved on to the next track, or another page started one.
  const id = srcs().includes(state.src) ? trackId
    : Object.keys(TRACKS).find((k) => TRACKS[k].some((t) => t.src === state.src));
  if (id) { trackId = id; at = srcs().indexOf(state.src); }
  showTrack();
};

function volume() {
  const v = Number(stored(VOLUME_KEY));
  return Number.isFinite(v) && stored(VOLUME_KEY) !== null ? Math.min(1, Math.max(0, v)) : 1;
}

// The element feeds an analyser (the day line) and then a gain (the volume and
// every fade), so the line keeps drawing the music at any volume. Built on
// the first play: an AudioContext made before a gesture starts suspended.
function ensureGraph() {
  if (graph !== null) return graph || null;
  const Ctx = window.AudioContext || window.webkitAudioContext;
  if (!Ctx) return null;
  const ctx = new Ctx();
  const source = ctx.createMediaElementSource(audio);
  const analyser = ctx.createAnalyser();
  analyser.fftSize = 512;
  analyser.smoothingTimeConstant = 0.82;
  const gain = ctx.createGain();
  gain.gain.value = 0;
  source.connect(analyser).connect(gain).connect(ctx.destination);
  graph = { ctx, analyser, gain, bins: new Uint8Array(analyser.frequencyBinCount) };
  return graph;
}

function fade(to, seconds) {
  if (host) { tell({ volume: to }); return; }
  if (!graph) { audio.volume = to; return; }
  const g = graph.gain.gain;
  const now = graph.ctx.currentTime;
  g.cancelScheduledValues(now);
  g.setValueAtTime(g.value, now);
  g.linearRampToValueAtTime(to, now + seconds);
}

function showTrack() {
  const t = track();
  $("deck-title").textContent = t.title;
  $("deck-artist").textContent = t.artist;
  $("dawn").classList.toggle("playing", playing);
  const head = $("head-music");
  head.classList.toggle("playing", playing);
  head.classList.toggle("speaking", speaking);
  head.title = speaking ? "Stop talking" : `${playing ? "Pause" : "Play"} the music: ${t.title}`;
  head.setAttribute("aria-label",
    speaking ? "Stop talking" : playing ? "Pause the music" : "Play the music");
}

/* The box is talking (compose.js setSpeaking): the music button turns into the stop
   square, the same one the orb shows, so the voice has a stop on every page. */
export function setMusicSpeaking(on) {
  speaking = !!on;
  showTrack();
}

async function play(fadeSeconds = 1.2) {
  if (host) {
    tell({ play: track().src, list: srcs(), volume: volume() });
    playing = true;
    showTrack();
    return;
  }
  const g = ensureGraph();
  const src = new URL(track().src, location.href).href;
  if (audio.src !== src) audio.src = src;
  const gesture = navigator.userActivation?.isActive !== false;
  try {
    if (g) {
      // WebKit can hold a context "interrupted", its resume() never settling,
      // and the element routed through it is then silent. Under a click that
      // is not autoplay policy: give up the spectrum and keep the sound.
      await Promise.race([g.ctx.resume(), new Promise((r) => setTimeout(r, 1500))]);
      if (g.ctx.state !== "running" && gesture) unroute();
    }
    await audio.play();
  } catch (e) {
    // A browser that wants a gesture first: the button asks for the click.
    console.warn("morning: play refused:", e.name, e.message, "context", g ? g.ctx.state : "none");
    $("deck").classList.add("ask");
    return;
  }
  $("deck").classList.remove("ask");
  playing = true;
  fade(volume(), fadeSeconds);
  showTrack();
}

function unroute() {
  console.warn("morning: audio context stuck in", graph.ctx.state, "- playing without the spectrum");
  graph.ctx.close().catch(() => {});
  graph = false;
  const src = audio.src;
  audio.pause();
  audio = newAudio();
  audio.src = src;
}

function pause() {
  if (host) {
    tell({ pause: true });
    playing = false;
    showTrack();
    return;
  }
  playing = false;
  fade(0, 0.35);
  setTimeout(() => { if (!playing) audio.pause(); }, 380);
  showTrack();
}

// The music follows the page: switching to Coding crossfades to its track.
// A page with no track of its own keeps whatever is playing.
function follow(mode) {
  const want = trackFor(mode);
  if (!TRACKS[want] || want === trackId) return;
  // Research and the evening share a playlist: the track playing carries on.
  const same = TRACKS[want] === TRACKS[trackId];
  trackId = want;
  if (same) return;
  at = shuffleStart();
  if (!playing || host) { (playing ? play : showTrack)(); return; }
  fade(0, 0.6);
  setTimeout(() => {
    audio.src = new URL(track().src, location.href).href;
    play(1.5);
  }, 620);
}

// -- the dawn panel ----------------------------------------------------------

function greeting(owner) {
  const h = new Date().getHours();
  const part = h < 5 ? "Still up" : h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening";
  return owner ? `${part}, ${owner}.` : `${part}.`;
}

// Writing the same text still replaces the node and repaints it: once a second, for a minute's change.
function put(id, text) {
  if ($(id).textContent !== text) $(id).textContent = text;
}

function tick() {
  const now = new Date();
  put("dawn-clock", now.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false }));
  put("dawn-date", now.toLocaleDateString([], { weekday: "long", day: "numeric", month: "long" }));
  if (!$("dawn").classList.contains("typing")) put("dawn-hello", greeting(last?.owner));
  if (document.body.dataset.phase !== phase()) applyPhase();
}

function typeGreeting() {
  const el = $("dawn-hello");
  const text = greeting(last?.owner);
  if (reduced) { el.textContent = text; return; }
  $("dawn").classList.add("typing");
  el.textContent = "";
  let i = 0;
  const step = () => {
    el.textContent = text.slice(0, ++i);
    if (i < text.length) setTimeout(step, 34 + Math.random() * 30);
    else $("dawn").classList.remove("typing");
  };
  setTimeout(step, 650);
}

// The wake sequence. Everything it animates is CSS keyed on body.dawn-boot,
// except the day line's sweep (drawn below from `bootAt`) and the typing.
function wake() {
  store(DAWN_KEY, today());
  bootAt = performance.now();
  document.body.classList.remove("dawn-boot");
  void document.body.offsetWidth;
  document.body.classList.add("dawn-boot");
  setTimeout(() => document.body.classList.remove("dawn-boot"), 4200);
  typeGreeting();
  play(4);
}

function maybeWake() {
  if (phase() === "dawn" && stored(DAWN_KEY) !== today() && visible($("dawn"))) wake();
}

// The box reads its note again, so a line typed in Obsidian shows: the note alone,
// never the whole day. On connect whatever page is up (the layout may not have
// shown this one yet), then whenever the page comes on screen.
export function readJournal() {
  if (!viewDate) send?.({ type: "journal.read" });
}

function askJournal() {
  if (visible($("dawn"))) readJournal();
}

// -- the day line --------------------------------------------------------------

// The day under the clock: the hours from 06:00 (earlier when an event starts
// earlier) to midnight, the day's timed events as blocks over it, sunset, and the
// part already gone lit up to now. While music plays its spectrum rises from the
// line. It replaced a ring of bars round the clock (2026-11-24: the owner found it
// overwhelming), keeping the ring's two jobs, the time and the music, and adding
// the shape of the day.
const line = {
  canvas: null, ctx: null, shown: false, w: 0, h: 0, levels: new Float32Array(BARS),
  events: [], sunset: null, colours: null, drawn: "", resized: false,
  // The events as morning.read sent them, in line.events' order, for the hover card;
  // where the last frame put things (draw), for hit-testing the pointer; what it is over.
  items: [], geom: null, hover: null,
  // A clicked block's card stays up, grown with the event's details, until clicked away.
  open: false,
};
const DAY_END = 24 * 60;

// "HH:MM" from morning.read, as minutes since midnight.
const minutes = (hm) => { const [h, m] = String(hm).split(":").map(Number); return h * 60 + m; };

// The theme's own colours, read on a resize or a theme switch, never per frame.
function lineColours() {
  const cs = getComputedStyle(document.documentElement);
  const v = (name) => cs.getPropertyValue(name).trim();
  line.colours = {
    teal: v("--teal"), amber: v("--amber"), violet: v("--violet"),
    line: v("--line"), dim: v("--dim"), ink: v("--ink"), mono: v("--mono"),
  };
}

function sizeLine() {
  const c = line.canvas;
  const box = c.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  line.w = box.width;
  line.h = box.height;
  c.width = Math.max(1, Math.round(box.width * dpr));
  c.height = Math.max(1, Math.round(box.height * dpr));
  line.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  lineColours();
  line.resized = true;
}

// Timed events only: an all-day one has no start (agenda.py) and no place on the line,
// and a suggestion is not on the calendar yet. One ending past midnight stops at the line's end.
function lineEvents(events) {
  line.items = (events || []).filter((e) => !e.suggested && e.start && e.end);
  line.events = line.items
    .map((e) => { const from = minutes(e.start), to = minutes(e.end); return { from, to: to > from ? to : DAY_END }; });
  setHover(null);
  line.resized = true;
}

// -- the day line's hover card: what a block or the sunset arc is, and how far from now

const lineX = (m) => { const g = line.geom; return g.pad + (line.w - 2 * g.pad) * (m - g.start) / (DAY_END - g.start); };
const hhmm = (m) => `${String(Math.floor(m / 60) % 24).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;
const span = (mins) => {
  const h = Math.floor(mins / 60), m = mins % 60;
  return h && m ? `${h} h ${m} min` : h ? `${h} h` : `${m} min`;
};

// What the pointer is over: an event block (its index), the sunset arc ("sunset"), or null.
function lineHit(px, py) {
  const g = line.geom;
  if (!g || py < g.base - 16 || py > g.base + 6) return null;
  // The last block drawn is on top, so it wins where two overlap.
  for (let i = line.events.length - 1; i >= 0; i--) {
    const e = line.events[i];
    const x0 = lineX(e.from), x1 = Math.max(x0 + 6, lineX(e.to));
    if (px >= x0 - 3 && px <= x1 + 3) return i;
  }
  if (line.sunset !== null && Math.abs(px - lineX(line.sunset)) <= 8) return "sunset";
  return null;
}

// "in 2 h 10 min", "now, 20 min left", "ended 1 h ago": an earlier day has no now.
function fromNow(from, to) {
  if (viewDate) return "";
  const d = new Date(), now = d.getHours() * 60 + d.getMinutes();
  if (now < from) return `in ${span(from - now)}`;
  if (to !== null && now < to) return `now, ${span(to - now)} left`;
  return `${to === null ? "" : "ended "}${span(now - (to ?? from))} ago`;
}

function setHover(hit, open = false) {
  open = open && typeof hit === "number";
  if (hit === line.hover && open === line.open) return;
  line.hover = hit;
  line.open = open;
  line.resized = true;
  const card = $("day-card");
  if (!card) return;
  card.classList.toggle("open", open);
  line.canvas.style.cursor = typeof hit === "number" ? "pointer" : "";
  if (hit === null) { card.hidden = true; return; }
  const rows = [];
  let at;
  if (hit === "sunset") {
    rows.push(["day-card-title", "Sunset"], ["day-card-when", hhmm(line.sunset)], ["day-card-rel", fromNow(line.sunset, null)]);
    at = lineX(line.sunset);
  } else {
    const e = line.items[hit], { from, to } = line.events[hit];
    const where = e.place || (e.online ? "Online" : "");
    rows.push(["day-card-title", e.title || "(no title)"],
      ["day-card-when", `${e.start}–${e.end} · ${span(to - from)}`],
      ["day-card-where", where], ["day-card-rel", fromNow(from, to)]);
    at = (lineX(from) + Math.max(lineX(from) + 6, lineX(to))) / 2;
  }
  card.replaceChildren(...rows.filter(([, t]) => t).map(([cls, t]) => node("span", cls, t)));
  if (open) card.append(cardDetails(line.items[hit], card.querySelector(".day-card-where")));
  card.hidden = false;
  // Over the block, centred on it, kept inside the stage; the caret still points at the block.
  const stage = card.parentElement.getBoundingClientRect(), box = line.canvas.getBoundingClientRect();
  const cx = box.left - stage.left + at, w = card.offsetWidth;
  const left = Math.min(Math.max(cx - w / 2, 4), stage.width - w - 4);
  card.style.left = `${left}px`;
  // A glance sits above the block. An open card takes the roomier side of the line inside
  // what clips it (the panel's body), and past that its details scroll instead.
  const lineY = box.top + line.geom.base, clip = card.closest(".panel-body, .dawn").getBoundingClientRect();
  const above = lineY - 18 - clip.top - 8, below = clip.bottom - (lineY + 10) - 8;
  const down = open && below > above;
  card.classList.toggle("below", down);
  const more = card.querySelector(".day-card-more"), room = down ? below : above;
  if (more && card.offsetHeight > room) more.style.maxHeight = `${Math.max(48, more.offsetHeight - (card.offsetHeight - room))}px`;
  card.style.top = `${down ? lineY - stage.top + 10 : lineY - stage.top - 18 - card.offsetHeight}px`;
  card.style.setProperty("--caret", `${cx - left}px`);
}

// What an open card adds under the times: the calendar, the labelled facts the reader
// shows, the answer, and the description. All of it comes off the network: text nodes only.
function cardDetails(e, whereRow) {
  const d = e.details || {}, more = node("div", "day-card-more");
  const fact = (label, value) => {
    const p = node("p", "day-card-fact");
    p.append(node("span", "day-card-label", label), value);
    more.append(p);
  };
  if (d.calendar) fact("Calendar", d.calendar);
  // The where row already names the place.
  for (const [label, value] of eventFacts(d)) if (!(label === "Where" && whereRow)) fact(label, value);
  if (d.response) more.append(node("p", `day-card-answer ${d.response}`, answer(d.response)));
  if (d.description) more.append(node("p", "day-card-desc", d.description));
  if (!more.children.length) more.append(node("p", "day-card-fact", "No more details."));
  return more;
}

function hoverLine(ev) {
  const r = line.canvas.getBoundingClientRect();
  setHover(lineHit(ev.clientX - r.left, ev.clientY - r.top));
}

// What the line was handed, for the checks (selftest.py).
export const dayLineState = () => ({ events: line.events, sunset: line.sunset, playing, geom: line.geom, w: line.w });

const ease = (t) => 1 - Math.pow(1 - Math.min(1, Math.max(0, t)), 3);

// A text field with the focus freezes the line, music or not: a canvas frame costs
// WebKitGTK's main thread far more than a keystroke's (2026-10-22: the journal's input
// lag went from ~200 ms to ~11 ms), and the keys queue behind it. The volume slider
// is an input too, and the spectrum keeps moving while it is dragged. Edit mode freezes
// it too: dragging and resizing panels repaints the page, and the line's frames queue
// ahead of the pointer's.
const typing = () => document.activeElement?.matches(
  "textarea, [contenteditable], input:not([type=range], [type=checkbox], [type=radio], [type=button], [type=submit])",
) ?? false;

// A scroll freezes it as well, the page's or any panel's: without compositing each
// scrolled frame repaints the scroller on the CPU, and the line's frames queued ahead
// of the wheel's, so Home scrolled unevenly.
const SCROLL_HOLD_MS = 250;
let scrolledAt = -Infinity;
document.addEventListener("scroll", () => { scrolledAt = performance.now(); }, { capture: true, passive: true });

// At rest the line changes once a minute, so it is drawn once a minute: under
// XWayland every presented frame copies the whole window (CLAUDE.md). Music and the
// wake sweep draw every frame. A resize clears the canvas, so it gets one frame even
// while frozen.
function draw(now) {
  requestAnimationFrame(draw);
  if (!line.ctx || !line.shown || document.hidden) return;
  if (!line.resized && (typing() || document.body.dataset.edit
      || now - scrolledAt < SCROLL_HOLD_MS)) return;
  const sweeping = bootAt && now - bootAt < 1400;
  // What a still frame shows: the minute, the half of the day, whether music plays.
  const drawn = `${Math.floor(Date.now() / 60000)} ${document.body.dataset.phase} ${playing}`;
  if (!playing && !sweeping && !line.resized && drawn === line.drawn) return;
  line.resized = false;
  line.drawn = drawn;
  const { ctx, w, h, levels, colours: k } = line;
  const pad = 14;
  const start = Math.min(6 * 60, ...line.events.map((e) => e.from));
  const x = (m) => pad + (w - 2 * pad) * (m - start) / (DAY_END - start);
  const base = Math.round(h * 0.55) + 0.5;
  line.geom = { pad, start, base };
  const sweep = reduced || !bootAt ? 1 : ease((now - bootAt) / 1400);
  const warm = document.body.dataset.phase === "dusk" ? k.violet : k.amber;
  const clock = new Date();
  // An earlier day on screen is gone whole and has no now.
  const nowMin = viewDate ? null : clock.getHours() * 60 + clock.getMinutes();
  const gone = nowMin === null ? DAY_END : Math.max(start, nowMin);
  ctx.clearRect(0, 0, w, h);
  ctx.save();
  ctx.beginPath();
  ctx.rect(0, 0, pad + (w - 2 * pad) * sweep, h);
  ctx.clip();

  // Music: the low two thirds of the spectrum, rising from the line across the day.
  const bins = !playing ? null : host ? hostBands : graph && graph.bins;
  if (bins && !host) graph.analyser.getByteFrequencyData(bins);
  const scale = host ? 1 : 255;
  for (let i = 0; i < BARS; i++) {
    levels[i] = bins
      ? levels[i] + (bins[Math.floor(Math.pow(i / BARS, 1.6) * bins.length * 0.66)] / scale - levels[i]) * 0.25
      : 0;
  }
  if (bins) {
    const step = (w - 2 * pad) / BARS;
    ctx.fillStyle = `rgba(${k.teal}, .22)`;
    for (let i = 0; i < BARS; i++) {
      const bar = levels[i] * (base - 4);
      ctx.fillRect(pad + i * step + step * 0.2, base - bar, step * 0.6, bar);
    }
  }

  // The hours: a tick each, a label every three.
  ctx.font = `10px ${k.mono}`;
  ctx.textAlign = "center";
  ctx.textBaseline = "top";
  ctx.lineWidth = 1;
  for (let hour = Math.ceil(start / 60); hour <= 24; hour++) {
    const hx = Math.round(x(hour * 60)) + 0.5;
    const major = hour % 3 === 0;
    ctx.strokeStyle = major ? k.dim : k.line;
    ctx.beginPath();
    ctx.moveTo(hx, base);
    ctx.lineTo(hx, base + (major ? 6 : 3));
    ctx.stroke();
    if (major && hour < 24) {
      ctx.fillStyle = k.dim;
      ctx.fillText(String(hour).padStart(2, "0"), hx, base + 9);
    }
  }

  // The line: the part of the day gone, lit; what is left, quiet.
  ctx.lineWidth = 2;
  ctx.strokeStyle = `rgba(${k.teal}, .75)`;
  ctx.beginPath();
  ctx.moveTo(pad, base);
  ctx.lineTo(x(gone), base);
  ctx.stroke();
  ctx.strokeStyle = k.line;
  ctx.beginPath();
  ctx.moveTo(x(gone), base);
  ctx.lineTo(w - pad, base);
  ctx.stroke();

  // shortcut: overlapping events draw over each other; give them lanes if a day often has them.
  ctx.lineWidth = 1;
  line.events.forEach((e, i) => {
    const x0 = Math.round(x(e.from)) + 0.5;
    const x1 = Math.max(x0 + 6, Math.round(x(e.to)) + 0.5);
    const past = e.to <= gone;
    // The hovered block stands taller and glows, under its card.
    const lift = line.hover === i ? 4 : 0;
    ctx.save();
    if (lift) { ctx.shadowColor = `rgba(${k.teal}, .8)`; ctx.shadowBlur = 12; }
    // Standing on the line, so a block reads as time taken out of it.
    ctx.fillStyle = `rgba(${k.teal}, ${lift ? 0.6 : past ? 0.16 : 0.38})`;
    ctx.strokeStyle = `rgba(${k.teal}, ${lift ? 1 : past ? 0.35 : 0.9})`;
    ctx.fillRect(x0, base - 11 - lift, x1 - x0, 10 + lift);
    ctx.strokeRect(x0, base - 11 - lift, x1 - x0, 10 + lift);
    ctx.restore();
  });

  // Sunset: a half sun on the line.
  if (line.sunset !== null) {
    ctx.strokeStyle = `rgba(${warm}, .9)`;
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    if (line.hover === "sunset") { ctx.shadowColor = `rgba(${warm}, .9)`; ctx.shadowBlur = 10; }
    ctx.arc(x(line.sunset), base - 1, line.hover === "sunset" ? 7 : 5, Math.PI, 0);
    ctx.stroke();
    ctx.shadowBlur = 0;
  }

  // Now: a bright tick through the line.
  if (nowMin !== null && nowMin >= start) {
    const nx = Math.round(x(nowMin)) + 0.5;
    ctx.strokeStyle = k.ink;
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(nx, base - 9);
    ctx.lineTo(nx, base + 5);
    ctx.stroke();
  }
  ctx.restore();
}

// -- mail ------------------------------------------------------------------

// "Since last night" is since 18:00 yesterday until the evening, then since
// 06:00 today: a morning glance and an evening one both mean the right thing.
function overnightCutoff(now = new Date()) {
  const cut = new Date(now);
  if (now.getHours() < 18) { cut.setDate(cut.getDate() - 1); cut.setHours(18, 0, 0, 0); }
  else cut.setHours(6, 0, 0, 0);
  return cut;
}

function when(iso) {
  const d = new Date(iso);
  if (!iso || Number.isNaN(d.getTime())) return "";
  const now = new Date();
  const hm = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
  if (d.toDateString() === now.toDateString()) return hm;
  const y = new Date(now);
  y.setDate(y.getDate() - 1);
  if (d.toDateString() === y.toDateString()) return `yesterday ${hm}`;
  if (now - d < 6 * 86400000) return d.toLocaleDateString([], { weekday: "short" });
  return d.toLocaleDateString([], { day: "numeric", month: "short" });
}

function ago(ms) {
  const m = Math.round(ms / 60000);
  if (m < 90) return `${m} min ago`;
  const h = Math.round(m / 60);
  return h < 36 ? `${h} hours ago` : `${Math.round(h / 24)} days ago`;
}

// The night's mail in one line, at the head of the mail panel's note; the list
// itself and the note's other lines say why when no inbox can be read.
function mailSummary(mail) {
  const offline = (mail?.accounts || []).filter((a) => a.offline);
  if (!offline.length) return "";
  const cut = overnightCutoff();
  const fresh = offline.flatMap((a) => a.messages.map((m) => ({ ...m, account: a.name })))
    .filter((m) => m.date && new Date(m.date) >= cut);
  const inboxes = new Set(fresh.map((m) => m.account)).size;
  // The heading's "fetched … ago" already says how old Thunderbird's copy is.
  return !fresh.length
    ? "Nothing new in the mail since last night."
    : `${fresh.length} new since last night${inboxes > 1 ? `, across ${inboxes} inboxes` : ""}`
      + `${fresh.some((m) => m.read) ? `, ${fresh.filter((m) => !m.read).length} still unread` : ""}.`;
}

function renderMail(mail) {
  const list = $("mail-list");
  const offline = (mail?.accounts || []).filter((a) => a.offline);
  const elsewhere = (mail?.accounts || []).filter((a) => !a.offline && a.source !== "engine");
  const refused = (mail?.accounts || []).filter((a) => !a.offline && a.source === "engine");
  const domain = (name) => name.split("@").pop();
  const rows = offline
    .flatMap((a) => a.messages.map((m) => ({ ...m, account: a.name })))
    .sort((x, y) => (Date.parse(y.date) || 0) - (Date.parse(x.date) || 0))
    .slice(0, MAIL_ROWS);
  const cut = overnightCutoff();
  const key = (m) => `${m.date}|${m.from}|${m.subject}`;
  // A read mail is never Important: its place goes to the next pick, not to a dimmed row.
  const top = shownImportant(new Set([...rows, ...importantRows, ...nearRows].filter((m) => m.read).map(key)));
  // A pick older than the newest rows (a deep run found it) is shown all the same.
  const listed = new Set(rows.map(key));
  const picked = new Set(top);
  const extra = grouped ? [...importantRows, ...nearRows] : importantRows;
  rows.push(...extra.filter((p) => !listed.has(key(p)) && picked.has(key(p))));
  const near = new Set(nearRows.map(key));
  // The job's picks first, in its order, unless opened since; then, within "since last night" and
  // "earlier", unread before read, then by personal (a person writing to you 2, a
  // group thread 1, a list or robot 0) plus one if urgent: an urgent letter, then a
  // letter or an urgent thread.
  // Grouped, a sender's picks sit together at the place of their best one.
  const firstOf = new Map();
  top.forEach((k, i) => { if (!firstOf.has(sender(k))) firstOf.set(sender(k), i); });
  const rank = (m) => {
    const i = m.read ? -1 : top.indexOf(key(m));
    return i < 0 ? Infinity : grouped ? firstOf.get(sender(key(m))) * (top.length + 1) + i : i;
  };
  const fresh = (m) => (m.date && new Date(m.date) >= cut ? 0 : 1);
  const weight = (m) => (m.personal ?? 1) + (m.urgent ? 1 : 0);
  rows.sort((x, y) => (rank(x) === rank(y) ? 0 : rank(x) - rank(y))
    || fresh(x) - fresh(y) || Number(!!x.read) - Number(!!y.read) || weight(y) - weight(x));
  const items = [];
  let section = null;
  let person = null;
  rows.forEach((m, i) => {
    const isNew = m.date && new Date(m.date) >= cut;
    const label = rank(m) < Infinity ? "Important" : isNew ? "Since last night" : "Earlier";
    if (label !== section) {
      section = label;
      const head = node("li", "mail-section", label);
      if (label === "Important") head.append(groupToggle());
      items.push(head);
    }
    const inGroup = grouped && label === "Important";
    if (inGroup && sender(key(m)) !== person) {
      person = sender(key(m));
      const count = top.filter((k) => sender(k) === person).length;
      const who = node("li", "mail-person");
      who.append(node("b", "mail-from", m.from || "(no sender)"),
        node("span", "mail-count", count > 1 ? `${count} mails` : ""));
      const name = person;
      who.tabIndex = 0;
      who.setAttribute("role", "button");
      who.setAttribute("aria-expanded", String(!folded.has(name)));
      who.title = folded.has(name) ? "Show these mails" : "Fold these mails away";
      const fold = () => {
        if (!folded.delete(name)) folded.add(name);
        store(MAIL_FOLD_KEY, JSON.stringify([...folded]));
        if (last) renderMail(last.mail);
      };
      who.onclick = fold;
      who.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); fold(); } };
      items.push(who);
    }
    if (inGroup && folded.has(person)) return;
    const li = node("li", `mail-row${isNew ? " new" : ""}${m.read ? " read" : ""}`
      + `${inGroup ? " in-group" : ""}${inGroup && near.has(key(m)) ? " near" : ""}`);
    li.style.setProperty("--i", String(i));
    const acct = node("span", "mail-acct", domain(m.account));
    acct.title = m.account;
    if (inGroup) {
      // The sender is the group's heading: each mail is its subject, when and inbox.
      const line = node("div", "mail-top");
      line.append(node("span", "mail-subject", m.subject || "(no subject)"), node("time", "mail-when", when(m.date)), acct);
      li.append(line);
    } else {
      const top = node("div", "mail-top");
      top.append(node("b", "mail-from", m.from || "(no sender)"), node("time", "mail-when", when(m.date)));
      const bottom = node("div", "mail-bottom");
      bottom.append(node("span", "mail-subject", m.subject || "(no subject)"), acct);
      li.append(top, bottom);
    }
    if (label === "Important") li.append(doneButton(key(m)));
    // Hovering a row shows the start of its text (tip.js), so a glance needs no opening.
    if (m.body) li.title = mailPeek(m.body);
    li.tabIndex = 0;
    li.setAttribute("role", "button");
    li.onclick = () => openMail(m, li);
    li.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openMail(m, li); } };
    items.push(li);
  });
  if (!items.length) {
    items.push(node("li", "empty", mail?.error
      ? "Mail could not be read."
      : offline.length
      ? "Nothing in the inboxes."
      : mail?.profile
        ? "Nothing in the inboxes Thunderbird keeps offline."
        : "No mail account yet: add one below."));
  }
  list.replaceChildren(...items);

  const newest = Math.max(0, ...offline.map((a) => Date.parse(a.synced) || 0));
  $("mail-synced").textContent = rating ? "rating now…" : newest ? `fetched ${ago(Date.now() - newest)}` : "";
  $("mail-note").textContent = [
    mailSummary(mail),
    mail?.error ? `Could not read the mail: ${mail.error}` : "",
    refused.length
      ? `${refused.map((a) => a.name).join(", ")} refused the login: add ${refused.length > 1 ? "them" : "it"} `
        + "again below with a new app password."
      : "",
    mail?.engine_error ? `The engine's mail accounts could not be read (${mail.engine_error}).` : "",
    elsewhere.length
      ? `${elsewhere.length} more ${elsewhere.length > 1 ? "accounts are" : "account is"} not kept offline `
        + `(${elsewhere.map((a) => domain(a.name)).join(", ")}). Add ${elsewhere.length > 1 ? "them" : "it"} below, `
        + "or in Thunderbird turn on \"Keep messages for this account on this computer\" under each "
        + "account's Synchronization & Storage."
      : "",
  ].filter(Boolean).join(" ");
}

// The hover text of a mail row: its first MAIL_PEEK characters, blank lines and runs of
// spaces folded, so the tip stays a dozen lines however long the mail is.
const MAIL_PEEK = 480;
const mailPeek = (body) => {
  const text = body.replace(/[ \t]+/g, " ").replace(/\s*\n\s*/g, "\n").trim();
  return text.length > MAIL_PEEK ? `${text.slice(0, MAIL_PEEK).trimEnd()}…` : text;
};

// A pick's key, as mail.ranked's keys are built (mail_rank.key).
const pickKey = (m) => `${m.date}|${m.from}|${m.subject}`;

// A pick's sender, read off its key (`date|from|subject`; a date holds no "|").
const sender = (k) => k.slice(k.indexOf("|") + 1).split("|")[0];

// The Important keys on screen, best first: IMPORTANT_ROWS mails, or grouped, every pick
// of the first IMPORTANT_ROWS senders, then near mail filling the senders left free (a
// near mail from a sender already listed joins them).
function shownImportant(read = new Set()) {
  if (!grouped) return important.filter((k) => !read.has(k)).slice(0, IMPORTANT_ROWS);
  const people = new Set();
  return [...important, ...nearRows.map(pickKey)].filter((k) => !read.has(k)).filter((k) => {
    if (!people.has(sender(k)) && people.size >= IMPORTANT_ROWS) return false;
    people.add(sender(k));
    return true;
  });
}

// The heading's ↻: the rating job now, as the Background panel's Run now does (jobs.start),
// then mail.rank every 15 s until its `at` moves, for 15 minutes at most.
// shortcut: a refused start (the job removed) is told in the Background panel only; here
// the heading says "rating now…" until the 15 minutes pass.
const RATING_POLL_MS = 15000;
const RATING_MAX_MS = 15 * 60 * 1000;
let rating = null;
let rankedAt = null;

function refreshMail() {
  if (rating || !send || !send({ type: "jobs.start", job: "morning-brief" })) return;
  const until = Date.now() + RATING_MAX_MS;
  rating = { at: rankedAt, timer: setInterval(() => {
    if (Date.now() > until) rated();
    else send({ type: "mail.rank" });
  }, RATING_POLL_MS) };
  showRating();
}

function rated() {
  clearInterval(rating.timer);
  rating = null;
  showRating();
}

function showRating() {
  const b = $("mail-refresh");
  b.disabled = Boolean(rating);
  b.title = rating ? "Rating the unread mail…" : "Rate the unread mail now";
  if (last) renderMail(last.mail);
}

// A pick taken off the list by its done button: gone at once, the next one in.
function dropPick(k) {
  important = important.filter((x) => x !== k);
  importantRows = importantRows.filter((p) => pickKey(p) !== k);
  nearRows = nearRows.filter((p) => pickKey(p) !== k);
  if (last) renderMail(last.mail);
}

// The done button at the right of an Important row: the mail leaves the list for good, is
// marked read on its server when it has one, and the press is logged for tuning the rating.
// shortcut: a refused mail.dismiss shows nothing; the pick comes back on the next mail.rank.
function doneButton(k) {
  const b = node("button", "mail-done", "✓");
  b.type = "button";
  b.title = "Mark read: off the Important list";
  b.setAttribute("aria-label", "Mark read and take it off the Important list");
  b.onclick = (e) => {
    e.stopPropagation();
    if (send && send({ type: "mail.dismiss", key: k, how: "button" })) dropPick(k);
  };
  b.onkeydown = (e) => e.stopPropagation();
  return b;
}

// The Important heading's switch between one row per mail and mails grouped by sender.
// Its words are drawn from `data-label` by CSS, so the heading's text stays "Important".
function groupToggle() {
  const b = node("button", "mail-group-toggle");
  b.type = "button";
  b.dataset.label = grouped ? "by person" : "by mail";
  b.setAttribute("aria-label", grouped ? "Grouped by person: show one row per mail" : "One row per mail: group by person");
  b.setAttribute("aria-pressed", String(grouped));
  b.title = grouped ? "Show one row per mail" : "Group the important mail by person";
  b.onclick = () => {
    grouped = !grouped;
    store(MAIL_GROUP_KEY, grouped ? "1" : "0");
    if (last) renderMail(last.mail);
  };
  return b;
}

/* "Waiting on you": the Inbox's threads nobody has answered yet, one line each
   (app · who · how long · the last message), a toggle beside the mail. morning.read
   carries them as `inbox`; inbox.js re-announces them on every change (pronis:inbox)
   so the list never waits for this page's own refresh. A click opens the
   thread in the Inbox panel, on whichever page holds it. Strangers' text:
   textContent only. Nothing waiting draws nothing, and neither does a layout
   with no Inbox panel: its rows would open nothing. */
function renderWaiting(inbox) {
  lastInbox = inbox;
  const list = $("waiting-list");
  const threads = inbox?.threads || [];
  inboxPlaced = holdsInbox();
  const waiting = inboxPlaced && inbox?.waiting > 0 && threads.length;
  $("mail-tabs").querySelector('[data-tab="waiting"]').textContent =
    waiting ? `Waiting on you · ${inbox.waiting}` : "Waiting on you";
  if (!waiting) { list.replaceChildren(); showMailTab(); return; }
  const more = inbox.waiting - threads.length;
  const items = [];
  threads.forEach((t, i) => {
    const li = node("li", "mail-row new waiting-row");
    li.style.setProperty("--i", String(i));
    const top = node("div", "mail-top");
    const since = Number.isFinite(t.since) ? ago(Date.now() - t.since * 1000) : "";
    top.append(node("span", "mail-acct waiting-app", t.app), node("b", "mail-from", t.who),
      node("time", "mail-when", since));
    const bottom = node("div", "mail-bottom");
    bottom.append(node("span", "mail-subject", t.preview || ""));
    li.append(top, bottom);
    li.tabIndex = 0;
    li.setAttribute("role", "button");
    li.title = "Open it in the Inbox";
    const go = () => document.dispatchEvent(new CustomEvent("pronis:inbox-focus", { detail: { id: t.id } }));
    li.onclick = go;
    li.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(); } };
    items.push(li);
  });
  if (more > 0) items.push(node("li", "mail-note", `and ${more} more in the Inbox`));
  list.replaceChildren(...items);
  showMailTab();
}

// The toggles appear only while something waits; in the evening the day list
// replaces the mail, so only the waiting toggle stays.
function showMailTab() {
  const dusk = document.body.dataset.phase === "dusk";
  const waiting = $("waiting-list").childElementCount > 0;
  const tab = waiting ? mailTab : "mail";
  $("mail-tabs").hidden = !waiting;
  $("mail-tabs").querySelector('[data-tab="mail"]').hidden = dusk;
  $("waiting-list").hidden = !waiting || !tabOn(tab, "waiting");
  $("mail-list").hidden = dusk || !tabOn(tab, "mail");
  for (const b of $("mail-tabs").children) {
    b.classList.toggle("on", tabOn(tab, b.dataset.tab));
    b.setAttribute("aria-pressed", String(tabOn(tab, b.dataset.tab)));
  }
}

// One toggle flipped; switching off the only list on is refused, so the morning panel never
// empties (in the evening the day list is always there).
function toggleMailTab(name) {
  const other = name === "mail" ? "waiting" : "mail";
  const on = { [name]: !tabOn(mailTab, name), [other]: tabOn(mailTab, other) };
  if (!on.mail && !on.waiting) return;
  mailTab = on.mail && on.waiting ? "both" : on.mail ? "mail" : "waiting";
  store(MAIL_TAB_KEY, mailTab);
  showMailTab();
}

// shortcut: a refused mark shows nothing; the row turns unread again on the next
// refresh. Answer mail.marked in app.js if that ever needs saying.
function openMail(m, li) {
  const picked = [...important, ...nearRows.map(pickKey)].includes(pickKey(m));
  // An Important mail opened here is only looked at: it stays until its done button (owner, 2026-11-29).
  if (!picked && !m.read && m.mark && send && send({ type: "mail.seen", ...m.mark })) {
    m.read = true;
    li.classList.add("read");
  }
  const d = new Date(m.date);
  const sent = Number.isNaN(d.getTime()) ? "" : d.toLocaleString();
  const host = openReader(m.subject || "(no subject)",
    [m.from || "(no sender)", m.account, sent].filter(Boolean).join(" · "));
  host.append(node("p", m.body ? "md-p" : "empty", m.body || "This message has no text to show."));
}

// One line under the date; absent when PRONIS_WEATHER_LAT/LON are unset or
// Open-Meteo did not answer.
function renderWeather(w) {
  const el = $("dawn-weather");
  el.hidden = !w;
  line.sunset = w?.sunset ? minutes(w.sunset) : null;
  line.resized = true;
  if (w) el.textContent = `${w.temp}° ${w.sky}, ${w.low}–${w.high}°`
    + (w.rain >= 30 ? `, rain ${w.rain}%` : "");
}

// Today's events, then the dated tasks whose day has come, in the mail rows'
// shape: the title where the sender is, the time where the date is.
function renderAgenda(today) {
  const items = [];
  const row = (title, right, cls = "", open = null, pending = false) => {
    const li = node("li", `mail-row${cls}`);
    if (open) pressable(li, open);
    li.style.setProperty("--i", String(items.length));
    const top = node("div", "mail-top");
    top.append(node("b", "mail-from", pending ? `${title} (?)` : title), node("span", "mail-when", right));
    li.append(top);
    items.push(li);
  };
  const events = today?.events || [];
  const tasks = today?.tasks || [];
  lineEvents(events);
  for (const e of events) {
    const when = e.all_day ? "all day" : `${e.start}–${e.end}`;
    row(e.title, when, e.suggested ? " suggested" : "",
      e.suggested ? null : () => openEvent(e, when), e.details?.response === "needs-action");
  }
  if (tasks.length) items.push(node("li", "mail-section", "Due"));
  for (const t of tasks) row(t.text, t.overdue ? `since ${t.due.slice(5)}` : "today", t.overdue ? " new" : "");
  if (today?.error) items.unshift(node("li", "mail-note", `Could not read the calendar: ${today.error}`));
  if (!items.length) items.push(node("li", "empty", viewDate ? "Nothing on the calendar that day." : "Nothing on the calendar and nothing due today."));
  $("agenda-list").replaceChildren(...items);
  renderCalendars(today?.calendars, last?.mail);
}

// -- suggestions and links -------------------------------------------------------

const SHORT_DAY = { weekday: "short", day: "numeric", month: "short" };

function shortDay(iso) {
  return new Date(`${iso}T12:00:00`).toLocaleDateString(undefined, SHORT_DAY);
}

// The store and PRONIS_MORNING_LINKS are checked server side; a page still never
// draws a scheme it would not let leave the window.
function link(href, text, cls) {
  const a = node("a", cls, text);
  if (!/^(https?|obsidian):\/\//i.test(String(href))) return a;
  a.href = href;
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  return a;
}

// Suggested events, apart from the calendar: each answered here, and an accepted
// one joins the agenda on its day (prospects.py). Model text goes in as text only.
function renderProspects(value) {
  const list = $("suggest-list");
  const items = [];
  if (value?.error) items.push(node("li", "mail-note", value.error));
  const pending = value?.pending || [];
  const accepted = value?.accepted || [];
  if (pending.length) items.push(node("li", "mail-section", "Suggested"));
  for (const e of pending) {
    const li = node("li", "mail-row suggest");
    li.dataset.id = e.id;
    const top = node("div", "mail-top");
    top.append(link(e.url, e.title, "mail-from suggest-title"),
      node("span", "mail-when", `${shortDay(e.date)}${e.start ? ` ${e.start}` : ""}`));
    const bottom = node("div", "mail-bottom");
    const facts = [e.where, e.cost, e.deadline && `book by ${e.deadline}`,
      e.clash && `clashes with ${e.clash}`].filter(Boolean).join(" · ");
    bottom.append(node("span", "mail-subject", facts || e.category || ""),
      node("span", "suggest-score", `${e.score ?? "?"}/10`));
    const why = node("p", "suggest-why", e.why || "");
    const yes = node("button", "suggest-yes", "✓");
    yes.type = "button";
    yes.title = "Accept: put it on the agenda";
    yes.onclick = () => send({ type: "prospects.answer", id: e.id, status: "accepted" });
    const no = node("button", "suggest-no", "✗");
    no.type = "button";
    no.title = "Refuse: never suggest it again";
    no.onclick = () => send({ type: "prospects.answer", id: e.id, status: "refused" });
    const answer = node("div", "suggest-answer");
    answer.append(yes, no);
    li.append(top, bottom, why, answer);
    items.push(li);
  }
  if (accepted.length) items.push(node("li", "mail-section", "Coming up"));
  for (const e of accepted) {
    const li = node("li", "mail-row suggest accepted");
    li.dataset.id = e.id;
    const top = node("div", "mail-top");
    top.append(link(e.url, e.title, "mail-from suggest-title"),
      node("span", "mail-when", `${shortDay(e.date)}${e.start ? ` ${e.start}` : ""}`));
    const undo = node("button", "suggest-undo", "↶");
    undo.type = "button";
    undo.title = "Take the answer back";
    undo.onclick = () => send({ type: "prospects.answer", id: e.id, status: "pending" });
    top.append(undo);
    li.append(top);
    items.push(li);
  }
  list.replaceChildren(...items);
  list.hidden = !items.length || document.body.dataset.phase === "dusk";
}

function prospectsRead(value) {
  if (value.error) {
    console.warn("morning: answer not kept:", value.error);
    return;
  }
  if (last) last.prospects = value;
  renderProspects(value);
}

// A link naming a library tab opens the cockpit's library there (app.js).
function libraryLink(l) {
  const a = node("a", "dawn-link", l.label);
  a.href = "#";
  a.onclick = (e) => {
    e.preventDefault();
    document.dispatchEvent(new CustomEvent("pronis:library-tab", { detail: l.library }));
  };
  return a;
}

// A link naming a library file (`doc`) opens that file in the reader, where it saves (library.js).
function docLink(l) {
  const a = node("a", "dawn-link", l.label);
  a.href = "#";
  if (l.title) a.title = l.title;
  a.onclick = (e) => {
    e.preventDefault();
    document.dispatchEvent(new CustomEvent("pronis:library", { detail: { id: l.doc, title: l.label } }));
  };
  return a;
}

// An addon's own links (seam.js), each opening what the addon put in the cockpit.
function extraLink(l) {
  const a = node("a", "dawn-link", l.label);
  a.href = "#";
  if (l.title) a.title = l.title;
  a.onclick = (e) => {
    e.preventDefault();
    l.onClick();
  };
  return a;
}

let shownLinks = [];
document.addEventListener("pronis:links", () => renderLinks(shownLinks));
// A drawer tab an addon added widens the handles' column, which the ring is sized around.

function renderLinks(links) {
  shownLinks = links;
  const nav = $("dawn-links");
  const row = (links || []).map((l) => l.doc ? docLink(l)
    : l.library ? libraryLink(l) : link(l.href, l.label, "dawn-link"));
  // Beside Instructions (the notes steering the jobs) when that link is there, else first.
  const at = (links || []).findIndex((l) => l.library === "instructions") + 1;
  row.splice(at, 0, ...seam.links.list().map(extraLink));
  nav.replaceChildren(...row);
  nav.hidden = !nav.childElementCount;
}

// -- the evening ---------------------------------------------------------------

function applyPhase() {
  const p = phase();
  document.body.dataset.phase = p;
  const dusk = p === "dusk";
  // A past day is always its evening, so there is nothing to turn.
  const flip = $("phase-flip");
  flip.hidden = !!viewDate;
  flip.title = dusk ? "Back to the morning" : "Turn to the evening review";
  flip.setAttribute("aria-label", flip.title);
  if (sectionNow() !== boxSection) {
    // 17:00 turned the box over: what it held goes to its own section first.
    saveJournal();
    boxSection = sectionNow();
    journalConflict = false;
    $("journal-status").textContent = "";
    if (!viewDate) $("journal-entry").value = boxText();
  }
  showMailTab();
  $("day-list").hidden = !dusk;
  $("mail-note").hidden = dusk;
  // Thunderbird's fetch time says nothing about the day's list.
  $("mail-synced").hidden = dusk;
  // The heading's own text node: edit.js appends its buttons into the same h2.
  const h2 = document.querySelector('[data-surface="mail"] h2');
  const label = [...(h2.querySelector(":scope > .h2-title") || h2).childNodes].find((n) => n.nodeType === Node.TEXT_NODE);
  if (label) label.textContent = dusk ? "The day " : "Mail ";
  $("direction").hidden = dusk;
  $("reflection").hidden = !dusk;
  const agenda = document.querySelector('[data-surface="agenda"] h2');
  const agendaLabel = [...(agenda.querySelector(":scope > .h2-title") || agenda).childNodes].find((n) => n.nodeType === Node.TEXT_NODE);
  if (agendaLabel) agendaLabel.textContent = dusk ? "Memory today " : "Agenda ";
  $("agenda-list").hidden = dusk && !viewDate;
  if (agendaLabel && viewDate) agendaLabel.textContent = "Agenda and memory ";
  $("suggest-list").hidden = dusk || !$("suggest-list").childElementCount;
  $("memory").hidden = !dusk;
  // A past day's facts are looked at, not acted on, and its changes are not listed;
  // with no fact listed there is nothing to archive.
  $("memory-archive").hidden = !!viewDate || !memoryToday.length;
  for (const el of document.querySelectorAll(".prop-head, #proposals-list, #proposals-foot")) el.hidden = !!viewDate;
  $("journal-entry").placeholder = viewDate ? "Add to that day's journal"
    : dusk ? "A few lines for the Daily Journal" : "It opens today's note in the Daily Journal";
  $("journal-ask").textContent = viewDate ? "The journal for that day"
    : dusk ? "How was today?" : "What is today's objective?";
  if (dusk && send) askDay();
  follow(document.body.dataset.mode);
  renderBrief();
  // Drawn for the new phase even when the text is cached and askBrief() sends
  // nothing: the quote is the morning's only.
  renderGenerated();
  askBrief();
}

function askDay() {
  ask("day");
  ask("memory.review");
  if (!viewDate) askProposals();
}

// -- the day's remembered facts -------------------------------------------------

// What the owner ticked, by fact text, so a refresh does not undo a choice.
const picks = new Map();
let memoryToday = [];

function renderMemory(value) {
  // Today's facts first, then the older ones no review has shown; one list, one index.
  const backlog = value.backlog || [];
  memoryToday = [...(value.today || []), ...backlog];
  $("memory-load").textContent = `${value.total} facts, ${value.chars} characters in every prompt.`;
  const rows = memoryToday.map((f, i) => {
    const li = node("li", "mail-row");
    li.style.setProperty("--i", String(i));
    const box = node("input");
    box.type = "checkbox";
    box.checked = picks.has(f.text) ? picks.get(f.text) : f.action === "archive";
    box.disabled = !!viewDate;
    box.onchange = () => picks.set(f.text, box.checked);
    const label = node("label", "memory-pick");
    label.append(box, node("span", "memory-text", f.text));
    const note = node("div", "mail-bottom");
    note.append(node("span", "mail-subject", f.action === "archive" ? `archive: ${f.why}` : "keep"),
      node("span", "mail-acct", `${f.chars} chars`));
    li.append(label, note);
    return li;
  });
  if (!(value.today || []).length) rows.unshift(node("li", "empty", viewDate ? "Nothing was remembered that day." : "Nothing was remembered today."));
  if (backlog.length) {
    const more = value.backlog_total > backlog.length ? ` — ${backlog.length} shown` : "";
    rows.splice(Math.max((value.today || []).length, 1), 0,
      node("li", "empty", `Not reviewed yet (${value.backlog_total}${more})`));
  }
  $("memory-list").replaceChildren(...rows);
  $("memory-archive").hidden = !!viewDate || !memoryToday.length;
}

function memoryRead(value, archived = false) {
  if (!onScreen(value)) return;
  if (value.error) {
    $("memory-status").textContent = value.error;
    return;
  }
  renderMemory(value);
  $("memory-status").textContent = archived ? `Archived ${value.moved}.` : "";
}

// -- the local model's texts -----------------------------------------------------

// Asks for the current phase's text once; the gateway caches it per day, so
// asking again is cheap. `force` writes it again.
function askBrief(force = false) {
  // A past day has no phase of its own: whatever was kept for either part.
  for (const part of viewDate ? ["dusk", "dawn"] : [phase()]) askPart(part, force && !viewDate);
}

function askPart(part, force) {
  const have = briefs[part];
  // A page left open past midnight holds yesterday's text: ask again. One whose job is off
  // asks on each refresh, in case the other box's note has brought the text since.
  const fresh = have === "pending" || (have && have.date === (viewDate || localDate()) && !have.recalled && !have.off);
  if (!send || (fresh && !force)) return;
  if (!ask("brief", { part, force })) return;
  // A painted text stays up until the answer replaces it.
  if (have && (have.recalled || have.off) && !force) return;
  briefs[part] = "pending";
  renderGenerated();
}

const isoDate = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const localDate = () => isoDate(new Date());

// A past day shows its morning and its evening side by side, left and right; today
// shows one of them in its own place: the direction under the greeting, the
// reflection above the journal (the drawer is its anchor).
function placeBriefs() {
  const pair = $("brief-pair");
  if (viewDate) pair.append($("direction"), $("reflection"));
  else if ($("direction").parentElement === pair) {
    pair.before($("direction"));
    $("news-drawer").after($("reflection"));
  }
  pair.hidden = !viewDate;
}

// A past day: the texts as they were kept, or the plain fact that none was. Its Week
// button shows that day's week in the evening's place.
function renderPast() {
  if (editing) { if (editing.ctx === editContext()) return; cancelEdit(); return; }
  const [dusk, dawn] = [briefs.dusk, briefs.dawn];
  const pending = dusk === "pending" || dawn === "pending";
  const kept = (v) => v && v !== "pending" && v.text;
  $("reflection-text").textContent = pending ? "Looking for what was kept for that day…"
    : kept(dusk) ? dusk.text
      : dusk?.error ? `The kept reflection could not be read: ${dusk.error}.`
        : kept(dawn) ? "No evening reflection was kept for that day." : "No brief was kept for that day.";
  $("reflection").classList.toggle("quiet", !kept(dusk));
  $("direction").hidden = false;
  $("direction-text").textContent = pending ? "Looking for what was kept for that day…"
    : kept(dawn) ? dawn.text : "No morning direction was kept for that day.";
  $("direction").classList.toggle("quiet", !kept(dawn));
  for (const id of ["reflection-again", "reflection-ok", "reflection-cancel", "direction-again", "direction-ok", "direction-cancel", "reflection-model", "direction-model", "direction-switch", "reflection-switch"]) $(id).hidden = true;
  // Each text sits on its own side: what needed him that morning on the left, the week and
  // how he chatted that day on the right.
  for (const b of document.querySelectorAll(".brief-swap")) {
    const kind = SWAPS[b.dataset.swap];
    const lit = b.dataset.swap === swap;
    b.hidden = !b.id.startsWith(kind.side);
    b.textContent = lit ? "That day" : kind.label;
    b.title = lit ? `Back to that day's ${kind.side === "direction" ? "direction" : "reflection"}` : kind.past;
    b.setAttribute("aria-pressed", String(lit));
  }
  $("direction-quote").hidden = true;
  showEdit("direction");
  showEdit("reflection");
  if (swap) renderSwap(SWAPS[swap].side);
  paintTalk();
}

function askExtra(part, force = false) {
  const have = extras[part];
  // One whose job is off asks again, in case the other box's text has come since.
  if (!send || (!force && have && (have === "pending" || !(have.error || typeof have.off === "string")))) return;
  if (!ask("brief", { part, force })) return;
  extrasFor[part] = viewDate;
  extras[part] = "pending";
}

function switchChats(part, on, chats) {
  if (!send || !ask("brief.switch", { part, on, ...(chats ? { chats } : {}) })) return;
  extrasFor[part] = viewDate;
  extras[part] = on ? "pending" : { part, off: true };
  renderGenerated();
}

// A swapped-in text in the main text's place (`label` is "direction" or "reflection").
function renderSwap(label) {
  const value = extras[swap];
  const kind = SWAPS[swap];
  const waiting = !value || value === "pending";
  // `off: true` is a chat part's tick left off; a string is the job that writes it, off here.
  const off = !waiting && value.off === true;
  const jobOff = !waiting && typeof value.off === "string";
  $(label).hidden = false;
  $(`${label}-text`).textContent = waiting ? kind.waiting
    : off ? "Reading your chats for this is off. Tick the box to let the model on your computers read them."
      : jobOff ? `${kind.what} is not written on its own here: press ↻ to write it now, or turn on the ${value.off} job in Background.`
      : value.error ? `${kind.what} could not be written: ${value.error}.`
        : value.text || kind.none || "";
  $(`${label}-text`).parentElement.classList.toggle("quiet", waiting || off || jobOff || !!value.error || !value.text);
  $(`${label}-model`).hidden = true;
  showEdit(label);
  $(`${label}-again`).hidden = waiting || off;
  const chat = CHAT_PARTS.includes(swap);
  $(`${label}-switch`).hidden = !chat;
  if (chat) {
    $(`${label}-switch`).querySelector("input[type=checkbox]").checked = !off;
    const count = $(`${label}-switch`).querySelector("input[type=number]");
    if (!waiting && value.chats && document.activeElement !== count) count.value = value.chats;
  }
  $("direction-quote").hidden = true;
  paintTalk();
}

// "Talk about it": a button in each brief box opens a new Talk that starts with the text the
// box shows (the day's direction or evening reflection, or the Week, Needs you or How you
// chatted text swapped into its place). The page names only the part and the day: the box's
// words are read again on the gateway, from what it kept, so none can be put in its mouth.
// Only a text that was really written counts: a waiting line, an error or a job that is off
// is `quiet`.
const TALK_LABELS = ["reflection", "direction"];
let talkKey = ""; // the last press ("part:date"): the talk.list that names it is its answer, even after the timeout
let talkWaiting = false; // a press is out and unanswered: the button is held
let talkTimer = null;
let talkFailure = ""; // the gateway's refusal, shown beside the button until the next paint

// The part a box shows now. A swapped text sits in the phase's box today and on its own
// side on a past day (renderSwap's callers).
function shownPart(label) {
  const home = viewDate ? swap && SWAPS[swap].side : phase() === "dusk" ? "reflection" : "direction";
  return swap && home === label ? swap : label === "reflection" ? "dusk" : "dawn";
}
function whyNoTalk(label) {
  const box = $(label);
  const quiet = box.classList.contains("quiet") || $(`${label}-text`).parentElement.classList.contains("quiet")
    || $(`${label}-text`).textContent.trim() === "";
  if (!quiet) return "";
  // Nothing is written for a past day, so it never says the text is still coming.
  return viewDate ? "Nothing was kept for that day, so there is nothing to talk about."
    : "There is no review to talk about yet: it is still being written, or it could not be written.";
}
function paintTalk() {
  for (const label of TALK_LABELS) {
    const b = $(`${label}-talk`);
    const why = talkWaiting ? "Opening the talk…" : whyNoTalk(label);
    b.hidden = false; // editBrief hid every button of the block; the repaint after it brings this one back
    b.setAttribute("aria-disabled", String(!!why));
    $(`${label}-talk-why`).textContent = why || talkFailure;
    $(`${label}-talk-why`).hidden = !why && !talkFailure;
    b.title = why ? "" : "Open a new talk that starts with this text, to ask about it. Nothing is sent to a model until you write";
  }
}
function talkAboutIt(label) {
  // aria-disabled keeps the button focusable, so a press that cannot work is ignored here.
  if (talkWaiting || whyNoTalk(label)) return;
  const part = shownPart(label);
  if (!ask("talk.about", { part, ...(viewDate ? { date: viewDate } : {}) })) {
    talkFailure = "The gateway is not connected: try again once it is";
    return paintTalk();
  }
  talkFailure = "";
  talkKey = `${part}:${viewDate || ""}`;
  talkWaiting = true;
  // An older gateway drops a message it does not know, so no answer would ever come.
  clearTimeout(talkTimer);
  talkTimer = setTimeout(() => {
    // The key stays, so a slow answer still lands and clears this line.
    talkWaiting = false;
    talkFailure = "The box did not answer: update it, or try again";
    paintTalk();
  }, JOURNAL_ANSWER_MS);
  paintTalk();
  document.dispatchEvent(new CustomEvent("pronis:jump", { detail: { surface: "talk" } }));
  requestAnimationFrame(() => $("compose-input")?.focus());
}
// talk.about answers as talk.list, the Talk page's own listing (an `error` when refused).
function talkAnswered(value) {
  // Only this press's answer counts: the gateway names it in `about`, on a refusal too, so the
  // talk.list the page asks for on its own (or a failed delete) neither ends the wait nor shows.
  if (!talkKey || value?.about !== talkKey) return;
  clearTimeout(talkTimer);
  talkKey = "";
  talkWaiting = false;
  talkFailure = value.error ? String(value.error) : "";
  paintTalk();
}

function renderGenerated() {
  if (editing) { if (editing.ctx === editContext()) return; cancelEdit(); return; }
  if (viewDate) return renderPast();
  const dusk = phase() === "dusk";
  const label = dusk ? "reflection" : "direction";
  for (const b of document.querySelectorAll(".brief-swap")) {
    const lit = b.dataset.swap === swap;
    // Only the paragraph on screen carries the buttons; the other one's stay hidden.
    b.hidden = !b.id.startsWith(label);
    b.textContent = lit ? "Today" : SWAPS[b.dataset.swap].label;
    b.title = lit ? `Back to today's ${dusk ? "reflection" : "direction"}` : SWAPS[b.dataset.swap].title;
    b.setAttribute("aria-pressed", String(lit));
  }
  if (swap) return renderSwap(label);
  for (const id of ["direction-switch", "reflection-switch"]) $(id).hidden = true;
  const part = dusk ? "dusk" : "dawn";
  const value = briefs[part];
  const pending = value === "pending";
  const what = dusk ? "evening reflection" : "morning direction";
  const text = !value ? "" : pending ? (dusk ? "Thinking about the day…" : "Thinking about today…")
    : value.error ? `The ${what} could not be written: ${value.error}.`
      : value.off ? `The ${what} is not written on its own here: press ↻ to write it now, or turn on the ${value.off} job in Background.`
        : value.text;
  $(`${label}-text`).textContent = text;
  $(`${label}-again`).hidden = !value || pending;
  for (const attr of ["title", "aria-label"]) $(`${label}-again`).setAttribute(attr, value?.off ? "Write it now" : "Write it again");
  $(`${label}-model`).hidden = !value || pending;
  showEdit(label);
  $(`${label}-text`).parentElement.classList.toggle("quiet", !value || pending || !!value.error || !!value.off);
  const quote = !dusk && value && value.quote;
  $("direction-quote").hidden = !quote;
  if (quote) {
    $("quote-text").textContent = quote.text;
    $("quote-by").textContent = `${quote.author}, ${quote.work}`;
  }
  paintTalk();
}

// The text being rewritten, put back if the gateway refuses the edit.
let edited = null;
// The one text open for rewriting: its box, which block it sits in and what the page showed
// then (a render for another day, phase or swap closes it).
let editing = null;
const EDIT_MAX = 4000;
const editContext = () => [viewDate, swap, viewDate ? "" : phase()].join("|");

// What a block's pencil rewrites: the morning direction, the evening reflection or, when the
// Week button is lit, the week review; null while it is being written and for the chat texts.
function editTarget(label) {
  const swapped = swap && (!viewDate || SWAPS[swap].side === label);
  const part = swapped ? swap : label === "reflection" ? "dusk" : "dawn";
  if (CHAT_PARTS.includes(part)) return null;
  const value = part === "week" ? extras.week : briefs[part];
  return value && value !== "pending" ? { part, value } : null;
}

// The pencil sits on every text that can be rewritten, written on this box, on the other
// one or not at all, today or on a day gone by.
function showEdit(label) {
  $(`${label}-edit`).hidden = !editTarget(label);
}

function cancelEdit() {
  if (!editing) return;
  const { box } = editing;
  editing = null;
  box.remove();
  renderGenerated();
  window.pronisKeyboard?.refresh();
}

// ✓ sends the words; ✗, Escape or a render for another view puts the old text back.
function finishEdit(keep) {
  if (!editing) return;
  const { part, value, box } = editing;
  const text = box.value.trim();
  editing = null;
  box.remove();
  if (keep && text && text !== value.text && ask("brief.edit", { part, text })) {
    const { off, error, ...rest } = value;
    edited = { part, before: value };
    (part === "week" ? extras : briefs)[part] = { ...rest, text };
  }
  renderGenerated();
  window.pronisKeyboard?.refresh();
}

// The text itself turns into a box in its own place and size; the block's buttons give way to
// ✓ and ✗. Enter is a line break: the text is several lines.
function editBrief(label) {
  const target = editTarget(label);
  if (!target || editing) return;
  const { part, value } = target;
  const span = $(`${label}-text`);
  const box = node("textarea", "brief-edit");
  Object.assign(box, { value: value.text || "", maxLength: EDIT_MAX, rows: 1, placeholder: "Write it in your own words" });
  box.setAttribute("aria-label", "Your own words for this");
  const ok = $(`${label}-ok`);
  const fit = () => {
    box.style.height = "auto";
    box.style.height = `${box.scrollHeight}px`;
    ok.disabled = !box.value.trim();
  };
  span.hidden = true;
  span.before(box);
  for (const el of span.parentElement.querySelectorAll("button, select, .brief-switch")) el.hidden = true;
  for (const id of [`${label}-ok`, `${label}-cancel`]) $(id).hidden = false;
  editing = { part, value, box, ctx: editContext() };
  box.addEventListener("input", fit);
  box.addEventListener("keydown", (e) => {
    // The page's own keys (digits pick a page) must not fire while typing.
    e.stopPropagation();
    if (e.key === "Escape") { e.preventDefault(); finishEdit(false); }
  });
  fit();
  box.focus();
  box.setSelectionRange(box.value.length, box.value.length);
  window.pronisKeyboard?.refresh();
}

function hours(seconds) {
  const m = Math.round(seconds / 60);
  return m >= 60 ? `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")}` : `${m} min`;
}

function mailToday(mail) {
  const start = new Date();
  start.setHours(0, 0, 0, 0);
  return (mail?.accounts || []).flatMap((a) => a.messages)
    .filter((m) => m.date && new Date(m.date) >= start).length;
}

function renderBrief() {
  if (phase() === "dawn") {
    $("dawn-brief").textContent = "";
    return;
  }
  if (!lastDay) { $("dawn-brief").textContent = "Gathering the day…"; return; }
  const parts = [];
  if (lastDay.activity) parts.push(`${hours(lastDay.activity.active_s)} at the desk`);
  const commits = lastDay.commits.reduce((n, r) => n + r.subjects.length, 0);
  if (commits) parts.push(`${commits} commits across ${lastDay.commits.length} repositories`);
  $("dawn-brief").textContent = parts.length ? `${parts.join(", ")}.` : "A quiet day, by what the box saw.";
  showJournalOn(lastDay.journal.on);
}

const JOURNAL_OFF = "The journal is off: set PRONIS_JOURNAL_DIR in ~/.config/pronis/surface.env.";

// Every read says whether the journal is on: a server restarted with it set clears the line.
function showJournalOn(on) {
  const status = $("journal-status");
  if (!on) status.textContent = JOURNAL_OFF;
  else if (status.textContent === JOURNAL_OFF) status.textContent = "";
}

// A repository's agent cost (day.priced), each source in its own look: only the
// paid figure is money that left an account.
function repoCost(cost) {
  if (!cost) return [];
  const parts = [];
  const tag = (cls, text, tip) => { const s = node("span", `day-cost ${cls}`, text); s.title = tip; parts.push(s); };
  if (cost.paid_usd) tag("paid", `$${cost.paid_usd.toFixed(2)} paid`, "Money an omp session spent on a metered API.");
  if (cost.subscription_usd) {
    tag("subscription", `$${cost.subscription_usd.toFixed(2)} API equiv.`,
      "Claude Code on the subscription: what these tokens would cost at API list price. Not billed.");
  }
  if (cost.local_tokens) {
    const k = cost.local_tokens;
    tag("local", `${k >= 1000 ? `${Math.round(k / 1000)}k` : k} local tokens`, "Run on the local model: no money spent.");
  }
  return parts;
}

// The day in the mail panel's place, in the mail rows' own shape.
function renderDay(d) {
  const items = [];
  const row = (title, right, sub, into = items) => {
    const li = node("li", "mail-row");
    li.style.setProperty("--i", String(into.length));
    const top = node("div", "mail-top");
    top.append(node("b", "mail-from", title), node("span", "mail-when", right));
    li.append(top);
    if (sub) {
      const bottom = node("div", "mail-bottom");
      bottom.append(node("span", "mail-subject", sub));
      li.append(bottom);
    }
    into.push(li);
  };
  if (d.commits.length) {
    items.push(node("li", "mail-section", "Work"));
    if (lastWork?.overall) items.push(node("li", "day-overall", lastWork.overall));
    // Each repository is one closed line: its name, how much it moved and the
    // model's summary of it. Opening it lists its commits newest first, each
    // with the first line of its body under the subject.
    for (const r of d.commits) {
      const c = r.changed;
      const n = (k, word) => `${k} ${word}${k === 1 ? "" : "s"}`;
      const size = c ? `, ${n(c.files, "file")} +${c.added} −${c.removed}` : "";
      const details = document.createElement("details");
      details.className = "day-repo";
      details.open = openRepos.has(r.repo);
      details.addEventListener("toggle", () => {
        if (details.open) openRepos.add(r.repo); else openRepos.delete(r.repo);
      });
      const summary = document.createElement("summary");
      const head = node("span", "day-repo-head", `${r.repo}: ${n(r.subjects.length, "commit")}${size}`);
      head.append(...repoCost(r.cost));
      summary.append(head);
      const resume = lastWork?.repos?.[r.repo];
      // Until the model has answered, the newest subject stands in, dimmed.
      summary.append(node("span", `day-repo-resume${resume ? "" : " pending"}`, resume || r.subjects[0]));
      const commits = [];
      r.subjects.slice(0, DAY_COMMITS).forEach((subject, i) => row(subject, "", r.notes?.[i] || "", commits));
      if (r.subjects.length > DAY_COMMITS) {
        commits.push(node("li", "day-more", `and ${r.subjects.length - DAY_COMMITS} more`));
      }
      const list = node("ol", "day-commits");
      list.append(...commits);
      details.append(summary, list);
      const li = node("li", "day-repo-item");
      li.append(details);
      items.push(li);
    }
  }
  if (d.activity) {
    items.push(node("li", "mail-section", `At the desk, ${hours(d.activity.active_s)}`));
    for (const [app, s] of d.activity.apps) row(app, hours(s));
    if (d.activity.titles?.length) {
      items.push(node("li", "mail-section", "On screen"));
      for (const [title, s] of d.activity.titles) row(title, hours(s));
    }
  }
  const web = d.browsing;
  if (web && (web.tabs?.length || web.sites?.length)) {
    items.push(node("li", "mail-section", "In the browser"));
    if (web.tabs?.length) for (const [title, s] of web.tabs) row(title, hours(s));
    else for (const title of web.titles) row(title, "");
    if (web.sites?.length) row(web.sites.map(([site, n]) => `${site} ${n}`).join(", "), "");
  }
  if (d.runs.count) {
    items.push(node("li", "mail-section", "Agents"));
    row(`${d.runs.count} coding and research run${d.runs.count === 1 ? "" : "s"}`, `$${d.runs.cost_usd.toFixed(2)}`);
  }
  if (!viewDate && last?.mail) {
    items.push(node("li", "mail-section", "Mail"));
    row(`${mailToday(last.mail)} arrived today`, "");
  }
  if (!items.length) items.push(node("li", "empty", viewDate ? "Nothing recorded for that day." : "Nothing recorded today."));
  $("day-list").replaceChildren(...items);
}

// -- wiring ------------------------------------------------------------------

// A reload paints the day's last answers before the socket is even up.
function restoreToday() {
  for (const part of Object.keys(briefs)) {
    const kept = recall(part);
    if (kept) briefs[part] = { ...kept, recalled: true };
  }
  renderGenerated();
  lastWork = recall("work");
  const keptDay = recall("day");
  if (keptDay) { lastDay = keptDay; renderBrief(); renderDay(keptDay); }
  const kept = recall("morning");
  if (kept) morningRead(kept);
}

// Show `date` (an earlier day) or, with null, today again.
function setView(date) {
  saveJournal();
  viewDate = date;
  if (date) viewed.add(date);
  last = lastDay = lastWork = null;
  workAskedFor = -1;
  briefs.dawn = briefs.dusk = null;
  swap = null;
  // Each day has its own week and chats: the ones on hand belonged to the day left.
  for (const part of Object.keys(extras)) extras[part] = null;
  openRepos.clear();
  memoryToday = [];
  $("day-list").replaceChildren();
  $("memory-list").replaceChildren();
  $("memory-status").textContent = "";
  $("journal-status").textContent = "";
  pastBase = null;
  journalConflict = false;
  // Today's box is the draft in the page; an earlier day's is that day's note.
  boxSection = sectionNow();
  $("journal-entry").value = date ? "" : boxText();
  renderNav();
  placeBriefs();
  applyPhase();
  if (!date) restoreToday();
  ask("morning");
}

function renderNav() {
  const iso = viewDate || localDate();
  $("day-label").dataset.date = iso;
  const day = new Date(`${iso}T12:00:00`);
  $("day-label").textContent = viewDate
    ? day.toLocaleDateString([], { weekday: "short", day: "numeric", month: "short", year: "numeric" })
    : "Today";
  $("day-label").title = day.toLocaleDateString([], { weekday: "long", day: "numeric", month: "long", year: "numeric" });
  $("day-next").disabled = !viewDate;
  $("day-today").hidden = !viewDate;
}

function shiftDay(by) {
  const d = new Date(`${viewDate || localDate()}T12:00:00`);
  d.setDate(d.getDate() + by);
  const iso = isoDate(d);
  setView(iso >= localDate() ? null : iso);
}

export function initMorning(sendFn) {
  send = sendFn;
  line.canvas = $("day-line");
  line.ctx = line.canvas.getContext("2d");
  new ResizeObserver(sizeLine).observe(line.canvas);
  line.canvas.addEventListener("pointermove", (ev) => { if (!line.open) hoverLine(ev); });
  line.canvas.addEventListener("pointerleave", () => { if (!line.open) setHover(null); });
  // A block's click opens its card in place; the same block again folds it back to a glance.
  line.canvas.addEventListener("click", (ev) => {
    const r = line.canvas.getBoundingClientRect(), hit = lineHit(ev.clientX - r.left, ev.clientY - r.top);
    setHover(hit, !(line.open && hit === line.hover));
  });
  document.addEventListener("click", (ev) => {
    if (line.open && ev.target !== line.canvas && !$("day-card").contains(ev.target)) setHover(null);
  });
  sizeLine();
  // A theme switch repaints it in the new theme's colours.
  new MutationObserver(() => { lineColours(); line.resized = true; })
    .observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme", "data-mode"] });
  // Told when the line shows or hides, never asked each frame: checkVisibility() there
  // forced a style and layout pass every frame on every page (Lighthouse, 2026-11-07).
  new IntersectionObserver(([e]) => { line.shown = e.isIntersecting; }).observe(line.canvas);
  requestAnimationFrame(draw);
  // The Inbox's own answers keep "Waiting on you" current; once one has come,
  // morning.read's copy (cached for its refresh) never paints over it.
  document.addEventListener("pronis:inbox", (e) => { inboxLive = true; renderWaiting(e.detail); });
  document.addEventListener("pronis:layout", () => { if (holdsInbox() !== inboxPlaced) renderWaiting(lastInbox); });
  for (const b of $("mail-tabs").children) {
    b.onclick = () => toggleMailTab(b.dataset.tab);
  }

  const slider = $("deck-volume");
  slider.value = String(volume());
  slider.oninput = () => {
    store(VOLUME_KEY, slider.value);
    if (playing) fade(Number(slider.value), 0.08);
  };
  const genre = $("deck-genre");
  genre.value = TRACKS[stored(GENRE_KEY)] ? stored(GENRE_KEY) : "";
  genre.onchange = () => {
    if (genre.value) store(GENRE_KEY, genre.value); else unstore(GENRE_KEY);
    follow(document.body.dataset.mode);
  };
  $("head-music").onclick = () =>
    (speaking ? send({ type: "voice.hush" }) : playing ? pause() : play());
  for (const id of ["direction-model", "reflection-model"]) {
    mountModelSelect($(id), "morning", {
      shared: "box", onopen: () => send({ type: "models.shared" }),
      onpick: (pick) => send({ type: "brief.model", model: pick }),
    });
  }
  $("direction-again").onclick = () => (swap ? askExtra(swap, true) : askBrief(true));
  $("reflection-again").onclick = () => (swap ? askExtra(swap, true) : askBrief(true));
  for (const b of document.querySelectorAll(".brief-swap")) {
    b.onclick = () => {
      swap = swap === b.dataset.swap ? null : b.dataset.swap;
      if (swap) askExtra(swap);
      renderGenerated();
    };
  }
  for (const id of ["direction-switch", "reflection-switch"]) {
    const [tick, count] = $(id).querySelectorAll("input");
    tick.onchange = () => switchChats(swap, tick.checked);
    // A new count reads again at once when ticked; unticked, it is only kept.
    count.onchange = () => {
      const n = Number(count.value);
      if (Number.isInteger(n) && n >= 1 && n <= 50) switchChats(swap, tick.checked, n);
    };
  }
  $("direction-edit").onclick = () => editBrief("direction");
  $("reflection-edit").onclick = () => editBrief("reflection");
  for (const label of TALK_LABELS) $(`${label}-talk`).onclick = () => talkAboutIt(label);
  seam.socket.on("talk.list", talkAnswered);
  for (const label of ["direction", "reflection"]) {
    $(`${label}-ok`).onclick = () => finishEdit(true);
    $(`${label}-cancel`).onclick = () => finishEdit(false);
  }
  $("day-prev").onclick = () => shiftDay(-1);
  $("day-next").onclick = () => shiftDay(1);
  $("day-today").onclick = () => setView(null);
  renderNav();
  $("dawn-clock").onclick = wake;
  $("phase-flip").onclick = flipPhase;
  initDrawer();
  initCalendars(send);
  $("dawn-clock").title = "Run the morning sequence again";

  const entry = $("journal-entry");
  boxSection = sectionNow();
  entry.value = boxText();
  entry.oninput = () => {
    if (!viewDate) store(draftKey(), entry.value);
    journalConflict = false;
    clearTimeout(journalTimer);
    journalTimer = setTimeout(saveJournal, JOURNAL_IDLE_MS);
  };
  // The box saves itself on a pause in typing and whenever it, the window or
  // the page goes out of view, so nothing waits on a button.
  entry.addEventListener("blur", saveJournal);
  addEventListener("blur", saveJournal);
  addEventListener("pagehide", saveJournal);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") saveJournal();
    else askJournal();
  });
  addEventListener("focus", askJournal);

  $("mail-refresh").onclick = refreshMail;
  $("mail-plus").onclick = () => {
    const open = $("mail-add").hidden;
    $("mail-add").hidden = !open;
    $("mail-plus").setAttribute("aria-expanded", String(open));
    if (open) $("mail-add-form").elements.email.focus();
  };
  $("mail-add-form").elements.email.oninput = (e) => {
    $("mail-add-cal").hidden = !hasCalendar(e.target.value, last?.mail);
  };
  $("mail-add-form").onsubmit = (e) => {
    e.preventDefault();
    const f = e.target.elements;
    wantCalendar = !$("mail-add-cal").hidden && f.calendar.checked;
    $("mail-add-status").textContent = send({
      type: "mail.connect", email: f.email.value, password: f.password.value, host: f.host.value,
    }) ? "Logging in…" : "Not connected to surface.";
  };

  $("agenda-max").onclick = () => {
    const on = $("agenda-max").closest(".panel").classList.toggle("max");
    $("agenda-max").setAttribute("aria-pressed", String(on));
  };

  $("memory-archive").onclick = () => {
    const texts = [...$("memory-list").querySelectorAll("input")]
      .map((box, i) => (box.checked ? memoryToday[i].text : null)).filter((t) => t !== null);
    // Everything listed counts as reviewed, so what stays ticked off stops coming back.
    const seen = memoryToday.map((f) => f.text);
    $("memory-status").textContent = send({ type: "memory.archive", texts, seen }) ? "Archiving…" : "Not connected to surface.";
  };

  applyPhase();
  restoreToday();
  trackId = TRACKS[trackFor(document.body.dataset.mode)] ? trackFor(document.body.dataset.mode) : "morning";
  at = shuffleStart();
  showTrack();
  // A page opened while the window plays: show it playing, not stopped.
  if (host) tell({ state: true });
  tick();
  setInterval(tick, 1000);
  setInterval(() => {
    // A past day is stored and does not change: only today is read again.
    if (viewDate) return;
    const dusk = phase() === "dusk";
    send({ type: dusk ? "day" : "morning" });
    if (dusk) { send({ type: "memory.review" }); askProposals(); }
    askBrief();
  }, REFRESH_MS);

  new MutationObserver(() => {
    follow(document.body.dataset.mode);
    // A frame later: modes.js unhides the page's panels after setting the mode.
    requestAnimationFrame(() => requestAnimationFrame(() => { maybeWake(); askJournal(); }));
  }).observe(document.body, { attributes: true, attributeFilter: ["data-mode"] });
  requestAnimationFrame(() => requestAnimationFrame(maybeWake));
}

export function morningRead(value) {
  if (!onScreen(value)) return;
  if (value.error) {
    $("mail-note").textContent = value.error;
    return;
  }
  last = value;
  remember("morning", value);
  if (!$("dawn").classList.contains("typing")) $("dawn-hello").textContent = greeting(value.owner);
  renderMail(value.mail);
  if (value.inbox && !inboxLive) renderWaiting(value.inbox);
  if (!viewDate) send({ type: "mail.rank" });
  renderAgenda(value.today);
  renderProspects(value.prospects);
  renderLinks(value.links);
  renderWeather(value.weather);
  if (value.objective && boxSection === "objective" && !viewDate) {
    fillBox(value.objective.text);
    showJournalOn(value.objective.on);
  }
  renderBrief();
  if (lastDay) renderDay(lastDay);
}

function workRead(value) {
  if (!onScreen(value)) return;
  if (value.error) console.warn("morning: work not summarised:", value.error);
  // A partial answer (the model stopped half way) still carries what it wrote.
  lastWork = value;
  remember("work", value);
  if (lastDay) renderDay(lastDay);
}

export function mailRanked(value) {
  if (value.error) console.warn("morning: mail not ranked:", value.error);
  // The rating exists (the morning addon is on): its ↻ can run it now.
  $("mail-refresh").hidden = Boolean(value.error);
  if (rating && value.at && value.at !== rating.at) rated();
  rankedAt = value.at ?? rankedAt;
  important = value.keys || [];
  importantRows = value.picks || [];
  nearRows = value.near || [];
  if (last) renderMail(last.mail);
}

export function briefRead(value) {
  // The week's date is its Monday, and how he chatted after midnight is the evening
  // before: never the day on screen, so the day it was asked for decides.
  if (value.part in extras) {
    if (extrasFor[value.part] !== viewDate) return;
    if (value.part === edited?.part) edited = null;
    extras[value.part] = value;
    renderGenerated();
    return;
  }
  if (!onScreen(value)) return;
  // A refused edit is the only answer without a part: its text goes back.
  if (value.error && !value.part && edited) {
    console.warn("morning: the edit was not kept:", value.error);
    (edited.part === "week" ? extras : briefs)[edited.part] = edited.before;
  }
  if (value.part) edited = null;
  // Whichever part came back is kept; only the current phase's is drawn.
  if (value.part in briefs) briefs[value.part] = value;
  if (value.part in briefs && value.text && !value.recalled) remember(value.part, value);
  renderGenerated();
}

// The socket opened (again): ask for the text that has not come yet, and in
// the evening for the day and memory — applyPhase() ran before the socket was
// up, and the 5 min timer left a reopened page empty until then.
export function briefAsk() {
  for (const part of Object.keys(briefs)) if (briefs[part] === "pending") briefs[part] = null;
  for (const part of Object.keys(extras)) if (extras[part] === "pending") extras[part] = null;
  if (swap) askExtra(swap);
  // The work answer may have been lost with the old socket: the day's reply asks again.
  workAskedFor = -1;
  if (phase() === "dusk") askDay();
  if (viewDate) ask("morning");
  askBrief();
}

function dayRead(value) {
  if (!onScreen(value)) return;
  if (value.error) {
    $("dawn-brief").textContent = value.error;
    return;
  }
  lastDay = value;
  remember("day", value);
  renderBrief();
  renderDay(value);
  const commits = value.commits.reduce((n, r) => n + r.subjects.length, 0);
  if (commits && commits !== workAskedFor && ask("work")) workAskedFor = commits;
  if (viewDate) {
    // A refresh never takes back what the owner is typing into that day.
    if (pastBase === null || $("journal-entry").value.trim() === pastBase) {
      $("journal-entry").value = value.journal.text || "";
      pastBase = (value.journal.text || "").trim();
      $("journal-status").textContent = !value.journal.on ? "" : value.journal.written ? ""
        : "No note was written for that day; what you type here starts one.";
    }
    return;
  }
  if (boxSection === "journal") fillBox(value.journal.text);
}

function journalRead(value) {
  if (!onScreen(value) || value.error || viewDate) return;
  fillBox(boxSection === "objective" ? value.objective.text : value.journal.text);
}

// The box follows the note's section unless it holds edits not saved yet.
function fillBox(text) {
  const draft = (stored(draftKey()) || "").trim();
  if (!draft || draft === (stored(baseKey()) || "")) {
    $("journal-entry").value = text || "";
    store(baseKey(), text || "");
    store(draftKey(), "");
  }
}

// shortcut: an emptied box is never saved, so clearing the text here leaves the
// note's journal as it was; send "" too if clearing from the cockpit is wanted.
function saveJournal() {
  clearTimeout(journalTimer);
  if (viewDate && pastBase === null) return;  // that day's note is not read yet
  const text = $("journal-entry").value;
  const base = viewDate ? pastBase : stored(baseKey()) || "";
  if (!text.trim() || text.trim() === base || journalConflict) return;
  if (Date.now() - journalPending < JOURNAL_ANSWER_MS) return;
  journalSent = text.trim();
  journalSentDate = viewDate;
  journalSentSection = viewDate ? "journal" : boxSection;
  const sent = send?.({ type: "journal.save", text, base,
    ...(viewDate ? { date: viewDate } : { section: boxSection }) });
  journalPending = sent ? Date.now() : 0;
  $("journal-status").textContent = sent ? "Saving…" : "Not connected to pronis-surface; the entry is kept here.";
}

// The engine logged in (or not); on success the panel reads the mail again.
let wantCalendar = false; // the mail form's box was ticked when it was sent

function mailConnected(value) {
  const status = $("mail-add-status");
  if (value.error) {
    status.textContent = value.error;
    return;
  }
  $("mail-add-form").reset();
  $("mail-add-cal").hidden = true;
  if (value.connected && wantCalendar) {
    send({ type: "calendars.add", name: String(value.account).slice(0, 60), account: value.account });
  }
  wantCalendar = false;
  status.textContent = value.connected
    ? `${value.account} is connected. Its newest mail shows here; the engine indexes the rest of the inbox.`
    : `${value.account} was not connected.`;
  send({ type: "morning" });
}

function journalSaved(value) {
  const status = $("journal-status");
  journalPending = 0;
  if (value.error) {
    status.textContent = value.error;
    return;
  }
  if (journalSentDate) {
    // An earlier day's save: its answer counts only while that day is on screen.
    if (journalSentDate !== viewDate) return;
    if (value.conflict != null) {
      pastBase = value.conflict.trim();
      journalConflict = true;
      status.textContent = `The journal in ${value.note} changed in Obsidian since this page read it. Type here again to replace it with this box.`;
      return;
    }
    status.textContent = `Saved to ${value.note} in the Daily Journal.`;
    pastBase = journalSent;
    if ($("journal-entry").value.trim() !== journalSent) saveJournal();  // typed on meanwhile
    return;
  }
  if (value.conflict != null) {
    // Edited in Obsidian since the page read it: the next save replaces that edit.
    store(baseKey(journalSentSection), value.conflict);
    journalConflict = journalSentSection === boxSection;
    status.textContent = `The ${journalSentSection} in ${value.note} changed in Obsidian since this page read it. Type here again to replace it with this box.`;
    return;
  }
  status.textContent = value.created
    ? `Saved as ${value.note} in the Daily Journal.`
    : `Saved to ${value.note} in the Daily Journal.`;
  store(baseKey(journalSentSection), journalSent);
  if (journalSentSection !== boxSection) {
    // The box turned to the other section while this save was out: a draft typed on
    // past what was sent stays, for the box to show and save when it turns back.
    if ((stored(draftKey(journalSentSection)) || "").trim() === journalSent) store(draftKey(journalSentSection), "");
  } else if ($("journal-entry").value.trim() === journalSent) store(draftKey(), "");
  else saveJournal();  // typed on while this save was out
}

dawn.on("morning.read", morningRead);
dawn.on("prospects.read", prospectsRead);
dawn.on("brief.read", briefRead);
dawn.on("mail.ranked", mailRanked);
dawn.on("mail.connected", mailConnected);
dawn.on("work.read", workRead);
dawn.on("day.read", dayRead);
dawn.on("journal.read", journalRead);
dawn.on("journal.saved", journalSaved);
dawn.on("memory.reviewed", (value) => memoryRead(value, false));
dawn.on("memory.archived", (value) => memoryRead(value, true));
