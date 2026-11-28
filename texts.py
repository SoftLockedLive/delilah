"""Texting for the user, through their phone (KDE Connect).

"text Sam to hop on the game": find Sam in the phone's contacts, read
what the user has sent them before, have the LOCAL brain write the message
the way the user texts them, and hand the draft back. commands.py reads it
out and sends it only after a clear yes. Nothing here sends by itself, and
the messages never go to a cloud AI: the draft is always written by the
"texts" brain (llm.chat(role="texts"): the local one unless settings
"roles" says otherwise), whichever brain is in use.

The phone side is the KDE Connect app. It must be allowed to share
Contacts and SMS (KDE Connect on the phone -> this PC -> plugin settings);
until then contacts() is empty and she says so.

Limits: this is the phone's SMS/MMS store. Chats that Google Messages
carries as RCS ("chat" messages) may not be in it, so the style sample can
be older than the real conversation, and what she sends goes out as a
normal text.

    python texts.py check            what the phone is sharing (counts only)
    python texts.py draft sam to hop on the game    the draft she would offer (sends nothing)
"""

import difflib
import glob
import json
import os
import quopri
import re
import select
import subprocess
import threading
import time
import urllib.request

import llm

SERVICE = "org.kde.kdeconnect"
CONV = "org.kde.kdeconnect.device.conversations"
VCARDS = os.path.expanduser("~/.local/share/kpeoplevcard")
NUM_CTX = 4096                               # commands.use_brain() keeps it in step
SAMPLES = 25                    # of the user's own texts shown to the model
SENT = 2                        # Android's message type for "sent by me"


class NoPhone(Exception):
    """The phone isn't reachable or isn't sharing what is needed."""


def _bus(*args, timeout=8):
    return subprocess.run(["busctl", "--user", "--json=short", *args],
                          capture_output=True, text=True, timeout=timeout)


def device():
    """Id of the paired phone that is reachable right now."""
    out = subprocess.run(["kdeconnect-cli", "-a", "--id-only"],
                         capture_output=True, text=True, timeout=8).stdout.split()
    if not out:
        raise NoPhone("I can't reach your phone right now.")
    return out[0]


def _path(dev):
    return "/modules/kdeconnect/devices/" + dev


# --- contacts ----------------------------------------------------------------

def digits(number):
    """The last ten digits: how two spellings of a number are compared."""
    return re.sub(r"\D", "", number)[-10:]


def contacts(dev):
    """[(name, [numbers])] from the vCards KDE Connect keeps in step."""
    people = []
    for path in glob.glob(os.path.join(VCARDS, "kdeconnect-" + dev, "*.vcf")):
        name, numbers = "", []
        try:
            lines = open(path, encoding="utf-8", errors="replace").read().splitlines()
        except OSError:
            continue
        for i, line in enumerate(lines):
            key, _, value = line.partition(":")
            key = key.upper()
            if key == "FN" or key.startswith("FN;"):
                # a name with an emoji or accent comes encoded ("Sam =E2=9D=A4"),
                # possibly over several lines; the emoji is not part of the name
                if "QUOTED-PRINTABLE" in key:
                    while value.endswith("=") and i + 1 < len(lines):
                        i += 1
                        value = value[:-1] + lines[i]
                    try:
                        value = quopri.decodestring(value).decode("utf-8", "replace")
                    except ValueError:
                        pass
                name = re.sub(r"\s+", " ", re.sub(r"[^\w .'/&-]", "", value)).strip()
            elif key == "TEL" or key.startswith("TEL;"):
                if len(digits(value)) >= 7:
                    numbers.append(value.strip())
        if name and numbers:
            people.append((name, numbers))
    return people


_firsts = [0.0, set()]


def first_names():
    """Lower-case first names (and one-word names) of every contact, for
    telling "ask Sam ..." from "ask it ...". Re-read every ten minutes;
    empty when the phone has never shared contacts."""
    if time.monotonic() - _firsts[0] > 600 or not _firsts[1]:
        names = set()
        for folder in glob.glob(os.path.join(VCARDS, "kdeconnect-*")):
            for name, _ in contacts(os.path.basename(folder)[len("kdeconnect-"):]):
                first = re.sub(r"[^a-z]", "", name.lower().split()[0])
                if len(first) >= 3:
                    names.add(first)
        _firsts[:] = [time.monotonic(), names]
    return _firsts[1]


def sync(dev):
    _bus("call", SERVICE, _path(dev) + "/contacts",
         "org.kde.kdeconnect.device.contacts", "synchronizeRemoteWithLocal")


