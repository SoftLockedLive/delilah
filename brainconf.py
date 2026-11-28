"""The command line for who she is and what she thinks with (settings.py).

    delilah settings                     everything at a glance
    delilah set name NAME                rename her (restarts, then a quick name test)
    delilah set personality warm|dry
    delilah set voice VOICE              Kokoro voice (af_heart, am_michael, bf_emma...)
    delilah set private on|off           nothing to a cloud AI while on

    delilah brain                        which brain, and whether it answers
    delilah brain list                   every brain set up
    delilah brain use NAME               think with that one (local, openai, live...)
    delilah brain add NAME URL MODEL [KEYFILE] [--ollama] [--small]
                                         a new one. URL of an OpenAI-format server
                                         (https://.../v1) unless --ollama;
                                         KEYFILE in ~/.config/delilah; --small =
                                         the small-model way instead of the agent
    delilah brain remove NAME
    delilah brain test [NAME]            one question, timed
    delilah brain lan                    how to use Ollama on another PC at home

Voice commands do the same: "switch to local", "use OpenAI", "switch to the
live voice", "go offline" / "go online", "your name is now Nova".
"""

import json
import os
import subprocess
import time
import urllib.request

import settings

SETUP_LAN = """Using a bigger GPU on another PC at home (once):

  1. Install Ollama on it.   Linux:   curl -fsSL https://ollama.com/install.sh | sh
                             Windows: the installer from ollama.com
  2. Let other PCs in the house reach it: set OLLAMA_HOST=0.0.0.0 for the
     Ollama service (Linux: `sudo systemctl edit ollama`, add
     Environment=OLLAMA_HOST=0.0.0.0 under [Service], restart it;
     Windows: a user environment variable OLLAMA_HOST=0.0.0.0, restart Ollama)
     and allow port 11434 from this PC in its firewall. Home network only:
     never forward that port on the router.
  3. Pull a model with tool calling that fits its GPU (a ~27-32B model on
     a 32 GB card):   ollama pull MODEL
  4. On this PC:   delilah brain add lan http://THAT-PC-ADDRESS:11434 MODEL --ollama
     then          delilah brain use lan
                   delilah brain test

  When that PC is off or asleep she falls back to the model on this PC."""


def describe(name, b):
    kind = b.get("kind")
    if kind == "realtime":
        return "OpenAI live voice  %s, voice %s, cap $%.2f/day" % (
            b.get("model"), b.get("voice"), float(b.get("cap", 1.0)))
    where = b.get("url", "")
    return "%-8s %s at %s%s%s" % (kind, b.get("model"), where,
                                 "  (agent)" if b.get("agent") else "  (rules + small model)",
                                 "" if not b.get("key") else
                                 "  key: %s%s" % (b["key"], "" if settings.key(b) else " MISSING"))


def answers(b, timeout=3):
    """Whether a brain's server answers at all (no model call)."""
    try:
        if b.get("kind") == "ollama":
            urllib.request.urlopen(b["url"].rstrip("/") + "/api/version", timeout=timeout).read()
            return True
        if b.get("kind") == "openai":
            req = urllib.request.Request(b["url"].rstrip("/") + "/models", headers=(
                {"Authorization": "Bearer " + settings.key(b)} if settings.key(b) else {}))
            urllib.request.urlopen(req, timeout=timeout).read()
            return True
        return bool(settings.key(b))
    except Exception:
        return False


def show():
    data = settings.load()
    print("name:         %s   (say: hey %s)" % (settings.name(), settings.name()))
    print("personality:  %s   (%s)" % (data["personality"], ", ".join(
        __import__("persona").PERSONALITIES)))
    print("voice:        %s   (Kokoro; the live brain uses its own: %s)" % (
        data["voice"], settings.brain("live").get("voice", "-")))
    print("private:      %s" % ("ON: nothing goes to a cloud AI" if data["private"] else "off"))
    print("brain:        %s" % data["brain"])
    for n, b in data["brains"].items():
        print("  %s %-8s %s" % ("*" if n == data["brain"] else " ", n, describe(n, b)))
    print("roles:        %s" % ", ".join("%s %s" % (r, n) for r, n in role_lines()))


