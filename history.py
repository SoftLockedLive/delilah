"""What was said, kept for a while so she can look back ("what did we talk
about yesterday?", "what was that game you suggested?").

One file a day: ~/.local/share/delilah/history/YYYY-MM-DD.jsonl, one line per
thing said: {"t": unix time, "who": "you"/"her", "text": ..., "private": bool}.
Only what she acted on is kept (wake word + your voice, or a reply in a
conversation), never the room. Kept HISTORY_DAYS days (settings
"history_days", default 30), then deleted. Settings "history": false turns
it off. Lines said in private mode are marked and never shown to a cloud
brain. Nothing here leaves the PC unless a cloud brain is asked to search it.

    delilah history [DAYS]      print the last few days
    delilah history forget      delete all of it
"""

import datetime
import json
import os
import re
import shutil
import threading
import time

import settings

DIR = os.path.expanduser("~/.local/share/delilah/history")
_lock = threading.Lock()
_pruned = [None]
STOP = {"the", "a", "an", "and", "or", "to", "of", "in", "on", "for", "is", "it",
        "that", "this", "what", "was", "were", "we", "you", "me", "my", "i", "did",
        "do", "about", "with", "at", "be", "your", "us", "our", "again", "said",
        "say", "tell", "talk", "talked", "remember"}


def enabled():
    return settings.load().get("history", True)


def days_kept():
    return int(settings.load().get("history_days", 30))


def _prune():
    today = datetime.date.today()
    if _pruned[0] == today:
        return
    _pruned[0] = today
    cutoff = today - datetime.timedelta(days=days_kept())
    for f in os.listdir(DIR):
        try:
            if datetime.date.fromisoformat(f[:10]) < cutoff:
                os.remove(os.path.join(DIR, f))
        except (ValueError, OSError):
            pass


def heard(role, text):
    """commands.HEARD hook: every line of the conversation comes here."""
    if not enabled() or not (text or "").strip():
        return
    if text.startswith("[") or len(text) > 2000:
        return
    import commands
    line = {"t": round(time.time()), "who": "you" if role == "user" else "her",
            "text": text.strip(), "private": commands.offline()}
    with _lock:
        os.makedirs(DIR, mode=0o700, exist_ok=True)
        path = os.path.join(DIR, datetime.date.today().isoformat() + ".jsonl")
        with open(path, "a") as f:
            f.write(json.dumps(line) + "\n")
        os.chmod(path, 0o600)
        _prune()


def lines(since_days=7, cloud=False):
    """Everything said in the last since_days days, oldest first. cloud: the
    reader is a cloud brain, so private-mode lines are left out."""
    if not os.path.isdir(DIR):
        return []
    first = datetime.date.today() - datetime.timedelta(days=since_days)
    out = []
    for f in sorted(os.listdir(DIR)):
        try:
            if datetime.date.fromisoformat(f[:10]) < first:
                continue
        except ValueError:
            continue
        for raw in open(os.path.join(DIR, f)):
            try:
                item = json.loads(raw)
            except ValueError:
                continue
            if cloud and item.get("private"):
                continue
            out.append(item)
    return out


def _words(text):
    return {w.rstrip("s") for w in re.findall(r"[a-z0-9']+", text.lower())
            if len(w) > 2 and w not in STOP}


WHEN = [(r"\btoday\b|\bthis morning\b|\btonight\b|\bearlier\b", 0, 0),
        (r"\byesterday\b|\blast night\b", 1, 1),
        (r"\b(?:this|last|past) week\b|\bfew days\b", 7, 0),
        (r"\b(?:this|last|past) month\b", 30, 0)]


def search(query, when="", cloud=False, most=6):
    """Exchanges matching the query words (and the time words in when or
    the query): a short text for the brain to answer from."""
    span, back_to = 7, 0
    for pat, days, until in WHEN:
        if re.search(pat, (when or "") + " " + (query or ""), re.I):
            span, back_to = days, until
            break
    items = lines(max(span, 1) if span else 0, cloud)
    if span in (0, 1):
        day = datetime.date.today() - datetime.timedelta(days=back_to)
        items = [i for i in items if datetime.date.fromtimestamp(i["t"]) == day]
    want = _words(query or "")
    # the question being asked right now ("what did we talk about?") is
    # already in the log: leave the last half minute out
    items = [i for i in items if i["t"] < time.time() - 30]
    # pair each of their lines with what she answered
    pairs = []
    for n, item in enumerate(items):
        if item["who"] != "you":
            continue
        answer = next((x for x in items[n + 1:n + 3] if x["who"] == "her"), None)
        pairs.append((item, answer))
    if want:
        scored = []
        for you, her in pairs:
            have = _words(you["text"] + " " + (her["text"] if her else ""))
            hit = len(want & have)
            if hit:
                scored.append((hit, you["t"], you, her))
        scored.sort(key=lambda s: (-s[0], -s[1]))
        picked = sorted(scored[:most], key=lambda s: s[1])
        pairs = [(y, h) for _, _, y, h in picked]
    else:
        pairs = pairs[-most:]               # no topic: the most recent ones
    if not pairs:
        return ""
    out = []
    for you, her in pairs:
        at = datetime.datetime.fromtimestamp(you["t"]).strftime("%a %-I:%M %p")
        out.append("%s, they said: %s%s" % (at, you["text"][:200],
                   (" / you answered: " + her["text"][:200]) if her else ""))
    return "\n".join(out)


def cli(args):
    if args == ["forget"]:
        shutil.rmtree(DIR, ignore_errors=True)
        print("history deleted")
        return
    days = int(args[0]) if args and args[0].isdigit() else 2
    for item in lines(days):
        print("%s %s%s: %s" % (datetime.datetime.fromtimestamp(item["t"]).strftime("%a %H:%M"),
              item["who"], " (private)" if item.get("private") else "", item["text"]))
    print("(%s; kept %d days%s)" % (DIR, days_kept(), "" if enabled() else ", OFF"))
