#!/usr/bin/env python3
"""Hand-run check of the Messages panel's outbox (P4). Not part of the gate.

Same needs as matrix_chat.py (docker, openssl, the probe's pinned images, a Chrome),
and the same rig: two federated throwaway Tuwunels, a real gateway and a headless
Chromium profile on each. Containers and the network are named `haichat-outbox-*`.

    hai-surface/.venv/bin/python hai-surface/integration/matrix_outbox.py

  1. A starts a chat with B and sends one message while everything is up.
  2. A's Tuwunel is stopped. A sends two messages: both show "waiting" in the
     timeline and in the outbox database, and the panel counts them.
  3. A's page is reloaded with the server still down: the panel still says two
     messages are waiting (read from the outbox, not from a room).
  4. A's Tuwunel is started: both arrive on B once, in order; A's "waiting" marks go
     and its outbox empties; the server holds exactly two more message events.
  5. The crash window between a delivery and the outbox deleting its entry: the same
     queued entry (same transaction id) is planted again after it was delivered, and
     the page reloaded. It is sent again and the server answers with the first event:
     B still has the message once. This is the step that fails if a resend gets a
     fresh transaction id.
Every process is killed by PID and the containers, network and tmp dirs removed in a finally.
"""

from __future__ import annotations

import json
import sys
import time

import matrix_chat as mc

mp, cockpit, probe = mc.mp, mc.cockpit, mc.probe
probe.PREFIX = "haichat-outbox"  # teardown() removes everything under this prefix, nothing else
probe.NET = f"{probe.PREFIX}-net"

ONE, TWO, DUP = "outbox message one", "outbox message two", "planted message"


def reload(d) -> None:
    d.cdp.call("Page.reload")
    time.sleep(1)
    cockpit.until(lambda: d.js("!!document.getElementById('chat-toggle')"), bool, 20)


def queue(d, user) -> list[dict]:
    return d.js(f"""new Promise((ok, no) => {{
      const r = indexedDB.open('hai-outbox-{user}', 1);
      r.onupgradeneeded = () => r.result.createObjectStore('messages', {{keyPath: 'txnId'}});
      r.onerror = () => no(String(r.error));
      r.onsuccess = () => {{
        const q = r.result.transaction('messages').objectStore('messages').getAll();
        q.onsuccess = () => {{
          r.result.close();
          ok(q.result.map(e => ({{txnId: e.txnId, body: e.content.body}})));
        }};
      }};
    }})""") or []


def plant(d, user, room, txn, body) -> None:
    d.js(f"""new Promise((ok, no) => {{
      const r = indexedDB.open('hai-outbox-{user}', 1);
      r.onsuccess = () => {{
        const t = r.result.transaction('messages', 'readwrite');
        t.objectStore('messages').put({{txnId: {json.dumps(txn)}, roomId: {json.dumps(room)},
          content: {{msgtype: 'm.text', body: {json.dumps(body)}}}, seq: Date.now() * 1000}});
        t.oncomplete = () => {{ r.result.close(); ok(true); }};
        t.onerror = () => no(String(t.error));
      }};
    }})""")


def rows(d) -> list[tuple[str, bool]]:
    return d.js("[...document.querySelectorAll('#chat-timeline .chat-msg')].map(r => ["
                "r.querySelector('.chat-msg-text').textContent,"
                " r.classList.contains('waiting')])") or []


def waiting_note(d) -> str:
    return d.js("(() => { const n = document.getElementById('chat-status').nextElementSibling;"
                " return n.hidden ? '' : n.textContent; })()") or ""


def messages_on_server(server, user, room) -> int:
    chunk, _ = mc.raw_room(server, user, room)
    return len([e for e in chunk if e["type"] in ("m.room.message", "m.room.encrypted")])


