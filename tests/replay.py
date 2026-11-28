"""Replay tests: your own voice, recorded once, checked after every change.

    delilah record-tests [--redo N]   say each phrase once (about 3 minutes);
                                      Delilah is paused while you record
    delilah replay                    run every recording through her real
                                      ears (Whisper) and rules; report what changed

What is checked, per recording:
  heard   what Whisper wrote, against the phrase (word error rate)
  rule    the command her rules pick from what was heard, against the one
          they picked from the phrase itself when it was recorded
Nothing is done: no app opens, nothing is sent, nothing is said. The brain
(OpenAI / local model) is not asked, so it costs nothing and needs no network.

Recordings: ~/.local/share/delilah/replay/ (mode 700): NN.wav + manifest.json.
They are your voice: they never leave the PC and are not in git.
"""

import json
import os
import re
import subprocess
import sys
import time
import wave

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
DIR = os.environ.get("DELILAH_REPLAY_DIR") or os.path.expanduser("~/.local/share/delilah/replay")
MANIFEST = os.path.join(DIR, "manifest.json")
RATE = 16000

# Everyday things, no wake word (her name would wake the running service).
PHRASES = [
    "what time is it",
    "what's the weather tomorrow",
    "set a timer for ten minutes",
    "turn the volume down",
    "skip this song",
    "pause the music",
    "open steam",
    "close discord",
    "go to workspace three",
    "take a screenshot",
    "gaming mode",
    "what did I miss",
    "read it",
    "show my texts",
    "hide my texts",
    "text sam that I'm on my way",
    "what's due tonight",
    "is it going to snow tomorrow",
    "switch to local",
    "turn the lights off",
    "what mode are you in",
    "stop",
]

# Her name, said different ways (must wake her), and sound-alikes (must not).
# Recorded after the commands; ids 100+ in the manifest.
WAKE = [
    ("wake", "hey Delilah", "in your normal voice"),
    ("wake", "hey Delilah", "quietly, like it's late"),
    ("wake", "hey Delilah", "fast and casual"),
    ("wake", "hey Delilah", "from across the room, or leaning back"),
    ("wake", "hey Delilah, what time is it", "all in one breath"),
    ("wake", "okay so hey Delilah open steam", "in the middle of a sentence"),
    ("not", "hey, did I lie a lot", "normal voice (should NOT wake her)"),
    ("not", "hey Leila", "normal voice (should NOT wake her)"),
    ("not", "the lilac bush", "normal voice (should NOT wake her)"),
    ("not", "hey there, buddy", "normal voice (should NOT wake her)"),
]


def words(text):
    return re.sub(r"[^a-z0-9 ]+", " ", text.lower().replace("’", "").replace("'", "")).split()


def wer(ref, hyp):
    """Word error rate: edits to turn hyp into ref, over ref's length."""
    r, h = words(ref), words(hyp)
    d = list(range(len(h) + 1))
    for i, rw in enumerate(r, 1):
        prev, d[0] = d[0], i
        for j, hw in enumerate(h, 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (rw != hw))
            prev, d[j] = d[j], cur
    return d[len(h)] / max(1, len(r))


def rule_of(text):
    import commands
    try:
        found = commands.match(text)
    except Exception as e:                  # a rule that crashes is a finding too
        return "error: %r" % e
    if not found:
        return "brain"                      # no rule: the brain would decide
    return " + ".join(name for name, _ in found)


def mic():
    """The echo-cancelled mic Delilah uses, if it's there."""
    out = subprocess.run(["pactl", "list", "short", "sources"], capture_output=True, text=True).stdout
    return "delilah_ec_mic" if "delilah_ec_mic" in out else None


def record_one(path, phrase, how=""):
    src = mic()
    cmd = ["parec", "--raw", "--format=s16le", "--channels=1", "--rate=%d" % RATE] + (["-d", src] if src else [])
    input('\n  Say: "%s"%s\n  Press Enter, say it, then press Enter again. '
          % (phrase, ("  (" + how + ")") if how else ""))
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    input("  ...recording, Enter when done ")
    time.sleep(0.25)                        # don't cut the last word
    p.terminate()
    audio = p.stdout.read()
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE); w.writeframes(audio)
    os.chmod(path, 0o600)
    return len(audio) / 2 / RATE


def record(args):
    os.makedirs(DIR, mode=0o700, exist_ok=True)
    try:
        manifest = json.load(open(MANIFEST))
    except (OSError, ValueError):
        manifest = []
    redo = None
    if args[:1] == ["--redo"] and len(args) > 1:
        redo = int(args[1])
    ids = list(range(len(PHRASES))) + [100 + i for i in range(len(WAKE))]
    todo = [redo] if redo is not None else ids
    print("Recording %d phrase%s. Delilah is paused until this is done (she'd hear you)."
          % (len(todo), "" if len(todo) == 1 else "s"))
    subprocess.run(["systemctl", "--user", "stop", "delilah.service"])
    try:
        by_id = {m["id"]: m for m in manifest}
        for i in todo:
            path = os.path.join(DIR, "%02d.wav" % i)
            if i >= 100:
                kind, phrase, how = WAKE[i - 100]
                secs = record_one(path, phrase, how)
                by_id[i] = {"id": i, "phrase": phrase, "file": os.path.basename(path), "wake": kind == "wake",
                            "seconds": round(secs, 1), "recorded": time.strftime("%Y-%m-%d")}
            else:
                phrase = PHRASES[i]
                secs = record_one(path, phrase)
                by_id[i] = {"id": i, "phrase": phrase, "file": os.path.basename(path),
                            "rule": rule_of(phrase), "seconds": round(secs, 1),
                            "recorded": time.strftime("%Y-%m-%d")}
            print("  saved (%.1f s)" % secs)
        manifest = [by_id[k] for k in sorted(by_id)]
        tmp = MANIFEST + ".tmp"
        with open(tmp, "w") as f:
            json.dump(manifest, f, indent=1)
        os.replace(tmp, MANIFEST)
    finally:
        subprocess.run(["systemctl", "--user", "start", "delilah.service"])
        print("\nDelilah is back on.")
    print("Done. Run `delilah replay` to check them.")


