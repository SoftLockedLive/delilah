"""Agent-mode eval: 30 phrases, scored by which tools the brain calls (tool results faked)."""
import sys, time, json
sys.path.insert(0, __import__("os").path.dirname(__import__("os").path.dirname(__import__("os").path.abspath(__file__))))
# usage: tests/agenteval.py agent [BRAIN]   (BRAIN from settings.json; default: the one set)
import commands, voice
voice.speak = lambda *a, **k: None
class S:
    def __init__(s,*a,**k): pass
    def feed(s,p): pass
    def close(s): pass
voice.Stream = S
commands.notify = lambda *a, **k: None
if len(sys.argv) > 2:
    __import__("os").environ["DELILAH_BRAIN"] = sys.argv[2]
commands.use_brain()
__import__("persona").refresh()        # name, personality, USER.md: as the service does
if sys.argv[1] == "agent": commands.NUM_CTX = max(commands.NUM_CTX, 8192)
FAKE = {"ask_higher_model": ("Delilah", "Here is the looked-up answer.", "Here is the looked-up answer."),
        "weather": ("Weather", "38 degrees and overcast. High 44, low 35, 66 percent chance of snow.", "x"),
        "homework": ("School work", "MISSING: Worksheet 4 (Math)\nMISSING: Lab write-up (Chemistry)\nEssay draft (English) - due Wed Dec 2", "x"),
        "grades": ("Grades", "Art: P100\nHistory: A98\nMath: A94\nEnglish: A94", "x"),
        "pc_status": ("PC status", "CPU 36°C, 7% busy. GPU 44°C, 26% busy. 12 GB of memory in use.", "x"),
        "schedule": ("Calendar", "Nothing on your calendar today.", "x"),
        "reminders": ("Reminders", "Today at 4:30 PM: Email the landlord.", "x"),
        "minecraft_status": ("Minecraft", "The server is up with nobody on.", "x")}
def run(calls):
    return [FAKE.get(n, "Done: %s %s" % (n, " ".join(a.values()))) for n, a in calls]
# (what is said, the tools that should be called: a set of acceptable tuples; () = just talk)
CASES = [
 ("start steam over on the right", [("open_app",)]),
 ("can you get rid of discord", [("close_app",)]),
 ("it's way too loud in here", [("volume",)]),
 ("too many lights on", [("lights",)]),
 ("bring up maps and mute it", [("open_app","volume"),("web_search","volume")]),
 ("throw firefox onto the left screen", [("move_window",),("open_app",)]),
 ("is it going to snow today", [("weather",)]),
 ("what do I still owe my teachers", [("homework",)]),
 ("how am I doing in math", [("grades",)]),
 ("is the computer running hot", [("pc_status",)]),
 ("anyone on the minecraft server", [("minecraft_status",)]),
 ("pull up some lofi on youtube", [("web_search",)]),
 ("who was the first person on the moon", [(),("look_up",)]),
 ("skip this song", [("media",)]),
 ("give me ten minutes on the clock", [("timer",)]),
 ("am I free tomorrow", [("schedule",)]),
 ("keep in mind my locker code is 12 34 5", [("note_add",)]),
 ("shoot sam a message that I'm running late", [("text_person",)]),
 ("put discord and firefox next to each other", [("side_by_side",)]),
 ("tell me a joke", [()]),
 ("I'm kind of bored honestly", [()]),
 ("what's seven times eight", [(),("calculate",)]),
 ("do you think rocket league is better than minecraft", [()]),
 ("blah the of running purple and", [()]),
 ("what's a good roblox game to play right now", [("ask_higher_model",)]),
 ("who won the football game last night", [("ask_higher_model",)]),
 ("show me videos of rocket league goals", [("web_search",)]),
 ("what's the capital of australia", [()]),
 ("did my reminder to email the landlord actually save", [("reminders",),("note_list",)]),  # local brain: note_list falls back to the planner
 ("do I have anything I'm supposed to be reminded about today", [("reminders",),("schedule",),("schedule","reminders"),("reminders","note_list"),("note_list",)]),
]
mode = sys.argv[1]
OFF = commands.not_set_up()         # (no calendar provider, no Minecraft server...)
skipped = [t for t, w in CASES if all(set(alt) & OFF for alt in w)]
CASES = [(t, w) for t, w in CASES if t not in skipped]
if skipped:
    print("skipped %d (not set up on this PC): %s" % (len(skipped), "; ".join(skipped)))
good, times, out = 0, [], []
for text, want in CASES:
    commands.CONVO.clear(); commands.HISTORY.clear(); commands.PENDING.clear()
    if "hist" in sys.argv:
        commands.remember("tell me a joke", "Why do programmers prefer dark mode? Because light attracts bugs.")
        commands.remember("ha that's pretty good", "I have my moments. What are you up to today?")
    t = time.time()
    try:
        if mode == "agent":
            made, reply = commands.agent_turn(text, run)
        else:
            commands.too_hard = lambda *a, **k: None
            commands.converse = lambda t_: "(chat reply)"
            made, reply = commands.ask_model(text)
    except Exception as e:
        made, reply = [("ERROR",)], repr(e)
    dt = time.time() - t; times.append(dt)
    got = tuple(n for n, *_ in made)
    ok = bool(got in [tuple(w) for w in want] or (got and any(set(got) == set(w) for w in want)))
    good += ok
    out.append("%s %4.1fs %-44s %-28s %s" % ("ok " if ok else "MISS", dt, text[:44], ",".join(got) or "-", (reply or "")[:110]))
print("\n".join(out))
print("%s on %s: %d/%d right, median %.1fs, worst %.1fs" % (mode, sys.argv[2] if len(sys.argv) > 2 else "default", good, len(CASES), sorted(times)[len(times)//2], max(times)))
