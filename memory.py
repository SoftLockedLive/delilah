"""Long-term memory: facts about the user, picked up from conversations.

When a conversation ends (the "done listening" beep), what was said in it is
read by the brain in use (the same one that already heard it; in private
mode always the local one), which lists at most a few lasting facts the user
stated about themselves: people in their life, plans with dates, likes,
projects. They go in the same notes file as "remember that ..." notes
(commands.NOTES), marked "auto", and she sees them in her prompts from then
on. "What do you remember" lists them; "forget ..." removes one, as with
any note. The notes file stays on this PC.

Privacy: facts from a conversation in private mode are marked private and
are never put in a cloud brain's prompt, so what you say in private mode stays local.

Try it:  .venv/bin/python memory.py "I'm meeting Sam at 7 on Friday for climbing"
"""

import datetime
import json
import re
import sys
import threading
import urllib.request

import commands
import llm
import persona

TALK = []                       # (who, role, text) since the last digest
AUTO_MAX = 40                   # auto facts kept (oldest go first)
_lock = threading.Lock()


def heard(role, text):
    """Called for every line of a conversation (both assistants, live too)."""
    if text and text.strip():
        with _lock:
            TALK.append((persona.NAME.lower(), role, text.strip()))


def similar(a, b):
    ka, kb = commands.key_words(a), commands.key_words(b)
    if not ka or not kb:
        return False
    return len(ka & kb) / min(len(ka), len(kb)) >= 0.6


def extract(lines, known):
    """The local model's pick of lasting facts from a conversation."""
    today = datetime.date.today()
    said = "\n".join("%s: %s" % ("User" if role == "user" else "Assistant", text[:300])
                     for _, role, text in lines[-30:])
    system = (
        "You keep a short memory about a user for their voice assistant. "
        "Read the conversation and list facts ABOUT THE USER that are worth "
        "remembering for weeks: people in their life (name and who they "
        "are), plans and events with their dates, likes and dislikes, "
        "projects, school or work situations, things they own.\n"
        "Rules:\n"
        "- Only what the USER clearly said. Never anything the assistant said.\n"
        "- Not requests or commands (open this, what's the weather, text "
        "someone), not small talk, not jokes, not questions.\n"
        "- Turn relative dates into real ones. Today is %s.\n"
        "- One short sentence each, about the user in the third person "
        "('Sam is the user's climbing friend', 'The user has a "
        "dentist appointment on Friday Dec 4').\n"
        "- Upcoming events with a date ALWAYS count: tests, games, trips, "
        "appointments, birthdays, deadlines.\n"
        "- At most 3. Often there are none: then return an empty list.\n"
        "Examples: 'I have a bio quiz tomorrow' -> 'The user has a biology "
        "quiz on <tomorrow's date>.' 'Jake's my cousin, he's staying over' "
        "-> 'Jake is the user's cousin.' 'turn the lights off' -> nothing. "
        "'I'm tired' -> nothing.\n"
        "- Skip anything already known:\n%s\n"
        'Reply with JSON only: {"facts": ["...", "..."]}'
        % (today.strftime("%A %B %-d, %Y"),
           "\n".join("  - " + k for k in known[-40:]) or "  (nothing yet)"))
    body = {"model": commands.MODEL, "stream": False, "think": False,
            "format": "json",
            "options": {"temperature": 0, "num_ctx": 4096, "num_predict": 200},
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": said}]}
    # a background job: the "quick" brain (the local one by default), so
    # what was said is sifted on this PC (llm.ROLES)
    reply = llm.chat(body, 90, role="quick")["message"]["content"]
    facts = json.loads(reply).get("facts") or []
    return [f.strip() for f in facts if isinstance(f, str) and len(f.split()) >= 4][:3]


def digest():
    """A conversation just ended: keep what is worth keeping. Runs in a
    thread; never raises."""
    with _lock:
        lines, TALK[:] = list(TALK), []
    said = [t for _, role, t in lines if role == "user"]
    if not said or max(len(t.split()) for t in said) < 5:
        return []                           # only short commands: nothing to learn
    private = commands.offline()            # said in private mode: stays off cloud brains
    try:
        commands.use_brain()                # this PC, or a bigger one on the LAN
        items = commands.notes()
        facts = extract(lines, [n["text"] for n in items])
    except Exception as e:
        print("memory: couldn't digest (%r)" % e, flush=True)
        return []
    new = []
    for fact in facts:
        if any(similar(fact, n["text"]) for n in items):
            continue
        item = {"text": fact, "on": datetime.datetime.now().strftime("%a %b %-d"),
                "auto": True, **({"private": True} if private else {})}
        items.append(item)
        new.append(fact)
    if new:
        auto = [n for n in items if n.get("auto")]
        for old in auto[:-AUTO_MAX]:        # the oldest auto facts go first
            items.remove(old)
        commands.save_notes(items)
        print("memory: kept %s" % new, flush=True)
    return new


commands.HEARD.append(heard)     # every remembered line comes here too


def later():
    threading.Thread(target=digest, daemon=True).start()


if __name__ == "__main__":
    # a dry run: what would be kept from one thing said (nothing is saved)
    commands.use_brain()
    persona.refresh()
    text = " ".join(sys.argv[1:]) or "My friend Sam and I are trying to finish our board game before Christmas."
    print(extract([("delilah", "user", text), ("delilah", "assistant", "Nice.")],
                  [n["text"] for n in commands.notes()]))
