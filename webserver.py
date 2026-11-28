"""Delilah's own HTTPS server: the phone app (talk), the settings page, and
phone pairing. docs/SERVER-API.md is the spec; this file follows it.

It runs inside the `delilah run` process (start(ears)), so a phone uses the
same loaded Whisper as the microphone does. Standard library only.

    settings.json  "web": {"port": 8379, "listen": ["127.0.0.1"], "lan": false}

Who may use it:
  - a browser on this PC (peer 127.0.0.1, and the connection must belong to
    this same user: checked in /proc/net/tcp), or
  - a paired device: "Authorization: Bearer <token>", or the "delilah" cookie
    that a one-time /login?once=... link (POST /api/login-link) sets for the
    app's "Open settings" button.
Everything else gets 401 and a short page saying how to pair.

Talking: what a phone says is read by her ears here, then handled in a
conversation of that device's own, in this process (Chats: a text session,
session.py, per device; chat.take() runs commands.handle() in it). What
she would say comes back as lines (and phone instructions) in the reply:
nothing is said or shown on the PC, and the phone's thread of talk, and any
yes/no she is waiting on, is not the PC's. A device's session is dropped
after IDLE_STOP of silence. Her answer is voiced here (voice.chunks, the
Kokoro model this process already has) and sent back as a WAV.
("web": {"chat_workers": true} goes back to the old way, one chat.py
process per device: Workers.)

The CLI (`delilah pair`, `delilah devices`, `delilah web`) talks to the
running service over a unix socket only this user can open; pending pairing
codes live only in the service's memory.
"""

import base64
import collections
import fcntl
import hashlib
import hmac
import html
import io
import ipaddress
import json
import os
import re
import secrets
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import settings

VERSION = "1.0"
HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "web")
DIR = settings.path("web")
CERT = os.path.join(DIR, "cert.pem")
KEY = os.path.join(DIR, "key.pem")
NAMES = os.path.join(DIR, "cert-names.json")    # the addresses the certificate covers
DEVICES = os.path.join(DIR, "devices.json")
LOCKFILE = os.path.join(DIR, ".lock")
CTL_SOCK = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "delilah-web.sock")

DEFAULT_PORT = 8379
JSON_MAX = 24 * 1024
TALK_MAX = 16000 * 2 * 30            # 30 s of 16 kHz mono 16-bit audio = 960,000 bytes
CODE_LIFE = 300                      # a pairing code works for 5 minutes...
CODE_TRIES = 5                       # ...and allows this many wrong tries
RATE_POST = 30                       # requests a minute per device (POSTs: talk, say, do)
RATE_GET = 120                       # GETs a minute per device (the page polls its state)
RATE_STRANGER = 20                   # unauthorised requests a minute per address
RATE_PAIR = 10                       # pairing attempts a minute per address
MAX_CONN = 32                        # connections handled at once
IDLE_STOP = 20 * 60                  # a device's conversation is dropped after this much quiet
ANSWER_WAIT = 150                    # seconds a looked-up answer may take
TAILSCALE = ipaddress.ip_network("100.64.0.0/10")
VIRTUAL = ("docker", "br-", "veth", "virbr", "lxc", "lxd", "podman", "cni", "vboxnet", "vmnet")

STATIC = {"/": ("index.html", "text/html; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/style.css": ("style.css", "text/css; charset=utf-8"),
          "/tower.json": ("tower.json", "application/json")}       # scripts/make-tower-frames.py
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "media-src 'self' data: blob:; connect-src 'self'; base-uri 'none'; "
       "form-action 'self'; frame-ancestors 'none'")
# the HUD's fallback colours (hud.py FALLBACK), the page's defaults too
COLOURS = {"bg": "#080b0f", "surface1": "#1a222b", "surface2": "#2a3038",
           "text": "#cfe3e8", "subtext0": "#9fb6be", "overlay0": "#6b8590",
           "cyan": "#00ffff", "magenta": "#ff2bd6", "yellow": "#f7d25c",
           "green": "#3df5a0", "red": "#ff4d6d", "violet": "#9a6bff"}


def log(msg):
    print("web: " + msg, flush=True)


# ---- settings ----

def conf():
    """{"port", "listen", "lan"} with defaults; 127.0.0.1 always listed."""
    got = settings.load().get("web")
    got = got if isinstance(got, dict) else {}
    port = got.get("port", DEFAULT_PORT)
    if not isinstance(port, int) or not 1024 <= port <= 65535:
        port = DEFAULT_PORT
    listen = ["127.0.0.1"]
    for a in got.get("listen") or []:
        try:
            a = str(ipaddress.ip_address(str(a).strip()))
        except ValueError:
            continue
        if a not in listen:
            listen.append(a)
    return {"port": port, "listen": listen, "lan": bool(got.get("lan"))}


def add_listen(addr):
    data = json.loads(json.dumps(settings.load()))
    web = data.get("web") if isinstance(data.get("web"), dict) else {}
    web.setdefault("port", DEFAULT_PORT)
    listen = [a for a in web.get("listen") or ["127.0.0.1"]]
    if addr not in listen:
        listen.append(addr)
    web["listen"] = listen
    data["web"] = web
    settings.save(data)


def local_addresses():
    """This PC's addresses a phone could reach: [(address, interface, kind)],
    Tailscale first, then private LAN ranges."""
    try:
        out = json.loads(subprocess.run(["ip", "-j", "-4", "addr", "show"], capture_output=True,
                                        text=True, timeout=5).stdout or "[]")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        out = []
    found = []
    for iface in out:
        if str(iface.get("ifname", "")).startswith(VIRTUAL):
            continue                            # containers and VMs: not a phone's way in
        for a in iface.get("addr_info") or []:
            try:
                ip = ipaddress.ip_address(a.get("local", ""))
            except ValueError:
                continue
            if ip in TAILSCALE:
                found.append((str(ip), iface.get("ifname", ""), "tailscale"))
            elif ip.is_private and not ip.is_loopback and not ip.is_link_local:
                found.append((str(ip), iface.get("ifname", ""), "lan"))
    found.sort(key=lambda f: f[2] != "tailscale")
    return found


