#!/usr/bin/env python3
"""Waybar chips for the voice assistant, Delilah (optional).

custom/delilah (this script, no argument): who's listening and what she says.
   󰍬 local           dim: nobody listening; the brain in use after the mic
                     (+ today's OpenAI spend when it's the live brain)
   󰍬 Delilah         cyan: she is listening
   󰐹 Delilah         magenta: a live OpenAI session is open (costs money)
   󰪟 Delilah         while she thinks or works: the mic icon becomes a
                     little pie that fills round and round (what she is
                     doing is in the tooltip). While she talks: the icon +
                     name with the "talking" class; her words are only in
                     the tooltip. Nothing on the bar grows with her words,
                     so the bar never changes width while she works or talks.
   󰍭                 dim ("off"): delilah.service isn't running (stopped)
   󰍭                 red ("error failed"): it crashed and systemd gave up on it
   any of the above  + red ("error"): the last daily check failed
                     (delilah selftest; the tooltip says which part)
   Tooltip: the last exchange in full (you / her), brain, private mode, spend.
   Click: pick the brain (fuzzel menu).  Right-click: private mode on/off.

custom/delilah-stop (argument "button"): a stop square, shown only while she
is listening or talking. Click: she stops, now (delilah stop).

Reads $XDG_RUNTIME_DIR/delilah-status.json (written by delilah.py) 4x a
second, ~/.config/delilah/settings.json for the brain, and
~/.local/share/delilah/selftest.json (the daily check, ops.py). Icons need a Nerd
Font. A Waybar config to start from:

    "custom/delilah": {"exec": "~/.local/share/delilah/delilah-chip.py",
                       "return-type": "json", "on-click": "~/.local/share/delilah/delilah-chip.py pick",
                       "on-click-right": "~/.local/share/delilah/delilah-chip.py private"},
    "custom/delilah-stop": {"exec": "~/.local/share/delilah/delilah-chip.py button",
                            "return-type": "json", "on-click": "~/.local/share/delilah/delilah-chip.py stop"}

(scripts/install.sh copies this file there and fills in DELILAH_HOME.)
"""
import datetime
import html
import json
import os
import subprocess
import sys
import textwrap
import time

RUN = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
STATUS = os.path.join(RUN, "delilah-status.json")
SETTINGS = os.path.expanduser("~/.config/delilah/settings.json")
USAGE = os.path.expanduser("~/.config/delilah/live-usage.json")
SELFTEST = os.path.expanduser("~/.local/share/delilah/selftest.json")
HERE = os.environ.get("DELILAH_HOME") or os.path.expanduser("~/delilah")   # the repo
LOCK = "\U000f033e"              # lock: private mode
MIC, MIC_OFF, LIVE_ICON, STOP = "\U000f036c", "\U000f036d", "\U000f0439", "\U000f04db"
#                                microphone  mic-off      record-rec    stop
MODE_ICON = {"gaming": "\U000f0297", "focus": "\U000f05dd", "quiet": "\U000f009b"}
#             gamepad-variant      bullseye             bell-off   (modes.py)
SPIN = ["\U000f0a9e", "\U000f0a9f", "\U000f0aa0", "\U000f0aa1",    # md-circle-slice-1..8: a pie that
        "\U000f0aa2", "\U000f0aa3", "\U000f0aa4", "\U000f0aa5"]    # fills while she works (same width)
STALE = 15 * 60                  # a "listening" older than this: idle


