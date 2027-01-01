"""The window's music player (music.py) on a silent sink: it loops a track or
moves on through a playlist, feeds the ring, refuses a path outside `music/`,
comes back from a sink error where it was, and pauses. Never the real output:
a check plays nothing on the desktop.
"""

import faulthandler
import pathlib
import subprocess
import sys
import tempfile

from music import GLib, Gst, Music


def main() -> int:
    # The check once deadlocked inside GStreamer under the gate's load (2026-10-23),
    # where GLib's own quit timer can never fire: past a minute every thread's
    # stack is printed and the check exits failed.
    faulthandler.dump_traceback_later(60, exit=True)
    root = pathlib.Path(tempfile.mkdtemp(prefix="pronis-music-"))
    (root / "music").mkdir()
    # One second, so a few seconds of playing must have looped. Two rates, as the
    # shipped tracks have: the output must not change format between them.
    for name, f, rate in (("tone", 440, 48000), ("tone-b", 660, 44100)):
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"sine=f={f}:d=1:r={rate}",
                        "-q:a", "5", str(root / "music" / f"{name}.mp3")], check=True)
    Gst.init(None)
    sink = Gst.ElementFactory.make("fakesink")
    sink.set_property("sync", True)
    states = []
    music = Music(root, states.append, sink=sink)
    failed = []

    def check(ok, message):
        print(("ok " if ok else "FAIL ") + message)
        if not ok:
            failed.append(message)

    music.handle({"play": "music/tone.mp3", "volume": 0.7})
    music.handle({"play": "../music/tone.mp3"})
    music.handle({"play": "music/missing.mp3"})
    loop = GLib.MainLoop()
    seen = {}

    def playing():
        frames = [s["bands"] for s in states if "bands" in s]
        check(len(frames) > 40, f"spectrum frames past the first second: {len(frames)}")
        check(frames and len(frames[-1]) == 64 and max(frames[-1]) > 0.2,
              "the ring gets 64 bands with the tone in them")
        check(music.src == "music/tone.mp3", f"only the shipped track was played: {music.src}")
        check(abs(music.bin.get_property("volume") - 0.7) < 0.01, "faded up to the page's volume")
        seen["frames"] = len(frames)
        # The output going away mid-buffer, as a headset leaving does.
        sink.post_message(Gst.Message.new_error(sink, GLib.Error("sink gone"), "check"))
        GLib.timeout_add(3500, recovered)
        return False

    def recovered():
        frames = len([s for s in states if "bands" in s])
        _, state, _ = music.bin.get_state(0)
        check(state == Gst.State.PLAYING and frames > seen["frames"] + 20,
              f"playing again after a sink error ({state.value_nick}, {frames} frames)")
        music.handle({"hold": True})
        GLib.timeout_add(800, held)
        return False

    def held():
        _, state, _ = music.bin.get_state(0)
        check(state == Gst.State.PAUSED and states[-1]["playing"] is False,
              "waits while the box speaks")
        music.handle({"hold": False})
        GLib.timeout_add(800, released)
        return False

    def released(tries=40):
        _, state, _ = music.bin.get_state(0)
        if state != Gst.State.PLAYING and tries:  # 0.8 s was too short on a loaded box (2026-12-29)
            GLib.timeout_add(200, released, tries - 1)
            return False
        check(state == Gst.State.PLAYING and music.playing,
              "comes back when the box stops speaking")
        music.handle({"pause": True})
        music.handle({"hold": True})
        music.handle({"hold": False})
        GLib.timeout_add(800, paused)
        return False

    def paused():
        _, state, _ = music.bin.get_state(0)
        check(state == Gst.State.PAUSED and states[-1]["playing"] is False,
              "pauses when asked, and speech ending never restarts what he paused")
        music.handle({"play": "music/tone.mp3", "list": ["music/tone.mp3", "music/tone-b.mp3",
                                                         "../music/tone.mp3"]})
        GLib.timeout_add(1800, listed)
        return False

    def listed(tries=40):
        heard = any(s.get("src") == "music/tone-b.mp3" and "bands" not in s for s in states)
        if not heard and tries:  # 1.8 s was too short on a loaded box (2027-01-01)
            GLib.timeout_add(200, listed, tries - 1)
            return False
        check(music.queue == ["music/tone.mp3", "music/tone-b.mp3"],
              f"a playlist keeps only shipped tracks: {music.queue}")
        check(heard, "the end of a track plays the next in the list, and the page hears it")
        caps = sink.get_static_pad("sink").get_current_caps()
        rate = caps.get_structure(0).get_value("rate") if caps else None
        # A rate change makes pulsesink reconnect, and PipeWire pins the new stream
        # to the output current then: it never follows a speaker connected later.
        check(rate == 48000, f"the output keeps one rate across tracks of different rates: {rate}")
        music.handle({"pause": True})
        music.handle({"play": music.src})
        check(len(music.queue) == 2, "the orb's resume, naming no list, keeps the playlist")
        loop.quit()
        return False

    GLib.timeout_add(2600, playing)
    def too_long():
        check(False, "every step ran within 40 s")  # quitting alone skipped the rest as a pass
        loop.quit()
        return False

    GLib.timeout_add(40000, too_long)
    loop.run()
    # Stopped before exit: still playing, a GStreamer thread's signal entered Python while it
    # shut down and segfaulted the check after every line had passed (2026-12-02, under strace).
    music.bin.set_state(Gst.State.NULL)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
