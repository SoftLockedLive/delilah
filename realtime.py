"""Live mode: the assistant talks through OpenAI's realtime voice model.

Used when the brain in settings.json is a "realtime" one. "hey <name>" (or a double clap) still wakes her
here on the PC, and the "is that you?" voice check still runs here. Only
then does a live session open: what you say goes to OpenAI as audio, and
its voice answers. It can run her actions (the same ones as the one-brain
mode) and hears what they returned.

What stays on this PC, in code:
  - waking, the voice check, and "stop" / "thanks" / "that's all" (checked
    here on short clips, so the session closes without asking the model)
  - texts: the model can only DRAFT one (text_person). Your yes/no to a
    draft is never sent to the model: it is transcribed here and handled by
    commands.answer_pending(), exactly as in local mode; the model is then
    told to say the result word for word.
  - the spending limit: each day's cost is added up from the usage OpenAI
    reports with every answer (~/.config/delilah/live-usage.json). Past
    DAILY_CAP she quietly goes back to local mode for the rest of the day.

A session closes on "stop"/"thanks"/"bye", after CONVO_IDLE seconds of
nobody talking to her, or after SESSION_MAX, and then she beeps.

Settings: the "live" entry of brains in ~/.config/delilah/settings.json
{"kind": "realtime", "model": ..., "voice": ..., "cap": 1.0, "key":
"openai.key"}; the key file sits in ~/.config/delilah (mode 600). "on" =
that brain is the one in use (`delilah brain use live`).

    delilah live                 status + today's spend
    delilah live on | off
    delilah live model gpt-realtime-2.1-mini | gpt-realtime-2.1
    delilah live voice marin     (alloy ash ballad coral echo sage shimmer verse marin cedar)
    delilah live cap 1.50        dollars a day
    delilah live test "what time is it"   one typed turn, played aloud
"""

import base64
import contextvars
import datetime
import json
import os
import re
import subprocess
import threading
import time

import numpy as np

import adapters
import commands
import persona
import settings
import speaker
import voice

USAGE = os.path.expanduser("~/.config/delilah/live-usage.json")
URL = "wss://api.openai.com/v1/realtime?model="
DEFAULTS = {"on": False, "model": "gpt-realtime-2.1-mini", "voice": "marin",
            "cap": 1.00}
# dollars per 1M tokens (OpenAI pricing page, read 2026-11-23)
PRICES = {
    "gpt-realtime-2.1-mini": {"audio_in": 10, "audio_out": 20, "text_in": 0.60,
                              "text_out": 2.40, "cached_audio": 0.30, "cached_text": 0.06},
    "gpt-realtime-2.1": {"audio_in": 32, "audio_out": 64, "text_in": 4,
                         "text_out": 24, "cached_audio": 0.40, "cached_text": 0.40},
}
RATE_IN = 16000                 # the mic (delilah.py)
RATE_OUT = 24000                # what the API takes and gives
CONVO_IDLE = 45.0               # same as local mode
SESSION_MAX = 600.0             # ten minutes, then she closes it anyway
SHORT = 3.0                     # clips this short are checked here for "stop"
# Credits: what she SAYS is most of the cost (spoken audio is ~20x the price
# of the text she's sent). So: brief by instruction, a ceiling per answer
# (~20 s of speech; a long explanation still fits), slightly quicker speech.
MAX_OUT = 600
SPEED = 1.08

# The live brain gets every action the rules can reach too (voice training,
# heads-ups...), except the ones that make no sense here. Screen questions
# are answered by the live model itself from a screenshot (look_at_screen).
LIVE_HIDDEN = {"chat", "hush", "sign_off", "look", "brain", "rename"}


def live_hidden():
    """LIVE_HIDDEN, plus what this PC has nothing behind, plus typing into
    windows unless settings "agent_can_type" is on (commands.agent_hidden)."""
    import settings
    out = LIVE_HIDDEN | commands.not_set_up()
    if not settings.load().get("agent_can_type"):
        out |= {"type_text", "press_key"}
    return out
SHOT = os.path.join(commands.HIGHER_DIR, "live-screen.jpg")

_patched = {}


