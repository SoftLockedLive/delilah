"""Everything Delilah is allowed to do, and how spoken text maps onto it.

Each @action below is one thing it can do. Text is first matched against
RULES (instant, no AI). If no rule fits, the local model is shown the same
action list and may pick one. Nothing outside this file can be run.

To add a command: write an @action function, then add a line to RULES.

The @action functions live in actions/<topic>.py (pc, media, desktop,
info, planner, notes, claude, messages, assistant); this
file keeps the shared helpers and state, RULES and the matcher, the models
and handle(). It imports actions/ at its very end and re-exports every
name, so the rest of Delilah still uses commands.<name> for everything.
"""

import shlex
import shutil
import configparser
import datetime
import difflib
import glob
import html
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.error
import urllib.request

import adapters
import claudecode
import llm
import persona
import session
import settings
import texts
import voice
from session import current, use, Session

HOME = os.path.expanduser("~")
MODEL = settings.LOCAL["model"]              # use_brain() sets these before
NUM_CTX = 4096                               # every request she handles
AGENT = False                   # one model acts and talks (see brainconf.py)


def use_brain():
    """Point every model call at the brain that is set (llm.py picks it and
    falls back to the local one when it doesn't answer)."""
    global MODEL, NUM_CTX, AGENT
    conf = llm.target()
    MODEL, NUM_CTX, AGENT = conf["model"], llm.ctx(), llm.agent_wanted()
    if conf["kind"] == "ollama" and AGENT:  # the tool list alone is ~4000
        NUM_CTX = max(NUM_CTX, 8192)        # tokens: she needs the room
    texts.NUM_CTX = NUM_CTX
SINK = "@DEFAULT_AUDIO_SINK@"


def hypr(lua, legacy):
    """Run a window-manager dispatcher: a Lua one (hyprland.lua) or the old
    syntax (hyprland.conf), whichever the config takes (adapters/linux.py).
    Does nothing off Hyprland."""
    return adapters.desktop().dispatch(lua, legacy)


def on_hyprland():
    """Windows can be moved and placed here (Hyprland: its socket folder
    exists and hyprctl is here). The name stays for the callers and plugins."""
    return adapters.desktop().can_place_windows()


def user_command(name):
    """A shell command from settings "commands" (as an argv list), or None
    when it isn't set up on this PC."""
    cmd = (settings.section("commands").get(name) or "").strip()
    return shlex.split(os.path.expanduser(cmd)) if cmd else None


def launch(*cmd):
    """Start a program detached from her (through uwsm when the session
    uses it, so it gets its own systemd scope)."""
    return adapters.desktop().launch(*cmd)


def launch_desktop(desktop_id):
    """Start an app by its .desktop id."""
    return adapters.desktop().launch_desktop(desktop_id)


# Spoken name -> .desktop id, for names the app list wouldn't find. Apps
# are found by their own names already ("open firefox"); these are the
# other words people use. Add your own under "apps" in settings.json.
APP_ALIASES = {
    "browser": "firefox", "web browser": "firefox",
    "files": "org.gnome.Nautilus", "file manager": "org.gnome.Nautilus",
    "calculator": "org.gnome.Calculator",
    "volume mixer": "org.pulseaudio.pavucontrol",
}
APP_ALIASES.update({k.lower(): v for k, v in (settings.section("apps") or {}).items()})
# Where "search X for ..." goes. {} is the query.
SEARCH = {
    "web": "https://duckduckgo.com/?q={}",
    "youtube": "https://www.youtube.com/results?search_query={}",
    "images": "https://duckduckgo.com/?q={}&iax=images&ia=images",
    "maps": "https://www.google.com/maps/search/{}",
    "wikipedia": "https://en.wikipedia.org/w/index.php?search={}",
    "amazon": "https://www.amazon.com/s?k={}",
    "reddit": "https://www.reddit.com/search/?q={}",
    "github": "https://github.com/search?q={}",
    "twitch": "https://www.twitch.tv/search?term={}",
    "spotify": "https://open.spotify.com/search/{}",
}
# "open X" for things that are websites, not apps.
SITES = {
    "youtube": "https://www.youtube.com", "twitch": "https://www.twitch.tv",
    "github": "https://github.com", "gmail": "https://mail.google.com",
    "email": "https://mail.google.com", "reddit": "https://www.reddit.com",
    "amazon": "https://www.amazon.com", "maps": "https://www.google.com/maps",
    "google drive": "https://drive.google.com",
    "google docs": "https://docs.google.com",
    "chat gpt": "https://chatgpt.com", "claude": "https://claude.ai",
    "netflix": "https://www.netflix.com",
}
SITES.update({k.lower(): v for k, v in (settings.section("sites") or {}).items()})
MAIN_MONITOR = settings.section("monitors").get("main") or ""   # "the main monitor"
NEW_BROWSER_WINDOW = tuple(settings.section("browser_new_window")
                           or ("firefox", "--new-window"))   # for "... on my right monitor"

# "switch to headphones": spoken word -> a piece of the sink's name
AUDIO_KEYS = {clean_key.lower(): part for clean_key, part in
              (settings.section("audio_outputs") or {}).items()}
NUMBER_WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve "
    "thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty"
    .split())}
NUMBER_WORDS.update({"a": 1, "an": 1, "thirty": 30, "forty": 40,
                     "forty five": 45, "fifty": 50, "sixty": 60, "ninety": 90,
                     "half": 50, "to": 2, "too": 2, "for": 4})

ACTIONS = {}


class Sorry(Exception):
    """An action couldn't be done; the message is shown to the user."""


class Offline(Sorry):
    """Private mode, and this needs a cloud AI: the answer is "private
    mode's on", not another guess at a different action."""


# What a device may have for actions to use. An action names the ones it
# needs (@action(..., needs=(...))); one whose needs this device doesn't
# have is never offered to a brain (device_caps(), not_set_up()). A small
# fixed list on purpose: the phone app and docs/actions.json read the same
# names. needs=() means it works anywhere Delilah runs.
CAPABILITIES = {
    "desktop": "a desktop session: start and close apps, open websites, "
               "lock the screen, show files",
    "windows": "move and place windows, workspaces (Hyprland today)",
    "keyboard": "type text and press keys in the focused window",
    "screen": "take a screenshot of the screen",
    "media": "play, pause and skip whatever music or video is playing",
    "volume": "change and mute the volume",
    "audio_outputs": "switch where sound plays (settings \"audio_outputs\")",
    "notifications": "the notification daemon's list and modes (mako)",
    "phone_link": "texts through the paired phone (KDE Connect)",
    "planner": "calendar, school work, grades, reminders (settings \"planner\")",
    "email": "the planner provider can read the inbox",
    "web": "she fetches things from the internet herself",
    "claude": "Claude Code on this PC",
    "lights": "RGB lights (settings \"commands\": lights_on / lights_off)",
    "theme": "desktop themes (settings \"commands\": theme_set)",
    "minecraft": "Minecraft servers to ask (settings \"minecraft_servers\")",
}


def action(description, needs=(), confirm=False, sends_off_device=False, **params):
    """Register a function as something Delilah can do. A parameter whose
    description starts with "optional" may be left out.

    needs: CAPABILITIES names it can't work without (() = always there).
    confirm: True when she asks first (a draft, an event, a new name; the
      yes/no itself is PENDING + answer_pending, this only records it).
    sends_off_device: True when what was said (or the user's data) leaves
      this device for a service other than the brain itself: a text, a web
      query, Claude.
    These three are keywords, so no action may have a parameter called
    needs, confirm or sends_off_device. Plugins pass them the same way."""
    needs = (needs,) if isinstance(needs, str) else tuple(needs)
    unknown = [n for n in needs if n not in CAPABILITIES]
    if unknown:                             # a typo would hide it for good
        raise ValueError("unknown capability %s (have: %s)" % (
            ", ".join(unknown), ", ".join(CAPABILITIES)))

    def wrap(fn):
        ACTIONS[fn.__name__] = {"fn": fn, "description": description,
                                "params": params, "needs": needs,
                                "confirm": bool(confirm),
                                "sends_off_device": bool(sends_off_device)}
        return fn
    return wrap


def sh(*cmd, wait=True):
    """Run a program; its output (wait) or "" (started in the background).
    A program that isn't installed gives "" too: the desktop-specific
    actions then just do nothing instead of crashing her."""
    try:
        if wait:
            return subprocess.run(cmd, capture_output=True, text=True).stdout
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except (FileNotFoundError, PermissionError) as e:
        print("not available: %s (%s)" % (cmd[0], e), flush=True)
    return ""


def cue_sound():
    """The "I'm listening" blip (settings "sounds": {"cue": PATH})."""
    path = os.path.expanduser(settings.section("sounds").get("cue") or "")
    if path and os.path.exists(path):
        sh("paplay", path, wait=False)


_hud_seen = {"at": 0.0, "up": False}


def hud_shows_lines():
    """The HUD is running and set to show her lines: then they don't also
    pop up as notifications (settings "hud": {"notifications": true} keeps both)."""
    hud = settings.load().get("hud") or {}
    if not hud.get("on", True) or hud.get("notifications", False):
        return False
    if time.monotonic() - _hud_seen["at"] > 30:
        _hud_seen.update(at=time.monotonic(), up=subprocess.run(
            ["systemctl", "--user", "is-active", "--quiet", "delilah-hud.service"]).returncode == 0)
    return _hud_seen["up"]


def texts_shown():
    """Are texts allowed on screen right now ("show my texts": mako's
    show-texts mode, see README "Private texts")? Off by default. Without
    mako there is no such mode, so this is False and her own HUD and
    notifications keep the words of a text off the screen."""
    return "show-texts" in adapters.notify().modes()


def hide_texts(why):
    """Back to hidden by itself (proactive.py: 15 min, lock, screens off;
    delilah.py: a voice that isn't yours). Silent."""
    if texts_shown():
        adapters.notify().remove_mode("show-texts")
        print("texts hidden again (%s)" % why, flush=True)


# The words of a text she reads (or "what did I miss") are spoken but never
# put on screen (HUD, Waybar, notification) unless texts_shown(): the next
# notify() shows this instead. Set by answer_pending and missed()
# (current().private_show).


def notify(title, body="", cue=False, aloud=True, say=None):
    """Her answer: shown and said, the way the current session does it (the
    voice session: _voice_notify; a phone: a line of text)."""
    current().show(title, body, cue, aloud, say)


def _voice_notify(title, body="", cue=False, aloud=True, say=None):
    """The voice session's notify: show a notification and say it (say= if
    given, else the title). Give
    app "Delilah" no notification sound in your notification daemon (so
    nothing talks over the voice); cue=True plays the cue sound (settings
    "sounds") instead, as the "I'm listening" sign."""
    s = current()
    on_screen = None                        # what the HUD/Waybar show instead of the words
    if s.private_show and not cue:
        hidden, s.private_show = s.private_show, None
        if not texts_shown():
            say = say or persona.say(title)
            title, body, on_screen = persona.NAME, hidden, hidden
    if not hud_shows_lines():
        adapters.notify().show(title, body, timeout_ms=6000 if say else 4000)
    if llm.NOTICE[0] and llm.NOTICE_BY[0] in (None, s) and not cue and aloud:   # a brain fell back: say so once
        gone, llm.NOTICE[0] = llm.NOTICE[0], None
        voice.speak("%s isn't answering, so I'm on the local model." % (
            "OpenAI" if gone in ("openai", "live") else gone))
    if not cue:
        status(said=on_screen or say or persona.say(title), said_at=time.time(), who=persona.NAME,
               **({"heard": body.strip("“”")} if body.startswith("“") else {}))
    if cue:
        cue_sound()
    elif aloud and not (say and say == s.said):    # not said twice
        voice.speak(say or persona.say(title))
    s.said = None


# Replies the models write are spoken WHILE they are being written (a
# sentence at a time) when the session's stream is on; delilah.py turns it on
# for the voice session (VOICE.stream). current().said holds a reply that was
# already spoken that way, so notify() shows it without saying it again.


def fetch(url, timeout=8):
    """GET a web page (JSON APIs). Sends no personal details."""
    req = urllib.request.Request(url, headers={"User-Agent": "voice-assistant/1.0"})
    return urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8")


def browse(url, ws=None):
    """Open url in the browser; on workspace ws (a new window) if given."""
    if ws is None:
        launch("xdg-open", url)
    else:
        go_to(ws)
        settle(ws)
        launch(*NEW_BROWSER_WINDOW, url)


def pulse():
    """The "I heard you" sign: runs settings "commands": {"pulse": ...} if
    you set one (flash the RGB lights, an animation...). Nothing otherwise."""
    cmd = user_command("pulse")
    if cmd:
        sh(*cmd, wait=False)


def hold_music():
    """Pause what's playing so it isn't recorded. True if it was playing."""
    media = adapters.media()
    if media.status() == "Playing":
        media.control("pause")
        return True
    return False


def music_playing():
    return adapters.media().status() == "Playing"


def release_music(held):
    if held:
        adapters.media().control("play")


def number(word):
    word = str(word).strip()
    if word.isdigit():
        return int(word)
    if word in NUMBER_WORDS:
        return NUMBER_WORDS[word]
    raise Sorry("I didn't get the number in “%s”" % word)


# --- Claude Code -------------------------------------------------------------

# Per conversation (current().<name>): dictation (the listener records a
# long message for these), follow_up (keep listening for a reply), and
# follow_soft, set with follow_up when she did NOT ask anything: she just
# stays with you for a moment after any reply, in case you have more to say.
# (Skipped while music is playing: pausing it to listen after every command
# would be worse.)
ENDS_TALK = {"goodnight", "lock", "hush", "tell_claude", "my_voice", "live_mode"}   # nothing after these
STOPWORDS = set("the a an and or but that this with have has had from your "
                "about what when where which will would could should their "
                "there then them they been being into just like some than "
                "does did doing over also very much many more most because "
                "remember forget tell told know note going want need".split())


def key_words(text):
    return {w for w in clean(text).split()
            if len(w) >= 4 and w not in STOPWORDS}


def _as_said(pattern):
    """The words after the trigger, as heard (capitals kept)."""
    m = re.search(pattern, current().raw, re.I | re.S)
    return re.sub(r"\s+", " ", m[1]).strip(" ,.!?") if m else ""


# Per conversation too: done (it just ended: delilah.py beeps), confused
# (replies in a row she couldn't make sense of), enroll / enroll_other
# ("learn my voice", or whose voice instead: delilah.py runs it), and
# claude_only: after "Claude has replied" she listens without her name so
# "read it" works, but the user is usually answering Claude right then
# (dictating into the terminal): until her name is said, only words about
# Claude's reply or a stop are hers. (Without this she once heard a whole
# dictated prompt for Claude, re-ran an old text request and said "I didn't
# quite catch that".)


