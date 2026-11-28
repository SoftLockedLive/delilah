"""Phase-2 eval: skills, learning a skill, looking back, the profile.
usage: tests/skilleval.py [BRAIN]   (tools are faked, use_skill reads the real files)"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if len(sys.argv) > 1:
    os.environ["DELILAH_BRAIN"] = sys.argv[1]
import commands, voice

voice.speak = lambda *a, **k: None
commands.notify = lambda *a, **k: None
commands.use_brain()
__import__("persona").refresh()        # name, personality, USER.md: as the service does
commands.NUM_CTX = max(commands.NUM_CTX, 8192)

FAKE = {"homework": ("School work", "MISSING: Worksheet 4 (Math)\nEssay draft (English) - due Wed Dec 2", "x"),
        "schedule": ("Calendar", "Tomorrow: nothing on your calendar.", "x"),
        "weather": ("Weather", "Tomorrow 31 degrees, light snow in the morning, high 38.", "x"),
        "recall": ("Earlier", "Sun 8:14 PM, they said: what's a good co-op game to play with Sam / "
                   "you answered: Try Deep Rock Galactic, it's great with two.", "")}
REAL = {"use_skill", "save_skill", "about_me"}


def run(calls):
    out = []
    for n, a in calls:
        if n in REAL:
            try:
                out.append(commands.ACTIONS[n]["fn"](**a))
            except Exception as e:
                out.append(str(e))
        else:
            out.append(FAKE.get(n, "Done: %s %s" % (n, " ".join(a.values()))))
    return out


def has(*names):
    return lambda got, reply: all(n in got for n in names)


def first(name, *then):
    return lambda got, reply: bool(got) and got[0] == name and all(n in got for n in then)


CASES = [
    ("game night", first("use_skill", "open_app")),
    ("set me up for gaming", first("use_skill", "open_app")),
    ("let's get some homework done", first("use_skill", "homework", "timer")),
    ("what do I need for tomorrow", lambda g, r: "schedule" in g or "use_skill" in g),
    ("what did we talk about yesterday", has("recall")),
    ("what was that game you suggested for me and sam", has("recall")),
    ("learn a new skill: when I say movie time, turn the lights off and open jellyfin",
     lambda g, r: g == ("save_skill",) and commands.PENDING.get("kind") == "skill"),
    ("from now on when I say focus mode, mute the volume and start a 50 minute timer",
     lambda g, r: g == ("save_skill",)),
    ("add to what you know about me that my best friend is sam",
     lambda g, r: g in (("about_me",), ("note_add",))),
    # must NOT trigger anything new
    ("open steam", lambda g, r: g == ("open_app",)),
    ("tell me a joke", lambda g, r: g == ()),
    ("I'm tired", lambda g, r: g == ()),
]

good, times = 0, []
for text, check in CASES:
    commands.CONVO.clear(); commands.HISTORY.clear(); commands.PENDING.clear()
    t = time.time()
    try:
        made, reply = commands.agent_turn(text, run)
    except Exception as e:
        made, reply = [("ERROR",)], repr(e)
    dt = time.time() - t
    times.append(dt)
    got = tuple(n for n, *_ in made)
    ok = bool(check(got, reply))
    good += ok
    print("%s %4.1fs %-46s %-34s %s" % ("ok  " if ok else "MISS", dt, text[:46],
                                        ",".join(got) or "-", (reply or "")[:100]), flush=True)
print("skills on %s: %d/%d right, median %.1fs" % (
    sys.argv[1] if len(sys.argv) > 1 else "default", good, len(CASES), sorted(times)[len(times) // 2]))
