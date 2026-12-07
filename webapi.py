"""The settings page's backend: state() is what the page shows (GET
/api/state), act(request) one change (POST /api/do, the request a dict:
{"action": "name", "name": "Nova"}, ...; see act()).

webserver.py serves it, with the page itself in web/, to a browser on this
PC or a paired phone only (docs/SERVER-API.md). Standard library only;
anything that needs the assistant's own environment (a voice sample, a
brain test) runs the `delilah` command instead. API keys are written to
files but never read back out to the page. It can change every setting and
store API keys: never serve it without that server's checks.
"""

import datetime
import json
import os
import re
import subprocess
import time

import history
import persona
import settings
import skills

RUN = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
STATUS = os.path.join(RUN, "delilah-status.json")
HERE = os.path.dirname(os.path.abspath(__file__))
_venv = os.path.join(HERE, ".venv", "bin", "python")
DELILAH = [_venv if os.path.exists(_venv) else "python3", os.path.join(HERE, "delilah.py")]
NOTES = settings.path("notes.json")
USAGE = settings.path("live-usage.json")
APPS_SEEN = settings.path("notify-apps.json")   # written by proactive.py
SELFTEST = os.path.expanduser("~/.local/share/delilah/selftest.json")   # ops.py selftest
HIDDEN_APPS = {"delilah"}

# Kokoro voices worth offering (v1.0 English set)
VOICES = [("af_heart", "Heart (US, warm)"), ("af_bella", "Bella (US)"), ("af_nicole", "Nicole (US, soft)"),
          ("af_sarah", "Sarah (US)"), ("af_sky", "Sky (US)"), ("af_nova", "Nova (US)"),
          ("am_michael", "Michael (US)"), ("am_adam", "Adam (US)"), ("am_fenrir", "Fenrir (US)"),
          ("am_puck", "Puck (US)"), ("am_echo", "Echo (US)"), ("bf_emma", "Emma (UK)"),
          ("bf_isabella", "Isabella (UK)"), ("bm_george", "George (UK)"), ("bm_fable", "Fable (UK)"),
          ("bm_lewis", "Lewis (UK)")]
LIVE_VOICES = ["marin", "cedar", "alloy", "ash", "ballad", "coral", "echo", "sage", "shimmer", "verse"]
PRESETS = {      # "add a brain" starting points
    "ollama": {"kind": "ollama", "url": "http://THAT-PC:11434", "model": "qwen3.5:27b"},
    "openai": {"kind": "openai", "url": "https://api.openai.com/v1", "model": "gpt-5.4"},
    "gemini": {"kind": "openai", "url": "https://generativelanguage.googleapis.com/v1beta/openai",
               "model": ""},
    "openrouter": {"kind": "openai", "url": "https://openrouter.ai/api/v1", "model": ""},
    "anthropic": {"kind": "openai", "url": "https://api.anthropic.com/v1", "model": "claude-haiku-5-5"},
}
NAME_RE = re.compile(r"^[A-Za-z][A-Za-z' -]{0,20}$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,30}$")


FACES = {"name": "Her name", "typed": "Typewriter", "term": "Terminal", "pixel": "Pixel",
         "block": "Signal", "dots": "LED sign", "trail": "Trail", "core": "Classic circle"}   # face.py STYLES


class Bad(Exception):
    """A request the page shouldn't have sent; the message is shown."""