def stay(claude_only=False):
    s = current()
    if claude_only:
        s.claude_only.set()
    else:
        s.claude_only.clear()
    s.follow_soft.set()
    s.follow_up.set()   # she asked something / is chatting: keep listening


def about_claude(text):
    """Is this about the reply Claude just gave ("read it", "what did it say")?"""
    said = strip_filler(clean(text or ""))
    if any(name == "read_claude" and re.search(pattern, said)
           for pattern, name, _ in RULES):
        return True
    return bool(re.search(r"^(?:(?:yes|yeah|sure|ok(?:ay)?|go ahead and) )*"
                          r"(?:read it|read that|read it out|read it to me|repeat it|"
                          r"what did (?:it|he|they) say|whatd (?:it|he|they) say|"
                          r"what does it say|summari[sz]e it|give me the gist)\b", said))
CL = r"(?:claude|claud|cloud|clawed|clod|clawd)"


CLAUDE_ASKED = [0.0]            # when she last sent Claude something: its
                                # answer is told even with Claude heads-ups
                                # off or on "long" (proactive.py tells it)


THING = (r"(?:screen|window|page|error|errors|code|article|message|picture|"
         r"image|photo|email|site|website|tab|video|thing|problem|question|"
         r"chart|graph|text|one)")
_HI = r"(?:high|higher|big|bigger|smart|smarter|strong|stronger|claude)"
_LO = r"(?:normal|local|small|smaller|regular|low|lower|fast|faster|usual|default)"
HIDDEN = {"chat", "brain", "switch_brain", "private_mode", "rename", "live_mode",
          "use_skill", "save_skill", "recall", "about_me", "open_page", "my_voice", "text_person", "look", "heads_up", "side_by_side", "type_text",
          "press_key", "minecraft_status", "add_event", "note_add", "note_list", "note_forget", "reminders",
          "what_matters", "welcome_back"}               # actions the model is not offered


# --- matching text to actions -----------------------------------------------

def clean(text):
    text = re.sub(r"[^a-z0-9% ]+", " ", text.lower().replace("'", ""))
    return re.sub(r"\s+", " ", text).strip()


def strip_filler(text):
    again = True
    while again:
        again = False
        for pat in (r"^(hey|ok|okay|yo|%s|please|uh|um) " % name_re(),
                    r"^(can|could|would|will) you ", r"^i (want|need) you to ",
                    r" (please|for me|now|thanks|thank you|%s)$" % name_re()):
            new = re.sub(pat, "", text)
            if new != text:
                text, again = new, True
    return text


NUM = r"(\d+|[a-z]+(?: five)?)"
OUT = ("(" + "|".join(re.escape(k).replace(r"\ ", " ?") + "s?" for k in sorted(AUDIO_KEYS, key=len, reverse=True)) + ")"
       if AUDIO_KEYS else r"(?!x)x")      # never matches: no outputs set up

# (pattern, action, function turning the match into the action's arguments)
# Ending a conversation. Three ways, all end her listening (and beep):
#   stop    "stop", "that's enough", "be quiet"...   -> silence, beep
#   thanks  "thanks", "okay thank you"               -> "Anytime.", beep
#   bye     "that's all", "I'm good", "never mind"   -> a short goodbye, beep
_LEAD = (r"^(?:ok(?:ay)? |alright |all right |well |yeah |yep |no |nope |nah |"
         r"cool |nice |great |perfect |awesome |got it |sweet |please |just |hey )*")
END_STOP = _LEAD + (
    r"(?:stop(?: talking| listening| it| that)?|(?:be )?quiet|shut up|shush|hush"
    r"|cancel|enough|(?:thats|that is|thats quite) enough|thatll do"
    r"|you can stop(?: listening| talking)?|stop listening to me|go away"
    r"|leave me alone|zip it|silence)"
    r"(?: now| please| already| thanks?| thank you| for now)*$")
END_THANKS = _LEAD + (
    r"(?:thanks?|thank you|thx|(?:i )?appreciate it)"
    r"(?: so much| a lot| very much| man| dude)?"
    r"(?: (?:thats|that is) (?:all|it)(?: i need(?:ed)?)?| im good| bye)?(?: for now)?$")
END_BYE = _LEAD + (
    r"(?:(?:good)?bye|bye bye|see (?:you|ya)(?: later)?|later"
    r"|(?:thats|that is|thatll be) (?:all|it)(?: i need(?:ed)?)?"
    r"|im done|were done|im good|all good|(?:im )?all set|talk to you later"
    r"|nothing(?: else)?|no thanks?|no thank you|never ?mind)"
    r"(?: for now| then| thanks?| thank you)*$")


def is_stop(text):
    """Do these words end the conversation? (Obeyed from any voice: being
    told to stop by the wrong person costs nothing.)"""
    return ended(text) is not None


def ended(text):
    """The end-of-conversation call these words mean, or None. Checked on
    the words before filler is stripped ("cool, thanks" must keep "thanks")."""
    said = re.sub(r"\b(?:hey )?(?:delilah|%s)\b" % name_re(), " ", clean(text or ""))
    said = " ".join(said.split())
    for pattern, call in ((END_STOP, ("hush", {})),
                          (END_BYE, ("chat", {"kind": "bye"})),
                          (END_THANKS, ("chat", {"kind": "thanks"}))):
        if said and re.search(pattern, said):
            return call
    return None


def subject_in(text):
    """'what math homework am I missing' -> 'math'; '' when no class is named."""
    m = re.search(r"\b(?:my |in |for )?(math|maths|calc(?:ulus)?|algebra|science|physics|chem(?:istry)?|"
                  r"bio(?:logy)?|english|history|gov(?:ernment)?|spanish|french|german|"
                  r"social studies)\b", clean(text))
    return m[1] if m else ""