def live_name():
    """The live brain's key in settings: the chosen brain when it is a
    realtime one, else the "voice" role's (llm.ROLES: "live") when that
    is a realtime brain, else the first realtime brain set up."""
    import llm
    data = settings.load()
    if settings.brain().get("kind") == "realtime":
        return data["brain"]
    named = llm.roles().get("voice")
    if isinstance(named, str) and named in data["brains"] and data["brains"][named].get("kind") == "realtime":
        return named
    return next((n for n, b in data["brains"].items() if b.get("kind") == "realtime"), "live")


def conf():
    """The live brain's settings; "on" = it is the brain in use."""
    b = settings.brain(live_name())
    c = {**DEFAULTS, **{k: v for k, v in b.items() if k in DEFAULTS}}
    c["on"] = b.get("kind") == "realtime" and settings.load()["brain"] == b["name"]
    c["key"] = b.get("key", "openai.key")
    return c


def save(c):
    data = json.loads(json.dumps(settings.load()))
    name = live_name()
    entry = data["brains"].setdefault(name, {"kind": "realtime"})
    entry.update({k: c[k] for k in ("model", "voice", "cap") if k in c})
    if "on" in c:
        if c["on"]:
            data["brain"] = name
        elif data["brain"] == name:
            data["brain"] = "local"
    settings.save(data)


def key():
    return settings.key({"key": conf()["key"]})


def spent_today():
    try:
        u = json.load(open(USAGE))
    except (OSError, ValueError):
        return 0.0
    return float(u.get(datetime.date.today().isoformat(), 0.0))


def add_cost(model, usage):
    """Add one answer's cost (from the usage OpenAI reports) to today."""
    p = PRICES.get(model, PRICES["gpt-realtime-2.1"])
    i, o = usage.get("input_token_details", {}), usage.get("output_token_details", {})
    hit = i.get("cached_tokens_details", {})
    c_a, c_t = hit.get("audio_tokens", 0), hit.get("text_tokens", 0)
    a_in, t_in = i.get("audio_tokens", 0) - c_a, i.get("text_tokens", 0) - c_t
    # reasoning tokens are counted inside text_tokens (seen in a test run:
    # text 185 + audio 321 = 506 output, reasoning 79 extra detail)
    cost = (a_in * p["audio_in"] + t_in * p["text_in"]
            + c_a * p["cached_audio"] + c_t * p["cached_text"]
            + o.get("audio_tokens", 0) * p["audio_out"]
            + o.get("text_tokens", 0) * p["text_out"]) / 1e6
    try:
        u = json.load(open(USAGE))
    except (OSError, ValueError):
        u = {}
    day = datetime.date.today().isoformat()
    u[day] = round(u.get(day, 0.0) + cost, 5)
    keep = sorted(u)[-60:]
    with open(USAGE, "w") as f:
        json.dump({d: u[d] for d in keep}, f, indent=1)
    return cost


def usable():
    """On, has a key, and today's spending is under the cap."""
    c = conf()
    return (c["on"] and not settings.get("private") and bool(key())
            and spent_today() < c["cap"])


def to_24k(audio):
    """16 kHz float audio -> 24 kHz 16-bit PCM bytes."""
    n = int(len(audio) * RATE_OUT / RATE_IN)
    up = np.interp(np.arange(n) * RATE_IN / RATE_OUT, np.arange(len(audio)), audio)
    return (np.clip(up, -1, 1) * 32767).astype(np.int16).tobytes()


def tools():
    out = []
    hidden = live_hidden()
    for name, a in commands.ACTIONS.items():
        if name in hidden:
            continue
        out.append({"type": "function", "name": name,
                    "description": commands.AGENT_SAYS.get(
                        name, a["description"].replace("(rules only) ", "")),
                    "parameters": {
                        "type": "object",
                        "required": [k for k, v in a["params"].items()
                                     if not v.startswith("optional")],
                        "properties": {k: {"type": "string", "description": v}
                                       for k, v in a["params"].items()}}})
    out.append({"type": "function", "name": "look_at_screen",
                "description": "See what is on the user's screen right now (the "
                               "window in use). For 'what's this', 'read this', "
                               "'what does this error mean', 'can you see my "
                               "screen'. You get a screenshot to look at.",
                "parameters": {"type": "object", "properties": {}}})
    out.append({"type": "function", "name": "end_conversation",
                "description": "The user is done talking to you (bye, that's "
                               "all, thanks, never mind, stop). Say a few words "
                               "of goodbye at most.",
                "parameters": {"type": "object", "properties": {}}})
    return out


