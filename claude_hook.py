#!/usr/bin/python3
"""Claude Code hook -> Delilah. Runs on every Stop (a turn finished) and
Notification (Claude needs your OK, or is idle) in every Claude Code session,
set up in ~/.claude/settings.json "hooks". It only appends one line to
$XDG_RUNTIME_DIR/delilah-claude-events.jsonl; proactive.py reads that file
and decides what to say. Standard library, never fails, never prints (any
stdout from a Stop hook would show up in Claude Code).
"""

import json
import os
import sys
import time

RUN = os.environ.get("XDG_RUNTIME_DIR") or "/run/user/%d" % os.getuid()
EVENTS = os.path.join(RUN, "delilah-claude-events.jsonl")
KEEP = 200_000                      # bytes; the file is trimmed past this


def main():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return
    line = {"t": time.time(), "event": data.get("hook_event_name", ""),
            "session": data.get("session_id", ""),
            "path": data.get("transcript_path", ""), "cwd": data.get("cwd", ""),
            "kind": data.get("notification_type", ""),
            "message": (data.get("message") or "")[:300]}
    if data.get("stop_hook_active"):     # a Stop hook made Claude carry on
        return
    try:
        if os.path.getsize(EVENTS) > KEEP:
            os.replace(EVENTS, EVENTS + ".old")
    except OSError:
        pass
    with open(EVENTS, "a") as f:
        f.write(json.dumps(line) + "\n")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
