/* Messages (D.73): a thin client of our own over matrix-js-sdk and its Rust
   crypto (@matrix-org/matrix-sdk-crypto-wasm), vendored in vendor/matrix/
   (vendor/matrix/build.sh). This is slice 1 only: no homeserver is configured
   yet, so there is no login and nothing is sent — the panel exists to prove
   the vendored bundle and its wasm crypto load. This module owns the DOM
   inside the #chat dialog and [data-surface="messages"] only; nothing else
   on the page imports matrix-js-sdk.

   The dialog closes on Escape and on a click outside it for free: a native
   <dialog> cancels on Escape by itself, and keyboard.js's MutationObserver on
   `[open]` claims/frees the page's keyboard for any dialog on the page, this
   one included — the same mechanism reader.js rides, with no code here. */

const $ = (id) => document.getElementById(id);

let dialog = null;
// The vendored SDK's dynamic-import + wasm-init promise, started on first
// open and reused after: a second open reports the same settled result
// rather than reloading a megabyte of bundle and re-initialising the wasm.
let crypto = null;

function elements() {
  if (!dialog) {
    dialog = { root: $("chat"), status: $("chat-status"), close: $("chat-close") };
    dialog.close.onclick = () => dialog.root.close();
    // The backdrop is part of the dialog element, so a click lands on it only
    // when it missed the panel — outside-to-close, same as reader.js.
    dialog.root.onclick = (e) => { if (e.target === dialog.root) dialog.root.close(); };
  }
  return dialog;
}

/** Loads the vendored matrix-js-sdk bundle and initialises its Rust crypto's
    wasm. Resolves to the crypto status line text either way — success or the
    error message — so a caller never has to catch. */
function loadCrypto() {
  if (!crypto) {
    crypto = import("./vendor/matrix/matrix-sdk.mjs")
      .then((mod) => mod.rustCryptoWasm.initAsync())
      .then(
        () => "Encryption ready (matrix-js-sdk + Rust crypto, vendored).",
        (err) => `Encryption failed to load: ${err && err.message ? err.message : err}`,
      );
  }
  return crypto;
}

const HOMESERVER_LINE = "Not connected — the homeserver is not configured yet.";

export function initChat() {
  const e = elements();
  $("chat-toggle")?.addEventListener("click", () => {
    if (!e.root.open) e.root.showModal();
    e.status.textContent = "Loading the encrypted chat client…";
    loadCrypto().then((line) => { e.status.textContent = `${line} ${HOMESERVER_LINE}`; });
  });
}
