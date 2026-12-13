"""The Morning page's music, played by the window rather than by the page.

The page is torn down whenever the window shrinks back to the orb (a right
click, Escape): `show_avatar` loads another document, and an <audio> element
dies with the document that owns it. This process outlives both pages, so the
music lives here and either page drives it over the `pronis` message handler:

    page -> {"music": {"play": "music/morning.mp3", "volume": 0.8,
                       "list": ["music/morning.mp3", "music/late-night-radio.mp3"]}}
            {"music": {"pause": true}} | {"music": {"volume": 0.5}} | {"music": {"state": true}}
            {"music": {"hold": true|false}}  (the box's own voice starts / ends)
    page <- window.pronisMusic({playing, src, volume, bands?: [0..1 x BANDS]})

It is a GStreamer playbin: PipeWire moves its stream to whatever output is
current, so a headset that leaves for another device takes the sound to the
next output rather than ending it, and an error from the sink (the device
gone mid-buffer) restarts the track where it was instead of stopping. The
`spectrum` filter feeds the ring under the clock, which used to read a Web
Audio analyser inside the page.

`list` is the page's playlist for its mood: at the end of a track the next one
in it plays, gapless, and the page hears the new `src`. Without a list the
track loops.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import gi

gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst  # noqa: E402

#: Only the tracks shipped beside the cockpit: the page names one, this maps
#: it to a file, and nothing else on disk can be asked for.
TRACK = re.compile(r"music/[a-z0-9-]+\.mp3")
BANDS = 64
OUTPUT_CAPS = "audio/x-raw,rate=48000,channels=2"
#: dB under which a band reads as silent.
FLOOR_DB = -70
SPECTRUM_NS = 50_000_000  # 20 frames a second for the ring
#: An error retried this many times in a row before the player gives up.
RETRIES = 5
RETRY_MS = 1500
FADE_STEP_MS = 40
MAGNITUDE = re.compile(r"magnitude=\(float\)\{([^}]*)\}")


class Music:
    def __init__(self, root: Path, notify, sink=None):
        """`notify(state)` hands each state change and spectrum frame to the page."""
        Gst.init(None)
        self.root = root.resolve()
        self.notify = notify
        self.src: str | None = None
        self.queue: list[str] = []
        self.volume = 1.0
        self.playing = False
        self.held = False
        self.failures = 0
        self.position = 0
        self._fade = None
        self.bin = Gst.ElementFactory.make("playbin", "pronis-music")
        spectrum = Gst.ElementFactory.make("spectrum", None)
        # None without gst-plugins-base/-good: the caller falls back to the page's own
        # player on ValueError, where an AttributeError below restart-looped the window.
        if self.bin is None or spectrum is None:
            raise ValueError("GStreamer's playbin or spectrum element is missing")
        spectrum.set_property("bands", BANDS)
        spectrum.set_property("threshold", FLOOR_DB)
        spectrum.set_property("interval", SPECTRUM_NS)
        spectrum.set_property("post-messages", True)
        # One output format for every track: a rate change at a track boundary (48 kHz
        # to 44.1 kHz) made pulsesink reconnect, and PipeWire pinned the new stream to
        # the output current then, so it never followed a speaker connected later.
        chain = Gst.Bin.new("pronis-music-filter")
        steps = [spectrum] + [Gst.ElementFactory.make(n, None)
                              for n in ("audioconvert", "audioresample", "capsfilter")]
        if None in steps:
            raise ValueError("GStreamer's audioconvert, audioresample or capsfilter is missing")
        steps[-1].set_property("caps", Gst.Caps.from_string(OUTPUT_CAPS))
        for element in steps:
            chain.add(element)
        for a, b in zip(steps, steps[1:], strict=False):
            a.link(b)
        chain.add_pad(Gst.GhostPad.new("sink", spectrum.get_static_pad("sink")))
        chain.add_pad(Gst.GhostPad.new("src", steps[-1].get_static_pad("src")))
        self.bin.set_property("audio-filter", chain)
        if sink is not None:
            self.bin.set_property("audio-sink", sink)
        self.bin.set_property("volume", 0.0)
        # Gapless: the next track (or the same one again) is queued before this one ends.
        self.bin.connect("about-to-finish", self._next)
        bus = self.bin.get_bus()
        bus.add_signal_watch()
        bus.connect("message", self._on_message)

    def _uri(self) -> str:
        return (self.root / self.src).as_uri()

    def _shipped(self, src) -> bool:
        return isinstance(src, str) and bool(TRACK.fullmatch(src)) and (self.root / src).is_file()

    def _next(self, playbin) -> None:
        """Streaming thread: queue what follows `src`; the page hears it from the main loop."""
        if self.src in self.queue and len(self.queue) > 1:
            self.src = self.queue[(self.queue.index(self.src) + 1) % len(self.queue)]
            self.position = 0
            GLib.idle_add(lambda: self.notify(self.state()) and False)
        playbin.set_property("uri", self._uri())

    def state(self, bands=None) -> dict:
        out = {"playing": self.playing, "src": self.src, "volume": self.volume}
        if bands is not None:
            out["bands"] = bands
        return out

    def handle(self, asked: dict) -> None:
        """One message from the page; anything malformed is ignored."""
        if not isinstance(asked, dict):
            return
        volume = asked.get("volume")
        if isinstance(volume, (int, float)) and not isinstance(volume, bool):
            self.volume = min(1.0, max(0.0, float(volume)))
        src = asked.get("play")
        if isinstance(src, str) and self._shipped(src):
            listed = asked.get("list")
            if isinstance(listed, list):
                self.queue = [s for s in listed if self._shipped(s)]
            elif src not in self.queue:  # the orb's resume names no list: keep the page's
                self.queue = []
            self.held = False
            self.play(src)
        elif asked.get("pause") is True:
            self.held = False
            self.pause()
        elif asked.get("hold") is True and self.playing:
            # The box is speaking: the music waits, and comes back only if this paused it.
            self.held = True
            self.pause()
        elif asked.get("hold") is False and self.held:
            self.held = False
            self.play(self.src)
        elif self.playing and volume is not None:
            self._fade_to(self.volume, 0.08)
        self.notify(self.state())

    def play(self, src: str) -> None:
        if src != self.src or not self.playing:
            fade_in = 1.5 if src != self.src else 1.2
            if src != self.src:
                self.bin.set_state(Gst.State.NULL)
                self.src = src
                self.position = 0
                self.bin.set_property("uri", self._uri())
                self.bin.set_property("volume", 0.0)
            self.failures = 0
            self.playing = True
            self.bin.set_state(Gst.State.PLAYING)
            self._fade_to(self.volume, fade_in)
        else:
            self._fade_to(self.volume, 0.08)

    def pause(self) -> None:
        self.playing = False
        self._fade_to(0.0, 0.35, then=lambda: self.playing or self.bin.set_state(Gst.State.PAUSED))

    def _fade_to(self, to: float, seconds: float, then=None) -> None:
        if self._fade is not None:
            GLib.source_remove(self._fade)
            self._fade = None
        start = self.bin.get_property("volume")
        steps = max(1, int(seconds * 1000 / FADE_STEP_MS))
        count = {"n": 0}

        def step():
            count["n"] += 1
            k = count["n"] / steps
            self.bin.set_property("volume", start + (to - start) * k)
            if count["n"] < steps:
                return True
            self._fade = None
            if then:
                then()
            return False

        self._fade = GLib.timeout_add(FADE_STEP_MS, step)

    def _on_message(self, _bus, message) -> None:
        kind = message.type
        if kind == Gst.MessageType.ELEMENT and message.has_name("spectrum") and self.playing:
            # PyGObject cannot read a GstValueList field, so the list is taken
            # out of the structure's own string form.
            found = MAGNITUDE.search(message.get_structure().to_string())
            if found:
                bands = [round(max(0.0, (float(v) - FLOOR_DB) / -FLOOR_DB), 3)
                         for v in found.group(1).split(",")]
                self.notify(self.state(bands))
        elif kind == Gst.MessageType.EOS:
            # about-to-finish normally loops before this; a decoder that ends
            # without asking lands here instead.
            self.bin.seek_simple(Gst.Format.TIME, Gst.SeekFlags.FLUSH, 0)
        elif kind == Gst.MessageType.ERROR:
            err, _debug = message.parse_error()
            print(f"window: music error: {err.message}", file=sys.stderr)
            self._recover()
        elif kind == Gst.MessageType.STATE_CHANGED and message.src == self.bin:
            _old, new, _pending = message.parse_state_changed()
            if new == Gst.State.PLAYING:
                self.failures = 0

    def _recover(self) -> None:
        """Restart at the same place: the output went away under the stream."""
        ok, at = self.bin.query_position(Gst.Format.TIME)
        if ok and at > 0:
            self.position = at
        self.bin.set_state(Gst.State.NULL)
        if not self.playing or self.src is None:
            return
        self.failures += 1
        if self.failures > RETRIES:
            print("window: music gave up after repeated errors", file=sys.stderr)
            self.playing = False
            self.notify(self.state())
            return

        def again():
            if not self.playing:
                return False
            self.bin.set_property("uri", self._uri())
            self.bin.set_state(Gst.State.PAUSED)
            self.bin.get_state(5 * Gst.SECOND)
            if self.position:
                self.bin.seek_simple(Gst.Format.TIME,
                                     Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT, self.position)
            self.bin.set_state(Gst.State.PLAYING)
            return False

        GLib.timeout_add(RETRY_MS, again)