RULES = [
    (END_STOP, "hush", lambda m: {}),
    (r"^(?:what does|whats|what is|how does) (?:my|the) week(?: ahead)? (?:look|looking)(?: like)?$"
     r"|^(?:whats|what is) (?:coming up|on|happening) (?:this|for the) week$|^(?:my|this) week$",
     "week", lambda m: {}),
    (r"^(?:check|read|go through) (?:my )?(?:e ?mails?|inbox|gmail)$|^(?:any|do i have any) (?:new )?e ?mails?$"
     r"|^whats in my (?:inbox|e ?mail)$",
     "email_digest", lambda m: {}),
    (r"^(?:(show|unhide|reveal)|(hide)) (?:my |the )?(?:texts?|messages?|notifications?)(?: on (?:the )?screen)?$",
     "show_texts", lambda m: {"state": "show" if m[1] else "hide"}),
    (r"^(?:(?:turn on|switch to|switch into|go (?:in)?to|start|enable|use|im in|set|put "
     r"(?:you|yourself) in) )?(?:the |a )?(gaming|game|gamer|focus|study|homework|quiet|"
     r"silent|normal|regular) mode(?: on| please| now)?$"
     r"|^(do not disturb|dnd)(?: on| mode| please)?$",
     "set_mode", lambda m: {"mode": m[1] or m[2]}),
    (r"^(?:(?:turn off|stop|exit|leave|end|disable) (?:the )?(?:gaming|game|focus|study|"
     r"homework|quiet|silent) mode|(?:gaming|game|focus|study|quiet) mode off"
     r"|(?:turn off |stop )?do not disturb(?: off)?|im done (?:gaming|playing))$",
     "set_mode", lambda m: {"mode": "normal"}),
    (r"^(?:what|which) mode (?:are you|am i|is (?:on|it))(?: in| on)?$|^are you in (?:gaming|focus|quiet) mode$",
     "set_mode", lambda m: {"mode": "status"}),
    (r"^(?:what did i miss|what have i missed|did i miss anything|anything i missed|"
     r"catch me up|what did you hold(?: back)?)$",
     "missed", lambda m: {}),
    # the day's triage (actions/briefing.py)
    (r"^(?:so )?(?:what|whats) (?:actually |really )?(?:matters|important|is important)"
     r"(?: (?:to me |for me )?(?:today|right(?: now)?|now|this morning|tonight))?$"
     r"|^what (?:needs|wants) (?:my attention|me)(?: today| right(?: now)?)?$"
     r"|^(?:brief me|triage(?: my day)?|give me the (?:highlights|important stuff)|"
     r"whats the important stuff(?: today)?)$"
     r"|^(?:is there )?anything (?:important|i need to know(?: about)?)(?: today| right(?: now)?)?$"
     r"|^what (?:do|should) i (?:need to )?(?:know|care about)(?: today| right(?: now)?)?$",
     "what_matters", lambda m: {}),
    # back at the PC ("Hey Delilah, wake up"): the welcome back, by voice
    (r"^(?:wake up|wakey wakey|rise and shine|(?:honey )?im (?:back|home)(?: now)?|"
     r"(?:ok(?:ay)? )?im back at (?:my |the )?(?:pc|computer|desk))$",
     "welcome_back", lambda m: {}),
    (r"^(?:(stop|dont|no more)|start|keep) (?:welcoming|greeting) me(?: back)?"
     r"(?: when i (?:come|get) back)?$",
     "heads_up", lambda m: {"what": "welcome", "state": "off" if m[1] else "on"}),

    (r"^(?:turn |switch |put )?(?:on |off )?(?:the )?(?:live|realtime|real time|open ?ai|chat ?gpt|"
     r"new voice|voice to voice)(?: voice)?(?: mode)? (on|off)$"
     r"|^(?:turn|switch|go) (on|off|to|into) (?:the )?(?:live|realtime|real time|open ?ai|"
     r"chat ?gpt|voice to voice)(?: voice)?(?: mode)?$"
     r"|^(?:use|switch to|go to) (?:your |the )?(?:live|realtime|open ?ai|chat ?gpt|new) "
     r"(?:voice|mode)$"
     r"|^(?:go back to|switch back to|use) (?:your |the )?(?:normal|old|own|local|regular) "
     r"(?:voice|mode)$",
     "live_mode", lambda m: {"state": "off" if re.search(
         r"\boff\b|normal|old|own|local|regular", m[0]) else "on"}),
    (r"^(?:switch|change|go|swap|move)(?: over| back)? to (?:the |your |my )?(.+?)"
     r"(?: brain| model)?$|^(?:use|think with) (?:the |your |my )?(.+?)(?: brain| model)?$",
     "switch_brain", lambda m: {"which": m[1] or m[2]} if brain_named(m[1] or m[2]) else None),
    (r"^(?:go|switch to|turn on|enter|use) (?:offline|private)(?: mode)?$"
     r"|^(?:private|offline) mode(?: on)?$|^(?:turn on|switch on) (?:private|offline) mode$",
     "private_mode", lambda m: {"state": "on"}),
    (r"^(?:go|come|get) (?:back )?online$|^(?:private|offline) mode off$"
     r"|^(?:turn|switch) off (?:private|offline) mode$|^leave (?:private|offline) mode$",
     "private_mode", lambda m: {"state": "off"}),
    (r"^(?:your name is(?: now)?|your new name is|(?:ill|im going to|i will|i wanna|i want to) "
     r"call you|call yourself|change your name to|rename yourself(?: to)?|from now on "
     r"(?:youre|you are)(?: called)?) ([a-z][a-z']+(?: [a-z][a-z']+)?)$",
     "rename", lambda m: {"name": m[1]}),
    (r"^(?:open|show|pull up|bring up|go to)(?: me)? (?:your |the )?(?:delilah|settings|own settings|"
     r"page|control panel|dashboard|panel)(?: page| settings| panel)?$"
     r"|^(?:open|show|pull up|bring up)(?: me)? your (skills|brains|history|memory)(?: page)?$",
     "open_page", lambda m: {"tab": m[1] or ""}),
    (END_THANKS, "chat", lambda m: {"kind": "thanks"}),
    (END_BYE, "chat", lambda m: {"kind": "bye"}),
    # texting someone ("message Claude ..." is the Claude Code hand-off, further down)
    (r"^(?:send (?:a )?(?:text|message) to|shoot (?:a text to )?|text|message) "
     r"(?!(?:to )?" + CL + r"\b)(?!me\b)(?!editor)(.+)$", "text_person", lambda m: {"words": m[1]}),
    # "ask Sam what she's doing" / "tell Alex I'm on my way": a text too,
    # but only when that first word is somebody in the phone's contacts
    (r"^ask (\w+) (.+)$", "text_person",
     lambda m: {"words": "%s asking %s" % (m[1], m[2])} if contact_name(m[1]) else None),
    (r"^(?:tell|let) (\w+) (?:know )?(.+)$", "text_person",
     lambda m: {"words": "%s %s%s" % (m[1], "" if re.match(r"(?:to|that) ", m[2]) else "that ", m[2])}
     if contact_name(m[1]) else None),
    (r"^(?:thanks?(?: you)?(?: so much| a lot)?|cheers|appreciate it)$", "chat",
     lambda m: {"kind": "thanks"}),
    (r"^(?:hello|hi|hey|whats up|sup|yo)(?: there)?$", "chat",
     lambda m: {"kind": "hello"}),
    (r"^how are you(?: doing| today)?$|^hows it going$|^how you doing$", "chat",
     lambda m: {"kind": "how are you"}),
    (r"^(?:who|what) are you$|^whats your name$|^introduce yourself$", "chat",
     lambda m: {"kind": "who are you"}),
    (r"^what can you do$|^what do you do$|^help$", "chat",
     lambda m: {"kind": "what can you do"}),
    (r"^(?:good (?:job|girl|work)|nice(?: one| job)?|well done|perfect)$", "chat",
     lambda m: {"kind": "good job"}),
    (r"^(?:sorry|my bad|oops)$", "chat", lambda m: {"kind": "sorry"}),
    (r"^(?:learn|recogni[sz]e|remember|train(?: on| to| for)?|enroll|set ?up|"
     r"re ?learn|get to know)(?: to recogni[sz]e)? my voice(?: again| more| some more| better)?$",
     "my_voice", lambda m: {"do": "learn"}),
    (r"^(?:lets |can we |i want to )?(?:do |start |run )?(?:some |a bit of )?(?:more )?"
     r"voice training(?: again| now)?$|^train (?:me|my voice)(?: again| more| some more)?$",
     "my_voice", lambda m: {"do": "learn"}),
    (r"^forget my voice$", "my_voice", lambda m: {"do": "forget"}),
    # someone she keeps taking for the user: taught as a voice that is NOT them
    (r"^(?:learn|recogni[sz]e|remember|train(?: on)?|get to know) (?:my |the )?"
     r"(sister|brother|mom|mum|mother|dad|father|friend|girlfriend|roommate|guest)s? voice$",
     "my_voice", lambda m: {"do": "other " + m[1]}),
    (r"^(?:dont|do not|stop|never) (?:listen(?:ing)?|respond(?:ing)?|answer(?:ing)?) to my "
     r"(sister|brother|mom|mum|mother|dad|father|friend|girlfriend|roommate)$",
     "my_voice", lambda m: {"do": "other " + m[1]}),
    (r"^forget (?:the |all )?(?:other|others|everyone elses|my (?:sister|brother|mom|dad|friend)s?) voices?$",
     "my_voice", lambda m: {"do": "forget others"}),
    (r"^(?:only |just )+(?:listen|respond|answer) to (?:me|my voice)$"
     r"|^(?:listen|respond|answer) (?:only|just) to (?:me|my voice)$",
     "my_voice", lambda m: {"do": "me"}),
    (r"^(?:listen|respond|answer) to (?:everyone|everybody|anyone|anybody)$",
     "my_voice", lambda m: {"do": "everyone"}),
    (r"^(?:do you (?:know|recogni[sz]e) my voice|who are you listening to)$",
     "my_voice", lambda m: {"do": "status"}),
    (r"^(?:stop|dont|quit|no more) (?:telling|tell|warning|warn|reminding|remind|"
     r"announcing|announce)(?: me)?(?: about| when| of)? (?:my |the )?"
     r"(downloads?|calendar|events?|claude(?: code)?)\b.*$",
     "heads_up", lambda m: {"what": m[1], "state": "off"}),
    (r"^(?:start |go back to )?(?:telling|tell|warning|warn|reminding|remind|"
     r"announcing|announce)(?: me)?(?: about| when| of) (?:my |the )?"
     r"(downloads?|calendar|events?|claude(?: code)?)\b.*$",
     "heads_up", lambda m: {"what": m[1], "state": "on"}),
    (r"^type(?: out| in| this)? (.+?)(?: (?:in|into) (?:the |my )?(?:terminal|window|box|"
     r"chat|search bar|there|here))?$", "type_text",
     lambda m: {"text": m[1]}),
    (r"^(?:press|hit) (enter|return|tab|escape|space|backspace)$", "press_key",
     lambda m: {"key": m[1]}),
    # "add to my calendar that I have ..." names the calendar FIRST; without
    # this it fell through to the "my calendar" read-out rule (2026-12-02)
    (r"^(?:put|add|schedule|create|make|set)(?: (?:something|an? event|an? "
     r"appointment))? (?:to|on|in|into) (?:my |the )?calendar(?:,? (?:that|for))?"
     r"(?: (.+))?$|^(?:put|add|schedule|create|make|set) (?!a timer)(.+ (?:to|on|in|into) "
     r"(?:my |the )?calendar.*|(?:an? |a new )?(?:event|appointment|reminder on "
     r"my calendar) .+)$", "add_event", lambda m: {"what": m[1] or m[2] or ""}),
    (r"^(?:is|are|whos|who is) (?:anyone|anybody|someone|the|my)?.*\b(?:on|in|up|"
     r"running|online|playing)\b.*\bminecraft\b.*$"
     r"|^(?:minecraft|mc)(?: server)? status$"
     r"|^(?:whos|who is) (?:on|playing)(?: on)? (?:the )?(?:minecraft|mc)(?: server)?$"
     r"|^is (?:the |my )?(?:minecraft|mc)(?: server)?s? (?:up|on|online|running)$",
     "minecraft_status", lambda m: {}),
    (r"^(?:(?:take a )?look at|check|see|read|explain|summari[sz]e|describe|"
     r"translate|help me with|what do you think of|tell me about|fix)"
     r"(?: me)? (?:my|the|this|that|whats on (?:my|the)) %s\b.*$"
     r"|^(?:what is|whats|what does|what are|who is|whos|why is|hows|how do i "
     r"(?:fix|solve|do|answer)|can you see|do you see|what am i) .*"
     r"\b(?:on (?:my|the|this) screen|(?:this|that) %s|this|looking at|"
     r"(?:my|the) screen|wrong here|this (?:say|mean)|here)$"
     r"|^(?:help me with this|what does this (?:say|mean)|whats this|"
     r"what is this|whats wrong(?: here| with this)?|explain this|"
     r"summari[sz]e this|read this(?: to me)?|what am i looking at|"
     r"look at this|can you see (?:this|my screen)|translate this)$" % (THING, THING),
     "look", lambda m: {}),
    (r"^(?:remember|dont forget|do not forget|make a note|note|take a note|"
     r"keep in mind)(?: that| this)? (?!my voice)(.+)$",
     "note_add", lambda m: {"text": m[1]}),
    (r"^(?:what do you remember|what did i (?:tell|ask) you(?: to remember)?|"
     r"read (?:me )?my notes|what are my notes|what do you know)"
     r"(?: about (.+))?$", "note_list", lambda m: {"about": m[1] or ""}),

    (r"^(?:what are|whats|read(?: me)?|check|list|show me) (?:my |the )?reminders?"
     r"(?: about (.+))?$|^(?:do i have|have i got|are there) any reminders?(?: about (.+))?$",
     "reminders", lambda m: {"about": m[1] or m[2] or ""}),
    (r"^forget (?:that |about |the |what i said about )*(?!my voice)(.+)$",
     "note_forget", lambda m: {"about": m[1]}),
    (r"^(?:change|switch|set|pick)d? (?:my |the |a )?(?:new )?theme$",
     "theme", lambda m: {}),
    (r"^(?:im|i am|i feel|im feeling|i had|ive had|ive been|today was|that was)"
     r" (?:so |really |kind of |kinda |pretty |very |a bit |just |such )*"
     r"(?:bored|tired|sad|happy|stressed|sick|hungry|exhausted|lonely|annoyed"
     r"|mad|upset|good|fine|okay|great|a (?:long|rough|bad|good|great) day)\b",
     "chat", lambda m: {"kind": "talk"}),
    (r"^(?:(?:good)?bye|see you(?: later)?|later|thats all|thats it"
     r"|im done|were done|talk to you later|nothing|no thanks?"
     r"|never ?mind)(?: for now| then)?$",
     "chat", lambda m: {"kind": "bye"}),
    (r"^good morning$|^morning$|^(?:whats|give me) (?:my|the) (?:morning )?"
     r"(?:rundown|briefing|brief|update)$", "good_morning", lambda m: {}),
    (r"^(?:(?:switch|change|go|turn|swap)(?: back| over)? (?:to|into|on) |use |"
     r"turn on |enable )?(?:the |your |my )?%s(?: ?er)?(?: up)? "
     r"(?:model|mode|brain|ai)(?: on| please)?$" % _HI,
     "brain", lambda m: {"mode": "high"}),
    (r"^(?:(?:switch|change|go|turn|swap)(?: back| over)?(?: (?:to|into|on) "
     r"(?:the |your |my )?%s (?:model|mode|brain|ai))?|use (?:the |your |my )?%s "
     r"(?:model|mode|brain|ai)|%s mode|(?:turn off |disable )(?:the |your )?%s "
     r"(?:model|mode|brain)|%s (?:model|mode|brain) off)$" % (_LO, _LO, _LO, _HI, _HI),
     "brain", lambda m: None if clean(m[0]) in ("switch", "change", "go", "turn",
                                                 "swap") else {"mode": "normal"}),
    (r"^(?:which|what) (?:model|mode|brain) (?:are you|you)(?: using| on| in)?$",
     "brain", lambda m: {"mode": "status"}),
    (r"^(?:ask|use|try|check with) (?:the |a |your )?(?:big|bigger|smart|smarter"
     r"|higher|better|stronger)(?: up)? (?:model|one|brain|ai)\b"
     r"(?: about| to| for| if| that)? ?(.*)$"
     r"|^think (?:harder|more|again)(?: about)? ?(.*)$",
     "ask_higher_model", lambda m: {"question": m[1] or m[2] or ""}),
    (r"^(?:restart|reopen|relaunch|reboot) (.+)$", "restart_app",
     lambda m: {"app": m[1]}),
    (r"^(good ?night|bed ?time|time for bed|im going to (bed|sleep))$",
     "goodnight", lambda m: {}),
    (r"\blights? (on|off)\b|\b(?:turn|switch) (on|off) (?:the |my )?lights?\b",
     "lights", lambda m: {"state": m[1] or m[2]}),
    (r"^(?:(?:switch|change|put|move|set|play|use)\w*\b.*)?\b" + OUT + r"$",
     "audio_output", lambda m: {"output": m[1]}),
    (r"^(unmute|mute)\b", "volume", lambda m: {"change": m[1]}),
    (r"\bvolume (?:to |at )?(\d+)", "volume", lambda m: {"change": m[1]}),
    (r"\b(?:volume|turn it|turn (?:the )?(?:volume|sound|music)) (up|down)\b"
     r"|\bturn (up|down) the (?:volume|sound|music)\b",
     "volume", lambda m: {"change": m[1] or m[2]}),
    (r"^(louder|quieter)$", "volume",
     lambda m: {"change": "up" if m[1] == "louder" else "down"}),
    (r"^(?:pause(?: the| my)?(?: music| song| video| it)?"
     r"|stop(?: the| my)? (?:music|song|video))$",
     "media", lambda m: {"do": "pause"}),
    (r"^(?:play|resume|unpause)(?: the| my)?(?: music| song| video| it)?$",
     "media", lambda m: {"do": "play"}),
    (r"^(?:(?:can|could|would) you )?(?:save|remember|keep) (?:that|this|the)(?: spotify)? playlist (?:as|for|called) (.+)$",
     "save_playlist", lambda m: {"name": m[1]}),
    (r"^(?:(?:can|could|would) you )?(?:play|put on|start)(?: me)? (?:my |the )?(.+?) playlist$",
     "play_music", lambda m: {"what": m[1]}),
    (r"^(?:(?:can|could|would) you )?(?:play|put on)(?: me)? some music(?: too)?$",
     "play_music", lambda m: {"what": ""}),
    (r"^(?:(?:can|could|would) you )?(?:play|put on)(?: me)? (?:some )?(.+?) (?:music|songs)(?: too)?$",
     "play_music", lambda m: {"what": m[1]}),
    (r"^(?:next|skip)(?: this| the)?(?: song| track| one)?$",
     "media", lambda m: {"do": "next"}),
    (r"^(?:previous|last|go back(?: a| one)?)(?: song| track)?$",
     "media", lambda m: {"do": "previous"}),
    (r"^(?:(?:switch|change|set)(?: the)? )?theme (?:to )?([a-z-]+)$",
     "theme", lambda m: {"name": m[1]}),
    (r"^(?:switch to |change to |use )?(?:the )?([a-z-]+) theme$",
     "theme", lambda m: {"name": m[1]}),
    (r"^(?:(?:go|switch|move) to )?workspace " + NUM + "$",
     "workspace", lambda m: {"number_": m[1]}),
    (r"\bscreenshot\b", "screenshot", lambda m: {}),
    (r"\btimer (?:for )?" + NUM + r" (second|minute|hour)s?\b"
     r"|\b" + NUM + r" (second|minute|hour)s? timer\b",
     "timer", lambda m: {"amount": m[1] or m[3], "unit": m[2] or m[4]}),
    (r"\bi (?:just )?(?:turned|handed) in\b|\bi (?:just )?submitted\b"
     r"|\b(?:update|refresh|recheck|re-check|resync|sync) (?:my )?(?:homework|assignments?|school ?work|school)\b"
     r"|\bcheck (?:my )?(?:homework|assignments?|school ?work|school) again\b",
     "school_refresh", lambda m: {}),
    # Dump (dump.softlockedlive.com): "dump clean the car", "add milk to my dump"
    (r"^(?:brain )?dump[:,]? (?:that )?(.+)$",
     "dump_add", lambda m: {"text": m[1]}),
    (r"^(?:add|put) (.+?) (?:to|on|in|into) (?:my |the )?(?:adhd |brain )?dump(?: list| page)?$",
     "dump_add", lambda m: {"text": m[1]}),
    (r"^(?:add|put) (?:to|on|in|into) (?:my |the )?(?:adhd |brain )?dump(?: list| page)?[:,]? (?:that )?(.+)$",
     "dump_add", lambda m: {"text": m[1]}),
    (r"\bmy grades?\b|\bgrades? in\b|\bhow are my classes\b", "grades",
     lambda m: {}),
    (r"\bhomework\b|\bassignments?\b|\b(?:whats|what is|anything) due\b"
     r"|\bmissing work\b|\bwhat should i work on\b|\bschool ?work\b"
     r"|\b(?:any|my|upcoming) (?:tests?|quiz(?:zes)?|exams?)\b|\b(?:tests?|quiz(?:zes)?|exams?) (?:coming up|this week|tomorrow)\b",
     "homework", lambda m: {"subject": subject_in(m.string)}),
    (r"\bmy (?:calendar|schedule|day)\b|\b(?:whats|what is|anything|what do i"
     r" have)(?: going)? (?:on|happening|planned)(?: for)? (?:today|tonight"
     r"|tomorrow|this (?:morning|afternoon|evening)|(?:on )?\w+day)\b"
     r"|\bwhat do i have (?:today|tomorrow|on \w+day)\b",
     "schedule", lambda m: {"day": m.string}),
    (r"\bwhat time\b|\bthe time\b|\bwhats the date\b|\bwhat day is it\b",
     "time_now", lambda m: {}),
    (r"\bweather\b|\bforecast\b|\b(?:is it|will it) (?:going to )?(?:rain|snow)"
     r"|\bhow (?:hot|cold|warm) is it\b|\btemperature outside\b",
     "weather", lambda m: {"day": "tomorrow" if "tomorrow" in m.string
                           else "today"}),
    (r"\b(?:gpu|cpu|pc|computer)\b.*\b(?:temp|temperature|status|usage|doing|hot)"
     r"|\bhows (?:the |my )?(?:pc|computer)\b|\b(?:pc|system) status\b",
     "pc_status", lambda m: {}),
    (r"^(?:whats|what is|calculate|how much is) ([\d.,]+) "
     r"(plus|minus|times|x|divided by|over|percent of) ([\d.,]+)$",
     "calculate", lambda m: {"a": m[1], "op": m[2], "b": m[3]}),
    (r"^(?:lock|lock (?:the |my )?(?:screen|pc|computer))$", "lock",
     lambda m: {}),
    (r"^(?:make (?:it|this) |go )?full ?screen$", "window",
     lambda m: {"do": "fullscreen"}),
    (r"^close (?:this|that|the window|this window)$", "window",
     lambda m: {"do": "close"}),
    (r"^(?:tell|ask|message|prompt|text|reply to|respond to|answer|say to) "
     + CL + r"s?(?: code)?(?: to| that)? ?(.*)$",
     "tell_claude", lambda m: {"message": m[1]}),
    (r"\b(?:summar\w+|sum up|recap|gist|short version)\b.*\b(?:" + CL
     + r"s?|message|reply|response|answer|prompt)\b"
     r"|\b" + CL + r"s?\b.*\b(?:summar\w+|recap|gist)\b"
     r"|^what did " + CL + r" (?:just )?say\b"
     r"|^whats " + CL + r"s? (?:saying|answer|reply)$",
     "read_claude", lambda m: {"how": "summary"}),
    (r"^(?:read|read out|read me|read back|repeat)\b.*\b(?:" + CL
     + r"s?|message|reply|response|answer|prompt)\b|^read it(?: out| to me)?$"
     r"|\bwhat(?:s| is| was) " + CL + r"s? (?:last|latest)\b",
     "read_claude", lambda m: {"how": "full"}),
    (r"^(?:stop talking|be quiet|quiet|shut up|cancel|stop)$",
     "hush", lambda m: {}),
    (r"^(?:find|search for|look for|where is|wheres) (?:my |the |a )?"
     r"(?:file|folder|document)s? (?:called |named )?(.+)$"
     r"|^search (?:my )?(?:files|computer|pc) for (.+)$",
     "find_file", lambda m: {"name": m[1] or m[2]}),
    (r"^(?:search|look) (?:on |up on |in )?(?:the )?(" + "|".join(SEARCH)
     + r"|google|google maps|pictures|wiki|internet) for (.+)$",
     "web_search", lambda m: {"site": m[1], "query": m[2]}),
    (r"^(?:search for|search|look up|google|find) (.+) (?:on|in) (?:the )?("
     + "|".join(k for k in SEARCH if k != "web") + r"|google maps|wiki)$",
     "web_search", lambda m: {"site": m[2], "query": m[1]}),
    (r"^(?:who is|who was|whos|tell me about|look up|wikipedia) (.+)$",
     "look_up", lambda m: {"topic": m[1]}),
    (r"^(?:search(?: the web| online| the internet| google)?(?: for)?|google"
     r"|duckduckgo|find me) (.+)$",
     "web_search", lambda m: {"query": m[1], "site": "web"}),
    (r"^(?:go|switch|look|focus|jump)(?: over)?$", "go_to_place",
     lambda m: {}),
    # only short targets ("move discord", "put this"); a longer sentence
    # is something else and is left for the model
    (r"^(?:move|send|put|drag|bring|take) (.+?)(?: back| over)*$",
     "move_window",
     lambda m: {"app": m[1]} if len(m[1].split()) <= 3 else None),
    (r"^(?:close|quit|exit|kill)(?: out of)? (.+)$",
     "close_app", lambda m: {"app": m[1]}),
    (r"^(?:open|launch|start|run|pull up|bring up|boot up|fire up)(?: up)? (.+)$",
     "open_app", lambda m: {"app": m[1]}),
    # Complaints that mean an action. The model usually gets these, but not
    # every time (the same phrase flipped between runs), so they are fixed.
    (r"^(?:its |it is |thats |that is |this is |the (?:room|lights?) (?:is|are) )?"
     r"(?:way |so |really |a bit |kind of |kinda )*too bright(?: in here)?$",
     "lights", lambda m: {"state": "off"}),
    (r"^(?:its |it is |thats |that is |this is )?(?:way |so |really |a bit )*"
     r"too dark(?: in here)?$", "lights", lambda m: {"state": "on"}),
    (r"^(?:its |it is |thats |that is |this is )?(?:way |so |really |a bit )*"
     r"too loud$|^my ears hurt$", "volume", lambda m: {"change": "down"}),
    (r"^(?:its |it is |thats |that is |this is )?(?:way |so |really |a bit )*"
     r"too quiet$|^i (?:cant|cannot|can barely|can hardly) hear (?:this|that|it|"
     r"anything)$", "volume", lambda m: {"change": "up"}),
]


