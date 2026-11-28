"""Delilah's link to Claude Code: read its last message, send it a prompt.

Reading: Claude Code saves every conversation as a .jsonl file under
~/.claude/projects/. The newest file is the conversation in use; its last
finished assistant message is what gets read out.

Sending: the prompt is typed into the kitty window where `claude` is
running, exactly as if you had typed it and pressed Enter. That needs
kitty's remote control (two lines in ~/.config/kitty/kitty.conf):
    allow_remote_control socket-only
    listen_on unix:${XDG_RUNTIME_DIR}/kitty-{kitty_pid}.sock
and only kitty windows opened after those lines were added can be reached.
"""

import glob
import json
import os
import re
import subprocess
import time

PROJECTS = os.path.expanduser("~/.claude/projects")
RUNTIME = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
TAIL = 600_000                     # bytes of the transcript to look through
LAST_DONE = {"path": None, "at": 0.0}   # the session she last said was done


class NoClaude(Exception):
    pass


def transcript():
    """The conversation file written to most recently."""
    files = glob.glob(PROJECTS + "/*/*.jsonl")
    if not files:
        raise NoClaude("I can't find any Claude conversations")
    return max(files, key=os.path.getmtime)


def last_message(path=None):
    """(id, text) of the last finished message Claude wrote to the user."""
    path = path or transcript()

    def scan(data):
        best = fallback = None
        for line in data.splitlines():
            if b'"assistant"' not in line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            msg = entry.get("message") or {}
            if entry.get("type") != "assistant" or entry.get("isSidechain"):
                continue
            content = msg.get("content")
            if not isinstance(content, list):
                continue
            text = "\n".join(b.get("text", "") for b in content
                             if b.get("type") == "text").strip()
            if not text:
                continue
            fallback = (entry.get("uuid"), text)
            if msg.get("stop_reason") == "end_turn":
                best = fallback
        return best or fallback

    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        f.seek(max(0, size - TAIL))
        found = scan(f.read())
        if not found and size > TAIL:
            f.seek(0)
            found = scan(f.read())
    if not found:
        raise NoClaude("Claude hasn't said anything yet")
    return found


def to_speech(markdown):
    """Markdown -> plain sentences that read aloud well. Code blocks and
    tables are mentioned, not read."""
    text = re.sub(r"```.*?```", "\nThere's a code block here.\n", markdown,
                  flags=re.S)
    out, in_table = [], False
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("|"):
            if not in_table:
                out.append("There's a table here.")
            in_table = True
            continue
        in_table = False
        if not line or re.fullmatch(r"[-=*_ ]{3,}", line):
            continue
        heading = re.match(r"#+\s*(.*)", line)
        if heading:
            line = heading[1].rstrip(".:") + "."
        line = re.sub(r"^(?:[-*+•]|\d+[.)])\s+", "", line)        # bullets
        line = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", line)      # links
        line = re.sub(r"https?://\S+", "a link", line)
        line = re.sub(r"[*_`~]+", "", line)                       # emphasis
        line = re.sub(r"(?:~|/)[\w./-]*/([\w.-]+)", r"\1", line)  # long paths
        if line and line[-1] not in ".!?:":
            line += "."
        out.append(line)
    return " ".join(out)


# --- sending ---------------------------------------------------------------

def _kitty(sock, *args, timeout=5):
    return subprocess.run(["kitty", "@", "--to", "unix:" + sock, *args],
                          capture_output=True, text=True, timeout=timeout)


def claude_window():
    """(socket, window id) of a kitty window whose program is `claude`.
    Prefers the focused one."""
    found = []
    for sock in glob.glob(RUNTIME + "/kitty-*"):
        try:
            listing = json.loads(_kitty(sock, "ls").stdout or "[]")
        except (ValueError, OSError, subprocess.TimeoutExpired):
            continue
        for os_window in listing:
            for tab in os_window.get("tabs", []):
                for win in tab.get("windows", []):
                    for proc in win.get("foreground_processes", []):
                        cmd = proc.get("cmdline") or [""]
                        if os.path.basename(cmd[0]) == "claude":
                            focused = (win.get("is_focused")
                                       and os_window.get("is_focused"))
                            found.append((not focused, sock, win["id"]))
                            break
    if not found:
        raise NoClaude("I can't reach a Claude window")
    _, sock, win = sorted(found)[0]
    return sock, win


