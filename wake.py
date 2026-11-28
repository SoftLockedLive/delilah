"""The wake word, cheaply: a tiny keyword spotter that listens all the time.

A 3 MB streaming model (sherpa-onnx zipformer, kws/) is fed the microphone
and fires when it hears "hey <name>" (the name in settings.json; phrases()
builds the list, so a new name needs no code). It costs about 1% of one CPU core,
where transcribing every bit of speech with Whisper to look for the name
cost a burst of several cores each time anyone spoke. Whisper still reads
the command afterwards (and confirms the name is really in it), and still
catches the name the old way when this misses it in your own voice.

Tuned on synthetic voices: boost 2.0 / threshold 0.10 heard 37 of 40
"hey Delilah"s with 1 false alarm in 100 sound-alike sentences (the
confirmation step is there for those).
"""

import glob
import os

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
def spellings(name):
    """Ways the spotter may hear a name: the name itself plus a few
    sound-alike spellings made by simple rules (Delilah -> Delila,
    Jennifer -> Jennifur), plus any listed in settings "spellings"."""
    import re
    import settings
    n = re.sub(r"[^a-z' ]", "", name.lower()).strip()
    out = [n]
    for pat, rep in ((r"ah$", "a"), (r"a$", "ah"), (r"er$", "ur"), (r"or$", "er"),
                     (r"y$", "ie"), (r"ie$", "y"), (r"([a-z])\1", r"\1"),
                     (r"ph", "f"), (r"^c", "k"), (r"^k", "c"), (r"ee", "i"),
                     (r"^([^aeiou]*)e", r"\1a"), (r"^([^aeiou]*)i", r"\1e"),
                     (r"^([^aeiou]*)a", r"\1e")):
        v = re.sub(pat, rep, n, count=1)
        if v != n and v not in out:
            out.append(v)
    out = out[:4]
    out += [s.lower() for s in settings.get("spellings") or [] if s.lower() not in out]
    return out


def phrases():
    """The wake phrases for the current name, all under one label."""
    import settings
    said = spellings(settings.name())
    return {"name": ["hey " + said[0], "hay " + said[0], "a " + said[0]]
            + ["hey " + v for v in said[1:]]}


BOOST = 4.0                     # higher: easier to trigger
THRESHOLD = 0.03                # lower: easier to trigger


# "Stop", while she is talking. Used only when her voice is not coming out
# of speakers (it would set this off itself about one sentence in four).
# Tested with her voice out of the mic: 69 of 84 heard, about 0.15 s after
# the word. Whisper still catches the rest a second or so later.
STOP_PHRASES = ["stop", "stop talking", "shut up", "be quiet",
                "thats enough", "okay stop", "stop it", "quiet"]
STOP_BOOST, STOP_THRESHOLD = 2.0, 0.15


class Wake:
    def __init__(self, phrases=None, boost=BOOST, threshold=THRESHOLD,
                 label="names"):
        if phrases is None:
            phrases = globals()["phrases"]()
        if not isinstance(phrases, dict):
            phrases = {label: phrases}
        import sentencepiece
        import sherpa_onnx
        folder = glob.glob(os.path.join(HERE, "kws", "*", ""))[0]
        keywords = os.path.join(HERE, "kws", "keywords-%s.txt" % label)
        pieces = sentencepiece.SentencePieceProcessor(
            model_file=folder + "bpe.model")
        with open(keywords, "w") as f:
            for who, said in phrases.items():
                for phrase in said:
                    f.write("%s :%s #%s @%s\n" % (
                        " ".join(pieces.encode(phrase.upper(), out_type=str)),
                        boost, threshold, who.upper()))
        name = "-epoch-12-avg-2-chunk-16-left-64.int8.onnx"
        self.spotter = sherpa_onnx.KeywordSpotter(
            tokens=folder + "tokens.txt", encoder=folder + "encoder" + name,
            decoder=folder + "decoder" + name, joiner=folder + "joiner" + name,
            num_threads=1, keywords_file=keywords, provider="cpu")
        self.stream = self.spotter.create_stream()
        self.pending = []

    def reset(self):
        self.stream = self.spotter.create_stream()
        self.pending = []

    def feed(self, frame):
        """One 10 ms frame in; when a phrase was just heard, which one's
        label ("name" or "stop"), else False."""
        self.pending.append(frame)
        if len(self.pending) < 10:          # the model works in 0.1 s steps
            return False
        self.stream.accept_waveform(16000, np.concatenate(self.pending))
        self.pending = []
        heard = False
        while self.spotter.is_ready(self.stream):
            self.spotter.decode_stream(self.stream)
            got = self.spotter.get_result(self.stream)
            if got:
                heard = got.strip().lower()
                self.spotter.reset_stream(self.stream)
        return heard