def addresses(c=None):
    """Every address to listen on: listen, plus the LAN ones when "lan"."""
    c = c or conf()
    out = list(c["listen"])
    if c["lan"]:
        out += [a for a, _, kind in local_addresses() if kind == "lan" and a not in out]
    return out


def magic_dns():
    """This machine's Tailscale MagicDNS name ("pc.tailnet.ts.net"), or ""."""
    try:
        out = subprocess.run(["tailscale", "status", "--json"], capture_output=True,
                             text=True, timeout=5).stdout
        name = str((json.loads(out or "{}").get("Self") or {}).get("DNSName") or "").rstrip(".")
    except (OSError, ValueError, AttributeError, subprocess.TimeoutExpired):
        return ""
    return name.lower() if re.fullmatch(r"[A-Za-z0-9.-]{1,253}", name) else ""


def url_for(addr, port):
    host = "[%s]" % addr if ":" in addr else addr
    return "https://%s:%d" % (host, port)


# ---- the certificate ----

def _private_dir():
    os.makedirs(DIR, mode=0o700, exist_ok=True)
    os.chmod(DIR, 0o700)


def fingerprint():
    """SHA-256 of the DER certificate, lowercase hex, no colons ("" if none)."""
    try:
        der = ssl.PEM_cert_to_DER_cert(open(CERT).read())
    except (OSError, ValueError):
        return ""
    return hashlib.sha256(der).hexdigest()


def short_fp(fp):
    return " ".join(fp[i:i + 4] for i in range(0, 16, 4))


def _is_ip(a):
    try:
        ipaddress.ip_address(a)
        return True
    except ValueError:
        return False


def ensure_cert(names):
    """Make the certificate if it's missing or doesn't cover every address in
    names. Returns True when it was (re)made. The key is kept across remakes."""
    _private_dir()
    try:
        have = set(json.load(open(NAMES)))
    except (OSError, ValueError, TypeError):
        have = set()
    if os.path.exists(CERT) and os.path.exists(KEY) and set(names) <= have:
        return False
    had = os.path.exists(CERT)
    names = sorted(set(names) | {"127.0.0.1"}, key=lambda a: (a != "127.0.0.1", a))
    san = ",".join(["DNS:localhost"] + [("IP:" if _is_ip(a) else "DNS:") + a for a in names])
    key_args = (["-key", KEY] if os.path.exists(KEY) else
                ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-noenc"])
    tmp_key, tmp_cert = KEY + ".new", CERT + ".new"
    cmd = ["openssl", "req", "-x509", "-new", *key_args, "-sha256", "-days", "3650",
           "-subj", "/CN=Delilah", "-addext", "subjectAltName=" + san,
           "-addext", "basicConstraints=critical,CA:FALSE",
           "-addext", "keyUsage=critical,digitalSignature",
           "-addext", "extendedKeyUsage=serverAuth", "-out", tmp_cert]
    if not os.path.exists(KEY):
        cmd += ["-keyout", tmp_key]
    old = os.umask(0o077)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    finally:
        os.umask(old)
    if r.returncode != 0:
        raise RuntimeError("openssl failed: " + (r.stderr.strip().splitlines() or ["?"])[-1])
    if os.path.exists(tmp_key):
        os.chmod(tmp_key, 0o600)
        os.replace(tmp_key, KEY)
    os.chmod(KEY, 0o600)
    os.replace(tmp_cert, CERT)
    with open(NAMES + ".tmp", "w") as f:
        json.dump(names, f)
    os.replace(NAMES + ".tmp", NAMES)
    log("made a %scertificate for %s (fingerprint %s)%s"
        % ("new " if had else "", ", ".join(names), short_fp(fingerprint()),
           ": phones paired before it must pair again" if had else ""))
    return True


# ---- paired devices (devices.json, tokens stored as SHA-256) ----

class Locked:
    """An exclusive lock shared with the CLI, for read-modify-write of devices.json."""
    def __enter__(self):
        _private_dir()
        self.fd = os.open(LOCKFILE, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *a):
        fcntl.flock(self.fd, fcntl.LOCK_UN)
        os.close(self.fd)


def load_devices():
    try:
        got = json.load(open(DEVICES))
        devs = got.get("devices", [])
        return [d for d in devs if isinstance(d, dict) and d.get("id") and d.get("hash")]
    except (OSError, ValueError, AttributeError):
        return []


def save_devices(devs):
    _private_dir()
    tmp = DEVICES + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"devices": devs}, f, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, DEVICES)


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def add_device(name):
    token = secrets.token_urlsafe(32)               # 43 url-safe characters
    with Locked():
        devs = load_devices()
        ids = {d["id"] for d in devs}
        while True:
            did = "d_" + secrets.token_hex(2)
            if did not in ids:
                break
        now = int(time.time())
        devs.append({"id": did, "name": name, "hash": token_hash(token),
                     "created": now, "last_used": now})
        save_devices(devs)
    return did, token


def new_cookie(did):
    """A fresh settings-page cookie for a device (replaces its last one)."""
    secret = secrets.token_urlsafe(32)
    with Locked():
        devs = load_devices()
        for d in devs:
            if d["id"] == did:
                d["cookie"] = token_hash(secret)
                save_devices(devs)
                return secret
    return None


def forget_device(did):
    with Locked():
        devs = load_devices()
        left = [d for d in devs if d["id"] != did]
        if len(left) == len(devs):
            return False
        save_devices(left)
    return True


def public_devices():  # (never the hashes)
    return [{"id": d["id"], "name": d.get("name", ""), "created": d.get("created", 0),
             "last_used": d.get("last_used", 0)} for d in load_devices()]