# A place on the end (or start) of a command: "... on my right monitor",
# "... to workspace 3".
PLACE = (r"(?:on|to|onto|in|into|over to|over on)(?: to)? (?:my |the )?"
         r"(?:((?:left|right|other|second|main|first|primary|big|side)"
         r"(?: hand)?(?: side)?(?: monitor| screen| display| one)?)"
         r"|(workspace (?:\d+|[a-z]+)))")
NEEDS_PLACE = {"move_window", "go_to_place"}
QUERYISH = {"web_search", "look_up", "find_file", "tell_claude", "look",
            "type_text", "add_event", "text_person",
            "note_add", "note_list", "note_forget",
            "ask_higher_model"}   # free text: don't cut it up
SPLIT = r"\s+(?:and then|and also|then|and)\s+"
CARRY = r"^(open up|open|launch|start|pull up|bring up|close|quit)\b"


def take_place(text):
    """("open youtube on my right monitor") -> ("open youtube", "right monitor")"""
    m = re.search(r"\s*\b" + PLACE + r"$", text)
    if m and m.start() > 0:
        return text[:m.start()].strip(), (m[1] or m[2])
    m = re.match(PLACE + r",? ", text)
    if m:
        return text[m.end():].strip(), (m[1] or m[2])
    return text, None


def match_one(text):
    """One command -> (action, args), or None."""
    rest, place = take_place(text)
    tries = [(rest, place), (text, None)] if place else [(text, None)]
    for candidate, where in tries:
        for pattern, name, args in RULES:
            m = re.search(pattern, candidate)
            if not m:
                continue
            if name in NEEDS_PLACE and not where:
                continue
            found = args(m)
            if found is None:
                continue
            if where:
                if "where" not in ACTIONS[name]["params"]:
                    break                   # try again with the words left in
                if name in QUERYISH and not re.search(
                        r"monitor|screen|display|workspace", where):
                    break                   # "...to the other side" is a query
                found["where"] = where
            return name, found
    return None


def can_open(call):
    """False for an open/close/restart of something that isn't an app or a
    known site: then the sentence wasn't what the rule took it for."""
    name, args = call
    if name not in ("open_app", "close_app", "restart_app"):
        return True
    site = re.sub(r"^(the|my) | (website|site|page)$|\.com$", "",
                  clean(args["app"]))
    try:
        find_app(args["app"])
    except Sorry:
        return name == "open_app" and site in SITES
    return True


def match(text):
    """What was said -> a list of (action, args), or None if no rule fits.
    "open amazon and firefox" and "lights off and open steam" give two."""
    if ended(text):
        return [ended(text)]
    text = strip_filler(clean(text))
    # Whisper hears "close" as "Claude" before an app name ("Claude Steam")
    m = re.match(r"^(?:claude|clawed|clod)s? (\w+(?: \w+)?)$", text)
    if m and (m[1] in APP_ALIASES or m[1].rstrip("s") in APP_ALIASES):
        return [("close_app", {"app": m[1]})]
    m = re.match(r"^(?:close|quit|exit) (.+?) and (?:then )?(?:re)?open it"
                 r"(?: back)?(?: up)?(?: again)?$", text)
    if m:
        return [("restart_app", {"app": m[1]})]
    m = re.match(r"^(?:swap|switch|flip) (.+?) (?:and|with) (.+?)"
                 r"(?: around| over)?$", text)
    if m and "theme" not in text:
        return [("swap_windows", {"first": m[1], "second": m[2]})]
    m = re.match(r"^(?:put|place|move|snap|tile|show|open|set) (.+?) (?:and|next to|"
                 r"beside|with) (.+?) (?:side by side|next to each other|"
                 r"together)$|^(?:put|place|move|snap) (.+?) (?:next to|beside|"
                 r"alongside) (.+)$|^(.+?) and (.+?) side by side$", text)
    if m:
        a, b = [g for g in m.groups() if g][:2]
        return [("side_by_side", {"first": b if m[3] else a,
                                  "second": a if m[3] else b})]
    whole = match_one(text)
    if whole and whole[0] in ("type_text", "add_event", "text_person"):
        return [whole]                      # never split what's being typed
    parts = re.split(SPLIT, text)
    if len(parts) > 1:
        calls, verb = [], re.match(CARRY, parts[0])
        for i, part in enumerate(parts):
            call = match_one(part)
            if (call is None or not can_open(call)) and verb and i:
                call = match_one(verb[1] + " " + part)   # "...and firefox"
            if (call is None or not can_open(call)
                    or (i == 0 and call[0] in QUERYISH)):
                calls = None
                break
            calls.append(call)
        if calls:
            # "open youtube and discord on the right monitor": both go there
            last = calls[-1][1].get("where")
            if last and len({name for name, _ in calls}) == 1:
                for _, args in calls:
                    args.setdefault("where", last)
            return calls
    one = match_one(text)
    return [one] if one else None


# current().history: the last few (what was said, what was done).
# current().convo: the running conversation, as chat turns, so she can hold
# one: what you said and what she said back (or did). Forgotten after
# CONVO_KEEP seconds of silence, or when you say goodbye.
CONVO_KEEP = 300


def convo():
    s = current()
    if time.monotonic() - s.convo_at > CONVO_KEEP:
        s.convo.clear()
    return list(s.convo)


HEARD = []                      # callbacks(role, text) for the voice session: memory.py, history.py
# (current().text_sent: a text just went out, end the conversation;
# current().end_after: "not now" to a heads-up offer, same)
STATUS = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "delilah-status.json")


_status = {}
_status_lock = threading.Lock()
SERVICE = [False]               # delilah.py run() sets it: a mic is there to hear a reply


def status(state=None, who=None, **more):
    """For the Waybar chip and the HUD (hud.py): state (idle / listening /
    thinking / live), who, speaking (her voice is playing right now), and
    the last thing said and heard (said, said_at, heard). Only the voice
    session has a HUD: from a phone's request this does nothing."""
    current().status(state, who, **more)


def _write_status(state=None, who=None, **more):
    """The voice session's status: written for hud.py and Waybar."""
    with _status_lock:
        if state:
            _status.update(state=state, at=time.time())
        if who or state == "listening" or "who" not in _status:
            _status["who"] = who or persona.NAME
        _status.update(more)
        _status["brain"] = settings.load()["brain"]
        _status["private"] = bool(settings.load().get("private"))
        tmp = "%s.%d.tmp" % (STATUS, os.getpid())
        try:
            with open(tmp, "w") as f:
                json.dump(_status, f)
            os.replace(tmp, STATUS)
        except OSError:
            pass


# The voice loop's conversation: what the microphone hears is handled in it,
# and its outputs are her voice, the HUD and desktop notifications. It is
# current() whenever no other session is in use (delilah.py, proactive.py's
# heads-ups, realtime.py). Late-bound lambdas: realtime.py and tests swap
# voice.speak.
VOICE = Session("voice",
                say=lambda text, name=None, force=False: voice.speak(text, name, force),
                show=lambda *a: _voice_notify(*a),
                status=lambda state=None, who=None, **more: _write_status(state, who, **more),
                aloud=True, hear=HEARD)
session.DEFAULT[0] = VOICE


def remember(you, she):
    keep("user", you)
    keep("assistant", she)


def keep(role, text):
    """One line of the conversation (realtime.py adds the live talk here)."""
    s = current()
    convo()                                 # drops a stale conversation first
    s.convo.append({"role": role, "content": text})
    s.convo_at = time.monotonic()
    for hear in s.hear:
        hear(role, text)


def ask_model(text, follow=False):
    """Let the local model decide. Returns (list of (action, args), reply):
    the calls it wants made, or a one-line spoken answer. follow: the user
    is answering something she just said, not starting a new request."""
    tools = [{"type": "function", "function": {
        "name": name, "description": a["description"],
        "parameters": {
            "type": "object",
            "required": [k for k, v in a["params"].items()
                         if not v.startswith("optional")],
            "properties": {k: {"type": "string", "description": v}
                           for k, v in a["params"].items()}}}}
        for name, a in ACTIONS.items()
        if name not in HIDDEN and name not in not_set_up()
        and not (follow and name in NOT_IN_REPLY)]
    system = (
        "You are " + persona.NAME + ", a voice assistant on a Linux PC with two monitors "
        "(left and right). The user's words come from speech recognition and "
        "may be slightly misheard.\n"
        "- If tools fit what they want, call them and write NOTHING else: "
        "no confirmation, no commentary.\n"
        "- Several requests in one sentence: call one tool for each.\n"
        "- A place ('on the left screen', 'workspace 3') goes in the tool's "
        "'where' argument, not in a separate call.\n"
        "- 'bright', 'dark', 'RGB' are about the lights tool; 'loud', "
        "'quiet', 'hear' are about volume.\n"
        "- Finding things online, including shops and places, is "
        "web_search (site 'maps' for places).\n"
        "- Only call a tool when they are clearly asking for that action "
        "or that information. If no tool fits (a general question, small "
        "talk, a joke, asking your opinion), reply with exactly the one "
        "word CHAT.\n"
        "- If the words make no sense (speech recognition garbled them), "
        "reply with exactly the one word UNCLEAR. Don't guess.\n"
        "Examples: 'start steam over on the right' -> open_app(app=steam, "
        "where=right monitor). 'too many lights on' -> lights(state=off). "
        "'bring up maps and mute it' -> open_app(app=maps) and "
        "volume(change=mute).\n"
        "Apps: %s.\nWebsites: %s." % (
            ", ".join(sorted(APP_ALIASES)), ", ".join(sorted(SITES))))
    if current().history:
        system += "\nThe last things the user asked, oldest first:\n" + "\n".join(
            "- “%s” (%s)" % turn for turn in current().history)
    so_far = convo() if follow else []
    if so_far:
        system += (
            "\nThis is a reply in the conversation shown below. Decide "
            "what the user wants NOW:\n"
            "- If the reply, together with what you last said, asks for or "
            "agrees to an action you have a tool for (they answer your "
            "question about a task, say yes to something you offered to do, "
            "or give the missing detail), call that tool, filling in the "
            "details from the conversation.\n"
            "- If they are just talking (their day, feelings, opinions, yes "
            "or no to a question that wasn't an offer to do something), "
            "reply CHAT.\n"
            "- Never call a tool merely because homework, music, games or "
            "another topic is mentioned.\n"
            "- If you asked what kind of music or which song and they name "
            "one, that is web_search on youtube for it, not media.")
    messages = ([{"role": "system", "content": system}] + so_far
                + [{"role": "user", "content": text}])
    body = {"model": MODEL, "stream": False, "think": False, "tools": tools,
            "options": {"temperature": 0, "num_ctx": NUM_CTX},
            "messages": messages}
    msg = llm.chat(body, 60)["message"]
    calls = []
    for call in msg.get("tool_calls") or []:
        fn = call["function"]
        if fn["name"] in ACTIONS:
            args = fn.get("arguments") or {}
            if isinstance(args, str):
                args = json.loads(args)
            wanted = ACTIONS[fn["name"]]["params"]
            calls.append((fn["name"], {
                k: str(v) for k, v in args.items()
                if k in wanted and v not in (None, "", "null", "none")}))
    if calls:
        return calls, ""
    said = (msg.get("content") or "").strip()
    if said.strip(" .!").upper() == "UNCLEAR" and not follow:
        # a clear question isn't garbled just because no tool fits it
        if not (len(clean(text).split()) >= 4 and (
                "?" in text or re.match(
                    r"(?:what|whats|who|whos|where|when|why|how|which|is|are|"
                    r"do|does|did|can|could|should|would|will)\b", clean(text)))):
            return [], "UNCLEAR"
    return [], converse(text)


