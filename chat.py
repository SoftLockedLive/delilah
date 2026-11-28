#!/usr/bin/env python3
"""Delilah by keyboard: the same commands and conversation, typed, no voice.

Another program (the web server, webserver.py, starts one per paired phone;
a launcher, a chat window) starts this and keeps it running. One JSON object per line each way:

    in:   {"text": "open steam on the right monitor"}
    out:  {"lines": [{"text": "Steam, coming up.", "detail": ""}]}

    in:   {"text": "skip this song", "device": "phone"}
    out:  {"lines": [{"text": "Next song.", "detail": ""}],
           "phone": [{"action": "media", "do": "next"}]}
          (said into a phone: when every command is music or volume, it is
          the phone's to do, and nothing runs on the PC)

Everything goes through commands.handle(), exactly as if it had been heard,
so the rules, the local model, her memory and her offers all work the same.
What differs: nothing is said aloud and no desktop notification is shown;
what she would have said comes back as text instead. It is its own process,
so a typed conversation and a spoken one don't share a thread of talk.

Try it by hand:   .venv/bin/python chat.py   then type {"text": "what time is it"}
"""

import json
import os
import re
import sys
import threading
import time

# The answers go out on the real stdout; everything commands.py prints (its
# log) and anything a started program writes goes to the journal instead.
OUT = os.fdopen(os.dup(1), "w")
os.dup2(2, 1)

import commands
import history
import persona
import realtime
import voice

LINES = []                      # what she has said since the last answer
LOCK = threading.Lock()


def add(text, detail=""):
    text = " ".join(str(text or "").split())
    detail = str(detail or "").strip()
    if not text:
        return
    with LOCK:
        if LINES and LINES[-1]["text"] == text:
            return
        LINES.append({"text": text, "detail": "" if detail == text else detail})


def notify(title, body="", cue=False, aloud=True, say=None):
    """Stands in for commands.notify: the reply as text."""
    commands.SAID[0] = None
    if cue:
        return
    # the body is either the user's own words in quotes (not worth showing
    # back) or the detail of the answer (a homework list, a file path)
    text, detail = say or persona.say(title), "" if body.startswith("“") else body
    if "\n" in detail.strip():             # a list: said in one line, then shown
        text = re.split(r"(?<=[.!?]) ", text)[0]
        if text[:8] == detail.strip()[:8]:  # no summary, just the list read out
            text = title
    elif say and detail:                    # the written form reads better than
        text, detail = detail, ""           # the spoken one ("36°C", not "36 degrees")
    add(text, detail)


class Silent:
    """Stands in for voice.Stream: the whole reply is returned anyway."""
    def __init__(self, *a, **k):
        pass

    def feed(self, piece):
        pass

    def close(self):
        pass


commands.notify = notify
commands.STREAM = False
commands.WORKING_DELAY = 1e9     # no ticks or PC pop-ups for a phone chat: the phone shows dots
voice.speak = lambda text, name=None, force=False: add(text)   # "Let me find out."
voice.Stream = Silent
voice.stop = lambda: False

waiting = []                    # "tell Claude" with no message: the next line is it


TYPED = {"session": None, "used": 0.0}   # the live brain's OpenAI text session


def typed_live(text):
    """Typed to while the live brain is in use: OpenAI, text
    in and out (cheap: no audio). Answers to her drafts ("send it") are settled here, as always."""
    if commands.PENDING:
        r = commands.answer_pending(text)
        if r is not None:
            commands.TEXT_SENT.clear()
            add(r[2] if isinstance(r, tuple) else persona.say(r))
            return
    s = TYPED["session"]
    if s is None or s.closed or s.over.is_set() or time.monotonic() - TYPED["used"] > 600:
        if s:
            s.close()
        s = TYPED["session"] = realtime.Session(text=True)
    TYPED["used"] = time.monotonic()
    s.replies = []
    realtime.remember("user", text)
    s.send({"type": "conversation.item.create", "item": {
        "type": "message", "role": "user",
        "content": [{"type": "input_text", "text": text}]}})
    s.respond()
    start = time.monotonic()
    time.sleep(0.2)
    while s.busy.is_set() and time.monotonic() - start < 120:
        time.sleep(0.1)
    for line in s.replies:
        add(line)
    if not s.replies:
        add("Hm, I didn't get an answer back. Try again?")