class Devices:
    """The server's view of devices.json: re-read when it changes (so a
    `delilah devices forget` works at once), last-used written at most once
    a minute per device."""
    def __init__(self):
        self.lock = threading.Lock()
        self.mtime = None
        self.devs = []
        self.touched = {}

    def _fresh(self):
        try:
            mtime = os.stat(DEVICES).st_mtime_ns
        except OSError:
            mtime = 0
        if mtime != self.mtime:
            self.devs, self.mtime = load_devices(), mtime

    def check(self, token, field="hash"):
        """The device a token (field "hash") or page cookie (field "cookie")
        belongs to ({"id", "name"}), or None."""
        if not token or len(token) > 200:
            return None
        h = token_hash(token)
        with self.lock:
            self._fresh()
            found = None
            for d in self.devs:                     # compare with all of them, constant time
                if hmac.compare_digest(str(d.get(field) or ""), h):
                    found = d
        if found is None:
            return None
        now = time.time()
        if now - self.touched.get(found["id"], 0) > 60:
            self.touched[found["id"]] = now
            threading.Thread(target=self._touch, args=(found["id"],), daemon=True).start()
        return {"id": found["id"], "name": found.get("name", "")}

    def _touch(self, did):
        try:
            with Locked():
                devs = load_devices()
                for d in devs:
                    if d["id"] == did:
                        d["last_used"] = int(time.time())
                save_devices(devs)
        except OSError as e:
            log("couldn't note a device's last use: %r" % e)


# ---- pairing codes (in memory only) ----

class OneTime:
    """Single-use login links for the app's "Open settings" (60 s each)."""
    LIFE = 60

    def __init__(self):
        self.lock = threading.Lock()
        self.links = {}                             # once -> (device id, until)

    def make(self, did):
        once = secrets.token_urlsafe(24)
        with self.lock:
            now = time.time()
            self.links = {k: v for k, v in self.links.items() if v[1] > now}
            if len(self.links) > 50:
                self.links.clear()
            self.links[once] = (did, now + self.LIFE)
        return once

    def take(self, once):
        """The device id once, or None. Looked up by hash-free dict key, then
        compared in constant time."""
        with self.lock:
            hit = None
            for k in list(self.links):
                if hmac.compare_digest(k.encode(), str(once or "").encode()):
                    hit = k
            if hit is None:
                return None
            did, until = self.links.pop(hit)
        return did if time.time() <= until else None


class Pairing:
    def __init__(self):
        self.lock = threading.Lock()
        self.pending = None                         # {"code", "until", "tries"}

    def start(self):
        code = "%06d" % secrets.randbelow(10 ** 6)
        with self.lock:
            self.pending = {"code": code, "until": time.time() + CODE_LIFE, "tries": 0}
        return code, CODE_LIFE

    def take(self, code):
        """True once for the right code within its life; every wrong try
        counts, and after CODE_TRIES the code is gone."""
        code = str(code or "").strip()
        with self.lock:
            p = self.pending
            if p is None or time.time() > p["until"]:
                self.pending = None
                return False
            if hmac.compare_digest(code.encode(), p["code"].encode()) and re.fullmatch(r"\d{6}", code):
                self.pending = None
                return True
            p["tries"] += 1
            if p["tries"] >= CODE_TRIES:
                self.pending = None
            return False


# ---- rate limits ----

class Rate:
    def __init__(self):
        self.lock = threading.Lock()
        self.hits = collections.defaultdict(collections.deque)

    def ok(self, key, most, per=60.0):
        now = time.monotonic()
        with self.lock:
            q = self.hits[key]
            while q and now - q[0] > per:
                q.popleft()
            if len(q) >= most:
                return False
            q.append(now)
            if len(self.hits) > 2000:               # forget idle keys
                for k in [k for k, v in self.hits.items() if not v or now - v[-1] > per]:
                    del self.hits[k]
            return True


# ---- one conversation per device, in this process ----

class Chats:
    """A text session per device key (session.text via chat.new_session).
    ask() answers one request in it, in a thread of its own so a stuck
    answer can be given up on: that session is dropped (the next request
    starts a fresh one, as a restarted chat.py worker did) and the old one
    finishes by itself."""

    def __init__(self):
        self.lock = threading.Lock()
        self.all = {}                       # key -> session
        threading.Thread(target=self._reap, daemon=True).start()

    def get(self, key):
        import chat
        with self.lock:
            s = self.all.get(key)
            if s is None:
                s = self.all[key] = chat.new_session("web:" + key)
                s.used, s.busy = time.monotonic(), 0
            return s

    def ask(self, key, req):
        import chat
        s = self.get(key)
        s.used = time.monotonic()
        got = []

        def run():
            s.busy += 1
            try:
                got.append(chat.ask(s, req))
            except Exception as e:          # a bug shouldn't end in silence
                log("chat failed: %r" % e)
                got.append({"error": "Something went wrong on the PC."})
            finally:
                s.busy -= 1
        t = threading.Thread(target=run, daemon=True)
        t.start()
        t.join(ANSWER_WAIT)
        s.used = time.monotonic()
        if not got:
            log("an answer for %s took too long: its conversation was dropped" % key)
            with self.lock:
                if self.all.get(key) is s:
                    del self.all[key]
            return {"error": "That took too long; she was restarted. Try again."}
        return got[0]

    def drop(self, key):
        with self.lock:
            self.all.pop(key, None)

    def _reap(self):
        while True:
            time.sleep(60)
            with self.lock:
                for k in [k for k, s in self.all.items()
                          if time.monotonic() - s.used > IDLE_STOP and not s.busy]:
                    del self.all[k]


# ---- the old way: one chat.py worker process per device ("chat_workers") ----

