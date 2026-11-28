#!/usr/bin/env python3
"""The Delilah HUD: her on screen while she's busy.

A small panel at the bottom of the screen, in a dark neon style: her face
(or an animated core) on the left, captions on the right. Needs a Wayland
compositor with the layer-shell protocol (Hyprland, Sway, river, niri,
KDE Plasma...) and GTK 3 + gtk-layer-shell + PyGObject + pycairo from the
system (it runs on the system Python, not the .venv).

    core            what she's doing
    ripples, cyan   listening (you can talk)
    orbit, yellow   thinking / working on something (with what, in words)
    bars, accent    talking: the bars move while her voice plays; magenta
                    on the live (OpenAI) brain, cyan on the others
    lock in middle  private mode

    captions        NAME · brain · state
                    you › what she heard
                    what she is saying, typed out at about speaking pace

It shows itself when she wakes, and fades a few seconds after she's done.
Clicks go through it. Nothing calls it: it watches the status file the
assistant writes ($XDG_RUNTIME_DIR/delilah-status.json), checking it ten
times a second (a stat, nearly free) and only drawing while it's visible.

Settings (~/.config/delilah/settings.json, "hud"):
    {"on": true, "monitor": "", "margin": 210, "notifications": false, "face": "name",
     "colors": ""}
"monitor": a Hyprland monitor name ("hyprctl monitors"), "" = let the
compositor pick. "notifications": false = her lines show here instead of as
notifications. "face": how she is drawn on the left (face.py STYLES: her
face as text in one of seven styles, or "core" for the animated circle).
"colors": a CSS file with GTK "@define-color NAME #rrggbb;" lines (names as
in FALLBACK below; a Waybar colors.css works), re-read when it changes.

    hud.py                       the daemon (delilah-hud.service)
    hud.py --demo [--monitor M]  cycle through every state on screen, 9 s
    hud.py --preview OUT.png     draw every state into one image, no display

The frosted glass, if you want it, is your compositor's blur rule on the
layer namespace "delilah-hud" (Hyprland: layerrule = blur, delilah-hud).
Fonts: JetBrainsMono Nerd Font (the icons need a Nerd Font).
"""
import argparse
import fcntl
import json
import math
import os
import random
import re
import subprocess
import sys
import time
from pathlib import Path

import cairo

import face as facemod

RUN = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))
STATUS = RUN / "delilah-status.json"
SETTINGS = Path.home() / ".config/delilah/settings.json"

FONT = "JetBrainsMono Nerd Font"

W, H = 660, 112         # the panel (H becomes FACE_H when her face is shown)
FACE_H = 150            # panel height with her face
FACE_W = 142            # room for her face on the left
FACE_COLS = 28          # her face is this many characters wide
PAD = 14                # room around it for the glow
CORE_R = 34             # the core's radius
FRAME_MS = 33           # ~30 fps while visible
LINGER = 4.0            # stays this long after she's done
TXT = {"name": 13, "meta": 12, "heard": 12, "said": 15}   # caption sizes (px)
# "hud": {"size": "small"} (the big centred panel blocked too much) = a compact panel in the bottom-right corner that leaves
# sooner; "large" = the old wide panel at the bottom centre. Her face is
# drawn with many small letters in both, so she's detailed, not blocky.
SIZES = {
    "small": dict(W=440, FACE_H=136, FACE_W=118, FACE_COLS=46, LINGER=2.5,
                  TXT={"name": 12, "meta": 11, "heard": 11, "said": 13}, Y=(10, 29, 49)),
    "large": dict(W=660, FACE_H=160, FACE_W=150, FACE_COLS=56, LINGER=4.0,
                  TXT={"name": 13, "meta": 12, "heard": 12, "said": 15}, Y=(12, 34, 56)),
}
Y = (12, 34, 56)        # caption rows: name, heard, said
LAYOUT = "buddy"
# "hud": {"layout": ...}:
#   buddy  her in the bottom-right corner, no box, a bubble for her words (default)
#   peek   leaning in from the right edge, a bubble for her words
#   tile   only her face in a small tile in the corner; her words on the Waybar chip
#   panel  the small corner panel (face + captions in a box)
#   large  the wide panel at the bottom centre
# (older settings "size": small/large read as panel/large)
LAYOUTS = {"buddy": (500, 230), "peek": (480, 240), "tile": (140, 160)}


