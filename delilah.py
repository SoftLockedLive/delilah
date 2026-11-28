#!/usr/bin/env python3
"""Delilah: say "hey <name>" (or clap twice), say what you want, the PC
does it and she answers out loud. Her name, personality, voice and brain
are settings (settings.py, ~/.config/delilah/settings.json).

    delilah run              the service: listen for the name or a clap
    delilah say "TEXT"       skip the mic: act on TEXT as if it was heard
    delilah dry "TEXT"       same, but only print what it WOULD do
    delilah announce "TEXT"  show TEXT as a notification and say it aloud
    delilah claps            print every sharp sound it hears (for tuning)
    delilah listen           tell the running service to listen now (keybind)
    delilah stop             make whoever is talking/listening stop (Waybar button)
    delilah check            what is installed, found and reachable (first run)
    delilah actions [--json] everything she can do, what each needs, and
                             whether this PC has it (--json: docs/actions.json format)
    delilah settings         name, personality, voice, brain (see brainconf.py)
    delilah set name NAME    also: set personality / voice / private
    delilah brain [list|use NAME|add ...|test]   what she thinks with
    delilah live [...]       the live (OpenAI realtime) brain's own settings
    delilah voice [forget|me|everyone]   the voice print
    delilah skills [show NAME|rm NAME]   her step-by-step recipes (skills.py)
    delilah history [DAYS|forget]        what was said lately (history.py)
    delilah pair [--send] [--device NAME] pair a phone (webserver.py)
    delilah devices [forget ID]          the paired phones
    delilah web              the web server: addresses, fingerprint, running?
    delilah web serve        only the web server, without the microphone (testing)
    delilah update [--check] [--yes]     pull the new version, test it, restart; rolls back
                             if she doesn't come back healthy (ops.py)
    delilah backup [--to DIR] [--with-keys]   her settings and data as a dated .tar.gz
    delilah restore ARCHIVE  put a backup back (keeps a copy of what it replaces)
    delilah selftest         the daily check: running, mic, brain, models, disk

How it works:
  1. parec streams the mic as 10 ms frames. Two things can wake her:
     - her name: whenever someone starts talking, a small quick Whisper
       reads the first ~1.5 s and looks for "hey <name>". If it isn't
       there the audio is dropped and nothing more happens.
     - a double clap: two sudden, bright, short bursts 0.12-0.7 s apart.
  2. She records until you stop talking and the bigger Whisper turns it
     into text. "Hey <name>, open Steam" in one breath works; so does
     "hey <name>", wait for the blip, then the command.
     Nothing is saved to disk. With a cloud brain (openai, live) what
     she heard goes to that service; the local brain keeps it on the PC.
  3. commands.py matches the text against known commands. Only if nothing
     matches is the brain (llm.py) asked to pick one of the same
     commands. Neither path can run anything that isn't in commands.py.
"""

import sys

if __name__ == "__main__" and sys.argv[1:2] in (["update"], ["backup"], ["restore"], ["selftest"]):
    # The safety nets (ops.py) start before the heavy imports below, so
    # `delilah update` / `backup` still work when one of those modules is broken.
    import ops
    sys.exit(ops.cli(sys.argv[1:]))

import collections
import difflib
import os
import re
import signal
import subprocess
import threading
import time

import numpy as np

import adapters
import commands
import history
import memory
import modes
from commands import status
import persona
import proactive
import realtime
import settings
import speaker
import timing
import voice
import wake as wakeword

USING_EC = False                 # set by mic_frames()
RATE = 16000
FRAME = 160                      # 10 ms
GPU_MODEL = "mobiuslabsgmbh/faster-whisper-large-v3-turbo"   # reads the command (~1.3 GB of VRAM)
WHISPER_MODEL = "small.en"       # ...or this on the CPU, if the GPU can't
# small.en on the CPU took 4.7 s to read a 2 s command while a game ran;
# turbo on an NVIDIA GPU reads one in ~0.3 s. CUDA 12 cuBLAS/cuDNN come
# from pip (nvidia-cublas-cu12, nvidia-cudnn-cu12 in .venv) and are loaded
# by gpu_libs(). DELILAH_STT_CPU=1 skips the GPU.
QUICK_MODEL = "base.en"          # checks for the name
PIDFILE = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "delilah.pid")

# --- the name ---------------------------------------------------------------
def NAMES():
    """Her name as heard (lower case, no spaces), from settings."""
    return (re.sub(r"[^a-z]", "", settings.name().lower()) or "delilah",)


NAME_MATCH = 0.72        # how close a heard word must be to NAME (0..1)
GREETINGS = r"(?:hey|hay|he|hi|okay|ok|yo)"
WAKE_LOOK = 1.5          # seconds of speech the quick check reads
WAKE_REARM = 0.3         # after a miss, wait for a pause this long
NAME_GRACE = 1.3         # after "hey <name>" alone: wait this long for the rest

# --- clap tuning (see `delilah claps`) ----------------------------------
CLAP_MIN_RMS = 0.05      # a clap frame is at least this loud (0..1)
CLAP_RISE = 6.0          # ...and this many times louder than 30 ms before
CLAP_BRIGHT = 0.35       # ...and this bright (speech and bass are well under)
CLAP_DECAY_MS = 180      # ...and mostly gone again this soon
CLAP_GAP = (0.12, 0.70)  # seconds between the two claps

# --- recording the command -------------------------------------------------
SPEECH_WAIT = 5.0        # give up if nobody speaks for this long
SPEECH_END = 0.9         # this much quiet after speech = done
SPEECH_MAX = 30.0        # a spoken prompt for Claude can run long
DICTATE_END = 2.0        # a longer message (to Claude): pauses up to this
DICTATE_MAX = 120.0      # are fine, and it can run this long
PAUSE_MUSIC = True       # pause what's playing while she records you
WAKE_SPOTTER = True      # tiny always-on "hey Delilah" model (wake.py); False =
                         # the old way only (Whisper on every bit of speech)
FOLLOW_WAIT = 10.0       # after she asks or chats: listen this long, no name needed
CONVO_IDLE = 45.0        # a conversation ends by itself after this much silence
                         # (was 180: the room kept it going; she beeps when it ends)
FOLLOW_MAX = 20          # ...at most this many times in a row
# Said while she is talking, these cut her off (no name needed).
DEAF_AFTER = 30.0         # seconds of pure digital silence = the mic is muted / broken
CUT_IN_MIN = 0.6         # seconds of your voice before it counts as cutting in
STOP_WORDS = re.compile(r"\b(stop|quiet|shut up|enough|never ?mind|cancel|hush|shush"
                        r"|thanks|thank you|got it|that'?s all|that'?ll do)\b")


EC_MIC = "delilah_ec_mic"         # echo-cancelled mic (delilah-echo-cancel.service)
EC_FILE = os.path.expanduser("~/.config/delilah/echo-cancel")   # exists = use it


def raw_mic():
    """settings "mic" (a source name from `pactl list short sources`), or
    the default source."""
    return settings.load().get("mic") or "@DEFAULT_SOURCE@"


