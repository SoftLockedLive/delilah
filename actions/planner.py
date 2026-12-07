"""Calendar, school work, grades, reminders and email, from the planner
provider set in settings ("planner": {"provider": ...}; see providers/).
With no provider these actions are not offered at all.

Part of commands.py: import commands, not this module; commands.py imports
it at its end and re-exports every name.
"""

import datetime
import json
import re
import threading
import time

import commands
import jobs
import llm
import persona
import providers
from commands import action, clean, current, key_words, Sorry


NOT_SET_UP = "No calendar is set up. The README's Calendar part says how."


def provider(need=None):
    """The planner provider; Sorry if there is none or it lacks need."""
    got = providers.get()
    if got is None or (need and not hasattr(got, need)):
        raise Sorry(NOT_SET_UP if got is None else "My calendar can't do that")
    return got


class _Brief:
    """The calendar and school work in the shape the actions below read:
    calendar_facts(day) -> (events, school), school_facts(school, today)
    -> (lines, due this week, missing or late), school_order(line)."""

    def calendar_facts(self, day):
        p = provider()
        events = list(p.events(day)) if hasattr(p, "events") else []
        school = list(p.assignments(day)) if hasattr(p, "assignments") else []
        return events, school

    def school_facts(self, school, today):
        week = today + datetime.timedelta(days=7)
        lines, soon, late = [], 0, 0
        for day, item in school:
            if item.startswith(("MISSING", "PAST DUE")):
                late += 1
                lines.append(item)
                continue
            m = re.match(r"Due (\d+:\d+ [AP]M): (.+)", item)
            if m and today <= day <= week:
                soon += 1
                when = "today" if day == today else "tomorrow" if \
                    day == today + datetime.timedelta(days=1) else day.strftime("%A")
                lines.append("%s, due %s at %s" % (m[2], when, m[1].replace(":00", "")))
        return lines, soon, late

    @staticmethod
    def school_order(line):
        return 0 if line.startswith(("MISSING", "PAST DUE")) else 1


def _brief():
    provider()                              # Sorry when there is no calendar
    return _Brief()


# --- calendar: adding ----------------------------------------------------------


def parse_event(text):
    """Spoken words -> (title, date, time or None), read by the local model."""
    now = datetime.datetime.now()
    days = ", ".join("%s = %s" % ((now + datetime.timedelta(days=i)).strftime("%A"),
                                  (now + datetime.timedelta(days=i)).date().isoformat())
                     for i in range(1, 8))
    body = {"model": commands.MODEL, "stream": False, "think": False, "format": "json",
            "options": {"temperature": 0, "num_ctx": commands.NUM_CTX, "num_predict": 80},
            "messages": [
                {"role": "system", "content":
                 "Extract a calendar event from what the user said. Today is "
                 "%s (%s); tomorrow is the first of the coming days: %s. Reply with JSON only: "
                 '{"title": short title in title case, "date": "YYYY-MM-DD", '
                 '"time": "HH:MM" in 24-hour time or null if no time was '
                 "said}. A date with no year is the next time it comes up; 'the "
                 "5th' with no month is the next 5th after today. Times with "
                 "no am/pm between 1 and 7 are in the afternoon."
                 % (now.strftime("%A"), now.date().isoformat(), days)},
                {"role": "user", "content": text}]}
    out = json.loads(llm.chat(body, 30)
                     ["message"]["content"])
    day = datetime.date.fromisoformat(out["date"])
    # "on the 5th" with no month: the small model guesses badly, so work
    # it out here: the next 5th from today
    nth = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)\b", text.lower())
    if nth and not re.search(r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|"
                             r"nov|dec)[a-z]*\b", text.lower()):
        want, probe = int(nth[1]), now.date()
        for _ in range(62):
            if probe.day == want:
                day = probe
                break
            probe += datetime.timedelta(days=1)
    at = (datetime.datetime.strptime(out["time"], "%H:%M").time()
          if out.get("time") else None)
    title = re.sub(r"\s+", " ", str(out["title"])).strip()
    if not title:
        raise ValueError("no title")
    return title, day, at