def apply_layout(name):
    global LAYOUT, W, H
    LAYOUT = name if name in ("buddy", "peek", "tile", "panel", "large") else "buddy"
    apply_size("large" if LAYOUT == "large" else "small")
    if LAYOUT in LAYOUTS:
        W, H = LAYOUTS[LAYOUT]


def apply_size(size):
    global W, FACE_H, FACE_W, FACE_COLS, LINGER, TXT, Y
    conf = SIZES.get(size, SIZES["small"])
    W, FACE_H, FACE_W, FACE_COLS, LINGER, TXT, Y = (conf[k] for k in
                                                     ("W", "FACE_H", "FACE_W", "FACE_COLS", "LINGER", "TXT", "Y"))
FADE = 0.25             # seconds to fade in/out
CHARS_PER_S = 16.0      # her captions type out at about speaking pace
GLITCH_S = 0.16         # the cyan/magenta split when the state changes
STALE = 15 * 60

ICON_LOCK = "\U000F033E"
ICON_MIC = "\U000F036C"
FALLBACK = {"bg": "#080b0f", "surface1": "#1a222b", "surface2": "#2a3038",
            "text": "#cfe3e8", "subtext0": "#9fb6be", "overlay0": "#6b8590",
            "cyan": "#00ffff", "magenta": "#ff2bd6", "yellow": "#f7d25c",
            "green": "#3df5a0", "red": "#ff4d6d", "violet": "#9a6bff"}


def colours(cache={}):
    if time.monotonic() - cache.get("checked", -9) > 2:     # settings: every 2 s, not every frame
        cache["path"] = (read_json(SETTINGS, {}).get("hud") or {}).get("colors") or ""
        cache["checked"] = time.monotonic()
    path = cache["path"]
    if not path:
        return FALLBACK
    COLORS = Path(os.path.expanduser(path))
    try:
        mtime = COLORS.stat().st_mtime
    except OSError:
        return FALLBACK
    if cache.get("mtime") != (path, mtime):
        mtime = (path, mtime)
        found = dict(re.findall(r"@define-color\s+(\w+)\s+(#[0-9a-fA-F]{6})\s*;", COLORS.read_text()))
        keep = {"path": cache["path"], "checked": cache["checked"]}
        cache.clear()
        cache.update(FALLBACK | found, mtime=mtime, **keep)
    return cache


