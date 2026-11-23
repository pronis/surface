/* Messages: Cinny, a ready-made Matrix web client, shown over the #chat dialog. This
   module places it and owns the one hand-off it needs: signing Cinny in as the owner
   without the page ever holding the Matrix token or password.

   In the HAI window (the `hai` message handler exists) Cinny is a view of its own,
   outside this document, because WebKitGTK keeps a cross-origin frame's storage in
   memory only and Cinny would sign in as a new device on every restart (D.81). The
   empty #chat-frame is then only a marker: on open, resize and close this posts the
   window {cinny: {base, rect: [x, y, w, h] | null}} (device pixels, null to hide) and
   the window places its view there. A room to open is {cinny: {hash}}; a clicked Messages
   notice opens its message through `window.openMessages(path)`, or `?messages=<path>` on
   the cockpit's first load (hai_window.py `open_messages`). Sign-in: Cinny's
   /hai-start.html asks the window, which calls `window.haiChat.signIn()`; that mints
   the token and posts {cinny: {token}} or {cinny: {off}} back, and the window hands it
   to the start page. In a plain browser there is no window, so the frame is a real
   iframe and the same hand-off runs over postMessage, as below.

   Contract with Cinny's own origin (default http://127.0.0.1:18708, `?cinny=` overrides):
   its /hai-start.html goes straight to Cinny when already signed in, else asks to be
   signed in. We then ask the gateway's `/matrix` socket
   (matrix_tunnel.py, which adds the owner's token and answers the password stage) for
   a one-time login token and give it back to that page only (the frame: postMessage
   {type:"hai-cinny:token", token} to that origin; or {type:"hai-cinny:off", reason}
   when Messages is off or anything failed). A token is minted only on request, never
   logged, and the socket is closed straight after.

   A second Cinny (B11, the owner's own Matrix account) runs on its own origin, default
   http://127.0.0.1:18709 (`?cinny_other=` overrides): no hai-start.html, so no sign-in
   is ever handed to it, a free homeserver field, and in the window a view of its own so
   both stay signed in. A switcher in the dialog shows only once setup says the owner has
   such an account (`window.haiChat.setOther`); the choice persists in localStorage. The
   window makes that view at start too (setup's `matrix_other` answer), so the account
   syncs from boot and its own notifications land as the window's cards; a card's click
   is `openMessages("other:")`.

   The frame loads on the first open of the dialog, never at page start. Only a
   message whose source is the frame's window and whose origin is Cinny's is believed.
   The unread dot on #chat-toggle is the gateway's (`matrix.unread`, app.js): messages
   not seen here yet, cleared by opening this dialog (`matrix.opened`). Cinny sends
   its own read receipts.

   Dropped by the owner's decision (2026-10-10) with the hand-written panel: the
   IndexedDB outbox for messages typed while the server is down, the no-device warning,
   custom decrypt-failure wording and the "no composer in an unencrypted room" rule.

   The dialog closes on Escape for free (a native <dialog> cancels on Escape by
   itself) and on a click outside it, which lands on the dialog element's backdrop,
   as #reader does. keyboard.js's MutationObserver on `[open]` claims/frees the
   page's keyboard for any dialog, this one included. */

const $ = (id) => document.getElementById(id);

const qs = new URLSearchParams(location.search);
const cinnyBase = (qs.get("cinny") || "http://127.0.0.1:18708").replace(/\/$/, "");
const cinnyOrigin = new URL(cinnyBase, location.href).origin;
// The other account's origin is the same host one port up (18709 beside 18708).
const otherBase = (qs.get("cinny_other") || (() => {
  const u = new URL(cinnyBase, location.href);
  u.port = "18709";
  return u.origin;
})()).replace(/\/$/, "");
const ACCOUNT_KEY = "hai.messages.account";

/** One frame over a fresh `/matrix` socket; resolves with the gateway's reply frame. */
function send(frame) {
  const url = (qs.get("gw") || "ws://127.0.0.1:18700").replace(/\/$/, "") + "/matrix";
  let token = qs.get("token") || "";
  try { token = localStorage.getItem("hai.token") || token; } catch { /* private window */ }
  token = window.haiToken || token;
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(url);
    let settled = false;
    const end = (fn, v) => { if (settled) return; settled = true; ws.close(); fn(v); };
    ws.onopen = () => ws.send(JSON.stringify({ token }));
    ws.onerror = () => end(reject, new Error("The Messages server could not be reached."));
    ws.onclose = () => end(reject, new Error("The Messages connection closed."));
    ws.onmessage = (ev) => {
      const m = JSON.parse(ev.data);
      if (m.type === "matrix.off") return end(reject, new Error(m.reason || "Messages is not set up on this box."));
      if (m.type === "matrix.ready") return ws.send(JSON.stringify({ id: "1", ...frame }));
      if (m.id === "1") end(resolve, m);
    };
  });
}

