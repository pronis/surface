/* The calendars HAI OS keeps itself, managed from the Morning page's Agenda panel
   (src/hai_surface/calendars.py). The panel lists them under its "Calendars" line; the
   "+" opens an inline form (a name and an iCal address); each row removes in two clicks.

   Wire shape:
     <- morning.read's today.calendars: [{id, name, host, fetched, error}]
     -> {"type":"calendars.add", name, address}   -> {"type":"calendars.remove", id}
     <- CUSTOM calendars.list {calendars:[...]} | {error}

   The address can carry a secret token, so the page never gets it back: only the host.
   Everything shown is textContent. No confirm()/alert()/prompt(): they freeze WebKitGTK. */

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
    setStatus(send({ type: "calendars.remove", id: c.id }) ? "Removing…" : "Not connected to hai-surface.");
    return;
  }
  for (const other of document.querySelectorAll("#cal-list .armed")) other.classList.remove("armed");
  armed = c.id;
  button.classList.add("armed");
  clearTimeout(armTimer);
  armTimer = setTimeout(() => { armed = null; button.classList.remove("armed"); }, 3000);
}

export function renderCalendars(list) {
  const rows = (list || []).map((c) => {
    const li = node("li", "cal-row");
    li.dataset.id = c.id;
    const top = node("div", "cal-top");
    const del = node("button", "cal-del", "×");
    del.type = "button";
    del.title = `Remove ${c.name}`;
    del.onclick = () => remove(c, del);
    top.append(node("b", "cal-name", c.name), del);
    li.append(top, node("div", "cal-meta", `${c.host} · ${fetchedText(c.fetched)}`));
    if (c.error) li.append(node("div", "cal-error", c.error));
    return li;
  });
  $("cal-list").replaceChildren(...rows);
}

/** The reply to an add or a remove. */
export function calendarsListed(value) {
  if (value?.error) {
    adding = false;
    setStatus(value.error, true);
    return;
  }
  setStatus("");
  if (adding) {
    // The new row carries its own fetch error, if any; the form has done its job.
    adding = false;
    $("cal-form").reset();
    $("cal-form").hidden = true;
    $("cal-plus").setAttribute("aria-expanded", "false");
  }
  renderCalendars(value?.calendars);
  send({ type: "morning" }); // the day's events now include (or lose) this calendar's
}

export function initCalendars(sendFn) {
  send = sendFn;
  $("cal-plus").onclick = () => {
    const open = $("cal-form").hidden;
    $("cal-form").hidden = !open;
    $("cal-plus").setAttribute("aria-expanded", String(open));
    if (open) $("cal-name").focus();
  };
  $("cal-form").onsubmit = (e) => {
    e.preventDefault();
    const f = e.target.elements;
    adding = send({ type: "calendars.add", name: f.name.value, address: f.address.value });
    setStatus(adding ? "Fetching…" : "Not connected to hai-surface.");
  };
}