def write_event(title, day, at):
    """Add the event through the provider (after the user said yes)."""
    provider("add_event").add_event(title, day, at)


def spoken_when(day, at):
    out = day.strftime("%A %B %-d")
    return out + (at.strftime(" at %-I:%M %p").replace(":00", "") if at else "")


@action("Add an event to the user's calendar. Asks the user to confirm.",
        what="the event name, e.g. 'forgotten carols'",
        when="when, in the user's words, e.g. 'tonight at 5' or 'friday at 3pm'",
        needs=("planner",), confirm=True)
def add_event(what, when=""):
    provider("add_event")
    said = " ".join(x for x in (what, when) if x and x.strip())
    try:
        try:
            title, day, at = parse_event(said)
        except Exception:
            if not current().raw:
                raise
            title, day, at = parse_event(current().raw)   # spoken in one go ("add X friday at 3")
    except Sorry:
        raise
    except Exception:
        raise Sorry("I didn't get the day for that. Try: add dentist to my "
                    "calendar on Friday at 3")
    current().pending.update(kind="event", text=json.dumps(
        [title, day.isoformat(), at.strftime("%H:%M") if at else None]),
        at=time.monotonic())
    line = "Add %s on %s?" % (title, spoken_when(day, at))
    return persona.NAME, line, line


# --- calendar and school --------------------------------------------------

def day_of(text):
    """"tomorrow", "friday", "today" -> (date, how to say it)."""
    text, today = clean(text or ""), datetime.date.today()
    if "tomorrow" in text:
        return today + datetime.timedelta(days=1), "tomorrow"
    for i, name in enumerate(("monday", "tuesday", "wednesday", "thursday",
                              "friday", "saturday", "sunday")):
        if name in text:
            ahead = (i - today.weekday()) % 7 or 7
            return today + datetime.timedelta(days=ahead), "on " + name.capitalize()
    return today, "today"


@action("Say what is on the user's calendar on a day.",
        day="optional: today, tomorrow, or a weekday name",
        needs=("planner",))
def schedule(day="today"):
    brief = _brief()
    date, spoken = day_of(day)
    try:
        events, school = brief.calendar_facts(date)
    except Exception:
        raise Sorry("I can't read your calendar right now")
    due = [s for d, s in school if d == date and s.startswith("Due")]
    parts = []
    if events:
        parts.append("You have %d thing%s %s: %s." % (
            len(events), "" if len(events) == 1 else "s", spoken,
            "; ".join(events[:5])))
    else:
        parts.append("Nothing on your calendar %s." % spoken)
    try:
        rem = [r for r in planner_reminders() if r[0].date() == date]
    except Sorry:
        rem = []
    if rem:
        parts.append("Reminder%s: %s." % ("" if len(rem) == 1 else "s", "; ".join(
            "%s at %s" % (t, d.strftime("%-I:%M %p").replace(":00", "")) for d, t, _ in rem[:4])))
    if due:
        parts.append("%d assignment%s due." % (len(due),
                                               "" if len(due) == 1 else "s"))
    line = " ".join(parts)
    return "Calendar", line, re.sub(r" - ", ", ", line)


@action("Say what school work is due soon, missing or past due. Use for "
        "homework, assignments, 'what's due', 'what should I work on'.",
        needs=("planner",))
def homework():
    brief = _brief()
    today = datetime.date.today()
    try:
        _, school = brief.calendar_facts(today)
        lines, soon, late = brief.school_facts(school, today)
    except Exception:
        raise Sorry("I can't read your school work right now")
    if not lines:
        line = "Nothing is due and nothing is missing."
        return "School", line, line
    lines = sorted(lines, key=brief.school_order)
    head = []
    if late:
        head.append("%d missing or past due" % late)
    head.append("%d due this week" % soon if soon else "nothing due this week")
    say = "You have %s. " % " and ".join(head)
    say += " ".join(re.sub(r"\s*\(\d+ days away\)", "", l).replace(
        "MISSING:", "Missing:").replace("PAST DUE:", "Past due:") + "."
        for l in lines[:4])
    if len(lines) > 4:
        say += " And %d more." % (len(lines) - 4)
    return "School work", "\n".join(lines[:8]), say