class Worker:
    def __init__(self, key):
        self.key = key
        self.proc = None
        self.lock = threading.Lock()
        self.used = time.monotonic()

    def ask(self, req):
        """One request to chat.py -> its JSON answer, or {"error": ...}."""
        with self.lock:
            self.used = time.monotonic()
            if self.proc is None or self.proc.poll() is not None:
                try:
                    self.proc = subprocess.Popen(
                        [sys.executable, "-u", os.path.join(HERE, "chat.py")], cwd=HERE,
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                        start_new_session=True)
                except OSError as e:
                    log("couldn't start chat.py: %r" % e)
                    return {"error": "Something went wrong on the PC."}
            proc, got = self.proc, []
            try:
                proc.stdin.write(json.dumps(req) + "\n")
                proc.stdin.flush()
            except OSError:
                proc.kill()
                return {"error": "She stopped for a moment. Say it again."}
            reader = threading.Thread(target=lambda: got.append(proc.stdout.readline()), daemon=True)
            reader.start()
            reader.join(ANSWER_WAIT)
            self.used = time.monotonic()
            if not got or not got[0]:
                proc.kill()
                return {"error": "That took too long; she was restarted. Try again."
                        if reader.is_alive() else "She stopped for a moment. Say it again."}
            try:
                return json.loads(got[0])
            except ValueError:
                return {"error": "The answer didn't come through."}

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None


class Workers:
    def __init__(self):
        self.lock = threading.Lock()
        self.all = {}
        threading.Thread(target=self._reap, daemon=True).start()

    def ask(self, key, req):
        return self.get(key).ask(req)

    def get(self, key):
        with self.lock:
            w = self.all.get(key)
            if w is None:
                w = self.all[key] = Worker(key)
            return w

    def drop(self, key):
        with self.lock:
            w = self.all.pop(key, None)
        if w:
            w.stop()

    def _reap(self):
        while True:
            time.sleep(60)
            with self.lock:
                old = [k for k, w in self.all.items()
                       if time.monotonic() - w.used > IDLE_STOP and not w.lock.locked()]
                gone = [self.all.pop(k) for k in old]
            for w in gone:
                w.stop()


# ---- her voice as a WAV ----

def tts(text):
    import persona
    import voice
    persona.refresh()
    pcm, rate = b"", 24000
    try:
        for rate, audio in voice.chunks(text[:1500]):
            pcm += audio
    except Exception as e:
        log("voice failed: %r" % e)
        return ""
    if not pcm:
        return ""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return base64.b64encode(buf.getvalue()).decode()


# ---- the theme ----

def colours():
    """The HUD's theme file ("hud": {"colors": PATH}) if set, else the defaults."""
    out = dict(COLOURS)
    path = (settings.load().get("hud") or {}).get("colors") or ""
    if path:
        try:
            text = open(os.path.expanduser(path)).read(200_000)
            for k, v in re.findall(r"@define-color\s+([a-z][a-z0-9_]{0,23})\s+(#[0-9a-fA-F]{6})\s*;", text):
                out[k] = v
        except OSError:
            pass
    return out


# ---- is a 127.0.0.1 connection this same user's? ----

def at_pc():
    """Is someone talking to her at the PC? (the phone skips announcing texts
    then: the PC already does). Seconds since the voice conversation last
    moved; at_pc = within 10 minutes."""
    try:
        import commands
        at = commands.VOICE.convo_at
    except Exception:
        at = 0
    if not at:
        return {"at_pc": False, "last_spoken_ago": None}
    ago = max(0, int(time.monotonic() - at))
    return {"at_pc": ago < 600, "last_spoken_ago": ago}


def conf_web():
    return settings.load().get("web") or {}


def profile():
    """Name, personality (its brief), USER.md and notes, for a paired phone."""
    import persona
    data = settings.load()
    preset = persona.PERSONALITIES.get(data.get("personality"), persona.PERSONALITIES["warm"])
    try:
        user = open(settings.path("USER.md"), encoding="utf-8").read()[:6000]
    except OSError:
        user = ""
    try:
        notes = [n.get("text", "") for n in json.load(open(settings.path("notes.json"), encoding="utf-8"))][-60:]
    except (OSError, ValueError, AttributeError):
        notes = []
    return {"name": settings.name(), "personality": data.get("personality", "warm"),
            "style": preset["brief"].format(name=settings.name()), "user": user, "notes": notes}


def brain_key():
    """The default brain's address, model and key for the phone's own brain,
    only when settings "web": {"share_brain_key": true}. A string = why not.
    Only https, OpenAI-compatible brains with a key; never a local one."""
    if not conf_web().get("share_brain_key"):
        return "Your PC doesn't share its brain key (settings web.share_brain_key)."
    import llm
    try:
        b = llm.role_brain("default")
    except Exception:
        b = settings.brain()
    if b.get("kind") != "openai":
        for name, conf in (settings.load().get("brains") or {}).items():
            if conf.get("kind") == "openai":
                b = {"name": name, **conf}
                break
    key = settings.key(b) if b.get("kind") == "openai" else ""
    url = str(b.get("url") or "")
    if not key or not url.startswith("https://"):
        return "There's no cloud brain with a key to share."
    return {"url": url.rstrip("/"), "model": b.get("model", ""), "key": key}


def same_user(peer_port, server_port):
    """Look the connection up in /proc/net/tcp: the client end
    (127.0.0.1:peer_port -> 127.0.0.1:server_port) must be owned by our uid,
    so other accounts on this PC can't use the page."""
    want_local = "0100007F:%04X" % peer_port
    want_remote = "0100007F:%04X" % server_port
    try:
        with open("/proc/net/tcp") as f:
            next(f)
            for line in f:
                p = line.split()
                if p[1] == want_local and p[2] == want_remote:
                    return int(p[7]) == os.getuid()
    except (OSError, StopIteration, IndexError, ValueError):
        return False
    return False


# ---- the HTTP side ----

