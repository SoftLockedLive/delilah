#!/usr/bin/env python3
"""Her on her fire-lookout tower, as text frames for her settings page.

The settings page plays these frames (no canvas: privacy browsers scramble
canvas read-back). Run after changing face.py:

    python3 scripts/make-tower-frames.py web/tower.json
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # the repo
import face  # noqa: E402

FPS, COLS = 10, 40
STATES = {"idle": (40, False, 30), "listen": (20, False, None), "think": (29, False, None), "talk": (30, True, None)}


def frames(state):
    n, speaking, blink = STATES[state]
    f = face.Face("tower")
    f.next_blink = 1e9
    for i in range(30):
        f.step(state, i / FPS, 1 / FPS, speaking)
    out = []
    for i in range(n):
        t = 3 + i / FPS
        if blink is not None and i == blink:
            f.blink_at = t
        f.step(state, t, 1 / FPS, speaking)
        f.draw(t)
        out.append("\n".join(f.lines("name", COLS)))
    return out


data = {"fps": FPS, "cols": COLS, "states": {s: frames(s) for s in STATES}}
data["rows"] = data["states"]["idle"][0].count("\n") + 1
out = sys.argv[1] if len(sys.argv) > 1 else "tower.json"
with open(out, "w") as fh:
    json.dump(data, fh, separators=(",", ":"))
print("%s: %d KB, %d x %d" % (out, os.path.getsize(out) // 1024, COLS, data["rows"]))
