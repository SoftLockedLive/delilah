"""Modes: how much she interrupts you (settings "heads_up": "mode").

  normal   everything as set up on the Alerts tab
  gaming   nothing on the game screen (no HUD). Messages: "Text from Sam.
           Want to hear it?" and only read after you say yes. Claude being
           done and downloads are kept for later; calendar and "Claude needs
           your OK" are still said, short.
  focus    homework / coding: messages and downloads kept for later; Claude,
           calendar and "needs your OK" said as usual.
  quiet    nothing said at all (a call, a recording, a movie). She still
           answers her name; everything is kept for later.

"auto_gaming" (on by default): while a game runs (Steam/Proton, Heroic,
Prism Minecraft, Sober) normal turns into gaming by itself and back when the
game closes. Saying "normal mode" mid-game sticks until that game closes.

Whatever was kept is the digest: leaving a mode she says what you missed in
one line ("two Claude replies and one message"), and "what did I miss"
reads it. Kept items expire after 3 hours.
"""

import os
import re
import threading
import time

import settings as config

MODES = ("normal", "gaming", "focus", "quiet")
SPOKEN = {"normal": "normal", "gaming": "gaming", "focus": "focus", "quiet": "quiet"}

# what each mode does with each kind of heads-up:
#   say = as usual, short = said without the blip, ask = "want to hear it?",
#   keep = into the digest, said nothing
POLICY = {
    "normal": {"calendar": "say", "download": "say", "claude": "say",
               "waiting": "say", "message": "ask", "nudge": "say",     # texts: only after your yes
               "welcome": "say"},
    "gaming": {"calendar": "short", "download": "keep", "claude": "keep",
               "waiting": "short", "message": "ask", "nudge": "short",
               "welcome": "keep"},
    "focus":  {"calendar": "say", "download": "keep", "claude": "say",
               "waiting": "say", "message": "keep", "nudge": "say",
               "welcome": "short"},
    "quiet":  {"calendar": "keep", "download": "keep", "claude": "keep",
               "waiting": "keep", "message": "keep", "nudge": "keep",
               "welcome": "keep"},
}
# ("welcome" = the "welcome back" when you return to the PC, proactive.py:
# "keep" there means it is simply not said; what it would have named stays
# in the digest anyway)
KEEP_FOR = 3 * 3600
# "normal" picked (by voice, or from another process such as a settings
# page) while a game runs: poll() in the service sees this file and stays normal
NORMAL_NOW = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "delilah-mode-normal")

# a game is running: Steam's reaper, Proton (Steam or Heroic), Prism's
# Minecraft client, Sober (Roblox); plus any regexes in settings "games"
# (matched against each process's command line)
GAME = re.compile(r"\breaper SteamLaunch AppId=[1-9]|/proton (?:waitforexitandrun|run) "
                  r"|org\.prismlauncher\.EntryPoint|(?:^|/)sober(?: |$)")
_extra = {"src": None, "re": None}


def _games():
    more = [g for g in (config.load().get("games") or []) if isinstance(g, str) and g]
    if more != _extra["src"]:
        try:
            _extra.update(src=more, re=re.compile("|".join(more)) if more else None)
        except re.error as e:
            print("settings games: %s" % e, flush=True)
            _extra.update(src=more, re=None)
    return _extra["re"]

_lock = threading.Lock()
_kept = []                      # [{"kind", "line", "shown", "at"}]
_state = {"auto": False, "game": None, "override": None, "last": "normal", "game_since": None}


def game_running():
    """The game's process line, or None. Reads /proc, a few ms."""
    extra = _games()
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open("/proc/%s/cmdline" % pid, "rb") as f:
                line = f.read(600).replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:
            continue
        if GAME.search(line) or (extra and extra.search(line)):
            return line
    return None


def chosen():
    return config.heads_up()["mode"]


def current():
    """The mode in force now: the chosen one, or gaming while a game runs
    (auto) unless you said "normal mode" during this game."""
    on = config.heads_up()
    mode = on["mode"]
    if mode != "normal" or not on["auto_gaming"]:
        _state["override"] = None
        return mode
    game = _state["game"]
    if not game:
        _state["override"] = None
        return "normal"
    return "normal" if _state["override"] == game else "gaming"


def poll():
    """Called every few seconds by proactive.run(): is a game running?
    Returns (old, new) when the mode in force changed, else None."""
    on = config.heads_up()
    game = game_running() if on["auto_gaming"] and on["mode"] == "normal" else None
    # the same game: keep its key stable (the first 120 chars of its line)
    _state["game"] = game[:120] if game else None
    if game and not _state["game_since"]:
        _state["game_since"] = time.time()
    elif not game:
        _state["game_since"] = None
    if os.path.exists(NORMAL_NOW):
        _state["override"] = _state["game"]
        try:
            os.remove(NORMAL_NOW)
        except OSError:
            pass
    now = current()
    old, _state["last"] = _state["last"], now
    return (old, now) if old != now else None


def playing_for():
    """Seconds the current game has been running (0 if none)."""
    return time.time() - _state["game_since"] if _state["game_since"] else 0


def choose(mode):
    """A spoken or page choice. "normal" while a game runs = stay normal
    for this game."""
    if mode not in MODES:
        raise ValueError(mode)
    config.change_heads_up(mode=mode)
    if mode == "normal":
        open(NORMAL_NOW, "w").close()


def policy(kind, mode=None):
    return POLICY[mode or current()][kind]


# --- the digest ---------------------------------------------------------------

def keep(kind, line, shown=None):
    with _lock:
        _kept.append({"kind": kind, "line": line, "shown": shown or line, "at": time.time()})


def kept():
    with _lock:
        _kept[:] = [k for k in _kept if time.time() - k["at"] < KEEP_FOR]
        return list(_kept)


def drop(lines):
    """Take these out of the digest (they were just read)."""
    with _lock:
        _kept[:] = [k for k in _kept if k["line"] not in lines]


def clear():
    with _lock:
        _kept.clear()


def _count(n, one, many=None):
    return "%s %s" % ({1: "one", 2: "two", 3: "three"}.get(n, str(n)),
                      one if n == 1 else (many or one + "s"))


def sentence(line):
    line = line.strip()
    return line if line[-1:] in ".!?…" else line + "."


def summary(items=None):
    """'two Claude replies and one message', or ''."""
    items = kept() if items is None else items
    parts = []
    for kind, one, many in (("claude", "Claude reply", "Claude replies"), ("nudge", "reminder", None),
                            ("message", "message", None),
                            ("waiting", "Claude question", None),
                            ("calendar", "calendar alert", None),
                            ("download", "download", None)):
        n = sum(k["kind"] == kind for k in items)
        if n:
            parts.append(_count(n, one, many))
    if not parts:
        return ""
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def read_out():
    """Everything kept, oldest first, as one thing to say; then it's gone."""
    items = kept()
    clear()
    if not items:
        return ""
    lines = []
    claude = [k for k in items if k["kind"] == "claude"]
    if claude:
        where = sorted({re.sub(r"^.*? in (.+?)\.$", r"\1", k["line"]) for k in claude
                        if " in " in k["line"]})
        lines.append("Claude finished %s%s." % (
            "once" if len(claude) == 1 else "%d times" % len(claude),
            (" in " + " and ".join(where)) if where else ""))
    for k in items:
        if k["kind"] != "claude":
            lines.append(sentence(k["line"]))
    return " ".join(lines)
