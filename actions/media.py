"""Sound: where it plays, the volume, and the music/video player.

The sound system itself is behind adapters.media() (Linux: PipeWire's
wpctl, PulseAudio's pactl, playerctl; adapters/linux.py).

Part of commands.py: import commands, not this module; commands.py imports
it at its end and re-exports every name.
"""

import adapters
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