COMMAND_START = re.compile(
    r"^(?:(?:can|could|would|will) you |please |hey |ok(?:ay)? |and |now |then )*"
    r"(?:open|launch|start|close|quit|restart|search|google|look up|find|"
    r"dont tell|tell me about|type|press|hit|add|schedule|is anyone|whos on|who is on|"
    r"look at|whats this|what is this|whats on my screen|explain this|"
    r"summari[sz]e this|read this|help me with this|whats wrong|"
    r"remember|dont forget|make a note|note that|forget|what do you remember|"
    r"learn my voice|forget my voice|only listen|just listen|listen to|"
    r"which model|what model|which mode|what mode|normal mode|high mode|"
    r"use|go back|change|pick|choose|show|pull up|bring up|remind|minimi[sz]e|maximi[sz]e|"
    r"fullscreen|"
    r"play|pause|resume|skip|next|previous|stop|mute|unmute|volume|turn|set|"
    r"switch|swap|move|put|send|go to|lock|tell|ask|message|text|shoot|prompt|read|"
    r"summari[sz]e|take a screenshot|screenshot|theme|lights?|good ?night|"
    r"bye|goodbye|thats all|never ?mind|what time|whats the weather)\b")


NOT_IN_REPLY = {"hush", "good_morning", "read_claude"}   # mis-fired on "yeah"

# A request the local model can't handle goes, if you say yes, to a bigger
# model: Claude, through the Claude Code login already on this PC (no API
# key). It gets the question and web search, nothing else: no files, no
# commands.
HIGHER_MODEL = "haiku"          # or "sonnet": smarter, a few seconds slower
HIGHER_DIR = HOME + "/.local/share/delilah/ask"   # empty folder it runs in
# (current().pending: an offer she made and is waiting on)


# High mode: "switch to the high model". Until "switch back", everything she
# says herself comes from the bigger model (still as Delilah); picking
# which action to run stays with the local model, and plain commands with
# the rules. Kept in a file so it survives a restart.
HIGH_FILE = HOME + "/.config/delilah/high"


def offline():
    """Private mode: nothing said goes to a cloud AI (no Claude lookups, no
    screen reading, no high mode, and only a brain on this network).
    Explicit "tell Claude ..." still works: that is the user sending it, by
    name."""
    return bool(settings.get("private"))


def realtime_brain():
    """The brain set is OpenAI's live voice (realtime.py runs those turns)."""
    return settings.brain().get("kind") == "realtime"


def name_re():
    """Her current name as a regex word (lower case)."""
    return re.escape(clean(persona.NAME) or "delilah")


def high_mode():
    if offline():
        return False
    return os.path.exists(HIGH_FILE)


@action("Switch which model Delilah thinks with.", mode="'high' or 'normal'")
def brain(mode):
    mode = clean(mode)
    if mode == "status":
        return persona.NAME, *[persona.small_talk(
            "high status" if high_mode() else "normal status")] * 2
    if mode == "high":
        os.makedirs(os.path.dirname(HIGH_FILE), exist_ok=True)
        open(HIGH_FILE, "w").close()
    else:
        try:
            os.remove(HIGH_FILE)
        except OSError:
            pass
        current().deep_until = 0.0
    line = persona.small_talk("high on" if mode == "high" else "high off")
    return persona.NAME, line, line


DEEP_KEEP = 180                 # current().deep_until: follow-ups go to it unasked


def think_hard(question, image=None):
    answer = ask_higher(question, image)
    current().deep_until = time.monotonic() + DEEP_KEEP
    return answer


def ask_higher(question, image=None):
    """Put a question to the bigger model; returns a short spoken answer.
    image: a file name inside HIGHER_DIR it should look at first."""
    if offline():
        raise Offline(persona.small_talk("offline"))
    os.makedirs(HIGHER_DIR, exist_ok=True)
    context = "\n".join("%s: %s" % ("User" if m["role"] == "user" else
                                    "You (%s)" % persona.NAME, m["content"])
                        for m in convo()[-10:])
    prompt = (("Earlier in the conversation:\n%s\n\n" % context if context
               else "") + "Question: " + question)
    if image:
        prompt = ("A screenshot of what the user is looking at right now is "
                  "in the file %s in the current folder. Read that file "
                  "first, then answer from what it shows. Say what matters "
                  "in plain spoken words; don't read out long text, paths "
                  "or code symbol by symbol.\n\n" % image) + prompt
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("CLAUDE_CODE_", "CLAUDECODE"))}
    claude = shutil.which("claude") or os.path.join(HOME, ".local/bin/claude")
    if not os.path.exists(claude):
        raise Sorry("Claude Code isn't installed, so I can't think harder about that")
    argv = [claude, "-p", "--model", HIGHER_MODEL,
         "--restricted", "--strict-mcp-config",
         "--tools", "WebSearch,Read" if image else "WebSearch",
         "--allowedTools", "WebSearch,Read" if image else "WebSearch",
         "--no-session-persistence", "--system-prompt",
         "You are " + persona.NAME + ", a voice assistant living on the user's Linux "
         "PC, in the middle of a spoken conversation with them. This "
         "question needed more thought, so you are taking a moment over "
         "it; it is still you answering, in your own voice. Never "
         "mention Claude, another model, or being handed the question. "
         "Your whole reply is said aloud. For small talk or a simple "
         "question, one or two short sentences, like any chat reply. "
         "For something that needs explaining, up to four short spoken "
         "sentences. Always no markdown, no lists, no code, no links or "
         "source lists (you may search the web; just say what you found), "
         "and maths spelled "
         "out in words ('sine of h over h', never 'sin(h)/h'). Give "
         "the real, correct answer directly, talking to them as 'you', "
         "and keep to the thread of the conversation. You can't perform "
         "actions in this reply, so never say you did. You CAN text "
         "people from the user's phone when they ask plainly ('text "
         "Sam ...'): you draft it, read it out, and it goes only when "
         "they say 'send it'. In this reply you can't write, queue or "
         "send a text yourself: never say you have one ready or that one "
         "was sent; if they want one, tell them to say 'text' and the "
         "name.\n"
         + persona.ABOUT_USER + "\n" + notes_brief()
         + ("" if persona.plain() else persona.MODEL), prompt]
    sorry = Sorry("I couldn't get my head around that one right now")
    if not current().stream:
        try:
            out = subprocess.run(argv, cwd=HIGHER_DIR, env=env,
                                 stdin=subprocess.DEVNULL, capture_output=True,
                                 text=True, timeout=120)
        except (OSError, subprocess.TimeoutExpired):
            raise sorry
        answer = re.sub(r"\s+", " ", out.stdout).strip()
        if out.returncode or not answer:
            raise sorry
        return answer
    # spoken as it is written
    argv[2:2] = ["--output-format", "stream-json", "--include-partial-messages",
                 "--verbose"]
    try:
        proc = subprocess.Popen(argv, cwd=HIGHER_DIR, env=env, text=True,
                                stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL)
    except OSError:
        raise sorry
    killer = threading.Timer(120, proc.kill)
    killer.start()
    answer, final, aloud = "", None, current().voice_stream()
    try:
        for line in proc.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("type") == "result":
                final = event.get("result")
            delta = (event.get("event") or {}).get("delta") or {}
            if event.get("type") == "stream_event" and delta.get("text"):
                answer += delta["text"]
                aloud.feed(delta["text"])
            elif (event.get("type") == "assistant" and answer
                  and not answer.endswith((" ", "\n"))):
                answer += " "               # text, a web search, more text
                aloud.feed(" ")
    finally:
        killer.cancel()
        proc.wait()
        aloud.close()
    answer = re.sub(r"\s+", " ", answer or final or "").strip()
    if not answer:
        raise sorry
    current().said = answer
    return answer


@action("Ask the bigger, smarter model a hard question. Only when the user "
        "explicitly says to ask the big/smart/higher model or to think "
        "harder.", question="optional: the user's question, keeping every "
                             "name and place exactly as they said it",
        needs=("claude",), sends_off_device=True)
def ask_higher_model(question=""):
    question = (question or "").strip()
    if not clean(question):                 # "think harder": the last thing
        asked = [m["content"] for m in convo() if m["role"] == "user"]
        if not asked:
            raise Sorry("Ask it what?")
        question = asked[-1]
    current().say(persona.small_talk("asking"))
    answer = think_hard(question)
    return persona.NAME, answer, answer


OFFER = re.compile(r"\b(?:want me to|should i|shall i|do you want me|"
                   r"would you like me|i can .{0,60} if you|i could .{0,60} if you)\b")


def wants_action(text):
    """A reply in a conversation: is the user now asking for (or agreeing
    to) something to be DONE, or just talking? One word from the model.
    Sorting first, and only then picking the action, is far more accurate
    than letting one prompt do both."""
    so_far = convo()
    last = so_far[-1]["content"] if so_far else ""
    before = so_far[-2]["content"] if len(so_far) > 1 else ""
    # a plain yes or no to "Want me to...?" needs no model
    if OFFER.search(last.lower()) and "?" in last:
        said = strip_filler(clean(text))
        if NO.match(said):
            return False
        if YES.match(said):
            return True
    body = {"model": MODEL, "stream": False, "think": False,
            "options": {"temperature": 0, "num_ctx": NUM_CTX, "num_predict": 4},
            "messages": [
                {"role": "system", "content":
                 "You sort what a user says to their voice assistant during "
                 "a conversation. Just before, the user said: “%s” and the "
                 "assistant answered: “%s”\n"
                 "Now the user says something. Answer with one word.\n"
                 "ACTION if either:\n"
                 "- the user is asking the assistant to do something on the "
                 "computer or fetch specific information (apps, windows, "
                 "searching, music, volume, lights, timers, the weather, "
                 "the time, reading out their calendar, homework list or "
                 "grades), or\n"
                 "- the assistant offered to do such a thing and the user "
                 "accepts, or\n"
                 "- the user had asked for such a thing, the assistant "
                 "asked which/what/how long/where to complete it, and the "
                 "user now supplies that detail (even a single word like "
                 "'lofi', 'the right one' or 'ten minutes').\n"
                 "CHAT for anything else: answering a personal question, "
                 "talking about their day, school or feelings, opinions, "
                 "preferences, agreeing with advice, declining an offer. "
                 "Mentioning homework, music or games while talking is "
                 "CHAT. Saying which game or thing they prefer is CHAT "
                 "unless they ask to open it." % (before, last)},
                {"role": "user", "content": text}]}
    try:
        out = llm.chat(body, 30)
        return "ACTION" in out["message"].get("content", "").upper()
    except Exception:
        return True


# --- eyes: "what's this error?" ----------------------------------------------
SHOT = "screen.png"


def grab_screen():
    """Screenshot the window in use (or its whole monitor) into HIGHER_DIR."""
    os.makedirs(HIGHER_DIR, exist_ok=True)
    path = os.path.join(HIGHER_DIR, SHOT)
    try:
        os.remove(path)
    except OSError:
        pass
    desktop = adapters.desktop()
    try:
        win = desktop.active_window()
    except ValueError:
        win = {}
    if win.get("size") and min(win["size"]) > 200 and not win.get("hidden"):
        desktop.screenshot(path, region=(*win["at"], *win["size"]))
    else:
        focused = [m["name"] for m in monitors() if m.get("focused")]
        desktop.screenshot(path, output=focused[0] if focused else None)
    if not os.path.exists(path):
        raise Sorry("I couldn't get a look at the screen")
    return (win.get("title") or "")[:80]


@action("Look at the user's screen and answer a question about it.",
        question="optional: what they want to know about it",
        needs=("screen", "claude"), sends_off_device=True)
def look(question=""):
    if offline():
        raise Offline(persona.small_talk("offline"))
    question = current().raw.strip() or question or "What is on my screen?"
    title = grab_screen()
    current().say(persona.small_talk("looking"))
    try:
        answer = think_hard(question + (" (The window is titled: %s)" % title
                                        if title else ""), SHOT)
    finally:
        try:
            os.remove(os.path.join(HIGHER_DIR, SHOT))   # not kept
        except OSError:
            pass
    return persona.NAME, answer, answer


YES = re.compile(r"^(?:yes|yeah|yep|yup|sure|ok(?:ay)?|please|go ahead|do it|"
                 r"go for it|why not|alright|absolutely|definitely|"
                 r"ask (?:it|him|her|them|claude))\b")
NO = re.compile(r"^(?:no|nope|nah|never ?mind|dont|forget it|cancel|"
                r"thats ok(?:ay)?|im good)\b")


ANSWER = re.compile(
    r"^(?:(?:yes|yeah|yep|ok(?:ay)?|sure|alright|just|go ahead and|no|nah|actually) )*"
    r"(?:send(?: it| that| this| the (?:text|message)(?: message)?)?|"
    r"dont send(?: it| that)?|change it to .+|make it .+|just say .+|say .+ instead|"
    r"try again|redo(?: it)?|cancel(?: it| that)?)$")


_YES_WORD = (r"(?:yes|yeah|yep|yup|sure|ok|okay|please|go ahead|do it|go for it|"
             r"alright|absolutely|definitely)")
_NO_WORD = r"(?:no|nope|nah|never ?mind|dont|forget it|cancel|thats ok(?:ay)?|im good)"


def is_answer(text):
    """Is this plainly a reply to the question she is waiting on (yes, no,
    send it, change it ...), as opposed to anything else someone said?"""
    said = strip_filler(clean(text))
    return bool(said) and bool(
        re.fullmatch(r"%s(?: %s)*|%s(?: %s)*" % (_YES_WORD, _YES_WORD, _NO_WORD, _NO_WORD), said)
        or ANSWER.match(said))