@action("Say the user's current class grades.",
        needs=("planner",))
def grades():
    try:
        seen = dict(provider("grades").grades())
    except Sorry:
        raise
    except Exception:
        raise Sorry("I can't read your grades right now")
    if not seen:
        raise Sorry("I don't have any grades yet")
    shown = "\n".join("%s: %s" % (n, g) for n, g in seen.items())
    # "A94" reads better as "A, 94 percent"
    line = ". ".join("%s: %s" % (n, re.sub(r"^([A-FP][+-]?)(\d+)$",
                                           r"\1, \2 percent", g))
                     for n, g in seen.items()) + "."
    return "Grades", shown, line


def planner_reminders(about=""):
    """The provider's reminders due today or later, soonest first, as
    (local datetime, text, repeats); about: only those sharing a word."""
    try:
        rows = list(provider("reminders").reminders())
    except Sorry:
        raise
    except Exception:
        raise Sorry("I can't read your reminders right now")
    start = datetime.datetime.combine(datetime.date.today(), datetime.time())
    want = {w.rstrip("s") for w in key_words(about or "")} - {
        "remind", "reminder", "later", "today", "tonight", "tomorrow",
        "someone", "something", "saved", "save", "set"}
    out = []
    for d, text, repeats in rows:
        if d.tzinfo:
            d = d.astimezone().replace(tzinfo=None)
        text = re.sub(r"^reminder:\s*", "", (text or "").strip(), flags=re.I).strip().rstrip(".")
        if not text or d < start:
            continue
        if want and not want & {w.rstrip("s") for w in key_words(text)}:
            continue
        out.append((d, text[:1].upper() + text[1:], bool(repeats)))
    return sorted(out)


def spoken_reminder(d, text, repeats):
    today = datetime.date.today()
    day = ("today" if d.date() == today else "tomorrow"
           if d.date() == today + datetime.timedelta(days=1)
           else d.strftime("%A %B %-d"))
    at = d.strftime("%-I:%M %p").replace(":00", "")
    return "%s at %s: %s%s." % (day[:1].upper() + day[1:], at, text,
                                " (repeats)" if repeats else "")


@action("Say the reminders the user has set in their calendar app. Use for "
        "'what are my reminders', 'did my reminder save', 'check that reminder'.",
        about="optional: words from the reminder, e.g. 'email'",
        needs=("planner",))
def reminders(about=""):
    found = planner_reminders(about)
    if not found:
        raise Sorry("There's no reminder about that coming up" if
                    planner_reminders() else "You don't have any reminders coming up")
    head = ("You have %d reminders coming up. " % len(found)) if len(found) > 1 else ""
    said = head + " ".join(spoken_reminder(*r) for r in found[:5])
    return "Reminders", "\n".join(spoken_reminder(*r) for r in found[:8]), said


@action("Say what the user's next seven days look like: calendar events and school work "
        "due, day by day. For 'what does my week look like', 'what's coming up this week'.",
        needs=("planner",))
