#!/usr/bin/env python3
"""Delilah by keyboard: the same commands and conversation, typed, no voice.

A launcher or a chat window starts this and keeps it running. One JSON
object per line each way:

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
what she would have said comes back as text instead. Each typed
conversation is a session of its own (session.text), so it doesn't share a
thread of talk, or a waiting yes/no, with the spoken one. The web server
(webserver.py) uses the same take()/ask() in its own process, one session
per paired phone, instead of starting this program.

Try it by hand:   .venv/bin/python chat.py   then type {"text": "what time is it"}
"""

import json
import os
import sys
import time

import commands
import history
import persona
import realtime
import session
import voice


def new_session(name="chat"):
    """A typed conversation of its own (session.text): what she says comes
    back as lines; typed talk is kept in history.py, as before."""
    return session.text(name, hear=[history.heard])


def typed_live(s, text):
    """Typed to while the live brain is in use: OpenAI, text
    in and out (cheap: no audio). Answers to her drafts ("send it") are settled here, as always."""
    if s.pending:
        r = commands.answer_pending(text)
        if r is not None:
            s.text_sent.clear()
            s.out.add(r[2] if isinstance(r, tuple) else persona.say(r))
            return
    typed = s.extra.setdefault("typed", {"session": None, "used": 0.0})  # the live brain's OpenAI text session
    live = typed["session"]
    if live is None or live.closed or live.over.is_set() or time.monotonic() - typed["used"] > 600:
        if live:
            live.close()
        live = typed["session"] = realtime.Session(text=True)
    typed["used"] = time.monotonic()
    live.replies = []
    realtime.remember("user", text)
    live.send({"type": "conversation.item.create", "item": {
        "type": "message", "role": "user",
        "content": [{"type": "input_text", "text": text}]}})
    live.respond()
    start = time.monotonic()
    time.sleep(0.2)
    while live.busy.is_set() and time.monotonic() - start < 120:
        time.sleep(0.1)
    for line in live.replies:
        s.out.add(line)
    if not live.replies:
        s.out.add("Hm, I didn't get an answer back. Try again?")


# Said into the phone app (device "phone"): music and volume are the
# PHONE's, not the PC's. Those commands are not run here; they go back to
# the phone as instructions it carries out itself ("skip this song" with the
# phone in a pocket).
PHONE_SIDE = {"media", "volume"}
PHONE_SAYS = {"play": "Playing.", "pause": "Paused.", "next": "Next song.", "previous": "Going back.",
              "up": "Louder.", "down": "Quieter.", "mute": "Muted.", "unmute": "Sound's back."}


def for_phone(text):
    """[{"action": "media", "do": "next"}, ...] when every command in text is
    a phone-side one, else None (it is the PC's to handle)."""
    found = commands.match(text) or []
    if not found or any(name not in PHONE_SIDE for name, _ in found):
        return None
    return [{"action": name, **{k: str(v) for k, v in args.items()}} for name, args in found]


def take(s, text, who=None, device=None):
    """One typed request in session s (run inside session.use(s)). Returns
    the instructions for the phone, if any. who: ignored (kept for older
    clients; the brain in settings decides how she answers). device "phone":
    music and volume commands go back to the phone instead of being run on
    the PC."""
    text = text.strip()
    if not text:
        return []
    persona.refresh()
    if device == "phone":
        cmds = for_phone(text)
        if cmds:
            for c in cmds:
                key = c.get("do") or c.get("change", "")
                s.out.add(PHONE_SAYS.get(key) or ("Volume %s%%." % key if key.isdigit() else "Done."))
            return cmds
    if realtime.usable():
        try:
            typed_live(s, text)
            return []
        except Exception as e:      # offline, over the cap...: the local way below
            print("chat: typed live failed (%r), using the text brain" % e, flush=True)
            s.extra.pop("typed", None)
    waiting = s.extra.setdefault("waiting", [])  # "tell Claude" with no message: the next line is it
    if waiting:
        waiting.pop()(text)
        return []
    try:
        # Typed lines are always meant for her, so each one is a fresh
        # request ("grades" is a command, not small talk) unless she just
        # asked something: then it is read as the answer ("yeah", "frost").
        said = commands.convo()
        asked = bool(said) and said[-1]["content"].rstrip().endswith("?")
        known = commands.match(text) and not s.pending
        commands.handle(text, follow=asked and not known, session=s)
    except Exception as e:      # a bug shouldn't end in silence
        print("chat: %r failed: %r" % (text, e), flush=True)
        s.out.add("Sorry, that went wrong.")
    while not s.dictation.empty():              # she'd record a message now
        waiting[:] = [s.dictation.get()]
        s.out.add("Go ahead: type what Claude should get.")
    if s.enroll.is_set():                       # needs the microphone
        s.enroll.clear()
        s.out.add("I need to hear you for that. Say “hey %s, learn my voice” at the PC." % persona.NAME)
    time.sleep(0.05)            # her sign-off comes from its own thread
    return []


def ask(s, req):
    """One request ({"text": ..., "device": ...}) -> the answer to send back:
    {"lines": [...], "phone": [...]}. One at a time per session."""
    text = str(req.get("text", ""))[:2000]
    with s.lock, session.use(s):
        phone = take(s, text, req.get("who"), req.get("device"))
        lines = s.out.take()
        # she asked something ("Send it?") or wants a follow-up: the phone app
        # listens again by itself, like the PC does after a question
        listen = bool(s.pending) or s.follow_up.is_set()
    return {"lines": lines, "listen": listen, **({"phone": phone} if phone else {})}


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
    # The answers go out on the real stdout; everything commands.py prints (its
    # log) and anything a started program writes goes to the journal instead.
    out = os.fdopen(os.dup(1), "w")
    os.dup2(2, 1)
    s = new_session("chat")
    session.DEFAULT[0] = s          # this process has no voice: anything outside a request answers here too
    for raw in sys.stdin:
        try:
            req = json.loads(raw)
            text = str(req.get("text", ""))[:2000]
        except (ValueError, AttributeError):
            continue
        if req.get("tts"):                  # {"tts": true, "text": ...}: her voice as a WAV
            out.write(json.dumps({"wav": tts(text)}) + "\n")
            out.flush()
            continue
        out.write(json.dumps(ask(s, req)) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