def answer_pending(text):
    """If she is waiting on a yes/no to an offer, settle it. Returns the
    result to speak, or None if this wasn't an answer to it."""
    s = current()
    offer = dict(s.pending, raw=text)
    s.pending.clear()
    if not offer or time.monotonic() - offer["at"] > (
            180 if offer["kind"].startswith("text") else 90):
        return None
    said = strip_filler(clean(text))
    if offer["kind"] == "text":
        return answer_text(offer, said)
    if offer["kind"] in ("text who", "text what"):
        # her own name ("Delilah?") is someone calling her, not the answer
        bare = re.sub(r"\b(?:hey )?(?:delilah|%s)\b" % name_re(), " ", said)
        if said and not bare.strip():
            s.pending.update({k: v for k, v in offer.items() if k != "raw"})
            return ""
    if offer["kind"] == "text who":         # "Which Jake?" -> the name
        if NO.match(said) or not said:
            return "Okay, no text."
        said = re.sub(r"^(?:the |i meant |i mean |its )", "", said)
        try:
            done = text_person(said + (" to " + offer["text"] if offer["text"] else ""))
        except Sorry as e:
            return str(e)
        return done[2]
    if offer["kind"] == "text what":        # "Text Sam what?" -> the message
        if NO.match(said) or not said:
            return "Okay, no text."
        try:
            done = text_person(offer["text"] + " to " + said)
        except Sorry as e:
            return str(e)
        return done[2]
    if offer["kind"] in ("read note", "digest"):     # proactive.py / modes.py
        import modes
        if NO.match(said) or re.match(r"(?:later|not(?: now| yet| right now)?|skip(?: it)?|after|"
                                      r"hold (?:it|on|that))\b", said):
            s.end_after.set()               # back to your game: stop listening
            return "Okay, it'll keep." if offer["kind"] == "digest" else "Okay, later."
        if YES.match(said) or re.match(r"(?:read it|read|go on|tell me|what does it say|"
                                       r"whats it say|what is it|who)\b", said):
            if offer["kind"] == "digest":
                s.private_show = "Reading what you missed"
                return modes.read_out() or "Nothing, actually."
            modes.drop(offer["lines"])
            s.private_show = "Reading your message"
            return " ".join(modes.sentence(x) for x in offer["lines"])
        return None
    if NO.match(said):
        return persona.small_talk("declined")
    if not YES.match(said):
        return None
    if offer["kind"] == "event":
        title, day, at = json.loads(offer["text"])
        day = datetime.date.fromisoformat(day)
        at = datetime.datetime.strptime(at, "%H:%M").time() if at else None
        try:
            write_event(title, day, at)
        except Sorry as e:
            return str(e)
        except Exception as e:
            print("calendar write failed: %r" % e, flush=True)
            return "Sorry, I couldn't write to your calendar."
        return "Added. %s, %s." % (title, spoken_when(day, at))
    if offer["kind"] == "rename":
        return apply_rename(offer["text"])
    if offer["kind"] == "skill":
        import skills
        name, when, steps = json.loads(offer["text"])
        skills.save(name, when, steps)
        return "Saved. Say %s and I'll do it." % name.replace("-", " ")
    if offer["kind"] == "about me":
        persona.add_about(offer["text"])
        return persona.small_talk("noted")
    if offer["kind"] == "forget":
        save_notes([])
        return persona.small_talk("forgot all")
    if offer["kind"] == "task":             # hand the job to Claude Code
        _send_to_claude(offer["text"])
        return ""
    s.say(persona.small_talk("asking"))
    try:
        return think_hard(offer["text"])
    except Sorry as e:
        return str(e)


def no_repeat(said):
    """The cloud model now and then writes its whole answer twice in a row
    ("I'll keep it off the PC. Here's... I'll keep it off the PC. Here's...")."""
    half = len(said) // 2
    for cut in range(max(1, half - 2), min(len(said), half + 3)):
        a, b = said[:cut].strip(), said[cut:].strip()
        if a and a == b:
            return a
    return said


def talk(text):
    """Conversation, in character: the model with her personality, the
    conversation so far, and no tools (asking one small model to pick
    actions and be someone at once made it worse at each)."""
    system = (
        "You are " + persona.NAME + ", a voice assistant living on the user's Linux PC, "
        "in a spoken conversation with them. Each reply is said aloud: one "
        "or two short sentences, under 30 words, plain words, no lists, no "
        "markdown. Stay on the thread of the conversation: respond to what "
        "they just said, remember what was said earlier, and don't greet "
        "them again or start over. Now and then ask a short question back "
        "to keep it going, but not every time. Answer factual questions "
        "correctly and directly. You can't perform actions in a reply, so "
        "never say you did or will.\n"
        "What you can do when they ask plainly: open, close, move and swap "
        "apps and windows, search the web and YouTube, look things up on "
        "Wikipedia, music and volume, lights and themes, timers, weather, "
        "their calendar, homework and grades, PC status, find files, pass "
        "messages to Claude Code, text people from their phone (only when they say “text” and a name: then a draft is read out and sent on “send it”; in a chat reply you can't write, queue or send a text, so never say you have one ready). You may offer one of these when it fits "
        "('Want me to pull up your homework list?'); if they say yes it "
        "gets done.\n"
        + persona.ABOUT_USER + "\n" + notes_brief()
        + ("" if persona.plain() else persona.MODEL))
    body = {"model": MODEL, "stream": False, "think": False,
            "options": {"temperature": 0.7, "num_ctx": NUM_CTX,
                        "num_predict": 90},
            "messages": [{"role": "system", "content": system}] + convo()
            + [{"role": "user", "content": text}]}
    if not current().stream:
        out = llm.chat(body, 60)
        said = re.sub(r"<think>.*?(?:</think>|$)", "",
                      out["message"].get("content") or "", flags=re.S)
        return no_repeat(re.sub(r"\s+", " ", said).strip())
    said, aloud, thinking = "", current().voice_stream(), None
    for piece in llm.stream(body, 60):
        said += piece
        if thinking is None and len(said) >= 8:     # "<think>": not aloud
            thinking = said.lstrip().startswith("<think>")
            piece = said
        if thinking is False:
            aloud.feed(piece)
    if thinking is None:
        aloud.feed(said)
    said = re.sub(r"\s+", " ", re.sub(r"<think>.*?(?:</think>|$)", "", said,
                                      flags=re.S)).strip()
    if thinking:
        aloud.feed(said)
    aloud.close()
    current().said = said
    return said


def too_hard(text, follow=False):
    """Is this past what she should answer herself? "" (no: just talk),
    "ask" (a question for the bigger model) or "task" (a job for Claude
    Code). One word from the model."""
    body = {"model": MODEL, "stream": False, "think": False,
            "options": {"temperature": 0, "num_ctx": NUM_CTX, "num_predict": 4},
            "messages": [
                {"role": "system", "content":
                 "A user said this to a small voice assistant that can only "
                 "chat briefly. Sort it. Answer with one word.\n"
                 "TASK: an instruction to carry out work on their computer, "
                 "which a chat-only assistant cannot do. Examples: 'organize "
                 "my downloads folder', 'rename all my screenshots', "
                 "'install OBS plugins for me', 'fix the bug in my app', "
                 "'clean up my desktop', 'set up a backup', 'update my "
                 "website'. Imperatives about files, folders, installing, "
                 "fixing, setting up or coding are TASK even when phrased "
                 "politely. But 'write me a function that...' or 'how would "
                 "I code...' with no project of theirs named is a question: "
                 "HARDER.\n"
                 "HARDER: they want knowledge that takes real effort: "
                 "solving a maths or homework problem, explaining "
                 "something in detail or step by step, how-to "
                 "instructions, writing or reviewing something, today's "
                 "news or other recent events.\n"
                 "CHAT: everything else, including anything the assistant "
                 "has its own controls for: opening, closing, moving or "
                 "arranging apps and windows on the monitors, searching, "
                 "music, volume, lights, the desktop colour theme, timers, weather, their calendar, "
                 "homework list and grades. Also small talk, feelings, opinions, "
                 "jokes, advice about their day, and simple facts that fit "
                 "in one sentence (a capital city, who wrote a book, a "
                 "unit conversion)."},
                {"role": "user", "content": text}]}
    so_far = convo() if follow else []
    if so_far:                              # "set it to frost": it = ?
        body["messages"][0]["content"] += (
            "\nIt was said in a conversation; judge it with this context "
            "(a short reply that continues something the assistant has "
            "controls for is CHAT). Just before, the user said: “%s” and "
            "the assistant answered: “%s”" % (
                so_far[-2]["content"], so_far[-1]["content"]))
    try:
        out = llm.chat(body, 30)
        word = out["message"].get("content", "").upper()
    except Exception:
        return ""
    return "task" if "TASK" in word else "ask" if "HARDER" in word else ""


def converse(text):
    """Her side of a conversation turn: a spoken reply, or the word HARDER
    or TASK when it should go to the bigger model instead."""
    hard = too_hard(text, bool(convo()))
    if hard == "task":
        return "TASK"
    if high_mode():
        try:
            return think_hard(text)
        except Sorry:
            return talk(text)               # Claude unreachable: local
    # she's already thinking hard in this conversation: a real follow-up
    # ("but why does that go to one?") gets the same care, without asking
    deep = time.monotonic() < current().deep_until
    if deep and (hard or "?" in text or len(text.split()) >= 5):
        try:
            return think_hard(text)
        except Sorry:
            pass
    if hard:
        return "HARDER"
    return talk(text)


# What she's doing, while a task takes a moment (chip, notification, ticks).
WORKING_AS = {
    "ask_higher_model": "Looking that up", "look": "Looking at your screen",
    "look_at_screen": "Looking at your screen", "text_person": "Writing the text",
    "homework": "Checking your school stuff", "school_refresh": "Checking PowerSchool and Teams", "dump_add": "Adding it to Dump", "grades": "Checking your grades",
    "weather": "Checking the weather", "schedule": "Checking your calendar",

    "find_file": "Searching your files", "minecraft_status": "Checking the server",
    "good_morning": "Getting your rundown", "web_search": "Opening that",
    "open_app": "Opening it", "pc_status": "Checking the PC", "send_text": "Sending it",
    "play_music": "Starting Spotify",
    "welcome_back": "Catching you up",
}
WORKING_DELAY = 0.8             # quick things show nothing


class working:
    """with working("ask_higher_model"): ... -> after WORKING_DELAY the chip
    says what she's doing, a notification says it, and a soft tick plays
    until it's done. Costs nothing (all local)."""

    def __init__(self, name):
        self.label = WORKING_AS.get(name, "Working on it")
        self.done = threading.Event()
        self.session = current()        # a phone's request: the phone shows its dots

    def __enter__(self):
        if self.session.aloud:
            self.session.spawn(self.show)
        return self

    def show(self):
        if self.done.wait(WORKING_DELAY):
            return
        status(working=self.label, working_at=time.time())
        adapters.notify().show(persona.NAME, self.label + "…", timeout_ms=60000, wait=False)
        voice.ticking(self.done)

    def __exit__(self, *exc):
        self.done.set()
        if self.session.aloud:
            status(working="")


def perform(calls, retry=None):
    """Run the calls in order. Returns what each had to say. retry: called
    if a call says Sorry; may return a replacement list of results."""
    said = []
    for name, args in calls:
        try:
            with working(name):
                done = ACTIONS[name]["fn"](**args)
        except Offline as e:
            done = str(e)
        except Sorry as e:
            again = retry() if retry else None
            if again is not None:
                return again
            done = str(e)
        except TypeError:
            done = "Sorry, I didn't understand that"
        except Exception as e:              # a bug shouldn't end in silence
            print("action %s failed: %r" % (name, e), flush=True)
            done = "Sorry, that went wrong"
        if done:
            said.append(done)
    return said


# --- one brain: the model acts and talks in the same turn ----------------------
# (Used when brainconf says "agent". The idea is the one the Grok Bot clones
# use: a single model in a loop: it sees the conversation, calls actions as
# tools, is shown what they returned, and then answers. What stays in code:
# anything that needs a yes first. A text is drafted by a tool, read out
# word for word, and sent only by answer_text().)

AGENT_HIDDEN = {"chat", "brain", "switch_brain", "private_mode", "rename", "live_mode", "my_voice", "heads_up", "look", "hush",
                "open_page", "welcome_back"}   # (rules catch "open your settings"; offering it cost the 9B 2 of 28)
# (live_mode stays visible: "switch back to your normal voice" mid-session)
# Offered only to a bigger brain: given to a local 9B, "reminders" made it
# drop "skip this song" 3 times out of 3. The rules and note_list's
# fallback still reach the planner's reminders on the local brain.
BIG_BRAIN_ONLY = {"reminders", "school_refresh", "what_matters"}   # rules catch "I turned in ..."


def device_caps():
    """The CAPABILITIES this device has right now. Only the ones that were
    ever checked are checked (a planner provider, Minecraft servers,
    Hyprland, the lights and theme commands, audio outputs); the rest are
    taken as there on a Linux desktop, as they always were, so no action
    the brain was offered before is hidden now."""
    have = set(CAPABILITIES)
    try:
        import providers
        got = providers.get()
        if got is None:
            have -= {"planner", "email"}
        elif not hasattr(got, "email"):
            have.discard("email")
    except Exception:
        have -= {"planner", "email"}
    if not settings.section("minecraft_servers"):
        have.discard("minecraft")
    if not on_hyprland():
        have.discard("windows")
    cmds = settings.section("commands")
    if not (cmds.get("lights_on") or cmds.get("lights_off")):
        have.discard("lights")
    if not cmds.get("theme_set"):
        have.discard("theme")
    if not AUDIO_KEYS:
        have.discard("audio_outputs")
    return have


def not_set_up():
    """Actions this device has nothing behind (no calendar provider, no
    Minecraft server, not on Hyprland...): never offered to a model. From
    each action's needs (see CAPABILITIES)."""
    have = device_caps()
    return {name for name, a in ACTIONS.items()
            if not set(a.get("needs") or ()) <= have}


def agent_hidden():
    try:
        small = llm.target()["kind"] == "ollama"
    except Exception:
        small = True
    hidden = (AGENT_HIDDEN | BIG_BRAIN_ONLY if small else AGENT_HIDDEN) | not_set_up()
    # Typing into the focused window (which may be a terminal) and pressing
    # Enter is only done when you say "type ..." yourself (the rules), unless
    # settings "agent_can_type": true lets the brain do it on its own.
    if not settings.load().get("agent_can_type"):
        hidden |= {"type_text", "press_key"}
    return hidden
AGENT_ROUNDS = 3                # the small local model; a bigger brain gets more


