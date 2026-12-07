"""How long her slower jobs take, so she can say so up front.

"Checking your email. That takes about 20 seconds." The estimate is the
median of the last few runs of the same job on this PC (a default until
there are any), kept in ~/.local/share/delilah/jobs.json: only job names
and seconds, nothing that was said.

    with jobs.timed("email"):           # records how long it took
        ...
    jobs.estimate("email", 30)          # seconds, from earlier runs
    jobs.spoken(40)                     # "about 40 seconds"
    jobs.heads_up("email", 30)          # " That takes about 40 seconds." (or quick=, or "")
"""

import json
import os
import statistics
import threading
import time

FILE = os.path.expanduser("~/.local/share/delilah/jobs.json")
KEEP = 5                        # runs remembered per job
SAY_FROM = 8                    # seconds: shorter jobs get no estimate
_lock = threading.Lock()


def _load():
    try:
        with open(FILE) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def record(name, seconds):
    with _lock:
        data = _load()
        runs = [s for s in data.get(name, []) if isinstance(s, (int, float))]
        data[name] = (runs + [round(seconds, 1)])[-KEEP:]
        os.makedirs(os.path.dirname(FILE), mode=0o700, exist_ok=True)
        tmp = FILE + ".tmp"
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            json.dump(data, f)
        os.replace(tmp, FILE)


def estimate(name, default=None):
    runs = _load().get(name) or []
    runs = [s for s in runs if isinstance(s, (int, float))]
    return statistics.median(runs) if runs else default


class timed:
    """with timed("email"): ... -> the run is recorded, unless it failed."""

    def __init__(self, name):
        self.name = name

    def __enter__(self):
        self.start = time.monotonic()
        return self

    def __exit__(self, kind, *rest):
        if kind is None:
            try:
                record(self.name, time.monotonic() - self.start)
            except OSError:
                pass


def spoken(seconds):
    """A time said the way a person would round it."""
    s = float(seconds)
    if s < 15:
        return "a few seconds"
    if s < 50:
        return "about %d seconds" % (round(s / 10) * 10)
    if s < 80:
        return "about a minute"
    if s < 105:
        return "about a minute and a half"
    minutes = round(s / 60)
    return "about %d minutes" % minutes


def heads_up(name, default=None, quick=""):
    """' That takes about 40 seconds.' for a job long enough to mention;
    quick when it is known to be shorter; "" when nothing is known."""
    s = estimate(name, default)
    if s is None:
        return ""
    if s < SAY_FROM:
        return quick
    return " That takes %s." % spoken(s)
