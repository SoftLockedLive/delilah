"""Skills: small recipe files she follows with her own tools.

~/.config/delilah/skills/NAME.md, the same shape as the agentskills.io /
Hermes SKILL.md files:

    ---
    name: game-night
    description: Get the PC ready to play with friends. When they say game
      night, gaming time, or let's play.
    ---
    1. Open Discord on the right monitor.
    2. Open Steam on the left monitor.
    3. Ask which game, then open it.

The brain is shown every skill's name + description; when one fits it calls
use_skill(name), gets the steps back as the tool result, and carries them out
with real tool calls (a skill can only use what commands.py allows, so a
skill file can never do more than she already could).

New skills come from you, by voice ("learn a new skill: when I say movie
time, turn the lights off and open Jellyfin") or by writing a file. A
spoken one is read back and saved only after your yes. `delilah skills`
lists them.
"""

import os
import re

import settings

DIR = settings.path("skills")

STARTERS = {
    "game-night": (
        "Get the PC ready to play games with friends. When they say game "
        "night, gaming time, let's play, or set me up for gaming.",
        "1. Open Discord on the right monitor.\n"
        "2. Open Steam on the left monitor.\n"
        "3. Tell them it's ready in one short line and ask which game, unless "
        "they already said one: then open that game too."),
    "study-session": (
        "Help them start a focused homework session. When they say study "
        "time, homework mode, help me focus, or let's get some work done.",
        "1. Get their homework list (the homework tool).\n"
        "2. Tell them the one or two most urgent items (missing work first, "
        "then whatever is due soonest), in one or two short sentences.\n"
        "3. Start a 25 minute timer.\n"
        "4. Say the timer is running and you'll check in when it ends. Don't "
        "open any apps unless they ask."),
    "wind-down": (
        "The evening check before bed, short of actually going to sleep. "
        "When they say wind down, getting ready for bed, or what do I need "
        "for tomorrow.",
        "1. Look at tomorrow's calendar (schedule for tomorrow).\n"
        "2. Look at homework.\n"
        "3. Get tomorrow's weather.\n"
        "4. Sum it up in two short sentences: anything on tomorrow, anything "
        "due, and what to wear. Do NOT run goodnight or lock: they say that "
        "themselves when they're ready."),
}


def _slug(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40]


def _write(name, description, steps):
    os.makedirs(DIR, exist_ok=True)
    path = os.path.join(DIR, _slug(name) + ".md")
    desc = re.sub(r"\s+", " ", description).strip()
    with open(path, "w") as f:
        f.write("---\nname: %s\ndescription: %s\n---\n%s\n" % (_slug(name), desc, steps.strip()))
    return path


def seed():
    """First run: a few starter skills to show the idea (edit or delete them)."""
    if os.path.isdir(DIR):
        return
    for name, (desc, steps) in STARTERS.items():
        _write(name, desc, steps)


def _read(path):
    text = open(path).read()
    m = re.match(r"---\s*\n(.*?)\n---\s*\n?(.*)$", text, re.S)
    meta, body = ({}, text) if not m else ({}, m[2])
    if m:
        for line in m[1].splitlines():
            if ":" in line and not line.startswith(" "):
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip()
            elif line.startswith(" ") and meta:     # a folded description
                last = list(meta)[-1]
                meta[last] += " " + line.strip()
    name = meta.get("name") or os.path.basename(path)[:-3]
    return {"name": name, "description": meta.get("description", ""),
            "steps": body.strip(), "path": path}


def all_skills():
    seed()
    out = []
    for f in sorted(os.listdir(DIR)):
        if f.endswith(".md"):
            try:
                out.append(_read(os.path.join(DIR, f)))
            except OSError:
                pass
    return out


def find(name):
    want = _slug(name or "")
    skills = all_skills()
    for s in skills:
        if s["name"] == want or _slug(s["name"]) == want:
            return s
    for s in skills:                        # "game night" for "game-night", "the study one"
        if want and (want in s["name"] or s["name"] in want):
            return s
    return None


def index():
    """For the brain's prompt: one line per skill."""
    return "\n".join("- %s: %s" % (s["name"], s["description"]) for s in all_skills())


def save(name, description, steps):
    return _write(name, description, steps)


def remove(name):
    s = find(name)
    if not s:
        return False
    os.remove(s["path"])
    return True


def cli(args):
    if args[:1] == ["show"] and len(args) == 2:
        s = find(args[1])
        print(open(s["path"]).read() if s else "no skill called %s" % args[1])
    elif args[:1] == ["rm"] and len(args) == 2:
        print("removed" if remove(args[1]) else "no skill called %s" % args[1])
    elif not args or args == ["list"]:
        for s in all_skills():
            print("%-16s %s" % (s["name"], s["description"]))
        print("\n(files in %s; `delilah skills show NAME`, `delilah skills rm NAME`)" % DIR)
    else:
        print(__doc__)
