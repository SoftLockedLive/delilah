"""Apps, windows, workspaces and the keyboard: opening, closing, moving and
placing windows, typing and pressing keys, files, screenshots.

Opening and closing apps works on any desktop. Moving windows between
monitors and workspaces needs a window manager that can (Hyprland today,
through adapters.desktop(): adapters/linux.py); elsewhere those actions are
switched off (their needs=("windows",), commands.not_set_up). Typing uses
/dev/uinput (python-evdev) and wl-clipboard (still here, not an adapter
yet).

Part of commands.py: import commands, not this module; commands.py imports
it at its end and re-exports every name.
"""

import configparser
import difflib
import glob
import json
import os
import re
import subprocess
import threading
import shutil
import time

import adapters
import settings
from commands import (action, APP_ALIASES, _as_said, browse, CL, clean, HOME, hypr,
                      launch, launch_desktop, MAIN_MONITOR, number, NUMBER_WORDS,
                      on_hyprland, sh, SITES, Sorry)


# --- apps -------------------------------------------------------------------

_apps = None


def apps():
    """{spoken name: desktop id} from the installed .desktop files."""
    global _apps
    if _apps is None:
        _apps = {}
        for folder in ("/usr/share/applications",
                       "/var/lib/flatpak/exports/share/applications",
                       HOME + "/.local/share/flatpak/exports/share/applications",
                       HOME + "/.local/share/applications"):
            for path in glob.glob(folder + "/*.desktop"):
                cp = configparser.RawConfigParser(strict=False)
                try:
                    cp.read(path, encoding="utf-8")
                    entry = cp["Desktop Entry"]
                except Exception:
                    continue
                if (entry.get("NoDisplay", "").lower() == "true"
                        or entry.get("Type", "Application") != "Application"
                        or not entry.get("Name")):
                    continue
                name = clean(entry["Name"])
                _apps[name] = os.path.basename(path)[:-len(".desktop")]
        _apps.update(APP_ALIASES)
    return _apps


def find_app(spoken):
    spoken = re.sub(r"^(the|my|up) | (app|application|window|launcher)$", "",
                    clean(spoken)).strip()
    table = apps()
    if spoken in table:
        return spoken, table[spoken]
    starts = [n for n in table if n.startswith(spoken + " ")
              or spoken.startswith(n + " ")]
    if starts:
        best = min(starts, key=len)
        return best, table[best]
    close = difflib.get_close_matches(spoken, list(table), n=1, cutoff=0.75)
    if close:
        return close[0], table[close[0]]
    raise Sorry("I don't know an app called “%s”" % spoken)


# --- where things go --------------------------------------------------------

def monitors():
    """The monitors, left to right (Hyprland; [] elsewhere)."""
    try:
        return sorted(adapters.desktop().monitors(), key=lambda m: m["x"])
    except ValueError:
        return []


def ws_of(client):
    """A window's workspace number, or None while it is parked on a special
    workspace (the scratchpad): those have no "id" in hyprctl's JSON."""
    return (client.get("workspace") or {}).get("id")


def place_workspace(where):
    """"right monitor", "the other screen", "workspace 3" -> a workspace
    number (a monitor means the workspace it is showing). None if no place
    was given."""
    where = clean(str(where or ""))
    if not where or where in ("none", "null"):
        return None
    m = re.search(r"(?:workspace )?(\d+|" + "|".join(NUMBER_WORDS) + r")$", where)
    if "workspace" in where or where.isdigit():
        n = number(m[1]) if m else 0
        if not 1 <= n <= 10:
            raise Sorry("Workspaces go from 1 to 10")
        return n
    mons = monitors()
    if not mons:
        raise Sorry("I can only place windows on Hyprland")
    if "left" in where:
        mon = mons[0]
    elif "right" in where:
        mon = mons[-1]
    elif re.search(r"other|second|side", where):
        mon = next((m for m in mons if not m["focused"]), None)
    elif re.search(r"main|first|primary|big", where):
        mon = next((m for m in mons if MAIN_MONITOR and m["name"] == MAIN_MONITOR), mons[0])
    else:
        raise Sorry("I don't know where “%s” is" % where)
    if mon is None:
        raise Sorry("There's only one monitor")
    return mon["activeWorkspace"]["id"]


