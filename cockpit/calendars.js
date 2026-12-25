/* The calendars the composition keeps itself, managed from the Morning page's Agenda panel
   (src/surface/calendars.py). The "+" in the panel's heading opens the form (a name and
   an iCal address) above the list of them; each row removes in two clicks.

   Wire shape:
     <- morning.read's today.calendars: [{id, name, host, kind, account?, collections?,
        copy_into?, fetched, error}] (a CalDAV row names its account and its calendars'
        names, an iCal row its host and its pairing {account, calendar} or null)
     -> {"type":"calendars.add", name, address}   -> {"type":"calendars.remove", id}
     -> {"type":"calendars.add", name, account}  (a connected mailbox's CalDAV calendar;
        the server resolves the provider's host, and no password is sent or kept)
     -> {"type":"calendars.copy", id, account, calendar}  (an iCal row's "Copy into"; an empty
        account stops it; the calendar-mirror job copies, src/surface/calendar_mirror.py)
     <- CUSTOM calendars.list {calendars:[...]} | {error}

   The address can carry a secret token, so the page never gets it back: only the host.
   Everything shown is textContent. No confirm()/alert()/prompt(): they freeze WebKitGTK.

   Also an event's details in the reader (`openEvent`), for the Agenda panel and the
   Morning drawer's Calendar tab alike. */

import { openReader } from "./reader.js";
import { seam } from "./seam.js";

const $ = (id) => document.getElementById(id);

const node = (tag, cls, text) => {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text != null) el.textContent = text;
  return el;
};

let send = null;
let armed = null; // the id of the one remove button waiting for its second click
let armTimer = 0;
let adding = false; // an add is waiting for its reply
let lastList = [];
let lastMail = null; // morning.read's mail: the connected accounts and the domains with a calendar

function setStatus(text, bad) {
  const el = $("cal-status");
  el.textContent = text || "";
  el.classList.toggle("bad", !!bad);
}