const ask = (method, path, body) => send({ method, path, body, contentType: "application/json" });

/** A bridges operation (gateway bridges.py); resolves with its result, throws its sentence. */
async function bridgeOp(op, extra = {}) {
  const r = await send({ op, ...extra });
  if (r.error) throw new Error(r.error);
  return r.result;
}

const hosted = Boolean(window.webkit?.messageHandlers?.hai);
const toWindow = (cinny) => window.webkit.messageHandlers.hai.postMessage({ cinny });

/** A one-time Matrix login token: {token}, or {off: sentence} when it could not be had. */
async function mint() {
  try {
    const r = await ask("POST", "/_matrix/client/v1/login/get_token", "{}");
    if (r.error) throw new Error("The Messages server did not answer.");
    if (r.status !== 200) throw new Error(`The Messages server refused to sign Cinny in (HTTP ${r.status}).`);
    const loginToken = JSON.parse(r.body).login_token;
    if (!loginToken) throw new Error("The Messages server gave no sign-in token.");
    return { token: loginToken };
  } catch (err) {
    return { off: err.message || "Messages could not sign in." };
  }
}

async function signInFrame(frame) {
  const a = await mint();
  frame.contentWindow?.postMessage(
    a.token ? { type: "hai-cinny:token", token: a.token } : { type: "hai-cinny:off", reason: a.off }, cinnyOrigin);
}

/** Called by the window when Cinny's start page asks to be signed in. */
const chatState = { other: false, account: "hai", onChange: () => {} };
try { if (localStorage.getItem(ACCOUNT_KEY) === "other") chatState.account = "other"; } catch { /* private window */ }
window.haiChat = {
  signIn: async () => toWindow(await mint()),
  /** Setup's answer to "Do you already have a Matrix account?". */
  setOther: (on) => { chatState.other = Boolean(on); chatState.onChange(); },
};
/** The account whose Cinny is showing: the other only while setup says it exists. */
const setAccount = (account) => {
  if (chatState.account === account) return;
  chatState.account = account;
  try { localStorage.setItem(ACCOUNT_KEY, account); } catch { /* private window */ }
  chatState.onChange();
};
const activeBase = () => (chatState.other && chatState.account === "other" ? otherBase : cinnyBase);

const RISK = { low: "Low risk", medium: "Medium risk", high: "High risk", unavailable: "Unavailable" };

/** The B9 briefing's headings, in the order the owner reads them before Install. */
const BRIEFING = [
  ["sees", "What the service sees"], ["bans", "Reported bans"], ["triggers", "What triggers trouble"],
  ["we_do", "What HAI OS does"], ["stored", "What is kept on this box"], ["if_wrong", "If it goes wrong"],
];

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}

/** Said before any login QR is shown (docs/MESSAGING.md B7): the bridge cannot know whose phone scans it. */
const LINK_SAFETY = [
  "Link only your own account.",
  "Never scan a QR code that someone sent you, or one shown anywhere other than the chat this panel opens.",
  "Linking someone else's account without their consent is illegal interception.",
  "After linking, open the linked-devices list on your phone and remove any device you do not recognise. This box's link is named \"HAI OS\" followed by its server name.",
];
/** Owner choices a network offers at install (the row's `choices`), unticked unless said. */
const CHOICE_LABELS = {
  "auto-request-media": "Also ask my phone to re-send old photos and videos WhatsApp no longer keeps (uses the phone's battery and data)",
  "more-history": "Load the last 1000 messages of each chat instead of 50 (the first sync takes longer; a chat keeps the history it was linked with)",
};
/** What a credential field asks for (the row's `missing`); the bridge cannot start without it. */
const CREDENTIAL_LABELS = {
  api_id: "Your api_id (a number, from my.telegram.org/apps)",
  api_hash: "Your api_hash (32 letters and digits, from the same page)",
};
const RELINK_NOTE = "Linking again and again can get an account flagged for spam and deactivated; WhatsApp has done this to bridge users. Use Sign in again only when the bridge has reported that it was logged out.";

