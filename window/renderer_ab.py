#!/usr/bin/env python3
"""Measure the window's render path on the desktop: how many frames a scrolling
page presents in 10 s, and what the web process pays for them.

    python3 window/renderer_ab.py x11 [test]         # hai-window on KDE since f2f264c: XWayland shm
    python3 window/renderer_ab.py x11-dmabuf [test]  # XWayland, DMA-BUF renderer (before f2f264c)
    python3 window/renderer_ab.py wayland [test]     # native Wayland, DMA-BUF renderer

Opens one plain window on the current desktop (so it is run by hand, never by a
check), drives a 3000-card page by itself for 10 s, prints one line and quits:

    x11/scroll: 310 frames (31 fps), 310 scroll events (31/s) in 10.0 s, web process 36%, ui 18%

`test` is `scroll` (default: scrollBy on every animation frame, what a kinetic
scroll does), `clock` (animation frames alone: the frame clock the path gives
the page), or `smooth` (WebKit's own smooth scrollTo, end to end and back: the
scroll events are the frames its scroller presents).

The page holds no content of the composition: this times the path from WebKit's painting to
the compositor, which is what every cockpit scroll and terminal redraw pays.
"""

from __future__ import annotations

import os
import sys
import time

MODES = {
    "x11": {"GDK_BACKEND": "x11", "WEBKIT_DISABLE_DMABUF_RENDERER": "1"},
    "x11-dmabuf": {"GDK_BACKEND": "x11", "WEBKIT_DISABLE_DMABUF_RENDERER": None},
    "wayland": {"GDK_BACKEND": "wayland", "WEBKIT_DISABLE_DMABUF_RENDERER": None},
}

PAGE = """<!doctype html><meta charset=utf-8><title>renderer-ab</title><style>
body{margin:0;font:16px sans-serif;background:#0b1114;color:#dfe}
.c{margin:12px 16px;padding:16px;border-radius:12px;background:#15202a;box-shadow:0 2px 12px #0008}
</style><div id=s></div><script>
let h=''; for(let i=0;i<3000;i++) h+=`<div class=c>card ${i} lorem ipsum dolor sit amet,
 consectetur adipiscing elit, sed do eiusmod tempor</div>`;
document.getElementById('s').innerHTML=h;
const TEST='__TEST__';
let frames=0,scrolls=0,t0=0,dir=1,target=0;
addEventListener('scroll',()=>scrolls++);
function bottom(){return document.body.scrollHeight-innerHeight-20}
function glide(){ target=dir>0?bottom():0; dir=-dir;
 window.scrollTo({top:target,behavior:'smooth'}); }
function step(t){ if(!t0){t0=t;document.title='START'; if(TEST==='smooth')glide();} frames++;
 if(TEST==='scroll'){ window.scrollBy(0,12*dir);
  if(window.scrollY>=bottom())dir=-1; if(window.scrollY<=0)dir=1; }
 if(TEST==='smooth'&&Math.abs(window.scrollY-target)<2)glide();
 if(t-t0<10000)requestAnimationFrame(step);
 else document.title='DONE '+frames+' '+scrolls+' '+((t-t0)/1000).toFixed(1); }
setTimeout(()=>requestAnimationFrame(step),1500);
</script>"""

TESTS = ("scroll", "clock", "smooth")


def ticks(pid: int, thread: int | None = None) -> int:
    path = f"/proc/{pid}/task/{thread}/stat" if thread else f"/proc/{pid}/stat"
    with open(path) as f:
        parts = f.read().rsplit(")", 1)[1].split()
    return int(parts[11]) + int(parts[12])  # utime + stime, in clock ticks


def web_process(parent: int) -> int | None:
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/stat") as f:
                name, rest = f.read().rsplit(")", 1)
            if name.endswith("WebKitWebProces") and int(rest.split()[1]) == parent:
                return int(entry)
        except OSError:
            continue
    return None


def main(argv: list[str]) -> int:
    tests = ([], *[[t] for t in TESTS])
    if len(argv) not in (2, 3) or argv[1] not in MODES or argv[2:] not in tests:
        print(__doc__)
        return 2
    mode = argv[1]
    test = argv[2] if len(argv) == 3 else "scroll"
    for key, value in MODES[mode].items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value

    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import Gtk, WebKit2

    win = Gtk.Window(title="renderer-ab")
    win.set_default_size(1275, 837)
    view = WebKit2.WebView()
    win.add(view)
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    view.load_html(PAGE.replace("__TEST__", test), "file:///")

    hz = os.sysconf("SC_CLK_TCK")
    started: dict[str, int] = {}
    at = 0.0

    def on_title(view, _):
        nonlocal at
        title = view.get_title() or ""
        if title == "START":
            pid = web_process(os.getpid())
            if pid is None:
                print("no WebKitWebProcess child found", file=sys.stderr)
                Gtk.main_quit()
                return
            started.update(pid=pid, web=ticks(pid), ui=ticks(os.getpid()))
            at = time.monotonic()
        elif title.startswith("DONE "):
            _, frames, scrolls, seconds = title.split()
            took = time.monotonic() - at
            web = (ticks(started["pid"]) - started["web"]) / hz / took * 100
            ui = (ticks(os.getpid()) - started["ui"]) / hz / took * 100
            print(
                f"{mode}/{test}: {frames} frames ({int(frames) / float(seconds):.0f} fps), "
                f"{scrolls} scroll events ({int(scrolls) / float(seconds):.0f}/s) in {seconds} s, "
                f"web process {web:.0f}%, ui {ui:.0f}%",
                flush=True,
            )
            Gtk.main_quit()

    view.connect("notify::title", on_title)
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
