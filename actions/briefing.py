"""What matters: a short spoken triage of the day, and the "welcome back"
when you return to the PC.

"What matters today?" -> the three things that need you soonest (an event
in the next couple of hours, a test, work due today, a reminder, an email
the planner's mail check marked as personal, school or security, missing
work), then who you've left on read (phone texts whose last message is
theirs, 1 to 72 hours old, from people in your contacts). All of it is
picked and ordered by code from the sources she already reads; no model
writes or ranks anything, so nothing is made up and nothing leaves the PC.
A source that isn't set up (no planner, no phone, no email) is skipped.

"Welcome back" (proactive.py, when the screens come back on / the PC is
unlocked after you were away a while, and "wake up" / "I'm back" by voice)
says what happened while you were gone (what the mode held back: Claude
finishing, messages, downloads) and what is coming up; the first return of
a morning gets the whole triage.

Part of commands.py: import commands, not this module; commands.py imports
it at its end and re-exports every name.
"""

import datetime
import re
import shutil
import threading
import time

import commands
import jobs
import persona
from commands import action, current, Sorry
from actions.planner import _brief, planner_reminders, provider


MOST = 3                        # things named in a brief
SOON_H = 2                      # an event this many hours away is "soon"
READ_MIN_H, READ_MAX_H = 1, 72  # a text unanswered this long is "left on read"
MAIL_WAIT = 120                 # seconds an email check may take at most
ORDINAL = ("First", "Second", "Third", "Fourth", "Fifth")
MAIL_KINDS = {"personal": 5.0, "school": 5.1, "security": 5.2}


def class_name(cls):
    """Everyday name for a class: settings "school": {"class_names":
    {"Honors Biology 2 A": "Biology"}}, else the name without a trailing
    section letter ("World Hist A" -> "World Hist")."""
    names = (commands.settings.section("school") or {}).get("class_names") or {}
    return names.get(cls) or re.sub(r"\s+[A-D]$", "", cls or "")


def school_items(today):
    """The provider's school work as [(class, kind, name, day, clock)],
    kind test / missing / late / due."""
    out = []
    for day, item in _brief().calendar_facts(today)[1]:
        m = re.match(r"(TEST|MISSING|PAST DUE|Due)(?: (\d+:\d+ [AP]M))?: (.*?)(?: \(([^()]*)\))?$", item)
        if m:
            kind = {"TEST": "test", "MISSING": "missing", "PAST DUE": "late", "Due": "due"}[m[1]]
            out.append((m[4] or "", kind, m[3].strip(), day, m[2]))
    return out


def _clock(t):
    return t.strftime("%-I:%M %p").replace(":00", "")


def _event_time(event, day):
    m = re.match(r"(\d{1,2}:\d{2} [AP]M) - (.+)$", event)
    if not m:
        return None, None
    at = datetime.datetime.combine(day, datetime.datetime.strptime(m[1], "%I:%M %p").time())
    return at, re.sub(r" \([^)]*\)$", "", m[2]).strip()


def _in(minutes):
    if minutes < 60:
        return "in %d minute%s" % (minutes, "" if minutes == 1 else "s")
    h = round(minutes / 60)
    return "in about %s hour%s" % ("an" if h == 1 else h, "" if h == 1 else "s")


