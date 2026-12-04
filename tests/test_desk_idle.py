import socket
import struct
import threading
import time

from pronis_surface import desk_idle


def _global(name, iface, version):
    raw = iface.encode() + b"\0"
    body = struct.pack("=I", name) + struct.pack("=I", len(raw)) + raw + b"\0" * (-len(raw) % 4)
    return desk_idle._message(2, 0, body + struct.pack("=I", version))


def test_the_compositor_idle_clock_drives_in_use(caplog):
    """A fake compositor: registry globals, sync done, then idled and resumed."""
    caplog.set_level("INFO", logger="pronis_surface.desk_idle")
    ours, theirs = socket.socketpair()
    desk = desk_idle.Desk(dict, idle_s=60)
    assert desk.in_use() is None and desk.idle_for(0.0) is None
    t = threading.Thread(target=desk.speak, args=(ours,), daemon=True)
    t.start()
    first = theirs.recv(4096)
    assert struct.unpack_from("=II", first)[0] == 1  # get_registry on wl_display
    theirs.sendall(_global(7, "wl_seat", 8) + _global(9, "ext_idle_notifier_v1", 2)
                   + desk_idle._message(3, 0, struct.pack("=I", 0)))
    binds = theirs.recv(4096)
    assert b"ext_idle_notifier_v1" in binds
    # get_idle_notification(new id 6, 60000 ms, seat 4) is the last request
    assert binds[-12:] == struct.pack("=III", 6, 60000, 4)
    assert desk.in_use() is True
    for _ in range(100):  # the log line follows the send the fake just read
        if "watching the compositor's idle clock" in caplog.text:
            break
        threading.Event().wait(0.01)
    assert "watching the compositor's idle clock (60 s)" in caplog.text
    theirs.sendall(desk_idle._message(6, 0, b""))  # idled
    for _ in range(100):
        if desk.in_use() is False:
            break
        threading.Event().wait(0.01)
    assert desk.in_use() is False
    now = time.time()
    # idled comes idle_s after the last input, so the idle time already counts those 60 s
    assert 59 <= desk.idle_for(now) <= 61
    assert 659 <= desk.idle_for(now + 600) <= 661
    theirs.sendall(desk_idle._message(6, 1, b""))  # resumed
    for _ in range(100):
        if desk.in_use():
            break
        threading.Event().wait(0.01)
    assert desk.in_use() is True
    assert desk.idle_for(time.time() + 3600) == 0.0
    theirs.close()
    t.join(2)
    ours.close()


def test_a_compositor_without_the_protocol_is_refused():
    ours, theirs = socket.socketpair()
    desk = desk_idle.Desk(dict)
    errors = []

    def run():
        try:
            desk.speak(ours)
        except ValueError as exc:
            errors.append(str(exc))

    t = threading.Thread(target=run, daemon=True)
    t.start()
    theirs.recv(4096)
    theirs.sendall(_global(7, "wl_seat", 8) + desk_idle._message(3, 0, struct.pack("=I", 0)))
    t.join(2)
    assert errors == ["compositor lacks ext_idle_notifier_v1"]
    assert desk.in_use() is None