def place_words(where):
    """How to say a place back: "the right monitor", "workspace 3"."""
    where = clean(str(where))
    if "workspace" in where or where.isdigit():
        return "workspace %d" % place_workspace(where)
    side = re.search(r"left|right|other|second|main|first|primary|big|side",
                     where)
    return "the %s monitor" % (side[0] if side else where)


def go_to(ws):
    hypr("hl.dsp.focus({ workspace = %d })" % ws, "workspace %d" % ws)


def windows_of(app):
    """Addresses of the open windows that belong to app (a spoken name)."""
    spoken = clean(app)
    words = {spoken}
    try:
        name, desktop_id = find_app(app)
        words |= {name, desktop_id.lower(), desktop_id.split(".")[-1].lower()}
    except Sorry:
        pass
    words = {w for w in words if len(w) > 2}
    hits, by_title = [], []
    for c in adapters.desktop().clients():
        where = " ".join((c.get("class") or "", c.get("initialClass") or "",
                          c.get("initialTitle") or "")).lower()
        if any(w in where for w in words):
            hits.append(c["address"])
        elif len(spoken) > 3 and spoken in (c.get("title") or "").lower():
            by_title.append(c["address"])   # "youtube" = the browser showing it
    return hits or by_title


def settle(ws):
    """After launching something meant for workspace ws: watch for the new
    window and, if it came up somewhere else (a slow starter lands wherever
    the mouse is by then), bring it over. Returns at once."""
    def addresses():
        return {c["address"]: ws_of(c) for c in
                adapters.desktop().clients()}
    before = set(addresses())

    def watch():
        for _ in range(40):                 # up to 10 s
            time.sleep(0.25)
            new = {a: w for a, w in addresses().items() if a not in before}
            if new:
                for address, where in new.items():
                    if where != ws:
                        send_window(address, ws)
                return
    threading.Thread(target=watch, daemon=True).start()


def send_window(address, ws):
    hypr('hl.dsp.focus({ window = "address:%s" })' % address,
       "focuswindow address:" + address)
    hypr("hl.dsp.window.move({ workspace = %d })" % ws,
       "movetoworkspace %d" % ws)


BROWSERS = r"(firefox|brave|chrome|chromium|browser)"
BROWSER_IN = re.compile(r"\s+(?:in|on|with|using)\s+(?:the\s+)?" + BROWSERS + r"$")
BROWSER_CMDS = {"firefox": ("firefox",), "brave": ("brave", "brave-browser"),
                "chrome": ("google-chrome-stable", "google-chrome", "chromium"),
                "chromium": ("chromium",)}


@action("Open (launch) an application or a well-known website.",
        app="the app or site name, e.g. steam, discord, firefox, youtube",
        where="optional: where to put it, e.g. 'right monitor', "
              "'left monitor', 'other monitor', 'workspace 3'",
        needs=("desktop",))
def open_app(app, where=None):
    # "chatgpt in firefox": the browser to use, not a place or part of the name
    browser = None
    m = BROWSER_IN.search(clean(app))
    if m:
        app, browser = clean(app)[:m.start()], m[1]
    if where and re.fullmatch(r"(?:in |on |with |using )?(?:the )?" + BROWSERS, clean(where)):
        browser, where = re.search(BROWSERS, clean(where))[0], None
    ws = place_workspace(where)
    onto = " on " + place_words(where) if ws else ""
    # Claude Code isn't an app with an icon: it's `claude` in a terminal
    if re.fullmatch(r"(?:(?:a |the |new |another )*(?:terminal|kitty|session|"
                    r"window|tab) (?:with|for|running|of) )?(?:a |new |another )*"
                    + CL + r"(?: code)?(?: (?:terminal|session|window|code "
                    r"terminal))?", clean(app)):
        claude = shutil.which("claude") or HOME + "/.local/bin/claude"
        if not os.path.exists(claude):
            raise Sorry("Claude Code isn't installed")
        if ws:
            go_to(ws)
            settle(ws)
        term = settings.section("terminal") or "kitty"
        # kitty takes a title and a folder; other terminals: just run it
        extra = ["--directory", HOME, "--title", "Claude Code"] if term == "kitty" else ["-e"]
        launch(term, *extra, claude)
        return "Opening Claude Code" + onto
    site = re.sub(r"^(the|my) | (website|site|page)$|\.com$", "", clean(app))
    site = next((k for k in SITES if k.replace(" ", "") == site.replace(" ", "")), site)
    if browser and browser != "browser" and site in SITES:
        exe = next((shutil.which(c) for c in BROWSER_CMDS.get(browser, (browser,)) if shutil.which(c)), None)
        if exe:
            if ws:
                go_to(ws)
                settle(ws)
            launch(exe, SITES[site])
            return "Opening %s in %s%s" % (site, browser.capitalize(), onto)
    try:
        name, desktop_id = find_app(app)
    except Sorry:
        if site not in SITES:
            raise
        name = None
    if name is None or (site in SITES and site not in apps()):
        browse(SITES[site], ws)
        return "Opening %s%s" % (site, onto)
    if ws:
        open_already = windows_of(app)
        if open_already:                    # it's running: bring it over
            for address in open_already:
                send_window(address, ws)
            return "Moved %s to %s" % (name, place_words(where))
        go_to(ws)
        settle(ws)
    launch_desktop(desktop_id)
    return "Opening %s%s" % (name, onto)


