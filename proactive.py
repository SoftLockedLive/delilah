"""She speaks first: things worth a heads-up without being asked.

  calendar   "Dentist in ten minutes." (timed events on today's calendar)
  downloads  "Download finished: <name>." (new files in ~/Downloads)
  claude     "Claude's done." every time a Claude Code session finishes a
             turn (or only turns over two minutes, or never), optionally
             with a short gist; "Claude needs your OK" on a permission prompt
  notify     reads desktop notifications out loud: from the apps you pick
             (messages, by default), from every app, or none
  welcome    "Welcome back" when you return after a while (the screens come
             on again, the PC is unlocked): what happened while you were
             gone and what's next; the first return of a morning gets the
             day's triage (actions/briefing.py). While you're away the
             other heads-ups wait for it instead of talking to an empty room.

The settings are "heads_up" in ~/.config/delilah/settings.json (settings.py
lists them), changed in settings.json or by voice ("stop telling me about
downloads"). Nothing is said while the screens are off or the quiet file
exists; a Claude heads-up missed that way is said when the screens come back.
What gets said also depends on the mode (modes.py: normal / gaming / focus /
quiet, gaming by itself while a game runs): deliver() asks it.
Claude Code tells her through its hooks (claude_hook.py, wired up in
~/.claude/settings.json); sessions started before the hooks existed are
still caught by watching their transcripts. Runs as a thread inside the
service (delilah.py starts it); it only reads, and costs next to nothing.
"""

import datetime
import json
import os
import re
import threading
import time

import adapters
import claudecode
import commands
import modes
import persona
import settings as config
import voice

RUN = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
EVENTS = os.path.join(RUN, "delilah-claude-events.jsonl")
APPS_SEEN = config.path("notify-apps.json")
DEFAULTS = {"calendar": True, "downloads": True, "claude": True,
            "notifications": True, "welcome": True}   # what heads_up() can switch
DOWNLOADS = os.path.expanduser("~/Downloads")
PARTIAL = (".part", ".crdownload", ".tmp", ".download", ".partial", ".!qb")
HEADS_UP = 10                   # minutes before a calendar event
CLAUDE_MIN = 120                # seconds a turn must take to be announced


def settings():
    return config.heads_up()


def switch(what, on):
    """A voice on/off. "claude" on = every turn; "notifications" on = the
    picked apps (their list stays as it was)."""
    if what == "claude":
        config.change_heads_up(claude="every" if on else "off")
    elif what == "notifications":
        config.change_heads_up(notifications="some" if on else "off")
    else:
        config.change_heads_up(**{what: bool(on)})


def awake():
    """Someone could be there to hear it: a screen is on, sound isn't off.
    (Screens are only checked on Hyprland; elsewhere they count as on.)"""
    if os.path.exists(voice.OFF):
        return False
    try:
        screens = adapters.desktop().monitors()
    except ValueError:
        return True
    if not screens:
        return True
    return any(m.get("dpmsStatus", True) for m in screens)


def locked():
    """The screen locker is up (hyprlock, swaylock)."""
    return bool(commands.sh("pgrep", "-x", "hyprlock|swaylock").strip())


def present():
    """The user is at the PC: a screen is on and it isn't locked."""
    return awake() and not locked()


def say(line, stay=False, show=None, blip=False):
    """Say a heads-up. False if nobody could hear it (screens off).
    blip: the usual notification blip first, so it isn't missed."""
    if not awake():
        print("proactive (not said, screens off): %s" % line, flush=True)
        return False
    while voice.speaking():                 # never talk over herself
        time.sleep(0.3)
    print("proactive: %s" % line, flush=True)
    if blip:
        commands.cue_sound()
        time.sleep(0.35)                    # let the blip finish first
    commands.notify(persona.NAME, show or line, say=line)
    if stay:
        commands.stay(claude_only=stay == "claude")   # "read it" needs no name
    return True


