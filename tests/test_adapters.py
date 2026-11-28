"""The platform adapters (adapters/).

1. adapters/linux.py runs exactly the commands the actions used to run
   themselves (the expected argv below were copied from the code before
   the move): nothing changes on a Linux PC.
2. The actions, run against adapters/fake.py, ask for the right things,
   without playerctl, wpctl, mako or Hyprland.

    .venv/bin/python tests/test_adapters.py
"""

import _home  # noqa: F401  (a throwaway HOME first)

import json
import os
import unittest
from unittest import mock

import adapters
import commands
from adapters import fake, linux

SINK = "@DEFAULT_AUDIO_SINK@"
TAG = "string:x-canonical-private-synchronous:delilah"
SINKS = ("Sink #1\n\tName: alsa_output.pci.analog\n\tDescription: Built-in Audio\n"
         "Sink #2\n\tName: bluez_output.AA_BB\n\tDescription: AVIATOR\n")
MONITORS = [{"name": "DP-2", "x": 2560, "focused": False, "activeWorkspace": {"id": 6}},
            {"name": "DP-3", "x": 0, "focused": True, "activeWorkspace": {"id": 1}}]


class Recorder:
    """Stands in for commands.sh: notes each argv, answers from a table."""

    def __init__(self, answers=None):
        self.calls, self.answers = [], answers or {}

    def __call__(self, *cmd, wait=True):
        self.calls.append((cmd, wait))
        for prefix, out in self.answers.items():
            if cmd[:len(prefix)] == prefix:
                return out
        return ""

    def argv(self):
        return [c for c, _ in self.calls]