def which_mic():
    """The echo-cancelled mic when it's switched on and running, else the raw one."""
    if os.path.exists(EC_FILE):
        have = subprocess.run(["pactl", "list", "short", "sources"],
                              capture_output=True, text=True).stdout
        if EC_MIC in have:
            return EC_MIC
        print("echo-cancelled mic not running: using the raw mic", flush=True)
    return raw_mic()


def mic_frames():
    """Yield 10 ms float32 frames from the mic, forever."""
    global USING_EC
    mic = which_mic()
    USING_EC = mic == EC_MIC
    print("mic: %s" % mic, flush=True)
    proc = subprocess.Popen(
        ["parec", "--device=" + mic, "--format=s16le", "--rate=%d" % RATE,
         "--channels=1", "--latency-msec=20", "--client-name=Delilah"],
        stdout=subprocess.PIPE)
    silent = 0                      # frames of pure digital silence in a row
    try:
        while True:
            raw = proc.stdout.read(FRAME * 2)
            if len(raw) < FRAME * 2:
                raise RuntimeError("the mic stream ended (is it unplugged?)")
            # A real mic always hisses a little; exact zeros for DEAF_AFTER
            # means muted or a broken echo-cancel module: she can't hear you,
            # so say so on the Waybar chip instead of failing silently.
            if raw.count(0) == len(raw):
                silent += 1
                if silent == int(DEAF_AFTER * 100):
                    print("mic: %d s of pure silence, can't hear" % DEAF_AFTER, flush=True)
                    status(deaf=True)
                    adapters.notify().show("%s can't hear you" % persona.NAME,
                                           "The mic is sending silence. Is it muted?",
                                           replace=False)
            elif silent:
                if silent >= int(DEAF_AFTER * 100):
                    print("mic: sound again", flush=True)
                    status(deaf=False)
                silent = 0
            yield np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768
    finally:
        proc.kill()


def measure(frame):
    """(loudness, brightness) of a frame. Brightness is the share of energy
    in the high end: ~2 for hiss, well under 0.3 for voices and music bass."""
    energy = float(np.mean(frame * frame)) + 1e-12
    bright = float(np.mean(np.diff(frame) ** 2)) / energy
    return energy ** 0.5, bright


def speech_level(floor):
    return max(floor * 3.0, 0.006)


class ClapDetector:
    """Feed it frames; feed() returns a dict when one clap has just ended."""

    def __init__(self):
        self.recent = collections.deque(maxlen=6)   # last 60 ms of loudness
        self.onset = None                           # clap being checked
        self.dead = 0                               # frames to skip

    def feed(self, frame):
        rms, bright = measure(frame)
        found = None
        if self.dead:
            self.dead -= 1
        elif self.onset:
            o = self.onset
            o["age"] += 1
            o["peak"] = max(o["peak"], rms)
            if rms < o["peak"] * 0.25:
                found = o                           # died away fast: a clap
                self.onset, self.dead = None, 3
            elif o["age"] * 10 > CLAP_DECAY_MS:
                self.onset, self.dead = None, 20    # held on: voice or music
        elif len(self.recent) == 6:
            before = max(self.recent[0], self.recent[1], self.recent[2], 1e-4)
            if (rms >= CLAP_MIN_RMS and rms / before >= CLAP_RISE
                    and bright >= CLAP_BRIGHT):
                self.onset = {"age": 0, "peak": rms, "bright": bright,
                              "rise": rms / before, "t": time.monotonic()}
        self.recent.append(rms)
        return found


class NameListener:
    """Feed it frames; feed() returns the audio so far once someone has been
    talking for WAKE_LOOK seconds (or has stopped sooner), so it can be
    checked for the name. After that it stays deaf until there's a pause."""

    def __init__(self):
        self.pre = collections.deque(maxlen=40)     # 0.4 s before speech
        self.heard = None                           # frames of this phrase
        self.run = 0                                # recent voiced frames
        self.quiet = 0                              # quiet frames in a row
        self.armed = True

    def feed(self, frame, floor, speaking=False):
        """speaking: Delilah is talking. Then there is no waiting for a
        pause (her own voice may be in the mic non-stop): checks run back
        to back, overlapping a little, so "stop" or her name gets through."""
        voiced = measure(frame)[0] > speech_level(floor)
        self.quiet = 0 if voiced else self.quiet + 1
        if self.heard is None:
            self.pre.append(frame)
            if not self.armed:
                self.armed = self.quiet * 0.01 >= WAKE_REARM or speaking
                self.run = 0
                if not self.armed:
                    return None
            self.run = self.run + 1 if voiced else max(0, self.run - 1)
            if self.run >= 8:
                self.heard, self.run = list(self.pre), 0
            return None
        self.heard.append(frame)
        spoken = (len(self.heard) - len(self.pre)) * 0.01
        # (while she talks the look is shorter: "stop" should land fast)
        if spoken >= (1.0 if speaking else WAKE_LOOK) or self.quiet >= 40:
            audio, ended = np.concatenate(self.heard), self.quiet >= 40
            tail = self.heard[-40:] if speaking else []
            self.heard, self.armed = None, ended or speaking
            self.pre.clear()
            self.pre.extend(tail)
            return audio, ended
        return None


def after_name(text):
    """If text has "hey <name>" in it, return what came after (maybe "").
    Otherwise None. The name is matched loosely: Whisper may write Delila,
    Dalilah, the Lila..."""
    words = r"(\w+)(?:\W+(\w+))?"
    for m in re.finditer(r"\b" + GREETINGS + r"\W+" + words, text, re.I):
        one = m[1].lower()
        two = one + (m[2] or "").lower()
        for heard, end in ((one, m.end(1)), (two, m.end())):
            if is_name(heard):
                return text[end:].strip(" ,.!?-")
    return None


def is_name(word):
    """Which of the names this heard word is (loosely), or None."""
    word = word.lower()
    best = max(NAMES(), key=lambda n: difflib.SequenceMatcher(None, word, n).ratio())
    # short names need a closer match ("Kit" is not "kid")
    need = NAME_MATCH if len(best) >= 6 else 0.8
    return best if difflib.SequenceMatcher(None, word, best).ratio() >= need else None


def named(text):
    """Her name (as in NAMES()) if it was said in the first few words, else None."""
    words = re.findall(r"[\w']+", text or "")
    for i, w in enumerate(words[:6]):
        for heard in (w, w + (words[i + 1] if i + 1 < len(words) else "")):
            who = is_name(heard)
            if who:
                return who
    return None


def drop_name(text):
    """"Delilah, read that" / "It's Delilah." -> "read that" / "". For when
    the name was heard without a clear "hey" in front."""
    words = list(re.finditer(r"[\w']+", text))
    for i, word in enumerate(words):
        if not is_name(word[0]):
            continue
        before = text[:word.start()]
        if i <= 2 and all(w[0].lower() in FILLER for w in words[:i]):
            return text[word.end():].strip(" ,.!?-")       # "Okay Delilah, read that"
        # anywhere else ("Thank you, Delilah"): just leave the name out
        return (before.rstrip(" ,") + " " + text[word.end():].lstrip(" ,")).strip(" ,-")
    return text