DENIED_PAGE = """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Not paired</title><body style="background:#080b0f;color:#cfe3e8;font:16px/1.5 system-ui,sans-serif;max-width:34em;margin:12vh auto;padding:0 16px">
<h1 style="color:#00ffff;font-weight:400">Pair this phone first</h1>
<p>On the PC, run <code>delilah pair</code>, then in the Delilah app open
Settings &gt; Pair with your PC and enter the address and code it shows.
After that, the app's "Open settings" button opens this page.</p>
<p>On the PC itself, open <code>%s</code>.</p></body></html>"""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Delilah"
    sys_version = ""
    timeout = 30

    def log_message(self, *a):             # (the default would log the query string: a token)
        pass

    # -- replies --
    def send(self, code, body=b"", ctype="application/json", extra=()):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        if code >= 400 and code != 401:
            log("%s %s %s -> %d" % (self.who_label(), self.command, self.path.split("?")[0][:60], code))
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Permissions-Policy", "microphone=(self), camera=(), geolocation=()")
        self.send_header("Strict-Transport-Security", "max-age=31536000")
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def who_label(self):
        d = getattr(self, "device", None)
        return d["id"] if d else ("local" if getattr(self, "local", False) else self.client_address[0])

    def denied(self, api):
        if not self.server.app.rate.ok("x:" + self.client_address[0], RATE_STRANGER):
            return self.send(429, {"error": "Too many tries. Wait a minute."})
        if api:
            return self.send(401, {"error": "This phone isn't paired (or was forgotten). Pair it again."})
        return self.send(401, DENIED_PAGE % html.escape(url_for("127.0.0.1", self.server.port)),
                         "text/html; charset=utf-8")

    # -- who is this --
    def identify(self):
        """Sets self.local / self.device / self.via. True when allowed."""
        self.local, self.device, self.via = False, None, None
        auth = self.headers.get("Authorization", "")
        if auth[:7].lower() == "bearer ":
            self.device = self.server.app.devices.check(auth[7:].strip())
            self.via = "bearer"
            return self.device is not None
        cookie = self.cookie("delilah")
        if cookie:
            self.device = self.server.app.devices.check(cookie, "cookie")
            if self.device:
                self.via = "cookie"
                return True
        if (self.client_address[0] == "127.0.0.1"
                and same_user(self.client_address[1], self.server.port)):
            self.local, self.via = True, "local"
            return True
        return False

    def cookie(self, name):
        for part in self.headers.get("Cookie", "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == name:
                return v
        return ""

    def host_ok(self):
        """Host must be one of the addresses served (DNS-rebinding guard)."""
        return self.headers.get("Host", "") in self.server.app.hosts

    def origin_ok(self):
        origin = self.headers.get("Origin")
        if origin is None:
            # a browser always sends Origin on a POST; the app (bearer) and
            # this user's own local tools needn't
            return self.via in ("bearer", "local")
        return origin == "https://" + self.headers.get("Host", "")

    def limited(self, most):
        key = self.device["id"] if self.device else "local"
        if self.server.app.rate.ok(key + self.command, most):
            return False
        self.send(429, {"error": "Slow down a little: too many requests this minute."})
        return True

    def body(self, most):
        if self.headers.get("Transfer-Encoding"):
            self.send(411, {"error": "Send a Content-Length."})
            return None
        try:
            n = int(self.headers.get("Content-Length", ""))
        except ValueError:
            n = -1
        if not 0 < n <= most:
            if most < n <= 2 * TALK_MAX:            # read it away, so the client sees the answer
                left = n
                while left > 0:
                    piece = self.rfile.read(min(65536, left))
                    if not piece:
                        break
                    left -= len(piece)
            self.send(413 if n > most else 400,
                      {"error": "That was too long (30 seconds at most)." if most == TALK_MAX and n > most
                       else "That's too big." if n > most else "Nothing was sent."})
            self.close_connection = True
            return None
        data = self.rfile.read(n)
        if len(data) != n:
            self.close_connection = True
            return None
        return data

    def json_body(self):
        if "application/json" not in self.headers.get("Content-Type", ""):
            self.send(415, {"error": "Send JSON."})
            return None
        data = self.body(JSON_MAX)
        if data is None:
            return None
        try:
            req = json.loads(data)
        except ValueError:
            req = None
        if not isinstance(req, dict):
            self.send(400, {"error": "Bad request."})
            return None
        return req

    # -- GET --
    def do_GET(self):
        if not self.host_ok():
            return self.send(421, {"error": "Wrong host."})
        path, _, query = self.path.partition("?")
        if path == "/login":
            return self.login(query)
        api = path.startswith("/api/")
        if not self.identify():
            return self.denied(api)
        if self.limited(RATE_GET):
            return
        if path in STATIC:
            name, ctype = STATIC[path]          # a fixed list: nothing from the path reaches the disk
            try:
                with open(os.path.join(WEB, name), "rb") as f:
                    body = f.read()
            except OSError:
                return self.send(404, {"error": "The page isn't installed."})
            return self.send(200, body, ctype)
        if path == "/api/hello":
            b = settings.brain()
            return self.send(200, {"name": settings.name(), "version": VERSION,
                                   "brain": b["name"], "private": bool(settings.load().get("private")),
                                   "personality": settings.load().get("personality", "warm"),
                                   "share_brain_key": bool(conf_web().get("share_brain_key")),
                                   **at_pc()})
        if path == "/api/profile":
            # What a paired phone may copy, read-only (architecture decision 5):
            # her name and personality, the user's profile (USER.md) and notes.
            # History stays on each device.
            return self.send(200, profile())
        if path == "/api/state":
            import webapi
            st = webapi.state()
            st["colours"] = colours()
            st["phones"] = public_devices()
            st["web"] = self.server.app.info()
            st["me"] = {"local": self.local, "device": self.device and self.device["id"]}
            return self.send(200, st)
        return self.send(404, {"error": "Not found."})

    def login(self, query):
        """GET /login?once=...: a one-time link from POST /api/login-link
        becomes the page's cookie (its own secret, not the app's token)."""
        once = urllib.parse.parse_qs(query).get("once", [""])[0]
        if not self.server.app.rate.ok("x:" + self.client_address[0], RATE_STRANGER):
            return self.send(429, {"error": "Too many tries. Wait a minute."})
        did = self.server.app.once.take(once) if once else None
        secret = new_cookie(did) if did else None
        if not secret:
            return self.send(401, DENIED_PAGE % html.escape(url_for("127.0.0.1", self.server.port)),
                             "text/html; charset=utf-8")
        return self.send(303, b"", "text/plain", extra=(
            ("Location", "/"),
            ("Set-Cookie", "delilah=%s; Path=/; Max-Age=31536000; HttpOnly; Secure; SameSite=Strict"
             % secret)))

    # -- POST --
    def do_POST(self):
        if not self.host_ok():
            return self.send(421, {"error": "Wrong host."})
        path = self.path.split("?", 1)[0]
        if path == "/api/pair":
            origin = self.headers.get("Origin")
            if origin is not None and origin != "https://" + self.headers.get("Host", ""):
                return self.send(403, {"error": "Wrong origin."})
            return self.pair()
        if not self.identify():
            return self.denied(True)
        if not self.origin_ok():
            return self.send(403, {"error": "Wrong origin."})
        if self.limited(RATE_POST):
            return
        if path == "/api/talk":
            return self.talk()
        if path == "/api/brain-key":
            if self.via != "bearer":                # the app itself, with its token
                return self.send(403, {"error": "Only the app can do that."})
            if not self.server.app.rate.ok("k:" + self.device["id"], RATE_PAIR):
                return self.send(429, {"error": "Slow down a little: too many requests this minute."})
            got = brain_key()
            if isinstance(got, str):
                return self.send(403, {"error": got})
            log("brain key sent to %s" % self.device.get("name", self.device["id"]))
            return self.send(200, got)
        if path in ("/api/forget", "/api/login-link"):
            if self.via != "bearer":                # the app itself, with its token
                return self.send(403, {"error": "Only the app can do that."})
            if path == "/api/login-link":
                return self.send(200, {"url": "/login?once=" + self.server.app.once.make(self.device["id"])})
            forget_device(self.device["id"])
            self.server.app.workers.drop(self.device["id"])
            log("%s forgot this PC" % self.device["id"])
            return self.send(200, {"ok": True})
        if path == "/api/say":
            req = self.json_body()
            if req is None:
                return
            text = str(req.get("text", "")).strip()[:2000]
            if not text:
                return self.send(400, {"error": "Nothing to say."})
            return self.send(200, self.answer(text, voice_too=bool(req.get("voice"))))
        if path == "/api/do":
            req = self.json_body()
            if req is None:
                return
            return self.do(req)
        return self.send(404, {"error": "Not found."})

    def pair(self):
        app = self.server.app
        if not app.rate.ok("p:" + self.client_address[0], RATE_PAIR):
            return self.send(429, {"error": "Too many tries. Wait a minute."})
        req = self.json_body()
        if req is None:
            return
        if not app.pairing.take(req.get("code")):
            return self.send(403, {"error": "That code is wrong or has expired. Run delilah pair again."})
        name = re.sub(r"[^\w .'()+-]", "", str(req.get("name") or ""), flags=re.UNICODE).strip()[:40] or "Phone"
        did, token = add_device(name)
        log("paired %s (%s)" % (did, name))
        return self.send(200, {"token": token, "name": settings.name(), "device_id": did})

    def phone_header(self):
        return "phone" if self.headers.get("X-Delilah-Device", "") == "phone" else None

    def answer(self, text, voice_too=False):
        key = self.device["id"] if self.device else "local"
        req = {"text": text}
        if self.phone_header():
            req["device"] = "phone"
        out = self.server.app.workers.ask(key, req)
        res = {"lines": out.get("lines") or []}
        if out.get("phone"):
            res["phone"] = out["phone"]
        res["listen"] = bool(out.get("listen"))     # she waits on an answer: the app listens again
        if out.get("error"):
            res["error"] = out["error"]
        if voice_too:
            said = " ".join(l.get("text", "") for l in res["lines"] if isinstance(l, dict) and l.get("text"))
            if said:
                res["wav"] = tts(said)
        return res

    def talk(self):
        if not self.headers.get("Content-Type", "").startswith("application/octet-stream"):
            return self.send(415, {"error": "Send 16 kHz 16-bit audio."})
        app = self.server.app
        if app.ears is None:
            return self.send(503, {"heard": "", "lines": [], "error": "Her ears aren't loaded yet. Try again in a moment."})
        data = self.body(TALK_MAX)
        if data is None:
            return
        import numpy as np
        audio = np.frombuffer(data[:len(data) // 2 * 2], dtype="<i2").astype(np.float32) / 32768
        t = time.monotonic()
        with app.hearing:                       # Whisper: one phone at a time
            try:
                heard = app.ears.hear(audio)
            except Exception as e:
                log("ears failed: %r" % e)
                heard = ""
        print("heard %r (%.1fs of audio, %.1fs to read, from %s)"
              % (heard, len(audio) / 16000, time.monotonic() - t, self.who_label()), flush=True)
        if not heard:
            return self.send(200, {"heard": "", "lines": [],
                                   "error": "I didn't catch that. Hold the button while you talk."})
        res = self.answer(heard, voice_too=True)
        res["heard"] = heard
        return self.send(200, res)

    def do(self, req):
        app = self.server.app
        a = req.get("action")
        if a == "pair":
            if not self.local:
                return self.send(403, {"error": "Pairing can only be started on the PC itself."})
            return self.send(200, app.start_pairing())
        if a == "forget_device":
            did = str(req.get("id", ""))
            if not forget_device(did):
                return self.send(400, {"error": "No such phone."})
            app.workers.drop(did)
            log("forgot %s" % did)
            return self.send(200, {"msg": "Forgotten. That phone has to pair again to use her."})
        import webapi
        try:
            out = webapi.act(req)
        except webapi.Bad as e:
            return self.send(400, {"error": str(e)})
        return self.send(200, out)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 16

    def __init__(self, addr, port, app):
        self.address_family = socket.AF_INET6 if ":" in addr else socket.AF_INET
        self.app, self.port = app, port
        super().__init__((addr, port), Handler)

    def server_bind(self):
        # FREEBIND: a Tailscale address may not exist yet when she starts at login
        try:
            level = socket.IPPROTO_IPV6 if self.address_family == socket.AF_INET6 else socket.IPPROTO_IP
            self.socket.setsockopt(level, getattr(socket, "IP_FREEBIND", 15), 1)
        except OSError:
            pass
        super().server_bind()

    def process_request(self, request, client_address):
        if not self.app.slots.acquire(blocking=False):      # too many at once: drop it
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.app.slots.release()

    def finish_request(self, request, client_address):
        # the TLS handshake here, in the connection's own thread (a slow
        # client can't hold up the others)
        request.settimeout(15)
        try:
            tls = self.app.ctx.wrap_socket(request, server_side=True)
        except (ssl.SSLError, OSError):
            return
        try:
            self.RequestHandlerClass(tls, client_address, self)
        finally:
            try:
                tls.close()
            except OSError:
                pass

    def handle_error(self, request, client_address):
        e = sys.exc_info()[1]
        if not isinstance(e, (BrokenPipeError, ConnectionResetError, TimeoutError, ssl.SSLError)):
            log("error from %s: %r" % (client_address[0], e))


class App:
    """Everything the server keeps: listeners, devices, codes, workers."""
    def __init__(self, ears=None):
        self.ears = ears
        self.devices = Devices()
        self.pairing = Pairing()
        self.once = OneTime()
        self.rate = Rate()
        # the phones' conversations: in this process (Chats), or the old
        # chat.py processes if settings "web": {"chat_workers": true}
        self.workers = Workers() if conf_web().get("chat_workers") else Chats()
        self.hearing = threading.Lock()
        self.slots = threading.BoundedSemaphore(MAX_CONN)
        self.servers = {}                           # address -> Server
        self.errors = {}
        self.port = None
        self.hosts = set()
        self.ctx = None
        self.lock = threading.Lock()

    def reload(self):
        """(Re)bind to what settings say; remake the certificate if needed."""
        with self.lock:
            c = conf()
            want = addresses(c)
            dns = magic_dns() if any(ipaddress.ip_address(a) in TAILSCALE for a in want
                                     if ":" not in a) else ""
            remade = ensure_cert(want + ([dns] if dns else []))
            if remade or self.ctx is None:
                ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                ctx.minimum_version = ssl.TLSVersion.TLSv1_2
                ctx.load_cert_chain(CERT, KEY)
                self.ctx = ctx
            if c["port"] != self.port:
                for s in self.servers.values():
                    s.shutdown()
                    s.server_close()
                self.servers, self.port = {}, c["port"]
            for addr in [a for a in self.servers if a not in want]:
                s = self.servers.pop(addr)
                s.shutdown()
                s.server_close()
            self.errors = {}
            for addr in want:
                if addr in self.servers:
                    continue
                try:
                    s = Server(addr, c["port"], self)
                except OSError as e:
                    self.errors[addr] = e.strerror or str(e)
                    log("can't listen on %s: %s" % (url_for(addr, c["port"]), self.errors[addr]))
                    continue
                self.servers[addr] = s
                threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.5},
                                 daemon=True).start()
                log("listening on %s" % url_for(addr, c["port"]))
            hosts = set()
            for addr in want:
                h = "[%s]" % addr if ":" in addr else addr
                hosts |= {"%s:%d" % (h, c["port"])}
            hosts |= {"localhost:%d" % c["port"]}
            if dns:
                hosts |= {"%s:%d" % (dns, c["port"])}
            self.hosts = hosts

    def info(self):
        fp = fingerprint()
        return {"port": self.port, "addresses": [url_for(a, self.port) for a in self.servers],
                "errors": self.errors, "fingerprint": fp, "fingerprint_short": short_fp(fp)}

    def start_pairing(self):
        self.reload()
        code, life = self.pairing.start()
        fp = fingerprint()
        outside = [a for a in self.servers if a != "127.0.0.1"]
        url = url_for(outside[0] if outside else "127.0.0.1", self.port)
        link = "delilah://pair?u=%s&fp=%s&c=%s" % (urllib.parse.quote(url, safe=""), fp, code)
        return {"code": code, "life": life, "url": url, "fingerprint": fp,
                "fingerprint_short": short_fp(fp), "link": link, "reachable": bool(outside)}

    # -- the CLI's socket --
    def serve_control(self):
        try:
            os.unlink(CTL_SOCK)
        except OSError:
            pass
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)
        try:
            srv.bind(CTL_SOCK)
        except OSError as e:
            log("no control socket (%s): delilah pair won't work" % e)
            return
        finally:
            os.umask(old)
        srv.listen(4)

        def handle(conn):
            with conn:
                conn.settimeout(10)
                try:
                    uid = struct.unpack("3i", conn.getsockopt(
                        socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))[1]
                    if uid != os.getuid():
                        return
                    raw = b""
                    while b"\n" not in raw and len(raw) < 4096:
                        piece = conn.recv(4096)
                        if not piece:
                            break
                        raw += piece
                    op = json.loads(raw or b"{}").get("op")
                    if op == "pair":
                        out = self.start_pairing()
                    elif op == "status":
                        self.reload()
                        out = self.info()
                    elif op == "forget":
                        did = json.loads(raw).get("id", "")
                        self.workers.drop(did)
                        out = {"ok": True}
                    else:
                        out = {"error": "unknown op"}
                except Exception as e:          # (OSError, ValueError, RuntimeError...)
                    out = {"error": str(e)}
                try:
                    conn.sendall(json.dumps(out).encode() + b"\n")
                except OSError:
                    pass

        while True:
            conn, _ = srv.accept()
            threading.Thread(target=handle, args=(conn,), daemon=True).start()