def read(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def running():
    """delilah.service's state: active, inactive, failed, activating..."""
    try:
        return subprocess.run(["systemctl", "--user", "is-active", "delilah.service"],
                              capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def check_failed():
    """What the last daily check found wrong, or "" (ops.py selftest)."""
    got = read(SELFTEST, {})
    if not isinstance(got, dict) or got.get("ok", True):
        return ""
    return "; ".join(c.get("detail", "") for c in got.get("checks", [])
                     if isinstance(c, dict) and not c.get("ok"))


def talking(st):
    """Is a line still being said? (about 2.6 words a second, plus a beat)"""
    said, at = st.get("said", ""), st.get("said_at", 0)
    return bool(said) and time.time() - at < len(said.split()) / 2.6 + 2.0


def wrap(text, width=60):
    return "\n".join(textwrap.wrap(text, width)) or ""


def _with_check(out, bad):
    """A failed daily check: red, and why, on whatever the chip shows."""
    if not bad:
        return out
    cls = out["class"] if isinstance(out["class"], list) else out["class"].split()
    if "error" not in cls:
        cls = cls + ["error"]
    tip = out["tooltip"] + "\n\nDaily check failed: %s\n(delilah selftest checks again)" % html.escape(bad)
    return {**out, "class": cls, "tooltip": tip}


def chip(alive):
    """alive: delilah.service's state ("active", "failed", ...; True/False work too)."""
    state = "active" if alive is True else "inactive" if alive is False or not alive else alive
    bad = check_failed()
    conf = read(SETTINGS, {})
    who = html.escape(conf.get("name") or "Delilah")
    if state == "failed":
        return _with_check({"text": MIC_OFF, "class": ["error", "failed"],
                            "tooltip": "%s crashed and stopped\n"
                                       "see journalctl --user -u delilah\n"
                                       "(systemctl --user restart delilah)" % who}, bad)
    if state != "active":
        starting = state in ("activating", "reloading")
        return _with_check({"text": MIC_OFF, "class": "off",
                            "tooltip": "%s is starting…" % who if starting else
                            "%s isn't running\n(systemctl --user start delilah)" % who}, bad)
    st = read(STATUS, {})
    if st.get("deaf"):                 # stays until sound comes back (delilah.py mic_frames)
        return _with_check({"text": MIC_OFF, "class": "off",
                            "tooltip": "%s can't hear you: the mic is sending silence (muted?)" % who}, bad)
    brain = conf.get("brain", "local")
    b = (conf.get("brains") or {}).get(brain, {})
    private = bool(conf.get("private"))
    on, cap = b.get("kind") == "realtime", float(b.get("cap", 1.0))
    spent = float(read(USAGE, {}).get(datetime.date.today().isoformat(), 0.0))
    state = st.get("state", "idle")
    if time.time() - st.get("at", 0) > STALE:
        state = "idle"
    who = conf.get("name") or st.get("who") or "Delilah"
    icon = LIVE_ICON if state == "live" else MIC
    cls = {"live": "live", "listening": "listening"}.get(state, "idle")

    work = st.get("working", "")
    if work and time.time() - st.get("working_at", 0) < 120:
        # the icon becomes a filling pie; no words on the bar, so it never changes width
        text = "%s %s" % (SPIN[int(time.time() * 4) % len(SPIN)], who)
        cls += " working"
    elif talking(st) and state != "idle":
        text = "%s %s" % (icon, who)     # her words are in the tooltip, not on the bar
        cls += " talking"
    elif state in ("live", "listening"):
        text = "%s %s" % (icon, who)
    else:
        text = MIC + " " + html.escape(brain) + (" $%.2f" % spent if on and spent >= 0.005 else "")
        if private:
            text = LOCK + " " + html.escape(brain)
            cls += " private"
        if on:
            cls += " on"
        if st.get("mode") in MODE_ICON:
            text = MODE_ICON[st["mode"]] + " " + text
            cls += " mode-" + st["mode"]

    lines = []
    lines.append({"live": "%s: live OpenAI session open (this costs money)" % html.escape(who),
                  "listening": "%s is listening" % who}.get(state, "Nobody's listening"))
    if work and time.time() - st.get("working_at", 0) < 120:
        lines.append("<b>%s</b>…" % html.escape(work if work != "Thinking" else "Thinking"))
    if st.get("heard") or st.get("said"):
        lines.append("")
        if st.get("heard"):
            lines.append("<b>You:</b> " + html.escape(wrap(st["heard"])))
        if st.get("said"):
            lines.append("<b>%s:</b> %s" % (html.escape(who), html.escape(wrap(st["said"]))))
    lines.append("")
    model = b.get("model", "")
    if on and spent >= cap:
        lines.append("Brain: live, but today's budget is used up ($%.2f of $%.2f): local until tomorrow" % (spent, cap))
    elif on:
        lines.append("Brain: live OpenAI voice, “hey %s” costs money ($%.2f of $%.2f today)" % (html.escape(who), spent, cap))
    else:
        lines.append("Brain: %s (%s)" % (html.escape(brain), html.escape(model)))
    if st.get("mode") in MODE_ICON:
        lines.append("%s mode: say “normal mode” or “what did I miss”" % st["mode"].capitalize())
    if private:
        lines.append("Private mode ON: nothing goes to a cloud AI")
    lines.append("Click: pick the brain   Right-click: private mode %s" % ("off" if private else "on"))
    return _with_check({"text": text, "class": cls.split(), "tooltip": "\n".join(lines)}, bad)


def button(alive):
    st = read(STATUS, {}) if alive in (True, "active") else {}
    state = st.get("state", "idle")
    if time.time() - st.get("at", 0) > STALE:
        state = "idle"
    if state == "idle" and not talking(st) and not st.get("working"):
        return {"text": "", "class": "hidden"}
    who = read(SETTINGS, {}).get("name") or "Delilah"
    return {"text": STOP, "class": "active",
            "tooltip": "Stop %s now (stops talking and listening)" % who}


def loop(make):
    last, alive, checked = None, True, 0.0
    while True:
        if time.monotonic() - checked > 10:
            alive, checked = running(), time.monotonic()
        out = json.dumps(make(alive))
        if out != last:
            print(out, flush=True)
            last = out
        time.sleep(0.25)


def delilah(*args):
    return subprocess.run([HERE + "/.venv/bin/python", HERE + "/delilah.py", *args],
                          cwd=HERE, capture_output=True, text=True)


def pick():
    """Click: a fuzzel menu of the brains set up; the pick is used from the
    next thing said."""
    conf = read(SETTINGS, {})
    names = list((conf.get("brains") or {}).keys())
    if not names:
        return
    cur = conf.get("brain")
    menu = "\n".join(("● " if n == cur else "   ") + n for n in names)
    got = subprocess.run(["fuzzel", "--dmenu", "--prompt", "brain: ", "--lines", str(len(names))],
                         input=menu, capture_output=True, text=True).stdout.strip()
    got = got.lstrip("● ").strip()
    if got in names and got != cur:
        out = delilah("brain", "use", got).stdout.strip()
        subprocess.run(["notify-send", "-a", "Delilah", "-t", "3000", "Brain", out or got])


def private():
    on = read(SETTINGS, {}).get("private", False)
    delilah("set", "private", "off" if on else "on")


def stop():
    delilah("stop")


if __name__ == "__main__":
    arg = sys.argv[1:2]
    if arg == ["pick"]:
        pick()
    elif arg == ["private"]:
        private()
    elif arg == ["stop"]:
        stop()
    elif arg == ["button"]:
        loop(button)
    else:
        loop(chip)