FILLER = {"hey", "hi", "ok", "okay", "so", "um", "uh", "yo", "alright", "and", "oh", "well"}


def record_command(frames, floor, spoke=False, end=SPEECH_END,
                   longest=SPEECH_MAX, wait=SPEECH_WAIT):
    """Collect frames until the speaker stops. Returns audio or None."""
    loud = speech_level(floor)
    kept, voiced, quiet = [], 0, 0.0
    for frame in frames:
        if STOP_NOW.is_set():
            return None
        kept.append(frame)
        rms, _ = measure(frame)
        if rms > loud:
            voiced += 1
            quiet = 0.0
            if voiced >= 8:
                spoke = True
        else:
            quiet += 0.01
            if not spoke:
                voiced = max(0, voiced - 1)
        elapsed = len(kept) * 0.01
        if spoke and quiet >= end:
            break
        if not spoke and elapsed > wait:
            return None
        if elapsed > longest:
            break
    return np.concatenate(kept)


EARS_SOCK = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "delilah-ears.sock")
EARS_MAX = RATE * 2 * 30             # 30 s of 16-bit audio at most


def serve_ears(ears):
    """Her ears for other local programs (a push-to-talk tool, say; the
    phone app goes through webserver.py, which shares Ears directly): a
    unix socket only this user can open (mode 600, in XDG_RUNTIME_DIR). The
    client sends 16 kHz mono 16-bit audio and closes its side; it gets back
    what was heard, as UTF-8 text. Only the loaded Whisper model is shared,
    nothing is done with the words here: the client sends them on to
    chat.py if it wants them acted on."""
    import socket

    def handle(conn):
        with conn:
            conn.settimeout(20)
            data = b""
            while len(data) <= EARS_MAX:
                piece = conn.recv(65536)
                if not piece:
                    break
                data += piece
            if not data or len(data) > EARS_MAX:
                return
            audio = np.frombuffer(data[:len(data) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768
            t = time.monotonic()
            text = ears.hear(audio)
            print("ears socket: heard %r (%.1fs of audio, %.1fs to read)"
                  % (text, len(audio) / RATE, time.monotonic() - t), flush=True)
            conn.sendall(text.encode())

    def run():
        try:
            os.unlink(EARS_SOCK)
        except OSError:
            pass
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)
        try:
            srv.bind(EARS_SOCK)
        finally:
            os.umask(old)
        srv.listen(2)
        while True:
            conn, _ = srv.accept()
            threading.Thread(target=handle, args=(conn,), daemon=True).start()
    threading.Thread(target=run, daemon=True).start()


def gpu_libs():
    """Load the pip CUDA 12 libraries so CTranslate2 finds them (the system
    has CUDA 13). False if they aren't there."""
    import ctypes
    import glob
    base = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".venv", "lib")
    found = False
    for pat in ("cublas/lib/libcublasLt.so.12", "cublas/lib/libcublas.so.12",
                "cudnn/lib/libcudnn*.so.9"):
        for f in sorted(glob.glob(os.path.join(base, "python*", "site-packages", "nvidia", pat))):
            ctypes.CDLL(f, mode=ctypes.RTLD_GLOBAL)
            found = True
    return found


class Ears:
    """Whisper, loaded once: a quick one for the name (CPU), a better one
    for the command (GPU, or the CPU one if the GPU fails)."""

    def __init__(self):
        from faster_whisper import WhisperModel
        self.model, self.cpu, self.where = None, None, "cpu"
        if os.environ.get("DELILAH_STT_CPU") != "1":
            try:
                gpu_libs()
                self.model = WhisperModel(GPU_MODEL, device="cuda", compute_type="int8_float16")
                self.model.transcribe(np.zeros(RATE, dtype=np.float32), language="en")
                self.where = "gpu"
            except Exception as e:
                print("Whisper on the GPU failed (%s): small.en on the CPU" % e, flush=True)
                self.model = None
        if self.model is None:
            self.model = self.cpu_model()
        self.quick = WhisperModel(QUICK_MODEL, device="cpu",
                                  compute_type="int8", cpu_threads=4)
        # Names it should spell the way commands.py expects.
        # (Not "Hey Delilah": given the phrase as a prompt, Whisper tends
        # to leave it out of what it writes. A hot word doesn't do that.)
        self.hint = ", ".join(commands.vocabulary()) + "."

    def glance(self, audio):
        segments, _ = self.quick.transcribe(
            audio, language="en", beam_size=1, vad_filter=True,
            hotwords=persona.NAME, condition_on_previous_text=False)
        return " ".join(s.text.strip() for s in segments
                        if s.no_speech_prob < 0.5).strip()

    def cpu_model(self):
        if self.cpu is None:
            from faster_whisper import WhisperModel
            self.cpu = WhisperModel(WHISPER_MODEL, device="cpu",
                                    compute_type="int8", cpu_threads=8)
        return self.cpu

    def hear(self, audio):
        try:
            return self._hear(self.model, audio)
        except Exception as e:              # the GPU went away (driver crash, out of memory)
            if self.where != "gpu":
                raise
            print("Whisper on the GPU failed (%r): small.en on the CPU from now on" % e, flush=True)
            self.model, self.where = self.cpu_model(), "cpu"
            return self._hear(self.model, audio)

    def _hear(self, model, audio):
        segments, _ = model.transcribe(
            audio, language="en", beam_size=3, vad_filter=True,
            hotwords=persona.NAME, initial_prompt=self.hint,   # (not "Claude": it turned "close Steam" into "Claude Steam")
            condition_on_previous_text=False)
        # list() inside the try: segments are decoded lazily
        segments = list(segments)
        return commands.fix_words(" ".join(s.text.strip() for s in segments
                                           if s.no_speech_prob < 0.6).strip())