def _read(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _running(unit):
    return subprocess.run(["systemctl", "--user", "is-active", "--quiet", unit]).returncode == 0


def _roles():
    """Which brain does which job (llm.ROLES), shown read-only for now."""
    try:
        import brainconf
        return [{"role": r, "brain": b} for r, b in brainconf.role_lines()]
    except Exception:
        return []


def _brains(data):
    out = []
    for name, b in data["brains"].items():
        item = {"name": name, "kind": b.get("kind"), "model": b.get("model", ""),
                "url": b.get("url", ""), "agent": bool(b.get("agent")),
                "voice": b.get("voice", ""), "cap": b.get("cap"),
                "needs_key": bool(b.get("key")), "has_key": bool(settings.key(b)) if b.get("key") else True,
                "cloud": b.get("kind") != "ollama"}
        out.append(item)
    return out


def _apps_seen():
    """Apps that showed notifications lately (newest first) plus the picked
    ones, so the page can offer them as switches."""
    seen = _read(APPS_SEEN, {})
    names = sorted(seen, key=lambda a: -seen[a])
    picked = settings.heads_up()["notify_apps"]
    out = []
    for name in picked + names:
        if name and name.lower() not in HIDDEN_APPS and name.lower() not in {o.lower() for o in out}:
            out.append(name)
    return out[:20]


_monitors = {"at": -99.0, "names": []}


def _monitor_names():
    """Hyprland's monitor names, for the HUD's "which screen" (cached 30 s)."""
    if time.monotonic() - _monitors["at"] > 30:
        _monitors["at"] = time.monotonic()
        try:
            out = subprocess.run(["hyprctl", "monitors", "-j"], capture_output=True,
                                 text=True, timeout=3).stdout
            _monitors["names"] = [m["name"] for m in json.loads(out or "[]")
                                  if isinstance(m, dict) and isinstance(m.get("name"), str)]
        except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
            _monitors["names"] = []
    return _monitors["names"]


def _selftest():
    """The last daily check: {"at", "when", "ok", "failed": [details]} or None."""
    got = _read(SELFTEST, None)
    if not isinstance(got, dict) or not isinstance(got.get("checks"), list):
        return None
    try:
        when = datetime.datetime.fromisoformat(str(got.get("at"))).strftime("%a %-I:%M %p")
    except ValueError:
        when = ""
    return {"at": got.get("at"), "when": when, "ok": bool(got.get("ok")),
            "failed": [str(c.get("detail", "")) for c in got["checks"]
                       if isinstance(c, dict) and not c.get("ok")]}


def state():
    data = settings.load()
    try:
        about = open(persona.USER_FILE).read()
    except OSError:
        about = persona.USER_START
    notes = _read(NOTES, [])
    spent = float(_read(USAGE, {}).get(datetime.date.today().isoformat(), 0.0))
    recent = history.lines(2)[-80:]
    for item in recent:
        item["when"] = datetime.datetime.fromtimestamp(item["t"]).strftime("%a %-I:%M %p")
    hud = {"on": True, "monitor": "", "notifications": False, **(data.get("hud") or {})}
    return {
        "name": settings.name(), "personality": data.get("personality", "warm"),
        "personalities": {k: v["brief"].format(name=settings.name()) for k, v in persona.PERSONALITIES.items()},
        "voice": data.get("voice", "af_heart"), "voices": VOICES, "live_voices": LIVE_VOICES,
        "brain": data["brain"], "brains": _brains(data), "presets": PRESETS,
        "private": bool(data.get("private")), "hud": hud, "monitors": _monitor_names(),
        "faces": FACES,
        "heads_up": settings.heads_up(), "apps_seen": _apps_seen(),
        "mode_now": _read(os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"),
                                       "delilah-status.json"), {}).get("mode", "normal"),
        "history": {"on": data.get("history", True), "days": int(data.get("history_days", 30))},
        "spent": round(spent, 3),
        "roles": _roles(),
        "status": _read(STATUS, {}),
        "running": {"delilah": _running("delilah.service"), "hud": _running("delilah-hud.service")},
        "selftest": _selftest(),
        "skills": [{k: s[k] for k in ("name", "description", "steps")} for s in skills.all_skills()],
        "about": about,
        "notes": [{"i": i, "text": n.get("text", ""), "on": n.get("on", ""),
                   "auto": bool(n.get("auto")), "private": bool(n.get("private"))}
                  for i, n in enumerate(notes)],
        "recent": recent,
    }


def _bg(*cmd):
    subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def _str(req, key, most=4000):
    v = req.get(key, "")
    if not isinstance(v, str):
        raise Bad("bad %s" % key)
    return v.strip()[:most]


