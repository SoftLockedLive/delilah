"""Who the assistant is, what it thinks with and what this PC has: one file.

~/.config/delilah/settings.json (settings.example.json in the repo shows
every field). Only what you change needs to be in it; the rest comes from
DEFAULTS below.

    {
     "name": "Delilah",          what you call her ("hey ___") and what she
                                 calls herself
     "personality": "warm",      a preset in persona.PERSONALITIES (warm, dry)
     "voice": "af_heart",        Kokoro voice for every brain except "live",
                                 which talks in OpenAI's own voice (brains.live.voice)
     "brain": "local",           which entry of "brains" she thinks with
     "private": false,           true = nothing said goes to a cloud AI
     "spellings": [],            extra ways the wake detector may hear the name
     "brains": {NAME: {...}}     see below
     "roles": {...}              which brain does which job; only what you
                                 change: {"default": null, "texts": "local",
                                 "quick": "local", "private": "local",
                                 "voice": "live", "vision": null} (llm.ROLES;
                                 null = the brain chosen above)
     "heads_up": {...}           what she tells you without being asked
     "mic": "",                  PulseAudio/PipeWire source name ("pactl list
                                 short sources"); "" = the default source
     "monitors": {"main": ""},   the Hyprland monitor name of "the main
                                 monitor" ("hyprctl monitors"); "" = leftmost
     "weather": {...}            where you are: {"place": "Paris", "lat": 48.85,
                                 "lon": 2.35, "units": "C"}. lat/lon in the US
                                 use the National Weather Service; otherwise
                                 (or as a fallback) wttr.in with "place"
                                 ("" = wttr.in guesses from your IP address)
     "apps": {},                 extra spoken names -> .desktop ids
                                 ({"minecraft": "org.prismlauncher.PrismLauncher"})
     "sites": {},                extra "open X" websites ({"my blog": "https://..."})
     "vocabulary": [],           names Whisper should spell your way
     "word_fixes": [],           [[regex, replacement], ...] applied to what was heard
     "audio_outputs": {...}      "switch to headphones": spoken word -> a piece
                                 of the sink's name ("pactl list short sinks")
     "commands": {...}           shell commands for desktop-specific actions
                                 (lock, bedtime, lights, theme, ...); "" = off
     "browser_new_window": [...] how to open a URL in a new browser window
     "terminal": "kitty",        the terminal Claude Code is opened in
     "minecraft_servers": [],    [{"name": "the server", "host": "...", "port": 25565}]
     "planner": {"provider": ""} calendar / school / email provider (providers/);
                                 "" = off
     "plugins": []               your own action files (see the end of commands.py)
     "platform": "linux"         which adapters/ module meets the OS (playerctl,
                                 wpctl, mako, Hyprland...); "linux" is the only one
     "sounds": {"cue": PATH}     the "I'm listening" blip
     "web": {...}                her own HTTPS server, for the phone app and
                                 the settings page (webserver.py,
                                 docs/SERVER-API.md): {"port": 8379,
                                 "listen": ["127.0.0.1", "100.101.102.103"],
                                 "lan": false}. listen = addresses to serve
                                 on (127.0.0.1 always); lan = also every
                                 home-network address this PC has
     "backup": {...}             nightly backups (ops.py, `delilah backup`):
                                 {"to": "", "keep": 14, "keys": false,
                                 "at": "02:30"}. to = a folder ("" = off; a
                                 folder inside a network share is fine: when
                                 it isn't there the night is skipped); keep =
                                 how many archives stay; keys = also the API
                                 key files and the web server's private key;
                                 at = when (scripts/install.sh --units after
                                 changing it)
     "selftest": {"at": "09:00"} when the daily check runs (`delilah selftest`;
                                 a notification only when something fails)
    }

"heads_up" (proactive.py):
    {"calendar": true, "downloads": true,
     "claude": "every",          every / long (turns over 2 minutes) / off:
                                 "Claude's done" when Claude Code finishes
     "claude_read": "notice",    notice / summary (a short gist of the reply)
     "claude_waiting": true,     "Claude needs your OK" on a permission prompt
     "notifications": "some",    some / all / off: read desktop notifications
                                 (needs the mako notification daemon)
     "notify_apps": [...],       the apps "some" reads (app names as mako
                                 shows them, any case)
     "mode": "normal",           normal / gaming / focus / quiet (modes.py)
     "auto_gaming": true,        gaming mode by itself while a game runs
     "nudges": true,             "you've been playing 2 hours and X is due tonight"
     "welcome": true}            "welcome back" when you return to the PC: what
                                 happened while you were gone, what's next (the
                                 first return of a morning: the day's triage);
                                 while you're away heads-ups wait for it

A brain is one entry:
    {"kind": "ollama",   "url": "http://127.0.0.1:11434", "model": "...", "ctx": 4096, "agent": false}
    {"kind": "openai",   "url": "https://api.openai.com/v1", "model": "...", "key": "openai.key", "agent": true}
    {"kind": "realtime", "model": "gpt-realtime-2.1-mini", "voice": "marin", "cap": 1.0, "key": "openai.key"}
"openai" is any server that speaks the OpenAI chat format: OpenAI itself,
Gemini (https://generativelanguage.googleapis.com/v1beta/openai), OpenRouter,
Anthropic (https://api.anthropic.com/v1), LM Studio, vLLM... "key" is a file
name in ~/.config/delilah (mode 600) or omitted for none. "caps": what it
can do, when not what its kind can (llm.KIND_CAPS), e.g. ["tools", "stream",
"json", "vision"] for a local model that can see. "agent": one model
hears the whole conversation and calls her actions itself (big models);
false = the small-model way (rules, then a tool picker, then a talker).

Every read goes through load(), which re-reads the file when it changed, so
`delilah set ...` / `delilah brain ...` / voice commands take effect on the
next thing said.
"""

