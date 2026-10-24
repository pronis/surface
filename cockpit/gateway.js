/* The one gateway socket: the cockpit and the avatar page each open it here,
   so the first frame, the replay guard and the reconnect cannot drift apart. */
import { createReplayGuard } from "./avatar/state.js";

const RETRY_MAX = 10000;

export function createLink({ url, token, onEvent, onStatus, onOpen }) {
  let socket = null;
  let backoff = 500;
  const drawnBefore = createReplayGuard();

  function connect() {
    onStatus("connecting");
    socket = new WebSocket(url);
    socket.onopen = () => {
      // The browser cannot set a header on a WebSocket, so the token goes as the
      // first frame — the form the gateway accepts for exactly this reason.
      socket.send(JSON.stringify({ token: token() }));
      backoff = 500;
      onStatus("live");
      onOpen();
    };
    socket.onmessage = (m) => {
      let ev;
      try { ev = JSON.parse(m.data); } catch { return; }
      if (!drawnBefore(ev)) onEvent(ev);
    };
    socket.onclose = (e) => {
      onStatus(e.code === 1008 ? "unauthorized" : "offline", e.code === 1008 ? "bad or missing token" : "");
      // 1008 is the gateway refusing the token: retrying cannot fix a wrong
      // secret, and a page reconnecting forever hides that it is wrong.
      if (e.code === 1008) return;
      backoff = Math.min(backoff * 2, RETRY_MAX);
      setTimeout(connect, backoff);
    };
    socket.onerror = () => socket.close();
  }

  const isOpen = () => socket?.readyState === WebSocket.OPEN;
  function send(message) {
    if (!isOpen()) return false;
    socket.send(JSON.stringify(message));
    return true;
  }
  return { connect, send, isOpen, socket: () => socket };
}