def agent_rounds():
    """How many tool rounds one request may take: a skill needs one to
    read it and one per step. "rounds" in a brain's settings overrides."""
    conf = llm.target()
    return int(conf.get("rounds") or (5 if conf["kind"] == "ollama" else 8))
AGENT_SAYS = {                  # how a tool is described to the one brain
    "ask_higher_model": "Find something out on the internet, or think a hard "
                        "question through properly: news, recommendations, "
                        "prices, facts you are not sure of, homework-level "
                        "maths or science. Takes about ten seconds and "
                        "returns the answer to say. Pass their question with "
                        "every name and place exactly as they said it (never "
                        "swap a place for a nearby city).",
    "web_search": "OPEN A BROWSER WINDOW with search results (or a site: "
                  "youtube, maps, amazon...). Only when they want to see or "
                  "watch something; to just answer a question use "
                  "ask_higher_model instead."}
AGENT_VERBATIM = {"ask_higher_model", "good_morning", "read_claude", "missed", "what_matters"}   # said as returned


def spoken_clean(text):
    """A model reply made fit to say: no markdown, no list, not a speech."""
    text = re.sub(r"<think>.*?(?:</think>|$)", "", text or "", flags=re.S)
    text = re.sub(r"[*_#`]+", "", text)
    text = re.sub(r"\s*\n\s*[-•]\s*", " ", text)
    text = re.sub(r"\s+", " ", re.sub(r"\s*[—–]\s*", ", ", text)).strip()
    parts = re.split(r"(?<=[.!?]) ", text)
    while len(parts) > 1 and len(" ".join(parts).split()) > 45:
        parts.pop()                         # long-winded: drop the tail
    return " ".join(parts)


def agent_tools():
    hidden = agent_hidden()
    return [{"type": "function", "function": {
        "name": name, "description": AGENT_SAYS.get(
            name, a["description"].replace("(rules only) ", "")),
        "parameters": {
            "type": "object",
            "required": [k for k, v in a["params"].items()
                         if not v.startswith("optional")],
            "properties": {k: {"type": "string", "description": v}
                           for k, v in a["params"].items()}}}}
        for name, a in ACTIONS.items() if name not in hidden
        and not (offline() and name in ("ask_higher_model", "look"))]


def agent_system():
    return (
        "You are " + persona.NAME + ", a voice assistant living on the user's Linux PC "
        "(two monitors, left and right), talking with them out loud. What "
        "they say reaches you through speech recognition and may be "
        "slightly misheard.\n"
        "How to answer:\n"
        "- If they want something done or looked up and a tool fits, call "
        "it (several tools for several requests). A place such as 'on the "
        "left screen' goes in that tool's 'where' argument.\n"
        "- After a tool has run you are shown its result. Then say what "
        "happened or what you found in one short spoken sentence, in your "
        "own words, using only what the result shows (add no details of "
        "your own). Don't read out long lists: give the gist. Don't tack "
        "a question on the end unless you really need the answer.\n"
        "- If no tool fits (a question you know the answer to, small talk, "
        "an opinion, a joke), just answer, in character: one or two short "
        "sentences, under 35 words. Asked for a joke, tell one.\n"
        "- Never say you did something unless a tool result shows it. "
        "Never invent a tool result.\n"        "- A mood or a remark ('I'm bored', 'I'm tired', 'that was "
        "rough') is talk, not a request: answer it, change nothing on "
        "the PC.\n"
        "- Two requests in one sentence need two tool calls; say only "
        "what you actually called.\n"
        "- Mid-conversation, don't call a tool just because a topic "
        "(homework, music, a game) is mentioned: only when they ask for "
        "it. Words that don't seem meant for you get a short 'what was "
        "that?' and no tool.\n"
        "- Texting: call text_person with who and what in one string "
        "('sam to hop on the game'). It only prepares a draft; the user "
        "is then asked to confirm. Never say a text was sent.\n"
        "- If the words make no sense, say you didn't catch it, briefly.\n"
        "- To remember something for them ('keep in mind', 'don't forget', "
        "'remember that') you must call note_add; saying you will "
        "remember without calling it is a lie.\n"
        "- 'start/launch/bring up X' is open_app (restart_app only when "
        "they say restart or reopen). 'mute', 'louder', 'quieter', 'too "
        "loud' are the volume tool, never the window tool. 'bright', "
        "'dark', 'RGB' are the lights tool.\n"
        "Examples: 'start steam over on the right' -> open_app(app=steam, "
        "where=right monitor). 'bring up maps and mute it' -> "
        "open_app(app=maps) and volume(change=mute). 'keep in mind my "
        "locker code is 12 34 5' -> note_add.\n"
        "Everything you write is spoken aloud: plain words, no markdown, no "
        "lists, no emoji.\n"
        "Apps: %s.\nWebsites: %s.\n" % (", ".join(sorted(APP_ALIASES)),
                                       ", ".join(sorted(SITES)))
        + ("You have NO internet lookups and must not guess at anything "
           "current (news, scores, prices, releases, opening hours, who won, "
           "today's conditions somewhere): for those say briefly that private "
           "mode is on so you can't look it up, and call no tool. Opinions, advice, "
           "suggestions and general knowledge are yours: just answer them. "
           "web_search only when they ask to SEE a page or video.\n"
           if offline() else "")
        + skills_brief()
        + persona.ABOUT_USER + "\n" + notes_brief()[:4000]
        + ("" if persona.plain() else persona.MODEL))


def skills_brief():
    """The skills she has, for the brain's prompt."""
    try:
        import skills
        have = skills.index()
    except Exception as e:
        print("skills unreadable: %r" % e, flush=True)
        return ""
    if not have:
        return ""
    return ("Your skills (saved recipes). When what they say fits one, call "
            "use_skill with its name first and then do its steps:\n" + have + "\n"
            "To learn a new one they describe, call save_skill. To look back "
            "at earlier conversations, call recall.\n")


def agent_turn(text, run=None):
    """One request, start to finish. Returns (calls made, spoken reply).
    run: stands in for perform() in tests."""
    # The talk so far goes in as a transcript, not as chat turns: with her
    # own earlier plain answers in front of it as turns, a 9B model copies
    # them and "answers" a request (a timer, homework) without calling the
    # tool. Past tool results are not in it, so old facts can't be reused.
    system = agent_system()
    so_far = convo()[-8:]
    if so_far:
        system += ("\nThe conversation so far (for context only; anything "
                   "they ask for NOW still needs its tool called NOW, and "
                   "facts must come from a fresh tool result):\n" + "\n".join(
                       "%s: %s" % ("They" if m["role"] == "user" else "You",
                                   m["content"][:200]) for m in so_far))
    messages = [{"role": "system", "content": system},
                {"role": "user", "content": text}]
    made = []
    for step in range(agent_rounds()):
        body = {"model": MODEL, "stream": False, "think": False,
                "tools": agent_tools(),
                "options": {"temperature": 0.0 if step == 0 else 0.4, "num_ctx": NUM_CTX,
                            "num_predict": 300},
                "messages": messages}
        msg = llm.chat(body, 90)["message"]
        calls = []
        for call in msg.get("tool_calls") or []:
            fn = call["function"]
            if fn["name"] in ACTIONS and fn["name"] not in agent_hidden():
                args = fn.get("arguments") or {}
                if isinstance(args, str):
                    args = json.loads(args)
                wanted = ACTIONS[fn["name"]]["params"]
                calls.append((fn["name"], {
                    k: str(v) for k, v in args.items()
                    if k in wanted and v not in (None, "", "null", "none")}))
        if not calls:
            return made, spoken_clean(msg.get("content"))
        print("   brain -> %s" % calls, flush=True)
        results = (run or perform)(calls)
        made += calls
        spoken = [r[2] if isinstance(r, tuple) else persona.say(r) for r in results]
        # She is now waiting on a yes/no (a drafted text, an event to add):
        # that question is said exactly as the tool put it, not reworded.
        if current().pending or any(n in ENDS_TALK or n in AGENT_VERBATIM for n, _ in calls):
            return made, " ".join(spoken)
        messages.append({"role": "assistant", "content": msg.get("content") or "",
                         "tool_calls": msg["tool_calls"]})
        shown = [("%s. %s" % (r[0], r[1]) if isinstance(r, tuple) else str(r))[:1200]
                 for r in results] or ["done"]
        for (name, _), result in zip(calls, shown + ["done"] * len(calls)):
            messages.append({"role": "tool", "tool_name": name, "content": result})
    return made, " ".join(spoken)


def handle_agent(text, follow):
    """handle() for the one-brain mode, after any waiting yes/no was dealt
    with. Plain commands still take the instant rule path."""
    quote = "“%s”" % text
    calls = None
    if not follow or ended(text) or COMMAND_START.match(strip_filler(clean(text))):
        calls = match(text)
        if calls and all(n == "chat" and a.get("kind") not in ("bye", "thanks")
                         for n, a in calls):
            calls = None                    # small talk is hers to answer now
    if calls:
        return False                        # handle() runs them the usual way
    try:
        made, reply = agent_turn(text)
    except Exception as e:
        print("brain unavailable: %r" % e, flush=True)
        return False                        # the old way still works
    print("%r -> %s (brain)\n   she said: %r" % (text, made, reply), flush=True)
    s = current()
    s.confused = 0
    reply = reply or "Done."
    s.history.append((text, "you ran " + "; ".join(n for n, _ in made) if made
                    else "you answered: " + reply))
    remember(text, reply if len(reply) <= 160 else reply[:160].rsplit(" ", 1)[0] + "...")
    notify(reply, quote, say=reply)
    if not any(n in ENDS_TALK for n, _ in made):
        s.follow_up.set()
    return True


WANTS_BROWSER = re.compile(
    r"\b(?:search|google|look (?:it |this |that )?up|browse|open|show me|"
    r"pull up|bring up|go to|on (?:youtube|google|reddit|amazon|maps|the web|"
    r"wikipedia|github|twitch|spotify)|videos?(?! games?)|images?|pictures?|photos?|"
    r"directions|link|website|page)\b")


def handle(text, dry=False, follow=False, session=None):
    """Act on one spoken sentence (see _handle); keeps the HUD's state right:
    "thinking" while it runs, then "listening" if she waits on a reply.
    session: whose conversation it is (default: current(), which outside a
    request is the voice session VOICE)."""
    with use(session):
        if not dry:
            status("thinking", heard=text)
        try:
            return _handle(text, dry, follow)
        finally:
            if not dry:                     # only the service listens for a reply
                status("listening" if current().follow_up.is_set() and SERVICE[0] else "idle")


def _handle(text, dry=False, follow=False):
    """Act on one spoken sentence. follow: it was said in reply to her,
    without the wake word."""
    s = current()
    s.raw = text
    s.fresh()                               # a new request may be spoken
    persona.refresh()                       # name / personality / voice (settings.py)
    use_brain()                             # which model, where (llm.py)
    sorry = "Sorry, I didn't understand that"
    quote = "“%s”" % text

    def from_model():
        try:
            if "?" in text or re.match(r"(?:when|what|where|who|which|how|do|did"
                                       r"|is|am|are)\b", clean(text)):
                if notes_about(text):       # something she was told
                    return [], converse(text)
            hard = too_hard(text, follow)   # past her? offer the big model
            if hard == "ask" and high_mode():
                return [], think_hard(text)
            if hard:
                return [], "TASK" if hard == "task" else "HARDER"
            calls, reply = ask_model(text, follow)
        except Exception as e:
            print("model unavailable: %s" % e, flush=True)
            if isinstance(e, urllib.error.URLError):    # Ollama is off
                if high_mode():
                    try:
                        return [], think_hard(text)
                    except Sorry:
                        pass
                return [], persona.small_talk("asleep")
            return None, None
        print("   model -> %s %r" % (calls, reply), flush=True)
        return calls, reply

    if not dry and s.pending and ended(text) and (
            ended(text)[0] == "hush" or s.pending.get("kind") != "text"):
        # "Stop it, Delilah" after "Which Jake?" is not a name (it was once
        # looked up as a contact). A draft still takes "no thanks".
        print("   %r: dropped her %s question" % (text, s.pending.get("kind")), flush=True)
        s.pending.clear()
    if not dry and s.pending:
        settled = answer_pending(text)
        if settled is not None:
            print("%r -> answered her offer: %r" % (text, settled),
                  flush=True)
            if settled:
                remember(text, "(read your messages)" if s.private_show else settled)
                notify(persona.NAME, settled, say=settled)
                if s.text_sent.is_set() or s.end_after.is_set():   # that was the job, done
                    s.text_sent.clear()
                    s.end_after.clear()
                    s.convo.clear()
                    s.done.set()
                else:
                    s.follow_up.set()
            return
    if AGENT and not dry and handle_agent(text, follow):
        return
    asked = convo()[-1]["content"] if follow and convo() else ""
    named = [w for w in clean(text).split() if w in theme_names()]
    if ended(text):                         # "stop", "thanks", "that's all":
        calls, how = [ended(text)], "rule"  # always the rule, mid-talk too
    elif asked.startswith("Which theme?") and named:
        calls, how = [("theme", {"name": named[0]})], "rule"   # "frost"
    elif follow and not COMMAND_START.match(strip_filler(clean(text))):
        # a reply to her: the model reads it with the conversation, and
        # either acts on it ("yes", "the right one") or just talks back
        calls, how = None, "reply"
    else:
        calls, how = match(text), "rule"
    reply = None
    more = re.match(r"(?:and|also|plus|then|oh and) ", clean(text))
    if not calls and how == "reply" and not dry and not (
            more or wants_action(text)):    # "and discord too" = more to do
        try:
            calls, reply = [], converse(text)   # just talking
        except Exception as e:
            print("model unavailable: %s" % e, flush=True)
    elif not calls:
        how = "model" if how == "rule" else how
        calls, reply = from_model()
    # A question is for answering. When the model's idea was to open a web
    # search for something that wasn't a request to search ("what's a good
    # Roblox map to play?"), she finds out and tells you instead.
    if (calls and not dry
            and all(name == "web_search" for name, _ in calls)
            and not WANTS_BROWSER.search(clean(text))):
        print("   %s -> answering instead of opening a browser" % calls,
              flush=True)
        try:
            s.say(persona.small_talk("asking"))
            calls, reply = [], think_hard(text)
        except Sorry:
            pass                            # no answer: the search after all
    print("%r -> %s (%s)" % (text, calls, how), flush=True)
    if dry:
        if not calls and reply:
            print("   reply: %s" % reply)
        return
    if not calls:
        unclear = reply and reply.strip(" .!").upper() == "UNCLEAR"
        if unclear:
            reply = persona.small_talk("unclear")
        token = (reply or "").strip(" .!").upper()
        if token in ("HARDER", "TASK") and offline():   # private mode: no cloud
            reply = persona.small_talk("offline task" if token == "TASK" else "offline")
            token = ""
        if token in ("HARDER", "TASK"):     # past her: offer the big model
            kind = "task" if token == "TASK" else "ask"
            ask = text
            if kind == "task" and convo():  # Claude Code wasn't listening:
                ask = "%s (Sent by voice through %s. What was said " \
                      "just before, for context: %s)" % (text, persona.NAME, " / ".join(
                          "%s: %s" % ("me" if m["role"] == "user" else
                                      persona.NAME, m["content"])
                          for m in convo()[-4:]))
            s.pending.update(kind=kind, text=ask, at=time.monotonic())
            offer = persona.small_talk("offer " + kind)
            print("   she offered (%s): %r" % (kind, offer), flush=True)
            remember(text, offer)
            notify(offer, quote, say=offer)
            s.follow_up.set()
            return
        s.history.append((text, "you answered: " + reply if reply and not unclear
                        else "not understood"))
        if reply and not unclear:
            remember(text, reply)
        print("   she said: %r" % (reply or sorry), flush=True)
        notify(reply or sorry, quote, say=reply or None)
        # Twice in a row she couldn't make sense of what she heard: that is
        # the room talking, not the user talking to her. She lets go.
        s.confused = s.confused + 1 if (unclear or not reply) else 0
        if s.confused >= 2:
            s.confused = 0
            s.convo.clear()
            s.done.set()
            return
        if reply:
            s.follow_up.set()                 # a conversation: keep listening
        else:
            stay()                          # "say it again", no name needed
        return

    def retry():
        # "pull up some lofi videos" looks like "open an app" to the rules;
        # when a single rule-made call fails, let the model have a go.
        # Only a different action counts: a reply with no action is the
        # model talking ("Okay, closing all your tabs now.") about something
        # nothing did, so the honest Sorry is said instead.
        again, reply = from_model()
        if again:
            calls[:] = again
            return perform(again)
        return None

    # (a text that couldn't be prepared must say why, not turn into small
    # talk or some other command the model guesses at)
    said = perform(calls, retry if how == "rule" and len(calls) == 1
                   and calls[0][0] != "text_person" else None)
    s.history.append((text, "you ran " + "; ".join(
        "%s(%s)" % (n, ", ".join("%s=%s" % kv for kv in a.items()))
        for n, a in calls)))
    if len(said) == 1 and isinstance(said[0], tuple):
        print("   she said: %r" % said[0][2], flush=True)
        notify(said[0][0], said[0][1], say=said[0][2])   # title, body, spoken
    elif said:
        titles = [x[0] if isinstance(x, tuple) else x for x in said]
        spoken = [x[2] if isinstance(x, tuple) else persona.say(x)
                  for x in said]
        print("   she said: %r" % ". ".join(t.rstrip(".") for t in spoken), flush=True)
        notify(" · ".join(titles), quote,
               say=". ".join(t.rstrip(".") for t in spoken) + ".")
    last = said[-1] if said else ""
    last = last[2] if isinstance(last, tuple) else last
    s.confused = 0
    if calls and calls[0] in (("chat", {"kind": "bye"}),
                              ("chat", {"kind": "thanks"})):
        s.convo.clear()                       # conversation over
        s.deep_until = 0.0
        s.done.set()
        return
    if calls and calls[0][0] == "chat":
        remember(text, last)                # small talk is conversation too
        if calls[0][1].get("kind") in ("hello", "how are you", "who are you",
                                       "talk"):
            s.follow_up.set()                 # you said hi: she stays with you
    elif said:
        # what she said out loud, in plain words and kept short: the model
        # copies the shape of earlier turns, so no brackets or long lists
        spoke = " ".join(x[2] if isinstance(x, tuple) else persona.say(x)
                         for x in said)
        remember(text, spoke if len(spoke) <= 160
                 else spoke[:160].rsplit(" ", 1)[0] + "...")
    if any(name in ENDS_TALK for name, _ in calls):
        return                              # nothing to add after these
    if last.rstrip().endswith("?") or follow:
        s.follow_up.set()                     # she asked back / still talking
    else:
        stay()                              # done; anything else?


