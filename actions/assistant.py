"""Herself: heads-ups, texts on screen, notification modes, what you missed,
voice recognition, small talk, good morning, her brain, live and private
mode, her name, skills, recall, the user profile, and hush.

Part of commands.py: import commands, not this module; commands.py imports
it at its end and re-exports every name.
"""

import datetime
import json
import os
import re
import time

import adapters
import commands
import llm
import persona
import settings
from commands import (action, clean, convo, current, HIGH_FILE,
                      music_playing, offline, realtime_brain, sh,
                      Sorry, status, talk, user_command)
from actions.info import weather
from actions.planner import _brief, schedule


@action("Turn your own heads-ups on or off.",
        what="'calendar', 'downloads', 'claude', 'notifications' or 'welcome' "
             "(the welcome back when the user returns to the PC)",
        state="'on' or 'off'")
def heads_up(what, state):
    import proactive
    what = {"download": "downloads", "events": "calendar", "event": "calendar",
            "claude code": "claude", "notification": "notifications",
            "messages": "notifications", "texts": "notifications",
            "welcome back": "welcome", "welcoming": "welcome", "greeting": "welcome",
            "greetings": "welcome"}.get(clean(what), clean(what))
    if what not in proactive.DEFAULTS:
        raise Sorry("I can tell you about downloads, your calendar, Claude, or notifications")
    proactive.switch(what, clean(state) == "on")
    if what == "welcome":
        line = ("Okay, I'll welcome you back." if clean(state) == "on"
                else "Okay, no more welcome backs.")
        return persona.NAME, line, line
    line = ("Okay, I'll tell you about %s." if clean(state) == "on"
            else "Okay, I'll keep quiet about %s.") % what
    return persona.NAME, line, line


@action("Show or hide the words of texts and Discord messages on screen "
        "(hidden by default so people near the PC can't read them).",
        state="'show' or 'hide'",
        needs=("notifications",))
def show_texts(state):
    """mako's "show-texts" mode (README "Private texts" has the mako config)."""
    show = clean(state) in ("show", "on", "yes")
    notify = adapters.notify()
    if not notify.modes() and not commands.texts_shown():
        raise Sorry("That needs the mako notification daemon")
    (notify.add_mode if show else notify.remove_mode)("show-texts")
    line = ("Texts will show on screen for 15 minutes, or until someone else talks to me."
            if show else "Texts are hidden on screen.")
    return persona.NAME, line, line


MODE_WORDS = {"gaming": "gaming", "game": "gaming", "gamer": "gaming", "focus": "focus",
              "study": "focus", "homework": "focus", "work": "focus", "quiet": "quiet",
              "silent": "quiet", "do not disturb": "quiet", "dnd": "quiet",
              "normal": "normal", "regular": "normal", "off": "normal"}


@action("Notification mode, how much you interrupt the user: 'gaming' (no "
        "pop-ups, ask before reading messages, Claude kept for later), "
        "'focus' (messages kept for later), 'quiet' (say nothing unasked), "
        "'normal'; or 'status' to say which is on.",
        mode="'gaming', 'focus', 'quiet', 'normal' or 'status'")
def set_mode(mode):
    import modes
    word = clean(mode or "")
    word = re.sub(r"\s*mode$", "", word)
    if word in ("status", "which", "what", ""):
        now, picked = modes.current(), modes.chosen()
        line = "%s mode%s." % (now.capitalize(), " (a game is running)"
                               if now == "gaming" and picked == "normal" else "")
        return persona.NAME, line, line
    new = MODE_WORDS.get(word)
    if not new:
        raise Sorry("The modes are gaming, focus, quiet and normal")
    old = modes.current()
    modes.choose(new)
    modes.poll()                            # in force now: no second announcement
    commands.VOICE.status(mode=modes.current())   # the PC's HUD, whoever asked
    line = {"gaming": "Gaming mode. No pop-ups, Claude waits, and I'll ask before reading messages.",
            "focus": "Focus mode. Messages wait until you're done.",
            "quiet": "Quiet mode. I won't say anything unless you ask.",
            "normal": "Back to normal."}[new]
    if new == "normal" and old != "normal" and modes.summary():
        line += " You missed %s. Want to hear it?" % modes.summary()
        current().pending.clear()
        current().pending.update(kind="digest", text="", at=time.monotonic())
    return persona.NAME, line, line


