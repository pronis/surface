/* avatar/mic.js — the microphone, for both pages that have one.

   Capture is the page's job because only the page can do it: a browser holds
   the permission and the device, and nothing on the other side of the socket
   can reach either. What it produces goes out as one more client message on
   the socket that is already open and already authenticated, and
   `pronis_surface/voice.py` spawns hai-voice over it.

   This file exists because the cockpit had all of it and the always-on window
   had none of it, for no reason but that the code sat in `cockpit/app.js`. The
   two pages differ in what they draw, never in how they record. */

//: The one rate the transcriber takes. hai-voice's CLI refuses anything else
//: rather than resampling, so the page downsamples here instead.
export const RECORD_RATE = 16000;
//: A held button, not a recording session: past a minute the capture stops
//: itself rather than growing a message the gateway would refuse.
const RECORD_CAP_S = 60;

/** Whatever rate the browser gave us, at the one rate the transcriber takes.
    Nearest-neighbour: this is speech going to a decoder, not audio anyone
    listens to, and a resampler is a library these pages will not carry. */
export function toPcm16(chunks, rate) {
  const source = new Float32Array(chunks.reduce((n, c) => n + c.length, 0));
  let at = 0;
  for (const c of chunks) { source.set(c, at); at += c.length; }
  const ratio = rate / RECORD_RATE;
  const out = new Int16Array(Math.floor(source.length / ratio));
  for (let i = 0; i < out.length; i++) {
    const s = Math.max(-1, Math.min(1, source[Math.round(i * ratio)] || 0));
    out[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
  }
  return out;
}

export function base64Of(int16) {
  const bytes = new Uint8Array(int16.buffer, int16.byteOffset, int16.byteLength);
  let binary = "";
  // In 32k slices: String.fromCharCode over a whole minute of audio at once
  // overflows the argument list and throws.
  for (let i = 0; i < bytes.length; i += 32768) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + 32768));
  }
  return btoa(binary);
}

/** A push-to-talk microphone.

    `send(message)` is handed each `{type:"voice"}` frame and must put it
    on the socket, or return false when there is nothing to put it on. Each
    captured block goes out as its own `chunk` frame as it is captured — for
    the partial transcript to grow while the owner is still speaking rather
    than only once he stops — and stop() closes the utterance with an `end`
    frame. `report(state, detail)` is how the page draws it: `"recording"`,
    `"sending"`, `"idle"`, or `"error"` with a reason.
 */
export function createMicrophone({ send, report }) {
  let open = null;

  /** `borrowed`: a stream already open (the wake word's), recorded on as it is and
      left running at the stop, since its owner still needs it. */
  async function start(borrowed = null) {
    let stream = borrowed;
    if (!stream) {
      try {
        stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      } catch (err) {
        report("error", `No microphone: ${err.message}`);
        return;
      }
    }
    const ctx = new AudioContext({ sampleRate: RECORD_RATE });
    const source = ctx.createMediaStreamSource(stream);
    // ScriptProcessor rather than an AudioWorklet: a worklet needs a second
    // file fetched at runtime, and these pages are served from a directory that
    // must keep working offline. Deprecated, implemented everywhere, does the job.
    const tap = ctx.createScriptProcessor(4096, 1, 1);
    let sent = 0;
    let heardAnything = false;
    tap.onaudioprocess = (e) => {
      heardAnything = true;
      sent += 4096;
      send({
        type: "voice", rate: RECORD_RATE,
        chunk: base64Of(toPcm16([e.inputBuffer.getChannelData(0)], ctx.sampleRate)),
      });
      if (sent > ctx.sampleRate * RECORD_CAP_S) stop();
    };
    source.connect(tap);
    tap.connect(ctx.destination);
    open = { stream, borrowed: !!borrowed, ctx, tap, source, heard: () => heardAnything };
    report("recording");
  }

  function stop() {
    if (!open) return;
    const { stream, borrowed, ctx, tap, source, heard } = open;
    open = null;
    tap.onaudioprocess = null;
    source.disconnect();
    tap.disconnect();
    // Every track stopped, always: the browser's recording indicator staying
    // lit after the button says it is off is the one failure that matters here.
    if (!borrowed) for (const track of stream.getTracks()) track.stop();
    ctx.close();
    if (!heard()) { report("idle"); return; }
    const ok = send({ type: "voice", end: true });
    report(ok === false ? "error" : "sending",
           ok === false ? "Not connected — nothing to send a recording to." : "");
  }

  return {
    toggle: () => (open ? stop() : start()),
    start: (borrowed) => (open ? undefined : start(borrowed)),
    stop,
    get recording() { return open !== null; },
  };
}