def deliver(kind, line, show=None, blip=False, stay=False, ask=None):
    """A heads-up, as the mode wants it (modes.POLICY): said, said short
    (no blip, no listening after), asked about first, or kept for later.
    ask: what to say instead when the mode asks first ("Message from Sam")."""
    how = modes.policy(kind)
    if how == "keep" or (settings()["welcome"] and not present()):
        # (away from the PC: kept for the welcome back, not said to an empty room)
        print("proactive (kept, %s): %s" % (
            "%s mode" % modes.current() if how == "keep" else "away", line), flush=True)
        modes.keep(kind, line, show)
        return True
    if how == "ask" and ask:
        return ask_first(kind, ask, line, show)
    if how == "short":
        return say(line, show=show)
    return say(line, stay=stay, show=show, blip=blip)


def ask_first(kind, intro, line, show=None):
    """'Message from Sam. Want to hear it?' and she listens (no name needed)
    for a yes; commands.answer_pending reads it. Kept in the digest too, so
    an unanswered one is still there for "what did I miss"."""
    modes.keep(kind, line, show)
    offer = commands.PENDING
    if offer.get("kind") == "read note" and time.monotonic() - offer["at"] < 60:
        offer["lines"].append(line)          # another while she waits: one yes reads both
        offer["at"] = time.monotonic()
        return True
    if offer or commands.FOLLOW_UP.is_set() or time.monotonic() - commands._convo_at < 45:
        return True                         # you're talking with her: don't cut in
    if not say(intro.rstrip(".") + ". Want to hear it?", show=intro):
        return False
    commands.PENDING.clear()
    commands.PENDING.update(kind="read note", text="", lines=[line], at=time.monotonic())
    commands.stay()
    return True


def mode_changed(old, new):
    """Said when the mode in force changes (a game starts/stops, the page)."""
    commands.status(mode=new)
    if new == "gaming":
        say("Gaming mode. I'll ask before reading messages.")
    elif old in ("gaming", "quiet", "focus") and new == "normal":
        what = modes.summary()
        if not what:
            say("Back to normal.")
            return
        if say("Back to normal. You missed %s. Want to hear it?" % what,
               show="You missed " + what):
            commands.PENDING.clear()
            commands.PENDING.update(kind="digest", text="", at=time.monotonic())
            commands.stay()
    elif new == "focus":
        say("Focus mode. I'll keep messages for later.")
    # quiet: says nothing, that's the point


# --- welcome back -------------------------------------------------------------

AWAY_MIN = 10 * 60              # gone this long gets a welcome (or less, if something waited)
MORNING = (4, 12)               # the first return in these hours after...
MORNING_AWAY = 3 * 3600         # ...this long away gets the day's triage


class Presence:
    """Notices you leave (screens off, or locked) and come back."""

    def __init__(self):
        self.away_since = None
        self.back = 0
        self.morning_on = None              # the day the morning triage was said
        self.on_read = (None, set())        # (day, names said): each name once a day

    def poll(self, here):
        """Seconds you were away, once, when you have just come back."""
        if not here:
            if self.away_since is None:
                self.away_since = time.time()
            self.back = 0
            return None
        if self.away_since is None:
            return None
        self.back += 1
        if self.back < 2:                   # a moment to settle (the unlock, a screen waking)
            return None
        gone, self.away_since = time.time() - self.away_since, None
        return gone

    def welcome(self, gone, now=None):
        """Say the welcome back (in its own thread: the phone and email
        take a few seconds)."""
        now = now or datetime.datetime.now()
        how = modes.policy("welcome")
        held = [k for k in modes.kept() if k["at"] >= time.time() - gone - 5]
        if how == "keep" or (gone < AWAY_MIN and not held):
            return False
        morning = (MORNING[0] <= now.hour < MORNING[1] and gone >= MORNING_AWAY
                   and self.morning_on != now.date())
        if morning:
            self.morning_on = now.date()
        threading.Thread(target=self._welcome, args=(gone, held, morning, how), daemon=True).start()
        return True

    def _welcome(self, gone, held, morning, how):
        try:
            items, on_read = commands.gather(held=held)
        except Exception as e:
            print("welcome: %r" % e, flush=True)
            items, on_read = [], []
        today = datetime.date.today()
        told = self.on_read[1] if self.on_read[0] == today else set()
        on_read = [n for n in on_read if n not in told]
        if commands.FOLLOW_UP.is_set() or time.monotonic() - commands._convo_at < 45:
            return                          # you're already talking with her
        said, offer = commands.welcome_line(held, items, on_read, away=gone,
                                            morning=morning, short=how == "short")
        if not said or not present():
            return
        commands.VOICE.private_show = "Welcome back"   # names are said, not shown
        if not say(said, show="Welcome back"):
            commands.VOICE.private_show = None
            return
        self.on_read = (today, told | set(on_read))
        if offer:
            commands.PENDING.clear()
            commands.PENDING.update(kind="digest", text="", at=time.monotonic())
            commands.stay()
        if morning:                         # the email check is slower: said after
            lines = commands.mail_lines()
            mail = [s for r, s in commands.candidates(datetime.datetime.now(), mail=lines)
                    if 5 <= r < 6]
            if mail and modes.policy("welcome") != "keep" and present():
                end = time.monotonic() + 90         # not over an answer to her question
                while (voice.speaking() or commands.FOLLOW_UP.is_set()) and time.monotonic() < end:
                    time.sleep(0.5)
                commands.VOICE.private_show = "Your email"
                if not say(modes.sentence("In your email: %s" % "; and ".join(mail)), show="Your email"):
                    commands.VOICE.private_show = None