APP = [None]


def start(ears=None):
    """Start the server in this process (threads). Returns the App."""
    app = App(ears)
    APP[0] = app
    try:
        app.reload()
    except (RuntimeError, OSError, ssl.SSLError) as e:
        log("not started: %s" % e)
    threading.Thread(target=app.serve_control, daemon=True).start()
    return app


# ---- the CLI ----

def ask_service(req, timeout=15):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as c:
            c.settimeout(timeout)
            c.connect(CTL_SOCK)
            c.sendall(json.dumps(req).encode() + b"\n")
            raw = b""
            while not raw.endswith(b"\n"):
                piece = c.recv(65536)
                if not piece:
                    break
                raw += piece
        return json.loads(raw)
    except (OSError, ValueError):
        return None


def _offer_address():
    """No phone-reachable address in settings: offer this PC's. True if one was added."""
    c = conf()
    if c["lan"] or len(c["listen"]) > 1:
        return True
    found = local_addresses()
    if not found:
        print("This PC has no Tailscale or LAN address a phone could reach.")
        return False
    print("A phone can't reach Delilah yet: she only listens on 127.0.0.1.")
    print("This PC's addresses:")
    for i, (a, iface, kind) in enumerate(found, 1):
        print("  %d. %-16s %s%s" % (i, a, iface, "  (Tailscale: works away from home)"
                                    if kind == "tailscale" else "  (home network)"))
    if not sys.stdin.isatty():
        print('Add one to settings.json: "web": {"listen": ["127.0.0.1", "%s"]}' % found[0][0])
        return False
    pick = input("Listen on which one? [1] ").strip() or "1"
    if not pick.isdigit() or not 1 <= int(pick) <= len(found):
        print("Nothing changed.")
        return False
    add_listen(found[int(pick) - 1][0])
    print("Added %s." % found[int(pick) - 1][0])
    return True