def load_audio(m):
    import numpy as np
    with wave.open(os.path.join(DIR, m["file"])) as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768


def spotted(spotter, audio):
    """Feed a recording (with a bit of silence around it) to the wake spotter."""
    import numpy as np
    spotter.reset()
    pad = np.zeros(8000, dtype=np.float32)
    whole = np.concatenate([pad, audio, pad, pad])
    for k in range(0, len(whole) - 160, 160):
        if spotter.feed(whole[k:k + 160]):
            return True
    return False


def wake_check(manifest, boost=None, threshold=None, quiet=False):
    """(woke on her name, of how many; woke on a sound-alike, of how many)"""
    import wake
    rows = [m for m in manifest if "wake" in m]
    if not rows:
        return None
    sp = wake.Wake(boost=boost or wake.BOOST, threshold=threshold or wake.THRESHOLD, label="replaytest")
    hit = miss = false = 0
    for m in rows:
        got = spotted(sp, load_audio(m))
        if m["wake"]:
            hit += got
        else:
            false += got
        if not quiet:
            print("%s %-36s %s" % ("ok " if got == m["wake"] else "XX ", '"%s"' % m["phrase"],
                                   "woke" if got else "stayed asleep"))
    pos = sum(m["wake"] for m in rows)
    return hit, pos, false, len(rows) - pos


def tune_wake(manifest):
    """Try spotter settings on your recordings; best = most wakes, then fewest false ones."""
    import wake
    best = None
    for boost in (1.5, 2.0, 3.0, 4.0, 5.0):
        for threshold in (0.01, 0.02, 0.03, 0.05, 0.08, 0.12):
            r = wake_check(manifest, boost, threshold, quiet=True)
            if r is None:
                print("No wake recordings yet: run `delilah record-tests` first.")
                return 1
            hit, pos, false, neg = r
            score = (hit - 2 * false, -false, (boost, threshold) == (wake.BOOST, wake.THRESHOLD))   # ties keep today's
            mark = " (now)" if (boost, threshold) == (wake.BOOST, wake.THRESHOLD) else ""
            print("boost %.1f  threshold %.2f   woke %d/%d   false %d/%d%s" % (boost, threshold, hit, pos, false, neg, mark))
            if best is None or score > best[0]:
                best = (score, boost, threshold, hit, pos, false, neg)
    _, b, t, hit, pos, false, neg = best
    print("\nbest on your voice: boost %.1f, threshold %.2f (woke %d/%d, false %d/%d)" % (b, t, hit, pos, false, neg))
    print("now: boost %.1f, threshold %.2f. To use the best, set BOOST/THRESHOLD in wake.py." % (wake.BOOST, wake.THRESHOLD))
    return 0


def replay(args):
    try:
        manifest = json.load(open(MANIFEST))
    except (OSError, ValueError):
        print("No recordings yet: run `delilah record-tests` first.")
        return 1
    if "--tune-wake" in args:
        return tune_wake(manifest)
    wake_rows = [m for m in manifest if "wake" in m]
    manifest = [m for m in manifest if "wake" not in m]
    import numpy as np
    import delilah
    ears = delilah.Ears()
    print("ears: %s\n" % ears.where)
    bad, total_wer = 0, 0.0
    for m in manifest:
        with wave.open(os.path.join(DIR, m["file"])) as w:
            audio = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
        t = time.monotonic()
        heard = ears.hear(audio)
        took = time.monotonic() - t
        text = delilah.after_name(heard)
        text = text if text is not None else delilah.drop_name(heard)
        e = wer(m["phrase"], heard)
        total_wer += e
        rule = rule_of(text)
        ok = rule == m["rule"]
        bad += not ok
        print("%s %-34s heard %-38s %.2fs  wer %3.0f%%  %s%s" % (
            "ok " if ok else "XX ", '"%s"' % m["phrase"], '"%s"' % heard[:36], took, e * 100,
            rule, "" if ok else "  (expected %s)" % m["rule"]))
    n = len(manifest)
    print("\n%d of %d picked the same command; average word error %.0f%%" % (n - bad, n, total_wer / max(1, n) * 100))
    if wake_rows:
        print("\nwake word:")
        hit, pos, false, neg = wake_check(wake_rows)
        print("woke on %d of %d \"hey Delilah\"s, %d of %d sound-alikes woke her" % (hit, pos, false, neg))
        bad += (pos - hit) + false
    return 1 if bad else 0


if __name__ == "__main__":
    cmd, rest = (sys.argv[1], sys.argv[2:]) if len(sys.argv) > 1 else ("replay", [])
    sys.exit(record(rest) if cmd == "record" else replay(rest))
