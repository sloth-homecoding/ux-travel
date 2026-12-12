"""Status picture for the UniFi Express's 160x80 front screen.

Plain Python (the UX has no Pillow): a small TrueType reader and an
anti-aliased scanline rasterizer, using the Lato fonts that ship with UniFi's
web apps on the router. render() writes a PNG that the agent shows through
udr-ui's test.image command.

    python3 screen.py out.png [fonts-dir] [scale]     # preview with sample text
"""
import glob
import math
import os
import struct
import zlib

W, H = 160, 80
FONT_DIRS = (
    "/data/travel/lcd/fonts",
    "/usr/lib/unifi/webapps/ROOT/app-unifi/react/fonts",
    "/usr/share/unifi-core/app/node_modules/@ubnt/uhd-setup/dist/fonts",
)


class Font:
    def __init__(self, path):
        d = self.d = open(path, "rb").read()
        self.t = {}
        for i in range(struct.unpack(">H", d[4:6])[0]):
            tag, _, off, ln = struct.unpack(">4sIII", d[12 + 16 * i:28 + 16 * i])
            self.t[tag.decode("latin1")] = off
        h = self.t["head"]
        self.upem = struct.unpack(">H", d[h + 18:h + 20])[0]
        self.locfmt = struct.unpack(">h", d[h + 50:h + 52])[0]
        hh = self.t["hhea"]
        self.ascent, self.descent = struct.unpack(">hh", d[hh + 4:hh + 8])
        self.nhm = struct.unpack(">H", d[hh + 34:hh + 36])[0]
        self.cmap = self._cmap()
        self.cache = {}

    def _cmap(self):
        d, c = self.d, self.t["cmap"]
        best = None
        for i in range(struct.unpack(">H", d[c + 2:c + 4])[0]):
            pid, eid, off = struct.unpack(">HHI", d[c + 4 + 8 * i:c + 12 + 8 * i])
            fmt = struct.unpack(">H", d[c + off:c + off + 2])[0]
            if fmt == 12:
                best = (12, c + off)
                break
            if fmt == 4 and pid in (0, 3) and best is None:
                best = (4, c + off)
        m = {}
        if not best:
            return m
        fmt, o = best
        if fmt == 4:
            n2 = struct.unpack(">H", d[o + 6:o + 8])[0]
            n = n2 // 2
            ends = struct.unpack(">%dH" % n, d[o + 14:o + 14 + n2])
            starts = struct.unpack(">%dH" % n, d[o + 16 + n2:o + 16 + 2 * n2])
            deltas = struct.unpack(">%dh" % n, d[o + 16 + 2 * n2:o + 16 + 3 * n2])
            rp = o + 16 + 3 * n2
            roffs = struct.unpack(">%dH" % n, d[rp:rp + n2])
            for i in range(n):
                for ch in range(starts[i], ends[i] + 1):
                    if ch == 0xFFFF:
                        continue
                    if roffs[i] == 0:
                        g = (ch + deltas[i]) & 0xFFFF
                    else:
                        a = rp + 2 * i + roffs[i] + 2 * (ch - starts[i])
                        g = struct.unpack(">H", d[a:a + 2])[0]
                        g = (g + deltas[i]) & 0xFFFF if g else 0
                    if g:
                        m[ch] = g
        else:
            for i in range(struct.unpack(">I", d[o + 12:o + 16])[0]):
                s, e, g = struct.unpack(">III", d[o + 16 + 12 * i:o + 28 + 12 * i])
                for ch in range(s, e + 1):
                    m[ch] = g + ch - s
        return m

    def gid(self, ch):
        return self.cmap.get(ord(ch)) or self.cmap.get(ord("?"), 0)

    def advance(self, g):
        hm = self.t["hmtx"]
        i = min(g, self.nhm - 1)
        return struct.unpack(">H", self.d[hm + 4 * i:hm + 4 * i + 2])[0]

    def glyph(self, g):
        """Contours as lists of (x, y, on_curve) in font units."""
        if g in self.cache:
            return self.cache[g]
        d, lo = self.d, self.t["loca"]
        if self.locfmt == 0:
            a, b = (2 * v for v in struct.unpack(">HH", d[lo + 2 * g:lo + 2 * g + 4]))
        else:
            a, b = struct.unpack(">II", d[lo + 4 * g:lo + 4 * g + 8])
        out = []
        if b > a:
            p = self.t["glyf"] + a
            nc = struct.unpack(">h", d[p:p + 2])[0]
            p += 10
            if nc >= 0:
                ends = struct.unpack(">%dH" % nc, d[p:p + 2 * nc])
                p += 2 * nc
                npts = ends[-1] + 1 if nc else 0
                p += 2 + struct.unpack(">H", d[p:p + 2])[0]      # skip hinting
                flags = []
                while len(flags) < npts:
                    f = d[p]
                    p += 1
                    flags.append(f)
                    if f & 8:
                        flags.extend([f] * d[p])
                        p += 1
                coords = []
                for short, same in ((2, 16), (4, 32)):
                    v, vals = 0, []
                    for f in flags:
                        if f & short:
                            v += d[p] if f & same else -d[p]
                            p += 1
                        elif not f & same:
                            v += struct.unpack(">h", d[p:p + 2])[0]
                            p += 2
                        vals.append(v)
                    coords.append(vals)
                start = 0
                for e in ends:
                    out.append([(coords[0][i], coords[1][i], flags[i] & 1) for i in range(start, e + 1)])
                    start = e + 1
            else:                                        # composite (accented letters)
                while True:
                    fl, sub = struct.unpack(">HH", d[p:p + 4])
                    p += 4
                    if fl & 1:
                        dx, dy = struct.unpack(">hh", d[p:p + 4])
                        p += 4
                    else:
                        dx, dy = struct.unpack(">bb", d[p:p + 2])
                        p += 2
                    if not fl & 2:
                        dx = dy = 0
                    sx = sy = 1.0
                    s01 = s10 = 0.0
                    if fl & 8:
                        sx = sy = struct.unpack(">h", d[p:p + 2])[0] / 16384
                        p += 2
                    elif fl & 0x40:
                        sx, sy = (v / 16384 for v in struct.unpack(">hh", d[p:p + 4]))
                        p += 4
                    elif fl & 0x80:
                        sx, s01, s10, sy = (v / 16384 for v in struct.unpack(">hhhh", d[p:p + 8]))
                        p += 8
                    for c in self.glyph(sub):
                        out.append([(x * sx + y * s10 + dx, x * s01 + y * sy + dy, on) for x, y, on in c])
                    if not fl & 0x20:
                        break
        self.cache[g] = out
        return out


