"""Linux: PipeWire/PulseAudio + playerctl, mako + libnotify, Hyprland + grim.

The very commands the actions used to run themselves, with the same
arguments, moved here unchanged (tests/test_adapters.py holds the argv of
each one). Every program is optional: one that isn't installed gives "" and
the action just does nothing, as before (commands.sh).

Programs run through commands.sh (looked up when called, not imported:
commands imports this package). A test passes run= instead.
"""

import glob
import json
import os
import shutil

from adapters import base

SINK = "@DEFAULT_AUDIO_SINK@"               # wpctl's name for the default output
NOTIFY_TAG = "string:x-canonical-private-synchronous:delilah"   # replaces her last one


class _Runs:
    def __init__(self, run=None):
        self._run = run

    def sh(self, *cmd, wait=True):
        if self._run is not None:
            return self._run(*cmd, wait=wait)
        import commands
        return commands.sh(*cmd, wait=wait)


class Media(_Runs, base.Media):
    def status(self):
        return self.sh("playerctl", "status").strip()

    def control(self, do):
        self.sh("playerctl", do)

    def set_mute(self, on):
        self.sh("wpctl", "set-mute", SINK, "1" if on else "0")

    def volume_step(self, up):
        self.sh("wpctl", "set-volume", "-l", "1.0", SINK, "10%+" if up else "10%-")

    def set_volume(self, percent):
        self.sh("wpctl", "set-volume", SINK, "%d%%" % percent)

    def outputs(self):
        out, name = [], None
        for line in self.sh("pactl", "list", "sinks").splitlines():
            line = line.strip()
            if line.startswith("Name:"):
                name = line.split(":", 1)[1].strip()
            elif line.startswith("Description:") and name:
                out.append((name, line.split(":", 1)[1].strip()))
                name = None
        return out

    def set_output(self, name):
        self.sh("pactl", "set-default-sink", name)

    def default_output(self):
        return self.sh("pactl", "get-default-sink")


class Notify(_Runs, base.Notify):
    def show(self, title, body="", timeout_ms=None, replace=True, wait=True):
        cmd = ["notify-send", "-a", "Delilah"]
        if timeout_ms is not None:
            cmd += ["-t", str(timeout_ms)]
        if replace:
            cmd += ["-h", NOTIFY_TAG]
        self.sh(*cmd, title, body, wait=wait)

    def modes(self):
        return self.sh("makoctl", "mode").split()

    def add_mode(self, mode):
        self.sh("makoctl", "mode", "-a", mode)

    def remove_mode(self, mode):
        self.sh("makoctl", "mode", "-r", mode)

    def recent(self):
        out = []
        for cmd in ("list", "history"):
            try:
                out += json.loads(self.sh("makoctl", cmd, "-j") or "[]")
            except ValueError:
                pass
        return out


class Desktop(_Runs, base.Desktop):
    def can_place_windows(self):
        """Running under Hyprland (its socket folder exists and hyprctl is here)."""
        run = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
        return bool(shutil.which("hyprctl")) and (
            bool(os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"))
            or bool(glob.glob(os.path.join(run, "hypr", "*", ".socket.sock"))))

    def dispatch(self, lua, legacy):
        """With hyprland.lua `hyprctl dispatch` takes a Lua action and
        refuses the old syntax; with hyprland.conf it is the other way
        round. Try the Lua one, fall back to the old one. Does nothing off
        Hyprland."""
        if not shutil.which("hyprctl"):
            return ""
        reply = self.sh("hyprctl", "dispatch", lua)
        if reply.startswith("ok"):
            return reply
        return self.sh("hyprctl", "dispatch", *legacy.split())

    def monitors(self):
        return json.loads(self.sh("hyprctl", "monitors", "-j") or "[]")

    def clients(self):
        return json.loads(self.sh("hyprctl", "clients", "-j") or "[]")

    def active_window(self):
        return json.loads(self.sh("hyprctl", "activewindow", "-j") or "{}")

    def screenshot(self, path, region=None, output=None, jpeg_quality=None, scale=None):
        cmd = ["grim"]
        if region:
            cmd += ["-g", "%d,%d %dx%d" % tuple(region)]
        elif output:
            cmd += ["-o", output]
        if jpeg_quality is not None:
            cmd += ["-t", "jpeg", "-q", str(jpeg_quality)]
        if scale is not None:
            cmd += ["-s", str(scale)]
        self.sh(*cmd, path)

    def _uwsm(self):
        return bool(shutil.which("uwsm")) and os.environ.get("UWSM_FINALIZE_VARNAMES") is not None

    def launch(self, *cmd):
        """Through uwsm when the session uses it, so it gets its own systemd scope."""
        if self._uwsm():
            return self.sh("uwsm", "app", "--", *cmd, wait=False)
        return self.sh(*cmd, wait=False)

    def launch_desktop(self, desktop_id):
        if self._uwsm():
            return self.sh("uwsm", "app", "--", desktop_id + ".desktop", wait=False)
        if shutil.which("gtk-launch"):
            return self.sh("gtk-launch", desktop_id, wait=False)
        return self.sh("gio", "launch", desktop_id + ".desktop", wait=False)


class Platform(base.Platform):
    name = "linux"

    def __init__(self, run=None):
        super().__init__(Media(run), Notify(run), Desktop(run))