def week():
    """Built by code from the provider's calendar and school work: no model
    writes it, so nothing is made up."""
    brief = _brief()
    today = datetime.date.today()
    try:
        _, school = brief.calendar_facts(today)
        days = []
        for i in range(7):
            d = today + datetime.timedelta(days=i)
            events, _ = brief.calendar_facts(d)
            bits = [re.sub(r" \([^)]*\)$", "", e).replace(" - ", " ", 1) for e in events]
            for when, item in school:
                m = re.match(r"Due (\d+:\d+ [AP]M): (.+)", item)
                if when == d and m:
                    bits.append("%s due" % m[2])
            if bits:
                name = "Today" if i == 0 else "Tomorrow" if i == 1 else d.strftime("%A")
                days.append((name, bits))
    except Exception:
        raise Sorry("I can't read your calendar right now")
    late = sum(s.startswith(("MISSING", "PAST DUE")) for _, s in school)
    # something on most days (a chore, practice) is said once, not every day
    what = lambda b: re.sub(r"^\d{1,2}:\d{2} [AP]M |^all day ", "", b)
    seen = {}
    for _, bits in days:
        for w in {what(b) for b in bits}:
            seen[w] = seen.get(w, 0) + 1
    daily = [w for w, n in seen.items() if n >= 4]
    days = [(n, [b for b in bits if what(b) not in daily]) for n, bits in days]

    def merge(bits):                        # "X" at 7:30, 3:30 and 6:00 -> "X, 3 times"
        out, count = [], {}
        for b in bits:
            count[what(b)] = count.get(what(b), 0) + 1
        for b in bits:
            w = what(b)
            if count[w] > 1:
                if w not in out:
                    out.append(w)
                    out[-1] = "%s, %d times" % (w, count[w])
            else:
                out.append(b)
        return list(dict.fromkeys(out))
    days = [(n, merge(b)) for n, b in days if b]
    every = ("Every day: %s. " % " and ".join(daily)) if daily else ""
    if not days and every:
        return "This week", every.strip(), every.strip()
    if not days:
        line = "Nothing on the calendar and nothing due this week." + (
            " %d thing%s missing, though." % (late, "" if late == 1 else "s") if late else "")
        return "This week", line, line
    shown = every + "\n".join("%s: %s" % (n, "; ".join(b)) for n, b in days)
    said = every + " ".join("%s: %s." % (n, ", ".join(b[:2]) + (" and more" if len(b) > 2 else ""))
                    for n, b in days[:5])
    if len(days) > 5:
        said += " Plus %d more busy days." % (len(days) - 5)
    if late:
        said += " And %d missing assignment%s." % (late, "" if late == 1 else "s")
    return "This week", shown, said


# --- email (the provider's email(days), if it has one) ------------------------
_busy = threading.Lock()


def _spoken_mail(lines):
    """The digest lines as a few sentences: the count, what matters, the rest."""
    if not lines:
        return "Nothing new."
    head, rest = lines[0], lines[1:]
    important = [l for l in rest if not l.startswith(("Also:", "("))]
    out = [head.rstrip(".") + "."]
    for l in important[:3]:
        out.append(l.replace(" (unread)", ", unread").rstrip(".") + ".")
    if len(important) > 3:
        out.append("And %d more like that." % (len(important) - 3))
    also = [l for l in rest if l.startswith("Also:")]
    if also:
        out.append(also[0].rstrip(".") + ".")
    return " ".join(out)


def _check_mail(days):
    try:
        with jobs.timed("email"):           # how long it takes, for the next "checking"
            said = _spoken_mail(list(provider("email").email(days)))
    except Sorry as e:
        said = str(e) + "."
    except Exception as e:
        print("email: %r" % e, flush=True)
        said = "I couldn't check your email right now."
    finally:
        _busy.release()
    current().private_show = "Reading your email"   # spoken, never shown
    commands.notify(persona.NAME, said, say=said)


@action("Check the user's email inbox (read-only) and say what's new and what looks "
        "important. For 'check my email', 'any new email', 'what's in my inbox'.",
        days="optional: how many days back, default 1",
        needs=("planner", "email"))
def email_digest(days="1"):
    provider("email")
    try:
        days = max(1, min(14, int(str(days).strip() or 1)))
    except ValueError:
        days = 1
    if not _busy.acquire(blocking=False):
        raise Sorry("I'm already checking your email")
    current().spawn(_check_mail, days)       # its answer goes where the question came from
    line = "Checking your email." + (jobs.heads_up("email", quick=" One moment.")
                                     or " Give me a minute.")
    return persona.NAME, line, line