# --- calendar ---------------------------------------------------------------

def due_events(now, told):
    """Lines for events starting about HEADS_UP minutes from now."""
    try:
        events, _ = commands._brief().calendar_facts(now.date())
    except Exception:
        return []
    out = []
    for event in events:                    # "3:00 PM - Dentist (place)"
        m = re.match(r"(\d{1,2}:\d{2} [AP]M) - (.+)$", event)
        if not m:
            continue
        at = datetime.datetime.combine(
            now.date(), datetime.datetime.strptime(m[1], "%I:%M %p").time())
        minutes = (at - now).total_seconds() / 60
        key = (now.date().isoformat(), event)
        if 0 < minutes <= HEADS_UP and key not in told:
            told.add(key)
            name = re.sub(r" \([^)]*\)$", "", m[2])
            out.append("Heads up. %s in %d minute%s." % (
                name, round(minutes), "" if round(minutes) == 1 else "s"))
    return out


# --- nudges (phase 6) ------------------------------------------------------------

NUDGE_AFTER = 90 * 60           # playing this long...
NUDGE_HOURS = (19, 23.5)        # ...in the evening...
NUDGE_MAX = 2                   # ...at most this many a night


def say_hours(seconds):
    h = seconds / 3600
    return "an hour and a half" if 1.25 <= h < 1.75 else "two hours" if h < 2.25 else \
        "%s hours" % ({3: "three", 4: "four", 5: "five"}.get(round(h), round(h)))


def due_tonight(now, told):
    """'You've been playing two hours, and X is due at 11:59.' once per
    assignment, only while a game has run NUDGE_AFTER in the evening."""
    hour = now.hour + now.minute / 60
    if not (NUDGE_HOURS[0] <= hour <= NUDGE_HOURS[1]) or modes.playing_for() < NUDGE_AFTER:
        return None
    today = now.date().isoformat()
    if sum(1 for k in told if k[0] == "nudge" and k[1] == today) >= NUDGE_MAX:
        return None
    try:
        _, school = commands._brief().calendar_facts(now.date())
    except Exception:
        return None
    for day, item in school:
        m = re.match(r"Due (\d+:\d+ [AP]M): (.+)", item)
        key = ("nudge", today, item)
        if day == now.date() and m and key not in told:
            told.add(key)
            return "You've been playing for %s, and %s is due at %s." % (
                say_hours(modes.playing_for()), m[2], m[1].replace(":00", ""))
    return None


# --- downloads ----------------------------------------------------------------

def listing():
    out = {}
    try:
        for entry in os.scandir(DOWNLOADS):
            if entry.is_file() and not entry.name.startswith("."):
                out[entry.name] = entry.stat().st_size
    except OSError:
        pass
    return out