# Sentences for learning a voice: the kind of thing you'd really say to her,
# with varied sounds. She says "Say:" and the sentence; you repeat it.
# Each round is said a different way, because a voice print made only from
# careful reading doesn't match how you actually talk to her.
ENROLL_ROUNDS = [
    ("First, in your normal voice.", [
        "Hey {name}, what's the weather like today?",
        "Open Steam on my right monitor and close Discord.",
        "Search YouTube for some music to study to.",
        "What homework do I have due this week?"]),
    ("Now quieter, like it's late and people are asleep.", [
        "Hey {name}, turn the lights off and lock the PC.",
        "Set a timer for fifteen minutes, then remind me.",
        "What's on my calendar for tomorrow morning?"]),
    ("Now fast and casual, like you're talking to a friend.", [
        "Hey {name}, find me something good to play tonight.",
        "I had a long day and honestly I'm pretty tired.",
        "Okay that's cool, what else do you think I should try?",
        "No not that one, I meant the other one from before."]),
    ("Last ones. Lean back from the mic a little.", [
        "Hey {name}, tell Claude to check the log again.",
        "Move Discord to the left and put YouTube on the right.",
        "Remember that I have a dentist appointment on Friday."]),
]
# A second set, used on every other "train my voice more": new words, the
# way commands and texts are really said, and from where the user really sits.
ENROLL_ROUNDS_B = [
    ("First, your normal voice, the way you'd ask me for something.", [
        "Hey {name}, text Sam and ask her what she's doing.",
        "Hey {name}, tell Alex I'll be on in ten minutes.",
        "What's the weather going to be like this weekend?",
        "Yeah, go ahead and send that one to her now."]),
    ("Now like you're in the middle of a game and not really looking.", [
        "Hey {name}, turn the volume down a little bit.",
        "No, don't send that, change it to something shorter.",
        "Hold on, give me a second, I'm almost done here.",
        "Okay, that works, thanks, that's all I needed."]),
    ("Now sit how you normally sit, and talk a bit louder, like over music.", [
        "Hey {name}, what time is it and what's on my calendar?",
        "Put Discord on the right monitor and open Firefox.",
        "Did my download finish yet, or is it still going?"]),
    ("Last ones. Tired and mumbly, like it's two in the morning.", [
        "Hey {name}, turn off the lights, I'm going to bed.",
        "Remind me about that homework tomorrow morning.",
        "Yeah, send it. Okay, good night, that's all."]),
]
ENROLL_NEED = 8                 # usable sentences for a voice print
OTHER_LINES = [                 # read by the person she should NOT take for you
    "Hey {name}, what's the weather like today?",
    "Open Steam on my right monitor and close Discord.",
    "I had a long day and honestly I'm pretty tired.",
    "Okay that's cool, what else do you think I should try?",
    "No not that one, I meant the other one from before.",
    "What's on my calendar for tomorrow morning?",
    "Hey {name}, find me something good to play tonight.",
    "Search YouTube for some music to study to."]
OTHER_NEED = 5
ANSWER_FLOOR = 0.30             # below this an answer is not taken either


def whose(audio, what):
    """Is this the enrolled voice? True/False, or None if she can't tell or
    listens to everyone. Logged either way, so the bar can be tuned."""
    if speaker.enrolled() is None:
        return None
    ok, score, seconds = speaker.score(audio, follow=(what == "follow-up"),
                                       answering=bool(commands.PENDING))
    judged = "you" if ok else "can't tell" if ok is None else "NOT you"
    if ok is False:                         # someone else is at the PC
        commands.hide_texts("another voice")
    if ok is not None and speaker.other:    # the closest taught other voice
        judged += " (%s %.2f)" % speaker.other
    print("   voice (%s): %.2f over %.1fs of speech -> %s%s"
          % (what, score, seconds, judged,
             "" if speaker.only_me() else " (listening to everyone)"),
          flush=True)
    return ok if speaker.only_me() else None