def find(spoken, people):
    """Who was meant. Speech mangles names, so: exact, then first name, then
    the closest spelling. Returns (name, numbers) or a list of names when
    several fit equally, or None."""
    want = re.sub(r"[^a-z ]", "", spoken.lower()).strip()
    if not want:
        return None
    key = lambda n: re.sub(r"[^a-z ]", "", n.lower()).strip()
    exact = [p for p in people if key(p[0]) == want]
    if len(exact) == 1:
        return exact[0]
    first = [p for p in people if key(p[0]).split()[:1] == want.split()[:1]]
    if len(first) == 1:                     # the only Sam, whatever the surname
        return first[0]                     # was heard as ("Lee" for "Li")
    if len(want.split()) == 1 and len(first) > 1:
        return [p[0] for p in first[:4]]
    pool = first or people
    scored = sorted(((difflib.SequenceMatcher(None, want, key(p[0])).ratio(), p)
                     for p in pool), key=lambda x: -x[0])
    # A near-miss is only taken when it is very near: a text to the wrong
    # person is worse than being asked again ("ryan" must not become Brian).
    # (Among people who share the first name that was said, the surname
    # only has to pick one of them: "Sam Lee" is Sam Li, not Sam Carter.)
    need, gap = (0.7, 0.12) if first and len(want.split()) > 1 else (0.86, 0.06)
    if scored and scored[0][0] >= need and (
            len(scored) == 1 or scored[0][0] - scored[1][0] >= gap):
        return scored[0][1]
    close = [p[0] for r, p in scored[:2] if r >= 0.6]
    return close or None


# --- the conversation ----------------------------------------------------------

def _message(raw):
    """One KDE Connect message (a D-Bus struct, as busctl prints it) ->
    dict, or None. Field order: event, body, addresses, date, type, read,
    thread id, ..."""
    while isinstance(raw, dict) and "data" in raw:
        raw = raw["data"]
    if not (isinstance(raw, list) and len(raw) >= 7 and isinstance(raw[1], str)
            and isinstance(raw[2], list)):
        return None
    to = []
    for a in raw[2]:
        while isinstance(a, list) and a:
            a = a[0]
        if isinstance(a, str):
            to.append(a)
    return {"body": raw[1], "to": to, "date": raw[3], "type": raw[4],
            "thread": raw[6]}


def threads(dev):
    """The newest message of every conversation the phone has shared."""
    out = _bus("call", SERVICE, _path(dev), CONV, "activeConversations").stdout
    try:
        items = json.loads(out)["data"][0]
    except (ValueError, KeyError, IndexError, TypeError):
        return []
    return [m for m in map(_message, items) if m]


def thread_with(dev, numbers):
    """Id of the one-to-one conversation with any of these numbers. The PC
    learns the phone's conversations a batch at a time after connecting, so
    a miss is followed by asking the phone for all of them and waiting."""
    want = {digits(n) for n in numbers}

    def look():
        for m in sorted(threads(dev), key=lambda m: -m["date"]):
            if len(m["to"]) == 1 and digits(m["to"][0]) in want:
                return m["thread"]
        return None

    found = look()
    if found is None:
        _bus("call", SERVICE, _path(dev), CONV, "requestAllConversationThreads")
        for _ in range(12):
            time.sleep(0.5)
            found = look()
            if found is not None:
                break
    return found