def act(req):
    """One change from the page. Returns a dict (shown as a toast: "msg")."""
    a = req.get("action")
    data = json.loads(json.dumps(settings.load()))

    if a == "name":
        name = " ".join(w[:1].upper() + w[1:].lower() for w in _str(req, "name", 40).split())
        if not NAME_RE.match(name) or len(name.split()) > 2:
            raise Bad("That name won't work as a wake word (letters, one or two words).")
        if name == settings.name():
            return {"msg": "That's already her name."}
        settings.change(name=name)
        open(settings.path("name-test"), "w").close()
        _bg("systemctl", "--user", "restart", "delilah.service")
        return {"msg": "She's %s now. Restarting; then say “hey %s” a few times." % (name, name)}

    if a == "personality":
        v = _str(req, "value", 40)
        if v not in persona.PERSONALITIES:
            raise Bad("No such personality.")
        settings.change(personality=v)
        return {"msg": "Personality: %s." % v}

    if a == "voice":
        v = _str(req, "value", 40)
        if v not in dict(VOICES):
            raise Bad("No such voice.")
        settings.change(voice=v)
        return {"msg": "Voice: %s." % dict(VOICES)[v]}

    if a == "hear":
        _bg(*DELILAH, "announce", "Hi, I'm %s. This is how I sound." % settings.name())
        return {"msg": "Playing a sample on the PC."}

    if a == "live_voice":
        v = _str(req, "value", 40)
        if v not in LIVE_VOICES:
            raise Bad("No such live voice.")
        live = next((n for n, b in data["brains"].items() if b.get("kind") == "realtime"), None)
        if not live:
            raise Bad("There's no live brain.")
        data["brains"][live]["voice"] = v
        settings.save(data)
        return {"msg": "Live voice: %s." % v}

    if a == "brain":
        name = _str(req, "name", 40)
        if name not in data["brains"]:
            raise Bad("No such brain.")
        b = data["brains"][name]
        if b.get("key") and not settings.key(b):
            raise Bad("%s has no key saved yet." % name)
        if data.get("private") and b.get("kind") != "ollama":
            raise Bad("Private mode is on: only brains on your network.")
        settings.change(brain=name)
        return {"msg": "Thinking with %s." % name}

    if a == "private":
        on = bool(req.get("on"))
        changes = {"private": on}
        if on and settings.brain().get("kind") != "ollama":
            changes["brain"] = "local"
        settings.change(**changes)
        return {"msg": "Private mode on: nothing leaves this PC." if on else "Private mode off."}

    if a == "add_brain":
        name = _str(req, "name", 30).lower()
        if not SLUG_RE.match(name):
            raise Bad("Brain names: lower case letters, numbers, - or _.")
        kind = _str(req, "kind", 10)
        if kind not in ("ollama", "openai"):
            raise Bad("Kind is ollama or openai.")
        url, model = _str(req, "url", 300).rstrip("/"), _str(req, "model", 100)
        if not re.match(r"^https?://[^\s]+$", url) or not model:
            raise Bad("It needs an address (http...) and a model name.")
        entry = {"kind": kind, "url": url, "model": model, "agent": bool(req.get("agent", True))}
        if kind == "ollama":
            entry["ctx"] = 8192
        key = _str(req, "key", 500)
        if key:
            path = settings.path(name + ".key")
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(key + "\n")
            entry["key"] = name + ".key"
        elif data["brains"].get(name, {}).get("key"):
            entry["key"] = data["brains"][name]["key"]      # editing: keep the saved key
        data["brains"][name] = entry
        settings.save(data)
        return {"msg": "Saved brain %s." % name}

    if a == "remove_brain":
        name = _str(req, "name", 40)
        if name == "local":
            raise Bad("The local brain stays: it's what she falls back on.")
        b = data["brains"].pop(name, None)
        if data["brain"] == name:
            data["brain"] = "local"
        settings.save(data)
        if b and b.get("key") == name + ".key":     # its own key file (not a shared one)
            try:
                os.remove(settings.path(b["key"]))
            except OSError:
                pass
        return {"msg": "Removed %s." % name}

    if a == "test_brain":
        name = _str(req, "name", 40)
        if name not in data["brains"]:
            raise Bad("No such brain.")
        try:
            out = subprocess.run([*DELILAH, "brain", "test", name], capture_output=True,
                                 text=True, timeout=90).stdout.strip()
        except subprocess.TimeoutExpired:
            out = "%s took more than 90 seconds." % name
        return {"msg": out.splitlines()[-1] if out else "No answer."}

    if a == "hud":
        old = {"on": True, "monitor": "", "notifications": False, **(data.get("hud") or {})}
        hud = dict(old)
        for k in ("on", "notifications"):
            if k in req:
                hud[k] = bool(req[k])
        if isinstance(req.get("monitor"), str) and re.fullmatch(r"[\w.-]{0,40}", req["monitor"]):
            hud["monitor"] = req["monitor"]         # a monitor name, "" = any
        if "face" in req:                       # face.py STYLES (kept in step with FACES)
            if req["face"] not in FACES:
                raise Bad("bad face style")
            hud["face"] = req["face"]
        data["hud"] = hud
        settings.save(data)
        # only a change of on/off or screen needs the HUD restarted (repeated
        # restarts trip systemd's start limit and leave it off)
        core = lambda h: h.get("face", "name") == "core"   # the panel's height changes
        if (hud["on"], hud["monitor"], core(hud)) != (old["on"], old["monitor"], core(old)) or \
                (hud["on"] and not _running("delilah-hud.service")):
            if hud["on"]:
                _bg("systemctl", "--user", "reset-failed", "delilah-hud.service")
            _bg("systemctl", "--user", "restart" if hud["on"] else "stop", "delilah-hud.service")
        if "face" in req and len(req) == 2:
            return {"msg": "Her face: %s." % FACES[hud["face"]]}
        if "notifications" in req and len(req) == 2:
            return {"msg": "Her lines %s show as notifications." % ("also" if hud["notifications"] else "won't")}
        return {"msg": "HUD %s." % (("on, " + (hud["monitor"] or "any screen")) if hud["on"] else "off")}

    if a == "heads_up":
        now = settings.heads_up()
        changes = {}
        if "mode" in req:                   # modes.py; the service announces it
            import modes
            if req["mode"] not in modes.MODES:
                raise Bad("bad mode")
            modes.choose(req["mode"])
            return {"msg": "%s mode." % req["mode"].capitalize()}
        for k in ("calendar", "downloads", "claude_waiting", "auto_gaming", "nudges", "welcome"):
            if k in req:
                changes[k] = bool(req[k])
        for k, allowed in settings.CHOICES.items():
            if k in req:
                if req[k] not in allowed:
                    raise Bad("bad %s" % k)
                changes[k] = req[k]
        if "app" in req:
            app = _str(req, "app", 60)
            if not app:
                raise Bad("No app named.")
            apps = [x for x in now["notify_apps"] if x.lower() != app.lower()]
            if req.get("on"):
                apps.append(app)
            changes["notify_apps"] = apps
        if not changes:
            raise Bad("Nothing to change.")
        settings.change_heads_up(**changes)
        return {"msg": "Saved."}

    if a == "save_skill":
        name = re.sub(r"[^a-z0-9]+", "-", _str(req, "name", 40).lower()).strip("-")
        desc, steps = _str(req, "description", 400), _str(req, "steps", 3000)
        if not name or not desc or not steps:
            raise Bad("A skill needs a name, when to use it, and steps.")
        old = _str(req, "old", 40)
        if old and old != name:
            skills.remove(old)
        skills.save(name, desc, steps)
        return {"msg": "Saved skill %s." % name}

    if a == "delete_skill":
        return {"msg": "Deleted." if skills.remove(_str(req, "name", 40)) else "Not found."}

    if a == "about":
        text = _str(req, "text", 8000)
        with open(persona.USER_FILE, "w") as f:
            f.write(text.rstrip() + "\n")
        return {"msg": "Saved. She'll use it from the next thing you say."}

    if a == "forget_note":
        notes = _read(NOTES, [])
        i, text = req.get("i"), _str(req, "text", 500)
        if not isinstance(i, int) or not 0 <= i < len(notes) or notes[i].get("text") != text:
            raise Bad("That note changed; reload.")
        notes.pop(i)
        tmp = NOTES + ".tmp"
        with open(tmp, "w") as f:
            json.dump(notes, f, indent=1)
        os.replace(tmp, NOTES)
        return {"msg": "Forgotten."}

    if a == "history":
        if "on" in req:
            settings.change(history=bool(req["on"]))
            return {"msg": "History %s." % ("on" if req["on"] else "off")}
        if req.get("forget"):
            history.cli(["forget"])
            return {"msg": "All history deleted."}
        return {"results": history.search(_str(req, "q", 200), _str(req, "when", 30), most=12)
                or "Nothing found."}

    if a == "stop":
        _bg(*DELILAH, "stop")
        return {"msg": "Stopped."}

    if a == "restart":
        _bg("systemctl", "--user", "restart", "delilah.service")
        return {"msg": "Restarting (about 15 seconds)."}

    raise Bad("Unknown action.")
