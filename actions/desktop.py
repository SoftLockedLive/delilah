"""The desktop around the windows: colour theme, RGB lights, bedtime, lock,
and how the PC is doing.

Theme, lights and bedtime are whatever commands you give them in settings
"commands" (theme_list / theme_set, lights_on / lights_off, bedtime, lock);
an action with no command is not offered (commands.not_set_up).

Part of commands.py: import commands, not this module; commands.py imports
it at its end and re-exports every name.
"""

import difflib
import os
import re
from commands import action, clean, hypr, on_hyprland, sh, Sorry, user_command


# --- the desktop ------------------------------------------------------------

def themes():
    """Theme names, from settings "commands": {"theme_list": ...} (one per
    line; a leading "* " marks the one in use)."""
    cmd = user_command("theme_list")
    if not cmd:
        return []
    return [re.sub(r"^[*\s]+", "", l).strip() for l in sh(*cmd).splitlines() if l.strip()]


def theme_names():
    return sorted(themes())


# (wording kept exactly: changing this description made the small model
# mis-pick tools for unrelated requests)
@action("Switch the desktop's colour theme.", name="the theme's name",
        needs=("theme",))
def theme(name=""):
    if not clean(name or ""):
        return "Which theme? There's %s." % ", ".join(theme_names())
    close = difflib.get_close_matches(clean(name), themes(), n=1, cutoff=0.7)
    if not close:
        raise Sorry("There's no theme called “%s”" % clean(name))
    cmd = user_command("theme_set")
    if not cmd:
        raise Sorry("Themes aren't set up on this PC")
    sh(*cmd, close[0], wait=False)
    return "Theme: " + close[0]


@action("Turn the PC's RGB lights on or off.", state="'on' or 'off'",
        needs=("lights",))
def lights(state):
    state = clean(state)
    if state not in ("on", "off"):
        raise Sorry("Lights can be on or off")
    cmd = user_command("lights_" + state)
    if not cmd:
        raise Sorry("The lights aren't set up on this PC")
    sh(*cmd, wait=False)
    return "Lights " + state


@action("Bedtime: turn the screens off and lock the PC.",
        needs=("desktop",))
def goodnight():
    cmd = user_command("bedtime")
    if cmd:
        sh(*cmd, wait=False)
        return "Goodnight"
    lock()                                  # no bedtime command: lock, screens off
    if on_hyprland():
        hypr('hl.dsp.dpms({ action = "off" })', "dpms off")
    return "Goodnight"


@action("Lock the screen (without turning the screens off).",
        needs=("desktop",))
def lock():
    cmd = user_command("lock") or ["loginctl", "lock-session"]
    sh(*cmd, wait=False)
    return "Locked"


@action("Report how the PC is doing: CPU and GPU temperature and load, "
        "memory in use.")
def pc_status():
    cpu = re.search(r"(?:Package id 0|Tctl|Tdie):\s+\+?([\d.]+)", sh("sensors"))
    gpu = sh("nvidia-smi", "--query-gpu=temperature.gpu,utilization.gpu",
             "--format=csv,noheader,nounits").strip().split(", ")
    mem = dict(re.findall(r"(\w+):\s+(\d+)", open("/proc/meminfo").read()))
    used = (int(mem["MemTotal"]) - int(mem["MemAvailable"])) / 1048576
    load = os.getloadavg()[0] / os.cpu_count() * 100
    parts = []
    if cpu:
        parts.append("CPU %d degrees, %d percent busy" % (float(cpu[1]), load))
    if len(gpu) == 2:
        parts.append("GPU %s degrees, %s percent busy" % (gpu[0], gpu[1]))
    parts.append("%.0f gigabytes of memory in use" % used)
    line = ". ".join(parts) + "."
    return "PC status", line.replace(" degrees", "°C").replace(" percent", "%"), line
