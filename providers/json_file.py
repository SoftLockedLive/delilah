"""A planner provider that reads one JSON file: ~/.config/delilah/planner.json

Keep it up to date by hand or from a script that syncs your real calendar /
school system. The shape (every part optional):

    {
     "events": [
       {"date": "2026-12-01", "time": "15:30", "title": "Dentist", "where": "Main St"},
       {"date": "2026-12-03", "title": "Holiday"}                  (no time: all day)
     ],
     "assignments": [
       {"due": "2026-12-02T23:59", "title": "Essay draft", "class": "English"},
       {"due": "2026-11-20T23:59", "title": "Worksheet 4", "class": "Math", "missing": true}
     ],
     "grades": {"English": "A94", "Math": "B+87"},
     "reminders": [
       {"at": "2026-12-01T16:30", "text": "Call the bank", "repeats": false}
     ]
    }

"add X to my calendar" writes new events into the same file.
"""

import datetime
import json
import os

import settings

FILE = settings.path("planner.json")


def _data():
    try:
        with open(FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _clock(t):
    return t.strftime("%-I:%M %p")


def events(day):
    out = []
    for e in _data().get("events") or []:
        try:
            if datetime.date.fromisoformat(e["date"]) != day:
                continue
        except (KeyError, ValueError):
            continue
        where = " (%s)" % e["where"] if e.get("where") else ""
        if e.get("time"):
            at = datetime.datetime.strptime(e["time"], "%H:%M").time()
            out.append((0, at, "%s - %s%s" % (_clock(at), e.get("title", "?"), where)))
        else:
            out.append((-1, datetime.time(), "all day - %s%s" % (e.get("title", "?"), where)))
    return [line for _, _, line in sorted(out)]


def assignments(today):
    out = []
    for a in _data().get("assignments") or []:
        try:
            due = datetime.datetime.fromisoformat(a["due"])
        except (KeyError, ValueError):
            continue
        name = a.get("title", "?") + (" (%s)" % a["class"] if a.get("class") else "")
        if a.get("missing"):
            out.append((due.date(), "MISSING: " + name))
        elif due.date() < today:
            if not a.get("done"):
                out.append((due.date(), "PAST DUE: " + name))
        elif not a.get("done"):
            out.append((due.date(), "Due %s: %s" % (_clock(due.time()), name)))
    return sorted(out)


def grades():
    return dict(_data().get("grades") or {})


def reminders():
    out = []
    for r in _data().get("reminders") or []:
        try:
            out.append((datetime.datetime.fromisoformat(r["at"]), r["text"],
                        bool(r.get("repeats"))))
        except (KeyError, ValueError):
            continue
    return sorted(out)


def add_event(title, day, at):
    data = _data()
    entry = {"date": day.isoformat(), "title": title}
    if at:
        entry["time"] = at.strftime("%H:%M")
    data.setdefault("events", []).append(entry)
    os.makedirs(os.path.dirname(FILE), exist_ok=True)
    tmp = FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, FILE)
