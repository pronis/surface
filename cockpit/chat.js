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

/** One request over a fresh `/matrix` socket; resolves with the gateway's reply frame. */
function ask(method, path, body) {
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
      if (m.type === "matrix.ready") {
        return ws.send(JSON.stringify({ id: "1", method, path, body, contentType: "application/json" }));
      }
      if (m.id === "1") end(resolve, m);
    };
  });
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

export function initChat() {
  const root = $("chat");
  const frame = $("chat-frame");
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