class LinuxArgv(unittest.TestCase):
    """Each adapter method -> the argv the old code built."""

    def setUp(self):
        self.run = Recorder({
            ("playerctl", "status"): "Playing\n",
            ("pactl", "list", "sinks"): SINKS,
            ("pactl", "get-default-sink"): "bluez_output.AA_BB\n",
            ("makoctl", "mode"): "default\nshow-texts\n",
            ("makoctl", "list", "-j"): '[{"id": 4, "app-name": "vesktop"}]',
            ("makoctl", "history", "-j"): "not json",
            ("hyprctl", "monitors", "-j"): json.dumps(MONITORS),
            ("hyprctl", "clients", "-j"): '[{"address": "0xa"}]',
            ("hyprctl", "activewindow", "-j"): '{"class": "kitty"}',
            ("hyprctl", "dispatch"): "ok\n",
        })
        self.p = linux.Platform(run=self.run)

    def test_media(self):
        m = self.p.media
        self.assertEqual(m.status(), "Playing")
        for do in ("play", "pause", "next", "previous"):
            m.control(do)
        self.assertEqual(self.run.argv(), [
            ("playerctl", "status"), ("playerctl", "play"), ("playerctl", "pause"),
            ("playerctl", "next"), ("playerctl", "previous")])

    def test_volume(self):
        m = self.p.media
        m.set_mute(True)
        m.set_mute(False)
        m.volume_step(True)
        m.volume_step(False)
        m.set_volume(40)
        self.assertEqual(self.run.argv(), [
            ("wpctl", "set-mute", SINK, "1"), ("wpctl", "set-mute", SINK, "0"),
            ("wpctl", "set-volume", "-l", "1.0", SINK, "10%+"),
            ("wpctl", "set-volume", "-l", "1.0", SINK, "10%-"),
            ("wpctl", "set-volume", SINK, "40%")])

    def test_outputs(self):
        m = self.p.media
        self.assertEqual(m.outputs(), [("alsa_output.pci.analog", "Built-in Audio"),
                                       ("bluez_output.AA_BB", "AVIATOR")])
        m.set_output("bluez_output.AA_BB")
        self.assertEqual(m.default_output(), "bluez_output.AA_BB\n")
        self.assertEqual(self.run.argv(), [
            ("pactl", "list", "sinks"), ("pactl", "set-default-sink", "bluez_output.AA_BB"),
            ("pactl", "get-default-sink")])

    def test_notify_show(self):
        n = self.p.notify
        n.show("Hi", "there", timeout_ms=6000)                     # commands.notify
        n.show("Delilah", "Checking…", timeout_ms=60000, wait=False)   # Working
        n.show("Delilah can't hear you", "Muted?", replace=False)  # delilah.py, the mic
        self.assertEqual(self.run.calls, [
            (("notify-send", "-a", "Delilah", "-t", "6000", "-h", TAG, "Hi", "there"), True),
            (("notify-send", "-a", "Delilah", "-t", "60000", "-h", TAG, "Delilah", "Checking…"), False),
            (("notify-send", "-a", "Delilah", "Delilah can't hear you", "Muted?"), True)])

    def test_notify_modes_and_list(self):
        n = self.p.notify
        self.assertEqual(n.modes(), ["default", "show-texts"])
        n.add_mode("show-texts")
        n.remove_mode("show-texts")
        self.assertEqual(n.recent(), [{"id": 4, "app-name": "vesktop"}])   # bad JSON skipped
        self.assertEqual(self.run.argv(), [
            ("makoctl", "mode"), ("makoctl", "mode", "-a", "show-texts"),
            ("makoctl", "mode", "-r", "show-texts"),
            ("makoctl", "list", "-j"), ("makoctl", "history", "-j")])

    def test_desktop_queries(self):
        d = self.p.desktop
        self.assertEqual(d.monitors(), MONITORS)
        self.assertEqual(d.clients(), [{"address": "0xa"}])
        self.assertEqual(d.active_window(), {"class": "kitty"})
        self.assertEqual(self.run.argv(), [
            ("hyprctl", "monitors", "-j"), ("hyprctl", "clients", "-j"),
            ("hyprctl", "activewindow", "-j")])

    def test_desktop_dispatch(self):
        with mock.patch("shutil.which", return_value="/usr/bin/hyprctl"):
            self.assertEqual(self.p.desktop.dispatch("hl.dsp.focus({ workspace = 3 })",
                                                     "workspace 3"), "ok\n")
            self.run.answers[("hyprctl", "dispatch")] = "unknown request"
            self.p.desktop.dispatch("hl.dsp.window.close()", "killactive")
        with mock.patch("shutil.which", return_value=None):
            self.assertEqual(self.p.desktop.dispatch("x", "y"), "")   # no Hyprland: nothing
        self.assertEqual(self.run.argv(), [
            ("hyprctl", "dispatch", "hl.dsp.focus({ workspace = 3 })"),
            ("hyprctl", "dispatch", "hl.dsp.window.close()"),
            ("hyprctl", "dispatch", "killactive")])

    def test_screenshot(self):
        d = self.p.desktop
        d.screenshot("/x/a.png", region=(10, 20, 1200, 800))         # grab_screen, a window
        d.screenshot("/x/b.png", output="DP-3")                     # a monitor
        d.screenshot("/x/c.png")                                    # everything
        d.screenshot("/x/d.jpg", region=(1, 2, 3, 4), jpeg_quality=75, scale="0.5")   # live
        d.screenshot("/x/e.jpg", output="DP-2", jpeg_quality=75, scale="0.8")
        self.assertEqual(self.run.argv(), [
            ("grim", "-g", "10,20 1200x800", "/x/a.png"),
            ("grim", "-o", "DP-3", "/x/b.png"),
            ("grim", "/x/c.png"),
            ("grim", "-g", "1,2 3x4", "-t", "jpeg", "-q", "75", "-s", "0.5", "/x/d.jpg"),
            ("grim", "-o", "DP-2", "-t", "jpeg", "-q", "75", "-s", "0.8", "/x/e.jpg")])

    def test_launch(self):
        d = self.p.desktop
        with mock.patch.dict(os.environ, {"UWSM_FINALIZE_VARNAMES": "X"}), \
                mock.patch("shutil.which", return_value="/usr/bin/uwsm"):
            d.launch("xdg-open", "https://x.test")
            d.launch_desktop("steam")
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("UWSM_FINALIZE_VARNAMES", None)
            with mock.patch("shutil.which", side_effect=lambda p: "/usr/bin/" + p
                            if p == "gtk-launch" else None):
                d.launch("xdg-open", "https://x.test")
                d.launch_desktop("steam")
            with mock.patch("shutil.which", return_value=None):
                d.launch_desktop("steam")
        self.assertEqual(self.run.calls, [
            (("uwsm", "app", "--", "xdg-open", "https://x.test"), False),
            (("uwsm", "app", "--", "steam.desktop"), False),
            (("xdg-open", "https://x.test"), False),
            (("gtk-launch", "steam"), False),
            (("gio", "launch", "steam.desktop"), False)])