def role_lines():
    """[(role, the brain it uses now)] for `delilah settings` and the page."""
    import llm
    out = []
    for role in llm.ROLES:
        conf = llm.role_brain(role)
        out.append((role, conf["name"] if conf else "none"))
    return out


def restart():
    subprocess.run(["systemctl", "--user", "try-restart", "delilah.service"])


def test(name=None):
    import llm
    b = settings.brain(name)
    if b.get("kind") == "realtime":
        print("the live brain is a voice session: try  delilah live test \"what time is it\"")
        return
    old = settings.load()["brain"]
    if name and name != old:
        settings.change(brain=name)
    try:
        t = time.monotonic()
        out = llm.chat({"messages": [{"role": "user", "content":
                        "Say hi in five words or fewer."}],
                        "options": {"temperature": 0, "num_predict": 30}}, 60)
        print("%s answered in %.1f s: %r%s" % (b["name"], time.monotonic() - t,
              out["message"].get("content", "").strip(),
              "   (FELL BACK to local: %s didn't answer)" % llm.NOTICE[0]
              if llm.NOTICE[0] else ""))
    finally:
        if name and name != old:
            settings.change(brain=old)


def cli(args):
    data = json.loads(json.dumps(settings.load()))
    brains = data["brains"]
    if not args:
        b = settings.brain()
        print("brain: %s   %s" % (b["name"], describe(b["name"], b)))
        print("status: %s" % ("answering" if answers(b) else
                              "NOT answering -> the local model is used meanwhile"))
        return
    cmd = args[0]
    if cmd == "list":
        show()
    elif cmd == "use" and len(args) == 2:
        if args[1] not in brains:
            print("no brain called %s (have: %s)" % (args[1], ", ".join(brains)))
            return
        settings.change(brain=args[1])
        print("now thinking with %s (from the next thing said)" % args[1])
    elif cmd == "add" and len(args) >= 4:
        name, url, model = args[1:4]
        rest = args[4:]
        key = next((a for a in rest if not a.startswith("--")), None)
        entry = {"kind": "ollama" if "--ollama" in rest else "openai",
                 "url": url.rstrip("/"), "model": model, "agent": "--small" not in rest}
        if entry["kind"] == "ollama":
            entry["ctx"] = 8192
        if key:
            entry["key"] = key
            if not os.path.exists(settings.path(key)):
                print("note: put the key in %s (chmod 600) before using it" % settings.path(key))
        brains[name] = entry
        settings.save(data)
        print("added %s: %s" % (name, describe(name, entry)))
    elif cmd == "remove" and len(args) == 2:
        if args[1] == "local":
            print("the local brain stays (it's what she falls back on)")
            return
        brains.pop(args[1], None)
        if data["brain"] == args[1]:
            data["brain"] = "local"
        settings.save(data)
        print("removed %s" % args[1])
    elif cmd == "test":
        test(args[1] if len(args) > 1 else None)
    elif cmd == "lan":
        print(SETUP_LAN)
    else:
        print(__doc__)


def set_cli(args):
    """delilah set name|personality|voice|private VALUE"""
    if len(args) < 2:
        print(__doc__)
        return
    what, value = args[0], " ".join(args[1:])
    if what == "name":
        value = " ".join(w[:1].upper() + w[1:].lower() for w in value.split())
        settings.change(name=value)
        open(settings.path("name-test"), "w").close()
        print("name is now %s; restarting so the wake word follows" % value)
        restart()
    elif what == "personality":
        import persona
        if value not in persona.PERSONALITIES:
            print("presets: %s" % ", ".join(persona.PERSONALITIES))
            return
        settings.change(personality=value)
        print("personality: %s" % value)
    elif what == "voice":
        settings.change(voice=value)
        print("voice: %s (from the next thing she says)" % value)
    elif what == "private":
        on = value in ("on", "true", "yes")
        changes = {"private": on}
        if on and settings.brain().get("kind") != "ollama":
            changes["brain"] = "local"
        settings.change(**changes)
        print("private mode %s" % ("ON" if on else "off"))
    else:
        print(__doc__)
