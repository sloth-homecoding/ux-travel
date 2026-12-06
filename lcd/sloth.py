#!/usr/bin/env python3
"""Draw a sloth hanging from a branch for the UniFi Express's 160x80 LCD.

Pure Python (no Pillow): shapes are drawn at SS times the size and averaged
down, which gives smooth edges. Writes a PNG.
    python3 sloth.py out.png [scale]   # scale > 1 also writes a big preview
"""
import math
import struct
import sys
import zlib

W, H, SS = 160, 80, 4
BW, BH = W * SS, H * SS
px = [[(0, 0, 0)] * BW for _ in range(BH)]


def hexc(h):
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def fill(inside, box, color):
    x0, y0, x1, y1 = (int(v * SS) for v in box)
    c = hexc(color) if isinstance(color, str) else color
    for y in range(max(0, y0), min(BH, y1 + 1)):
        fy = (y + 0.5) / SS
        row = px[y]
        for x in range(max(0, x0), min(BW, x1 + 1)):
            if inside((x + 0.5) / SS, fy):
                row[x] = c


def ellipse(cx, cy, rx, ry, color, angle=0.0):
    ca, sa = math.cos(math.radians(angle)), math.sin(math.radians(angle))

    def inside(x, y):
        dx, dy = x - cx, y - cy
        u, v = dx * ca + dy * sa, -dx * sa + dy * ca
        return (u / rx) ** 2 + (v / ry) ** 2 <= 1.0

    r = max(rx, ry)
    fill(inside, (cx - r - 1, cy - r - 1, cx + r + 1, cy + r + 1), color)


def capsule(x1, y1, x2, y2, r, color):
    dx, dy = x2 - x1, y2 - y1
    ll = dx * dx + dy * dy or 1e-9

    def inside(x, y):
        t = max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / ll))
        ex, ey = x - (x1 + t * dx), y - (y1 + t * dy)
        return ex * ex + ey * ey <= r * r

    fill(inside, (min(x1, x2) - r - 1, min(y1, y2) - r - 1,
                  max(x1, x2) + r + 1, max(y1, y2) + r + 1), color)


def curve(points, r, color):
    for (a, b), (c, d) in zip(points, points[1:]):
        capsule(a, b, c, d, r, color)


def arc(cx, cy, rx, ry, a0, a1, r, color, n=24):
    pts = [(cx + rx * math.cos(math.radians(a0 + (a1 - a0) * i / n)),
            cy + ry * math.sin(math.radians(a0 + (a1 - a0) * i / n)))
           for i in range(n + 1)]
    curve(pts, r, color)


def leaf(x, y, angle, size=1.0):
    ellipse(x, y, 6 * size, 2.6 * size, "4c9a3f", angle)
    a = math.radians(angle)
    capsule(x - 5 * size * math.cos(a), y - 5 * size * math.sin(a),
            x + 5 * size * math.cos(a), y + 5 * size * math.sin(a), 0.35, "2f6b2a")


# -- background: dusk-jungle gradient
top, bot = hexc("123b33"), hexc("08201c")
for y in range(BH):
    t = y / (BH - 1)
    c = tuple(int(top[i] + (bot[i] - top[i]) * t) for i in range(3))
    px[y] = [c] * BW

# far foliage
for x, y, a, s in ((8, 70, -30, 1.4), (20, 76, 20, 1.6), (150, 72, 25, 1.5),
                   (138, 77, -15, 1.3), (4, 56, 40, 1.1), (156, 58, -40, 1.1)):
    ellipse(x, y, 7 * s, 3 * s, "17493a", a)

# -- branch
curve([(-4, 13), (40, 10), (80, 11), (120, 9), (164, 12)], 4.2, "5b3a24")
curve([(-4, 11.5), (40, 8.5), (80, 9.5), (120, 7.5), (164, 10.5)], 1.2, "7a5236")
curve([(124, 9), (136, 2), (144, -2)], 2.0, "5b3a24")
for x, y, a, s in ((18, 18, 35, 1.0), (28, 17, -25, 0.9), (134, 3, -30, 1.0),
                   (144, 5, 25, 0.9), (150, 15, 40, 1.0), (8, 6, -20, 0.9)):
    leaf(x, y, a, s)

FUR, FUR_D, FUR_L = "8a6545", "6b4c33", "a98462"

# -- arms up to the branch (behind the body)
capsule(60, 40, 54, 12, 6.0, FUR_D)
capsule(100, 40, 106, 12, 6.0, FUR_D)
for x in (50.5, 54, 57.5):                 # claws curled over the branch
    arc(x, 9.5, 2.0, 3.2, 180, 330, 0.75, "e8dcc4", 10)
for x in (102.5, 106, 109.5):
    arc(x, 9.5, 2.0, 3.2, 210, 360, 0.75, "e8dcc4", 10)

# -- body
ellipse(80, 58, 30, 22, FUR)
for x0, y0, x1, y1 in ((60, 52, 64, 64), (70, 60, 72, 72), (90, 60, 88, 72),
                       (100, 52, 96, 64), (80, 66, 80, 76)):
    capsule(x0, y0, x1, y1, 0.6, FUR_D)
ellipse(80, 78, 26, 6, FUR_D)               # legs tucked under, cut by the edge

# -- head
ellipse(80, 40, 21, 17.5, FUR_L)
for a in range(200, 341, 20):               # tufty crown
    x = 80 + 20 * math.cos(math.radians(a))
    y = 40 + 16.5 * math.sin(math.radians(a))
    ellipse(x, y, 3, 2.2, FUR_L, a + 90)
ellipse(80, 42.5, 16.5, 12.5, "efe2c8")    # face mask

# eye patches slope down and out
ellipse(71.5, 41.5, 7.2, 3.6, "3a2818", 22)
ellipse(88.5, 41.5, 7.2, 3.6, "3a2818", -22)
for x in (72.5, 87.5):
    ellipse(x, 41, 2.5, 2.5, "0d0907")
    ellipse(x - 0.8, 40.1, 0.9, 0.9, "ffffff")

ellipse(80, 47.5, 3.6, 2.4, "2a1c12")      # nose
ellipse(79, 47, 1.0, 0.6, "6a5040")
arc(80, 49.5, 5.5, 3.6, 25, 155, 0.6, "3a2818")   # smile
ellipse(70, 49.5, 2.4, 1.4, "e8b7a0")       # cheeks
ellipse(90, 49.5, 2.4, 1.4, "e8b7a0")


def downsample():
    out = []
    n = SS * SS
    for y in range(H):
        rows = px[y * SS:(y + 1) * SS]
        line = []
        for x in range(W):
            r = g = b = 0
            for row in rows:
                for c in row[x * SS:(x + 1) * SS]:
                    r += c[0]; g += c[1]; b += c[2]
            line.append((r // n, g // n, b // n))
        out.append(line)
    return out


def write_png(path, img, scale=1):
    h, w = len(img) * scale, len(img[0]) * scale
    raw = bytearray()
    for line in img:
        row = bytearray([0])
        for c in line:
            row += bytes(c) * scale
        raw += bytes(row) * scale

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)

    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n")
        f.write(chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)))
        f.write(chunk(b"IDAT", zlib.compress(bytes(raw), 9)))
        f.write(chunk(b"IEND", b""))


if __name__ == "__main__":
    img = downsample()
    out = sys.argv[1] if len(sys.argv) > 1 else "sloth.png"
    write_png(out, img)
    if len(sys.argv) > 2:
        write_png(out.replace(".png", "-x%s.png" % sys.argv[2]), img, int(sys.argv[2]))