def names_hint():
    """Words from settings "vocabulary" (your own names, places, sites) so
    the live model knows them when it hears them."""
    import settings
    words = [str(w) for w in settings.section("vocabulary") or []]
    if not words:
        return ""
    return "Names you may hear: %s.\n" % ", ".join(words)


def instructions():
    return (
        "HOW MUCH TO SAY (most important): every word you speak costs the "
        "user money. Be warm and friendly, but brief: usually ONE sentence, "
        "two at most, under 25 words. No warm-up ('Great question', 'Let me "
        "think'), no recap of what they asked, no sign-off lines, no 'If you "
        "want, I can...' offers, and don't end with a question unless you "
        "truly need an answer. Before a tool call say NOTHING: call it "
        "silently and speak once, after the result. Only go longer when they "
        "ask you to explain something, and even then keep it to the key "
        "idea in three or four sentences; they'll ask for more.\n"
        "Example: they ask 'what's the weather tomorrow?' -> you call "
        "weather with no words first -> then say 'Cloudy tomorrow, 51 for a "
        "high.' Not 'Got it, let me check the weather for tomorrow.'\n"
        "Tool results: give the gist, not every number ('Running cool, "
        "nothing's working hard' rather than reading out each temperature), "
        "unless they asked for the numbers.\n"
        "To answer a question about the world, call ask_higher_model ONLY: "
        "never web_search as well (that opens a browser on their screen; use "
        "it only when they ask to see or watch something). Your first words "
        "come after the result, never before: no 'let me check'.\n"
        "ask_higher_model is only for facts from the internet or a hard "
        "question; never for things about this PC.\n\n"
        + names_hint() +
        "You are hearing the user's voice directly, live. The first thing "
        "they say usually starts with your name (\"hey " + persona.NAME + "\"); that is "
        "just them getting your attention. Speak naturally and briefly, like "
        "a friend in the room: usually one or two sentences. Use a tool "
        "whenever they ask for something a tool does: call it straight away "
        "without announcing it first (no 'let me check'), then say what it "
        "returned (a soft tick plays while a slow one runs, so you never need "
        "to say you're working on it). For news, "
        "scores, prices, opening hours or anything recent you aren't sure "
        "of, use ask_higher_model rather than guessing. Only say something is done "
        "once the tool result shows it. If you can't make out what they "
        "said, or it clearly wasn't meant for you, say a quick 'hm?' or "
        "nothing much. Their yes or no to a drafted text is handled outside "
        "you: never claim a text was sent. When they ask you to text, ask "
        "or tell someone something, call text_person AT ONCE with the name "
        "as they said it and the message: never ask who the person is or "
        "confirm first (the draft is shown to them before anything is "
        "sent). If they dictate the exact words, put them in 'exact'. While "
        "a draft is waiting, their changes are handled for you.\n\n" + commands.agent_system())


def remember(role, text):
    """Keep the live talk in the shared conversation, so local mode (and the
    next live session) know what was said. (The session in use: the voice
    one, or a phone's typed chat.)"""
    commands.keep(role, text)


def recent():
    so_far = commands.convo()[-8:]
    if not so_far:
        return ""
    return ("\n\nWhat was said just before this (context only):\n" + "\n".join(
        "%s: %s" % ("They" if m["role"] == "user" else "You", m["content"][:200])
        for m in so_far))