@action("Close an application's window.", app="the app's name",
        needs=("desktop",))
def close_app(app):
    if not on_hyprland():
        # elsewhere: ask the program itself to quit (SIGTERM by name)
        try:
            name, desktop_id = find_app(app)
        except Sorry:
            name, desktop_id = clean(app), clean(app)
        proc = desktop_id.split(".")[-1].lower()
        if subprocess.run(["pkill", "-TERM", "-i", "-x", proc]).returncode == 0:
            return "Closed " + clean(app)
        raise Sorry("%s isn't open" % clean(app).capitalize())
    hits = windows_of(app)
    if not hits:
        raise Sorry("%s isn't open" % clean(app).capitalize())
    for address in hits:
        hypr('hl.dsp.window.close({ window = "address:%s" })' % address,
           "closewindow address:" + address)
    return "Closed " + clean(app)


@action("Move a window to another monitor or workspace.",
        app="the app's name, or 'this' for the window in focus",
        where="'right monitor', 'left monitor', 'other monitor' or "
              "'workspace 3'",
        needs=("windows",))
def move_window(app, where):
    ws = place_workspace(where)
    if ws is None:
        raise Sorry("Move it where?")
    target = re.sub(r"^(the|my) ", "", clean(app))
    if target in ("this", "that", "it", "window", "this window", "that window",
                  "current window", ""):
        hypr("hl.dsp.window.move({ workspace = %d })" % ws,
           "movetoworkspace %d" % ws)
        return "Moved to " + place_words(where)
    hits = windows_of(target)
    if not hits:
        raise Sorry("%s isn't open" % target.capitalize())
    for address in hits:
        send_window(address, ws)
    return "Moved %s to %s" % (target, place_words(where))


@action("Close an application and open it again.", app="the app's name",
        needs=("desktop",))
def restart_app(app):
    name, desktop_id = find_app(app)
    hits = windows_of(app)
    for address in hits:
        hypr('hl.dsp.window.close({ window = "address:%s" })' % address,
           "closewindow address:" + address)
    for _ in range(20):                     # give it up to 5 s to go
        if not windows_of(app):
            break
        time.sleep(0.25)
    launch_desktop(desktop_id)
    return "Restarted " + name


@action("Swap the places of two open windows (each goes to the other's "
        "monitor or workspace).",
        first="one app's name", second="the other app's name",
        needs=("windows",))
def swap_windows(first, second):
    def strip(x):
        return re.sub(r"^(the|my) |s? (window|tab|tabbing|place)s?$|s$", "",
                      clean(x)) or clean(x)
    a, b = strip(first), strip(second)
    where = {c["address"]: ws_of(c) for c in
             adapters.desktop().clients()}
    wa, wb = windows_of(a), windows_of(b)
    for name, wins in ((a, wa), (b, wb)):
        if not wins:
            raise Sorry("%s isn't open" % name.capitalize())
    ws_a, ws_b = where.get(wa[0]), where.get(wb[0])
    for name, ws in ((a, ws_a), (b, ws_b)):
        if ws is None:
            raise Sorry("%s is parked in the scratchpad" % name.capitalize())
    if ws_a == ws_b:
        raise Sorry("They're already in the same place")
    for address in wa:
        send_window(address, ws_b)
    for address in wb:
        send_window(address, ws_a)
    return "Swapped %s and %s" % (a, b)