def flatten(contour, steps=5):
    seq = []
    n = len(contour)
    for i in range(n):
        x, y, on = contour[i]
        nx, ny, non = contour[(i + 1) % n]
        seq.append((x, y, on))
        if not on and not non:
            seq.append(((x + nx) / 2, (y + ny) / 2, 1))
    if not seq:
        return []
    k = next(i for i, q in enumerate(seq) if q[2])
    seq = seq[k:] + seq[:k]
    cur, m, i = seq[0], len(seq), 1
    pts = [(cur[0], cur[1])]
    while i <= m:
        q = seq[i % m]
        if q[2]:
            pts.append((q[0], q[1]))
            cur, i = q, i + 1
        else:
            e = seq[(i + 1) % m]
            for s in range(1, steps + 1):
                t = s / steps
                u = 1 - t
                pts.append((u * u * cur[0] + 2 * u * t * q[0] + t * t * e[0],
                            u * u * cur[1] + 2 * u * t * q[1] + t * t * e[1]))
            cur, i = e, i + 2
    return pts


class Canvas:
    def __init__(self, bg):
        self.px = [[list(bg) for _ in range(W)] for _ in range(H)]

    def blend(self, x, y, color, a):
        if a <= 0 or not (0 <= x < W and 0 <= y < H):
            return
        a = min(a, 1.0)
        p = self.px[y][x]
        for i in range(3):
            p[i] += (color[i] - p[i]) * a

    def rect(self, x0, y0, x1, y1, color):
        for y in range(max(0, y0), min(H, y1)):
            for x in range(max(0, x0), min(W, x1)):
                self.px[y][x] = list(color)

    def dot(self, cx, cy, r, color):
        for y in range(int(cy - r - 1), int(cy + r + 2)):
            for x in range(int(cx - r - 1), int(cx + r + 2)):
                self.blend(x, y, color, r + 0.5 - math.hypot(x + 0.5 - cx, y + 0.5 - cy))

    def text(self, x, base, s, font, size, color, track=0.0, sub=5):
        """Draw s with its baseline at y=base; returns the advance width."""
        sc = size / font.upem
        edges, pen = [], x
        for ch in s:
            g = font.gid(ch)
            for c in font.glyph(g):
                pts = flatten(c)
                for (x0, y0), (x1, y1) in zip(pts, pts[1:] + pts[:1]):
                    X0, Y0 = pen + x0 * sc, base - y0 * sc
                    X1, Y1 = pen + x1 * sc, base - y1 * sc
                    if Y0 != Y1:
                        edges.append((X0, Y0, X1, Y1))
            pen += font.advance(g) * sc + track
        if not edges:
            return pen - x
        top = max(0, int(min(min(e[1], e[3]) for e in edges)))
        bot = min(H, int(max(max(e[1], e[3]) for e in edges)) + 1)
        w = 1.0 / sub
        for row in range(top, bot):
            cov = [0.0] * (W + 1)
            live = [e for e in edges if min(e[1], e[3]) <= row + 1 and max(e[1], e[3]) >= row]
            for j in range(sub):
                ys = row + (j + 0.5) * w
                hits = []
                for x0, y0, x1, y1 in live:
                    if (y0 <= ys < y1) or (y1 <= ys < y0):
                        hits.append((x0 + (ys - y0) * (x1 - x0) / (y1 - y0), 1 if y1 > y0 else -1))
                hits.sort()
                wind = 0
                for k in range(len(hits) - 1):
                    wind += hits[k][1]
                    if wind:
                        xa, xb = max(0.0, hits[k][0]), min(float(W), hits[k + 1][0])
                        if xb <= xa:
                            continue
                        ia, ib = int(xa), int(xb)
                        if ia == ib:
                            cov[ia] += (xb - xa) * w
                        else:
                            cov[ia] += (ia + 1 - xa) * w
                            for q in range(ia + 1, ib):
                                cov[q] += w
                            cov[ib] += (xb - ib) * w
            for px in range(W):
                if cov[px] > 0.002:
                    self.blend(px, row, color, cov[px])
        return pen - x

    def png(self):
        raw = bytearray()
        for row in self.px:
            raw.append(0)
            for p in row:
                raw += bytes(max(0, min(255, int(v + 0.5))) for v in p)
        return encode_png(W, H, bytes(raw))