def kde_send(link, device=None):
    try:
        out = subprocess.run(["kdeconnect-cli", "--list-available", "--id-name-only"],
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return "KDE Connect isn't installed."
    phones = [l.split(" ", 1) for l in out.splitlines() if " " in l]
    if device:
        phones = [p for p in phones if p[1].strip().lower() == device.lower() or p[0] == device]
    if not phones:
        return "No reachable KDE Connect device%s." % (" named " + device if device else "")
    pid, name = phones[0]
    r = subprocess.run(["kdeconnect-cli", "-d", pid, "--share", link], capture_output=True,
                       text=True, timeout=20)
    return ("Sent the link to %s." % name.strip()) if r.returncode == 0 else \
        "KDE Connect couldn't send it: %s" % (r.stderr.strip() or "?")


def cli_pair(args):
    send = "--send" in args
    device = None
    if "--device" in args:
        i = args.index("--device")
        device = args[i + 1] if i + 1 < len(args) else None
        send = True
    if not _offer_address():
        return 1
    out = ask_service({"op": "pair"})
    if out is None:
        print("Delilah isn't running, and pairing codes live in the running service.\n"
              "Start it: systemctl --user start delilah")
        return 1
    if out.get("error"):
        print("The server couldn't start pairing: %s" % out["error"])
        return 1
    mins = out["life"] // 60
    print("Pair a phone with %s" % settings.name())
    print("1. In the Delilah app: Settings > Pair with your PC")
    print("2. Address: %s" % out["url"])
    print("   Code:    %s        (valid %d minutes, works once)" % (out["code"], mins))
    print("   Check:   %s        (the app shows this when you type the address)"
          % out["fingerprint_short"])
    print("            %s" % out["fingerprint"])
    print("Or open this link on the phone:")
    print("   %s" % out["link"])
    if not out.get("reachable"):
        print("(Only 127.0.0.1 is served: a phone can't reach that. Add an address to"
              ' "web": {"listen": [...]} in settings.json.)')
    try:
        made = os.stat(CERT).st_mtime
        stale = [d["name"] or d["id"] for d in public_devices() if d["created"] < made - 1]
        if stale:
            print("(The certificate changed after %s paired: pair %s again.)"
                  % (", ".join(stale), "it" if len(stale) == 1 else "them"))
    except OSError:
        pass
    if send:
        print(kde_send(out["link"], device))
    return 0


def _when(t):
    if not t:
        return "never"
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t))