def spoken_name(name):
    stem = os.path.splitext(name)[0]
    stem = re.sub(r"[_\-.]+", " ", stem)
    stem = re.sub(r"\(\d+\)$|\b[0-9a-f]{12,}\b", "", stem).strip()
    return stem[:60] or "a file"


class Downloads:
    def __init__(self):
        self.known = listing()
        self.growing = {}                   # name -> size last time

    def finished(self):
        now, done = listing(), []
        for name, size in now.items():
            if name in self.known or name.lower().endswith(PARTIAL):
                continue
            # a partial file beside it means the browser is still writing
            if any(other.startswith(name) and other.lower().endswith(PARTIAL)
                   for other in now):
                continue
            if size and self.growing.get(name) == size:
                done.append(name)           # same size twice: it's complete
            else:
                self.growing[name] = size
        for name in done:
            self.known[name] = now[name]
            self.growing.pop(name, None)
        self.known = {n: s for n, s in self.known.items() if n in now}
        return done


# --- Claude Code ----------------------------------------------------------------

LONG = 120                      # seconds: a "long" turn


class Claude:
    """Finished turns and permission prompts from every Claude Code session.
    The hook file is the main source; transcripts written to lately are
    watched too (sessions started before the hooks), and each turn is told
    once, keyed by the prompt it answers."""

    def __init__(self):
        self.told = set()
        self.ends = {}                      # transcript -> last turn id seen
        self.offset = os.path.getsize(EVENTS) if os.path.exists(EVENTS) else 0
        self.missed = None                  # a line said while nobody heard
        self.asks = {}                      # path -> when a prompt was told
        self.mtimes = {}                    # path -> mtime when last read
        for path in claudecode.recent_transcripts(240):
            self.mtimes[path] = os.path.getmtime(path)
            self.ends[path] = self._turn_id(path)

    @staticmethod
    def _turn_id(path):
        try:
            turn = claudecode.last_turn(path)
        except OSError:
            return None
        return turn and turn["id"]

    def events(self):
        try:
            size = os.path.getsize(EVENTS)
        except OSError:
            return []
        if size < self.offset:              # trimmed: start at the top
            self.offset = 0
        if size == self.offset:
            return []
        with open(EVENTS) as f:
            f.seek(self.offset)
            data = f.read()
        self.offset += len(data.encode())
        out = []
        for line in data.splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
        return out

    def lines(self, on):
        """What to say now: a list of (spoken, shown) pairs."""
        out = []
        if self.missed and awake() and modes.policy(self.missed[0]) != "keep":
            out.append(self.missed)
            self.missed = None
        hooked = set()
        for e in self.events():
            path = e.get("path") or ""
            if e.get("event") == "Stop" and path:
                hooked.add(path)
            elif e.get("event") == "Notification" and on["claude_waiting"] \
                    and on["claude"] != "off" and e.get("kind") not in (
                        "idle_prompt", "auth_success"):
                if time.time() - self.asks.get(path, 0) > 20:
                    self.asks[path] = time.time()
                    where = self._where(claudecode.started_in(path) or e.get("cwd"))
                    msg = (e.get("message") or "").strip().rstrip(".")
                    if not msg.lower().startswith("claude"):
                        msg = "Claude needs you%s%s" % (where, ": " + msg if msg else "")
                    elif where:
                        msg += where
                    out.append(("waiting", msg + ".", "Claude needs you" + where))
        # the watcher: a transcript that changed and has been still for a
        # moment (the hook says so at once). One seen for the first time is
        # only noted: its last turn is old news.
        now = time.time()
        check = set(hooked)
        for path in claudecode.recent_transcripts(20):
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                continue
            if path not in self.ends and path not in hooked:
                self.mtimes[path] = mtime
                self.ends[path] = self._turn_id(path)
                continue
            if mtime != self.mtimes.get(path) and now - mtime > 2.5:
                check.add(path)
        for path in check:
            try:
                self.mtimes[path] = os.path.getmtime(path)
                turn = claudecode.last_turn(path)
            except OSError:
                continue
            if not turn or turn["id"] == self.ends.get(path) or turn["id"] in self.told:
                if turn:
                    self.ends[path] = turn["id"]
                continue
            self.ends[path] = turn["id"]
            self.told.add(turn["id"])
            asked = commands.CLAUDE_ASKED[0] and now - commands.CLAUDE_ASKED[0] < 3600
            if on["claude"] == "off" and not asked:
                continue
            if on["claude"] == "long" and not asked and (LONG if turn["took"] is None else turn["took"]) < LONG:
                continue
            commands.CLAUDE_ASKED[0] = 0
            claudecode.LAST_DONE.update(path=path, at=now)
            turn["cwd"] = claudecode.started_in(path) or turn["cwd"]
            # something you asked through her counts as "needs you": said
            # even in gaming mode (short)
            out.append(("waiting" if asked else "claude",) + self._done(turn, on))
        return out

    @staticmethod
    def _where(cwd):
        home = os.path.expanduser("~")
        if not cwd or os.path.realpath(cwd) == home:
            return ""
        return " in " + re.sub(r"[_\-.]+", " ", os.path.basename(cwd.rstrip("/")))

    def _done(self, turn, on):
        head = persona.say("Claude has replied").rstrip(".") + self._where(turn["cwd"]) + "."
        if on["claude_read"] == "summary" and turn["text"]:
            gist = commands.summarize(claudecode.to_speech(turn["text"]))
            return head + " " + gist, head
        return head, head

    def tell(self, on):
        for kind, spoken, shown in self.lines(on):
            if not deliver(kind, spoken, show=shown, blip=True, stay="claude"):
                self.missed = (kind, "While you were away: " + spoken, shown)


