"""What an adapter has to provide: one class per area, plain methods.

The actions (actions/*.py, commands.py) call these instead of running
playerctl, wpctl, makoctl, notify-send, hyprctl or grim themselves, so a
different desktop (KDE, GNOME, another OS) is one new module in adapters/,
and the actions can be tested without a live session (adapters/fake.py).

Every method here raises NotImplementedError: a platform that hasn't got
something leaves it out, and the action that needs it is not offered there
(its needs=, commands.CAPABILITIES). The shapes returned are the ones the
actions already use, so nothing above this line had to change its logic.
"""


class Media:
    """Music/video players, the volume, and where sound plays."""

    def status(self):
        """The player's state as one word: "Playing", "Paused", "Stopped",
        or "" when there is no player."""
        raise NotImplementedError

    def control(self, do):
        """do: "play", "pause", "next" or "previous"."""
        raise NotImplementedError

    def set_mute(self, on):
        """Mute (True) or unmute (False) the default output."""
        raise NotImplementedError

    def volume_step(self, up):
        """Up or down one step (10%), never above 100%."""
        raise NotImplementedError

    def set_volume(self, percent):
        """Set the default output's volume, 0-100."""
        raise NotImplementedError

    def outputs(self):
        """[(name, description)] of every sound output."""
        raise NotImplementedError

    def set_output(self, name):
        """Make an output (a name from outputs()) the default."""
        raise NotImplementedError

    def default_output(self):
        """The default output's name ("" if unknown)."""
        raise NotImplementedError


class Notify:
    """Desktop notifications: showing them, and the daemon's list and modes."""

    def show(self, title, body="", timeout_ms=None, replace=True, wait=True):
        """Show a notification from "Delilah". replace: it takes the place
        of her last one instead of stacking. wait=False: don't wait for it."""
        raise NotImplementedError

    def modes(self):
        """The notification daemon's modes now on (["default", "show-texts"]),
        [] without a daemon that has modes."""
        raise NotImplementedError

    def add_mode(self, mode):
        raise NotImplementedError

    def remove_mode(self, mode):
        raise NotImplementedError

    def recent(self):
        """The notifications on screen and in the daemon's history, as
        dicts in mako's JSON shape ({"id", "app-name", "summary", "body"})."""
        raise NotImplementedError


class Desktop:
    """Windows, monitors, workspaces, screenshots, starting programs.

    monitors(), clients() and active_window() return Hyprland's JSON shapes
    (that is what actions/pc.py reads); another desktop maps its own data
    onto those keys. See docs/architecture/UNIVERSAL_ARCHITECTURE.md
    section 11 for what is still to move here."""

    def can_place_windows(self):
        """Windows and workspaces can be moved and placed here."""
        raise NotImplementedError

    def dispatch(self, lua, legacy):
        """Run one window-manager command (Hyprland: a Lua dispatcher, or
        the old syntax). Returns the window manager's reply."""
        raise NotImplementedError

    def monitors(self):
        """The monitors as dicts (name, x, focused, activeWorkspace,
        dpmsStatus), in no order. ValueError if the reply can't be read."""
        raise NotImplementedError

    def clients(self):
        """Every window as a dict (address, class, initialClass, title,
        initialTitle, workspace). ValueError if the reply can't be read."""
        raise NotImplementedError

    def active_window(self):
        """The window in focus as a dict (class, title, at, size, hidden),
        {} if none. ValueError if the reply can't be read."""
        raise NotImplementedError

    def screenshot(self, path, region=None, output=None, jpeg_quality=None, scale=None):
        """Save a screenshot to path: region=(x, y, w, h), or one monitor
        by name (output), or every screen. jpeg_quality / scale: a smaller
        JPEG instead of a PNG."""
        raise NotImplementedError

    def launch(self, *cmd):
        """Start a program detached from her."""
        raise NotImplementedError

    def launch_desktop(self, desktop_id):
        """Start an app by its .desktop id."""
        raise NotImplementedError


class Platform:
    """One of each, for adapters.get()."""
    name = "base"

    def __init__(self, media=None, notify=None, desktop=None):
        self.media = media or Media()
        self.notify = notify or Notify()
        self.desktop = desktop or Desktop()