def read_json(path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def face_style(conf):
    style = (conf.get("hud") or {}).get("face", facemod.DEFAULT)
    return style if style in facemod.STYLES else facemod.DEFAULT


def hud_settings():
    s = read_json(SETTINGS, {})
    return {"on": True, "monitor": "", "margin": 210, **(s.get("hud") or {})}, s


def rgb(hexstr):
    h = hexstr.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


def rounded(cr, x, y, w, h, r):
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


def layout(cr, s, px, bold=False, width=None, lines=1):
    import gi
    gi.require_version("Pango", "1.0")
    gi.require_version("PangoCairo", "1.0")
    from gi.repository import Pango, PangoCairo
    lay = PangoCairo.create_layout(cr)
    desc = Pango.FontDescription.from_string(FONT + (" Bold" if bold else ""))
    desc.set_absolute_size(px * Pango.SCALE)
    lay.set_font_description(desc)
    if width:
        lay.set_width(int(width * Pango.SCALE))
        lay.set_wrap(Pango.WrapMode.WORD_CHAR)
        if lines == 1:
            lay.set_ellipsize(Pango.EllipsizeMode.END)
    lay.set_text(s, -1)
    return lay


def show_text(cr, lay, x, y, colour, alpha):
    from gi.repository import PangoCairo
    cr.move_to(x, y)
    cr.set_source_rgba(*rgb(colour), alpha)
    PangoCairo.show_layout(cr, lay)


def tail_lines(cr, text, px, width, lines):
    """The end of text as it fits in `lines` lines: earlier words drop off
    the front (with …), like a ticker, so the newest words are always seen."""
    words = text.split()
    start = 0
    while True:
        s = ("… " if start else "") + " ".join(words[start:])
        lay = layout(cr, s, px, width=width, lines=lines)
        if lay.get_line_count() <= lines or start >= len(words) - 1:
            return lay
        start += 1


# --- what to show, from the status file ---------------------------------------

def view_of(st, conf, now):
    """The state the HUD draws, or None when it should be hidden."""
    if not st or now - st.get("at", 0) > STALE:
        return None
    if st.get("mode") in ("gaming", "quiet"):    # modes.py: nothing over the game
        return None
    state = st.get("state", "idle")
    speaking = bool(st.get("speaking"))
    working = st.get("working", "") if now - st.get("working_at", 0) < 120 else ""
    said, said_at = st.get("said", ""), st.get("said_at", 0)
    last_active = max(st.get("at", 0), said_at, st.get("speaking_at", 0) if not speaking else now)
    if state in ("listening", "thinking", "live") or speaking or working:
        mode = ("talk" if speaking else "work" if working else
                "think" if state == "thinking" else "listen")
    elif now - last_active < LINGER:
        mode = "rest"
    else:
        return None
    brain = conf.get("brain", "local")
    kind = ((conf.get("brains") or {}).get(brain) or {}).get("kind", "ollama")
    words = {"listen": "listening", "think": "thinking", "talk": "talking",
             "work": (working or "working").lower(), "rest": "done"}[mode]
    return {"mode": mode, "name": conf.get("name") or st.get("who") or "Delilah",
            "face": face_style(conf),
            "brain": brain, "live": kind == "realtime" or state == "live",
            "private": bool(conf.get("private")), "words": words,
            "heard": st.get("heard", ""), "said": said, "said_at": said_at,
            "speaking_at": st.get("speaking_at", said_at), "speaking": speaking}


# --- drawing ---------------------------------------------------------------------

def draw_core(cr, v, C, cx, cy, t):
    mode = v["mode"]
    accent = C["magenta"] if v["live"] else C["cyan"]
    if mode in ("think", "work"):
        accent = C["yellow"]
    elif mode == "rest":
        accent = C["overlay0"]

    # the base disc
    cr.arc(cx, cy, CORE_R, 0, 2 * math.pi)
    cr.set_source_rgba(*rgb(C["surface1"]), 0.9)
    cr.fill()

    if mode == "listen":
        pulse = 0.5 + 0.5 * math.sin(t * 2 * math.pi * 0.9)
        for k in range(3):                              # ripples going out
            p = ((t * 0.55) + k / 3) % 1.0
            cr.arc(cx, cy, CORE_R * (0.55 + 0.55 * p), 0, 2 * math.pi)
            cr.set_source_rgba(*rgb(accent), 0.55 * (1 - p))
            cr.set_line_width(2)
            cr.stroke()
        cr.arc(cx, cy, CORE_R * (0.82 + 0.06 * pulse), 0, 2 * math.pi)
        cr.set_source_rgba(*rgb(accent), 0.9)
        cr.set_line_width(2.5)
        cr.stroke()
    elif mode in ("think", "work"):
        for k in range(3):                              # arcs chasing round
            a = t * (2.6 - k * 0.7) + k * 2.1
            cr.arc(cx, cy, CORE_R * (0.86 - k * 0.17), a, a + 1.6 - k * 0.3)
            cr.set_source_rgba(*rgb(accent), 0.95 - k * 0.25)
            cr.set_line_width(3 - k * 0.6)
            cr.stroke()
        for k in range(6):                              # orbiting dots
            a = -t * 1.7 + k * math.pi / 3
            r = CORE_R * 0.98
            cr.arc(cx + r * math.cos(a), cy + r * math.sin(a), 1.6, 0, 2 * math.pi)
            cr.set_source_rgba(*rgb(accent), 0.4 + 0.1 * k)
            cr.fill()
    elif mode == "talk":
        n = 40
        for k in range(n):                              # bars like a voice
            a = k * 2 * math.pi / n - math.pi / 2
            e = (0.5 + 0.25 * math.sin(t * 9.1 + k * 0.7) + 0.2 * math.sin(t * 5.3 - k * 1.3)
                 + 0.15 * math.sin(t * 13.7 + k * 2.9))
            e = max(0.08, min(1.0, e))
            r0, r1 = CORE_R * 0.48, CORE_R * (0.55 + 0.45 * e)
            cr.move_to(cx + r0 * math.cos(a), cy + r0 * math.sin(a))
            cr.line_to(cx + r1 * math.cos(a), cy + r1 * math.sin(a))
            cr.set_source_rgba(*rgb(accent), 0.45 + 0.55 * e)
            cr.set_line_width(2.2)
            cr.stroke()
    else:                                               # rest
        cr.arc(cx, cy, CORE_R * 0.84, 0, 2 * math.pi)
        cr.set_source_rgba(*rgb(accent), 0.6)
        cr.set_line_width(1.5)
        cr.stroke()

    # the outer edge + the middle
    cr.arc(cx, cy, CORE_R, 0, 2 * math.pi)
    cr.set_source_rgba(*rgb(accent), 0.35)
    cr.set_line_width(1)
    cr.stroke()
    glyph = ICON_LOCK if v["private"] else (ICON_MIC if mode == "listen" else "")
    if glyph:
        lay = layout(cr, glyph, 17)
        _, lg = lay.get_pixel_extents()
        show_text(cr, lay, cx - lg.width / 2, cy - lg.height / 2,
                  C["green"] if v["private"] else accent, 0.95)
    elif mode != "talk":
        cr.arc(cx, cy, 3, 0, 2 * math.pi)
        cr.set_source_rgba(*rgb(accent), 0.9)
        cr.fill()
    return accent


_FACES = {}                    # scene -> {"face", "t", "shown"}
_SHOW = {"at": 0.0}             # when the HUD last appeared (monotonic): the tower rises, she climbs out


def draw_face(cr, v, C, x, y, w, h, t, style, scene=None):
    """Her face as text (face.py) in the box; eased from frame to frame.
    scene "tower": her on a fire-lookout tower (desk buddy layout)."""
    st = _FACES.setdefault(scene, {"face": facemod.Face(scene), "t": None, "shown": None})
    f = st["face"]
    if st["shown"] != _SHOW["at"]:              # just appeared: she starts inside the tower
        st["shown"], f.pop = _SHOW["at"], 0.0
    dt = 1 / 30 if st["t"] is None else max(0.0, min(0.1, t - st["t"]))
    st["t"] = t
    f.step(v["mode"], t, dt, speaking=v.get("speaking", False) or v["mode"] == "talk")
    f.draw(t)
    cols = FACE_COLS if scene != "tower" else 46
    lines = f.lines(style, cols, name=v.get("name") or "Delilah")
    if style == "block":
        lines = facemod.tear(lines, t)
    # Drawn at a normal size, measured, then scaled into the box: at the tiny
    # sizes the HUD needs, fonts snap to whole pixels and came out wider than
    # estimated, so her hat ran into the captions.
    base = 10.0
    real_w = max(layout(cr, line, base).get_pixel_extents()[1].width for line in lines[:3] + lines[len(lines) // 2:len(lines) // 2 + 1])
    real_h = base * len(lines)
    k = min(w / real_w, h / real_h)
    colour = C["magenta"] if v["live"] else C["cyan"]
    cr.save()
    cr.rectangle(x, y, w, h)
    cr.clip()
    cr.translate(x + (w - real_w * k) / 2, y + (h - real_h * k) / 2)
    cr.scale(k, k)
    for i, line in enumerate(lines):
        lay = layout(cr, line, base)
        if style == "block":                         # the magenta ghost behind
            show_text(cr, lay, 2 / k, i * base - 1 / k, C["magenta"], 0.35)
        if style == "trail":
            cr.move_to(0, i * base)
            cr.set_source_rgba(*facemod.trail_colour(i / max(1, len(lines) - 1)), 1.0)
            from gi.repository import PangoCairo
            PangoCairo.show_layout(cr, lay)
        else:
            show_text(cr, lay, 0, i * base, colour, 1.0)
    cr.restore()


def draw_panel(cr, v, C, t, accent):
    """The panel layouts ("panel", "large"): face in a glass box, captions beside it."""
    x0, y0 = PAD, PAD

    # neon edge + glass panel (the blur behind is the Hyprland layer rule)
    for width, a in ((7, 0.05), (4, 0.09), (2, 0.16)):
        rounded(cr, x0, y0, W, H, 16)
        cr.set_source_rgba(*rgb(accent), a)
        cr.set_line_width(width)
        cr.stroke()
    rounded(cr, x0, y0, W, H, 16)
    cr.set_source_rgba(*rgb(C["bg"]), 0.86)
    cr.fill_preserve()
    cr.set_source_rgba(*rgb(accent), 0.5)
    cr.set_line_width(1)
    cr.stroke()

    style = v.get("face") or "core"
    if style == "core":
        cx, cy = x0 + 18 + CORE_R, y0 + H / 2
        draw_core(cr, v, C, cx, cy, t)
        tx = cx + CORE_R + 20
    else:
        draw_face(cr, v, C, x0 + 8, y0 + 6, FACE_W, H - 12, t, style)
        tx = x0 + 8 + FACE_W + 14
    tw = x0 + W - 18 - tx
    # line 1: NAME  brain  state
    name = layout(cr, v["name"].upper(), TXT["name"], bold=True)
    show_text(cr, name, tx, y0 + Y[0], accent, 1.0)
    _, lg = name.get_pixel_extents()
    meta = "  %s%s  ·  %s" % (v["brain"], "  ·  private" if v["private"] else "", v["words"])
    lay = layout(cr, meta, TXT["meta"], width=tw - lg.width)
    show_text(cr, lay, tx + lg.width, y0 + Y[0] + 1, C["subtext0"], 0.9)
    # line 2: what she heard
    if v["heard"]:
        lay = layout(cr, "you › " + " ".join(v["heard"].split()), TXT["heard"], width=tw)
        show_text(cr, lay, tx, y0 + Y[1], C["overlay0"], 1.0)
    # lines 3-4: what she's saying, typed out at speaking pace
    said = " ".join((v["said"] or "").split())
    if said and v["mode"] in ("talk", "rest", "listen", "work", "think"):
        if v["speaking"]:
            shown = int((time.time() - v["speaking_at"]) * CHARS_PER_S) + 1
            said = said[:max(1, shown)]
        lay = tail_lines(cr, said, TXT["said"], tw, 3 if H >= 136 else 2)
        show_text(cr, lay, tx, y0 + Y[2], C["text"], 1.0 if v["mode"] != "rest" else 0.75)
    elif v["mode"] in ("listen", "think", "work"):
        dots = "." * (1 + int(t * 2.5) % 3)
        lay = layout(cr, ("go ahead" if v["mode"] == "listen" else "one sec") + dots, TXT["said"], width=tw)
        show_text(cr, lay, tx, y0 + Y[2], C["overlay0"], 0.8)



def bubble(cr, v, C, accent, right, top, maxw, t, tail_y=None):
    """Her words in a speech bubble whose right edge is at `right`, pointing
    right toward her. Nothing when there is nothing to show."""
    said = " ".join((v["said"] or "").split())
    if said and v["speaking"]:
        said = said[:max(1, int((time.time() - v["speaking_at"]) * CHARS_PER_S) + 1)]
    if not said:
        if v["mode"] not in ("listen", "think", "work"):
            return
        said = ("go ahead" if v["mode"] == "listen" else (v["words"] or "one sec")) + "." * (1 + int(t * 2.5) % 3)
        dim = True
    else:
        dim = False
    pad, w = 14, maxw - 28
    head = layout(cr, "%s · %s" % (v["name"].upper(), v["words"]), TXT["meta"], bold=True, width=w)
    heard = layout(cr, "you › " + " ".join(v["heard"].split()), TXT["heard"], width=w) if v["heard"] else None
    body = tail_lines(cr, said, TXT["said"], w, 4)
    sizes = [l.get_pixel_extents()[1] for l in (head, heard, body) if l]
    bw = min(maxw, max(e.width for e in sizes) + 2 * pad)
    bh = sum(e.height for e in sizes) + 2 * pad + 6 * (len(sizes) - 1)
    x, y = right - bw, top
    rounded(cr, x, y, bw, bh, 14)
    cr.set_source_rgba(*rgb(C["bg"]), 0.9)
    cr.fill_preserve()
    cr.set_source_rgba(*rgb(accent), 0.55)
    cr.set_line_width(1.2)
    cr.stroke()
    ty = tail_y if tail_y is not None else y + bh * 0.6          # the tail, toward her
    ty = max(y + 14, min(y + bh - 14, ty))
    cr.move_to(right - 1, ty - 7); cr.line_to(right + 12, ty); cr.line_to(right - 1, ty + 7); cr.close_path()
    cr.set_source_rgba(*rgb(C["bg"]), 0.9)
    cr.fill_preserve()
    cr.set_source_rgba(*rgb(accent), 0.55)
    cr.stroke()
    cy = y + pad
    show_text(cr, head, x + pad, cy, accent, 0.9)
    cy += sizes[0].height + 6
    if heard:
        show_text(cr, heard, x + pad, cy, C["overlay0"], 1.0)
        cy += sizes[1].height + 6
    show_text(cr, body, x + pad, cy, C["overlay0"] if dim else C["text"], 0.85 if dim else 1.0)


def draw_scene(cr, v, C, t, accent):
    """The no-box layouts:
      buddy  her in the corner of the screen, no box, her words in a bubble
             beside her (her lookout tower is on her settings page)
      peek   she leans in from the right edge of the screen, words in a bubble
      tile   only her face in a small rounded tile; her words are on the
             Waybar chip (it already shows them as she talks)"""
    style = v.get("face")
    x0, y0 = PAD, PAD
    if LAYOUT == "tile":
        for width, a in ((6, 0.05), (3, 0.1)):
            rounded(cr, x0, y0, W, H, 18)
            cr.set_source_rgba(*rgb(accent), a); cr.set_line_width(width); cr.stroke()
        rounded(cr, x0, y0, W, H, 18)
        cr.set_source_rgba(*rgb(C["bg"]), 0.86); cr.fill_preserve()
        cr.set_source_rgba(*rgb(accent), 0.5); cr.set_line_width(1); cr.stroke()
        draw_face(cr, v, C, x0 + 6, y0 + 6, W - 12, H - 12, t, style)
        return
    if LAYOUT == "buddy":                       # her, no box, in the corner; a bubble beside her
        fh = H - 10
        fw = fh * facemod.W / facemod.H
        fx = x0 + W - fw
        rise = 1 - min(1.0, (time.monotonic() - _SHOW["at"]) / 0.3)       # she slides up from the screen edge
        cr.save()
        cr.translate(0, rise * rise * fh * 0.4)
        draw_face(cr, v, C, fx, y0 + 10, fw, fh, t, style)
        cr.restore()
        bubble(cr, v, C, accent, fx + fw * 0.05, y0 + 4, min(320, W - fw - 4), t, tail_y=y0 + fh * 0.4)
        return
    # peek: leaning in from the right edge, a third of her off screen
    fh = H - 20
    fw = fh * facemod.W / facemod.H
    cr.save()
    cr.rectangle(x0, y0, W, H)
    cr.clip()
    cr.translate(x0 + W - fw * 0.62, y0 + 18)    # upright: tilted text-art looked broken
    draw_face(cr, v, C, 0, 0, fw, fh, t, style)
    cr.restore()
    bubble(cr, v, C, accent, x0 + W - fw * 0.62 - 6, y0 + 4, min(320, W - fw * 0.62 - 20), t, tail_y=y0 + fh * 0.35)


def draw(cr, v, C, t, alpha=1.0, glitch=0.0):
    x0, y0 = PAD, PAD
    accent = (C["magenta"] if v["live"] else C["cyan"]) if v["mode"] not in ("think", "work") \
        else C["yellow"]
    if v["mode"] == "rest":
        accent = C["overlay0"]
    cr.push_group()
    if LAYOUT in ("buddy", "peek", "tile") and (v.get("face") or "core") != "core":
        draw_scene(cr, v, C, t, accent)
    else:
        draw_panel(cr, v, C, t, accent)
    pattern = cr.pop_group()
    if glitch > 0:                                      # the cyan/magenta split
        off = 4 * glitch
        for colour, dx in ((C["cyan"], -off), (C["magenta"], off)):
            cr.save()
            cr.translate(dx, 0)
            cr.set_source_rgba(*rgb(colour), 0.35 * glitch * alpha)
            cr.mask(pattern)
            cr.restore()
    cr.set_source(pattern)
    cr.paint_with_alpha(alpha)


# --- preview (no display) -----------------------------------------------------------

def preview(out, style=None):
    C = colours()
    style = style or face_style(read_json(SETTINGS, {}))
    now = time.time()
    samples = [
        {"mode": "listen", "name": "Delilah", "brain": "live", "live": True, "private": False,
         "words": "listening", "heard": "", "said": "", "said_at": now, "speaking_at": now,
         "speaking": False},
        {"mode": "think", "name": "Delilah", "brain": "openai", "live": False, "private": False,
         "words": "thinking", "heard": "Hey Delilah, what do I need for tomorrow?", "said": "",
         "said_at": now, "speaking_at": now, "speaking": False},
        {"mode": "work", "name": "Delilah", "brain": "openai", "live": False, "private": False,
         "words": "checking homework", "heard": "what do I need for tomorrow", "said": "",
         "said_at": now, "speaking_at": now, "speaking": False},
        {"mode": "talk", "name": "Delilah", "brain": "openai", "live": False, "private": False,
         "words": "talking", "heard": "what do I need for tomorrow",
         "said": "Nothing on the calendar tomorrow. Your essay is due Friday, and it'll be 31 with light snow, so grab a jacket.",
         "said_at": now, "speaking_at": now - 99, "speaking": False},
        {"mode": "talk", "name": "Nova", "brain": "local", "live": False, "private": True,
         "words": "talking", "heard": "what's my locker code", "said": "12 34 5. Don't forget it this time.",
         "said_at": now, "speaking_at": now - 99, "speaking": False},
    ]
    fw, fh = W + 2 * PAD, H + 2 * PAD
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, fw + 40, (fh + 16) * len(samples) + 24)
    cr = cairo.Context(surf)
    cr.set_source_rgb(*rgb("#1b2a33"))                  # stand-in for the wallpaper
    cr.paint()
    for i, v in enumerate(samples):
        cr.save()
        cr.translate(20, 12 + i * (fh + 16))
        for k in range(12):                         # let her face settle into the state
            draw_face_only = k < 11
            if draw_face_only and style != "core":
                draw_face(cr, {**v, "face": style}, C, -999, -999, FACE_W, H - 16, 1.3 + i * 0.37 + k / 30, style)
        draw(cr, {**v, "face": style}, C, 1.3 + i * 0.37 + 0.4)
        cr.restore()
    surf.write_to_png(out)
    print(out)


# --- the daemon ----------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description="The Delilah HUD")
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--monitor")
    ap.add_argument("--preview")
    ap.add_argument("--face", help="with --preview: the face style to draw (face.py STYLES)")
    ap.add_argument("--layout", choices=("buddy", "peek", "tile", "panel", "large"))
    opt = ap.parse_args()
    global H
    hs0, _ = hud_settings()
    layout_name = opt.layout or hs0.get("layout") or {"large": "large", "small": "panel"}.get(hs0.get("size"), "buddy")
    apply_layout(layout_name)
    if (opt.face or face_style(read_json(SETTINGS, {}))) != "core" and LAYOUT in ("panel", "large"):
        H = FACE_H
    if opt.preview:
        return preview(opt.preview, opt.face)

    if not opt.demo:
        lock = open(RUN / "delilah-hud.lock", "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit("delilah-hud is already running")

    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    gi.require_version("GtkLayerShell", "0.1")
    gi.require_foreign("cairo")
    from gi.repository import Gdk, GLib, Gtk, GtkLayerShell

    hs, _ = hud_settings()
    monitor = opt.monitor or hs["monitor"]
    try:
        mons = json.loads(subprocess.run(["hyprctl", "monitors", "-j"], capture_output=True,
                                         text=True).stdout)
        where = {m["name"]: (m["x"], m["y"]) for m in mons}
    except (OSError, ValueError):
        where = {}

    win = Gtk.Window()
    GtkLayerShell.init_for_window(win)
    GtkLayerShell.set_namespace(win, "delilah-hud")
    GtkLayerShell.set_layer(win, GtkLayerShell.Layer.OVERLAY)
    GtkLayerShell.set_anchor(win, GtkLayerShell.Edge.BOTTOM, True)
    if LAYOUT != "large":                   # the corner layouts: bottom right
        GtkLayerShell.set_anchor(win, GtkLayerShell.Edge.RIGHT, True)
        right, bottom = {"buddy": (16, 16), "peek": (-PAD, 90), "tile": (24, 24), "panel": (24, 24)}[LAYOUT]
        GtkLayerShell.set_margin(win, GtkLayerShell.Edge.RIGHT, right - PAD if right > 0 else right)
        GtkLayerShell.set_margin(win, GtkLayerShell.Edge.BOTTOM, bottom - PAD if bottom > 0 else bottom)
    else:
        GtkLayerShell.set_margin(win, GtkLayerShell.Edge.BOTTOM, int(hs["margin"]) - PAD)
    GtkLayerShell.set_exclusive_zone(win, -1)
    GtkLayerShell.set_keyboard_mode(win, GtkLayerShell.KeyboardMode.NONE)
    display = Gdk.Display.get_default()
    for i in range(display.get_n_monitors()):
        mon = display.get_monitor(i)
        geo = mon.get_geometry()
        if where.get(monitor) == (geo.x, geo.y):
            GtkLayerShell.set_monitor(win, mon)
    win.set_visual(win.get_screen().get_rgba_visual())
    win.set_app_paintable(True)
    win.set_size_request(W + 2 * PAD, H + 2 * PAD)
    win.connect("realize", lambda w: w.input_shape_combine_region(cairo.Region()))

    S = {"view": None, "shown_at": 0.0, "hide_at": None, "alpha": 0.0, "glitch_at": 0.0,
         "last_mode": None, "mtime": None, "st": {}, "conf": {}, "tick": None,
         "demo_start": time.monotonic()}

    def on_draw(_w, cr):
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)
        if S["view"]:
            g = max(0.0, 1 - (time.monotonic() - S["glitch_at"]) / GLITCH_S)
            draw(cr, S["view"], colours(), time.monotonic(), S["alpha"], g)
        return False

    area = Gtk.DrawingArea()
    area.connect("draw", on_draw)
    win.add(area)

    def demo_view():
        """--demo: walk through the states, 9 s in all."""
        e = time.monotonic() - S["demo_start"]
        now = time.time()
        base = {"name": "Delilah", "brain": "openai", "live": False, "private": False,
                "heard": "", "said": "", "said_at": now, "speaking_at": now, "speaking": False}
        if e < 2:
            return {**base, "mode": "listen", "words": "listening"}
        if e < 3.5:
            return {**base, "mode": "think", "words": "thinking", "heard": "what do I need for tomorrow"}
        if e < 4.5:
            return {**base, "mode": "work", "words": "checking homework",
                    "heard": "what do I need for tomorrow"}
        if e < 8:
            return {**base, "mode": "talk", "words": "talking", "heard": "what do I need for tomorrow",
                    "said": "Nothing on the calendar tomorrow. Your essay is due "
                            "Friday, and it'll be 31 with light snow.",
                    "speaking": True, "speaking_at": now - (e - 4.5)}
        if e < 9:
            return {**base, "mode": "rest", "words": "done", "heard": "what do I need for tomorrow",
                    "said": "Nothing on the calendar tomorrow. Your essay is due "
                            "Friday, and it'll be 31 with light snow."}
        return None

    def poll():
        """Check the status file; start/stop drawing as needed."""
        if opt.demo:
            v = demo_view()
            if v is None and S["view"] is None:
                Gtk.main_quit()
                return False
        else:
            try:
                m = STATUS.stat().st_mtime_ns
            except OSError:
                m = None
            if m != S["mtime"]:
                S["mtime"] = m
                S["st"] = read_json(STATUS, {})
                _, S["conf"] = hud_settings()
            hs_now, _ = hud_settings()
            v = view_of(S["st"], S["conf"], time.time()) if hs_now.get("on", True) else None
        now = time.monotonic()
        if v is not None:
            if v["mode"] != S["last_mode"]:
                S["glitch_at"] = now
                S["last_mode"] = v["mode"]
            if S["view"] is None:
                S["shown_at"] = now
                _SHOW["at"] = time.monotonic()
                win.show_all()
            S["view"], S["hide_at"] = v, None
        elif S["view"] is not None and S["hide_at"] is None:
            S["hide_at"] = now
        if S["view"] is not None and S["tick"] is None:
            S["tick"] = GLib.timeout_add(FRAME_MS, frame)
        return True

    def frame():
        now = time.monotonic()
        if S["hide_at"] is not None:
            S["alpha"] = max(0.0, 1 - (now - S["hide_at"]) / FADE)
            if S["alpha"] <= 0:
                S["view"], S["hide_at"], S["last_mode"] = None, None, None
                win.hide()
                S["tick"] = None
                if opt.demo:
                    Gtk.main_quit()
                return False
        else:
            S["alpha"] = min(1.0, (now - S["shown_at"]) / FADE)
        area.queue_draw()
        return True

    GLib.timeout_add(100, poll)
    Gtk.main()


if __name__ == "__main__":
    main()
