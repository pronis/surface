/* Messages (D.73): a thin client of our own over matrix-js-sdk and its Rust
   crypto (@matrix-org/matrix-sdk-crypto-wasm), vendored in vendor/matrix/
   (vendor/matrix/build.sh). P2: the panel signs in to the box's own server
   through the gateway's `/matrix` socket (matrix_tunnel.py) — the page holds
   neither the access token nor the password — then cross-signs this device and
   sets up or restores the key backup. P3: room list, timeline and composer;
   every room it creates is encrypted, and an unencrypted room gets no composer.
   This module owns the DOM inside the #chat dialog and
   [data-surface="messages"] only; nothing else on the page imports matrix-js-sdk.

   The dialog closes on Escape and on a click outside it for free: a native
   <dialog> cancels on Escape by itself, and keyboard.js's MutationObserver on
   `[open]` claims/frees the page's keyboard for any dialog on the page, this
   one included — the same mechanism reader.js rides, with no code here. */

const $ = (id) => document.getElementById(id);

let dialog = null;
let booting = null; // the one start-up, reused by every open
let client = null; // one MatrixClient per page
let me = null; // {userId, deviceId}
let secretKey = null; // the recovery key while a bootstrap needs it, else null

// -- the /matrix socket -------------------------------------------------------

let link = null; // Promise<{ws, hello}> of the open socket
const pending = new Map(); // request id -> {resolve, reject}
let nextId = 0;

function connect() {
  if (link) return link;
  const qs = new URLSearchParams(location.search);
  const url = (qs.get("gw") || "ws://127.0.0.1:18700").replace(/\/$/, "") + "/matrix";
  let token = qs.get("token") || "";
  try { token = localStorage.getItem("hai.token") || token; } catch { /* private window */ }
  link = new Promise((resolve, reject) => {
    const ws = new WebSocket(url);
    ws.onopen = () => ws.send(JSON.stringify({ token }));
    ws.onmessage = (ev) => {
      const m = JSON.parse(ev.data);
      if (m.type) return resolve({ ws, hello: m });
      const p = pending.get(m.id);
      if (!p) return;
      pending.delete(m.id);
      if (m.error) p.reject(new TypeError(m.error));
      else p.resolve(m);
    };
    ws.onclose = () => {
      link = null;
      reject(new Error("The Messages connection closed."));
      for (const p of pending.values()) p.reject(new TypeError("The Messages connection closed."));
      pending.clear();
    };
  });
  return link;
}

/** matrix-js-sdk's fetch, carried over the socket. */
async function tunnelFetch(url, init = {}) {
  const { ws } = await connect();
  const u = new URL(url);
  const id = String(++nextId);
  const signal = init.signal;
  const abort = () => new DOMException("The operation was aborted.", "AbortError");
  if (signal?.aborted) throw abort();
  return new Promise((resolve, reject) => {
    const done = () => signal?.removeEventListener("abort", onAbort);
    const onAbort = () => { pending.delete(id); done(); reject(abort()); };
    signal?.addEventListener("abort", onAbort);
    pending.set(id, {
      resolve: (m) => {
        done();
        const empty = [204, 205, 304].includes(m.status);
        resolve(new Response(empty ? null : m.body, {
          status: m.status, headers: { "content-type": m.contentType || "application/json" },
        }));
      },
      reject: (e) => { done(); reject(e); },
    });
    ws.send(JSON.stringify({
      id, method: init.method || "GET", path: u.pathname + u.search,
      body: typeof init.body === "string" ? init.body : null,
      contentType: init.headers instanceof Headers
        ? init.headers.get("content-type") : init.headers?.["Content-Type"],
    }));
  });
}

// -- recovery key -------------------------------------------------------------

const B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz";

/** The 32 key bytes of a typed recovery key (base58, 0x8b01 prefix, parity byte). */
function decodeRecoveryKey(text) {
  let n = 0n;
  for (const c of text.replace(/\s+/g, "")) {
    const d = B58.indexOf(c);
    if (d < 0) throw new Error("That is not a recovery key.");
    n = n * 58n + BigInt(d);
  }
  const bytes = [];
  for (; n > 0n; n >>= 8n) bytes.unshift(Number(n & 255n));
  if (bytes.length !== 35 || bytes[0] !== 0x8b || bytes[1] !== 1
      || bytes.reduce((a, b) => a ^ b, 0) !== 0) throw new Error("That is not a recovery key.");
  return new Uint8Array(bytes.slice(2, 34));
}

