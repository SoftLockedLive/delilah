"""Her voice: Kokoro, a local text-to-speech model, played with paplay.

The model lives in kokoro/ and is loaded on first use and kept. A short
reply takes about 0.3 s to make; long text is made and played a sentence
at a time, so it starts straight away and can be cut off.

Voices are named like af_heart, af_bella, bf_emma (a/b = American/British,
f/m = female/male). Set VOICE below.
"""

import os
import re
import subprocess
import threading
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
VOICE = "af_heart"
SPEED = 1.0          # higher is faster
VOLUME = 0.9         # 0..1, on top of the system volume
OFF = os.path.expanduser("~/.config/delilah/quiet")   # touch it to silence

_engine = None
_lock = threading.Lock()
_player = None
_stopped = False
_last_stop = 0.0
_muted_until = 0.0      # after a stop: the rest of that reply stays unsaid


def load(name=None):
    global _engine
    if _engine is None:
        from kokoro_onnx import Kokoro
        # The int8 build (scripts/fetch-models.sh --small) when it's there:
        # ~250 MB less RAM and a bit faster on the CPU; else the full one.
        small = os.path.join(HERE, "kokoro", "kokoro-v1.0.int8.onnx")
        model = small if os.path.exists(small) else os.path.join(HERE, "kokoro", "kokoro-v1.0.onnx")
        _engine = Kokoro(model, os.path.join(HERE, "kokoro", "voices-v1.0.bin"))
    return _engine


