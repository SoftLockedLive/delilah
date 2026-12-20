"""Sound: where it plays, the volume, and the music/video player.

The sound system itself is behind adapters.media() (Linux: PipeWire's
wpctl, PulseAudio's pactl, playerctl; adapters/linux.py).

Part of commands.py: import commands, not this module; commands.py imports
it at its end and re-exports every name.
"""

import re
import shutil
import subprocess
import time
import urllib.parse

import adapters
import commands
import settings
from commands import action, AUDIO_KEYS, clean, number, Sorry


# --- sound ------------------------------------------------------------------

def sinks():
    """[(name, description)] of the outputs PulseAudio/PipeWire knows."""
    return adapters.media().outputs()


@action("Switch where sound plays.",
        output="one of: " + ", ".join(sorted(AUDIO_KEYS) or ["headphones", "speakers"]),
        needs=("audio_outputs",))
def audio_output(output):
    """settings "audio_outputs": {"headphones": "bluez_output", ...}: the
    spoken word, and a piece of the sink's name or description."""
    spoken = clean(output)
    for word, part in AUDIO_KEYS.items():
        if word.rstrip("s") in spoken or spoken.rstrip("s") in word:
            for name, desc in sinks():
                if part.lower() in name.lower() or part.lower() in desc.lower():
                    adapters.media().set_output(name)
                    return "Sound → " + word
            raise Sorry("The %s aren't connected" % word if word.endswith("s")
                        else "The %s isn't connected" % word)
    raise Sorry("I don't know the output “%s”" % spoken)


@action("Change the volume.",
        change="'up', 'down', 'mute', 'unmute', or a number 0-100 to set it",
        needs=("volume",))
def volume(change):
    change = clean(str(change)).replace("%", "").replace(" percent", "")
    media = adapters.media()
    if change in ("mute", "unmute"):
        media.set_mute(change == "mute")
        return change.capitalize() + "d"
    if change in ("up", "down"):
        media.set_mute(False)               # turning it up while muted: unmute too
        media.volume_step(change == "up")
        return "Volume " + change
    level = max(0, min(100, number(change)))
    media.set_mute(False)
    media.set_volume(level)
    return "Volume %d%%" % level


@action("Control whatever music or video is playing.",
        do="one of: play, pause, next, previous",
        needs=("media",))
def media(do):
    do = clean(do)
    if do not in ("play", "pause", "next", "previous"):
        raise Sorry("I can't “%s” the music" % do)
    adapters.media().control(do)
    return {"play": "Playing", "pause": "Paused", "next": "Next track",
            "previous": "Previous track"}[do]


# --- Spotify: playlists by name ---------------------------------------------
# The Spotify app plays any spotify: link it is handed over MPRIS ("OpenUri",
# `playerctl open`). It doesn't say what your playlists are called, so she
# learns them one at a time: copy a playlist's link in Spotify (Share, Copy
# link), then "save that playlist as walk-in". Kept in settings
# "music": {"playlists": {"walk-in": "spotify:playlist:..."}}.

LINK = re.compile(r"(?:open\.spotify\.com/(?:intl-\w+/)?|spotify:)(playlist|album|artist|track)[/:]([A-Za-z0-9]{22})")


def playlists():
    return dict((settings.section("music") or {}).get("playlists") or {})


def _key(name):
    return re.sub(r"[^a-z0-9]+", " ", clean(name or "")).strip()


def _spotify(timeout=20):
    """The Spotify app's player, started if it isn't running. True when ready."""
    if not shutil.which("playerctl"):
        raise Sorry("playerctl isn't installed, so I can't drive Spotify")
    up = lambda: "spotify" in subprocess.run(["playerctl", "-l"], capture_output=True,
                                             text=True).stdout.split()
    if up():
        return True
    name, desktop_id = commands.find_app("spotify")
    commands.launch_desktop(desktop_id)
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        time.sleep(0.5)
        if up():
            time.sleep(1.5)                     # it answers before it can play
            return True
    raise Sorry("Spotify didn't start")


def _open(uri):
    subprocess.run(["playerctl", "-p", "spotify", "open", uri], capture_output=True, timeout=10)


@action("Play one of the user's saved Spotify playlists by its name ('play my "
        "walk-in playlist', 'put on lock-in'), or music of a kind ('some gym "
        "music'). With nothing named it just resumes the music.",
        what="the playlist's name or the kind of music; empty to resume",
        needs=("media",))
def play_music(what=""):
    want = _key(re.sub(r"\b(playlist|music|songs?|some|my|me|the)\b", " ", clean(what or "")))
    saved = playlists()
    if not want:
        _spotify()
        adapters.media().control("play")
        return "Playing"
    hit = saved.get(want) or next((u for n, u in saved.items()
                                   if want in _key(n) or _key(n) in want), None)
    if hit:
        _spotify()
        _open(hit)
        name = next(n for n, u in saved.items() if u == hit)
        return "Playing " + name
    _spotify()
    _open("spotify:search:" + urllib.parse.quote(clean(what)))
    known = (" I know " + ", ".join(sorted(saved)) + ".") if saved else ""
    return ("No playlist called %s" % clean(what),
            "Opened a Spotify search for “%s”." % clean(what),
            "I don't have a playlist called %s yet, so I opened a Spotify search for it. "
            "Copy the playlist's link and say: save that playlist as %s.%s"
            % (clean(what), clean(what), known))


@action("Remember a Spotify playlist by a name, from the link the user just "
        "copied ('save that playlist as walk-in').",
        name="the name to call it by, e.g. walk-in",
        needs=("media",))
def save_playlist(name):
    name = _key(re.sub(r"\bplaylist\b", " ", clean(name)))
    if not name:
        raise Sorry("What should I call it?")
    got = ""
    for cmd in (["wl-paste", "-n"], ["xclip", "-o", "-selection", "clipboard"]):
        if shutil.which(cmd[0]):
            got = subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout
            if got:
                break
    m = LINK.search(got or "")
    if not m:
        raise Sorry("Copy the playlist's link in Spotify first: Share, then Copy link")
    music = dict(settings.section("music") or {})
    music["playlists"] = {**playlists(), name: "spotify:%s:%s" % (m[1], m[2])}
    settings.change(music=music)
    return "Saved " + name, "", "Got it. Say play my %s playlist any time." % name