// -- the panel ----------------------------------------------------------------

function elements() {
  if (!dialog) {
    dialog = {
      root: $("chat"), status: $("chat-status"), close: $("chat-close"), rooms: $("chat-rooms"),
      key: $("chat-key"), msg: $("chat-key-msg"), code: $("chat-key-code"),
      input: $("chat-key-input"), go: $("chat-key-go"),
      body: $("chat-body"), friend: $("chat-friend"), newGo: $("chat-new-go"),
      newMsg: $("chat-new-msg"), view: $("chat-view"), title: $("chat-title"),
      notice: $("chat-notice"), timeline: $("chat-timeline"), compose: $("chat-input"),
      send: $("chat-send"),
    };
    wireRooms(dialog);
    dialog.close.onclick = () => dialog.root.close();
    // The backdrop is part of the dialog element, so a click lands on it only
    // when it missed the panel — outside-to-close, same as reader.js.
    dialog.root.onclick = (e) => { if (e.target === dialog.root) dialog.root.close(); };
  }
  return dialog;
}

const say = (text) => { elements().status.textContent = text; };

/** Shows the key box: a message, optionally the key to copy down or a field, and one button. */
function ask({ msg, code = "", field = false, label, run }) {
  const e = elements();
  e.key.hidden = false;
  e.msg.textContent = msg;
  e.code.textContent = code;
  e.code.hidden = !code;
  e.input.hidden = !field;
  e.input.value = "";
  e.go.textContent = label;
  e.go.disabled = false;
  e.go.onclick = async () => {
    e.go.disabled = true;
    say("Working…");
    try {
      await run(e.input.value);
      e.key.hidden = true;
      e.code.textContent = "";
      await ready();
    } catch (err) {
      e.go.disabled = false;
      say(human(err));
    }
  };
}

const human = (err) => String(err && err.message ? err.message : err).split("\n")[0];

async function ready() {
  const crypto = client.getCrypto();
  // Our own signature reaches the crypto stack through a keys/query; ask for it fresh.
  await crypto.getUserDeviceInfo([me.userId], true);
  const verified = (await crypto.getDeviceVerificationStatus(me.userId, me.deviceId))?.crossSigningVerified;
  const backup = await crypto.getActiveSessionBackupVersion();
  say(`Signed in as ${me.userId} · this device ${verified ? "verified" : "not verified"}`
    + ` · key backup ${backup ? "on" : "off"}`);
  showRooms();
}

// -- rooms, timeline, composer (P3) ---------------------------------------------

const MXID = /^@[^\s:@]+:[^\s:@/]+(:\d{1,5})?$/;
const ENCRYPTION = { algorithm: "m.megolm.v1.aes-sha2" };
const UNDECRYPTED = "Cannot decrypt this message yet.";

let sdk = null; // the matrixcs namespace
let openRoom = null; // room id shown on the right
let roomsDrawn = false;
let drawTimer = 0;
const encryptedRooms = new Map(); // room id -> bool, asked of the crypto stack once
const exhausted = new Set(); // rooms whose history is all loaded
let loadingHistory = false;

function node(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined) n.textContent = text;
  return n;
}

function directIds() {
  const content = client.getAccountData("m.direct")?.getContent() || {};
  return new Set(Object.values(content).flat());
}

const isDirect = (room) => directIds().has(room.roomId)
  || room.getMember(me.userId)?.events.member?.getContent().is_direct === true;