@action("Say what the user missed while a gaming, focus or quiet mode held "
        "things back (messages, Claude finishing, downloads).")
def missed():
    import modes
    line = modes.read_out()
    if not line:
        line = "Nothing. You're all caught up."
        return persona.NAME, line, line
    current().private_show = "Reading what you missed"
    return persona.NAME, "Reading what you missed", line


@action("Voice recognition: learn the user's voice, forget it, or choose "
        "whether to listen only to them.",
        do="'learn', 'forget', 'me', 'everyone' or 'status'")
def my_voice(do):
    import speaker
    do = clean(do)
    if (do == "learn" or do.startswith("other ")) and not os.path.exists(speaker.MODEL):
        raise Sorry("I need the voice recognition model first. Run the fetch models script")
    if do == "learn":
        current().enroll.set()
        return ""
    if do.startswith("other "):             # "learn my roommate's voice"
        current().enroll_other = do[6:].strip() or "guest"
        current().enroll.set()
        return ""
    if do == "forget others":
        line = ("Forgotten. I only know your voice now."
                if speaker.forget_others() else "I haven't learned anyone else's voice.")
        return persona.NAME, line, line
    if do == "forget":
        line = persona.small_talk("voice forgot" if speaker.forget()
                                  else "voice none")
    elif speaker.enrolled() is None:
        line = persona.small_talk("voice none")
    elif do in ("me", "everyone"):
        speaker.everyone(do == "everyone")
        line = persona.small_talk("voice " + do)
    else:
        line = persona.small_talk("voice me" if speaker.only_me()
                                  else "voice everyone")
    return persona.NAME, line, line


# --- small talk ---------------------------------------------------------------

@action("(internal) instant small-talk replies", kind="which reply")
def chat(kind):
    # "talk": something said about themselves ("I'm bored"): conversation
    line = talk(current().raw) if kind == "talk" else persona.small_talk(kind)
    return persona.NAME, line, line


@action("Good-morning rundown: greeting, weather, calendar and school work.")
def good_morning():
    parts = [persona.greeting()]
    for fn in (weather, schedule):
        try:
            parts.append(fn()[2])
        except Sorry:
            pass
    try:
        brief = _brief()
        today = datetime.date.today()
        _, soon, late = brief.school_facts(brief.calendar_facts(today)[1], today)
        if late:
            parts.append("And %d missing assignment%s. Just saying."
                         % (late, "" if late == 1 else "s"))
        elif soon:
            parts.append("%d thing%s due this week."
                         % (soon, "" if soon == 1 else "s"))
    except Exception:
        pass
    line = " ".join(parts)
    return "Good morning", line, line


def sign_off():
    """She was told to stop: a short goodbye, then silence."""
    def bye():
        current().say(persona.small_talk("stopped"), None, True)
        current().done.set()                # ...and the "stopped listening" beep
    current().spawn(bye)


# --- who she is and what she thinks with (settings.py) ----------------------

BRAIN_WORDS = {"local": "local", "offline": "local", "own": "local", "normal": "local",
               "regular": "local", "this pc": "local", "the pc": "local",
               "open ai": "openai", "openai": "openai", "chat gpt": "openai",
               "chatgpt": "openai", "gpt": "openai",
               "live": "live", "realtime": "live", "real time": "live",
               "voice to voice": "live", "new voice": "live"}


