"""Sound: where it plays, the volume, and the music/video player.

Needs PipeWire (wpctl) or PulseAudio (pactl) and playerctl.

Part of commands.py: import commands, not this module; commands.py imports
it at its end and re-exports every name.
"""

from commands import action, AUDIO_KEYS, clean, number, sh, SINK, Sorry


# --- sound ------------------------------------------------------------------

def sinks():
    """[(name, description)] of the outputs PulseAudio/PipeWire knows."""
    out, name = [], None
    for line in sh("pactl", "list", "sinks").splitlines():
        line = line.strip()
        if line.startswith("Name:"):
            name = line.split(":", 1)[1].strip()
        elif line.startswith("Description:") and name:
            out.append((name, line.split(":", 1)[1].strip()))
            name = None
    return out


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
                    sh("pactl", "set-default-sink", name)
                    return "Sound → " + word
            raise Sorry("The %s aren't connected" % word if word.endswith("s")
                        else "The %s isn't connected" % word)
    raise Sorry("I don't know the output “%s”" % spoken)


@action("Change the volume.",
        change="'up', 'down', 'mute', 'unmute', or a number 0-100 to set it",
        needs=("volume",))
def volume(change):
    change = clean(str(change)).replace("%", "").replace(" percent", "")
    if change in ("mute", "unmute"):
        sh("wpctl", "set-mute", SINK, "1" if change == "mute" else "0")
        return change.capitalize() + "d"
    if change in ("up", "down"):
        sh("wpctl", "set-mute", SINK, "0")
        sh("wpctl", "set-volume", "-l", "1.0", SINK,
           "10%+" if change == "up" else "10%-")
        return "Volume " + change
    level = max(0, min(100, number(change)))
    sh("wpctl", "set-mute", SINK, "0")
    sh("wpctl", "set-volume", SINK, "%d%%" % level)
    return "Volume %d%%" % level


@action("Control whatever music or video is playing.",
        do="one of: play, pause, next, previous",
        needs=("media",))
def media(do):
    do = clean(do)
    if do not in ("play", "pause", "next", "previous"):
        raise Sorry("I can't “%s” the music" % do)
    sh("playerctl", do)
    return {"play": "Playing", "pause": "Paused", "next": "Next track",
            "previous": "Previous track"}[do]
