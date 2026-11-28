"""Her face: Delilah drawn as text.

A small grey picture of her (ranger hat, braids, striped scarf, freckles,
big bright eyes, a soft smile) is drawn with cairo, then turned into text in
one of the STYLES. hud.py shows it; the style is settings "hud": "face".
(The design exploration pages are not part of this repo.)

    python3 face.py STYLE [MODE]   print one frame to the terminal

Only cairo is needed (system Python, like hud.py).
"""
import math
import random
import sys

import cairo

W, H = 200, 250                     # the picture she is drawn in
TAU = 2 * math.pi
BOX = (8, 8, 184, 200)              # what the HUD shows: the whole hat brim, face, scarf (narrower cut the brim)
TOWER_H = 300                       # the lookout-tower scene: her on the catwalk, the tower below (short legs: she stays big)
DECK = 200                          # the catwalk's floor in the tower scene (she is drawn above it)
TOWER_BOX = (0, 0, 200, TOWER_H)

# id: (name on the page, what it is)
STYLES = {
    "name":  ("Her name", "only the letters of her name, by how much ink they use"),
    "typed": ("Typewriter", "her name spelled across her, capitals where she's brightest"),
    "term":  ("Terminal", "classic ASCII: dots and symbols"),
    "pixel": ("Pixel", "half blocks, like a game sprite"),
    "block": ("Signal", "shade blocks with the magenta glitch"),
    "dots":  ("LED sign", "dot-matrix dots"),
    "trail": ("Trail", "her name style in cyan, violet and magenta"),
    "core":  ("Classic", "the old animated circle, no face"),
}
DEFAULT = "name"
RAMPS = {"name": " .:ilLIEAHD", "trail": " .:ilLIEAHD", "term": " .,:;-=+*#%@",
         "block": " ░▒▓█", "dots": " ·•●"}
BAYER = ((0, 8, 2, 10), (12, 4, 14, 6), (3, 11, 1, 9), (15, 7, 13, 5))

# what she does, per HUD state (hud.py's view modes)
MODES = {
    "idle":   dict(open=1.0,  look=(0, 0),   brow=0.0, smile=0.6, rings=0, orbit=0, happy=0),
    "listen": dict(open=1.15, look=(0, 0),   brow=2.5, smile=0.4, rings=0, orbit=0, happy=0),   # rings in letters = clutter
    "think":  dict(open=0.9,  look=(3, -3),  brow=1.5, smile=0.2, rings=0, orbit=1, happy=0),
    "talk":   dict(open=1.0,  look=(0, 0.5), brow=1.0, smile=0.5, rings=0, orbit=0, happy=0),
    "happy":  dict(open=1.0,  look=(0, 0),   brow=2.0, smile=1.0, rings=0, orbit=0, happy=1),
}
FROM_HUD = {"listen": "listen", "think": "think", "work": "think", "talk": "talk", "rest": "idle"}


def _ease(a, b, k):
    return a + (b - a) * k