def brain_named(words):
    """A spoken brain name -> its key in settings, or None."""
    words = re.sub(r"\b(?:the|your|my|brain|model|mode|one|voice)\b", " ", clean(words))
    words = re.sub(r"\s+", " ", words).strip()
    have = settings.load()["brains"]
    if words in have:
        return words
    if words.replace(" ", "") in have:
        return words.replace(" ", "")
    hit = BRAIN_WORDS.get(words)
    return hit if hit in have else None


def brain_line(conf):
    kind = conf.get("kind")
    if kind == "realtime":
        return "OpenAI's live voice"
    if conf["name"] == "local":
        return "the local model on this PC"
    return "%s, %s" % (conf["name"], conf.get("model", ""))


@action("(rules only) Switch which brain (AI model) you think with.",
        which="the brain's name: local, openai, live, or another one set up")
def switch_brain(which):
    name = brain_named(which)
    if not name:
        have = ", ".join(settings.load()["brains"])
        raise Sorry("I don't have a brain called %s. I've got %s" % (which, have))
    conf = settings.brain(name)
    if conf.get("kind") in ("openai", "realtime") and conf.get("key") and not settings.key(conf):
        raise Sorry("There's no key saved for %s, so I can't" % name)
    if conf.get("kind") != "ollama" and offline():
        raise Sorry("Private mode's on. Say go online first")
    settings.change(brain=name)
    llm.NOTICE[0] = None
    if name == "local":                     # "switch to local" also ends high mode
        try:
            os.remove(HIGH_FILE)
        except OSError:
            pass
        current().deep_until = 0.0
    line = "Okay, thinking with %s now." % brain_line(conf)
    if conf.get("kind") == "realtime":
        import realtime
        if realtime.spent_today() >= conf.get("cap", 1.0):
            line = "Live voice is set, but today's budget is used up, so it starts tomorrow."
        else:
            line = "Live voice on. Say my name and you'll hear it."
    return persona.NAME, line, line


@action("Open your own settings (name, voice, brains, skills, memory, "
        "history) on the PC.",
        tab="optional: brains, skills, you, history",
        needs=("desktop",))
def open_page(tab=""):
    """settings "commands": {"settings_page": ...} if you have a page of your
    own (webapi.py is a backend for one; the tab name is added on the end);
    otherwise settings.json opens in your editor."""
    tab = {"brain": "brains", "skill": "skills", "memory": "you", "me": "you",
           "settings": "self"}.get(clean(tab).rstrip("s") if tab else "", clean(tab or ""))
    if tab not in ("", "self", "brains", "skills", "you", "history"):
        tab = ""
    cmd = user_command("settings_page")
    if cmd:
        sh(*cmd, *([tab] if tab else []), wait=False)
        return persona.NAME, "Here's my page.", "Here's my page."
    settings.load()                         # make sure the file exists
    sh("xdg-open", settings.FILE, wait=False)
    line = "Here are my settings."
    return persona.NAME, line, line


@action("(rules only) Switch live mode (OpenAI's realtime voice) on or off.",
        state="'on' or 'off'")
def live_mode(state):
    return switch_brain("live" if state == "on" else "local")


@action("(rules only) Private mode on or off: nothing said goes to a cloud AI.",
        state="'on' or 'off'")
def private_mode(state):
    on = state == "on"
    changes = {"private": on}
    if on and settings.brain().get("kind") != "ollama":
        changes["brain"] = "local"          # a cloud brain can't stay on
    settings.change(**changes)
    line = persona.small_talk("private on" if on else "private off")
    return persona.NAME, line, line


NAME_OK = re.compile(r"^[a-z][a-z' -]{1,20}$")


@action("(rules only) Change your name (asks first).", name="the new name",
        confirm=True)
def rename(name):
    name = clean(name).strip()
    if not NAME_OK.match(name) or len(name.split()) > 2:
        raise Sorry("That doesn't sound like a name I can answer to")
    pretty = " ".join(w[:1].upper() + w[1:] for w in name.split())
    if pretty == persona.NAME:
        line = "That's already my name."
        return persona.NAME, line, line
    current().pending.update(kind="rename", text=pretty, at=time.monotonic())
    line = "Change my name to %s? You'd call me hey %s from then on." % (pretty, pretty)
    return persona.NAME, line, line