function showRooms() {
  const e = elements();
  e.body.hidden = false;
  if (!roomsDrawn) {
    roomsDrawn = true;
    const again = () => { clearTimeout(drawTimer); drawTimer = setTimeout(drawAll, 50); };
    for (const ev of [sdk.ClientEvent.Room, sdk.ClientEvent.AccountData, sdk.RoomEvent.Timeline,
      sdk.RoomEvent.Name, sdk.RoomEvent.MyMembership, sdk.RoomEvent.Receipt,
      sdk.RoomEvent.UnreadNotifications, sdk.RoomEvent.LocalEchoUpdated,
      sdk.RoomEvent.TimelineReset, sdk.MatrixEventEvent.Decrypted]) client.on(ev, again);
  }
  drawAll();
}

function roomLabel(room) {
  const name = room.name;
  return name && name !== "Empty room" ? name : room.roomId;
}

function drawAll() {
  drawList();
  drawView();
}

function drawList() {
  const list = elements().rooms;
  const rooms = client.getRooms();
  const invites = rooms.filter((r) => r.getMyMembership() === "invite");
  const joined = rooms.filter((r) => r.getMyMembership() === "join")
    .sort((a, b) => (isDirect(b) - isDirect(a)) || (b.getLastActiveTimestamp() - a.getLastActiveTimestamp()));
  list.replaceChildren();
  for (const room of invites) {
    const row = node("div", "chat-invite");
    row.dataset.room = room.roomId;
    row.append(node("span", "chat-room-name", `Invitation: ${roomLabel(room)}`));
    const accept = node("button", "", "Accept");
    accept.onclick = () => answerInvite(room, true);
    const decline = node("button", "", "Decline");
    decline.onclick = () => answerInvite(room, false);
    row.append(accept, decline);
    list.append(row);
  }
  for (const room of joined) {
    const row = node("button", "chat-room" + (room.roomId === openRoom ? " open" : ""));
    row.type = "button";
    row.dataset.room = room.roomId;
    row.append(node("span", "chat-room-name", roomLabel(room)));
    const unread = room.roomId === openRoom ? 0 : room.getUnreadNotificationCount(sdk.NotificationCountType.Total);
    if (unread > 0) row.append(node("span", "chat-unread", String(unread)));
    row.onclick = () => open(room.roomId);
    list.append(row);
  }
  if (!invites.length && !joined.length) list.append(node("p", "empty", "No rooms yet — start a chat above."));
}

async function answerInvite(room, accept) {
  try {
    if (accept) {
      const direct = isDirect(room);
      const inviter = room.getDMInviter() || room.getMember(me.userId)?.events.member?.getSender();
      await client.joinRoom(room.roomId);
      if (direct && inviter) await addDirect(inviter, room.roomId);
      open(room.roomId);
    } else {
      await client.leave(room.roomId);
      await client.forget(room.roomId).catch(() => {});
    }
  } catch (err) {
    say(`Could not answer the invitation: ${human(err)}`);
  }
}

async function addDirect(userId, roomId) {
  const content = { ...(client.getAccountData("m.direct")?.getContent() || {}) };
  content[userId] = [...new Set([...(content[userId] || []), roomId])];
  await client.setAccountData("m.direct", content);
}

async function open(roomId) {
  openRoom = roomId;
  const e = elements();
  e.view.hidden = false;
  e.compose.value = "";
  if (!encryptedRooms.has(roomId)) {
    encryptedRooms.set(roomId, await client.getCrypto().isEncryptionEnabledInRoom(roomId));
  }
  drawAll();
  e.timeline.scrollTop = e.timeline.scrollHeight;
  const room = client.getRoom(roomId);
  if (room && room.getLiveTimeline().getEvents().length < 20) await history(room);
  e.compose.focus();
}

function whenText(ts) {
  const d = new Date(ts);
  const hm = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
  return d.toDateString() === new Date().toDateString()
    ? hm : `${d.toLocaleDateString([], { day: "numeric", month: "short" })} ${hm}`;
}

function textOf(ev) {
  if (ev.getType() === "m.room.encrypted" || ev.isDecryptionFailure()) return UNDECRYPTED;
  return ev.getContent().body ?? UNDECRYPTED;
}