@action("Put two open windows next to each other on the same screen.",
        first="one app's name", second="the other app's name",
        needs=("windows",))
def side_by_side(first, second):
    def strip(x):
        return re.sub(r"^(the|my) |s? (window|tab)s?$", "", clean(x)) or clean(x)
    a, b = strip(first), strip(second)
    where = {c["address"]: ws_of(c) for c in
             adapters.desktop().clients()}
    wa, wb = windows_of(a), windows_of(b)
    for name, wins in ((a, wa), (b, wb)):
        if not wins:
            raise Sorry("%s isn't open" % name.capitalize())
    if where.get(wa[0]) is None:
        raise Sorry("%s is parked in the scratchpad" % a.capitalize())
    if where.get(wa[0]) != where.get(wb[0]):
        send_window(wb[0], where[wa[0]])    # tiling puts them side by side
    hypr('hl.dsp.focus({ window = "address:%s" })' % wa[0],
       "focuswindow address:" + wa[0])
    return "%s and %s are side by side" % (a.capitalize(), b.capitalize())


# --- typing ------------------------------------------------------------------
# Text goes in by pasting (clipboard + the paste keys from a virtual
# keyboard on /dev/uinput), so any character and keyboard layout works.
# Your clipboard is put back afterwards.
TERMINALS = ("kitty", "foot", "alacritty", "wezterm", "ghostty", "konsole")
_keyboard = None


def keyboard():
    global _keyboard
    if _keyboard is None:
        import evdev
        from evdev import ecodes as e
        _keyboard = evdev.UInput(
            {e.EV_KEY: [e.KEY_LEFTCTRL, e.KEY_LEFTSHIFT, e.KEY_V, e.KEY_ENTER,
                        e.KEY_TAB, e.KEY_ESC, e.KEY_SPACE, e.KEY_BACKSPACE]},
            name="Delilah keyboard")
        time.sleep(0.6)                     # the compositor has to see it
    return _keyboard


def press(*keys):
    from evdev import ecodes as e
    kb = keyboard()
    codes = [getattr(e, "KEY_" + k) for k in keys]
    for c in codes:
        kb.write(e.EV_KEY, c, 1)
        kb.syn()
        time.sleep(0.02)
    for c in reversed(codes):
        kb.write(e.EV_KEY, c, 0)
        kb.syn()
        time.sleep(0.02)


@action("Type text into the window the user is using, as if they typed it.",
        text="the text to type", enter="optional: 'yes' to press Enter after",
        needs=("keyboard",))
def type_text(text, enter=""):
    said = _as_said(r"\btype(?: out| in| this)?[,:]?\s+(.+)$")
    text = said if clean(said) else text
    m = re.search(r"[,.]?\s+(?:and|then)(?: then)? (?:press|hit) (?:enter|return|send)"
                  r"[.!]?$|[,.]?\s+and send(?: it)?[.!]?$", text, re.I)
    if m:
        text, enter = text[:m.start()], "yes"
    text = text.strip()
    if not text:
        raise Sorry("Type what?")
    try:
        win = adapters.desktop().active_window()
    except ValueError:
        win = {}
    if on_hyprland() and not win.get("class"):
        raise Sorry("There's no window to type into")
    win.setdefault("class", "")             # off Hyprland: no terminal check
    before = subprocess.run(["wl-paste", "-n", "-t", "text/plain"],
                            capture_output=True, timeout=3)
    subprocess.run(["wl-copy", "--", text], timeout=3)
    time.sleep(0.15)
    terminal = any(t in win["class"].lower() for t in TERMINALS)
    press(*(["LEFTCTRL", "LEFTSHIFT", "V"] if terminal else ["LEFTCTRL", "V"]))
    if clean(enter) in ("yes", "true", "1"):
        time.sleep(0.25)
        press("ENTER")
    time.sleep(0.4)
    if before.returncode == 0 and before.stdout:
        subprocess.run(["wl-copy"], input=before.stdout, timeout=3)
    else:
        subprocess.run(["wl-copy", "--clear"], timeout=3)
    return "Typed"