class Face:
    """Her expression, eased from one state to the next, and the picture."""

    def __init__(self, scene=None):
        """scene "tower": she stands on a fire-lookout tower's catwalk and
        rises from behind the railing (pop 0 -> 1) when she appears."""
        self.mode = "idle"
        self.s = dict(MODES["idle"], mouth=0.0)
        self.blink_at, self.next_blink = -9.0, 1.5
        self.scene = scene
        self.pop = 1.0
        self.surface = cairo.ImageSurface(cairo.FORMAT_RGB24, W, TOWER_H if scene == "tower" else H)

    def step(self, mode, t, dt, speaking=False):
        self.mode = mode = FROM_HUD.get(mode, mode if mode in MODES else "idle")
        target, s, k = MODES[mode], self.s, min(1.0, dt * 7)
        for key in ("open", "brow", "smile", "rings", "orbit", "happy"):
            s[key] = _ease(s[key], target[key], k)
        s["look"] = (_ease(s["look"][0], target["look"][0], k), _ease(s["look"][1], target["look"][1], k))
        talking = mode == "talk" and speaking
        syll = abs(math.sin(t * 12.5) * math.sin(t * 4.1 + 1))
        word = 1 if math.sin(t * 2.1) > -0.55 else 0
        want = syll * word if talking else (0.55 + 0.25 * abs(math.sin(t * 9)) if mode == "happy" else 0)
        s["mouth"] = _ease(s["mouth"], want, min(1.0, dt * 18))
        self.pop = _ease(self.pop, 1.0, min(1.0, dt * 5))
        if t > self.next_blink and mode != "happy":
            self.blink_at, self.next_blink = t, t + 2.8 + random.random() * 3

    # --- the picture -------------------------------------------------------
    def draw(self, t):
        s, cr = self.s, cairo.Context(self.surface)
        g = lambda v, a=1.0: cr.set_source_rgba(v / 255, v / 255, v / 255, a)
        cr.set_source_rgb(0, 0, 0)
        cr.paint()
        tower = self.scene == "tower"
        if tower:                                   # her, above the catwalk, rising out of the tower
            cr.save()
            cr.rectangle(0, 0, W, DECK)
            cr.clip()
            cr.translate(0, (1 - self.pop) * 150)
        bob = math.sin(t * 1.3) * 1.6 + (-2 if self.mode == "listen" else 0)
        tilt = 0.06 if self.mode == "think" else -0.035 if self.mode == "listen" else math.sin(t * 0.7) * 0.015
        cr.translate(100, 125 + bob)
        cr.rotate(tilt)
        cr.translate(-100, -125)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)

        def ell(x, y, rx, ry):
            cr.save(); cr.translate(x, y); cr.scale(rx, ry); cr.arc(0, 0, 1, 0, TAU); cr.restore()

        def quad(cx, cy, x, y):
            x0, y0 = cr.get_current_point()
            cr.curve_to(x0 + 2 / 3 * (cx - x0), y0 + 2 / 3 * (cy - y0), x + 2 / 3 * (cx - x), y + 2 / 3 * (cy - y), x, y)

        def rrect(x, y, w, h, r):
            cr.new_sub_path()
            cr.arc(x + w - r, y + r, r, -math.pi / 2, 0); cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
            cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi); cr.arc(x + r, y + r, r, math.pi, 1.5 * math.pi)
            cr.close_path()

        def fill(v):
            g(v); cr.fill()

        def stroke(v, w):
            g(v); cr.set_line_width(w); cr.stroke()

        if s["rings"] > 0.02:                       # listening: rings going out
            for i in range(3):
                p = (t * 0.55 + i / 3) % 1
                ell(100, 116, 78 + p * 32, 88 + p * 32)
                g(200, (1 - p) * 0.8 * s["rings"]); cr.set_line_width(3); cr.stroke()
        for side in (-1, 1):                        # braids
            for i in range(6):
                ell(100 + side * (47 + i * 1.4), 132 + i * 15, 9, 9)
                g(118); cr.fill_preserve(); stroke(40, 2)
            cr.rectangle(100 + side * 55 - 5, 218, 10, 5); fill(200)
        ell(100, 106, 60, 60); fill(118)
        ell(100, 238, 88, 54); fill(90)             # coat
        rrect(66, 164, 68, 24, 10); fill(165)       # scarf
        cr.rectangle(110, 178, 20, 46); fill(165)
        for y in (192, 204, 216):
            cr.move_to(110, y); cr.line_to(130, y); stroke(80, 3)
        for x in (80, 94, 108, 122):
            cr.move_to(x, 166); cr.line_to(x, 186); stroke(80, 3)
        cr.rectangle(89, 158, 22, 30); fill(160)    # neck
        cr.rectangle(89, 158, 22, 6); fill(90)
        cr.move_to(100, 54)                         # head
        cr.curve_to(65, 54, 50, 80, 50, 108); cr.curve_to(50, 140, 76, 166, 100, 168)
        cr.curve_to(124, 166, 150, 140, 150, 108); cr.curve_to(150, 80, 135, 54, 100, 54)
        g(178); cr.fill_preserve(); stroke(0, 4)
        for x, y in ((66, 128), (72, 133), (62, 134), (134, 128), (128, 133), (138, 134)):
            cr.arc(x, y, 2.3, 0, TAU); fill(45)     # freckles
        cr.move_to(100, 125); cr.line_to(102, 130); stroke(105, 3)   # nose
        m, my = s["mouth"], 143
        if m > 0.08:
            ell(100, my + 1, 5.5 + m * 2.5, 1.6 + m * 5.5); fill(0)
        else:
            sm = s["smile"]
            cr.move_to(90, my - sm * 2); quad(100, my + 3 + sm * 5, 110, my - sm * 2); stroke(0, 4.5)
        bt = t - self.blink_at
        blink = abs(bt - 0.08) / 0.08 if 0 <= bt < 0.16 else 1
        opened = max(0.0, s["open"] * blink)
        for x in (78, 122):                         # eyes: big, two shines
            y, rx, ry = 114, 9, 11.5 * min(opened, 1.2)
            if s["happy"] > 0.5:
                cr.move_to(x - rx - 1, y + 2); quad(x, y - 9, x + rx + 1, y + 2); stroke(0, 5)
            elif opened < 0.2:
                cr.move_to(x - rx - 1, y); quad(x, y + 6, x + rx + 1, y); stroke(0, 5)
            else:
                ox, oy = s["look"][0] * 0.7, s["look"][1] * 0.7
                ell(x + ox, y + oy, rx, ry); fill(0)
                cr.arc(x + ox - rx * 0.35, y + oy - ry * 0.4, 3.4, 0, TAU); fill(255)
                cr.arc(x + ox + rx * 0.35, y + oy + ry * 0.35, 1.8, 0, TAU); fill(255)
        for x in (54, 146):                         # side hair + side-swept fringe
            ell(x, 118, 9, 22); fill(118)
        cr.move_to(48, 108); cr.curve_to(48, 70, 80, 62, 100, 62); cr.curve_to(124, 62, 152, 70, 152, 100)
        cr.curve_to(130, 84, 100, 80, 76, 98); cr.curve_to(64, 104, 54, 106, 48, 108); fill(118)
        ell(100, 74, 88, 13); g(175); cr.fill_preserve(); stroke(0, 3.5)   # ranger hat: brim
        cr.move_to(64, 72); cr.line_to(72, 30); quad(100, 20, 128, 30); cr.line_to(136, 72); cr.close_path()
        g(150); cr.fill_preserve(); stroke(0, 3.5)  # crown
        for x in (86, 100, 114):
            cr.move_to(x, 26); cr.line_to(x + (x - 100) * 0.15, 40); stroke(90, 3)
        cr.rectangle(65, 60, 70, 9); fill(40)       # band
        cr.arc(120, 64, 2.5, 0, TAU); fill(150)     # badge: small and dim (bright, it read as letters)
        by, lift = 101 - s["brow"], 3 if self.mode == "think" else 0
        cr.move_to(70, by + 1); quad(78, by - 3, 86, by); stroke(20, 3.4)
        cr.move_to(114, by - lift); quad(122, by - 3 - lift, 130, by + 1); stroke(20, 3.4)
        if s["orbit"] > 0.02:                       # thinking: dots going round
            cr.identity_matrix()
            for i in range(3):
                a = t * 2.2 + i * 2.09
                cr.arc(100 + math.cos(a) * 88, 118 + math.sin(a) * 100, 4.5, 0, TAU); g(255, s["orbit"]); cr.fill()
        if tower:
            cr.restore()
            self._tower(cr, g)
        self.surface.flush()

    def _tower(self, cr, g):
        """A fire-lookout tower in front of / below her: catwalk railing, deck,
        two splayed legs with X braces down to the bottom of the picture."""
        cr.identity_matrix()
        cr.set_line_cap(cairo.LINE_CAP_BUTT)

        def line(x0, y0, x1, y1, v, w):
            cr.move_to(x0, y0); cr.line_to(x1, y1); g(v); cr.set_line_width(w); cr.stroke()
        for x in range(22, 182, 20):                 # railing posts
            line(x, 168, x, DECK, 150, 4)
        line(18, 169, 182, 169, 205, 5)              # top rail
        line(18, 185, 182, 185, 130, 3)              # middle rail
        cr.rectangle(14, DECK, 172, 7); g(180); cr.fill()   # deck
        bottom = TOWER_H - 2
        legs = ((44, 14), (156, 186))               # (top x, bottom x)
        for top, bot in legs:
            line(top, DECK + 7, bot, bottom, 150, 6)
        levels = (DECK + 7, DECK + 70, bottom)
        lx = lambda i, y: legs[i][0] + (legs[i][1] - legs[i][0]) * (y - DECK - 7) / (bottom - DECK - 7)
        for y0, y1 in zip(levels, levels[1:]):
            line(lx(0, y0), y0, lx(1, y1), y1, 150, 5)   # X braces
            line(lx(1, y0), y0, lx(0, y1), y1, 150, 5)
            line(lx(0, y1), y1, lx(1, y1), y1, 130, 4)   # beam
        for k in range(6):                           # the ladder up the middle
            y = DECK + 18 + k * 22
            line(92, y, 108, y, 120, 3)
        line(92, DECK + 7, 92, bottom, 120, 2)
        line(108, DECK + 7, 108, bottom, 120, 2)

    # --- the picture as text ------------------------------------------------
    def lines(self, style, cols, name="DELILAH", box=None):
        """The picture as a list of text lines in a style (see STYLES)."""
        box = box or (TOWER_BOX if self.scene == "tower" else BOX)
        data, stride = self.surface.get_data(), self.surface.get_stride()
        H = self.surface.get_height()

        def avg(x0, y0, cw, ch):
            total = n = 0
            for j in range(3):
                y = int(y0 + ch * (j + 0.5) / 3)
                if 0 <= y < H:
                    for i in range(3):
                        x = int(x0 + cw * (i + 0.5) / 3)
                        if 0 <= x < W:
                            total += data[y * stride + x * 4]
                            n += 1
            return total / n / 255 if n else 0.0

        bx, by, bw, bh = box
        cw = bw / cols
        rows = int(bh / (cw * 2))
        out = []
        if style == "pixel":
            for r in range(rows):
                line = []
                for q in range(cols):
                    top = avg(bx + q * cw, by + r * cw * 2, cw, cw) > (BAYER[(2 * r) % 4][q % 4] + 0.5) / 16
                    bot = avg(bx + q * cw, by + r * cw * 2 + cw, cw, cw) > (BAYER[(2 * r + 1) % 4][q % 4] + 0.5) / 16
                    line.append("█" if top and bot else "▀" if top else "▄" if bot else " ")
                out.append("".join(line))
            return out
        letters = "".join(ch for ch in name.upper() if ch.isalpha()) or "DELILAH"
        k = 0
        for r in range(rows):
            line = []
            for q in range(cols):
                v = avg(bx + q * cw, by + r * cw * 2, cw, cw * 2)
                if style == "typed":
                    if v < 0.3:
                        line.append("." if v > 0.14 else " ")
                    else:
                        ch = letters[k % len(letters)]
                        k += 1
                        line.append(ch if v > 0.62 else ch.lower())
                else:
                    chars = RAMPS.get(style, RAMPS["name"])
                    if style == "dots":
                        v = v ** 0.6
                    line.append(chars[min(len(chars) - 1, int(v * len(chars)))])
            out.append("".join(line))
        return out


TRAIL = ((0, 255, 255), (154, 107, 255), (255, 43, 214))


def trail_colour(f):
    """Cyan -> violet -> magenta, f from 0 (top) to 1 (bottom), as 0..1 floats."""
    i = min(1, int(f * 2))
    k = f * 2 - i
    a, b = TRAIL[i], TRAIL[i + 1]
    return tuple((x + (y - x) * k) / 255 for x, y in zip(a, b))


def tear(lines, t):
    """The glitch for "block": now and then a few rows slip sideways."""
    if int(t * 10) % 37:
        return lines
    out, r = list(lines), random.randrange(len(lines))
    for i in range(r, min(len(out), r + 2 + random.randrange(3))):
        out[i] = out[i][3:] + out[i][:3]
    return out


if __name__ == "__main__":
    style = sys.argv[1] if len(sys.argv) > 1 else DEFAULT
    mode = sys.argv[2] if len(sys.argv) > 2 else "idle"
    f = Face()
    for i in range(30):
        f.step(mode, 3 + i / 30, 1 / 30)
    f.draw(4.0)
    print("\n".join(f.lines(style, 40)))
