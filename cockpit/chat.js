/* Messages (D.73): a thin client of our own over matrix-js-sdk and its Rust
   crypto (@matrix-org/matrix-sdk-crypto-wasm), vendored in vendor/matrix/
   (vendor/matrix/build.sh). P2: the panel signs in to the box's own server
   through the gateway's `/matrix` socket (matrix_tunnel.py) — the page holds
   neither the access token nor the password — then cross-signs this device and
   sets up or restores the key backup. Rooms are P3; nothing renders them yet.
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
    };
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
  elements().rooms.innerHTML = "";
  const p = document.createElement("p");
  p.className = "empty";
  p.textContent = "No rooms yet — starting a chat comes next.";
  elements().rooms.append(p);
}

const auth = async (makeRequest) => { await makeRequest(null); };

async function newAccount() {
  const crypto = client.getCrypto();
  const generated = await crypto.createRecoveryKeyFromPassphrase();
  ask({
    msg: "Write this recovery key down. It is the only way to read your messages on a new device; "
      + "nobody can recover it for you.",
    code: generated.encodedPrivateKey, label: "I wrote it down",
    run: async () => {
      await crypto.bootstrapCrossSigning({ authUploadDeviceSigningKeys: auth, setupNewCrossSigning: true });
      await crypto.bootstrapSecretStorage({
        createSecretStorageKey: async () => generated,
        setupNewSecretStorage: true, setupNewKeyBackup: true,
      });
      secretKey = null;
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