/** "Connect a network" (docs/MESSAGING.md B3): a view in the dialog, over the frame.
    Install is a background job on the gateway (bridges.py): this view only starts it and
    polls the list, so closing the dialog never stops an install. Returns `resume`, and
    `openPath` to show a Cinny route over this view. */
function initConnect(root, frame) {
  const view = $("connect");
  const toggle = $("chat-connect");
  let mode = "list", timer = 0, shown = "", flash = "";
  const show = (on) => { view.hidden = !on; frame.hidden = on; toggle.textContent = on ? "Back to messages" : "Connect a network"; };
  const openPath = (path) => {
    setAccount("hai"); // the bridges' rooms are the HAI account's
    if (hosted) toWindow({ hash: path }); else frame.src = `${cinnyBase}/#${path}`;
    show(false);
  };
  const openRoom = (room) => openPath(`/direct/${encodeURIComponent(room)}/`);
  const fail = (box, err) => { box.textContent = err.message || "Something went wrong."; box.className = "connect-status bad"; };
  const act = (key, label, onClick) => {
    const b = el("button", "connect-act", label);
    b.type = "button"; b.dataset.focus = key;
    b.addEventListener("click", onClick);
    return b;
  };

  /** Open the bot's DM in Cinny; `login` also sends the login command. */
  async function openBot(r, login) {
    flash = "";
    try { openRoom((await bridgeOp("bridges.open", { net: r.key, login })).room); }
    catch (err) { flash = err.message; list(true); }
  }

  const safety = () => {
    const ul = el("ul", "connect-safety");
    for (const t of LINK_SAFETY) ul.append(el("li", "connect-warning", t));
    return ul;
  };

  /** What the owner reads before the login command is sent (first Open, or Sign in again). */
  function confirmLink(r, relink) {
    clearTimeout(timer);
    mode = "detail";
    const back = el("button", "connect-back", "All networks");
    back.type = "button";
    back.addEventListener("click", () => list());
    const go = el("button", "connect-go",
      r.qr === false ? "I understand, start signing in" : "I understand, show the QR code");
    go.type = "button"; go.dataset.focus = `${r.key}:confirm`;
    go.addEventListener("click", () => openBot(r, true));
    view.replaceChildren(back, el("h3", null, `Link your ${r.name} account`), safety());
    if (relink) view.append(el("p", "connect-warning", RELINK_NOTE));
    view.append(go);
    go.focus();
  }

  function draw(rows) {
    const had = document.activeElement;
    const keep = had && view.contains(had) ? had.dataset.focus : null;
    const status = el("p", `connect-status${flash ? " bad" : ""}`, flash);
    status.setAttribute("role", "status");
    view.replaceChildren(el("h3", null, "Connect a network"),
      el("p", "connect-note", "Each network runs as a bridge on this box. Pick one to see what it risks before you install it. Installing carries on if you close this window."), status);
    const ul = el("ul", "connect-list");
    for (const r of rows) {
      const b = el("button", "connect-row");
      b.type = "button";
      b.dataset.net = r.key; b.dataset.focus = `${r.key}:row`;
      b.disabled = !r.installable;
      b.append(el("span", "connect-name", r.name), el("span", `risk risk-${r.risk}`, RISK[r.risk] || r.risk));
      if (r.enabled) b.append(el("span", "connect-on", "Connected"));
      if (!r.installable) b.append(el("span", "connect-why", r.reason));
      if (r.state === "failed") b.append(el("span", "connect-why bad", r.error));
      if (r.broken) b.append(el("span", "connect-why bad", r.broken));
      b.addEventListener("click", () => detail(r));
      const li = el("li", "connect-item");
      li.append(b);
      if (r.state === "installing") {
        const w = el("button", "connect-act", "Installing…");
        w.type = "button"; w.disabled = true; w.dataset.focus = `${r.key}:act`; w.setAttribute("aria-busy", "true");
        li.append(w);
      } else if (r.enabled && r.missing?.length) {
        li.append(act(`${r.key}:act`, "Add your key", () => detail(r)));
      } else if (r.enabled) {
        li.append(act(`${r.key}:act`, "Open", () => r.login === true ? confirmLink(r, false) : openBot(r, false)));
        if (!r.login) li.append(act(`${r.key}:again`, "Sign in again", () => confirmLink(r, true)));
      } else if (r.installable) {
        li.append(act(`${r.key}:act`, r.state === "failed" ? "Retry" : "Install", () => detail(r)));
      }
      ul.append(li);
    }
    view.append(ul);
    if (keep) view.querySelector(`[data-focus="${keep}"]`)?.focus();
  }

  const again = () => {
    timer = setTimeout(() => { if (mode === "list" && !view.hidden && root.open) list(true); }, 2000);
  };

  /** `quiet`: redraw only when the rows changed, and keep the focus where it was. */
  async function list(quiet = false) {
    clearTimeout(timer);
    mode = "list";
    if (!quiet) { flash = ""; view.replaceChildren(el("p", "connect-note", "Loading the networks…")); }
    let rows;
    try { rows = await bridgeOp("bridges.list"); } catch (err) {
      if (quiet) return again();
      const p = el("p"); view.replaceChildren(p); return fail(p, err);
    }
    if (mode !== "list") return;
    const key = JSON.stringify(rows);
    if (!quiet || key !== shown || flash) { shown = key; draw(rows); }
    if (rows.some((r) => r.state === "installing")) again();
  }

  /** One labelled section per briefing key. Text only; an http(s) URL becomes a link element. */
  function briefing(b) {
    const box = el("div", "connect-briefing");
    for (const [key, heading] of BRIEFING) {
      if (!b?.[key]) continue;
      const p = el("p", "connect-warning");
      for (const part of b[key].split(/(https?:\/\/[^\s),]*[^\s),.])/)) {
        if (/^https?:\/\//.test(part)) {
          const a = el("a", null, part);
          a.href = part; a.target = "_blank"; a.rel = "noopener";
          p.append(a);
        } else p.append(part);
      }
      box.append(el("h5", null, heading), p);
    }
    return box;
  }

  function detail(r) {
    clearTimeout(timer);
    mode = "detail";
    const back = el("button", "connect-back", "All networks");
    back.type = "button";
    back.addEventListener("click", () => list());
    const status = el("p", "connect-status");
    status.setAttribute("role", "status");
    const link = el("a", null, "The terms this rests on");
    link.href = r.source; link.target = "_blank"; link.rel = "noopener";
    view.replaceChildren(back, el("h3", null, r.name), el("span", `risk risk-${r.risk}`, RISK[r.risk] || r.risk),
      el("p", "connect-warning", r.warning), link, briefing(r.briefing), el("h4", null, "Before you link"), safety());
    if (r.note) view.append(el("p", "connect-note", r.note));
    if (r.needs) view.append(el("p", "connect-note", r.needs));
    const missing = r.missing || [];
    if ((r.enabled && !missing.length) || r.state === "installing") {
      view.append(el("p", "connect-on", r.enabled ? "Connected" : "Installing… you can close this window."));
      return;
    }
    const go = el("button", "connect-go", r.enabled ? "Save and start" : "Install");
    go.type = "button";
    let ack = null;
    const fields = {};
    const ready = () => { go.disabled = (ack && !ack.checked) || Object.values(fields).some((f) => !f.value.trim()); };
    if (r.risk === "high") {
      const label = el("label", "connect-ack");
      ack = el("input");
      ack.type = "checkbox"; ack.id = "connect-ack";
      label.append(ack, " I understand my account could be restricted or banned");
      ack.addEventListener("change", ready);
      view.append(label);
    }
    for (const name of missing) {
      const label = el("label", "connect-field", CREDENTIAL_LABELS[name] || name);
      const input = el("input");
      input.type = name.includes("hash") ? "password" : "text";
      input.autocomplete = "off"; input.spellcheck = false; input.dataset.credential = name;
      input.addEventListener("input", ready);
      label.append(input);
      view.append(label);
      fields[name] = input;
    }
    ready();
    const options = {};
    for (const name of r.choices || []) {
      const label = el("label", "connect-ack");
      const box = el("input");
      box.type = "checkbox"; box.dataset.choice = name;
      label.append(box, ` ${CHOICE_LABELS[name] || name}`);
      view.append(label);
      box.addEventListener("change", () => { options[name] = box.checked; });
    }
    view.append(go, status);
    go.addEventListener("click", async () => {
      go.disabled = true;
      status.className = "connect-status";
      try {
        const credentials = Object.fromEntries(Object.entries(fields).map(([n, f]) => [n, f.value.trim()]));
        await bridgeOp("bridges.install", { net: r.key, options, ...(missing.length ? { credentials } : {}) });
        list();
      } catch (err) { fail(status, err); go.disabled = false; }
    });
  }

  toggle.addEventListener("click", () => { if (view.hidden) { show(true); list(); } else show(false); });
  return { resume: () => { if (!view.hidden && mode === "list") list(true); }, openPath };
}