function drawView() {
  const e = elements();
  const room = openRoom && client.getRoom(openRoom);
  if (!room || room.getMyMembership() !== "join") { e.view.hidden = true; return; }
  e.view.hidden = false;
  e.title.textContent = roomLabel(room);
  const encrypted = encryptedRooms.get(room.roomId) === true;
  e.notice.hidden = encrypted;
  e.notice.textContent = encrypted ? "" : "This room is not encrypted";
  e.compose.disabled = !encrypted;
  e.send.disabled = !encrypted;
  const stick = e.timeline.scrollHeight - e.timeline.scrollTop - e.timeline.clientHeight < 40;
  e.timeline.replaceChildren();
  let last = null;
  for (const ev of room.getLiveTimeline().getEvents()) {
    if (!["m.room.message", "m.room.encrypted"].includes(ev.getType())) continue;
    const row = node("div", "chat-msg");
    const head = node("div", "chat-msg-head");
    head.append(node("span", "chat-msg-who", ev.sender?.name || ev.getSender()),
      node("span", "chat-msg-time", whenText(ev.getTs())));
    row.append(head, node("div", "chat-msg-text", textOf(ev)));
    e.timeline.append(row);
    last = ev;
  }
  if (stick) e.timeline.scrollTop = e.timeline.scrollHeight;
  if (last && !last.isSending() && e.root.open) {
    client.sendReadReceipt(last).catch(() => {});
  }
}

async function history(room) {
  if (loadingHistory || exhausted.has(room.roomId)) return;
  loadingHistory = true;
  const t = elements().timeline;
  const before = [t.scrollHeight, t.scrollTop];
  const count = room.getLiveTimeline().getEvents().length;
  try {
    await client.scrollback(room, 30);
  } catch { /* the next scroll to the top tries again */ }
  if (room.getLiveTimeline().getEvents().length === count) exhausted.add(room.roomId);
  loadingHistory = false;
  drawView();
  t.scrollTop = before[1] + (t.scrollHeight - before[0]);
}

async function send() {
  const e = elements();
  const body = e.compose.value.replace(/\s+$/, "");
  if (!body || !openRoom || encryptedRooms.get(openRoom) !== true) return;
  e.compose.value = "";
  try {
    await client.sendMessage(openRoom, { msgtype: "m.text", body });
  } catch (err) {
    e.compose.value = body;
    say(`Could not send: ${human(err)}`);
  }
}

async function newChat() {
  const e = elements();
  const friend = e.friend.value.trim();
  e.newMsg.textContent = "";
  if (!MXID.test(friend)) {
    e.newMsg.textContent = "Enter a full Matrix id, like @name:server.";
    return;
  }
  e.newGo.disabled = true;
  try {
    // Every room this panel creates is encrypted; there is no option to leave it out.
    const { room_id } = await client.createRoom({
      is_direct: true, invite: [friend], preset: "trusted_private_chat",
      initial_state: [{ type: "m.room.encryption", state_key: "", content: ENCRYPTION }],
    });
    await addDirect(friend, room_id);
    e.friend.value = "";
    encryptedRooms.set(room_id, true);
    await open(room_id);
  } catch (err) {
    e.newMsg.textContent = `Could not start the chat: ${human(err)}`;
  } finally {
    e.newGo.disabled = false;
  }
}

function wireRooms(e) {
  e.newGo.onclick = newChat;
  e.friend.onkeydown = (ev) => { if (ev.key === "Enter") { ev.preventDefault(); newChat(); } };
  e.send.onclick = send;
  e.compose.onkeydown = (ev) => {
    if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); send(); }
  };
  e.timeline.onscroll = () => {
    const room = openRoom && client?.getRoom(openRoom);
    if (room && e.timeline.scrollTop <= 0) history(room);
  };
}

const auth = async (makeRequest) => { await makeRequest(null); };

// The window reloads the page on every close, so a key shown but not yet confirmed
// is kept until "I wrote it down": a reopen must show the key already copied.
const pendingKey = () => `hai.matrix.pending-recovery.${me.userId}`;

