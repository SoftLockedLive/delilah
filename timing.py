"""How fast she is: every spoken request timed, step by step (phase 1).

delilah.py records one line per request:
    audio_s   how long you talked
    read_s    Whisper turning it into text
    think_s   from the text to her first sound (rules or the brain, and the voice)
    total_s   from the end of your speech to her first sound: what you feel
and keeps the last 500 in ~/.local/share/delilah/timing.jsonl (mode 600; only
the first few words of what was said).

    delilah speed [N]     the last N requests (default 50): median, slowest, a list
"""

import json
import os
import statistics
import time

FILE = os.path.expanduser("~/.local/share/delilah/timing.jsonl")
KEEP = 500
GOAL = 1.5                      # seconds to her first word (the phase 1 target)


def record(**fields):
    fields["at"] = round(time.time(), 1)
    for k, v in list(fields.items()):
        if isinstance(v, float):
            fields[k] = round(v, 2)
    os.makedirs(os.path.dirname(FILE), mode=0o700, exist_ok=True)
    try:
        with open(FILE) as f:
            lines = f.readlines()[-(KEEP - 1):]
    except OSError:
        lines = []
    lines.append(json.dumps(fields) + "\n")
    tmp = FILE + ".tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.writelines(lines)
    os.replace(tmp, FILE)


def recent(n=50):
    try:
        with open(FILE) as f:
            rows = [json.loads(line) for line in f if line.strip()]
    except (OSError, ValueError):
        return []
    return rows[-n:]


def summary(n=50):
    """For the page and the CLI: medians and how many met the goal."""
    rows = [r for r in recent(n) if r.get("total_s") is not None]
    if not rows:
        return {"count": 0}
    med = lambda k: round(statistics.median(r[k] for r in rows if r.get(k) is not None), 2)
    return {"count": len(rows), "total": med("total_s"), "read": med("read_s"),
            "think": med("think_s"), "slowest": max(r["total_s"] for r in rows),
            "under_goal": sum(r["total_s"] <= GOAL for r in rows), "goal": GOAL}


def cli(args):
    n = int(args[0]) if args and args[0].isdigit() else 50
    s = summary(n)
    if not s["count"]:
        print("No timed requests yet. Say something to her first.")
        return
    print("last %d requests: %.2f s to her first sound (median), slowest %.2f s, "
          "%d of %d under %.1f s" % (s["count"], s["total"], s["slowest"], s["under_goal"], s["count"], GOAL))
    print("  median read %.2f s, think %.2f s\n" % (s["read"], s["think"]))
    for r in recent(n)[-15:]:
        when = time.strftime("%a %H:%M", time.localtime(r["at"]))
        tot = "%.2f" % r["total_s"] if r.get("total_s") is not None else "  -  "
        print("  %s  total %s  read %.2f  think %s  %s" % (
            when, tot, r.get("read_s", 0), "%.2f" % r["think_s"] if r.get("think_s") is not None else " -  ",
            r.get("heard", "")))