import json
import os

DIR = os.path.expanduser("~/.config/delilah")
FILE = os.path.join(DIR, "settings.json")

LOCAL = {"kind": "ollama", "url": "http://127.0.0.1:11434",
         "model": "qwen3.5:9b", "ctx": 4096, "agent": False}
DEFAULTS = {
    "name": "Delilah",
    "personality": "warm",
    "voice": "af_heart",
    "brain": "local",
    "private": False,
    "spellings": [],
    "brains": {
        "local": LOCAL,
        "openai": {"kind": "openai", "url": "https://api.openai.com/v1",
                   "model": "gpt-5.4-mini", "key": "openai.key", "agent": True},
        "live": {"kind": "realtime", "model": "gpt-realtime-2.1-mini",
                 "voice": "marin", "cap": 1.0, "key": "openai.key"},
    },
    "mic": "",
    "monitors": {"main": ""},
    "weather": {"place": "", "lat": None, "lon": None, "units": "F"},
    "apps": {},
    "sites": {},
    "vocabulary": [],
    "word_fixes": [],
    "audio_outputs": {"headphones": "bluez_output", "speakers": "alsa_output"},
    "commands": {
        "lock": "loginctl lock-session",
        "bedtime": "",              # "" = lock, then the screens off (Hyprland)
        "lights_on": "",            # e.g. "openrgb --mode static --color FFFFFF"
        "lights_off": "",           # e.g. "openrgb --mode off"
        "theme_list": "",           # prints one theme name per line
        "theme_set": "",            # the theme name is added on the end
        "pulse": "",                # run on "I heard you" (RGB flash, ...)
        "settings_page": "",        # opens your own settings page, if you have one
    },
    "browser_new_window": ["firefox", "--new-window"],
    "terminal": "kitty",
    "minecraft_servers": [],
    "planner": {"provider": ""},
    "sounds": {"cue": "/usr/share/sounds/freedesktop/stereo/message.oga"},
    "web": {"port": 8379, "listen": ["127.0.0.1"], "lan": False},
    "backup": {"to": "", "keep": 14, "keys": False, "at": "02:30"},
    "selftest": {"at": "09:00"},
}

HEADS_UP = {"calendar": True, "downloads": True, "claude": "every",
            "claude_read": "notice", "claude_waiting": True,
            "notifications": "some",
            "notify_apps": ["KDE Connect", "discord", "vesktop"],
            "mode": "normal", "auto_gaming": True, "nudges": True, "welcome": True}
CHOICES = {"mode": ("normal", "gaming", "focus", "quiet"),
           "claude": ("every", "long", "off"), "claude_read": ("notice", "summary"),
           "notifications": ("some", "all", "off")}

_cache = {"mtime": None, "data": None}


def path(*parts):
    """A file in ~/.config/delilah."""
    return os.path.join(DIR, *parts)


def load():
    try:
        mtime = os.stat(FILE).st_mtime_ns
    except OSError:
        save(json.loads(json.dumps(DEFAULTS)))      # first run: write the defaults
        os.chmod(DIR, 0o700)
        mtime = os.stat(FILE).st_mtime_ns
    if mtime != _cache["mtime"]:
        try:
            got = json.load(open(FILE))
        except ValueError:                  # half-written by hand: keep the last good one
            return _cache["data"] or json.loads(json.dumps(DEFAULTS))
        data = {**json.loads(json.dumps(DEFAULTS)), **got}
        data["brains"] = got.get("brains") or DEFAULTS["brains"]
        _cache.update(mtime=mtime, data=data)
    return _cache["data"]


def save(data):
    os.makedirs(DIR, exist_ok=True)
    tmp = FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1)
        f.write("\n")
    os.replace(tmp, FILE)
    _cache["mtime"] = None


def change(**values):
    data = json.loads(json.dumps(load()))
    data.update(values)
    save(data)
    return data


def get(key):
    return load()[key]


def name():
    return load()["name"].strip() or "Delilah"


def brain(which=None):
    """A brain's settings (the chosen one by default), with its name."""
    data = load()
    which = which or os.environ.get("DELILAH_BRAIN") or data["brain"]
    conf = data["brains"].get(which)
    if conf is None:
        which, conf = "local", data["brains"].get("local", LOCAL)
    return {"name": which, **conf}


def section(key):
    """A settings group (a dict) with its defaults filled in:
    section("commands")["lock"], section("weather")["place"]..."""
    got = load().get(key)
    base = DEFAULTS.get(key)
    if isinstance(base, dict):
        return {**base, **(got if isinstance(got, dict) else {})}
    return got if got is not None else base


def key(conf):
    """The API key a brain names, or ""."""
    if not conf.get("key"):
        return ""
    try:
        return open(path(conf["key"])).read().strip()
    except OSError:
        return ""


def heads_up():
    """The heads-up settings, defaults filled in (older on/off values for
    "claude" read as every/off)."""
    got = load().get("heads_up") or {}
    out = {**HEADS_UP, **got}
    if out["claude"] is True:
        out["claude"] = "every"
    elif out["claude"] is False:
        out["claude"] = "off"
    for k, allowed in CHOICES.items():
        if out[k] not in allowed:
            out[k] = HEADS_UP[k]
    if not isinstance(out["notify_apps"], list):
        out["notify_apps"] = list(HEADS_UP["notify_apps"])
    return out


def change_heads_up(**values):
    data = json.loads(json.dumps(load()))
    data["heads_up"] = {**heads_up(), **values}
    save(data)
    return data["heads_up"]