def send(prompt):
    """Type prompt into Claude Code and press Enter."""
    prompt = re.sub(r"\s+", " ", prompt).strip()
    if not prompt:
        raise NoClaude("There was nothing to send")
    sock, win = claude_window()
    match = "id:%d" % win
    typed = _kitty(sock, "send-text", "--match", match, "--", prompt)
    if typed.returncode:
        raise NoClaude("I couldn't type into the Claude window")
    time.sleep(0.3)
    _kitty(sock, "send-text", "--match", match, "--", "\r")


def wait_for_reply(since_id, timeout=1800):
    """Block until Claude finishes a message newer than since_id. Returns
    its text, or None if it took too long."""
    deadline = time.monotonic() + timeout
    seen_mtime = None
    while time.monotonic() < deadline:
        time.sleep(3)
        try:
            path = transcript()
            mtime = os.path.getmtime(path)
            if mtime == seen_mtime:
                continue
            seen_mtime = mtime
            with open(path, "rb") as f:
                f.seek(max(0, os.path.getsize(path) - 200_000))
                tail = f.read()
            last = None
            for line in tail.splitlines():
                if b'"end_turn"' in line:
                    last = line
            if last:
                entry = json.loads(last)
                if entry.get("uuid") != since_id and not entry.get("isSidechain"):
                    return last_message(path)[1]
        except (OSError, ValueError, NoClaude):
            continue
    return None


# --- turns (for "Claude's done") ---------------------------------------------

def _when(stamp):
    """ISO time in a transcript ("2026-11-24T07:57:29.113Z") -> epoch."""
    import datetime
    try:
        return datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return None


def last_turn(path):
    """The last finished turn of a conversation: {"id" (of the turn), "text", "took"
    (seconds from your prompt to the answer, or None), "cwd"}, or None.
    Only real assistant entries with stop_reason end_turn count (a user line
    that merely mentions "end_turn" does not)."""
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        f.seek(max(0, f.tell() - TAIL))
        data = f.read()
    asked = end = prompt = None
    text = ""
    for line in data.splitlines():
        if b'"isSidechain":true' in line:
            continue
        if b'"user"' not in line and b'"assistant"' not in line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("isSidechain") or entry.get("isMeta"):
            continue
        msg = entry.get("message") or {}
        content = msg.get("content")
        if entry.get("type") == "user":
            real = isinstance(content, str) or (isinstance(content, list) and any(
                b.get("type") == "text" for b in content) and not any(
                b.get("type") == "tool_result" for b in content))
            if real:
                asked, text = _when(entry.get("timestamp")), ""
                prompt = entry.get("uuid")
        elif entry.get("type") == "assistant" and isinstance(content, list):
            said = "\n".join(b.get("text", "") for b in content
                             if b.get("type") == "text").strip()
            if said:
                text = said
            if msg.get("stop_reason") == "end_turn":
                at = _when(entry.get("timestamp"))
                # one turn can end in two entries (thinking, then text): the
                # prompt it answers names the turn
                end = {"id": prompt or entry.get("uuid"), "text": text,
                       "cwd": entry.get("cwd", ""),
                       "took": (at - asked) if at and asked else None}
    return end


def recent_transcripts(minutes=20):
    """Conversations written to in the last few minutes, newest first."""
    now = time.time()
    found = []
    for path in glob.glob(PROJECTS + "/*/*.jsonl"):
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            continue
        if now - mtime < minutes * 60:
            found.append((mtime, path))
    return [p for _, p in sorted(found, reverse=True)]


def started_in(path):
    """The folder a Claude Code session was started in (its first recorded
    cwd), not wherever it has cd'ed to since."""
    try:
        with open(path, "rb") as f:
            for _ in range(200):
                line = f.readline()
                if not line:
                    break
                if b'"cwd"' in line:
                    try:
                        cwd = json.loads(line).get("cwd")
                    except ValueError:
                        continue
                    if cwd:
                        return cwd
    except OSError:
        pass
    return ""
