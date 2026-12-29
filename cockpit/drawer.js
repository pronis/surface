/* The drawer beside the Morning page's clock: tabs, each with a handle beside the clock.

   Core's own tab is the Calendar of the next fortnight (`prospects.calendar` <- CUSTOM
   {days, unreadable, profile}); an addon adds more with `seam.drawer.addTab`, the way the
   prospecting addon adds Events and News. A tab is {id, label, title, handle, pane, show}:
   `pane` the element it shows, `show` called each time it is brought up (to ask for fresh
   data). A click on a handle opens the drawer there and the handles hide, its tabs being the
   same list; × brings them back. The clock's own click (the morning sequence) is not touched. */

import { openEvent, pressable } from "./calendars.js";
import { seam } from "./seam.js";
import { sendQuiet } from "./wire.js";

const $ = (id) => document.getElementById(id);

const node = (tag, cls, text) => {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text != null) el.textContent = text;
  return el;
};

function link(href, text, cls) {
  const a = node("a", cls, text);
  if (!/^https?:\/\//i.test(String(href))) return a;
  a.href = href;
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  return a;
}

function day(iso) {
  if (!iso) return "";
  const d = new Date(`${String(iso).slice(0, 10)}T12:00:00`);
  return Number.isNaN(d.getTime()) ? String(iso)
    : d.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" });
}

const tabs = []; // {id, show, pane, handle, tab}
let current = "calendar";

function showTab(id) {
  current = id;
  const open = !$("news-drawer").hidden;
  for (const t of tabs) {
    const on = t.id === id;
    t.handle.setAttribute("aria-expanded", String(open && on));
    t.tab.classList.toggle("on", on);
    t.tab.setAttribute("aria-selected", String(on));
    t.pane.hidden = !on;
  }
  tabs.find((t) => t.id === id)?.show?.();
}

function setOpen(on, id) {
  const drawer = $("news-drawer");
  // The handles hide while it is open, so keyboard focus crosses to the tab and back.
  const had = document.activeElement;
  const moves = on ? $("drawer-handles").contains(had) : drawer.contains(had);
  drawer.hidden = !on;
  $("dawn").classList.toggle("drawer-open", on);
  if (on) showTab(id || current);
  else for (const t of tabs) t.handle.setAttribute("aria-expanded", "false");
  if (moves) tabs.find((t) => t.id === current)?.[on ? "tab" : "handle"].focus();
}

function register(spec) {
  const handle = node("button", "news-open", spec.handle || spec.label);
  handle.type = "button";
  handle.id = `${spec.id}-open`;
  handle.dataset.tab = spec.id;
  handle.setAttribute("aria-expanded", "false");
  handle.setAttribute("aria-controls", "news-drawer");
  if (spec.title) handle.title = spec.title;
  const tab = node("button", "reader-tab", spec.label);
  tab.type = "button";
  tab.setAttribute("role", "tab");
  tab.setAttribute("aria-selected", "false");
  tab.dataset.tab = spec.id;
  spec.pane.hidden = true;
  // The Calendar's markup is in the page itself, so a tab added before it keeps its place
  // whichever of the two scripts ran first.
  $("calendar-open").before(handle);
  document.querySelector('#drawer-tabs [data-tab="calendar"]').before(tab);
  $("drawer-calendar").before(spec.pane);
  const entry = { id: spec.id, show: spec.show, pane: spec.pane, handle, tab };
  tabs.push(entry);
  handle.onclick = () => (!$("news-drawer").hidden && current === spec.id ? setOpen(false) : setOpen(true, spec.id));
  tab.onclick = () => showTab(spec.id);
  document.dispatchEvent(new CustomEvent("pronis:drawer-tabs"));
}

seam.drawer = {
  /** An addon's tab, shown before the Calendar so the handles keep their order. */
  addTab: (spec) => register(spec),
};

function renderCalendar(value) {
  const note = $("drawer-unreadable");
  const names = value.unreadable || [];
  note.textContent = !value.profile ? "No Thunderbird profile was found and no calendar was added, so no calendar is read."
    : names.length ? `These calendars are not on disk: ${names.join(", ")}. In Thunderbird, right-click the calendar → Properties → tick Offline support.` : "";
  note.hidden = !note.textContent;
  const items = [];
  for (const d of value.days || []) {
    items.push(node("li", "mail-section", day(d.date)));
    if (!d.events.length) items.push(node("li", "drawer-none", "nothing"));
    for (const e of d.events) {
      const li = node("li", `news-item${e.suggested ? " kept" : ""}`);
      const top = node("div", "news-top");
      top.append(node("span", "news-score drawer-time", e.all_day ? "all day" : e.start || ""),
        e.url ? link(e.url, e.title, "news-title") : node("span", "news-title", e.title));
      li.append(top);
      // A suggestion has no calendar details: its title is the link to its page instead.
      if (!e.suggested) pressable(li, () => openEvent(e, [day(d.date), e.all_day ? "all day" : `${e.start}–${e.end}`].join(" · ")));
      const facts = [e.suggested && "from Prospects", e.clash && `clashes with ${e.clash}`].filter(Boolean).join(" · ");
      if (facts) li.append(node("div", "news-feed", facts));
      items.push(li);
    }
  }
  $("drawer-days").replaceChildren(...(items.length ? items : [node("li", "empty", "Nothing on the calendar.")]));
}

/** app.js: the `prospects.calendar` frame. */
function calendarFrame(value) {
  if (value && value.error) {
    $("drawer-days").replaceChildren(node("li", "empty", value.error));
    return;
  }
  renderCalendar(value);
}

export function initDrawer() {
  const entry = { id: "calendar", show: () => sendQuiet({ type: "prospects.calendar" }), pane: $("drawer-calendar"),
    handle: $("calendar-open"), tab: document.querySelector('#drawer-tabs [data-tab="calendar"]') };
  tabs.push(entry);
  entry.handle.onclick = () => (!$("news-drawer").hidden && current === "calendar" ? setOpen(false) : setOpen(true, "calendar"));
  entry.tab.onclick = () => showTab("calendar");
  $("news-close").onclick = () => setOpen(false);
}

seam.socket.on("prospects.calendar", calendarFrame);