/** "fetched 14:05", or "not fetched yet" for a calendar that never answered. */
function fetchedText(iso) {
  if (!iso) return "not fetched yet";
  const at = new Date(iso);
  return Number.isNaN(at.getTime()) ? "fetched" : `fetched ${at.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
}

function remove(c, button) {
  if (armed === c.id) {
    armed = null;
    setStatus(send({ type: "calendars.remove", id: c.id }) ? "Removing…" : "Not connected to surface.");
    return;
  }
  for (const other of document.querySelectorAll("#cal-list .armed")) other.classList.remove("armed");
  armed = c.id;
  button.classList.add("armed");
  clearTimeout(armTimer);
  armTimer = setTimeout(() => { armed = null; button.classList.remove("armed"); }, 3000);
}

const ANSWERS = { "needs-action": "Not answered yet", accepted: "Accepted", tentative: "Tentative",
  declined: "Declined" };

/** An event's labelled details as [label, text or link] pairs, for the reader and the day
    line's open card alike; the description is left to each, it is laid out apart. */
export function eventFacts(d = {}) {
  const facts = [];
  if (d.location) facts.push(["Where", d.location]);
  if (d.link) {
    const a = node("a", "", d.link);
    if (/^https?:\/\//i.test(d.link)) { a.href = d.link; a.target = "_blank"; a.rel = "noopener noreferrer"; }
    facts.push(["Link", a]);
  }
  if (d.organizer) facts.push(["Organizer", d.organizer]);
  return facts;
}

export const answer = (response) => ANSWERS[response] || response;

// An event's details in the reader. The description comes off the network: text nodes only.
export function openEvent(e, when) {
  const d = e.details || {};
  const host = openReader(e.title, [when, d.calendar].filter(Boolean).join(" · "));
  for (const [label, value] of eventFacts(d)) {
    const p = node("p", "reader-note");
    p.append(node("b", "", `${label}: `), value);
    host.append(p);
  }
  if (d.response) host.append(node("p", "reader-note", answer(d.response)));
  if (d.description) host.append(node("p", "event-description", d.description));
  if (!host.children.length) host.append(node("p", "empty", "No more details."));
}

/** A row that opens on a click, Enter or Space, as a button would. */
export function pressable(el, open) {
  el.tabIndex = 0;
  el.setAttribute("role", "button");
  el.onclick = open;
  el.onkeydown = (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); open(); } };
}

/** Whether a mail address is at a provider whose calendar can be added (calendars.DOMAINS). */
export function hasCalendar(address, mail = lastMail) {
  const text = String(address || "").trim().toLowerCase();
  const at = text.lastIndexOf("@");
  return at > 0 && (mail?.calendar_domains || []).includes(text.slice(at + 1));
}

/** The connected mailboxes whose calendar is not added yet, each with a button. */
function renderOffers() {
  const have = new Set(lastList.filter((c) => c.kind === "caldav").map((c) => String(c.account).toLowerCase()));
  const rows = (lastMail?.accounts || [])
    .filter((a) => a.source === "engine" && hasCalendar(a.name) && !have.has(a.name.toLowerCase()))
    .map((a) => {
      const li = node("li", "cal-offer");
      const add = node("button", "cal-go", "Add its calendar");
      add.type = "button";
      add.onclick = () => {
        adding = send({ type: "calendars.add", name: a.name.slice(0, 60), account: a.name });
        setStatus(adding ? "Fetching…" : "Not connected to surface.");
      };
      li.append(node("span", "cal-name", a.name), add);
      return li;
    });
  $("cal-offers").replaceChildren(...rows);
}

/** An iCal row's "Copy into" choice: not copied, or a calendar of an account added here. */
function copyChoice(c, list) {
  const label = node("label", "cal-copy", "Copy into ");
  const pick = node("select");
  pick.append(new Option("not copied", ""));
  for (const dav of list.filter((d) => d.kind === "caldav")) {
    for (const name of dav.collections || []) {
      pick.append(new Option(`${dav.account} · ${name}`, JSON.stringify([dav.account, name])));
    }
  }
  const into = c.copy_into;
  if (into) {
    const value = JSON.stringify([into.account, into.calendar]);
    // A pairing whose account's list is not read yet still shows as chosen.
    if (![...pick.options].some((o) => o.value === value)) {
      pick.append(new Option(`${into.account} · ${into.calendar}`, value));
    }
    pick.value = value;
  }
  pick.onchange = () => {
    const [account, calendar] = pick.value ? JSON.parse(pick.value) : ["", ""];
    setStatus(send({ type: "calendars.copy", id: c.id, account, calendar })
      ? "Saving…" : "Not connected to surface.");
  };
  label.append(pick);
  return label;
}

export function renderCalendars(list, mail) {
  lastList = list || [];
  if (mail) lastMail = mail;
  renderOffers();
  const dav = lastList.some((d) => d.kind === "caldav");
  const rows = lastList.map((c) => {
    const li = node("li", "cal-row");
    li.dataset.id = c.id;
    const top = node("div", "cal-top");
    const del = node("button", "cal-del", "×");
    del.type = "button";
    del.title = `Remove ${c.name}`;
    del.onclick = () => remove(c, del);
    top.append(node("b", "cal-name", c.name), del);
    li.append(top, node("div", "cal-meta", `${c.kind === "caldav" ? c.account : c.host} · ${fetchedText(c.fetched)}`));
    if (c.kind === "ical" && dav) li.append(copyChoice(c, list));
    if (c.error) li.append(node("div", "cal-error", c.error));
    return li;
  });
  // Without a target the Copy into choice would be an empty select, so say what it needs.
  if (!dav && lastList.some((c) => c.kind === "ical")) {
    rows.push(node("li", "cal-hint", "Nothing to copy into yet. To copy a calendar into your main one, connect that mailbox with the Mail panel's +, then press Add its calendar here; each calendar above then gets a Copy into choice."));
  }
  $("cal-list").replaceChildren(...rows);
}

/** The reply to an add or a remove (the agenda section is morning.js's Panel, so this joins the seam). */
function calendarsListed(value) {
  if (value?.error) {
    adding = false;
    setStatus(value.error, true);
    return;
  }
  setStatus("");
  if (adding) {
    // The new row carries its own fetch error, if any; the form is ready for another.
    adding = false;
    $("cal-form").reset();
  }
  renderCalendars(value?.calendars);
  send({ type: "morning" }); // the day's events now include (or lose) this calendar's
}

seam.socket.on("calendars.list", calendarsListed);

export function initCalendars(sendFn) {
  send = sendFn;
  $("cal-plus").onclick = () => {
    const open = $("cal-manage").hidden;
    $("cal-manage").hidden = !open;
    $("cal-plus").setAttribute("aria-expanded", String(open));
    if (open) $("cal-name").focus();
  };
  $("cal-form").onsubmit = (e) => {
    e.preventDefault();
    const f = e.target.elements;
    adding = send({ type: "calendars.add", name: f.name.value, address: f.address.value });
    setStatus(adding ? "Fetching…" : "Not connected to surface.");
  };
}