def speakable(text):
    """Turn notification text into something that reads aloud well."""
    text = text.replace("→", "to").replace("·", ",").replace("%", " percent")
    text = re.sub(r"[“”\"*_#`]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def chunks(text, name=None):
    """Yield (sample rate, 16-bit audio), one sentence at a time."""
    name = name or VOICE
    engine = load()
    for part in re.split(r"(?<=[.!?:]) +", speakable(text)):
        if re.search(r"\w", part):
            samples, rate = engine.create(
                part, voice=name, speed=SPEED,
                lang="en-gb" if name[0] == "b" else "en-us")
            samples = np.clip(samples * VOLUME, -1, 1)
            yield rate, (samples * 32767).astype(np.int16).tobytes()


def speaking():
    return _lock.locked()


def stop():
    """Cut off whatever is being said. True if something was (or had been
    cut off in the last few seconds: "hey Delilah" stops her, and a "stop"
    right after it shouldn't then be taken to mean the music)."""
    global _stopped, _last_stop, _muted_until
    recent = time.monotonic() - _last_stop < 8
    if speaking():
        _stopped = True
        _last_stop = time.monotonic()
        _muted_until = _last_stop + 20      # until the next thing you ask
        player = _player
        if player and player.poll() is None:
            player.kill()
        return True
    return recent


def cut_recently(seconds):
    """Was she cut off in the last few seconds?"""
    return time.monotonic() - _last_stop < seconds


def muted():
    """Told to stop, and nothing new has been asked since."""
    return time.monotonic() < _muted_until


def fresh():
    """A new request: whatever was stopped before no longer applies."""
    global _muted_until
    _muted_until = 0.0


BEEP_VOLUME = 0.22


def beep():
    """The "I've stopped listening" sound: two soft notes going down."""
    if os.path.exists(OFF):
        return
    rate, notes = 24000, (660.0, 440.0)
    parts = []
    for f in notes:
        t = np.arange(int(rate * 0.11)) / rate
        tone = np.sin(2 * np.pi * f * t) + 0.3 * np.sin(4 * np.pi * f * t)
        env = np.minimum(1, t / 0.008) * np.exp(-t / 0.05)   # quick in, soft out
        parts.append(tone * env)
        parts.append(np.zeros(int(rate * 0.025)))
    audio = (np.concatenate(parts) * BEEP_VOLUME * 32767).astype(np.int16).tobytes()
    try:
        subprocess.run(["paplay", "--raw", "--format=s16le", "--channels=1",
                        "--rate=%d" % rate, "--client-name=Delilah",
                        "--property=media.role=Notification"],
                       input=audio, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        pass


TICK_VOLUME = 0.10
also_speaking = [lambda: False]     # live mode: is OpenAI's voice playing?
TICK_EVERY = 1.1


def ticking(done):
    """"Working on it": a soft low tick about once a second until done is
    set. Quieter and lower than the beeps; the echo-cancelled mic removes
    it, so it can't be heard as speech."""
    rate = 24000
    t = np.arange(int(rate * 0.07)) / rate
    tick = np.sin(2 * np.pi * 520 * t) * np.exp(-t / 0.018)
    pcm = (tick * TICK_VOLUME * 32767).astype(np.int16).tobytes()
    while not done.is_set():
        if (not os.path.exists(OFF) and not muted() and not speaking()
                and not also_speaking[0]()):
            try:
                subprocess.run(["paplay", "--raw", "--format=s16le", "--channels=1",
                                "--rate=%d" % rate, "--client-name=Delilah",
                                "--property=media.role=Notification"],
                               input=pcm, timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                pass
        done.wait(TICK_EVERY)


SOUND_AT = [0.0]                # when her voice last started playing (timing.py)


def speak(text, name=None, force=False):
    """Say text out loud; returns when it has finished (or was stopped).
    force: say it even though she was just told to stop (her sign-off)."""
    global _player, _stopped
    if not text or os.path.exists(OFF) or (
            time.monotonic() < _muted_until and not force):
        return
    with _lock:
        player, _stopped = None, False
        for rate, audio in chunks(text, name):
            if _stopped:
                break
            if player is None:
                SOUND_AT[0] = time.monotonic()     # timing.py: her first sound
                _player = player = subprocess.Popen(
                    ["paplay", "--raw", "--format=s16le", "--channels=1",
                     "--rate=%d" % rate, "--client-name=Delilah",
                     "--property=media.role=Notification"],
                    stdin=subprocess.PIPE)
            try:
                player.stdin.write(audio)
            except BrokenPipeError:         # stopped mid-sentence
                break
        if player:
            try:
                player.stdin.close()
            except BrokenPipeError:
                pass
            player.wait()


class Stream:
    """Say text that is still being written: feed() it pieces as they
    arrive and each sentence is spoken as soon as it is complete; close()
    returns when she has finished. stop() cuts it off like any speech."""

    def __init__(self, name=None):
        import queue
        self.name, self.buf, self.q = name, "", queue.Queue()
        self.on = (not os.path.exists(OFF)
                   and time.monotonic() >= _muted_until)
        self.thread = threading.Thread(target=self._run, daemon=True)
        if self.on:
            self.thread.start()

    def feed(self, piece):
        self.buf += piece
        # a sentence is done at . ! ? followed by a space (more is coming)
        while True:
            m = re.search(r"[.!?][\"')\]]*\s+", self.buf)
            if not m or m.end() < 12:       # not "Dr. " / "e.g. " fragments
                if not m:
                    break
                m2 = re.search(r"[.!?][\"')\]]*\s+", self.buf[m.end():])
                if not m2:
                    break
                cut = m.end() + m2.end()
            else:
                cut = m.end()
            self.q.put(self.buf[:cut])
            self.buf = self.buf[cut:]

    def close(self):
        if self.buf.strip():
            self.q.put(self.buf)
        self.buf = ""
        self.q.put(None)
        if self.on:
            self.thread.join()

    def _run(self):
        global _player, _stopped
        with _lock:
            player, _stopped = None, False
            while True:
                sentence = self.q.get()
                if sentence is None or _stopped:
                    break
                for rate, audio in chunks(sentence, self.name):
                    if _stopped:
                        break
                    if player is None:
                        SOUND_AT[0] = time.monotonic()     # timing.py: her first sound
                        _player = player = subprocess.Popen(
                            ["paplay", "--raw", "--format=s16le",
                             "--channels=1", "--rate=%d" % rate,
                             "--client-name=Delilah",
                             "--property=media.role=Notification"],
                            stdin=subprocess.PIPE)
                    try:
                        player.stdin.write(audio)
                    except BrokenPipeError:
                        break
            if player:
                try:
                    player.stdin.close()
                except BrokenPipeError:
                    pass
                player.wait()
