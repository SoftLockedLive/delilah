"""Whose voice is it? the speaker recognition.

A small model (CAM++, trained on VoxCeleb, speaker/campp.onnx) turns a
piece of speech into a "voice print": 512 numbers that are close together
for the same person and far apart for different people. Your print is
learned once ("hey <name>, learn my voice") from a few sentences and kept
in ~/.config/delilah/voiceprint.npz. After that every wake phrase and
follow-up is scored against it; delilah.py decides what to do with the
score. Nothing leaves the PC, and no audio is kept: only the numbers.

  delilah voice          show whether a print exists and its settings
  delilah voice forget   delete it (she listens to everyone again)

She can also be taught a voice that is NOT you ("learn my roommate's
voice"): see OTHERS below.
"""

import os

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
MODEL = os.path.join(HERE, "speaker", "campp.onnx")
PRINT = os.path.expanduser("~/.config/delilah/voiceprint.npz")
RATE = 16000

# How alike (cosine, -1..1) a voice must be to count as you. Same person is
# usually 0.5-0.8, someone else under 0.3. Short clips score lower and
# wobble more, so they get an easier bar.
# (Measured on real recordings of three people with this model: the same
# person 0.78-0.91, a different one 0.40-0.56; on 1 s clips 0.65-0.89 vs
# 0.40-0.56.) THRESHOLD is the default; learning your voice saves its own,
# set from how alike your sentences were to each other.
THRESHOLD = 0.62
SHORT_EASIER = 0.02             # under SHORT seconds of actual speech
EVERYONE = os.path.expanduser("~/.config/delilah/voice-everyone")
SHORT = 1.2
TOO_SHORT = 0.45                # under this there is nothing to judge

_extractor = None
last = None                     # (print, score, seconds) of the last check
_print = None                   # (mean print, each enrolled print)
_print_at = None


def load():
    global _extractor
    if _extractor is None:
        import sherpa_onnx
        _extractor = sherpa_onnx.SpeakerEmbeddingExtractor(
            sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                model=MODEL, num_threads=2, provider="cpu"))
    return _extractor


def speech_only(audio):
    """Drop the silent parts (they blur a voice print). 20 ms frames kept
    when louder than a quarter of the clip's loud level."""
    n = len(audio) // 320
    if n < 5:
        return audio
    frames = audio[:n * 320].reshape(n, 320)
    rms = np.sqrt((frames ** 2).mean(axis=1))
    loud = np.percentile(rms, 90)
    keep = rms > max(loud * 0.25, 0.003)
    # keep a frame of context either side so words aren't chopped
    keep = keep | np.roll(keep, 1) | np.roll(keep, -1)
    return frames[keep].reshape(-1)


def embed(audio):
    """(voice print, seconds of speech it was made from), or (None, s)."""
    voiced = speech_only(np.asarray(audio, dtype=np.float32))
    seconds = len(voiced) / RATE
    if seconds < TOO_SHORT:
        return None, seconds
    ex = load()
    stream = ex.create_stream()
    stream.accept_waveform(RATE, voiced)
    stream.input_finished()
    if not ex.is_ready(stream):
        return None, seconds
    v = np.asarray(ex.compute(stream), dtype=np.float32)
    return v / (np.linalg.norm(v) + 1e-9), seconds


def enrolled():
    """The saved print, reloaded if the file changed. None if there is none.
    (mean print, enrolled prints, threshold, prints picked up in use)"""
    global _print, _print_at
    try:
        at = os.path.getmtime(PRINT)
    except OSError:
        _print = _print_at = None
        return None
    if at != _print_at:
        data = np.load(PRINT)
        adapt = data["adapt"] if "adapt" in data else np.zeros((0, 512), "f")
        _print, _print_at = (data["mean"], data["each"],
                             float(data["threshold"]), adapt), at
    return _print


ENROLL_MAX = 60                 # sentences kept from "learn my voice"
ADAPT_MAX = 30                  # ...and from everyday use (newest kept)
ADAPT_SCORE = 0.70              # only clear matches are learned from
ADAPT_SECONDS = 1.2
# The bar. It was 0.52 (0.47 mid-conversation) for a night, back when one
# refused follow-up ended the whole conversation. That is no longer so (she
# just keeps an ear open), and at that bar a family member got through:
# their follow-ups scored 0.49-0.60, the owner's own 0.67-0.84 with one 0.57.
BAR = 0.60

# Voices she has been taught are NOT you ("learn my roommate's voice"). A clip
# that sounds as much like one of them as like you (within MARGIN) is theirs,
# whatever the bar says: family voices sit close together, and knowing the
# other voice tells them apart far better than a higher bar can.
OTHERS = os.path.expanduser("~/.config/delilah/voices-others.npz")
MARGIN = 0.03                   # (in testing the owner's sentences cleared the other voice by 0.29+)
# From 188 logged checks in testing: the other person's own clips scored
# 0.63-0.82 against their print, the owner's never above 0.57. At MARGIN
# 0.10 five of the owner's replies were refused (e.g. 0.67 vs 0.57).
# So: at or over SURE_OTHER it is them; under it, it only has to lean you.
SURE_OTHER = 0.60
_others = None
_others_at = None
other = None                    # (name, score) of the closest other voice, last check