class ActionsOnLinux(unittest.TestCase):
    """Whole actions through the real linux adapter, commands.sh replaced:
    the sequence of programs run is the old one."""

    def setUp(self):
        self.run = Recorder({("playerctl", "status"): "Playing\n",
                             ("pactl", "list", "sinks"): SINKS,
                             ("makoctl", "mode"): "default\n"})
        adapters.use(linux.Platform(run=self.run))

    def tearDown(self):
        adapters.use(None)

    def test_volume_up(self):
        self.assertEqual(commands.volume("up"), "Volume up")
        self.assertEqual(self.run.argv(), [
            ("wpctl", "set-mute", SINK, "0"),
            ("wpctl", "set-volume", "-l", "1.0", SINK, "10%+")])

    def test_volume_level(self):
        self.assertEqual(commands.volume("150"), "Volume 100%")
        self.assertEqual(self.run.argv(), [("wpctl", "set-mute", SINK, "0"),
                                           ("wpctl", "set-volume", SINK, "100%")])

    def test_audio_output(self):
        self.assertEqual(commands.audio_output("headphones"), "Sound → headphones")
        self.assertEqual(self.run.argv(), [("pactl", "list", "sinks"),
                                           ("pactl", "set-default-sink", "bluez_output.AA_BB")])

    def test_hold_and_release_music(self):
        self.assertTrue(commands.hold_music())
        commands.release_music(True)
        self.assertEqual(self.run.argv(), [("playerctl", "status"), ("playerctl", "pause"),
                                           ("playerctl", "play")])

    def test_notify(self):
        with mock.patch.object(commands, "hud_shows_lines", return_value=False), \
                mock.patch.object(commands, "status"), \
                mock.patch("voice.speak"):
            commands.notify("Hi", "“there”", say="Hi there")
        self.assertEqual(self.run.calls, [
            (("notify-send", "-a", "Delilah", "-t", "6000", "-h", TAG, "Hi", "“there”"), True)])

    def test_show_texts(self):
        commands.show_texts("show")
        self.assertEqual(self.run.argv(), [("makoctl", "mode"), ("makoctl", "mode", "-a", "show-texts")])


class ActionsOnFake(unittest.TestCase):
    """The actions against the pretend platform: no programs at all."""

    def setUp(self):
        self.fake = adapters.use(fake.Platform())

    def tearDown(self):
        adapters.use(None)

    def calls(self):
        return [c[:2] for c in self.fake.calls]

    def test_volume(self):
        commands.volume("mute")
        commands.volume("down")
        commands.volume("40 percent")
        self.assertEqual(self.calls(), [
            ("media.set_mute", (True,)),
            ("media.set_mute", (False,)), ("media.volume_step", (False,)),
            ("media.set_mute", (False,)), ("media.set_volume", (40,))])

    def test_media(self):
        self.assertEqual(commands.media("next"), "Next track")
        with self.assertRaises(commands.Sorry):
            commands.media("rewind")
        self.assertEqual(self.calls(), [("media.control", ("next",))])

    def test_audio_output(self):
        self.fake.media.sinks = [("alsa_output.x", "Speakers"), ("bluez_output.y", "Phones")]
        commands.audio_output("headphones")
        self.assertEqual(self.fake.media.default, "bluez_output.y")
        self.fake.media.sinks = [("alsa_output.x", "Speakers")]
        with self.assertRaises(commands.Sorry):
            commands.audio_output("headphones")         # not connected

    def test_music_held_only_when_playing(self):
        self.fake.media.state = "Paused"
        self.assertFalse(commands.hold_music())
        self.fake.media.state = "Playing"
        self.assertTrue(commands.hold_music())
        self.assertEqual(self.fake.media.state, "Paused")

    def test_texts_on_screen(self):
        self.fake.notify.mode_list = ["default"]
        commands.show_texts("show")
        self.assertTrue(commands.texts_shown())
        commands.hide_texts("test")
        self.assertFalse(commands.texts_shown())
        self.fake.notify.mode_list = []                 # no mako
        with self.assertRaises(commands.Sorry):
            commands.show_texts("show")

    def test_notify_shows_unless_hud(self):
        with mock.patch.object(commands, "status"), mock.patch("voice.speak"):
            with mock.patch.object(commands, "hud_shows_lines", return_value=False):
                commands.notify("Done", "")
            with mock.patch.object(commands, "hud_shows_lines", return_value=True):
                commands.notify("Done", "")
        self.assertEqual(self.fake.calls, [
            ("notify.show", ("Done", ""), {"timeout_ms": 4000, "replace": True, "wait": True})])

    def test_window_actions(self):
        self.fake.desktop.monitor_list = MONITORS
        self.assertEqual(commands.workspace("3"), "Workspace 3")
        commands.go_to_place("right monitor")           # DP-2 shows workspace 6
        commands.window("close")
        self.assertEqual(self.calls(), [
            ("desktop.dispatch", ("hl.dsp.focus({ workspace = 3 })", "workspace 3")),
            ("desktop.dispatch", ("hl.dsp.focus({ workspace = 6 })", "workspace 6")),
            ("desktop.dispatch", ("hl.dsp.window.close()", "killactive"))])

    def test_capabilities_follow_the_desktop(self):
        self.fake.desktop.places = False
        self.assertIn("workspace", commands.not_set_up())
        self.fake.desktop.places = True
        self.assertNotIn("workspace", commands.not_set_up())


class Choosing(unittest.TestCase):
    def test_default_is_linux(self):
        adapters.use(None)
        self.assertEqual(adapters.get().name, "linux")

    def test_unknown_platform_falls_back(self):
        adapters.use(None)
        data = commands.settings.load()
        data["platform"] = "amiga"
        try:
            self.assertEqual(adapters.get().name, "linux")
        finally:
            data.pop("platform")
            adapters._now["which"] = None


if __name__ == "__main__":
    unittest.main()