def history(dev, thread, count=80, wait=4.0):
    """The last messages of a conversation, oldest first. They arrive one
    signal each after the request, so the bus is watched for a moment."""
    watch = subprocess.Popen(
        ["busctl", "--user", "--json=short", "monitor", "--match",
         "type='signal',interface='%s',member='conversationUpdated'" % CONV],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    got = {}
    try:
        time.sleep(0.3)
        _bus("call", SERVICE, _path(dev), CONV, "requestConversation", "xii",
             str(thread), "0", str(count))
        fd = watch.stdout.fileno()
        end, quiet, buf = time.monotonic() + wait, None, b""
        while time.monotonic() < end and (quiet is None or time.monotonic() < quiet):
            if not select.select([fd], [], [], 0.05)[0]:
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            buf += chunk
            *lines, buf = buf.split(b"\n")
            for line in lines:
                try:
                    m = _message(json.loads(line)["payload"]["data"][0])
                except (ValueError, KeyError, IndexError, TypeError):
                    continue
                if m and m["thread"] == thread:
                    got[(m["date"], m["body"])] = m
                    quiet = time.monotonic() + 0.8     # stop once they stop coming
    finally:
        watch.kill()
    return sorted(got.values(), key=lambda m: m["date"])


NAMES = os.path.expanduser("~/.config/delilah/text-names.json")


def recent_names(limit=30):
    """First names of the people texted most recently: given to the speech
    recogniser so it spells them as saved ("Jaime", not "Jamie"). Kept in a
    small file so they are known even when the phone is away."""
    try:
        dev = device()
        book = {}
        for name, numbers in contacts(dev):
            for n in numbers:
                book[digits(n)] = name
        names = []
        for m in sorted(threads(dev), key=lambda m: -m["date"]):
            if len(m["to"]) == 1 and digits(m["to"][0]) in book:
                first = book[digits(m["to"][0])].split()[0]
                if first not in names and re.fullmatch(r"[A-Za-z]{2,}", first):
                    names.append(first)
        if names:
            with open(NAMES, "w") as f:
                json.dump(names[:limit], f)
            return names[:limit]
    except Exception:
        pass
    try:
        return json.load(open(NAMES))
    except (OSError, ValueError):
        return []


# --- the draft -------------------------------------------------------------------

def draft(model, name, what, mine, note=""):
    """The message, written by the local model the way the user texts this
    person. mine: texts the user sent them before (newest last)."""
    first = name.split()[0]
    samples = [re.sub(r"\s+", " ", t).strip()[:200] for t in mine if t.strip()][-SAMPLES:]
    system = (
        "You write one text message for the user, as the user, to their "
        "contact %s. Write it exactly the way the user texts: the same "
        "capital letters or lack of them, the same punctuation habits, the "
        "same length, slang, abbreviations and emoji use. Add nothing they "
        "wouldn't: no greeting, no name, no sign-off, no explanation, unless "
        "their own texts do that. Keep the meaning of what they asked to "
        "say exactly: change the wording, never what is being said. "
        "Output only the message itself, on one "
        "line, with no quotation marks." % first)
    if samples:
        system += ("\n\nReal texts the user sent %s, oldest first:\n" % first
                   + "\n".join("- " + t for t in samples))
    else:
        system += ("\n\nThere are no earlier texts to go by: keep it short "
                   "and casual, the way friends text.")
    ask = ("Write the text. What it has to get across to %s (put it in the "
           "user's own words, not these): %s" % (first, what))
    if note:
        ask += "\nChange asked for after the last draft: " + note
    body = {"model": model, "stream": False, "think": False,
            "options": {"temperature": 0.4, "num_ctx": NUM_CTX, "num_predict": 80},
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": ask}]}
    out = llm.chat(body, 60, role="texts")  # their texts never go to a cloud AI
    text = re.sub(r"<think>.*?(?:</think>|$)", "", out["message"].get("content") or "",
                  flags=re.S)
    text = re.sub(r"\s+", " ", text).strip().strip('"“”')
    return text[:300]


CONNECT = (r"^(.+?) (?:to say |and (?:say|tell (?:him|her|them))(?: to| that)? |"
           r"telling (?:him|her|them)(?: to| that)? |saying |that |to )(.+)$")


ASKING = (r"^(.+?) (?:and ask(?: (?:him|her|them))?|asking(?: (?:him|her|them))?|"
          r"to ask(?: (?:him|her|them))?) (.+)$")


def split(words, people):
    """"sam lee to hop on the game" -> ("sam lee", "hop on the game").
    With no joining word ("alex im on my way") the name is the longest
    start of the sentence that is one of the contacts."""
    m = re.match(ASKING, words)
    if m:
        return m[1], "ask " + m[2]
    m = re.match(CONNECT, words)
    if m:
        return m[1], m[2]
    toks = words.split()
    # compared in lower case: the live model writes "Jake Smith", and
    # "Jake Smith" used to miss "jake smith" and become just "Jake"
    low = [re.sub(r"[^a-z]", "", t.lower()) for t in toks]
    whole = " ".join(t for t in low if t)
    names = {re.sub(r"[^a-z ]", "", p[0].lower()).strip() for p in people}
    if whole in names or (len(toks) > 1 and difflib.get_close_matches(whole, names, 1, 0.86)):
        return words, ""                    # a name and nothing else: "text Jake Smith"
    same_first = [n for n in names if n.split()[:1] == low[:1]]
    if len(toks) == 2 and len(same_first) > 1 and isinstance(find(words, people), tuple):
        return words, ""                    # "text Sam Lee": a misheard surname, no message
    for n in (3, 2, 1):                     # exact names only: no guessing here
        if len(toks) > n and " ".join(low[:n]) in names:
            return " ".join(toks[:n]), " ".join(toks[n:])
    return toks[0], " ".join(toks[1:])


# --- Google Messages (RCS) through gmcli ---------------------------------------
# KDE Connect can only send SMS: Android has no RCS API for other apps. gmcli
# (github.com/fdsouvenir/gmcli, built from a reviewed commit into
# ~/.local/bin) pairs with Google Messages the way Messages for web does, so
# a chat that is RCS stays RCS, and it can read RCS history too (KDE Connect
# only sees SMS, so style samples can be thin). Used when it is installed
# in ~/.local/bin and paired; otherwise everything goes the KDE Connect way.
# Optional, third-party, and it pairs like Messages for web does: read its
# code before you trust it with your messages.
GMCLI = os.path.expanduser("~/.local/bin/gmcli")
GM_SESSION = os.path.expanduser("~/.local/state/gmcli/session.json")
GM_SYNCED = [0.0]


class GmError(Exception):
    pass


class GmLoggedOut(GmError):
    pass


def gm_ready():
    return os.path.exists(GMCLI) and os.path.exists(GM_SESSION)


def gm(*args, timeout=30, write=False):
    """Run gmcli with JSON output. Raises GmLoggedOut (re-pair needed) or GmError."""
    cmd = [GMCLI, "--json"] + (["--read-only=false"] if write else []) + list(args)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise GmError("gmcli timed out")
    if r.returncode == 3:
        raise GmLoggedOut("Google Messages needs pairing again (gmcli auth)")
    if r.returncode != 0:
        raise GmError((r.stderr or r.stdout).strip()[:300] or "gmcli exit %d" % r.returncode)
    try:
        return json.loads(r.stdout) if r.stdout.strip() else None
    except ValueError:
        return r.stdout


_gm_lock = threading.Lock()


def gm_sync(wait=False):
    """Fresh chats and messages from the phone (takes ~20 s), at most every
    10 minutes, in the background: a draft is written from what is already
    here (style doesn't need the last few minutes). wait=True only when
    nothing has ever been synced."""
    def run():
        if not _gm_lock.acquire(blocking=False):
            return
        try:
            gm("sync", "--recent", "20", timeout=90)
            GM_SYNCED[0] = time.monotonic()
        except GmError as e:
            print("texts: background sync failed (%s)" % e, flush=True)
        finally:
            _gm_lock.release()
    if GM_SYNCED[0] and time.monotonic() - GM_SYNCED[0] < 600:
        return
    if wait:
        run()
    else:
        threading.Thread(target=run, daemon=True).start()


def _rows(out):
    if isinstance(out, dict):
        for key in ("conversations", "chats", "messages", "items", "results", "data"):
            if isinstance(out.get(key), list):
                return out[key]
    return out if isinstance(out, list) else []


def gm_conversation(numbers):
    """The one-to-one Google Messages chat with one of these numbers, or None."""
    want = {digits(n) for n in numbers if len(digits(n)) >= 7}
    for c in _rows(gm("chats", "list", "--limit", "500")):
        if c.get("is_group"):
            continue
        try:
            people = json.loads(c.get("participants_json") or "[]")
        except ValueError:
            continue
        theirs = {digits(p.get("e164") or p.get("formatted_number") or "")
                  for p in people if not p.get("is_me")}
        if want & theirs:
            return c.get("conversation_id")
    return None


GM_BACKFILLED = set()           # chats whose older messages were fetched this run


def gm_mine(conv, count=120):
    """The user's own messages in that chat, newest first (RCS included).
    The sync keeps only the latest ~20 per chat, so the first time a chat is
    texted, its older messages are fetched once (a few seconds)."""
    rows = _rows(gm("messages", "list", "--conv", conv, "--limit", str(count)))
    mine = [m["body"] for m in rows if m.get("is_from_me") and m.get("body")]
    if len(mine) < 25 and conv not in GM_BACKFILLED:
        GM_BACKFILLED.add(conv)
        try:
            gm("history", "backfill", "--chat", conv, "--requests", "3", "--count", "50",
               timeout=60)
            rows = _rows(gm("messages", "list", "--conv", conv, "--limit", str(count)))
            mine = [m["body"] for m in rows if m.get("is_from_me") and m.get("body")]
        except GmError as e:
            print("texts: backfill failed (%s)" % e, flush=True)
    return mine


def gm_send(conv, text):
    gm("send", "text", "--to", conv, "--message", text, timeout=70, write=True)


def polish(text):
    """Small fixes for any text that goes out under the user's name: first
    letter capitalised, plus settings "texts": {"replace": [[regex, with]]}
    (your own spelling rules, e.g. [["\\\\bok\\\\b", "okay"]])."""
    text = (text or "").strip()
    import settings
    for pair in (settings.load().get("texts") or {}).get("replace") or []:
        try:
            text = re.sub(pair[0], pair[1], text, flags=re.I)
        except (IndexError, TypeError, re.error):
            pass
    return text[:1].upper() + text[1:]


def prepare(model, words):
    """Everything up to the yes/no, from the words after "text ...":
    {"name", "number", "draft", "what", "mine"}, or {"ask": [names]} when
    it's unclear who was meant."""
    dev = device()
    people = contacts(dev)
    if not people:
        sync(dev)
        time.sleep(3)
        people = contacts(dev)
    if not people:
        raise NoPhone("I can't see your contacts yet. On your phone, open KDE "
                      "Connect and allow Contacts and SMS for this PC.")
    who, what = split(words, people)
    found = find(who, people)
    if found is None:
        raise NoPhone("I couldn't find %s in your contacts." % who)
    if isinstance(found, list):
        return {"ask": found, "heard": who, "what": what}
    if not what.strip():
        return {"name": found[0], "what": ""}
    name, numbers = found
    mine, conv = [], None
    if gm_ready():                          # Google Messages: RCS chats too
        try:
            gm_sync(wait=not os.path.exists(os.path.expanduser("~/.local/state/gmcli/gmcli.db")))
            conv = gm_conversation(numbers)
            if conv:
                mine = gm_mine(conv)
        except GmError as e:
            print("texts: Google Messages unavailable (%s), using KDE Connect" % e, flush=True)
            conv = None
    thread = thread_with(dev, numbers) if len(mine) < 12 else None
    if thread is not None:
        # the phone hands a conversation over in batches: the first ask
        # often brings one message, so ask until there is enough to go on
        for _ in range(3):
            mine = mine or [m["body"] for m in history(dev, thread) if m["type"] == SENT]
            if len(mine) >= 12:
                break
    return {"name": name, "number": numbers[0], "conv": conv, "mine": mine,
            "what": what, "draft": draft(model, name, what, mine)}


def send(number, text, conv=None):
    """Hand the text to the phone. True if the phone took it. Through Google
    Messages (RCS when the chat is RCS) when there is a chat with them there;
    KDE Connect (SMS) when gmcli isn't set up, is logged out, or has no chat
    with them. Once a Google Messages send has been TRIED it never falls
    back: it may have gone out, and a second copy as SMS would be worse."""
    if gm_ready():
        try:
            conv = conv or gm_conversation([number])
            if conv:
                gm_send(conv, text)
                print("texts: sent through Google Messages", flush=True)
                return True
        except GmLoggedOut as e:
            print("texts: %s; sending as SMS" % e, flush=True)
        except GmError as e:
            if conv:
                print("texts: Google Messages send failed: %s" % e, flush=True)
                return False
    dev = device()
    r = subprocess.run(["kdeconnect-cli", "-d", dev, "--send-sms", text,
                        "--destination", number],
                       capture_output=True, text=True, timeout=15)
    return r.returncode == 0


def main():
    import sys
    args = sys.argv[1:]
    if args[:1] == ["check"]:
        dev = device()
        sync(dev)
        time.sleep(3)
        people = contacts(dev)
        got = threads(dev)
        if not got:
            _bus("call", SERVICE, _path(dev), CONV, "requestAllConversationThreads")
            time.sleep(4)
            got = threads(dev)
        print("phone reachable: yes\ncontacts shared: %d\nconversations shared: %d"
              % (len(people), len(got)))
        if not people or not got:
            print("-> on the phone: KDE Connect > this PC > plugin settings: "
                  "allow Contacts and SMS")
    elif args[:1] == ["draft"] and len(args) >= 2:
        import settings
        got = prepare(settings.brain("local")["model"], " ".join(args[1:]))
        print(got if "ask" in got else "to %s (from %d of your texts): %s"
              % (got["name"], len(got["mine"]), got["draft"]))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    try:
        main()
    except NoPhone as e:
        raise SystemExit(str(e))