def others():
    """{name: print} of the voices learned as not-you."""
    global _others, _others_at
    try:
        at = os.path.getmtime(OTHERS)
    except OSError:
        _others = _others_at = None
        return {}
    if at != _others_at:
        data = np.load(OTHERS)
        _others, _others_at = {k: data[k] for k in data.files}, at
    return _others


def save_other(name, prints):
    """Store (or replace) someone else's voice. Returns how alike it is to
    the user's own print: the closer, the more this was needed."""
    mean = np.stack(prints).mean(axis=0)
    mean = (mean / (np.linalg.norm(mean) + 1e-9)).astype("f")
    known = dict(others())
    known[name] = mean
    os.makedirs(os.path.dirname(OTHERS), exist_ok=True)
    np.savez(OTHERS, **known)
    saved = enrolled()
    return float(mean @ saved[0]) if saved is not None else 0.0


def forget_others():
    try:
        os.remove(OTHERS)
        return True
    except OSError:
        return False


def _write(each, adapt):
    # enrolled sentences count double: what you said on purpose outweighs
    # what was picked up along the way
    mean = each.mean(axis=0) * 2 + (adapt.mean(axis=0) if len(adapt) else 0)
    mean = mean / (np.linalg.norm(mean) + 1e-9)
    os.makedirs(os.path.dirname(PRINT), exist_ok=True)
    np.savez(PRINT, mean=mean.astype("f"), each=each.astype("f"),
             adapt=adapt.astype("f"), threshold=BAR)


def save(prints, add=True):
    """Store sentences from "learn my voice". add: on top of what is
    already there (more sentences in more moods = a better print); the
    newest ENROLL_MAX are kept. Returns (your own worst match, the bar)."""
    saved = enrolled() if add else None
    each = np.stack(prints)
    if saved is not None:
        each = np.concatenate([saved[1], each])[-ENROLL_MAX:]
    adapt = saved[3] if saved is not None else np.zeros((0, each.shape[1]), "f")
    _write(each, adapt)
    # how well each sentence matches the rest: your own worst case
    others = [float(each[i] @ (lambda m: m / np.linalg.norm(m))(
        np.delete(each, i, axis=0).mean(axis=0))) for i in range(len(each))]
    return min(others), BAR


def learn(v, score, seconds):
    """Everyday use: a wake phrase that was clearly you (her name was
    confirmed in it and it matched well) is added to the print, so it
    keeps up with how you sound on different days. Returns True if kept."""
    saved = enrolled()
    if (saved is None or v is None or score < ADAPT_SCORE
            or seconds < ADAPT_SECONDS):
        return False
    adapt = np.concatenate([saved[3], v[None, :]])[-ADAPT_MAX:]
    _write(saved[1], adapt)
    return True


def only_me():
    """Is she set to act only on the enrolled voice?"""
    return enrolled() is not None and not os.path.exists(EVERYONE)


def everyone(on):
    if on:
        os.makedirs(os.path.dirname(EVERYONE), exist_ok=True)
        open(EVERYONE, "w").close()
    elif os.path.exists(EVERYONE):
        os.remove(EVERYONE)


def forget():
    try:
        os.remove(PRINT)
        return True
    except OSError:
        return False


FOLLOW_EASIER = 0.0             # (was 0.05: it is what let another person's replies in)


ANSWER_BAR = 0.50               # a short "yes" / "send it" to a question she asked


def score(audio, follow=False, answering=False):
    """How much this sounds like the enrolled voice.
    Returns (verdict, score, seconds): verdict True = you, False = not you,
    None = can't tell (no print saved, or too little speech)."""
    saved = enrolled()
    if saved is None:
        return None, 0.0, 0.0
    global last
    v, seconds = embed(audio)
    if v is None:
        return None, 0.0, seconds
    s = float(v @ saved[0])
    last = (v, s, seconds)                  # for learn(), if it was a wake
    # (From a test log: wake phrases scored 0.74-0.91 and follow-ups
    # 0.67-0.84, but one real follow-up scored 0.57 and was refused at the
    # old 0.60 bar, which ended the conversation.)
    need = BAR - (FOLLOW_EASIER if follow else 0) - (
        SHORT_EASIER if seconds < SHORT else 0)
    # She has just asked a yes/no question ("Send it?"): the answer is one
    # or two words, and that little speech scores low even for the right
    # person (an owner's "send it" scored 0.58 over 0.6 s and was
    # refused). A taught other voice is still refused below.
    if answering and seconds < SHORT:
        need = ANSWER_BAR
    global other
    other = max(((name, float(v @ p)) for name, p in others().items()),
                key=lambda x: x[1], default=None)
    if other and (other[1] >= SURE_OTHER or other[1] > s - MARGIN):     # them
        return False, s, seconds
    return s >= need, s, seconds