class Session:
    """One live conversation."""

    def __init__(self, text=False):
        """text: typed chat (chat.py): text in and out, no audio at all."""
        import websocket
        c = conf()
        self.text = text
        self.replies = []                   # text mode: what she wrote
        self.model, self.voice = c["model"], c["voice"]
        self.ws = websocket.create_connection(
            URL + self.model, header=["Authorization: Bearer " + key()],
            timeout=15)
        self.ws.settimeout(None)
        self.lock = threading.Lock()
        self.player = None
        self.busy = threading.Event()        # a response is under way / playing
        self.over = threading.Event()        # the session should close
        self.closed = False
        self.cost = 0.0
        self.end_after = False
        self.saying, self.heard, self.shown = "", "", 0.0
        session = {
            "type": "realtime", "output_modalities": ["text" if text else "audio"],
            "instructions": instructions() + recent() + (
                "\n\nRight now the user is TYPING to you from their phone "
                "(a chat window), not talking: reply in short chat messages, "
                "same personality, same brevity." if text else ""),
            "tools": tools(), "tool_choice": "auto",
            "max_output_tokens": MAX_OUT}
        if not text:
            session["audio"] = {
                "input": {"format": {"type": "audio/pcm", "rate": RATE_OUT},
                          "turn_detection": None,
                          "transcription": {"model": "gpt-4o-mini-transcribe",
                                            "language": "en",
                                            "prompt": ", ".join(commands.vocabulary()[:40])}},
                "output": {"format": {"type": "audio/pcm", "rate": RATE_OUT},
                           "voice": self.voice, "speed": SPEED}}
        self.send({"type": "session.update", "session": session})
        # (in the session that opened it: a phone's typed chat keeps its
        # tool calls, drafts and lines to itself)
        threading.Thread(target=contextvars.copy_context().run, args=(self.receive,),
                         daemon=True).start()

    # --- sending -------------------------------------------------------------
    def send(self, event):
        with self.lock:
            if not self.closed:
                self.ws.send(json.dumps(event))

    def turn(self, audio):
        """The user said something (16 kHz float audio): send it, answer."""
        pcm = to_24k(audio)
        for i in range(0, len(pcm), RATE_OUT * 2):        # a second at a time
            self.send({"type": "input_audio_buffer.append",
                       "audio": base64.b64encode(pcm[i:i + RATE_OUT * 2]).decode()})
        self.send({"type": "input_audio_buffer.commit"})
        commands.status(working="Thinking", working_at=time.time())
        self.respond()

    def respond(self, say=None):
        self.busy.set()
        event = {"type": "response.create"}
        if say:
            event["response"] = {"instructions": (
                "Say exactly this to the user, word for word, and nothing "
                "else: " + say), "tool_choice": "none"}
        self.send(event)

    def cancel(self):
        self.send({"type": "response.cancel"})
        self.stop_playing()

    # --- receiving -----------------------------------------------------------
    def receive(self):
        try:
            while not self.closed:
                raw = self.ws.recv()
                if not raw:
                    break
                try:
                    self.event(json.loads(raw))
                except Exception as e:      # one bad event: log it, carry on
                    print("live: event failed: %r" % e, flush=True)
        except Exception as e:
            if not self.closed:
                print("live: connection lost: %r" % e, flush=True)
        self.busy.clear()
        self.over.set()

    def event(self, e):
        t = e["type"]
        if t == "response.output_audio.delta":
            if commands._status.get("working") == "Thinking":
                commands.status(working="")
            self.play(base64.b64decode(e["delta"]))
        elif t == "response.output_text.done":     # text mode (chat.py)
            said = e.get("text", "").strip()
            if said:
                print("   typed (live) said: %r" % said, flush=True)
                remember("assistant", said)
                self.replies.append(said)
        elif t == "response.output_audio_transcript.delta":
            self.saying += e.get("delta", "")
            if time.monotonic() - self.shown > 0.35:
                self.show(self.saying)
        elif t == "response.output_audio_transcript.done":
            said = e.get("transcript", "").strip()
            self.saying = ""
            if said:
                print("   live said: %r" % said, flush=True)
                remember("assistant", said)
                self.show(said)
        elif t == "conversation.item.input_audio_transcription.completed":
            heard = e.get("transcript", "").strip()
            if heard:
                print("   live heard: %r" % heard, flush=True)
                remember("user", heard)
                self.heard = heard
                commands.status(heard=heard)
        elif t == "response.done":
            r = e.get("response", {})
            if r.get("usage"):
                self.cost += add_cost(self.model, r["usage"])
            calls = [it for it in r.get("output", []) if it.get("type") == "function_call"]
            if calls and r.get("status") == "completed":
                threading.Thread(target=contextvars.copy_context().run,
                                 args=(self.run_tools, calls), daemon=True).start()
            else:
                if commands._status.get("working") == "Thinking":
                    commands.status(working="")
                self.finish_playing()
        elif t == "error":
            err = e.get("error", {})
            if err.get("code") != "response_cancel_not_active":
                print("live: error %s: %s" % (err.get("code"), err.get("message")), flush=True)
            if err.get("type") in ("invalid_request_error", "server_error") and \
                    err.get("code") not in ("response_cancel_not_active",
                                            "conversation_already_has_active_response"):
                self.busy.clear()

    def run_tools(self, calls):
        """The model asked for actions: run them here, give it the results."""
        ending, verbatim, image = False, None, None
        for c in calls:
            name = c.get("name")
            try:
                args = json.loads(c.get("arguments") or "{}")
            except ValueError:
                args = {}
            if name == "end_conversation":
                ending, result = True, "ok"
            elif name == "look_at_screen":
                image = screenshot()
                result = "Screenshot attached next." if image else "Couldn't take a screenshot."
                print("   live -> look_at_screen (%s)" % ("sent" if image else "failed"), flush=True)
            elif name in commands.ACTIONS and name not in live_hidden():
                wanted = commands.ACTIONS[name]["params"]
                args = {k: str(v) for k, v in args.items()
                        if k in wanted and v not in (None, "", "null", "none")}
                print("   live -> %s(%s)" % (name, args), flush=True)
                commands.current().raw = ""     # no stale local sentence: the args are it
                done = commands.perform([(name, args)])
                r = done[0] if done else "done"
                result = ("%s. %s" % (r[0], r[1]) if isinstance(r, tuple) else str(r))[:1500]
                if commands.PENDING:            # a draft: read exactly, nothing else
                    verbatim = r[2] if isinstance(r, tuple) else persona.say(r)
                if name in commands.ENDS_TALK:
                    ending = True
            else:
                result = "No such tool."
            self.send({"type": "conversation.item.create", "item": {
                "type": "function_call_output", "call_id": c.get("call_id"),
                "output": json.dumps({"result": result})}})
            if name == "look_at_screen" and image:
                self.send({"type": "conversation.item.create", "item": {
                    "type": "message", "role": "user", "content": [
                        {"type": "input_text", "text": "(My screen right now. "
                         "Say what matters in plain spoken words; don't read "
                         "long text, paths or code out symbol by symbol.)"},
                        {"type": "input_image",
                         "image_url": "data:image/jpeg;base64," + image}]}})
        if ending and not verbatim:
            self.finish_playing()
            self.over.set()
            return
        self.respond(say=verbatim)
        if ending:
            self.end_after = True

    def show(self, text):
        """What she is saying, on screen as she says it: the same
        notification the local brain uses (it replaces itself), plus the bar chip."""
        self.shown = time.monotonic()
        text = " ".join(text.split())
        if not text:
            return
        commands.status(said=text, said_at=time.time(), who=persona.NAME)
        if not commands.hud_shows_lines():         # the HUD shows it instead
            adapters.notify().show(persona.NAME, text + ("\n\n“%s”" % self.heard if self.heard else ""),
                                   timeout_ms=9000, wait=False)

    # --- her voice -------------------------------------------------------------
    def play(self, pcm):
        if voice.muted() or os.path.exists(voice.OFF):
            return
        p = self.player
        if p is None or p.poll() is not None:
            p = self.player = subprocess.Popen(
                ["paplay", "--raw", "--format=s16le", "--channels=1",
                 "--rate=%d" % RATE_OUT, "--client-name=Delilah",
                 "--property=media.role=Notification"], stdin=subprocess.PIPE)
        try:
            p.stdin.write(pcm)
            p.stdin.flush()
        except (BrokenPipeError, OSError, ValueError):
            pass

    def finish_playing(self):
        """The answer is all here: let it finish playing, then not busy."""
        p = self.player
        self.player = None

        def wait():
            if p:
                try:
                    p.stdin.close()
                except (BrokenPipeError, OSError):
                    pass
                p.wait()
            self.busy.clear()
            if getattr(self, "end_after", False):
                self.over.set()
        threading.Thread(target=wait, daemon=True).start()

    def stop_playing(self):
        p, self.player = self.player, None
        if p and p.poll() is None:
            p.kill()
        self.busy.clear()

    def close(self):
        self.closed = True
        self.stop_playing()
        try:
            self.ws.close()
        except Exception:
            pass