def vocabulary():
    """Words Whisper should expect, so it spells them our way."""
    return (["Steam", "Discord", "Firefox", "Spotify", "OBS", "headphones",
             "workspace", "theme", "YouTube", "Wikipedia", "GPU",
             "search for", "right monitor", "left monitor", "homework",
             "grades", "tell Claude", "Claude's last message", "text"]
            + [str(w) for w in settings.section("vocabulary") or []]
            + texts.recent_names() + themes())


# Names Whisper keeps getting wrong in your voice: settings "word_fixes",
# [[regex, replacement], ...] (e.g. [["\\bdelila\\b", "Delilah"]]). Fixed
# in what was heard before anything reads it.
def fix_words(text):
    for pair in settings.section("word_fixes") or []:
        try:
            pat, to = pair
            text = re.sub(pat, to, text, flags=re.I)
        except (ValueError, TypeError, re.error) as e:
            print("word_fixes: skipped %r (%s)" % (pair, e), flush=True)
    return text


# --- the old global names ---------------------------------------------------
# The conversation used to be module globals here (commands.PENDING, CONVO,
# FOLLOW_UP, ...). It is the Session's now (current().pending ...). The old
# names still work, and follow the session in use: commands.PENDING (and a
# plugin's "from commands import PENDING") is the current session's pending
# offer, at the moment it is used. One-element lists (DEEP_UNTIL[0]) and
# plain values (RAW, STREAM, _convo_at) map onto the session's attributes;
# assigning them (commands.STREAM = True) sets the current session's.

class _Live:
    """An old name for a container of the current session (a dict, deque,
    Event or Queue): every use goes to current().<attr>."""
    __slots__ = ("_attr",)

    def __init__(self, attr):
        object.__setattr__(self, "_attr", attr)

    def _get(self):
        return getattr(current(), self._attr)

    def __getattr__(self, name):
        return getattr(self._get(), name)

    def __len__(self):
        return len(self._get())

    def __bool__(self):
        return bool(self._get())

    def __iter__(self):
        return iter(self._get())

    def __contains__(self, item):
        return item in self._get()

    def __getitem__(self, key):
        return self._get()[key]

    def __setitem__(self, key, value):
        self._get()[key] = value

    def __delitem__(self, key):
        del self._get()[key]

    def __eq__(self, other):
        return self._get() == other

    def __repr__(self):
        return "<%s of %r: %r>" % (self._attr, current(), self._get())


class _Slot:
    """An old one-element list (DEEP_UNTIL[0]) for a session attribute."""
    __slots__ = ("_attr",)

    def __init__(self, attr):
        self._attr = attr

    def __getitem__(self, i):
        if i not in (0, -1):
            raise IndexError(i)
        return getattr(current(), self._attr)

    def __setitem__(self, i, value):
        if i not in (0, -1):
            raise IndexError(i)
        setattr(current(), self._attr, value)

    def __len__(self):
        return 1

    def __iter__(self):
        return iter([self[0]])

    def __repr__(self):
        return repr([self[0]])


_LIVE = {"CONVO": "convo", "HISTORY": "history", "PENDING": "pending",
         "FOLLOW_UP": "follow_up", "FOLLOW_SOFT": "follow_soft",
         "CLAUDE_ONLY": "claude_only", "DONE": "done", "END_AFTER": "end_after",
         "TEXT_SENT": "text_sent", "ENROLL": "enroll", "DICTATION": "dictation"}
_SLOTS = {"PRIVATE_SHOW": "private_show", "SAID": "said", "DEEP_UNTIL": "deep_until",
          "CONFUSED": "confused", "ENROLL_OTHER": "enroll_other"}
_VALUES = {"RAW": "raw", "STREAM": "stream", "_convo_at": "convo_at"}
_OLD = {**{k: _Live(v) for k, v in _LIVE.items()}, **{k: _Slot(v) for k, v in _SLOTS.items()}}


def __getattr__(name):
    if name in _OLD:
        return _OLD[name]
    if name in _VALUES:
        return getattr(current(), _VALUES[name])
    raise AttributeError("module 'commands' has no attribute %r" % name)


class _Module(type(sys)):
    def __setattr__(self, name, value):
        if name in _VALUES:                 # commands.RAW = "" / commands.STREAM = True
            setattr(current(), _VALUES[name], value)
        elif name in _OLD:
            raise AttributeError("commands.%s is the session's now: change it in place, "
                                 "or set current().%s" % (name, {**_LIVE, **_SLOTS}[name]))
        else:
            super().__setattr__(name, value)


sys.modules[__name__].__class__ = _Module


# --- the actions, by topic -------------------------------------------------
# They live in actions/<topic>.py so they can be found. Imported here, at
# the very end, because they use everything above; every
# name is re-exported so commands.<name> still works everywhere. (Except the
# app-list and keyboard caches, _apps and _keyboard: apps() and keyboard()
# fill them in actions/pc.py, so commands._apps stays None.)

from actions.pc import (_apps, apps, find_app, monitors, ws_of, place_workspace,
                        place_words, go_to, windows_of, settle, send_window, open_app,
                        close_app, move_window, restart_app, swap_windows, side_by_side,
                        TERMINALS, _keyboard, keyboard, press, type_text, press_key,
                        go_to_place, workspace, screenshot, find_file, window)
from actions.media import audio_output, volume, media
from actions.desktop import themes, theme_names, theme, lights, goodnight, lock, pc_status
from actions.info import (mc_servers, mc_ping, minecraft_status, timer, time_now,
                          web_search, look_up, where, _nws, nws, weather_nws, weather,
                          calculate)
from actions.planner import (parse_event, write_event, spoken_when, add_event, _brief,
                             day_of, schedule, homework, grades, planner_reminders,
                             spoken_reminder, reminders, week, email_digest)
from actions.notes import (NOTES, NOTES_MAX, notes, save_notes, my_notes, notes_about,
                           notes_brief, note_add, note_list, note_forget)
from actions.claude import summarize, read_claude, _send_to_claude, tell_claude
from actions.messages import (NOT_PEOPLE, contact_name, offer_text, text_person,
                              answer_text)
from actions.assistant import (heads_up, show_texts, MODE_WORDS, set_mode, missed,
                               my_voice, chat, good_morning, sign_off, BRAIN_WORDS,
                               brain_named, brain_line, switch_brain, open_page,
                               live_mode, private_mode, NAME_OK, rename, apply_rename,
                               use_skill, save_skill, recall, about_me, hush)
from actions.briefing import (candidates, spoken as brief_spoken, left_on_read, unanswered,
                              mail_lines, gather, what_matters, welcome_line, welcome_back)

# The order the actions are offered to the models (tool lists, prompts) is
# the order they were written in, before the split. Kept exactly: a new
# action not listed here goes at the end.
ACTION_ORDER = ("open_app", "close_app", "move_window", "restart_app", "swap_windows",
                "side_by_side", "type_text", "press_key", "minecraft_status",
                "add_event", "go_to_place", "audio_output", "volume", "media", "theme",
                "lights", "goodnight", "workspace", "screenshot", "timer", "time_now",
                "web_search", "look_up", "weather", "schedule", "homework",
                "grades", "reminders", "note_add", "note_list", "note_forget",
                "heads_up", "show_texts", "set_mode", "missed", "my_voice",
                "read_claude", "tell_claude", "text_person", "chat", "good_morning",
                "find_file", "window", "lock", "pc_status", "calculate", "switch_brain",
                "open_page", "live_mode", "private_mode", "rename", "use_skill",
                "save_skill", "recall", "about_me", "hush", "brain", "ask_higher_model",
                "look")


def _keep_order():
    """Put ACTIONS (the same dict object) back in ACTION_ORDER."""
    order = [n for n in ACTION_ORDER if n in ACTIONS] + [
        n for n in ACTIONS if n not in ACTION_ORDER]
    ordered = {n: ACTIONS[n] for n in order}
    ACTIONS.clear()
    ACTIONS.update(ordered)


_keep_order()


def actions_spec():
    """The action registry as data, for docs/actions.json (the phone app and
    the docs read it) and `delilah actions --json`. Only what describes an
    action, never what this device has: the same settings give the same
    file. (A parameter description may name settings, like audio_output's
    outputs, so docs/actions.json is made with the default settings:
    tests/test_actions_json.py --write.)"""
    ruled = {name for _, name, _ in RULES}
    out = []
    for name, a in ACTIONS.items():
        entry = {"name": name, "description": a["description"],
                 "params": {k: {"description": v, "optional": v.startswith("optional")}
                            for k, v in a["params"].items()},
                 "needs": list(a.get("needs") or ()),
                 "confirm": bool(a.get("confirm")),
                 "sends_off_device": bool(a.get("sends_off_device")),
                 "rule": name in ruled,
                 # where a brain is never shown it: "agent" = the one-brain
                 # loop (agent_tools), "picker" = the small model (ask_model)
                 "hidden_from": [w for w, s in (("agent", AGENT_HIDDEN), ("picker", HIDDEN))
                                 if name in s]}
        if a["fn"].__module__.startswith("delilah_plugin_"):
            entry["plugin"] = True
        out.append(entry)
    return {"version": 1, "capabilities": CAPABILITIES, "actions": out}


# ---- plugins: your own actions (settings "plugins": ["~/my_actions.py", ...]) ----
# A plugin is a Python file that registers actions with @action, exactly like
# actions/*.py (from commands import action, Sorry, sh, fetch, clean ...),
# with the same needs= / confirm= / sends_off_device= keywords (a plugin
# that needs nothing special leaves them out and is always offered), and
# may define:
#   RULES   = [(regex, "action_name", lambda m: {args}), ...]   tried before hers
#   WORKING = {"action_name": "Checking the snow"}               the HUD's words
# A plugin that fails to load is skipped (the reason is printed once); it
# never stops her. Plugins run with her rights: only load files you trust.
def _load_plugins():
    import importlib.util
    for i, path in enumerate(settings.load().get("plugins") or []):
        path = os.path.expanduser(str(path))
        try:
            spec = importlib.util.spec_from_file_location("delilah_plugin_%d" % i, path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        except Exception as e:
            print("plugin %s didn't load: %r" % (path, e), flush=True)
            continue
        rules = [r for r in getattr(mod, "RULES", []) if len(r) == 3 and r[1] in ACTIONS]
        RULES[1:1] = rules                  # after the stop rule, before hers
        WORKING_AS.update(getattr(mod, "WORKING", {}) or {})
        print("plugin %s: %d rule%s" % (os.path.basename(path), len(rules), "" if len(rules) == 1 else "s"), flush=True)


_load_plugins()