async function newAccount() {
  const crypto = client.getCrypto();
  let saved = null;
  try { saved = localStorage.getItem(pendingKey()); } catch { /* no storage: a fresh key */ }
  let generated = null;
  try {
    if (saved) generated = { privateKey: decodeRecoveryKey(saved), encodedPrivateKey: saved };
  } catch { /* unreadable: a fresh key */ }
  if (!generated) {
    generated = await crypto.createRecoveryKeyFromPassphrase();
    try { localStorage.setItem(pendingKey(), generated.encodedPrivateKey); } catch { /* shown once */ }
  }
  ask({
    msg: "Write this recovery key down. It is the only way to read your messages on a new device; "
      + "nobody can recover it for you. Closing the panel keeps this same key until you confirm.",
    code: generated.encodedPrivateKey, label: "I wrote it down",
    run: async () => {
      await crypto.bootstrapCrossSigning({ authUploadDeviceSigningKeys: auth, setupNewCrossSigning: true });
      await crypto.bootstrapSecretStorage({
        createSecretStorageKey: async () => generated,
        setupNewSecretStorage: true, setupNewKeyBackup: true,
      });
      secretKey = null;
      try { localStorage.removeItem(pendingKey()); } catch { /* nothing kept */ }
    },
  });
  say("Your messages are not protected yet.");
}

function newDevice() {
  const crypto = client.getCrypto();
  ask({
    msg: "Enter your recovery key to read your messages on this device.",
    field: true, label: "Unlock",
    run: async (typed) => {
      const key = decodeRecoveryKey(typed);
      const stored = await client.secretStorage.getKey(null);
      if (!stored || !(await client.secretStorage.checkKey(key, stored[1]))) {
        throw new Error("That recovery key is not the one for this account. Try again.");
      }
      secretKey = key;
      try {
        await crypto.bootstrapCrossSigning({ authUploadDeviceSigningKeys: auth });
        if (await crypto.getKeyBackupInfo()) {
          await crypto.loadSessionBackupPrivateKeyFromSecretStorage();
          await crypto.checkKeyBackupAndEnable();
          await crypto.restoreKeyBackup();
        }
      } finally {
        secretKey = null;
      }
    },
  });
  say("This device is not verified yet.");
}

async function boot() {
  const { hello } = await connect();
  if (hello.type !== "matrix.ready") {
    say(hello.reason || "Messages is not set up on this box.");
    return;
  }
  me = { userId: hello.userId, deviceId: hello.deviceId };
  say("Loading the encrypted chat client…");
  const { matrixcs } = await import("./vendor/matrix/matrix-sdk.mjs");
  sdk = matrixcs;
  client = matrixcs.createClient({
    baseUrl: "https://matrix.invalid", accessToken: "via-gateway",
    userId: me.userId, deviceId: me.deviceId, fetchFn: tunnelFetch,
    cryptoCallbacks: {
      getSecretStorageKey: async ({ keys }) =>
        secretKey ? [Object.keys(keys)[0], secretKey] : null,
      cacheSecretStorageKey: (_id, _info, key) => { secretKey = key; },
    },
  });
  try {
    await client.initRustCrypto({ cryptoDatabasePrefix: `hai-matrix-${me.userId}` });
    say("Syncing…");
    const synced = new Promise((resolve, reject) => {
      client.on(matrixcs.ClientEvent.Sync, (state) => {
        if (state === matrixcs.SyncState.Prepared) resolve();
        else if (state === matrixcs.SyncState.Error) reject(new Error("The Messages server did not sync."));
      });
    });
    await client.startClient({ initialSyncLimit: 1 });
    await synced;
    const crypto = client.getCrypto();
    await crypto.checkKeyBackupAndEnable();
    if (await crypto.isCrossSigningReady() && await crypto.getActiveSessionBackupVersion()) {
      await ready();
    } else if (await client.secretStorage.getDefaultKeyId()) {
      newDevice();
    } else {
      await newAccount();
    }
  } catch (err) {
    client.stopClient();
    client = null;
    throw err;
  }
}

export function initChat() {
  const e = elements();
  $("chat-toggle")?.addEventListener("click", () => {
    if (!e.root.open) e.root.showModal();
    if (client) return;
    if (!booting) {
      say("Connecting…");
      booting = boot().catch((err) => { say(`Messages failed: ${human(err)}`); }).finally(() => { booting = null; });
    }
  });
}