export function initChat() {
  const root = $("chat");
  const frame = $("chat-frame");
  const { resume, openPath } = initConnect(root, frame);
  $("chat-close")?.addEventListener("click", () => root.close());
  root.addEventListener("click", (e) => { if (e.target === root) root.close(); });
  window.addEventListener("message", (ev) => {
    if (ev.source !== frame.contentWindow || ev.origin !== cinnyOrigin) return;
    if (ev.data?.type === "hai-cinny:login") signInFrame(frame);
  });
  /** Tell the window where the dialog's content is, or that it is gone. */
  let placed = "";
  const place = () => {
    if (!hosted) return;
    const r = frame.getBoundingClientRect();
    const d = window.devicePixelRatio || 1;
    const rect = root.open && r.width > 0 && r.height > 0
      ? [r.x, r.y, r.width, r.height].map((v) => Math.max(0, Math.round(v * d))) : null;
    const key = JSON.stringify(rect);
    if (key === placed) return;
    placed = key;
    toWindow({ base: activeBase(), rect });
  };
  // The switcher (B11): one button naming the account it would switch to.
  const switcher = el("button", null, "");
  switcher.type = "button";
  switcher.id = "chat-account";
  $("chat-connect")?.before(switcher);
  let shownBase = activeBase();
  chatState.onChange = () => {
    const on = activeBase() === otherBase;
    switcher.hidden = !chatState.other;
    switcher.textContent = on ? "HAI account" : "My other Matrix account";
    switcher.title = on ? "Switch back to the HAI account" : "Switch to your own Matrix account";
    if (activeBase() === shownBase) return;
    shownBase = activeBase();
    placed = "";
    place();
    // A plain browser has one frame: point it at the other origin, which has no start page.
    if (!hosted && frame.getAttribute("src")) {
      frame.src = on ? `${otherBase}/` : `${cinnyBase}/hai-start.html`;
    }
  };
  switcher.addEventListener("click", () => {
    setAccount(activeBase() === otherBase ? "hai" : "other");
  });
  chatState.onChange();
  new ResizeObserver(place).observe(frame);
  window.addEventListener("resize", place);
  root.addEventListener("close", place);
  // The window hides the Messages view when the cockpit closes to the orb and
  // drops what the hidden page says; on return the page says where it is again.
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") { placed = ""; place(); }
  });
  $("chat-toggle")?.addEventListener("click", () => {
    if (!root.open) { root.showModal(); resume(); }
    if (hosted) place();
    else if (!frame.getAttribute("src")) {
      frame.src = activeBase() === otherBase ? `${otherBase}/` : `${cinnyBase}/hai-start.html`;
    }
  });
  /** A Messages notice clicked (its toast, or its Activity row): Messages, on that
      message. `path` is matrix_notify's Cinny route, a hash path only, or "other:" for
      the other account's own notification (the window hands the click on to Cinny). */
  window.openMessages = (path) => {
    if (typeof path !== "string") return;
    if (path === "other:") {
      if (!chatState.other) return;
      setAccount("other");
      $("chat-toggle")?.click();
      return;
    }
    if (!path.startsWith("/")) return;
    $("chat-toggle")?.click();
    openPath(path);
  };
  /** A person in the tailnet list (tailnet.js): Messages, on their DM. `servers` are their
      machines' MagicDNS names, `matrix` the address people.json names; throws the gateway's sentence when no account is known. */
  window.openPerson = async (servers, matrix) => {
    const { room } = await bridgeOp("people.open", matrix ? { servers, matrix } : { servers });
    $("chat-toggle")?.click();
    openPath(`/direct/${encodeURIComponent(room)}/`);
  };
  if (qs.get("messages")) window.openMessages(qs.get("messages"));
}