def encode_png(w, h, raw):
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


_FONTS = {}
LAST = None


def font(weight):
    if weight not in _FONTS:
        for d in FONT_DIRS:
            hits = sorted(glob.glob(os.path.join(d, "Lato-%s*.ttf" % weight)))
            if hits:
                _FONTS[weight] = Font(hits[0])
                break
        else:
            raise FileNotFoundError("Lato-%s font not found" % weight)
    return _FONTS[weight]


def width(s, f, size, track=0.0):
    sc = size / f.upem
    return sum(f.advance(f.gid(c)) * sc for c in s) + track * max(0, len(s) - 1)


# The front window is an oval: the panel's corners and edges are hidden behind
# it. Text is kept inside this ellipse (half-axes in px, centred on the panel).
OVAL_A, OVAL_B = 88.0, 46.0
PAD = 3                                         # extra clearance from the oval's edge


def room(top, bottom):
    """Usable width, centred, for text that spans rows top..bottom."""
    w = float(W)
    for y in (top, bottom):
        dy = abs(y - H / 2)
        if dy >= OVAL_B:
            return 0.0
        w = min(w, 2 * OVAL_A * math.sqrt(1 - (dy / OVAL_B) ** 2))
    return max(0.0, w - 2 * PAD)


def extent(base, size):
    """Rows a line of Lato at this size and baseline covers (caps to descenders)."""
    return base - 0.73 * size, base + 0.22 * size


def fit(s, f, base, sizes=(17, 16, 15, 14, 13, 12)):
    """Largest size at which s fits the oval on this baseline; else the
    smallest, cut with an ellipsis."""
    for size in sizes:
        if width(s, f, size) <= room(*extent(base, size)):
            return s, size
    size = sizes[-1]
    limit = room(*extent(base, size))
    while s and width(s + "…", f, size) > limit:
        s = s[:-1]
    return s.rstrip() + "…", size


BG = (10, 18, 22)
LABEL = (128, 150, 158)
TEXT = (245, 247, 248)
DIM = (120, 132, 138)
RULE = (34, 48, 54)
COLORS = {"green": (70, 209, 124), "amber": (245, 176, 65), "red": (240, 88, 88),
          "blue": (96, 165, 250), "grey": (120, 132, 138)}


def clean(s):
    return "".join(c if c.isprintable() else "?" for c in s).strip()


def _label(cv, s, base):
    """The small caps line: "LABEL", or "LABEL  • STATUS" centred as one line."""
    cx = W / 2
    label = s["label"].upper()
    lw = width(label, font("Bold"), 9, 0.8)
    if s.get("badge"):
        bold = font("Bold")
        col = COLORS.get(s.get("color"), COLORS["grey"])
        badge = s["badge"].upper()
        bw = width(badge, bold, 9, 0.6)
        x = cx - (lw + 13 + bw) / 2
        cv.text(x, base, label, bold, 9, LABEL, track=0.8)
        cv.dot(x + lw + 6.5, base - 3.2, 2.2, col)
        cv.text(x + lw + 13, base, badge, bold, 9, col, track=0.6)
    else:
        cv.text(cx - lw / 2, base, label, font("Bold"), 9, LABEL, track=0.8)