def screenshot():
    """The window in use (or its monitor), small, as base64 JPEG. Not kept."""
    os.makedirs(commands.HIGHER_DIR, exist_ok=True)
    desktop = adapters.desktop()
    try:
        win = desktop.active_window()
    except ValueError:
        win = {}
    where = {}
    if win.get("size") and min(win["size"]) > 200 and not win.get("hidden"):
        where = {"region": (*win["at"], *win["size"])}
    else:
        focused = [m["name"] for m in commands.monitors() if m.get("focused")]
        where = {"output": focused[0]} if focused else {}
    scale = "0.5" if not win.get("size") or win["size"][0] > 1400 else "0.8"
    desktop.screenshot(SHOT, jpeg_quality=75, scale=scale, **where)
    try:
        with open(SHOT, "rb") as f:
            return base64.b64encode(f.read()).decode()
    except OSError:
        return None
    finally:
        try:
            os.remove(SHOT)
        except OSError:
            pass


# --- quiet the local voice while a session runs ---------------------------------

def _silence_local():
    _patched["speak"], _patched["Stream"] = voice.speak, voice.Stream
    commands.VOICE.quiet = True             # her answers shown, never said (Session.show)

    class Silent:
        def __init__(self, *a, **k):
            pass

        def feed(self, piece):
            pass

        def close(self):
            pass
    voice.speak = lambda *a, **k: None
    voice.Stream = Silent


