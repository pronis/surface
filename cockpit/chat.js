/* Messages: Cinny, a ready-made Matrix web client, in an iframe inside the #chat
   dialog. This module owns that iframe and the one hand-off it needs: signing Cinny
   in as the owner without the page ever holding the Matrix token or password.

   Contract with Cinny's own origin (default http://127.0.0.1:18708, `?cinny=` overrides):
   its /hai-start.html goes straight to Cinny when already signed in, else posts
   {type:"hai-cinny:login"} to its parent. We then ask the gateway's `/matrix` socket
   (matrix_tunnel.py, which adds the owner's token and answers the password stage) for
   a one-time login token, and post {type:"hai-cinny:token", token} back to that
   origin only; or {type:"hai-cinny:off", reason} when Messages is off or anything
   failed. A token is minted only on request, never logged, and the socket is closed
   straight after.

   The frame loads on the first open of the dialog, never at page start. Only a
   message whose source is the frame's window and whose origin is Cinny's is believed.
   The unread dot on #chat-toggle is the gateway's (`matrix.unread`, app.js); Cinny
   sends its own read receipts.

   Dropped by the owner's decision (2026-10-10) with the hand-written panel: the
   IndexedDB outbox for messages typed while the server is down, the no-device warning,
   custom decrypt-failure wording and the "no composer in an unencrypted room" rule.

   The dialog closes on Escape and on a click outside it for free: a native <dialog>
   cancels on Escape by itself, and keyboard.js's MutationObserver on `[open]`
   claims/frees the page's keyboard for any dialog, this one included. */

const $ = (id) => document.getElementById(id);

const qs = new URLSearchParams(location.search);
const cinnyBase = (qs.get("cinny") || "http://127.0.0.1:18708").replace(/\/$/, "");
const cinnyOrigin = new URL(cinnyBase, location.href).origin;

/** One frame over a fresh `/matrix` socket; resolves with the gateway's reply frame. */
function send(frame) {
  const url = (qs.get("gw") || "ws://127.0.0.1:18700").replace(/\/$/, "") + "/matrix";
  let token = qs.get("token") || "";
  try { token = localStorage.getItem("hai.token") || token; } catch { /* private window */ }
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

async function signIn(frame) {
  const reply = (msg) => frame.contentWindow?.postMessage(msg, cinnyOrigin);
  try {
    const r = await ask("POST", "/_matrix/client/v1/login/get_token", "{}");
    if (r.error) throw new Error("The Messages server did not answer.");
    if (r.status !== 200) throw new Error(`The Messages server refused to sign Cinny in (HTTP ${r.status}).`);
    const loginToken = JSON.parse(r.body).login_token;
    if (!loginToken) throw new Error("The Messages server gave no sign-in token.");
    reply({ type: "hai-cinny:token", token: loginToken });
  } catch (err) {
    reply({ type: "hai-cinny:off", reason: err.message || "Messages could not sign in." });
  }
}

const RISK = { low: "Low risk", medium: "Medium risk", high: "High risk", unavailable: "Unavailable" };

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}

/** "Connect a network" (docs/MESSAGING.md B3): a view in the dialog, over the frame. */
function initConnect(root, frame) {
  const view = $("connect");
  const toggle = $("chat-connect");
  const show = (on) => { view.hidden = !on; frame.hidden = on; toggle.textContent = on ? "Back to messages" : "Connect a network"; };
  const openRoom = (room) => {
    frame.src = `${cinnyBase}/#/direct/${encodeURIComponent(room)}/`;
    show(false);
  };
  const fail = (box, err) => { box.textContent = err.message || "Something went wrong."; box.className = "connect-status bad"; };

  async function list() {
    view.replaceChildren(el("p", "connect-note", "Loading the networks…"));
    let rows;
    try { rows = await bridgeOp("bridges.list"); } catch (err) { const p = el("p"); view.replaceChildren(p); return fail(p, err); }
    view.replaceChildren(el("h3", null, "Connect a network"),
      el("p", "connect-note", "Each network runs as a bridge on this box. Pick one to see what it risks before you connect."));
    const ul = el("ul", "connect-list");
    for (const r of rows) {
      const b = el("button", "connect-row");
      b.type = "button";
      b.dataset.net = r.key;
      b.disabled = !r.installable;
      b.append(el("span", "connect-name", r.name), el("span", `risk risk-${r.risk}`, RISK[r.risk] || r.risk));
      if (r.enabled) b.append(el("span", "connect-on", "Connected"));
      if (!r.installable) b.append(el("span", "connect-why", r.reason));
      b.addEventListener("click", () => detail(r));
      const li = el("li");
      li.append(b);
      ul.append(li);
    }
    view.append(ul);
  }

  function detail(r) {
    const back = el("button", "connect-back", "All networks");
    back.type = "button";
    back.addEventListener("click", list);
    const status = el("p", "connect-status");
    status.setAttribute("role", "status");
    const link = el("a", null, "The terms this rests on");
    link.href = r.source; link.target = "_blank"; link.rel = "noopener";
    view.replaceChildren(back, el("h3", null, r.name), el("span", `risk risk-${r.risk}`, RISK[r.risk] || r.risk),
      el("p", "connect-warning", r.warning), link);
    if (r.note) view.append(el("p", "connect-note", r.note));
    if (r.needs) view.append(el("p", "connect-note", r.needs));
    const go = el("button", "connect-go", r.enabled ? "Open the chat with the bot" : "Connect");
    go.type = "button";
    if (r.enabled) {
      view.append(el("p", "connect-on", "Connected"));
    } else if (r.risk === "high") {
      const label = el("label", "connect-ack");
      const box = el("input");
      box.type = "checkbox"; box.id = "connect-ack";
      label.append(box, " I understand my account could be restricted or banned");
      go.disabled = true;
      box.addEventListener("change", () => { go.disabled = !box.checked; });
      view.append(label);
    }
    view.append(go, status);
    go.addEventListener("click", async () => {
      go.disabled = true;
      status.className = "connect-status";
      try {
        if (!r.enabled) {
          status.textContent = "Connecting… the first time this downloads the bridge.";
          await bridgeOp("bridges.enable", { net: r.key });
        }
        status.textContent = "Opening the chat with the bot…";
        const { room } = await bridgeOp("bridges.open", { net: r.key, login: !r.enabled });
        openRoom(room);
      } catch (err) { fail(status, err); go.disabled = false; }
    });
  }

  toggle.addEventListener("click", () => { if (view.hidden) { show(true); list(); } else show(false); });
}

export function initChat() {
  const root = $("chat");
  const frame = $("chat-frame");
  initConnect(root, frame);
  $("chat-close")?.addEventListener("click", () => root.close());
  window.addEventListener("message", (ev) => {
    if (ev.source !== frame.contentWindow || ev.origin !== cinnyOrigin) return;
    if (ev.data?.type === "hai-cinny:login") signIn(frame);
  });
  $("chat-toggle")?.addEventListener("click", () => {
    if (!root.open) root.showModal();
    if (!frame.getAttribute("src")) frame.src = `${cinnyBase}/hai-start.html`;
  });
}
