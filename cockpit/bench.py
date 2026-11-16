#!/usr/bin/env python3
"""Write bench.png: the page's two soft lights (style.css, `body`), baked.

    python3 cockpit/bench.py

The same two radial gradients the body used to draw live, as a small
transparent PNG the page stretches over `--bg`. Behind the translucent panels
WebKitGTK repainted the live gradients on every frame a panel scrolled, which
held a 30-job Background panel near 160 frames in 6 s against about 200 with the
bitmap (window/scrollprobe.py, Xvfb, 2026-11-16). Teal and violet are the same
in every theme, so one file serves them all. Rerun after changing a light.
"""

import math
import pathlib
import struct
import zlib

W, H = 192, 120
# (centre x, centre y, radius x, radius y) as fractions of the page, the
# colour, its alpha at the centre; each fades to nothing at 60% of its radius.
LIGHTS = (
    ((0.18, -0.10, 1.2, 0.7), (0, 229, 204), 0.09),   # top left, teal
    ((1.00, 1.00, 0.8, 0.6), (139, 92, 246), 0.06),   # bottom right, violet
)


def pixel(u: float, v: float) -> bytes:
    """Premultiplied 'over', the first light on top, as CSS stacks them."""
    r = g = b = a = 0.0
    for (cx, cy, rx, ry), rgb, peak in reversed(LIGHTS):
        t = math.hypot((u - cx) / rx, (v - cy) / ry) / 0.6
        alpha = peak * (1 - t) if t < 1 else 0.0
        r, g, b = (c * alpha + old * (1 - alpha) for c, old in zip(rgb, (r, g, b), strict=True))
        a = alpha + a * (1 - alpha)
    if a == 0:
        return bytes(4)
    return bytes((round(r / a), round(g / a), round(b / a), round(a * 255)))


def png() -> bytes:
    rows = b"".join(b"\0" + b"".join(pixel((x + 0.5) / W, (y + 0.5) / H) for x in range(W))
                    for y in range(H))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", W, H, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))


if __name__ == "__main__":
    out = pathlib.Path(__file__).with_name("bench.png")
    out.write_bytes(png())
    print(f"{out} {out.stat().st_size} bytes")