def candidates(now, events=(), school=(), reminders=(), mail=None, held=()):
    """Everything worth a mention, as (rank, spoken) pairs; lower rank =
    needs you sooner. Pure: the sources are passed in (tests feed fakes).
    events: today's calendar lines; school: planner.school_items();
    reminders: (datetime, text, repeats); mail: the planner's email digest
    lines or None; held: modes.kept() items."""
    today = now.date()
    out = []
    for e in events:
        at, name = _event_time(e, today)
        if at is None or at < now:
            continue
        minutes = int((at - now).total_seconds() // 60)
        if minutes <= SOON_H * 60:
            out.append((0 + minutes / 1000, "%s at %s, %s" % (name, _clock(at), _in(minutes))))
        else:
            out.append((7 + minutes / 10000, "%s at %s" % (name, _clock(at))))
    late = 0
    for cls, kind, name, day, clock in school:
        who = class_name(cls) if cls else ""
        if kind in ("missing", "late"):
            late += 1
        elif kind == "test" and day == today:
            out.append((1, "%s test today%s" % (who or "A", ": " + name if name else "")))
        elif kind == "test" and day == today + datetime.timedelta(days=1):
            out.append((3, "%s test tomorrow%s" % (who or "A", ": " + name if name else "")))
        elif kind == "due" and day == today:
            out.append((2, "%s is due today%s%s" % (
                name, " at " + clock.replace(":00", "") if clock else "",
                " for " + who if who else "")))
    for d, text, _ in reminders:
        if d.date() == today and d >= now:
            out.append((4 + (d - now).total_seconds() / 1e6, "a reminder at %s: %s" % (_clock(d), text)))
    for line in mail or ():
        m = re.match(r"(personal|school|security): (.+?) - (.+)$", line.strip(), re.I)
        if m and len([r for r, _ in out if 5 <= r < 6]) < 2:
            who = re.sub(r"\s*<[^>]*>", "", m[2]).strip().strip('"')
            out.append((MAIL_KINDS[m[1].lower()], "an email from %s: %s" % (who, m[3].strip())))
    if late:
        out.append((6, "%d missing assignment%s" % (late, "" if late == 1 else "s")))
    waiting = [k for k in held if k.get("kind") == "waiting"]
    if waiting:
        out.append((1.5, re.sub(r"\.$", "", waiting[-1]["line"])))
    return sorted(out)


def _join(names):
    names = list(names)
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def spoken(items, on_read=(), most=MOST, empty="Nothing needs you right now."):
    """The brief as she says it."""
    picked = [s for _, s in items[:most]]
    if not picked:
        line = empty
    elif len(picked) == 1:
        line = "One thing matters: %s" % _end(_up(picked[0]))
    else:
        line = "%s things matter. %s" % (
            {2: "Two", 3: "Three"}.get(len(picked), str(len(picked))),
            " ".join("%s, %s" % (ORDINAL[i], _end(picked[i])) for i in range(len(picked))))
    if on_read:
        names = list(on_read)
        line += " You've left %s on read." % _join(names[:3] + (
            ["%d more" % (len(names) - 3)] if len(names) > 3 else []))
    return line


def _up(s):
    return s[:1].upper() + s[1:]


def _end(s):
    """A sentence's full stop, unless it already ends in one (a subject line "Lunch?")."""
    s = s.rstrip()
    return s if s[-1:] in ".!?…" else s + "."


# --- the sources ----------------------------------------------------------------

def left_on_read(now=None, wait=6.0):
    """First names of contacts whose text is the newest message in a
    one-to-one conversation, READ_MIN_H..READ_MAX_H hours old (you haven't
    answered). Needs KDE Connect sharing SMS and contacts; [] when not.
    Only who, never what they wrote."""
    import texts
    if not shutil.which("kdeconnect-cli"):
        return []
    now = now or time.time()
    try:
        dev = texts.device()
        # the PC only knows conversations the phone has sent it lately: ask
        # for all of them, and give them a few seconds to come in
        texts._bus("call", texts.SERVICE, texts._path(dev), texts.CONV,
                   "requestAllConversationThreads")
        end, seen, still = time.monotonic() + wait, -1, 0
        while time.monotonic() < end:
            time.sleep(0.5)
            got = texts.threads(dev)
            still = still + 1 if len(got) == seen else 0
            seen = len(got)
            if seen and still >= 3:
                break
        people = texts.contacts(dev)
    except Exception as e:
        print("left on read: %r" % e, flush=True)
        return []
    return unanswered(got, people, now)


def unanswered(threads, people, now):
    """The pure part of left_on_read: threads = texts.threads() dicts."""
    import texts
    by_number = {}
    for name, numbers in people:
        for n in numbers:
            by_number[texts.digits(n)] = name
    newest = {}
    for m in threads:
        if m["thread"] not in newest or m["date"] > newest[m["thread"]]["date"]:
            newest[m["thread"]] = m
    out = []
    for m in sorted(newest.values(), key=lambda m: -m["date"]):
        if len(m["to"]) != 1 or m["type"] != 1:          # 1 = received, 2 = sent
            continue
        hours = (now * 1000 - m["date"]) / 3.6e6
        name = by_number.get(texts.digits(m["to"][0]))
        if name and READ_MIN_H <= hours <= READ_MAX_H:
            first = name.split()[0]
            if first not in out:
                out.append(first)
    return out


def _has(fn):
    try:
        return hasattr(provider(), fn)
    except Sorry:
        return False


class Mail:
    """The planner's email digest, checked in the background (it runs a
    local model, which can take a minute to load)."""

    def __init__(self):
        self.lines, self.done = None, threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        try:
            with jobs.timed("email"):
                self.lines = list(provider("email").email(1))
        except Exception as e:
            print("what matters: email: %r" % e, flush=True)
        finally:
            self.done.set()

    def wait(self, seconds):
        self.done.wait(max(0.0, seconds))
        return self.done.is_set()

    def items(self, now, notes):
        """(rank, spoken) for the emails that matter; a sign-out goes in notes."""
        lines = self.lines or []
        if lines and "signed you out" in lines[0]:
            notes.append(lines[0])
            return []
        return candidates(now, mail=lines)


def mail_lines(wait=MAIL_WAIT):
    """The planner's email digest lines, or None (no email set up, or it
    didn't answer in time)."""
    if not _has("email"):
        return None
    m = Mail()
    m.wait(wait)
    return m.lines


def gather(now=None, phone=True, held=None):
    """(items, on_read) from every source that is set up, except email
    (Mail: slower)."""
    import modes
    now = now or datetime.datetime.now()
    events, school, rems = [], [], []
    reader = {}
    if phone:                               # the phone is slow to answer: alongside the rest
        t = threading.Thread(target=lambda: reader.update(names=left_on_read()), daemon=True)
        t.start()
    if _has("events") or _has("assignments"):
        try:
            events = _brief().calendar_facts(now.date())[0]
        except Exception as e:
            print("what matters: calendar: %r" % e, flush=True)
        try:
            school = school_items(now.date())
        except Exception as e:
            print("what matters: school: %r" % e, flush=True)
    if _has("reminders"):
        try:
            rems = planner_reminders()
        except Exception:
            pass
    if phone:
        t.join(12)
    held = modes.kept() if held is None else held
    return candidates(now, events, school, rems, None, held), reader.get("names", [])


# --- the actions ------------------------------------------------------------------

_busy = threading.Lock()
MAIL_FIRST = 20                 # seconds the brief waits for email before it speaks


def _brief_now(mail=True):
    start, later, s = time.monotonic(), None, current()
    try:
        box = Mail() if mail else None
        items, on_read = gather()
        notes = []
        if box and box.wait(MAIL_FIRST - (time.monotonic() - start)):
            items = sorted(items + box.items(datetime.datetime.now(), notes))
        elif box:
            later = box                     # said when it comes
        said = spoken(items, on_read) + "".join(" " + n for n in notes)
        if later:
            said += " Your email is still being checked; I'll tell you if anything there matters."
        n = min(len(items), MOST)
        shown = "What matters: %d thing%s" % (n, "" if n == 1 else "s")
        if on_read:
            shown += ", %d text%s waiting on you" % (len(on_read), "" if len(on_read) == 1 else "s")
        jobs.record("what matters" + ("" if mail else " quick"), time.monotonic() - start)
    except Exception as e:
        print("what matters: %r" % e, flush=True)
        said = shown = "I couldn't put that together right now."
    finally:
        _busy.release()
    s.private_show = shown                  # names and subjects are said, not shown
    commands.notify(persona.NAME, shown, say=said)
    if later and later.wait(MAIL_WAIT):
        notes = []
        found = [x for _, x in later.items(datetime.datetime.now(), notes)]
        if found or notes:
            line = _end("In your email: %s" % "; and ".join(found)) if found else notes[0]
            s.private_show = "Your email"
            commands.notify(persona.NAME, "Your email", say=line)


@action("Say the few things that matter most today: events coming up soon, tests, "
        "work due today, reminders, important emails, who the user has left on read. "
        "For 'what matters today', 'what's important', 'brief me', 'triage my day'.")
def what_matters():
    if not _busy.acquire(blocking=False):
        raise Sorry("I'm already on it")
    mail = _has("email")
    current().spawn(_brief_now, mail)        # the phone and email take a few seconds
    line = "Looking." + jobs.heads_up("what matters" + ("" if mail else " quick"),
                                      15 if mail else 6, quick=" One moment.")
    return persona.NAME, line, line


def welcome_line(held, items, on_read, away=None, morning=False, short=False):
    """What she says when you come back. held: modes.kept() items from
    while you were gone; away: seconds gone (None = asked by voice).
    Returns (said, offers the held lines); said is "" when she noticed
    you come back by herself and there is nothing to tell."""
    import modes
    parts = ["Good morning." if morning else "Welcome back."]
    what = modes.summary(held)
    offer = False
    if what:
        if short:                           # focus mode: they keep until you're done
            parts.append("While you were away: %s." % what)
        else:
            parts.append("While you were away: %s. Want to hear %s?" % (
                what, "it" if len(held) == 1 else "them"))
            offer = True
    if morning:
        parts.append(spoken(items, on_read, empty="Nothing urgent today."))
    else:
        soon = [s for r, s in items if r < 4][:1]
        if soon:
            parts.append(_end("Coming up: %s" % soon[0]))
        if on_read and not offer:
            parts.append("You've left %s on read." % _join(on_read[:3]))
    if len(parts) == 1:
        if away is not None:                # noticed by itself: nothing to say, so nothing said
            return "", False
        parts.append("All quiet.")
    return " ".join(parts), offer


@action("(rules only) The user is back at the PC ('wake up', 'I'm back', 'I'm home'): "
        "welcome them and say what happened while they were away and what's next.")
def welcome_back():
    import modes
    held = modes.kept()
    morning = 4 <= datetime.datetime.now().hour < 12
    try:
        items, on_read = gather(held=held)
    except Exception as e:
        print("welcome back: %r" % e, flush=True)
        items, on_read = [], []
    said, offer = welcome_line(held, items, on_read, morning=morning)
    if offer:
        current().pending.clear()
        current().pending.update(kind="digest", text="", at=time.monotonic())
    current().private_show = "Welcome back"
    return persona.NAME, "Welcome back", said