_BASE = {}
STRIP = 23                                      # rows 0-22 hold the top label line (baseline 17)


def _base(sections):
    """Everything but the top label line, drawn once per layout and kept (the
    router has no Pillow: a whole picture takes most of a second there)."""
    key = repr([{k: v for k, v in s.items() if i or k in ("text", "dim")} for i, s in enumerate(sections)])
    hit = _BASE.get("key") == key
    if not hit:
        bold, regular = font("Bold"), font("Regular")
        base = Canvas(BG)
        cx = W / 2
        for i, s in enumerate(sections):
            label_base, text_base = (17, 35) if i == 0 else (51, 69)
            if i:
                base.rect(int(cx - 24), 42, int(cx + 24), 43, RULE)
                _label(base, s, label_base)
            f = regular if s.get("dim") else bold
            txt, size = fit(clean(s["text"]) or "—", f, text_base)
            base.text(cx - width(txt, f, size) / 2, text_base, txt, f, size, DIM if s.get("dim") else TEXT)
        _BASE.clear()
        _BASE.update(key=key, canvas=base, strips={})
    return _BASE


def compose(sections):
    """The picture as a Canvas: the kept base with the top label line on it."""
    sections = sections[:2]
    base = _base(sections)["canvas"]
    cv = Canvas.__new__(Canvas)
    cv.px = [[p[:] for p in row] for row in base.px[:STRIP]] + base.px[STRIP:]
    if sections:
        _label(cv, sections[0], 17)             # stays above row STRIP; the rest is shared
    global LAST
    LAST = cv
    return cv


def _565(rows):
    out = bytearray(len(rows) * W * 2)
    i = 0
    for row in rows:
        for r, g, b in row:
            r, g, b = (max(0, min(255, int(v + 0.5))) for v in (r, g, b))
            v = (r >> 3) << 11 | (g >> 2) << 5 | b >> 3
            out[i] = v & 0xFF
            out[i + 1] = v >> 8
            i += 2
    return bytes(out)


def rgb565(sections):
    """The picture in the panel's own pixel format (/dev/fb0: 16-bit
    little-endian RGB565, 160x80, rows back to back). Only the top strip is
    drawn per call, and strips already drawn (the same speed again) are kept."""
    sections = sections[:2]
    base = _base(sections)
    if "rest" not in base:
        base["rest"] = _565(base["canvas"].px[STRIP:])
    key = repr(sections[0]) if sections else ""
    strip = base["strips"].get(key)
    if strip is None:
        if len(base["strips"]) > 200:
            base["strips"].clear()
        strip = base["strips"][key] = _565(compose(sections).px[:STRIP])
    return strip + base["rest"]


def render(sections, path=None):
    """sections: two dicts with label, text, dim (grey text), and optionally
    badge (short status word) and color (a COLORS key). Returns PNG bytes.
    Everything is centred and kept inside the oval window (see OVAL_A/B)."""
    data = compose(sections).png()
    if path:
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    return data


if __name__ == "__main__":
    import sys
    out = sys.argv[1] if len(sys.argv) > 1 else "screen.png"
    if len(sys.argv) > 2:
        FONT_DIRS = (sys.argv[2],) + FONT_DIRS
    data = render([
        {"label": "UPL", "text": "Hotel-Guest-5G", "badge": "24 Mbps", "color": "green"},
        {"label": "Wi-Fi", "text": "travel", "badge": "3 devices", "color": "blue"},
    ], out)
    if len(sys.argv) > 3:                       # nearest-neighbour enlargement for a preview
        k = int(sys.argv[3])
        if len(sys.argv) > 4:                   # outline the assumed oval window
            for t in range(720):
                a = math.radians(t / 2)
                x, y = int(cx := W / 2 + OVAL_A * math.cos(a)), int(H / 2 + OVAL_B * math.sin(a))
                if 0 <= x < W and 0 <= y < H:
                    LAST.px[y][x] = [255, 0, 255]
        big = bytearray()
        for row in LAST.px:
            line = b"".join(bytes(max(0, min(255, int(v + 0.5))) for v in p) * k for p in row)
            big += (b"\x00" + line) * k
        with open(out.replace(".png", "-x%d.png" % k), "wb") as f:
            f.write(encode_png(W * k, H * k, bytes(big)))