@action("Press a key in the window the user is using.",
        key="'enter', 'tab', 'escape', 'space' or 'backspace'",
        needs=("keyboard",))
def press_key(key):
    names = {"enter": "ENTER", "return": "ENTER", "tab": "TAB",
             "escape": "ESC", "space": "SPACE", "backspace": "BACKSPACE"}
    if clean(key) not in names:
        raise Sorry("I can press enter, tab, escape, space or backspace")
    press(names[clean(key)])
    return "Pressed " + clean(key)


@action("Look at (focus) another monitor or workspace.",
        where="'right monitor', 'left monitor', 'other monitor' or "
              "'workspace 3'",
        needs=("windows",))
def go_to_place(where):
    ws = place_workspace(where)
    if ws is None:
        raise Sorry("Go where?")
    go_to(ws)
    return None


@action("Go to a numbered workspace (1-10).", number_="the workspace number",
        needs=("windows",))
def workspace(number_):
    n = number(number_)
    if not 1 <= n <= 10:
        raise Sorry("Workspaces go from 1 to 10")
    hypr("hl.dsp.focus({ workspace = %d })" % n, "workspace %d" % n)
    return "Workspace %d" % n


@action("Take a screenshot of the current monitor.",
        needs=("screen",))
def screenshot():
    """The focused monitor (grim; Hyprland tells which one) into ~/Pictures."""
    folder = os.path.join(HOME, "Pictures")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, time.strftime("screenshot-%Y-%m-%d-%H%M%S.png"))
    mon = [m["name"] for m in monitors() if m.get("focused")]
    adapters.desktop().screenshot(path, output=mon[0] if mon else None)
    if not os.path.exists(path):
        raise Sorry("I couldn't take a screenshot (is grim installed?)")
    return "Screenshot saved"

# --- files, windows, the PC --------------------------------------------------

@action("Find a file or folder in the home folder by name and show it in "
        "the file manager.", name="part of the file's name",
        needs=("desktop",))
def find_file(name):
    words = clean(name).split()
    if not words:
        raise Sorry("Find what?")
    # every word must be in the path's last part; newest match wins
    fd = shutil.which("fd") or shutil.which("fdfind")       # (Debian calls it fdfind)
    if not fd:
        raise Sorry("I need the fd program to search your files")
    out = sh(fd, "--ignore-case", "--max-results", "400", "--exclude",
             "node_modules", "--exclude", ".venv", "--", words[0], HOME)
    hits = [p for p in out.splitlines()
            if all(w in os.path.basename(p.rstrip("/")).lower() for w in words)]
    if not hits:
        raise Sorry("I couldn't find a file called %s" % " ".join(words))
    best = max(hits, key=lambda p: os.path.getmtime(p))
    if shutil.which("nautilus"):
        launch("nautilus", "--select", best)
    else:
        launch("xdg-open", os.path.dirname(best.rstrip("/")) or HOME)
    folder = os.path.basename(os.path.dirname(best.rstrip("/"))) or "home"
    more = "" if len(hits) == 1 else " (%d matches, newest shown)" % len(hits)
    return ("Found " + os.path.basename(best.rstrip("/")), "in %s%s"
            % (folder, more), "Found it in %s." % folder)


@action("Do something to the window in focus.",
        do="one of: fullscreen, close, other monitor",
        needs=("windows",))
def window(do):
    do = clean(do)
    if "full" in do:
        hypr('hl.dsp.window.fullscreen({ mode = "fullscreen" })',
           "fullscreen 0")
        return "Fullscreen"
    if "close" in do:
        hypr("hl.dsp.window.close()", "killactive")
        return "Closed"
    if "monitor" in do or "screen" in do:
        mons = monitors()
        other = [m for m in mons if not m.get("focused")]
        if not other:
            raise Sorry("There's only one monitor")
        ws = other[0]["activeWorkspace"]["id"]
        hypr("hl.dsp.window.move({ workspace = %d })" % ws,
           "movetoworkspace %d" % ws)
        return "Moved"
    raise Sorry("I can't do that to a window")