def apply_rename(new):
    """Save the new name, then restart the service a few seconds later (the
    wake-word detector is built from the name at start), and have it run
    the name test once it's back."""
    settings.change(name=new)
    persona.refresh()
    open(settings.path("name-test"), "w").close()
    sh("systemd-run", "--user", "--collect", "--on-active=6", "systemctl", "--user",
       "restart", "delilah.service")
    return persona.small_talk("renamed")


# --- skills, looking back, what she knows about you (phase 2) ---------------

@action("Follow one of your skills (saved step-by-step recipes; their names "
        "and when to use them are listed in your instructions). Returns the "
        "steps: then carry them out with your other tools, in order.",
        name="the skill's name")
def use_skill(name):
    import skills
    s = skills.find(name)
    if not s:
        raise Sorry("I don't have a skill called %s" % name)
    print("   skill: %s" % s["name"], flush=True)
    return ("Skill %s" % s["name"],
            "Do these steps now, in order, with your tools (then say the result "
            "in one or two short sentences):\n" + s["steps"], "")


@action("Save a NEW skill the user is teaching you ('learn a new skill', 'when "
        "I say X, do Y', 'from now on movie time means ...'). It is read back "
        "to them and only saved after they say yes.",
        name="a short name, like movie-time",
        when="when to use it, in a sentence (the phrases they will say)",
        steps="the steps, numbered, each one thing you can do with your tools",
        confirm=True)
def save_skill(name, when, steps):
    import skills
    steps = steps.strip()
    if not re.search(r"[a-z]", steps, re.I):
        raise Sorry("What should the skill do?")
    current().pending.update(kind="skill", text=json.dumps([name, when, steps]), at=time.monotonic())
    short = re.sub(r"\s+", " ", re.sub(r"(?m)^\s*\d+[.)]\s*", "", steps)).strip()
    exists = skills.find(name) is not None
    line = "%s skill, %s: %s %s" % ("Replace the" if exists else "New",
                                     name.replace("-", " "), short[:220], "Save it?")
    return persona.NAME, line, line


@action("Look back at what you and the user said in earlier conversations "
        "('what did we talk about yesterday', 'what was that game you "
        "suggested', 'did I tell you about...'). Returns the matching lines.",
        about="optional: what to look for (the topic words); leave out for the latest talk",
        when="optional: today, yesterday, this week, this month")
def recall(about="", when=""):
    import history
    cloud = llm.target()["kind"] != "ollama" or realtime_brain()
    found = history.search(about, when, cloud=cloud)
    if not found:
        raise Sorry("I don't have anything on that from %s" % (when or "the last week"))
    return "Earlier", found, ""


@action("Add a lasting fact about who the user is to your profile of them "
        "(USER.md): their school, people in their life, likes and dislikes. "
        "Only when they ask you to ('add that to what you know about me'). "
        "Read back first; saved after their yes. For a one-off reminder use "
        "note_add instead.",
        fact="the fact, as one short sentence about the user",
        confirm=True)
def about_me(fact):
    fact = re.sub(r"\s+", " ", fact).strip().rstrip(".") + "."
    current().pending.update(kind="about me", text=fact, at=time.monotonic())
    line = "Add to what I know about you: %s Okay?" % fact
    return persona.NAME, line, line


@action("Stop talking and stop listening.")
def hush():
    """Told to stop: she goes quiet at once and stops listening. No spoken
    goodbye (talking after "stop" is the opposite of stopping): the beep
    says she heard."""
    talking = current().stop_talking()
    if not talking and not convo() and music_playing():
        adapters.media().control("pause")   # "stop" with nothing being said
    current().follow_up.clear()
    current().follow_soft.clear()
    current().pending.clear()
    current().convo.clear()
    current().deep_until = 0.0
    current().done.set()
    return None