# Said into the phone app (device "phone"): music and volume are the
# PHONE's, not the PC's. Those commands are not run here; they go back to
# the phone as instructions it carries out itself ("skip this song" with the
# phone in a pocket).
PHONE_SIDE = {"media", "volume"}
PHONE = []                      # instructions for the phone from the last request
PHONE_SAYS = {"play": "Playing.", "pause": "Paused.", "next": "Next song.", "previous": "Going back.",
              "up": "Louder.", "down": "Quieter.", "mute": "Muted.", "unmute": "Sound's back."}


def for_phone(text):
    """[{"action": "media", "do": "next"}, ...] when every command in text is
    a phone-side one, else None (it is the PC's to handle)."""
    found = commands.match(text) or []
    if not found or any(name not in PHONE_SIDE for name, _ in found):
        return None
    return [{"action": name, **{k: str(v) for k, v in args.items()}} for name, args in found]


def take(text, who=None, device=None):
    """who: ignored (kept for older clients; the brain in settings decides
    how she answers). device "phone": music and volume commands go back to
    the phone instead of being run on the PC."""
    text = text.strip()
    if not text:
        return
    persona.refresh()
    if device == "phone":
        cmds = for_phone(text)
        if cmds:
            PHONE.extend(cmds)
            for c in cmds:
                key = c.get("do") or c.get("change", "")
                add(PHONE_SAYS.get(key) or ("Volume %s%%." % key if key.isdigit() else "Done."))
            return
    if realtime.usable():
        try:
            typed_live(text)
            return
        except Exception as e:      # offline, over the cap...: the local way below
            print("chat: typed live failed (%r), using the text brain" % e, flush=True)
            TYPED["session"] = None
    if waiting:
        waiting.pop()(text)
        return
    try:
        # Typed lines are always meant for her, so each one is a fresh
        # request ("grades" is a command, not small talk) unless she just
        # asked something: then it is read as the answer ("yeah", "frost").
        said = commands.convo()
        asked = bool(said) and said[-1]["content"].rstrip().endswith("?")
        known = commands.match(text) and not commands.PENDING
        commands.handle(text, follow=asked and not known)
    except Exception as e:      # a bug shouldn't end in silence
        print("chat: %r failed: %r" % (text, e), flush=True)
        add("Sorry, that went wrong.")
    while not commands.DICTATION.empty():       # she'd record a message now
        waiting[:] = [commands.DICTATION.get()]
        add("Go ahead: type what Claude should get.")
    if commands.ENROLL.is_set():                # needs the microphone
        commands.ENROLL.clear()
        add("I need to hear you for that. Say “hey %s, learn my voice” at the PC." % persona.NAME)
    time.sleep(0.05)            # her sign-off comes from its own thread


def tts(text):
    """Text -> her voice as a base64 WAV (Kokoro, the voice in her settings)."""
    import base64
    import io
    import wave
    persona.refresh()
    pcm, rate = b"", 24000
    try:
        for rate, audio in voice.chunks(text[:1500]):
            pcm += audio
    except Exception as e:
        print("tts: %r" % e, flush=True)
        return ""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(pcm)
    return base64.b64encode(buf.getvalue()).decode()


def main():
    commands.HEARD.append(history.heard)    # typed talk is kept too (history.py)
    for raw in sys.stdin:
        try:
            req = json.loads(raw)
            text = str(req.get("text", ""))[:2000]
            who = req.get("who")
            device = req.get("device")
        except (ValueError, AttributeError):
            continue
        if req.get("tts"):                  # {"tts": true, "text": ...}: her voice as a WAV
            OUT.write(json.dumps({"wav": tts(text)}) + "\n")
            OUT.flush()
            continue
        take(text, who, device)
        with LOCK:
            lines, LINES[:] = list(LINES), []
        phone, PHONE[:] = list(PHONE), []
        OUT.write(json.dumps({"lines": lines, **({"phone": phone} if phone else {})}) + "\n")
        OUT.flush()


if __name__ == "__main__":
    main()