def body(tmp) -> int:
    r = mc.rig(tmp)
    A, B, alice, bob, da, db = r.A, r.B, r.alice, r.bob, r.da, r.db

    da.js(f"document.getElementById('chat-friend').value = {json.dumps(bob)}")
    da.js("document.getElementById('chat-new-go').click()")
    cockpit.until(lambda: da.js("document.getElementById('chat-title').textContent"), bool, 30)
    mc.type_into(da, "hello before the outage")
    mc.key(da)
    cockpit.until(
        lambda: db.js("document.querySelectorAll('#chat-rooms .chat-invite').length"), bool, 60)
    db.js("document.querySelector('#chat-rooms .chat-invite button').click()")
    mp.check("B reads the message sent while everything was up",
             mc.has(db, "hello before the outage"), mc.texts(db))
    mp.check("A's outbox is empty once it is delivered",
             bool(cockpit.until(lambda: not queue(da, alice), bool, 30)) or not queue(da, alice),
             queue(da, alice))
    room = sorted(set(A.api("GET", "/joined_rooms", user="alice")[1]["joined_rooms"])
                  & set(B.api("GET", "/joined_rooms", user="bob")[1]["joined_rooms"]))[0]
    before = messages_on_server(A, "alice", room)

    # The outage.
    A.stop()
    for text in (ONE, TWO):
        mc.type_into(da, text)
        mc.key(da)
    cockpit.until(lambda: [t for t, w in rows(da) if w] == [ONE, TWO], bool, 30)
    mp.check("both messages show as waiting in A's timeline, in order",
             [t for t, w in rows(da) if w] == [ONE, TWO], rows(da))
    held = [e["body"] for e in queue(da, alice)]
    mp.check("both are in A's outbox database", held == [ONE, TWO], held)
    note = waiting_note(da)
    mp.check("the panel counts them", note == "2 messages waiting to send.", note)

    # Reload with the server still down.
    reload(da)
    note = cockpit.until(lambda: waiting_note(da), bool, 30)
    mp.check("after a reload with the server down, the panel still counts them",
             note == "2 messages waiting to send.", note)
    mp.check("the outbox survived the reload", len(queue(da, alice)) == 2, queue(da, alice))
    mp.check("nothing reached B while A's server was down", ONE not in " ".join(mc.texts(db)))

    # The server comes back.
    A.start(str(tmp / "a"), first=False)
    A.wait_up()
    got = cockpit.until(lambda: TWO in mc.texts(db) and ONE in mc.texts(db), bool, 120)
    mp.check("B receives both after the server is back", bool(got), mc.texts(db))
    seen = mc.texts(db)
    mp.check("B has each exactly once, in order",
             seen.count(ONE) == seen.count(TWO) == 1 and seen.index(ONE) < seen.index(TWO), seen)
    drained = cockpit.until(lambda: not queue(da, alice) and not waiting_note(da), bool, 30)
    mp.check("A's outbox is empty and the count is gone", bool(drained),
             (queue(da, alice), waiting_note(da)))
    da.js(f"document.querySelector('#chat-rooms .chat-room[data-room={json.dumps(room)}]').click()")
    cockpit.until(lambda: ONE in [t for t, _ in rows(da)], bool, 30)
    mp.check("A's timeline shows both once with no waiting mark",
             [t for t, _ in rows(da)].count(ONE) == 1 and [t for t, _ in rows(da)].count(TWO) == 1
             and not any(w for _, w in rows(da)), rows(da))
    now = messages_on_server(A, "alice", room)
    mp.check("the server holds exactly two more message events", now == before + 2, (before, now))

    # The crash window: delivered, but the entry is still on disk.
    plant(da, alice, room, "planted-txn-1", DUP)
    reload(da)
    mp.check("B reads the planted message", mc.has(db, DUP), mc.texts(db))
    cockpit.until(lambda: not queue(da, alice), bool, 60)
    after_first = messages_on_server(A, "alice", room)
    plant(da, alice, room, "planted-txn-1", DUP)
    reload(da)
    gone = cockpit.until(lambda: not queue(da, alice), bool, 90)
    time.sleep(5)  # a second event, if there were one, has crossed the federation by now
    mp.check("the repeated entry was sent again and left the outbox", bool(gone), queue(da, alice))
    mp.check("B still has the planted message once", mc.texts(db).count(DUP) == 1, mc.texts(db))
    mp.check("the server did not store a second event",
             messages_on_server(A, "alice", room) == after_first,
             (after_first, messages_on_server(A, "alice", room)))
    chunk, raw = mc.raw_room(A, "alice", room)
    mp.check("no plaintext in the server's store", not any(t in raw for t in (ONE, TWO, DUP)))

    print("PASS" if not mp.FAILED else f"FAIL: {', '.join(mp.FAILED)}")
    return 1 if mp.FAILED else 0


if __name__ == "__main__":
    sys.exit(mc.main(body))