# --- desktop notifications -------------------------------------------------------

NEVER = {"delilah"}                         # her own lines (and her name: see wanted())
TAGS = re.compile(r"<[^>]+>")
BURST = 3                                   # read at most this many per 30 s
SPOKEN_APP = {"vesktop": "Discord", "kde connect": "Phone", "kdeconnect": "Phone",
              "notify-send": ""}


class Notifications:
    def __init__(self):
        self.last = max([n["id"] for n in self.current()] or [0])
        self.recent = []                        # times read lately
        self.seen = {}

    @staticmethod
    def current():
        return adapters.notify().recent()

    def remember(self, app):
        """Apps that notified lately, for the page's list to pick from."""
        if app.lower() in NEVER:
            return
        if app not in self.seen:
            try:
                with open(APPS_SEEN) as f:
                    self.seen = json.load(f)
            except (OSError, ValueError):
                self.seen = {}
        self.seen[app] = int(time.time())
        tmp = APPS_SEEN + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.seen, f)
        os.replace(tmp, APPS_SEEN)

    def wanted(self, n, on):
        app = n.get("app_name") or ""
        if app.lower() in NEVER | {persona.NAME.lower()} or on["notifications"] == "off":
            return False
        if app == "kitty" and "claude" in (n.get("summary") or "").lower():
            return False                        # Claude heads-ups cover these
        if on["notifications"] == "all":
            return True
        return app.lower() in {a.lower() for a in on["notify_apps"]}

    def lines(self, on):
        new = sorted((n for n in self.current() if n.get("id", 0) > self.last),
                     key=lambda n: n["id"])
        if not new:
            return []
        self.last = new[-1]["id"]
        now = time.time()
        self.recent = [t for t in self.recent if now - t < 30]
        out, skipped = [], 0
        for n in {x["id"]: x for x in new}.values():
            self.remember(n.get("app_name") or "")
            if not self.wanted(n, on):
                continue
            if len(self.recent) >= BURST:
                skipped += 1
                continue
            self.recent.append(now)
            out.append((self.spoken(n), self.intro(n)))
        if skipped:
            out.append(("And %d more notification%s." % (skipped, "" if skipped == 1 else "s"), None))
        return out

    @staticmethod
    def sender(n):
        """A phone text's sender: KDE Connect sends summary "Messages" and
        the body as "<b>Sam</b>\n...". (sender, rest of body) or (None, None)."""
        if (n.get("summary") or "").strip().lower() != "messages":
            return None, None
        body = n.get("body") or ""
        m = re.match(r"\s*<b>(.*?)</b>\s*(?::\s*)?(.*)", body, re.S) or \
            re.match(r"\s*([^\n:]{1,40}):?\n(.*)", body, re.S)
        if not m:
            return None, None
        return TAGS.sub("", m[1]).strip(), m[2]

    @staticmethod
    def intro(n):
        """Who it's from, without what it says: 'Text from Sam'."""
        who, _ = Notifications.sender(n)
        if who:
            return "Text from %s" % who
        app = n.get("app_name") or ""
        app = SPOKEN_APP.get(app.lower(), app)
        title = TAGS.sub("", n.get("summary") or "").strip()
        if not app:
            return title or "A notification"
        if not title or title.lower() == app.lower():
            return "A %s message" % app
        return "%s message from %s" % (app, title)

    @staticmethod
    def spoken(n):
        who, rest = Notifications.sender(n)
        if who:
            rest = re.sub(r"\s+", " ", TAGS.sub(" ", re.sub(r"<br\s*/?>", " ", rest))).strip()
            rest = re.sub(r"https?://\S+", "a link", rest)
            return "%s says: %s" % (who, rest[:300] + "…" if len(rest) > 300 else rest)
        app = n.get("app_name") or ""
        app = SPOKEN_APP.get(app.lower(), app)
        title = TAGS.sub("", n.get("summary") or "").strip()
        body = re.sub(r"\s+", " ", TAGS.sub(" ", n.get("body") or "")).strip()
        body = re.sub(r"https?://\S+", "a link", body)
        if not app:
            line = title or "A notification"
        else:
            line = app if not title or title.lower() == app.lower() else "%s: %s" % (app, title)
        if body:
            line += ". " + (body[:200] + "…" if len(body) > 200 else body)
        return line


