"""Things she was told to remember (~/.config/delilah/notes.json).

Part of commands.py: import commands, not this module; commands.py imports
it at its end and re-exports every name.
"""

import datetime
import json
import os
import re
import time

import llm
import persona
from commands import (action, _as_said, clean, current, HOME, key_words, offline,
                      realtime_brain, Sorry)
from actions.planner import planner_reminders, reminders


# --- things she was told to remember ----------------------------------------
# "remember that I have a dentist visit on Friday" -> ~/.config/delilah/notes.json.
# Kept until you say "forget ...". She is shown them whenever she talks, so
# "when's my dentist visit?" just works.
NOTES = HOME + "/.config/delilah/notes.json"
NOTES_MAX = 60


def notes():
    try:
        with open(NOTES) as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def save_notes(items):
    os.makedirs(os.path.dirname(NOTES), exist_ok=True)
    with open(NOTES + ".tmp", "w") as f:
        json.dump(items[-NOTES_MAX:], f, indent=1)
    os.replace(NOTES + ".tmp", NOTES)


def my_notes():
    """The notes she may use right now. Ones made in private mode only
    reach a model that runs on this network: never OpenAI or another cloud
    brain."""
    items = notes()
    if llm.target()["kind"] != "ollama" or realtime_brain():
        items = [n for n in items if not n.get("private")]
    return items


def notes_about(text):
    """Notes sharing a meaningful word with text (plural-insensitive)."""
    want = {w.rstrip("s") for w in key_words(text)}
    return [n for n in my_notes()
            if want & {w.rstrip("s") for w in key_words(n["text"])}]


def notes_brief():
    """For the models' prompts: today's date and what she was told."""
    now = datetime.datetime.now()
    out = "Today is %s.\n" % now.strftime("%A %B %-d, %Y")
    items = my_notes()                      # private ones stay off cloud brains
    told = [n for n in items if not n.get("auto")]
    picked = [n for n in items if n.get("auto")]
    if told:
        out += ("Things the user asked you to remember (with the day they "
                "said it). Use them when relevant, don't recite them:\n"
                + "\n".join("- %s (said %s)" % (n["text"], n["on"])
                            for n in told) + "\n")
    if picked:
        out += ("Things you picked up about the user in earlier "
                "conversations (with the day). Use them naturally when they "
                "fit; don't bring them up out of nowhere, and don't mention "
                "that you remember:\n"
                + "\n".join("- %s (%s)" % (n["text"], n["on"])
                            for n in picked[-25:]) + "\n")
    return out


@action("Remember something the user tells you to remember.",
        text="what to remember")
def note_add(text):
    said = _as_said(r"\b(?:remember|forget|note|know)\b(?: that| this)?[,:]?\s+(.+)$")
    text = said if clean(said) else text
    text = re.sub(r"^(?:that|to remember that)\s+", "", text.strip(), flags=re.I)
    if len(clean(text).split()) < 2:
        raise Sorry("Remember what?")
    items = notes()
    items.append({"text": text[:1].upper() + text[1:],
                  "on": datetime.datetime.now().strftime("%a %b %-d"),
                  **({"private": True} if offline() else {})})
    save_notes(items)
    line = persona.small_talk("noted")
    return persona.NAME, line, line


@action("Say what the user asked you to remember.",
        about="optional: the topic")
def note_list(about=""):
    items = notes_about(about) if clean(about or "") else my_notes()
    if not items and clean(about or ""):
        # "check that" about a reminder set in the calendar app: her own
        # notes are not where it lives (she used to say "I don't have
        # anything on that" while the calendar had it saved)
        try:
            if planner_reminders(about):
                return reminders(about)
        except Sorry:
            pass
    if not items:
        raise Sorry("I don't have anything on that" if clean(about or "")
                    else "You haven't asked me to remember anything")
    said = " ".join("%s." % n["text"].rstrip(".") for n in items[-8:])
    return "I remember", said, said


@action("Forget something the user asked you to remember.",
        about="what to forget, or 'everything'",
        confirm=True)
def note_forget(about):
    items = notes()
    if clean(about) in ("everything", "all of it", "it all", "all my notes"):
        if not items:
            raise Sorry("There's nothing to forget")
        current().pending.update(kind="forget", text="", at=time.monotonic())
        line = "Forget all %d things you told me?" % len(items)
        return persona.NAME, line, line
    gone = notes_about(about)
    if not gone:
        raise Sorry("I don't have anything on that")
    save_notes([n for n in items if n not in gone])
    line = "Forgotten: " + " ".join(n["text"].rstrip(".") + "." for n in gone)
    return persona.NAME, line, line