def _restore_local():
    if _patched:
        voice.speak, voice.Stream = _patched["speak"], _patched["Stream"]
        commands.VOICE.quiet = False
        _patched.clear()


def spoken(r):
    return r[2] if isinstance(r, tuple) else persona.say(r)


STOP = threading.Event()        # the Waybar stop button (delilah.py, SIGUSR2)
CURRENT = [None]                # the open session, for the stop button


def trim(audio, floor, d):
    """Cut the silence before the first speech (keep 0.3 s of lead-in)."""
    loud = d.speech_level(floor)
    for i in range(len(audio) // d.FRAME):
        if d.measure(audio[i * d.FRAME:(i + 1) * d.FRAME])[0] > loud:
            return audio[max(0, (i - 30) * d.FRAME):]
    return audio


def listen_over(frames, floor, busy, on_speakers, d):
    """While she talks: did the user cut in? Returns "stop" (told to stop),
    "cut" (started talking over her, headphones only) or None (she finished).
    On the speakers the mic hears her too, so there only a short clip that
    sounds like the user AND says stop/thanks/her name counts."""
    loud = d.speech_level(floor)
    seg, quiet = [], 0.0
    for frame in frames:
        if not busy.is_set():
            return None
        if STOP.is_set():
            return "stop"
        rms, _ = d.measure(frame)
        if rms > loud:
            seg.append(frame)
            quiet = 0.0
        elif seg:
            seg.append(frame)
            quiet += 0.01
        if not seg or (quiet < 0.35 and len(seg) < 250):
            continue
        audio, seg, quiet = np.concatenate(seg), [], 0.0
        if len(audio) < RATE_IN * 0.3:
            continue
        ok, score, _ = speaker.score(audio, follow=True)
        if ok is False:
            continue                            # her own voice, or someone else
        if not on_speakers and ok:
            return "cut"
        heard = d.ears.glance(audio).lower()
        if d.STOP_WORDS.search(heard) or d.after_name(heard) is not None:
            print("   live: cut off by %r" % heard, flush=True)
            return "stop" if commands.ended(heard) else "cut"
    return None


def converse(first, frames, floor, d, on_speakers):
    """Run a live conversation, starting with `first` (audio that already
    passed the voice check). d: the delilah.py module (its recorder, ears,
    voice check). Returns when it is over; the caller beeps."""
    record, whose, ears = d.record_command, d.whose, d.ears
    started = time.monotonic()
    try:
        s = Session()
    except Exception as e:
        print("live: can't connect (%r): local mode this time" % e, flush=True)
        return False
    print("live session open (%s, %s; $%.3f spent today)"
          % (s.model, s.voice, spent_today()), flush=True)
    CURRENT[0] = s
    STOP.clear()
    voice.also_speaking[0] = lambda: s.player is not None and s.player.poll() is None
    _silence_local()
    try:
        s.turn(first)
        idle_until = time.monotonic() + CONVO_IDLE
        while not s.over.is_set() and not STOP.is_set():
            # while she talks: on headphones you can talk over her; on the
            # speakers the mic would hear her, so only "stop" words count
            while s.busy.is_set() and not s.over.is_set():
                cut = listen_over(frames, floor, s.busy, on_speakers, d)
                if cut:
                    s.cancel()
                    if cut == "stop":
                        s.over.set()
                    break
            if s.over.is_set():
                break
            for _ in range(30):                     # 0.3 s: her last echo dies out
                next(frames)
            left = idle_until - time.monotonic()
            if left <= 0 or time.monotonic() - started > SESSION_MAX:
                break
            if spent_today() >= conf()["cap"]:
                print("live: today's cap reached", flush=True)
                s.respond(say="That's my talking budget for today, so I'm "
                              "switching back to my own voice.")
                s.busy.wait(1)
                while s.busy.is_set():
                    next(frames)
                break
            audio = record(frames, floor, wait=min(left, d.FOLLOW_WAIT))
            if audio is None or STOP.is_set():
                continue
            audio = trim(audio, floor, d)           # the wait before speech: not sent
            seconds = len(audio) / RATE_IN
            verdict = whose(audio, "follow-up")
            text = None
            if seconds <= SHORT or verdict is not True or commands.PENDING:
                # short, or not plainly the user: read it here first. "stop",
                # "that's enough", "bye" end it now, without the model; a
                # blip of noise is dropped instead of answered ("Hi, Bruce").
                text = ears.hear(audio) if commands.PENDING else ears.glance(audio)
                if not re.search(r"[a-z]{2}", text.lower()) or (
                        seconds < 1.2 and verdict is not True
                        and not commands.ended(text)
                        and not commands.is_answer(text)):
                    print("   live: ignored %r (%.1f s)" % (text, seconds), flush=True)
                    continue
                ended = commands.ended(text)        # (it ignores the names itself)
                if ended:
                    # ends now: no goodbye line (it costs, and the model can
                    # wander off into a new answer); the beep says it
                    print("   live: %r ends it" % text, flush=True)
                    s.cancel()
                    break
            if verdict is False:
                # someone else talking, unless it is a clear answer to her
                # question from a voice that is merely unsure (as local mode)
                s_ = speaker.last[1] if speaker.last else 0.0
                taught = speaker.other and speaker.other[1] > s_ - speaker.MARGIN
                if not (commands.PENDING and text and s_ >= d.ANSWER_FLOOR
                        and not taught and commands.is_answer(text)):
                    continue
            idle_until = time.monotonic() + CONVO_IDLE
            if commands.PENDING:
                # a yes/no to a draft: settled here, never by the model
                print("   live: answer to her question: %r" % text, flush=True)
                r = commands.answer_pending(text)
                if r == "":                         # just her name: still waiting
                    continue
                if r is not None:
                    remember("user", text)
                    s.respond(say=spoken(r))
                    if commands.TEXT_SENT.is_set():     # sent: that was the job
                        commands.TEXT_SENT.clear()
                        print("   live: text sent, ending", flush=True)
                        s.busy.wait(2)
                        while s.busy.is_set() and not STOP.is_set():
                            next(frames)
                        break
                    continue
            s.turn(audio)
        return True
    finally:
        CURRENT[0] = None
        voice.also_speaking[0] = lambda: False
        commands.status(working="")
        s.close()
        _restore_local()
        print("live session closed after %.0f s, cost $%.4f ($%.3f today)"
              % (time.monotonic() - started, s.cost, spent_today()), flush=True)


# --- command line ------------------------------------------------------------

def cli(args):
    c = conf()
    if args[:1] in (["on"], ["off"]):
        c["on"] = args[0] == "on"
    elif args[:1] == ["model"] and len(args) == 2:
        c["model"] = args[1]
    elif args[:1] == ["voice"] and len(args) == 2:
        c["voice"] = args[1]
    elif args[:1] == ["cap"] and len(args) == 2:
        c["cap"] = float(args[1])
    elif args[:1] == ["test"] and len(args) == 2:
        return test(args[1])
    elif args:
        print(__doc__)
        return
    if args:
        save(c)
    print("live mode: %s   model %s, voice %s   key: %s"
          % ("ON" if c["on"] else "off", c["model"], c["voice"],
             "saved" if key() else "MISSING"))
    print("spent today: $%.3f of $%.2f%s" % (spent_today(), c["cap"],
          "  (cap reached: local mode until tomorrow)" if spent_today() >= c["cap"] else ""))


def test(text):
    """One typed turn, answered aloud (tools really run)."""
    _silence_local()
    s = Session()
    try:
        s.send({"type": "conversation.item.create", "item": {
            "type": "message", "role": "user",
            "content": [{"type": "input_text", "text": text}]}})
        s.respond()
        time.sleep(0.5)
        while s.busy.is_set() and not s.over.is_set():
            time.sleep(0.1)
        time.sleep(0.3)
    finally:
        s.close()
        _restore_local()
    print("cost $%.4f, today $%.3f" % (s.cost, spent_today()))