SHOW_TEXTS_FOR = 15 * 60


def texts_timer(since):
    """"show my texts" doesn't stay on: hidden again after SHOW_TEXTS_FOR,
    when the PC locks or the screens go off. Returns when they were shown."""
    if not commands.texts_shown():
        return None
    since = since or time.time()
    if time.time() - since > SHOW_TEXTS_FOR:
        commands.hide_texts("15 minutes")
    elif not awake() or commands.sh("pgrep", "-x", "hyprlock").strip() \
            or commands.sh("pgrep", "-x", "swaylock").strip():
        commands.hide_texts("locked / screens off")
    else:
        return since
    return None


def run():
    modes.poll()
    commands.status(mode=modes.current())
    told, downloads = set(), Downloads()
    shown_since = None
    claude, notes = Claude(), Notifications()
    presence = Presence()
    tick = 0
    while True:
        time.sleep(2)
        tick += 1
        try:
            on = settings()
            if on["calendar"] and tick % 15 == 0:
                for line in due_events(datetime.datetime.now(), told):
                    deliver("calendar", line)
            if on.get("nudges", True) and tick % 30 == 7:
                line = due_tonight(datetime.datetime.now(), told)
                if line:
                    deliver("nudge", line)
            if tick % 3 == 0:
                done = downloads.finished()
                if on["downloads"] and done:
                    deliver("download", "Download finished: %s." % spoken_name(done[0])
                        if len(done) == 1 else "%d downloads finished." % len(done))
            if tick % 5 == 3:
                shown_since = texts_timer(shown_since)
            if tick % 5 == 1:
                changed = modes.poll()
                if changed:
                    mode_changed(*changed)
            if tick % 2 == 0:
                gone = presence.poll(present())
                if gone and on["welcome"]:
                    presence.welcome(gone)
            claude.tell(on)
            for line, intro in notes.lines(on):
                deliver("message", line, ask=intro)
        except Exception as e:              # a heads-up must never kill her
            print("proactive: %r" % e, flush=True)


def start():
    threading.Thread(target=run, daemon=True).start()
