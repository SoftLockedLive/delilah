"""A pretend platform for tests: records every call, runs nothing.

    import adapters
    from adapters.fake import Platform
    fake = adapters.use(Platform())
    commands.volume("up")
    fake.calls  ->  [("media.set_mute", (False,)), ("media.volume_step", (True,))]

What it answers is plain attributes a test may set first: fake.media.state,
fake.media.sinks, fake.notify.mode_list, fake.desktop.monitor_list ...
"""

from adapters import base


class _Records:
    def __init__(self, area, calls):
        self._area, self._calls = area, calls

    def _note(self, method, *args, **kw):
        self._calls.append(("%s.%s" % (self._area, method), args) if not kw
                           else ("%s.%s" % (self._area, method), args, kw))


class Media(_Records, base.Media):
    def __init__(self, calls):
        super().__init__("media", calls)
        self.state = ""                     # what status() says
        self.sinks = []                     # [(name, description)]
        self.default = ""

    def status(self):
        self._note("status")
        return self.state

    def control(self, do):
        self._note("control", do)
        if do in ("play", "pause"):
            self.state = "Playing" if do == "play" else "Paused"

    def set_mute(self, on):
        self._note("set_mute", on)

    def volume_step(self, up):
        self._note("volume_step", up)

    def set_volume(self, percent):
        self._note("set_volume", percent)

    def outputs(self):
        self._note("outputs")
        return list(self.sinks)

    def set_output(self, name):
        self._note("set_output", name)
        self.default = name

    def default_output(self):
        self._note("default_output")
        return self.default


class Notify(_Records, base.Notify):
    def __init__(self, calls):
        super().__init__("notify", calls)
        self.mode_list = []
        self.notifications = []

    def show(self, title, body="", timeout_ms=None, replace=True, wait=True):
        self._note("show", title, body, timeout_ms=timeout_ms, replace=replace, wait=wait)

    def modes(self):
        self._note("modes")
        return list(self.mode_list)

    def add_mode(self, mode):
        self._note("add_mode", mode)
        if mode not in self.mode_list:
            self.mode_list.append(mode)

    def remove_mode(self, mode):
        self._note("remove_mode", mode)
        if mode in self.mode_list:
            self.mode_list.remove(mode)

    def recent(self):
        self._note("recent")
        return list(self.notifications)


class Desktop(_Records, base.Desktop):
    def __init__(self, calls):
        super().__init__("desktop", calls)
        self.places = True                  # can_place_windows()
        self.monitor_list = []
        self.client_list = []
        self.active = {}

    def can_place_windows(self):
        return self.places

    def dispatch(self, lua, legacy):
        self._note("dispatch", lua, legacy)
        return "ok"

    def monitors(self):
        return list(self.monitor_list)

    def clients(self):
        return list(self.client_list)

    def active_window(self):
        return dict(self.active)

    def screenshot(self, path, region=None, output=None, jpeg_quality=None, scale=None):
        self._note("screenshot", path, region=region, output=output,
                   jpeg_quality=jpeg_quality, scale=scale)

    def launch(self, *cmd):
        self._note("launch", *cmd)
        return ""

    def launch_desktop(self, desktop_id):
        self._note("launch_desktop", desktop_id)
        return ""


class Platform(base.Platform):
    name = "fake"

    def __init__(self):
        self.calls = []
        super().__init__(Media(self.calls), Notify(self.calls), Desktop(self.calls))