def cli_devices(args):
    if args[:1] == ["forget"]:
        if len(args) < 2:
            print("delilah devices forget ID")
            return 2
        if not forget_device(args[1]):
            print("No paired device %s." % args[1])
            return 1
        ask_service({"op": "forget", "id": args[1]}, timeout=5)
        print("Forgot %s: it has to pair again to talk to her." % args[1])
        return 0
    devs = public_devices()
    if not devs:
        print("No paired phones. Pair one: delilah pair")
        return 0
    print("%-8s %-24s %-17s %s" % ("ID", "NAME", "PAIRED", "LAST USED"))
    for d in devs:
        print("%-8s %-24s %-17s %s" % (d["id"], d["name"][:24], _when(d["created"]), _when(d["last_used"])))
    return 0


def cli_web(args):
    c = conf()
    out = ask_service({"op": "status"}, timeout=8)
    if out is None:
        print("web server: not running (it runs inside `delilah run`: systemctl --user start delilah)")
        fp = fingerprint()
        for a in addresses(c):
            print("  would listen on %s" % url_for(a, c["port"]))
        if fp:
            print("fingerprint: %s\n             %s" % (short_fp(fp), fp))
        return 1
    print("web server: running")
    for a in out["addresses"]:
        print("  %s" % a)
    for a, err in (out.get("errors") or {}).items():
        print("  %s: NOT listening (%s)" % (url_for(a, out["port"]), err))
    print("settings page on this PC: %s" % url_for("127.0.0.1", out["port"]))
    print("fingerprint: %s\n             %s" % (out["fingerprint_short"], out["fingerprint"]))
    print("paired phones: %d (delilah devices)" % len(public_devices()))
    return 0


def check_line():
    """(ok, text) for `delilah check`."""
    out = ask_service({"op": "status"}, timeout=5)
    if out is None:
        return False, "web server (phone + settings page): not running"
    bad = out.get("errors") or {}
    return not bad, "web server: %s%s" % (", ".join(out["addresses"]) or "no address",
                                          "; not on " + ", ".join(bad) if bad else "")