def enroll(frames, floor, other=None):
    """Learn the user's voice: a few sentences in each of several styles.
    Adds to what she already knows of it. other: a name ("roommate"): learn
    THAT person's voice instead, as one that is not the user."""
    def say(text):
        talk = threading.Thread(target=voice.speak, args=(text,), daemon=True)
        talk.start()
        while talk.is_alive():              # keep the mic drained meanwhile
            next(frames)
        for _ in range(40):                 # ...and 0.4 s for the room
            next(frames)

    voice.fresh()
    if other:
        if speaker.enrolled() is None:
            say("I don't know your own voice yet. Say learn my voice first.")
            return
        say("Okay. Your %s talks now, not you. I'll say a sentence, they "
            "say it back in their normal voice. About a minute." % other)
        prints = []
        for line in OTHER_LINES:
            line = line.replace("{name}", persona.NAME)
            say("Say: " + line)
            commands.pulse()
            audio = record_command(frames, floor, wait=8.0, end=1.1)
            v, seconds = (None, 0.0) if audio is None else speaker.embed(audio)
            mine = float(v @ speaker.enrolled()[0]) if v is not None else 0.0
            print("   other voice %r: %.1fs of speech, %.2f like the user"
                  % (line, seconds, mine), flush=True)
            if v is not None and seconds >= 1.2:
                prints.append(v)
        if len(prints) < OTHER_NEED:
            say("I didn't hear enough of them. Try again when it's quieter.")
            return
        alike = speaker.save_other(other, prints)
        print("   learned the %s's voice from %d sentences: %.2f like the "
              "user's" % (other, len(prints), alike), flush=True)
        say("Got it. I know your %s's voice now, and I won't take it for "
            "yours." % other)
        return
    more = speaker.enrolled() is not None
    say(("Okay, let's train your voice some more. " if more else
         "Okay, let's learn your voice. ")
        + "I'll say a sentence, you say it back. About two minutes.")
    prints, misses = [], 0
    known = len(speaker.enrolled()[1]) if more else 0
    rounds = ENROLL_ROUNDS_B if more and (known // 14) % 2 == 1 else ENROLL_ROUNDS
    for style, lines in rounds:
        say(style)
        for line in lines:
            line = line.replace("{name}", persona.NAME)
            say("Say: " + line)
            commands.pulse()
            audio = record_command(frames, floor, wait=8.0, end=1.1)
            v, seconds = (None, 0.0) if audio is None else speaker.embed(audio)
            print("   enroll %r: %.1fs of speech" % (line, seconds), flush=True)
            if v is None or seconds < 1.2:
                misses += 1
                if misses <= 4:
                    say("Didn't get that one. Moving on.")
                continue
            prints.append(v)
        if misses > 4:
            break
    if len(prints) < ENROLL_NEED:
        say("I didn't hear enough to learn from. Say learn my voice to try "
            "again." + (" I still know your voice from before." if more else ""))
        return
    worst, bar = speaker.save(prints)
    speaker.everyone(False)
    total = len(speaker.enrolled()[1])
    print("   enrolled %d new sentences (%d in all): own worst match %.2f, "
          "bar %.2f" % (len(prints), total, worst, bar), flush=True)
    say("Got it. That's %d sentences I know you by now. I'll keep learning "
        "as we talk." % total)


STOP_NOW = threading.Event()


def stop_now():
    """The stop button: whoever is talking or listening stops, now. (Runs in
    the signal handler: only sets flags and kills playback; the rest happens
    in the main loop.)"""
    STOP_NOW.set()
    realtime.STOP.set()
    voice.stop()
    voice._muted_until = time.monotonic() + 20     # a reply still being thought up stays unsaid
    s = realtime.CURRENT[0]
    if s:
        threading.Thread(target=s.cancel, daemon=True).start()


def service_running():
    """Is `delilah.py run` alive with the pid in the pid file?"""
    try:
        pid = int(open(PIDFILE).read())
        with open("/proc/%d/cmdline" % pid, "rb") as f:
            argv = f.read().split(b"\0")
    except (OSError, ValueError):
        return False
    return any(a.endswith(b"delilah.py") for a in argv) and b"run" in argv


def signal_service(sig):
    """`delilah listen` / `delilah stop`: signal the running service. The pid
    file outlives a stopped or crashed service, and its number may belong to
    another program by now (SIGUSR1/2 would end it), so the pid is only
    signalled while it is still `delilah.py run`."""
    try:
        pid = int(open(PIDFILE).read())
        with open("/proc/%d/cmdline" % pid, "rb") as f:
            argv = f.read().split(b"\0")
    except (OSError, ValueError):
        argv, pid = [], 0
    if not any(a.endswith(b"delilah.py") for a in argv) or b"run" not in argv:
        print("%s isn't running (systemctl --user start delilah)" % settings.name())
        sys.exit(1)
    os.kill(pid, sig)


def run():
    with open(PIDFILE, "w") as f:
        f.write(str(os.getpid()))
    wake = threading.Event()
    signal.signal(signal.SIGUSR1, lambda *_: wake.set())
    signal.signal(signal.SIGUSR2, lambda *_: stop_now())   # the Waybar stop button

    print("loading Whisper (%s on the GPU, else %s; + %s)..."
          % (GPU_MODEL.split("/")[-1], WHISPER_MODEL, QUICK_MODEL), flush=True)
    commands.SERVICE[0] = True
    commands.HEARD.append(history.heard)    # what was said, kept a while (history.py)

    def speaking_feed():
        """Tell the HUD exactly when her voice starts and stops playing."""
        was = None
        while True:
            now = voice.speaking() or voice.also_speaking[0]()
            if now != was:
                status(speaking=now, speaking_at=time.time())
                was = now
            time.sleep(0.08)
    threading.Thread(target=speaking_feed, daemon=True).start()
    ears = Ears()
    serve_ears(ears)
    voice.load()
    import webserver
    webserver.start(ears)           # the phone app + the settings page (HTTPS)
    commands.VOICE.stream = True    # model replies are spoken as they come
    proactive.start()               # heads-ups: calendar, downloads, Claude
    persona.refresh()
    name_test = [0.0, 0]                    # [until when, times heard]
    if os.path.exists(settings.path("name-test")):     # just renamed
        os.remove(settings.path("name-test"))
        name_test[0] = time.monotonic() + 30
        commands.notify(persona.small_talk("name test"))
    brain = settings.brain()
    print('listening for "hey %s" or a double clap; brain: %s (%s)'
          % (persona.NAME, brain["name"], brain.get("model")), flush=True)
    status("idle")

    def act(text, follow=False, timed=None):
        """Handle what was said, in a thread. timed: when your speech ended
        and how long reading it took, for timing.py."""
        def run():
            t0, before = time.monotonic(), voice.SOUND_AT[0]
            commands.handle(text, False, follow, session=commands.VOICE)
            if timed is None:
                return
            first = voice.SOUND_AT[0] if voice.SOUND_AT[0] > before else None
            try:
                timing.record(heard=" ".join(text.split()[:6]), follow=follow,
                              brain=settings.brain()["name"], audio_s=timed["audio_s"],
                              read_s=timed["read_s"],
                              think_s=(first - t0) if first else None,
                              total_s=(first - timed["ended"]) if first else None)
            except OSError as e:
                print("timing: %r" % e, flush=True)
        threading.Thread(target=run, daemon=True).start()

    def hushed():
        """She was told to stop: that ends the conversation too. No more
        listening for a reply, no pending offer, no staying on the big
        model."""
        commands.FOLLOW_UP.clear()
        commands.FOLLOW_SOFT.clear()
        commands.CLAUDE_ONLY.clear()
        commands.PENDING.clear()
        commands.DEEP_UNTIL[0] = 0.0
        commands.CONVO.clear()
        commands.DONE.set()                 # no goodbye: quiet, then the beep

    def live(audio, frames, floor):
        """Live mode on (and under today's cap): the conversation goes to
        OpenAI's voice model. False = not used (off, offline): go on locally."""
        if not realtime.usable():
            return False
        # with the echo-cancelled mic her own voice is taken out, so talking
        # over her works on the speakers like it does on headphones
        on_speakers = ("bluez" not in adapters.media().default_output()
                       and not USING_EC)
        status("live", persona.NAME)
        held = commands.hold_music() if PAUSE_MUSIC else False
        me = sys.modules[__name__]
        me.ears = ears                          # realtime reads helpers off this module
        try:
            used = realtime.converse(audio, frames, floor, me, on_speakers)
        except Exception as e:
            print("live: failed: %r" % e, flush=True)
            used = False
        finally:
            commands.release_music(held)
        if STOP_NOW.is_set() and realtime.STOP.is_set():
            STOP_NOW.clear()                    # the button ended it: one beep, not two
        if used:
            commands.DONE.set()                 # the "done listening" beep
        return used


    def fresh():
        """New detectors after she has been busy with something else."""
        if spotter:
            spotter.reset()
        recent.clear()
        return ClapDetector(), NameListener()

    def ask(follow=False, quiet=False):
        """Record a command and act on it. Normally with a blip first; as a
        follow-up (she just asked or answered something) only the lights
        pulse. quiet: still in the conversation but nothing new was said;
        she just keeps an ear open (no pulse, music left alone). Returns
        "acted", "not you" or None (nothing was said)."""
        if not follow:
            commands.CLAUDE_ONLY.clear()    # her name was said: all hers again
        if quiet:
            pass
        elif follow:
            commands.pulse()
        else:
            commands.notify("Listening…", "", cue=True)
        held = commands.hold_music() if PAUSE_MUSIC and not quiet else False
        try:
            audio = record_command(frames, floor,
                                   wait=FOLLOW_WAIT if follow else SPEECH_WAIT)
        finally:
            commands.release_music(held)
        if audio is None:
            if not follow:
                commands.notify("I didn't hear anything")
            return
        # no name was said, so the voice is all there is to go on: someone
        # else (or the TV) talking after her reply is not for her
        text = None
        if follow and whose(audio, "follow-up") is False:
            # She is waiting on an answer to something she asked ("Send
            # it?"). The voice check fails the user too often here: a couple
            # of words, the room, her own voice still in the speakers (their
            # real "send it" scored 0.35-0.58). So the words decide: a clear
            # answer is taken unless the voice is plainly someone else's or
            # a voice she was taught is not theirs. Anything else is ignored.
            s = speaker.last[1] if speaker.last else 0.0
            taught = speaker.other and speaker.other[1] > s - speaker.MARGIN
            answer = commands.PENDING and s >= ANSWER_FLOOR and not taught
            if not answer and len(audio) > RATE * 5:
                return "not you"
            text = ears.hear(audio)
            # "stop", "that's enough", "thanks": obeyed whoever says it (a
            # few quick words score badly, and a wrong stop costs nothing)
            if commands.is_stop(after_name(text) or drop_name(text)):
                print("   taken anyway: told to stop", flush=True)
            elif not answer:
                return "not you"
            elif not commands.is_answer(text):
                print("   (said %r: not an answer to her question, ignored)"
                      % text, flush=True)
                return "not you"
            print("   taken anyway: a clear answer to her question", flush=True)
        t = time.monotonic()
        ended = t                                   # your speech just ended (timing.py)
        text = ears.hear(audio) if text is None else text
        timed = {"ended": ended, "audio_s": len(audio) / RATE, "read_s": time.monotonic() - t}
        print("heard %r (%.1fs of audio, %.1fs to read%s)"
              % (text, len(audio) / RATE, time.monotonic() - t,
                 ", follow-up" if follow else ""), flush=True)
        if follow and commands.CLAUDE_ONLY.is_set():
            if (named(text) is None and not commands.is_stop(text)
                    and not commands.about_claude(text)):
                # talking to Claude (dictating a reply), not to her
                print("   (for Claude, not her: ignored; listening ends)", flush=True)
                commands.CLAUDE_ONLY.clear()
                commands.FOLLOW_UP.clear()
                commands.CONVO.clear()
                commands.DONE.set()
                return "acted"
            commands.CLAUDE_ONLY.clear()
        # her name said again here is not part of the command
        rest = after_name(text)
        text = rest if rest is not None else drop_name(text)
        if text:
            act(text, follow, timed)
            return "acted"
        elif not follow:
            commands.notify("I didn't catch that")

    claps, names = ClapDetector(), NameListener()
    try:
        spotter = wakeword.Wake() if WAKE_SPOTTER else None
    except Exception as e:                  # no model: the old way still works
        print("wake-word spotter unavailable (%r)" % e, flush=True)
        spotter = None
    try:
        stopper = (wakeword.Wake(wakeword.STOP_PHRASES, wakeword.STOP_BOOST,
                                 wakeword.STOP_THRESHOLD, "stop")
                   if WAKE_SPOTTER else None)
    except Exception as e:
        print("stop spotter unavailable (%r)" % e, flush=True)
        stopper = None
    was_speaking, on_speakers, checked = False, True, 0.0
    recent = collections.deque(maxlen=250)  # the last 2.5 s, for the spotter
    frames = mic_frames()
    floor, last_clap, follow_ups, strangers = 0.002, 0.0, 0, 0
    still_listening, talk_until = False, 0.0
    done_at = 0.0
    for frame in frames:
        recent.append(frame)
        rms, _ = measure(frame)
        if name_test[0] and time.monotonic() > name_test[0]:
            heard, name_test[:] = name_test[1], [0.0, 0]
            commands.notify("Name test: heard it %d time%s" % (heard, "" if heard == 1 else "s"),
                            say=("I caught it %d time%s. " % (heard, "" if heard == 1 else "s"))
                            + ("Sounds good." if heard >= 3 else
                               "That's not many. A name with more syllables might work better."))
        if rms < floor * 4:
            floor += (rms - floor) * 0.01           # slow background level

        # "stop", the fast way: a keyword spotter on while she talks (not
        # when she is on speakers, where her own voice would trip it)
        talking = voice.speaking()
        if talking and stopper:
            if not was_speaking:
                stopper.reset()
                if time.monotonic() - checked > 10:
                    checked = time.monotonic()
                    on_speakers = "bluez" not in adapters.media().default_output() \
                        and not USING_EC
            if not on_speakers and stopper.feed(frame):
                print("stopped talking (spotter)", flush=True)
                voice.stop()
                hushed()
        was_speaking = talking

        if STOP_NOW.is_set():                       # the stop button
            STOP_NOW.clear()
            print("stopped by the button", flush=True)
            hushed()
            still_listening = False
            claps, names = fresh()
            continue

        if commands.FOLLOW_UP.is_set():             # she asked / is chatting
            commands.FOLLOW_UP.clear()
            soft = commands.FOLLOW_SOFT.is_set()    # ...or just staying near
            commands.FOLLOW_SOFT.clear()
            if voice.muted():                       # you told her to stop:
                continue                            # the conversation is over
            if soft and commands.music_playing():
                continue
            # A conversation lasts until you end it ("stop", "bye", "that's
            # all") or nobody has said anything to her for CONVO_IDLE.
            talk_until = time.monotonic() + CONVO_IDLE
            if ask(follow=True) != "acted":
                still_listening = True      # silence or someone else: wait on
            claps, names = fresh()
            continue

        if still_listening:
            still_listening = False
            if (time.monotonic() < talk_until and not voice.muted()
                    and not voice.speaking() and commands.convo()):
                if ask(follow=True, quiet=True) != "acted":
                    still_listening = True
                claps, names = fresh()
                continue
            if not voice.speaking() and not voice.muted():
                commands.DONE.set()         # nobody spoke to her: she lets go
                commands.CONVO.clear()

        # The conversation is over (time ran out, "bye", "stop"): one beep
        # says she is no longer listening without her name.
        if commands.DONE.is_set() and not done_at:
            done_at = time.monotonic() + 0.5        # let her last line start
        if (commands.DONE.is_set() and not voice.speaking()
                and time.monotonic() > done_at):
            commands.DONE.clear()
            done_at = 0.0
            if not commands.FOLLOW_UP.is_set():
                commands.CLAUDE_ONLY.clear()
                print("done listening (beep)", flush=True)
                threading.Thread(target=voice.beep, daemon=True).start()
                memory.later()                  # keep anything worth keeping
                status("idle")
                claps, names = fresh()

        if commands.ENROLL.is_set():                # "learn my voice"
            commands.ENROLL.clear()
            who, commands.ENROLL_OTHER[0] = commands.ENROLL_OTHER[0], None
            enroll(frames, floor, who)
            claps, names = fresh()
            continue

        if not commands.DICTATION.empty():          # "message Claude" -> talk
            deliver = commands.DICTATION.get()
            commands.notify("Listening…", "Message for Claude", cue=True)
            held = commands.hold_music() if PAUSE_MUSIC else False
            try:
                audio = record_command(frames, floor, end=DICTATE_END,
                                       longest=DICTATE_MAX)
            finally:
                commands.release_music(held)
            text = ears.hear(audio) if audio is not None else ""
            print("dictated %r" % text, flush=True)
            if text:
                threading.Thread(target=deliver, args=(text,),
                                 daemon=True).start()
            else:
                commands.notify("I didn't hear a message")
            claps, names = fresh()
            continue

        clap = claps.feed(frame)
        clapped = wake.is_set()
        if clap:
            gap = clap["t"] - last_clap
            if CLAP_GAP[0] <= gap <= CLAP_GAP[1]:
                clapped, last_clap = True, 0.0
            else:
                last_clap = clap["t"]
        if clapped:
            wake.clear()
            print("woken by a clap", flush=True)
            voice.stop()                            # a clap also shuts her up
            follow_ups = 0
            persona.refresh()
            status("listening")
            if realtime.usable():
                commands.notify("Listening…", "", cue=True)
                said = record_command(frames, floor)
                if said is not None and whose(said, "wake") is not False:
                    live(said, frames, floor)
                claps, names = fresh()
                continue
            ask()
            claps, names = fresh()
            continue

        spotted = spotter is not None and spotter.feed(frame)
        start = names.feed(frame, floor, voice.speaking())
        if spotted:                                 # the cheap, fast way
            audio, ended, glance = np.concatenate(recent), False, None
            if voice.speaking():
                voice.stop()
            names = NameListener()
            names.armed = False                     # deaf until a pause
            print("woken by name (spotter: %s)" % spotted, flush=True)
        else:
            if start is None:
                continue
            audio, ended = start
            # Whisper on this speech, to look for the name: the old way,
            # kept as a net under the spotter. Skipped for voices that
            # aren't yours (TV, other people), which is most of the cost.
            if (spotter and not voice.speaking() and speaker.only_me()
                    and speaker.score(audio)[0] is False):
                continue
            glance = ears.glance(audio)
            woke = after_name(glance) is not None
            if voice.speaking() and (woke or (
                    len(glance.split()) <= 6
                    and STOP_WORDS.search(glance.lower()))):
                print("stopped talking (%r)" % glance, flush=True)
                voice.stop()                        # barge in
                if not woke:
                    hushed()
            elif (voice.speaking() and not woke and len(audio) >= RATE * CUT_IN_MIN
                    and modes.current() != "gaming" and speaker.only_me()
                    and whose(audio, "cut in") is True):
                # Your voice while she talks: she stops and listens, like a
                # person would. Only yours (the voice print), never the
                # game, friends on a call or someone else in the room; off
                # in gaming mode, where you talk to friends all the time.
                print("cut in by your voice (%r)" % glance, flush=True)
                voice.stop()
                status("listening")
                full = audio if ended else np.concatenate([audio, record_command(frames, floor, spoke=True)])
                t = time.monotonic()
                text = ears.hear(full)
                timed = {"ended": t, "audio_s": len(full) / RATE, "read_s": time.monotonic() - t}
                print("heard %r (cut in, %.1fs of audio)" % (text, len(full) / RATE), flush=True)
                rest = after_name(text)
                text = rest if rest is not None else drop_name(text)
                if text:
                    act(text, True, timed)
                claps, names = fresh()
                continue
            if not woke:
                continue
            print("woken by name (%r)" % glance, flush=True)
        follow_ups = 0
        commands.pulse()                            # lights: "I heard you"
        if not ended:                               # still talking: get it all
            held = commands.hold_music() if PAUSE_MUSIC else False
            try:
                more = record_command(frames, floor, spoke=True)
            finally:
                commands.release_music(held)
            audio = np.concatenate([audio, more])
        elif glance is not None and not (after_name(glance) or "").strip():
            # "Hey Delilah," then a breath: the name alone ended the clip.
            # Give it a moment (no blip, no greeting) for the rest, so
            # "hey Delilah ... text Sam" works as one request.
            held = commands.hold_music() if PAUSE_MUSIC else False
            try:
                more = record_command(frames, floor, wait=NAME_GRACE)
            finally:
                commands.release_music(held)
            if more is not None:
                audio = np.concatenate([audio, more])
                glance = None                       # read it again, with the rest
        if whose(audio, "wake") is False:           # her name, someone else
            claps, names = fresh()
            continue
        # Who was called? The quick read decides (and confirms the name was
        # really said before a paid live session opens); the spotter's label
        # is the fallback.
        spot_only = glance is None                  # only the spotter heard a name
        if glance is None and realtime.usable():
            glance = ears.glance(audio)
        persona.refresh()
        status("listening")
        if name_test[0]:                            # just renamed: count, don't act
            heard_name = bool(named(glance or "") or spotted)
            name_test[1] += heard_name
            print("   name test: %s (%d so far)" % ("heard" if heard_name else "no", name_test[1]),
                  flush=True)
            if heard_name:
                threading.Thread(target=voice.beep, daemon=True).start()
            claps, names = fresh()
            continue
        if named(glance or "") and realtime.usable() and not (after_name(glance) or drop_name(glance)).strip(" .,!?"):
            # just her name, then quiet: the blip, and listen for the request
            # here first (a live session opened on the name alone only pays
            # for a "Hey, what's up?")
            commands.notify("Listening…", "", cue=True)
            said = record_command(frames, floor)
            if said is not None and whose(said, "follow-up") is not False:
                live(said, frames, floor)
            claps, names = fresh()
            continue
        if (named(glance or "") and live(audio, frames, floor)):    # live mode: OpenAI's voice
            claps, names = fresh()
            continue
        text = ears.hear(audio)
        rest = after_name(text)
        if rest is None:            # no clear "hey <name>" this time: drop
            rest = drop_name(text)  # the name if it's there, keep the rest
            if spot_only and rest == text:
                # the spotter fired but Whisper hears no name at all: a
                # sound-alike ("hey Dylan"), not her
                print("   spotter false alarm (%r)" % text, flush=True)
                claps, names = fresh()
                continue
        print("heard %r -> %r" % (text, rest), flush=True)
        # her name was really in it and it sounded like you: learn from it
        if speaker.last and speaker.learn(*speaker.last):
            print("   voice: learned from this one (%d picked up in use)"
                  % len(speaker.enrolled()[3]), flush=True)
        speaker.last = None
        if re.search(r"[a-z]", rest or "", re.I):
            act(rest)
        else:
            ask()
        claps, names = fresh()


def claps():
    """Tuning aid: show what each sharp sound measured, and whether two of
    them counted as a double clap."""
    print("clap, talk, tap the desk... Ctrl+C to stop")
    print("needs: loud >= %.3f, rise >= %.1f, bright >= %.2f"
          % (CLAP_MIN_RMS, CLAP_RISE, CLAP_BRIGHT))
    detector, last = ClapDetector(), 0.0
    recent = collections.deque(maxlen=6)
    for frame in mic_frames():
        rms, bright = measure(frame)
        clap = detector.feed(frame)
        if clap:
            gap = clap["t"] - last
            double = CLAP_GAP[0] <= gap <= CLAP_GAP[1]
            print("CLAP  loud %.3f  rise %5.1f  bright %.2f  %3d ms%s"
                  % (clap["peak"], clap["rise"], clap["bright"],
                     clap["age"] * 10, "   <== DOUBLE" if double else ""),
                  flush=True)
            last = 0.0 if double else clap["t"]
        elif (len(recent) == 6 and rms > 0.02
              and rms / max(recent[0], 1e-4) > 3 and not detector.onset):
            print("  (no: loud %.3f  rise %5.1f  bright %.2f)"
                  % (rms, rms / max(recent[0], 1e-4), bright), flush=True)
        recent.append(rms)


def check():
    """`delilah check`: everything she needs, ticked off. Returns 0 when the
    must-haves are there."""
    import shutil
    here = os.path.dirname(os.path.abspath(__file__))
    bad = 0

    def line(ok, what, hint="", must=True):
        nonlocal bad
        bad += (not ok) and must
        print("  %s %s%s" % ("ok " if ok else ("XX " if must else "-- "), what,
                              "" if ok or not hint else "   -> " + hint))

    print("models (scripts/fetch-models.sh):")
    line(os.path.exists(os.path.join(here, "kokoro", "kokoro-v1.0.onnx")) and
         os.path.exists(os.path.join(here, "kokoro", "voices-v1.0.bin")), "Kokoro voice")
    line(bool(__import__("glob").glob(os.path.join(here, "kws", "*", "tokens.txt"))),
         "wake-word spotter", "without it Whisper listens for the name (more CPU)", must=False)
    line(os.path.exists(os.path.join(here, "speaker", "campp.onnx")),
         "voice recognition", "without it she listens to everyone", must=False)
    print("programs:")
    for prog, need, why in (("parec", True, "the microphone (pulseaudio-utils / pipewire-pulse)"),
                            ("paplay", True, "her voice"),
                            ("pactl", True, "sound outputs"),
                            ("wpctl", False, "volume (wireplumber)"),
                            ("playerctl", False, "music control"),
                            ("notify-send", False, "notifications (libnotify)"),
                            ("hyprctl", False, "window actions (Hyprland only)"),
                            ("makoctl", False, "reading notifications + private texts (mako)"),
                            ("grim", False, "screenshots and 'look at my screen'"),
                            ("wl-copy", False, "typing (wl-clipboard)"),
                            ("fd", False, "finding files"),
                            ("kdeconnect-cli", False, "texting from your phone"),
                            ("claude", False, "Claude Code: hard questions, tasks, heads-ups")):
        line(bool(shutil.which(prog)) or (prog == "fd" and bool(shutil.which("fdfind"))),
             prog, why, must=need)
    print("microphone:")
    srcs = subprocess.run(["pactl", "list", "short", "sources"], capture_output=True,
                          text=True).stdout if shutil.which("pactl") else ""
    mic = raw_mic()
    line(mic == "@DEFAULT_SOURCE@" or mic in srcs, mic,
         'set "mic" in settings.json to one of: ' + ", ".join(
             l.split("\t")[1] for l in srcs.splitlines()
             if "\t" in l and ".monitor" not in l))
    print("brain:")
    import brainconf
    b = settings.brain()
    up = brainconf.answers(b)
    line(up, "%s (%s %s)" % (b["name"], b.get("kind"), b.get("model")),
         "is Ollama running?" if b.get("kind") == "ollama" else "check the URL and the key file")
    if up and b.get("kind") == "ollama":
        import json
        import urllib.request
        try:
            tags = json.load(urllib.request.urlopen(b["url"].rstrip("/") + "/api/tags", timeout=3))
            have = {m.get("name") for m in tags.get("models", [])}
        except Exception:
            have = set()
        want = b.get("model", "")
        line(want in have or want + ":latest" in have, "model %s pulled" % want,
             "ollama pull %s" % want)
    print("web server (docs/SERVER-API.md):")
    import webserver
    line(bool(shutil.which("openssl")), "openssl", "makes the server's certificate", must=False)
    ok, what = webserver.check_line()
    line(ok, what, "it starts with the service (delilah run)", must=False)
    print("voice print: %s" % ("learned" if speaker.enrolled() is not None else
                                'not yet: say "hey %s, learn my voice"' % settings.name()))
    print("safety nets (ops.py):")
    import ops
    for ok, what in ops.check_lines():
        line(ok, what, must=False)
    return 1 if bad else 0


def list_actions(as_json=False):
    """`delilah actions`: the action registry with what each one needs
    (commands.CAPABILITIES) and whether this device has it."""
    import json
    spec = commands.actions_spec()
    if as_json:
        print(json.dumps(spec, indent=1, ensure_ascii=False))
        return
    have, off = commands.device_caps(), commands.not_set_up()
    for a in spec["actions"]:
        flags = "".join((" asks first" if a["confirm"] else "",
                         " leaves the PC" if a["sends_off_device"] else "",
                         " (plugin)" if a.get("plugin") else ""))
        print("  %s %-18s needs %-22s%s" % ("--" if a["name"] in off else "ok",
              a["name"], ", ".join(a["needs"]) or "-", flags))
    print("this device has: %s" % ", ".join(c for c in spec["capabilities"] if c in have))
    missing = [c for c in spec["capabilities"] if c not in have]
    if missing:
        print("not here: %s" % ", ".join(missing))


def serve_web_only():
    """`delilah web serve`: the web server with her ears and voice loaded but
    no microphone, no wake word, no heads-ups. For trying the phone app or
    the settings page without the voice loop (another copy may hold the mic)."""
    import webserver
    print("loading Whisper...", flush=True)
    ears = Ears()
    voice.load()
    persona.refresh()
    webserver.start(ears)
    print("web server only (no microphone); Ctrl+C to stop", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "run"
    if mode == "run" and service_running():
        # a second copy would fight the service for the mic, the pid file and
        # the web port: plain `delilah` in a terminal prints the help instead
        print(__doc__.split("How it works")[0].rstrip())
        print("\n%s is already running (systemctl --user status delilah)." % settings.name())
        sys.exit(0 if len(sys.argv) == 1 else 1)
    if mode == "run":
        run()
    elif mode == "speed":
        timing.cli(sys.argv[2:])
    elif mode in ("record-tests", "replay"):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tests"))
        import replay
        sys.exit(replay.record(sys.argv[2:]) if mode == "record-tests" else replay.replay(sys.argv[2:]))
    elif mode in ("say", "dry") and len(sys.argv) > 2:
        commands.handle(" ".join(sys.argv[2:]), dry=(mode == "dry"))
    elif mode == "announce" and len(sys.argv) > 2:
        commands.notify(" ".join(sys.argv[2:]))
    elif mode == "claps":
        try:
            claps()
        except KeyboardInterrupt:
            pass
    elif mode == "voice":
        what = sys.argv[2] if len(sys.argv) > 2 else "status"
        if what == "forget":
            print("forgotten" if speaker.forget() else "no voice was saved")
        elif what in ("me", "everyone"):
            speaker.everyone(what == "everyone")
        saved = speaker.enrolled()
        print("no voice learned yet: say “hey %s, learn my voice”" % settings.name()
              if saved is None else
              "voice learned from %d sentences (+%d picked up in use), "
              "bar %.2f, listening to %s"
              % (len(saved[1]), len(saved[3]), saved[2],
                 "only you" if speaker.only_me() else "everyone"))
    elif mode == "live":
        realtime.cli(sys.argv[2:])
    elif mode == "brain":
        import brainconf
        brainconf.cli(sys.argv[2:])
    elif mode == "skills":
        import skills
        skills.cli(sys.argv[2:])
    elif mode == "history":
        history.cli(sys.argv[2:])
    elif mode == "settings":
        import brainconf
        brainconf.show()
    elif mode == "set":
        import brainconf
        brainconf.set_cli(sys.argv[2:])
    elif mode == "listen":
        signal_service(signal.SIGUSR1)
    elif mode == "stop":                    # a stop button (Waybar, a keybind)
        signal_service(signal.SIGUSR2)
    elif mode == "check":
        sys.exit(check())
    elif mode == "actions":
        list_actions("--json" in sys.argv[2:])
    elif mode == "pair":
        import webserver
        sys.exit(webserver.cli_pair(sys.argv[2:]))
    elif mode == "devices":
        import webserver
        sys.exit(webserver.cli_devices(sys.argv[2:]))
    elif mode == "web" and sys.argv[2:3] == ["serve"]:
        serve_web_only()
    elif mode == "web":
        import webserver
        sys.exit(webserver.cli_web(sys.argv[2:]))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
